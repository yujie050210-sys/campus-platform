//! 受限 Rust 本机环回网关代理（Magpie / Ollama / LM Studio）。
//!
//! 严格遵循冻结 v1.3 §5（P0-07 / P1-04 / P2-03 / P2-13）：
//! - IPC 仅接受强类型 `GatewayPreset` + `LoopbackHost` 枚举，由 Rust 重建 IP literal URL；
//! - `reqwest 0.13` 无 TLS、无系统代理（`.no_proxy()`）、无自动重定向（`Policy::none()`）、无 Cookie；
//! - 严禁携带任何校园 `Authorization` / `Cookie` / `X-CSRF-Token`；
//! - 完整 OpenAI-compatible 增量 UTF-8 + SSE 解析、空流终态错误保证、64 KiB 单帧 / 1 MiB 原始流 / 4000 字符回答上限；
//! - 并发 ≤ 2 路 + 双界背压（64 消息槽 + 256 KiB 字节信号量）；
//! - 幂等取消 + 固定 8 码错误脱敏。

use futures_util::StreamExt;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::{mpsc, oneshot, Mutex, OwnedSemaphorePermit, Semaphore};
use tokio::time::Instant;

pub const MODELS_MAX_BYTES: usize = 1_048_576;
pub const MODELS_MAX_ITEMS: usize = 200;
pub const CHAT_REQ_MAX_BYTES: usize = 262_144;
pub const CHAT_REQ_MAX_MESSAGES: usize = 32;
pub const CHAT_STREAM_MAX_BYTES: usize = 1_048_576;
pub const CHAT_SSE_MAX_FRAME_BYTES: usize = 65_536;
pub const CHAT_ANSWER_MAX_CHARS: usize = 4000;
pub const CHAT_MAX_CONCURRENT: usize = 2;
pub const CHAT_CHANNEL_SLOTS: usize = 64;
pub const CHAT_BACKPRESSURE_BYTE_BUDGET: usize = 262_144;

pub const ERR_INVALID_TARGET: &str = "LOCAL_GATEWAY_INVALID_TARGET";
pub const ERR_UNREACHABLE: &str = "LOCAL_GATEWAY_UNREACHABLE";
pub const ERR_TIMEOUT: &str = "LOCAL_GATEWAY_TIMEOUT";
pub const ERR_REDIRECT_BLOCKED: &str = "LOCAL_GATEWAY_REDIRECT_BLOCKED";
pub const ERR_RESPONSE_TOO_LARGE: &str = "LOCAL_GATEWAY_RESPONSE_TOO_LARGE";
pub const ERR_CANCELLED: &str = "LOCAL_GATEWAY_CANCELLED";
pub const ERR_BACKPRESSURE: &str = "LOCAL_GATEWAY_BACKPRESSURE";
pub const ERR_INVALID_RESPONSE: &str = "LOCAL_GATEWAY_INVALID_RESPONSE";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum GatewayPreset {
    Magpie,
    Ollama,
    Lmstudio,
}

impl GatewayPreset {
    pub fn port(self) -> u16 {
        match self {
            Self::Magpie => 3425,
            Self::Ollama => 11434,
            Self::Lmstudio => 1234,
        }
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum LoopbackHost {
    #[default]
    Ipv4,
    Localhost,
    Ipv6,
}

impl LoopbackHost {
    /// `localhost` 直接规范化为 `127.0.0.1`，不走 DNS 解析，彻底杜绝 DNS Rebinding。
    pub fn to_ip(self) -> IpAddr {
        match self {
            Self::Ipv4 | Self::Localhost => IpAddr::V4(Ipv4Addr::LOCALHOST),
            Self::Ipv6 => IpAddr::V6(Ipv6Addr::LOCALHOST),
        }
    }
}

/// 内部校验后的纯 IP literal 目标（严禁直接作为 IPC 入参）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LoopbackTarget {
    pub ip: IpAddr,
    pub port: u16,
    pub preset: GatewayPreset,
}

impl LoopbackTarget {
    pub fn from_preset(preset: GatewayPreset, host: LoopbackHost) -> Self {
        Self {
            ip: host.to_ip(),
            port: preset.port(),
            preset,
        }
    }

    /// 供 Rust 集成测试指向临时环回 mock 端口；仍强制校验 `ip.is_loopback()` 与 `port > 0`。
    pub fn try_new_loopback(
        ip: IpAddr,
        port: u16,
        preset: GatewayPreset,
    ) -> Result<Self, GatewayError> {
        let valid_ip = match ip {
            IpAddr::V4(v4) => v4 == Ipv4Addr::LOCALHOST,
            IpAddr::V6(v6) => v6 == Ipv6Addr::LOCALHOST,
        };
        if !valid_ip || port == 0 {
            return Err(GatewayError::new(
                ERR_INVALID_TARGET,
                "仅允许本机精确回环地址 (127.0.0.1 / [::1]) 与有效端口",
            ));
        }
        Ok(Self { ip, port, preset })
    }

    pub fn base_origin(&self) -> String {
        match self.ip {
            IpAddr::V4(v4) => format!("http://{v4}:{}", self.port),
            IpAddr::V6(v6) => format!("http://[{v6}]:{}", self.port),
        }
    }

    pub fn models_url(&self) -> String {
        format!("{}/v1/models", self.base_origin())
    }

    pub fn ollama_tags_url(&self) -> String {
        format!("{}/api/tags", self.base_origin())
    }

    pub fn chat_completions_url(&self) -> String {
        format!("{}/v1/chat/completions", self.base_origin())
    }
}

/// 仅用于测试校验“禁止任意 URL 字符串作为请求目标”。
pub fn reject_arbitrary_url_input(raw: &str) -> Result<LoopbackTarget, GatewayError> {
    if raw.is_empty()
        || raw
            .chars()
            .any(|c| c.is_whitespace() || c.is_control() || c == '\u{007f}')
        || raw.contains('@')
        || raw.contains('?')
        || raw.contains('#')
        || raw.contains('\\')
    {
        return Err(GatewayError::new(
            ERR_INVALID_TARGET,
            "本机网关地址包含非法字符或参数",
        ));
    }
    let parsed = url::Url::parse(raw)
        .map_err(|_| GatewayError::new(ERR_INVALID_TARGET, "本机网关地址无法解析"))?;
    if parsed.scheme() != "http" {
        return Err(GatewayError::new(
            ERR_INVALID_TARGET,
            "本机网关仅支持 HTTP 回环预设",
        ));
    }
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err(GatewayError::new(
            ERR_INVALID_TARGET,
            "本机网关地址不得包含凭据信息",
        ));
    }
    let ip = match parsed.host() {
        Some(url::Host::Ipv4(v4)) if v4 == Ipv4Addr::LOCALHOST => IpAddr::V4(v4),
        Some(url::Host::Domain(d)) if d.eq_ignore_ascii_case("localhost") => {
            IpAddr::V4(Ipv4Addr::LOCALHOST)
        }
        Some(url::Host::Ipv6(v6)) if v6 == Ipv6Addr::LOCALHOST => IpAddr::V6(v6),
        _ => {
            return Err(GatewayError::new(
                ERR_INVALID_TARGET,
                "仅允许本机精确回环地址 (127.0.0.1 / localhost / [::1])",
            ));
        }
    };
    let port = parsed
        .port()
        .ok_or_else(|| GatewayError::new(ERR_INVALID_TARGET, "本机网关必须指定预设端口"))?;
    let preset = match port {
        3425 => GatewayPreset::Magpie,
        11434 => GatewayPreset::Ollama,
        1234 => GatewayPreset::Lmstudio,
        _ => {
            return Err(GatewayError::new(
                ERR_INVALID_TARGET,
                "端口不在本机网关允许预设范围内",
            ));
        }
    };
    let path = parsed.path().trim_end_matches('/');
    if path != "" && path != "/v1" {
        return Err(GatewayError::new(
            ERR_INVALID_TARGET,
            "本机网关路径不在允许白名单内",
        ));
    }
    Ok(LoopbackTarget { ip, port, preset })
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct GatewayError {
    pub code: String,
    pub message: String,
}

impl GatewayError {
    pub fn new(code: &'static str, message: impl Into<String>) -> Self {
        Self {
            code: code.to_string(),
            message: message.into(),
        }
    }
}

#[derive(Debug, Clone, Copy)]
pub struct GatewayTimeouts {
    pub connect: Duration,
    pub models_total: Duration,
    pub chat_first_byte: Duration,
    pub chat_idle: Duration,
    pub chat_total: Duration,
}

impl Default for GatewayTimeouts {
    fn default() -> Self {
        Self {
            connect: Duration::from_secs(2),
            models_total: Duration::from_secs(5),
            chat_first_byte: Duration::from_secs(15),
            chat_idle: Duration::from_secs(30),
            chat_total: Duration::from_secs(180),
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
pub struct ListModelsRequest {
    pub preset: GatewayPreset,
    #[serde(default)]
    pub loopback_host: LoopbackHost,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ListModelsResponse {
    pub models: Vec<String>,
    pub endpoint_used: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatMessageInput {
    pub role: String,
    pub content: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ChatStartRequest {
    pub request_id: String,
    pub preset: GatewayPreset,
    #[serde(default)]
    pub loopback_host: LoopbackHost,
    pub model: String,
    pub messages: Vec<ChatMessageInput>,
    #[serde(default)]
    pub temperature: Option<f64>,
    #[serde(default)]
    pub max_tokens: Option<u32>,
    #[serde(default)]
    pub top_p: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ChatStartResponse {
    pub accepted: bool,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ChatCancelRequest {
    pub request_id: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ChatCancelResponse {
    pub cancelled: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct GatewayChunkPayload {
    pub request_id: String,
    pub delta: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct GatewayDonePayload {
    pub request_id: String,
    pub text: String,
    pub finish_reason: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct GatewayErrorPayload {
    pub request_id: String,
    pub code: String,
    pub message: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum GatewayStreamEvent {
    Chunk(GatewayChunkPayload),
    Done(GatewayDonePayload),
    Error(GatewayErrorPayload),
}

struct QueuedChunk {
    payload: GatewayChunkPayload,
    _permit: OwnedSemaphorePermit,
}

/// 校验 `request_id`（P2-03：长度 8..=64，字符集 `^[A-Za-z0-9_-]{8,64}$`）。
pub fn validate_request_id(request_id: &str) -> Result<(), GatewayError> {
    if request_id.len() < 8
        || request_id.len() > 64
        || !request_id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    {
        return Err(GatewayError::new(
            ERR_INVALID_TARGET,
            "request_id 格式无效（需 8–64 位字母/数字/下划线/连字符）",
        ));
    }
    Ok(())
}

/// 校验并构造白名单聊天请求体（≤ 256 KiB、≤ 32 条消息、仅白名单字段）。
pub fn build_whitelisted_chat_body(req: &ChatStartRequest) -> Result<Vec<u8>, GatewayError> {
    validate_request_id(&req.request_id)?;

    let model = req.model.trim();
    if model.is_empty()
        || model.len() > 256
        || model.chars().any(|c| c.is_control())
    {
        return Err(GatewayError::new(ERR_INVALID_TARGET, "模型名称无效"));
    }

    if req.messages.is_empty() || req.messages.len() > CHAT_REQ_MAX_MESSAGES {
        return Err(GatewayError::new(
            ERR_INVALID_TARGET,
            "消息数量必须为 1–32 条",
        ));
    }

    let mut clean_messages = Vec::with_capacity(req.messages.len());
    for msg in &req.messages {
        let role = msg.role.trim();
        if !matches!(role, "system" | "user" | "assistant") {
            return Err(GatewayError::new(ERR_INVALID_TARGET, "消息角色无效"));
        }
        clean_messages.push(serde_json::json!({
            "role": role,
            "content": msg.content,
        }));
    }

    let mut payload = serde_json::Map::new();
    payload.insert("model".to_string(), serde_json::Value::String(model.to_string()));
    payload.insert("messages".to_string(), serde_json::Value::Array(clean_messages));
    payload.insert("stream".to_string(), serde_json::Value::Bool(true));

    if let Some(t) = req.temperature {
        if !t.is_finite() || !(0.0..=2.0).contains(&t) {
            return Err(GatewayError::new(ERR_INVALID_TARGET, "temperature 超出有效范围"));
        }
        payload.insert("temperature".to_string(), serde_json::json!(t));
    }
    if let Some(max_tokens) = req.max_tokens {
        if max_tokens == 0 || max_tokens > 32_768 {
            return Err(GatewayError::new(ERR_INVALID_TARGET, "max_tokens 超出有效范围"));
        }
        payload.insert("max_tokens".to_string(), serde_json::json!(max_tokens));
    }
    if let Some(top_p) = req.top_p {
        if !top_p.is_finite() || !(0.0..=1.0).contains(&top_p) {
            return Err(GatewayError::new(ERR_INVALID_TARGET, "top_p 超出有效范围"));
        }
        payload.insert("top_p".to_string(), serde_json::json!(top_p));
    }

    let bytes = serde_json::to_vec(&serde_json::Value::Object(payload))
        .map_err(|_| GatewayError::new(ERR_INVALID_TARGET, "序列化聊天请求失败"))?;
    if bytes.len() > CHAT_REQ_MAX_BYTES {
        return Err(GatewayError::new(
            ERR_INVALID_TARGET,
            "聊天请求体超过 256 KiB 上限",
        ));
    }
    Ok(bytes)
}

/// 解析 OpenAI `/v1/models` 与 Ollama `/api/tags` 响应并去重截断至 200 项。
pub fn parse_models_payload(payload: &serde_json::Value) -> Result<Vec<String>, GatewayError> {
    let obj = payload
        .as_object()
        .ok_or_else(|| GatewayError::new(ERR_INVALID_RESPONSE, "本机网关响应格式无效"))?;
    let mut raw_names = Vec::new();
    if let Some(data) = obj.get("data").and_then(|v| v.as_array()) {
        for item in data {
            if let Some(id) = item.get("id").and_then(|v| v.as_str()) {
                raw_names.push(id);
            }
        }
    } else if let Some(models) = obj.get("models").and_then(|v| v.as_array()) {
        for item in models {
            if let Some(name) = item.get("name").and_then(|v| v.as_str()) {
                raw_names.push(name);
            } else if let Some(model) = item.get("model").and_then(|v| v.as_str()) {
                raw_names.push(model);
            }
        }
    } else {
        return Err(GatewayError::new(
            ERR_INVALID_RESPONSE,
            "本机网关缺少模型列表字段",
        ));
    }

    let mut seen = HashSet::new();
    let mut out = Vec::new();
    for name in raw_names {
        let clean = name.trim();
        if clean.is_empty() || !seen.insert(clean.to_string()) {
            continue;
        }
        out.push(clean.to_string());
        if out.len() >= MODELS_MAX_ITEMS {
            break;
        }
    }
    Ok(out)
}

/// 增量 UTF-8 解码器（跨任意网络块边界处理多字节字符，遇到非法序列立即报错）。
#[derive(Default)]
struct IncrementalUtf8Decoder {
    pending: Vec<u8>,
}

impl IncrementalUtf8Decoder {
    fn push(&mut self, bytes: &[u8]) -> Result<String, GatewayError> {
        let mut combined;
        let slice = if self.pending.is_empty() {
            bytes
        } else {
            combined = std::mem::take(&mut self.pending);
            combined.extend_from_slice(bytes);
            &combined
        };

        let mut out = String::new();
        if !slice.is_empty() {
            match std::str::from_utf8(slice) {
                Ok(valid) => {
                    out.push_str(valid);
                }
                Err(err) => {
                    let valid_up_to = err.valid_up_to();
                    if valid_up_to > 0 {
                        // Safety: valid_up_to boundary is guaranteed valid UTF-8.
                        out.push_str(
                            std::str::from_utf8(&slice[..valid_up_to]).map_err(|_| {
                                GatewayError::new(ERR_INVALID_RESPONSE, "本机网关返回非法 UTF-8")
                            })?,
                        );
                    }
                    if err.error_len().is_some() {
                        return Err(GatewayError::new(
                            ERR_INVALID_RESPONSE,
                            "本机网关返回非法 UTF-8 字节序列",
                        ));
                    }
                    // Trailing incomplete UTF-8 sequence (1..=3 bytes) saved for next chunk.
                    self.pending.extend_from_slice(&slice[valid_up_to..]);
                }
            }
        }
        Ok(out)
    }

    fn finish(&self) -> Result<(), GatewayError> {
        if !self.pending.is_empty() {
            return Err(GatewayError::new(
                ERR_INVALID_RESPONSE,
                "本机网关响应在多字节 UTF-8 字符中间截断",
            ));
        }
        Ok(())
    }
}

/// 上游 OpenAI-compatible SSE 增量解析器（P1-04）。
struct SseStreamParser {
    line_buf: String,
    event_name: Option<String>,
    data_lines: Vec<String>,
    current_frame_bytes: usize,
    saw_done: bool,
    finish_reason: Option<String>,
    accumulated_text: String,
    accumulated_chars: usize,
}

impl SseStreamParser {
    fn new() -> Self {
        Self {
            line_buf: String::new(),
            event_name: None,
            data_lines: Vec::new(),
            current_frame_bytes: 0,
            saw_done: false,
            finish_reason: None,
            accumulated_text: String::new(),
            accumulated_chars: 0,
        }
    }

    fn feed(&mut self, text: &str) -> Result<Vec<String>, GatewayError> {
        let mut deltas = Vec::new();
        for ch in text.chars() {
            if ch == '\n' {
                let mut line = std::mem::take(&mut self.line_buf);
                if line.ends_with('\r') {
                    line.pop();
                }
                if let Some(delta) = self.process_line(&line)? {
                    deltas.push(delta);
                }
                if self.saw_done {
                    break;
                }
            } else {
                self.line_buf.push(ch);
                if self.current_frame_bytes + self.line_buf.len() > CHAT_SSE_MAX_FRAME_BYTES {
                    return Err(GatewayError::new(
                        ERR_RESPONSE_TOO_LARGE,
                        "本机网关单条 SSE 帧超过 64 KiB 上限",
                    ));
                }
            }
        }
        Ok(deltas)
    }

    fn process_line(&mut self, line: &str) -> Result<Option<String>, GatewayError> {
        if line.is_empty() {
            return self.dispatch_frame();
        }
        if line.starts_with(':') {
            // SSE 注释行忽略，但计入单帧保护防止无限注释攻击
            self.current_frame_bytes += line.len() + 1;
            if self.current_frame_bytes > CHAT_SSE_MAX_FRAME_BYTES {
                return Err(GatewayError::new(
                    ERR_RESPONSE_TOO_LARGE,
                    "本机网关单条 SSE 帧超过 64 KiB 上限",
                ));
            }
            return Ok(None);
        }

        self.current_frame_bytes += line.len() + 1;
        if self.current_frame_bytes > CHAT_SSE_MAX_FRAME_BYTES {
            return Err(GatewayError::new(
                ERR_RESPONSE_TOO_LARGE,
                "本机网关单条 SSE 帧超过 64 KiB 上限",
            ));
        }

        let (field, raw_val) = match line.split_once(':') {
            Some((f, v)) => (f, v.strip_prefix(' ').unwrap_or(v)),
            None => (line, ""),
        };
        match field {
            "event" => {
                self.event_name = Some(raw_val.trim().to_string());
            }
            "data" => {
                self.data_lines.push(raw_val.to_string());
            }
            _ => {}
        }
        Ok(None)
    }

    fn dispatch_frame(&mut self) -> Result<Option<String>, GatewayError> {
        let ev = self.event_name.take();
        let data_lines = std::mem::take(&mut self.data_lines);
        self.current_frame_bytes = 0;

        if ev.as_deref() == Some("error") {
            return Err(GatewayError::new(
                ERR_INVALID_RESPONSE,
                "本机网关返回流式错误事件",
            ));
        }
        if data_lines.is_empty() {
            return Ok(None);
        }

        let payload_str = data_lines.join("\n");
        let trimmed = payload_str.trim();
        if trimmed == "[DONE]" {
            self.saw_done = true;
            return Ok(None);
        }

        let json_val: serde_json::Value = serde_json::from_str(trimmed).map_err(|_| {
            GatewayError::new(ERR_INVALID_RESPONSE, "本机网关返回畸形 SSE JSON 帧")
        })?;
        let obj = json_val.as_object().ok_or_else(|| {
            GatewayError::new(ERR_INVALID_RESPONSE, "本机网关 SSE 帧格式无效")
        })?;
        if obj.contains_key("error") {
            return Err(GatewayError::new(
                ERR_INVALID_RESPONSE,
                "本机网关上游报告生成错误",
            ));
        }

        let choices = obj
            .get("choices")
            .and_then(|v| v.as_array())
            .ok_or_else(|| {
                GatewayError::new(ERR_INVALID_RESPONSE, "本机网关 SSE 帧缺少 choices 字段")
            })?;
        if choices.is_empty() {
            // OpenAI usage-only 末尾帧：合法但不产出有效文本
            return Ok(None);
        }

        let first = &choices[0];
        if let Some(reason) = first.get("finish_reason").and_then(|v| v.as_str()) {
            if !reason.trim().is_empty() {
                self.finish_reason = Some(reason.to_string());
            }
        }

        if let Some(content) = first
            .get("delta")
            .and_then(|d| d.get("content"))
            .and_then(|c| c.as_str())
        {
            if !content.is_empty() {
                let delta_chars = content.chars().count();
                if self.accumulated_chars + delta_chars > CHAT_ANSWER_MAX_CHARS {
                    return Err(GatewayError::new(
                        ERR_RESPONSE_TOO_LARGE,
                        "本机模型输出超过 4000 字符上限，已中止以保护引用完整",
                    ));
                }
                self.accumulated_chars += delta_chars;
                self.accumulated_text.push_str(content);
                return Ok(Some(content.to_string()));
            }
        }
        Ok(None)
    }

    fn finish_eof(mut self) -> Result<(String, Option<String>), GatewayError> {
        if !self.line_buf.is_empty() {
            let mut line = std::mem::take(&mut self.line_buf);
            if line.ends_with('\r') {
                line.pop();
            }
            let _ = self.process_line(&line)?;
        }
        if !self.data_lines.is_empty() || self.event_name.is_some() {
            let _ = self.dispatch_frame()?;
        }

        // P1-04 空流与意外 EOF 终态铁律
        let properly_terminated = self.saw_done || self.finish_reason.is_some();
        if !properly_terminated {
            return Err(GatewayError::new(
                ERR_INVALID_RESPONSE,
                "本机网关流式响应提前中断，未收到正常终止信号",
            ));
        }
        if self.accumulated_text.trim().is_empty() {
            return Err(GatewayError::new(
                ERR_INVALID_RESPONSE,
                "本机网关返回空内容，未生成有效回答",
            ));
        }
        Ok((self.accumulated_text, self.finish_reason))
    }
}

struct ActiveStreamHandle {
    cancel_tx: Option<oneshot::Sender<()>>,
}

/// 并发受限的本机网关管理器。
pub struct LocalGatewayManager {
    client: reqwest::Client,
    timeouts: GatewayTimeouts,
    active: Arc<Mutex<HashMap<String, ActiveStreamHandle>>>,
}

impl LocalGatewayManager {
    pub fn new() -> Self {
        Self::with_timeouts(GatewayTimeouts::default())
    }

    pub fn with_timeouts(timeouts: GatewayTimeouts) -> Self {
        let client = reqwest::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .no_proxy()
            .connect_timeout(timeouts.connect)
            .build()
            .expect("failed to build loopback reqwest client");
        Self {
            client,
            timeouts,
            active: Arc::new(Mutex::new(HashMap::new())),
        }
    }

    /// 生产 IPC 入口：只接受强类型 `GatewayPreset` + `LoopbackHost`。
    pub async fn list_models(
        &self,
        req: ListModelsRequest,
    ) -> Result<ListModelsResponse, GatewayError> {
        let target = LoopbackTarget::from_preset(req.preset, req.loopback_host);
        self.list_models_at(target).await
    }

    /// 内部/测试入口：连接指定已校验的 `LoopbackTarget`。
    pub async fn list_models_at(
        &self,
        target: LoopbackTarget,
    ) -> Result<ListModelsResponse, GatewayError> {
        let models_url = target.models_url();
        let started = Instant::now();
        match self
            .fetch_json_with_cap(&models_url, self.timeouts.models_total)
            .await
        {
            Ok((status, payload)) if status.is_success() => {
                let models = parse_models_payload(&payload)?;
                Ok(ListModelsResponse {
                    models,
                    endpoint_used: "/v1/models".to_string(),
                })
            }
            Ok((status, _)) if status.as_u16() == 404 && target.preset == GatewayPreset::Ollama => {
                let remaining = self
                    .timeouts
                    .models_total
                    .saturating_sub(started.elapsed());
                if remaining.is_zero() {
                    return Err(GatewayError::new(ERR_TIMEOUT, "读取本机模型列表超时"));
                }
                let tags_url = target.ollama_tags_url();
                let (tag_status, payload) =
                    self.fetch_json_with_cap(&tags_url, remaining).await?;
                if !tag_status.is_success() {
                    return Err(GatewayError::new(
                        ERR_INVALID_RESPONSE,
                        "本机网关模型列表接口返回错误状态",
                    ));
                }
                let models = parse_models_payload(&payload)?;
                Ok(ListModelsResponse {
                    models,
                    endpoint_used: "/api/tags".to_string(),
                })
            }
            Ok(_) => Err(GatewayError::new(
                ERR_INVALID_RESPONSE,
                "本机网关模型列表接口返回错误状态",
            )),
            Err(err) => Err(err),
        }
    }

    async fn fetch_json_with_cap(
        &self,
        url: &str,
        total_timeout: Duration,
    ) -> Result<(reqwest::StatusCode, serde_json::Value), GatewayError> {
        let deadline = Instant::now() + total_timeout;
        let response = tokio::time::timeout_at(deadline, self.client.get(url).send())
            .await
            .map_err(|_| GatewayError::new(ERR_TIMEOUT, "连接本机网关超时"))?
            .map_err(|err| {
                if err.is_timeout() {
                    GatewayError::new(ERR_TIMEOUT, "连接本机网关超时")
                } else {
                    GatewayError::new(ERR_UNREACHABLE, "无法连接本机模型服务，请检查服务是否已启动")
                }
            })?;

        let status = response.status();
        if status.is_redirection() {
            return Err(GatewayError::new(
                ERR_REDIRECT_BLOCKED,
                "本机网关尝试重定向，已按安全策略拦截",
            ));
        }

        if let Some(len) = response.content_length() {
            if len as usize > MODELS_MAX_BYTES {
                return Err(GatewayError::new(
                    ERR_RESPONSE_TOO_LARGE,
                    "本机网关模型列表响应超过 1 MiB 上限",
                ));
            }
        }

        if !status.is_success() {
            return Ok((status, serde_json::Value::Null));
        }

        let mut stream = response.bytes_stream();
        let mut buf = Vec::new();
        while let Some(chunk_res) = tokio::time::timeout_at(deadline, stream.next())
            .await
            .map_err(|_| GatewayError::new(ERR_TIMEOUT, "读取本机模型列表超时"))?
        {
            let chunk = chunk_res.map_err(|_| {
                GatewayError::new(ERR_INVALID_RESPONSE, "读取本机网关响应流失败")
            })?;
            if buf.len() + chunk.len() > MODELS_MAX_BYTES {
                return Err(GatewayError::new(
                    ERR_RESPONSE_TOO_LARGE,
                    "本机网关模型列表响应超过 1 MiB 上限",
                ));
            }
            buf.extend_from_slice(&chunk);
        }

        let parsed: serde_json::Value = serde_json::from_slice(&buf).map_err(|_| {
            GatewayError::new(ERR_INVALID_RESPONSE, "本机网关返回非 JSON 响应")
        })?;
        Ok((status, parsed))
    }

    /// 生产 IPC 入口：启动本机流式聊天，通过回调 `emit` 向 `main` 窗口推送有界事件。
    pub async fn start_chat<F>(
        &self,
        req: ChatStartRequest,
        emit: F,
    ) -> Result<ChatStartResponse, GatewayError>
    where
        F: Fn(GatewayStreamEvent) + Send + Sync + 'static,
    {
        let target = LoopbackTarget::from_preset(req.preset, req.loopback_host);
        self.start_chat_at(target, req, CHAT_CHANNEL_SLOTS, CHAT_BACKPRESSURE_BYTE_BUDGET, emit)
            .await
    }

    /// 内部/测试入口：允许指定 `LoopbackTarget` 与背压预算以验证双界背压触发。
    pub async fn start_chat_at<F>(
        &self,
        target: LoopbackTarget,
        req: ChatStartRequest,
        channel_slots: usize,
        byte_budget_cap: usize,
        emit: F,
    ) -> Result<ChatStartResponse, GatewayError>
    where
        F: Fn(GatewayStreamEvent) + Send + Sync + 'static,
    {
        let body = build_whitelisted_chat_body(&req)?;
        let request_id = req.request_id.clone();

        let (cancel_tx, cancel_rx) = oneshot::channel::<()>();
        {
            let mut active = self.active.lock().await;
            if active.contains_key(&request_id) {
                return Err(GatewayError::new(
                    ERR_INVALID_TARGET,
                    "重复的 request_id，拒绝覆盖活跃流",
                ));
            }
            if active.len() >= CHAT_MAX_CONCURRENT {
                return Err(GatewayError::new(
                    ERR_BACKPRESSURE,
                    "同时进行的本机模型流已达上限（最多 2 路）",
                ));
            }
            active.insert(
                request_id.clone(),
                ActiveStreamHandle {
                    cancel_tx: Some(cancel_tx),
                },
            );
        }

        let client = self.client.clone();
        let timeouts = self.timeouts;
        let active_map = Arc::clone(&self.active);
        let url = target.chat_completions_url();
        let emit = Arc::new(emit);

        // 双界背压（P2-13）：
        // 1) mpsc::channel(channel_slots) 限制最大消息槽位数（默认 64）；
        // 2) Semaphore(byte_budget_cap) 限制在途 UTF-8 字节窗口（默认 256 KiB）。
        let (chunk_tx, mut chunk_rx) = mpsc::channel::<QueuedChunk>(channel_slots.max(1));
        let byte_semaphore = Arc::new(Semaphore::new(byte_budget_cap.max(1)));
        let (terminal_tx, terminal_rx) = oneshot::channel::<GatewayStreamEvent>();

        // 派发消费者任务：按序向前端 emit chunk，最后保证恰好 emit 一个终态事件（done 或 error）。
        let emit_consumer = Arc::clone(&emit);
        tokio::spawn(async move {
            while let Some(queued) = chunk_rx.recv().await {
                emit_consumer(GatewayStreamEvent::Chunk(queued.payload));
                drop(queued._permit);
            }
            if let Ok(terminal) = terminal_rx.await {
                emit_consumer(terminal);
            }
        });

        let req_id_for_task = request_id.clone();
        tokio::spawn(async move {
            let result = run_chat_stream(
                client,
                url,
                body,
                req_id_for_task.clone(),
                timeouts,
                cancel_rx,
                chunk_tx,
                byte_semaphore,
            )
            .await;

            // 先释放活跃表句柄，再发出唯一终态事件
            {
                let mut active = active_map.lock().await;
                active.remove(&req_id_for_task);
            }

            let terminal = match result {
                Ok((text, finish_reason)) => GatewayStreamEvent::Done(GatewayDonePayload {
                    request_id: req_id_for_task,
                    text,
                    finish_reason,
                }),
                Err(err) => GatewayStreamEvent::Error(GatewayErrorPayload {
                    request_id: req_id_for_task,
                    code: err.code,
                    message: err.message,
                }),
            };
            let _ = terminal_tx.send(terminal);
        });

        Ok(ChatStartResponse { accepted: true })
    }

    /// 幂等取消：重复 cancel 或不存在的 request_id 均不报错。
    pub async fn cancel(&self, request_id: &str) -> Result<ChatCancelResponse, GatewayError> {
        validate_request_id(request_id)?;
        let mut active = self.active.lock().await;
        if let Some(mut handle) = active.remove(request_id) {
            if let Some(tx) = handle.cancel_tx.take() {
                let _ = tx.send(());
            }
            return Ok(ChatCancelResponse { cancelled: true });
        }
        Ok(ChatCancelResponse { cancelled: false })
    }

    /// 退出或账号切换时取消全部活跃本机流。
    pub async fn cancel_all(&self) {
        let mut active = self.active.lock().await;
        for (_, mut handle) in active.drain() {
            if let Some(tx) = handle.cancel_tx.take() {
                let _ = tx.send(());
            }
        }
    }
}

impl Default for LocalGatewayManager {
    fn default() -> Self {
        Self::new()
    }
}

#[allow(clippy::too_many_arguments)]
async fn run_chat_stream(
    client: reqwest::Client,
    url: String,
    body: Vec<u8>,
    request_id: String,
    timeouts: GatewayTimeouts,
    mut cancel_rx: oneshot::Receiver<()>,
    chunk_tx: mpsc::Sender<QueuedChunk>,
    byte_semaphore: Arc<Semaphore>,
) -> Result<(String, Option<String>), GatewayError> {
    let total_deadline = Instant::now() + timeouts.chat_total;

    let send_fut = client
        .post(&url)
        .header("Content-Type", "application/json")
        .header("Accept", "text/event-stream")
        .body(body)
        .send();

    let first_byte_deadline = std::cmp::min(Instant::now() + timeouts.chat_first_byte, total_deadline);

    let response = tokio::select! {
        biased;
        _ = &mut cancel_rx => {
            return Err(GatewayError::new(ERR_CANCELLED, "本机模型生成已取消"));
        }
        res = tokio::time::timeout_at(first_byte_deadline, send_fut) => {
            res.map_err(|_| GatewayError::new(ERR_TIMEOUT, "等待本机模型首字节超时"))?
                .map_err(|err| {
                    if err.is_timeout() {
                        GatewayError::new(ERR_TIMEOUT, "连接本机模型超时")
                    } else {
                        GatewayError::new(ERR_UNREACHABLE, "无法连接本机模型服务")
                    }
                })?
        }
    };

    let status = response.status();
    if status.is_redirection() {
        return Err(GatewayError::new(
            ERR_REDIRECT_BLOCKED,
            "本机网关尝试重定向，已拦截",
        ));
    }
    if !status.is_success() {
        return Err(GatewayError::new(
            ERR_INVALID_RESPONSE,
            "本机模型服务返回错误状态",
        ));
    }

    let mut stream = response.bytes_stream();
    let mut utf8 = IncrementalUtf8Decoder::default();
    let mut sse = SseStreamParser::new();
    let mut total_bytes = 0usize;

    loop {
        let idle_deadline = std::cmp::min(Instant::now() + timeouts.chat_idle, total_deadline);
        let next_chunk = tokio::select! {
            biased;
            _ = &mut cancel_rx => {
                return Err(GatewayError::new(ERR_CANCELLED, "本机模型生成已取消"));
            }
            res = tokio::time::timeout_at(idle_deadline, stream.next()) => {
                res.map_err(|_| GatewayError::new(ERR_TIMEOUT, "本机模型流式输出超时"))?
            }
        };

        let Some(chunk_res) = next_chunk else {
            break;
        };
        let chunk = chunk_res.map_err(|_| {
            GatewayError::new(ERR_INVALID_RESPONSE, "读取本机模型响应流失败")
        })?;

        total_bytes += chunk.len();
        if total_bytes > CHAT_STREAM_MAX_BYTES {
            return Err(GatewayError::new(
                ERR_RESPONSE_TOO_LARGE,
                "本机模型流式响应超过 1 MiB 上限",
            ));
        }

        let decoded = utf8.push(&chunk)?;
        let deltas = sse.feed(&decoded)?;
        for delta in deltas {
            let cost = (delta.len().max(1)) as u32;
            let permit = byte_semaphore
                .clone()
                .try_acquire_many_owned(cost)
                .map_err(|_| {
                    GatewayError::new(
                        ERR_BACKPRESSURE,
                        "本机流式输出超过 256 KiB 背压窗口，已中止",
                    )
                })?;
            let queued = QueuedChunk {
                payload: GatewayChunkPayload {
                    request_id: request_id.clone(),
                    delta,
                },
                _permit: permit,
            };
            chunk_tx.try_send(queued).map_err(|_| {
                GatewayError::new(
                    ERR_BACKPRESSURE,
                    "本机流式事件队列超过 64 条上限，已中止",
                )
            })?;
        }

        if sse.saw_done {
            break;
        }
    }

    utf8.finish()?;
    sse.finish_eof()
}
