//! 编译期 API Base 校验、规范化与桌面轻量元数据（不含任何 Token 或用户敏感信息）。

use serde::{Deserialize, Serialize};
use std::fs;
use std::net::IpAddr;
use std::path::{Path, PathBuf};
use url::{Host, Url};

pub const APP_IDENTIFIER: &str = "com.yujie.campus";
pub const DESKTOP_META_FILE: &str = "desktop-meta.json";
pub const GLOBAL_SHORTCUT_ACCEL: &str = "Alt+Space";

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ConfigError {
    pub code: String,
    pub message: String,
}

impl ConfigError {
    fn invalid(message: impl Into<String>) -> Self {
        Self {
            code: "INVALID_API_ORIGIN".to_string(),
            message: message.into(),
        }
    }
}

/// 编译期验收模式开关：仅在非发布本地验收构建时由构建入口显式置为 "1"。
pub fn is_acceptance_loopback_http_enabled() -> bool {
    matches!(
        option_env!("CAMPUS_ACCEPTANCE_ALLOW_LOOPBACK_HTTP"),
        Some("1") | Some("true") | Some("TRUE")
    )
}

/// 允许 HTTP loopback API Origin 的唯一条件：Debug 构建或编译期显式验收构建。
/// Release 正式构建永不读取运行时环境变量绕过 HTTPS 限制（D3）。
pub fn allow_loopback_http_api() -> bool {
    cfg!(debug_assertions) || is_acceptance_loopback_http_enabled()
}

/// 读取编译期绑定的规范化 API Origin（D1 / P1-06）。
/// 优先使用 `prepare-tauri-config.mjs` 注入的 `CAMPUS_API_BASE_ORIGIN`，其次 `VITE_API_BASE_URL`。
pub fn compile_time_api_origin() -> Option<String> {
    let raw = option_env!("CAMPUS_API_BASE_ORIGIN")
        .filter(|v| !v.trim().is_empty())
        .or_else(|| option_env!("VITE_API_BASE_URL").filter(|v| !v.trim().is_empty()))?;
    validate_and_normalize_api_origin(raw, allow_loopback_http_api()).ok()
}

/// 严格校验并规范化 API Base Origin（D2 / P2-02）：
/// - 使用 `url::Url` + 显式控制字符/空白/userinfo/query/fragment/路径/尾点/非标准 IPv4 检查；
/// - 统一小写、IDNA Punycode、剥离默认端口（https:443 / http:80）、无尾斜杠。
pub fn validate_and_normalize_api_origin(
    raw: &str,
    allow_loopback_http: bool,
) -> Result<String, ConfigError> {
    if raw.is_empty() {
        return Err(ConfigError::invalid("API Base 不能为空"));
    }
    if raw
        .chars()
        .any(|c| c.is_whitespace() || c.is_control() || c == '\u{007f}')
    {
        return Err(ConfigError::invalid("API Base 不得包含空白或控制字符"));
    }
    if raw.contains('?') || raw.contains('#') || raw.contains('\\') || raw.contains('@') {
        return Err(ConfigError::invalid(
            "API Base 不得包含 userinfo、查询参数、锚点或反斜杠",
        ));
    }

    let scheme_sep = raw
        .find("://")
        .ok_or_else(|| ConfigError::invalid("API Base 必须为绝对 URL"))?;
    let raw_scheme = raw[..scheme_sep].to_ascii_lowercase();
    let after_scheme = &raw[scheme_sep + 3..];
    if after_scheme.is_empty() {
        return Err(ConfigError::invalid("API Base 缺少主机名"));
    }

    // D2: API Base 仅表示 Origin；最多允许一个末尾斜杠，拒绝任意子路径或双斜杠。
    let raw_authority = match after_scheme.find('/') {
        None => after_scheme,
        Some(idx) if idx == after_scheme.len() - 1 => &after_scheme[..idx],
        Some(_) => {
            return Err(ConfigError::invalid(
                "API Base 仅允许纯 Origin，不支持子路径前缀",
            ));
        }
    };
    if raw_authority.is_empty() {
        return Err(ConfigError::invalid("API Base 缺少主机名"));
    }

    let (raw_host, raw_port_opt) = split_raw_authority(raw_authority)?;
    if raw_host.contains('*') || raw_host.ends_with('.') {
        return Err(ConfigError::invalid("API Base 主机名不得包含通配符或尾点"));
    }

    let parsed = Url::parse(raw).map_err(|_| ConfigError::invalid("无法解析 API Base"))?;
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err(ConfigError::invalid("API Base 不得包含用户名或密码"));
    }
    if parsed.query().is_some() || parsed.fragment().is_some() {
        return Err(ConfigError::invalid("API Base 不得包含查询参数或锚点"));
    }
    if parsed.path() != "" && parsed.path() != "/" {
        return Err(ConfigError::invalid("API Base 不得包含子路径"));
    }

    let host = parsed
        .host()
        .ok_or_else(|| ConfigError::invalid("API Base 缺少有效主机名"))?;

    // 拒绝非标准 IPv4（如十进制整数、十六进制、八进制 shorthand 被 Url 自动归一化）。
    if let Host::Ipv4(ipv4) = &host {
        if raw_host != ipv4.to_string() {
            return Err(ConfigError::invalid("API Base 拒绝非标准 IPv4 写法"));
        }
    }

    let normalized_host = match &host {
        Host::Domain(domain) => {
            if domain.is_empty() || domain.ends_with('.') {
                return Err(ConfigError::invalid("API Base 域名无效"));
            }
            domain.to_ascii_lowercase()
        }
        Host::Ipv4(ipv4) => ipv4.to_string(),
        Host::Ipv6(ipv6) => format!("[{ipv6}]"),
    };

    let explicit_port = match raw_port_opt {
        Some(p_str) => {
            if !p_str.bytes().all(|b| b.is_ascii_digit()) {
                return Err(ConfigError::invalid("API Base 端口必须为整数"));
            }
            let port: u16 = p_str
                .parse()
                .map_err(|_| ConfigError::invalid("API Base 端口超出 1..=65535"))?;
            if port == 0 {
                return Err(ConfigError::invalid("API Base 端口必须大于 0"));
            }
            Some(port)
        }
        None => None,
    };

    match raw_scheme.as_str() {
        "https" => {
            let port_part = match explicit_port {
                Some(443) | None => String::new(),
                Some(p) => format!(":{p}"),
            };
            Ok(format!("https://{normalized_host}{port_part}"))
        }
        "http" => {
            if !allow_loopback_http {
                return Err(ConfigError::invalid(
                    "Release 构建仅允许 https:// API Origin，禁止 http://",
                ));
            }
            let is_loopback_host = match &host {
                Host::Domain(d) => d.eq_ignore_ascii_case("localhost"),
                Host::Ipv4(ip) => *ip == std::net::Ipv4Addr::LOCALHOST,
                Host::Ipv6(ip) => *ip == std::net::Ipv6Addr::LOCALHOST,
            };
            if !is_loopback_host {
                return Err(ConfigError::invalid(
                    "HTTP API Origin 仅允许本机回环地址 (127.0.0.1 / localhost / [::1])",
                ));
            }
            let port = explicit_port
                .ok_or_else(|| ConfigError::invalid("HTTP 本机回环 API Origin 必须显式指定端口"))?;
            let port_part = if port == 80 {
                String::new()
            } else {
                format!(":{port}")
            };
            Ok(format!("http://{normalized_host}{port_part}"))
        }
        _ => Err(ConfigError::invalid("API Base 仅支持 https://（开发/验收支持本机 http://）")),
    }
}

fn split_raw_authority(authority: &str) -> Result<(&str, Option<&str>), ConfigError> {
    if let Some(rest) = authority.strip_prefix('[') {
        let close = rest
            .find(']')
            .ok_or_else(|| ConfigError::invalid("IPv6 地址缺少右括号"))?;
        let ipv6_inner = &rest[..close];
        if ipv6_inner.parse::<IpAddr>().is_err() {
            return Err(ConfigError::invalid("IPv6 地址格式无效"));
        }
        let after = &rest[close + 1..];
        if after.is_empty() {
            Ok((&authority[..close + 2], None))
        } else if let Some(port) = after.strip_prefix(':') {
            if port.is_empty() {
                return Err(ConfigError::invalid("端口号不能为空"));
            }
            Ok((&authority[..close + 2], Some(port)))
        } else {
            Err(ConfigError::invalid("IPv6 authority 格式无效"))
        }
    } else {
        match authority.split_once(':') {
            None => Ok((authority, None)),
            Some((h, p)) => {
                if h.is_empty() || p.is_empty() || p.contains(':') {
                    return Err(ConfigError::invalid("主机与端口格式无效"));
                }
                Ok((h, Some(p)))
            }
        }
    }
}

/// 桌面元数据文件：仅保存规范化 Origin 列表与上次活跃 Origin，绝不含 Token 或业务数据（P2-11）。
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct DesktopMetadata {
    #[serde(default)]
    pub last_api_origin: Option<String>,
    #[serde(default)]
    pub known_origins: Vec<String>,
}

pub fn resolve_app_data_dir() -> PathBuf {
    if let Ok(appdata) = std::env::var("APPDATA") {
        if !appdata.trim().is_empty() {
            return PathBuf::from(appdata).join(APP_IDENTIFIER);
        }
    }
    std::env::temp_dir().join(APP_IDENTIFIER)
}

pub fn load_metadata(app_data_dir: &Path) -> DesktopMetadata {
    let path = app_data_dir.join(DESKTOP_META_FILE);
    let Ok(text) = fs::read_to_string(&path) else {
        return DesktopMetadata::default();
    };
    serde_json::from_str::<DesktopMetadata>(&text).unwrap_or_default()
}

pub fn save_metadata(app_data_dir: &Path, meta: &DesktopMetadata) -> Result<(), String> {
    fs::create_dir_all(app_data_dir).map_err(|_| "创建桌面配置目录失败".to_string())?;
    let path = app_data_dir.join(DESKTOP_META_FILE);
    let payload =
        serde_json::to_string_pretty(meta).map_err(|_| "序列化桌面配置失败".to_string())?;
    fs::write(&path, payload).map_err(|_| "写入桌面配置失败".to_string())
}

pub fn record_known_origin(app_data_dir: &Path, normalized_origin: &str) -> Result<(), String> {
    let mut meta = load_metadata(app_data_dir);
    if !meta.known_origins.iter().any(|o| o == normalized_origin) {
        meta.known_origins.push(normalized_origin.to_string());
    }
    meta.last_api_origin = Some(normalized_origin.to_string());
    save_metadata(app_data_dir, &meta)
}

pub fn clear_known_origins(app_data_dir: &Path) -> Result<(), String> {
    let mut meta = load_metadata(app_data_dir);
    meta.known_origins.clear();
    meta.last_api_origin = None;
    save_metadata(app_data_dir, &meta)
}

/// 检查当前编译期 Origin 是否与上次活跃 Origin 发生变化（单活跃 Realm 隔离）。
pub fn detect_and_update_realm(
    app_data_dir: &Path,
    current_origin: Option<&str>,
) -> (bool, Option<String>) {
    let mut meta = load_metadata(app_data_dir);
    let prev = meta.last_api_origin.clone();
    let changed = match (&prev, current_origin) {
        (Some(p), Some(c)) => p != c,
        _ => false,
    };
    if let Some(c) = current_origin {
        if meta.last_api_origin.as_deref() != Some(c) {
            meta.last_api_origin = Some(c.to_string());
            let _ = save_metadata(app_data_dir, &meta);
        }
    }
    (changed, if changed { prev } else { None })
}

/// `desktop_get_runtime_config` 返回的只读运行时配置（绝不含 Token）。
#[derive(Debug, Clone, Serialize)]
pub struct RuntimeConfig {
    pub api_origin: Option<String>,
    pub mode: String,
    pub acceptance_build: bool,
    pub desktop_origin: String,
    pub realm_changed: bool,
    pub previous_api_origin: Option<String>,
    pub global_shortcut: String,
    pub shortcut_registered: bool,
    pub app_version: String,
}

impl RuntimeConfig {
    pub fn build(
        api_origin: Option<String>,
        realm_changed: bool,
        previous_api_origin: Option<String>,
        shortcut_registered: bool,
    ) -> Self {
        let acceptance_build = is_acceptance_loopback_http_enabled();
        let mode = if api_origin.is_none() {
            "unconfigured".to_string()
        } else if cfg!(debug_assertions) {
            "development".to_string()
        } else if acceptance_build {
            "acceptance".to_string()
        } else {
            "production".to_string()
        };
        let desktop_origin = if cfg!(debug_assertions) {
            "http://127.0.0.1:5173".to_string()
        } else {
            "http://tauri.localhost".to_string()
        };
        Self {
            api_origin,
            mode,
            acceptance_build,
            desktop_origin,
            realm_changed,
            previous_api_origin,
            global_shortcut: GLOBAL_SHORTCUT_ACCEL.to_string(),
            shortcut_registered,
            app_version: env!("CARGO_PKG_VERSION").to_string(),
        }
    }
}

/// 校验主窗口导航目标是否合法（P2-01）：仅允许 `http://tauri.localhost` 与 Debug `http://127.0.0.1:5173`。
pub fn is_allowed_main_navigation(url: &Url) -> bool {
    let scheme = url.scheme();
    let host = url.host_str().unwrap_or("");
    let port = url.port_or_known_default();

    if scheme == "http" && host.eq_ignore_ascii_case("tauri.localhost") && port == Some(80) {
        return true;
    }
    if cfg!(debug_assertions)
        && scheme == "http"
        && host == "127.0.0.1"
        && port == Some(5173)
    {
        return true;
    }
    false
}

/// 脱敏展示被拦截的外链（保留 scheme/host/path，剥离 userinfo 与过长查询串）。
pub fn sanitize_blocked_url(url: &Url) -> String {
    let mut sanitized = url.clone();
    let _ = sanitized.set_username("");
    let _ = sanitized.set_password(None);
    let text = sanitized.to_string();
    if text.chars().count() > 240 {
        let head: String = text.chars().take(240).collect();
        format!("{head}…")
    } else {
        text
    }
}
