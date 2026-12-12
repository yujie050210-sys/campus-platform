//! 桌面原生能力：系统托盘、Rust 统一后台定时调度（番茄 + 课前 15m + DDL）、
//! 内部原生通知限流与去重（非 IPC）、全局快捷键 `Alt+Space`、自动更新只读 Stub。

use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::menu::{MenuBuilder, MenuItem, MenuItemBuilder, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIcon, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, Wry};
use tauri_plugin_notification::NotificationExt;

pub const REMINDERS_MAX_ITEMS: usize = 200;
pub const REMINDERS_MAX_PAYLOAD_BYTES: usize = 262_144;
pub const REMINDERS_RATE_LIMITED_MAX_QUEUE: usize = 64;
pub const REMINDER_TITLE_MAX_CHARS: usize = 120;
pub const REMINDER_BODY_MAX_CHARS: usize = 300;
pub const REMINDER_DEDUP_KEY_MAX_LEN: usize = 128;
pub const REMINDER_ROUTE_MAX_LEN: usize = 128;
pub const REMINDER_PAST_JITTER_MS: i64 = 60_000;
pub const REMINDER_FUTURE_WINDOW_MS: i64 = 48 * 3_600 * 1_000;
pub const NOTIFY_COOLDOWN_SECS: u64 = 30 * 60;
pub const NOTIFY_RATE_PER_SEC: f64 = 2.0;
pub const NOTIFY_RATE_BURST: f64 = 4.0;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct DesktopError {
    pub code: String,
    pub message: String,
}

impl DesktopError {
    pub fn invalid_reminders(message: impl Into<String>) -> Self {
        Self {
            code: "REMINDERS_INVALID_INPUT".to_string(),
            message: message.into(),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FocusPhase {
    Idle,
    Running,
    Paused,
    Break,
}

/// 番茄钟托盘同步载荷：仅传状态与秒数，不传敏感课程/用户文本（§6）。
#[derive(Debug, Clone, Deserialize)]
pub struct TrayFocusRequest {
    pub phase: FocusPhase,
    #[serde(default)]
    pub remaining_seconds: u32,
    #[serde(default)]
    pub ends_at_ms: Option<i64>,
    #[serde(default)]
    pub session_key: Option<String>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct TrayFocusResponse {
    pub updated: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ReminderKind {
    ClassSoon,
    DdlDue,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReminderDescriptorInput {
    pub dedup_key: String,
    pub kind: ReminderKind,
    pub due_at_ms: i64,
    pub title: String,
    pub body: String,
    #[serde(default)]
    pub route_path: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RemindersSyncRequest {
    pub items: Vec<ReminderDescriptorInput>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct RemindersSyncResponse {
    pub accepted: usize,
    pub rejected: usize,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct UpdateStatusResponse {
    pub enabled: bool,
    pub status: String,
    pub current_version: String,
}

#[derive(Debug, Clone)]
pub struct ValidatedReminder {
    pub dedup_key: String,
    pub kind: ReminderKind,
    pub due_at_ms: i64,
    pub title: String,
    pub body: String,
    pub route_path: Option<String>,
}

pub fn now_epoch_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

/// 校验站内路由白名单（拒绝 `//`、反斜杠、scheme `:`、控制字符）。
pub fn is_safe_internal_route(path: &str) -> bool {
    let trimmed = path.trim();
    if trimmed.is_empty()
        || trimmed.len() > REMINDER_ROUTE_MAX_LEN
        || !trimmed.starts_with('/')
        || trimmed.starts_with("//")
        || trimmed.contains('\\')
        || trimmed.contains(':')
        || trimmed
            .chars()
            .any(|c| c.is_control() || c == '\u{007f}')
    {
        return false;
    }
    true
}

pub fn is_valid_dedup_key(key: &str) -> bool {
    !key.is_empty()
        && key.len() <= REMINDER_DEDUP_KEY_MAX_LEN
        && key
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b':' | b'.' | b'_' | b'-'))
}

fn has_control_chars(s: &str) -> bool {
    s.chars().any(|c| c.is_control() || c == '\u{007f}')
}

/// 严格校验 `desktop_reminders_sync` 输入上限（P2-07）：
/// 整批超 200 项或超 256 KiB 直接整批拒绝；单项不合格则剔除并计入 `rejected`。
pub fn validate_reminders_batch(
    req: &RemindersSyncRequest,
    now_ms: i64,
) -> Result<(Vec<ValidatedReminder>, usize), DesktopError> {
    if req.items.len() > REMINDERS_MAX_ITEMS {
        return Err(DesktopError::invalid_reminders(
            "提醒条目数量超过 200 项上限",
        ));
    }
    let serialized = serde_json::to_vec(req)
        .map_err(|_| DesktopError::invalid_reminders("提醒同步数据无法序列化"))?;
    if serialized.len() > REMINDERS_MAX_PAYLOAD_BYTES {
        return Err(DesktopError::invalid_reminders(
            "提醒同步载荷超过 256 KiB 上限",
        ));
    }

    let min_due = now_ms.saturating_sub(REMINDER_PAST_JITTER_MS);
    let max_due = now_ms.saturating_add(REMINDER_FUTURE_WINDOW_MS);

    let mut seen_keys = HashSet::new();
    let mut accepted = Vec::new();
    let mut rejected = 0usize;

    for item in &req.items {
        let title = item.title.trim();
        let body = item.body.trim();
        let dedup = item.dedup_key.trim();

        let title_ok = !title.is_empty()
            && title.chars().count() <= REMINDER_TITLE_MAX_CHARS
            && !has_control_chars(title);
        let body_ok = !body.is_empty()
            && body.chars().count() <= REMINDER_BODY_MAX_CHARS
            && !has_control_chars(body);
        let key_ok = is_valid_dedup_key(dedup);
        let due_ok = item.due_at_ms >= min_due && item.due_at_ms <= max_due;
        let route_ok = match &item.route_path {
            None => true,
            Some(r) => is_safe_internal_route(r),
        };

        if !title_ok || !body_ok || !key_ok || !due_ok || !route_ok {
            rejected += 1;
            continue;
        }
        if !seen_keys.insert(dedup.to_string()) {
            continue;
        }

        accepted.push(ValidatedReminder {
            dedup_key: dedup.to_string(),
            kind: item.kind,
            due_at_ms: item.due_at_ms,
            title: title.to_string(),
            body: body.to_string(),
            route_path: item.route_path.as_ref().map(|r| r.trim().to_string()),
        });
    }

    Ok((accepted, rejected))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GateDecision {
    Allowed,
    CooldownDedup,
    RateLimited,
}

/// 令牌桶限流（≤ 2/s，突发 4）+ 30 分钟内存 `dedup_key` 冷却表。
pub struct NotificationGate {
    tokens: f64,
    last_refill: Instant,
    cooldowns: HashMap<String, Instant>,
    cooldown_window: Duration,
}

impl NotificationGate {
    pub fn new() -> Self {
        Self::with_cooldown(Duration::from_secs(NOTIFY_COOLDOWN_SECS))
    }

    pub fn with_cooldown(cooldown_window: Duration) -> Self {
        Self {
            tokens: NOTIFY_RATE_BURST,
            last_refill: Instant::now(),
            cooldowns: HashMap::new(),
            cooldown_window,
        }
    }

    /// 评估发送许可：区分 30 分钟去重命中（可丢弃）与 2/s 突发 4 限流命中（保留待下一 tick 重试）。
    pub fn evaluate(&mut self, dedup_key: &str, now: Instant) -> GateDecision {
        self.cooldowns
            .retain(|_, ts| now.saturating_duration_since(*ts) < self.cooldown_window);

        if let Some(prev) = self.cooldowns.get(dedup_key) {
            if now.saturating_duration_since(*prev) < self.cooldown_window {
                return GateDecision::CooldownDedup;
            }
        }

        let elapsed = now.saturating_duration_since(self.last_refill).as_secs_f64();
        self.tokens = (self.tokens + elapsed * NOTIFY_RATE_PER_SEC).min(NOTIFY_RATE_BURST);
        self.last_refill = now;

        if self.tokens < 1.0 {
            return GateDecision::RateLimited;
        }
        self.tokens -= 1.0;
        self.cooldowns.insert(dedup_key.to_string(), now);
        GateDecision::Allowed
    }

    /// 尝试获取发送许可：同时校验 30 分钟冷却与 2/s 突发 4 限流（保持既有 bool API 兼容）。
    pub fn try_allow(&mut self, dedup_key: &str, now: Instant) -> bool {
        self.evaluate(dedup_key, now) == GateDecision::Allowed
    }
}

impl Default for NotificationGate {
    fn default() -> Self {
        Self::new()
    }
}

#[derive(Debug, Clone)]
struct FocusTracker {
    phase: FocusPhase,
    remaining_seconds: u32,
    ends_at_ms: Option<i64>,
    session_key: String,
    finished_notified: bool,
    last_rendered_label: String,
}

impl Default for FocusTracker {
    fn default() -> Self {
        Self {
            phase: FocusPhase::Idle,
            remaining_seconds: 0,
            ends_at_ms: None,
            session_key: "default".to_string(),
            finished_notified: false,
            last_rendered_label: String::new(),
        }
    }
}

struct SchedulerInner {
    focus: FocusTracker,
    reminders: Vec<ValidatedReminder>,
    rate_limited_pending: VecDeque<ValidatedReminder>,
    rate_limited_dropped_count: u64,
    gate: NotificationGate,
    quitting: bool,
}

pub struct DesktopRuntimeState {
    inner: Mutex<SchedulerInner>,
    tray: Mutex<Option<TrayIcon<Wry>>>,
    focus_menu_item: Mutex<Option<MenuItem<Wry>>>,
}

impl DesktopRuntimeState {
    pub fn new() -> Self {
        Self {
            inner: Mutex::new(SchedulerInner {
                focus: FocusTracker::default(),
                reminders: Vec::new(),
                rate_limited_pending: VecDeque::new(),
                rate_limited_dropped_count: 0,
                gate: NotificationGate::new(),
                quitting: false,
            }),
            tray: Mutex::new(None),
            focus_menu_item: Mutex::new(None),
        }
    }

    pub fn rate_limited_dropped_count(&self) -> u64 {
        self.inner
            .lock()
            .map(|g| g.rate_limited_dropped_count)
            .unwrap_or(0)
    }

    pub fn pending_rate_limited_len(&self) -> usize {
        self.inner
            .lock()
            .map(|g| g.rate_limited_pending.len())
            .unwrap_or(0)
    }

    pub fn is_quitting(&self) -> bool {
        self.inner
            .lock()
            .map(|g| g.quitting)
            .unwrap_or(false)
    }

    pub fn mark_quitting(&self) {
        if let Ok(mut g) = self.inner.lock() {
            g.quitting = true;
        }
    }

    pub fn set_tray_handles(&self, tray: TrayIcon<Wry>, focus_item: MenuItem<Wry>) {
        if let Ok(mut g) = self.tray.lock() {
            *g = Some(tray);
        }
        if let Ok(mut g) = self.focus_menu_item.lock() {
            *g = Some(focus_item);
        }
    }

    pub fn update_focus(&self, req: TrayFocusRequest) -> TrayFocusResponse {
        let label = {
            let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            let session_key = req
                .session_key
                .as_deref()
                .filter(|k| is_valid_dedup_key(k))
                .unwrap_or("default")
                .to_string();
            g.focus.phase = req.phase;
            g.focus.remaining_seconds = req.remaining_seconds;
            g.focus.ends_at_ms = req.ends_at_ms;
            g.focus.session_key = session_key;
            g.focus.finished_notified = req.phase == FocusPhase::Idle;
            let text = format_focus_tray_text(req.phase, req.remaining_seconds);
            g.focus.last_rendered_label = text.clone();
            text
        };
        self.apply_tray_label(&label);
        TrayFocusResponse { updated: true }
    }

    pub fn sync_reminders(
        &self,
        req: RemindersSyncRequest,
    ) -> Result<RemindersSyncResponse, DesktopError> {
        let now_ms = now_epoch_ms();
        let (accepted_items, rejected) = validate_reminders_batch(&req, now_ms)?;
        let accepted = accepted_items.len();
        let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        if accepted_items.is_empty() {
            g.rate_limited_pending.clear();
        }
        g.reminders = accepted_items;
        Ok(RemindersSyncResponse { accepted, rejected })
    }

    fn apply_tray_label(&self, text: &str) {
        let tooltip = format!("校园知识服务平台 · {text}");
        if let Ok(g) = self.tray.lock() {
            if let Some(tray) = g.as_ref() {
                let _ = tray.set_tooltip(Some(&tooltip));
            }
        }
        if let Ok(g) = self.focus_menu_item.lock() {
            if let Some(item) = g.as_ref() {
                let _ = item.set_text(text);
            }
        }
    }

    /// 1 秒后台 tick：独立于 WebView2 可见性，维护番茄倒计时并准时触发番茄/课前/DDL 内部原生通知。
    pub fn tick(&self, app: &AppHandle<Wry>) {
        let now_ms = now_epoch_ms();
        let now_inst = Instant::now();
        let mut next_tray_label: Option<String> = None;
        let mut to_notify: Vec<(String, String, String)> = Vec::new();

        {
            let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            if g.quitting {
                return;
            }

            // 1) 番茄钟 / 休息倒计时（按 ends_at_ms 自主计算，免疫 WebView2 隐藏态 JS 降频）
            if matches!(g.focus.phase, FocusPhase::Running | FocusPhase::Break) {
                if let Some(ends_at) = g.focus.ends_at_ms {
                    let rem = ((ends_at - now_ms).max(0) / 1000) as u32;
                    g.focus.remaining_seconds = rem;
                    let text = format_focus_tray_text(g.focus.phase, rem);
                    if text != g.focus.last_rendered_label {
                        g.focus.last_rendered_label = text.clone();
                        next_tray_label = Some(text);
                    }
                    if ends_at <= now_ms && !g.focus.finished_notified {
                        g.focus.finished_notified = true;
                        let (dedup_key, title, body) = match g.focus.phase {
                            FocusPhase::Break => (
                                format!("break_done:{}", g.focus.session_key),
                                "休息结束".to_string(),
                                "短暂休息已结束，可以开始下一轮专注学习。".to_string(),
                            ),
                            _ => (
                                format!("focus_done:{}", g.focus.session_key),
                                "专注完成".to_string(),
                                "本轮番茄钟已完成，记得适当休息。".to_string(),
                            ),
                        };
                        if g.gate.try_allow(&dedup_key, now_inst) {
                            to_notify.push((dedup_key, title, body));
                        }
                        g.focus.phase = FocusPhase::Idle;
                        g.focus.ends_at_ms = None;
                        let idle_text = format_focus_tray_text(FocusPhase::Idle, 0);
                        g.focus.last_rendered_label = idle_text.clone();
                        next_tray_label = Some(idle_text);
                    }
                }
            }

            // 2) 课前 15 分钟 & DDL 提醒（仅 Rust 内部调度触发；P2-2：限流命中入有界队列下一 tick 重试，去重命中丢弃）
            let inner = &mut *g;
            let pending_count = inner.rate_limited_pending.len();
            for _ in 0..pending_count {
                let Some(item) = inner.rate_limited_pending.pop_front() else {
                    break;
                };
                match inner.gate.evaluate(&item.dedup_key, now_inst) {
                    GateDecision::Allowed => {
                        to_notify.push((item.dedup_key, item.title, item.body));
                    }
                    GateDecision::CooldownDedup => {
                        // 30m 冷却去重命中：重复提醒直接丢弃
                    }
                    GateDecision::RateLimited => {
                        // 仍受 2/s 限流：放回有界队尾，等待下一 tick 重试
                        inner.rate_limited_pending.push_back(item);
                    }
                }
            }

            let mut remaining_reminders = Vec::with_capacity(inner.reminders.len());
            let current_reminders = std::mem::take(&mut inner.reminders);
            for item in current_reminders {
                if item.due_at_ms <= now_ms {
                    match inner.gate.evaluate(&item.dedup_key, now_inst) {
                        GateDecision::Allowed => {
                            to_notify.push((item.dedup_key, item.title, item.body));
                        }
                        GateDecision::CooldownDedup => {
                            // 30m 去重命中：重复提醒直接丢弃
                        }
                        GateDecision::RateLimited => {
                            // 仅因 2/s 突发 4 限流被拒：保留在有界 pending 队列（≤64），超上限丢弃最旧并脱敏计数
                            if !inner
                                .rate_limited_pending
                                .iter()
                                .any(|p| p.dedup_key == item.dedup_key)
                            {
                                if inner.rate_limited_pending.len() >= REMINDERS_RATE_LIMITED_MAX_QUEUE {
                                    inner.rate_limited_pending.pop_front();
                                    inner.rate_limited_dropped_count =
                                        inner.rate_limited_dropped_count.saturating_add(1);
                                }
                                inner.rate_limited_pending.push_back(item);
                            }
                        }
                    }
                } else {
                    remaining_reminders.push(item);
                }
            }
            inner.reminders = remaining_reminders;
        }

        if let Some(label) = next_tray_label {
            self.apply_tray_label(&label);
        }

        for (_dedup, title, body) in to_notify {
            let _ = app.notification().builder().title(title).body(body).show();
        }
    }
}

impl Default for DesktopRuntimeState {
    fn default() -> Self {
        Self::new()
    }
}

pub fn format_focus_tray_text(phase: FocusPhase, remaining_seconds: u32) -> String {
    let mins = remaining_seconds / 60;
    let secs = remaining_seconds % 60;
    match phase {
        FocusPhase::Idle => "番茄钟：未开始".to_string(),
        FocusPhase::Running => format!("专注中 {mins:02}:{secs:02}"),
        FocusPhase::Paused => format!("已暂停 {mins:02}:{secs:02}"),
        FocusPhase::Break => format!("休息中 {mins:02}:{secs:02}"),
    }
}

/// Rust 内部显示并聚焦主窗口（供托盘、单实例、`Alt+Space` 使用，不授予前端 capability）。
pub fn show_and_focus_main_window(app: &AppHandle<Wry>) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
    }
}

/// 呼出主窗口并向 `main` 窗口定向发射 `desktop://focus-assistant`。
pub fn focus_assistant(app: &AppHandle<Wry>) {
    show_and_focus_main_window(app);
    let _ = app.emit_to("main", "desktop://focus-assistant", serde_json::json!({}));
}

/// 安装系统托盘菜单与图标（复用应用默认图标 `32x32.png`）。
pub fn setup_tray(
    app: &AppHandle<Wry>,
    runtime_state: Arc<DesktopRuntimeState>,
    gateway: Arc<crate::local_gateway::LocalGatewayManager>,
) -> tauri::Result<()> {
    let focus_item = MenuItemBuilder::with_id("focus_status", "番茄钟：未开始")
        .enabled(false)
        .build(app)?;
    let show_item = MenuItemBuilder::with_id("show_window", "显示主窗口").build(app)?;
    let assistant_item =
        MenuItemBuilder::with_id("open_assistant", "打开 AI 助手 (Alt+Space)").build(app)?;
    let sep = PredefinedMenuItem::separator(app)?;
    let quit_item = MenuItemBuilder::with_id("quit", "退出应用").build(app)?;

    let menu = MenuBuilder::new(app)
        .items(&[&focus_item, &show_item, &assistant_item, &sep, &quit_item])
        .build()?;

    let state_for_menu = Arc::clone(&runtime_state);
    let gw_for_menu = Arc::clone(&gateway);

    let mut builder = TrayIconBuilder::with_id("main-tray")
        .menu(&menu)
        .tooltip("校园知识服务平台 · 番茄钟：未开始")
        .show_menu_on_left_click(false)
        .on_menu_event(move |app, event| match event.id().as_ref() {
            "show_window" => show_and_focus_main_window(app),
            "open_assistant" => focus_assistant(app),
            "quit" => {
                state_for_menu.mark_quitting();
                let gw = Arc::clone(&gw_for_menu);
                tauri::async_runtime::spawn(async move {
                    gw.cancel_all().await;
                });
                app.exit(0);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_and_focus_main_window(tray.app_handle());
            }
        });

    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }

    let tray = builder.build(app)?;
    runtime_state.set_tray_handles(tray, focus_item);
    Ok(())
}

/// 启动 Rust 统一后台定时调度任务（1 秒 tick）。
pub fn spawn_background_scheduler(app: AppHandle<Wry>, runtime_state: Arc<DesktopRuntimeState>) {
    tauri::async_runtime::spawn(async move {
        let mut interval = tokio::time::interval(Duration::from_secs(1));
        loop {
            interval.tick().await;
            if runtime_state.is_quitting() {
                break;
            }
            runtime_state.tick(&app);
        }
    });
}

/// 注册全局快捷键 `Alt+Space`；被其他软件占用时记录告警但不阻断启动。
pub fn register_global_shortcut(app: &AppHandle<Wry>) -> bool {
    use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

    let shortcut = Shortcut::new(Some(Modifiers::ALT), Code::Space);
    match app
        .global_shortcut()
        .on_shortcut(shortcut, |app_handle, _shortcut, event| {
            if event.state() == ShortcutState::Pressed {
                focus_assistant(app_handle);
            }
        }) {
        Ok(()) => true,
        Err(_) => false,
    }
}

/// 自动更新只读接口 Stub（D11：不引 updater crate、不联网、不购证书）。
pub fn get_update_status() -> UpdateStatusResponse {
    UpdateStatusResponse {
        enabled: false,
        status: "not_configured".to_string(),
        current_version: env!("CARGO_PKG_VERSION").to_string(),
    }
}
