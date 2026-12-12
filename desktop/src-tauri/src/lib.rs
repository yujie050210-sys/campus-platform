//! 校园知识服务平台 · Tauri 2 轻量桌面端（M4-A 瘦身架构，零 Python Sidecar）。
//!
//! 严格遵循冻结 v1.3：
//! - 彻底移除 Sidecar 启动、端口盲扫（8000/8010/8080）与 `127.0.0.1:8000` 兜底；
//! - Debug 与 Release 统一以 `WebviewUrl::App("index.html")` 加载（Local capability，零 remote 域）；
//! - 无边框自绘标题栏（`.decorations(false)` + `.shadow(true)` + `.disable_drag_drop_handler()`）；
//! - `on_navigation` / `on_new_window` 拦截一切外链并定向通知 `main` 窗口提供复制提示；
//! - 仅暴露 10 个 AppManifest 受控 IPC 命令 + 17 项逐项最小权限；
//! - 卸载前由 NSIS `NSIS_HOOK_PREUNINSTALL` 调用 `--cleanup-credentials` 定向清理本应用凭据。

pub mod config;
pub mod credentials;
pub mod desktop;
pub mod local_gateway;

use config::{
    compile_time_api_origin, detect_and_update_realm, is_allowed_main_navigation,
    resolve_app_data_dir, sanitize_blocked_url, RuntimeConfig,
};
use credentials::{
    cleanup_service_entries_on_uninstall, ClearTokenResult, CredentialError, CredentialStore,
    LoadTokenResult, SaveTokenResult, WindowsKeyringBackend,
};
use desktop::{
    get_update_status, register_global_shortcut, setup_tray, show_and_focus_main_window,
    spawn_background_scheduler, DesktopError, DesktopRuntimeState, RemindersSyncRequest,
    RemindersSyncResponse, TrayFocusRequest, TrayFocusResponse, UpdateStatusResponse,
};
use local_gateway::{
    ChatCancelRequest, ChatCancelResponse, ChatStartRequest, ChatStartResponse, GatewayError,
    GatewayStreamEvent, ListModelsRequest, ListModelsResponse, LocalGatewayManager,
};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use tauri::{AppHandle, Emitter, RunEvent, State, WebviewUrl, WebviewWindowBuilder, WindowEvent};

struct AppRuntimeMeta {
    api_origin: Option<String>,
    realm_changed: bool,
    previous_api_origin: Option<String>,
    shortcut_registered: AtomicBool,
}

/// 写脱敏日志至 `%APPDATA%\com.yujie.campus\desktop.log`（严禁记录任何 Token/Cookie/正文）。
fn log_line(msg: &str) {
    let dir = resolve_app_data_dir();
    let _ = fs::create_dir_all(&dir);
    if let Ok(mut file) = OpenOptions::new()
        .create(true)
        .append(true)
        .open(dir.join("desktop.log"))
    {
        let _ = writeln!(file, "{msg}");
    }
}

#[tauri::command]
fn desktop_get_runtime_config(meta: State<'_, Arc<AppRuntimeMeta>>) -> RuntimeConfig {
    RuntimeConfig::build(
        meta.api_origin.clone(),
        meta.realm_changed,
        meta.previous_api_origin.clone(),
        meta.shortcut_registered.load(Ordering::Relaxed),
    )
}

#[tauri::command]
fn desktop_auth_save_token(
    store: State<'_, Arc<CredentialStore>>,
    origin: String,
    token: String,
    expected_gen: u64,
) -> Result<SaveTokenResult, CredentialError> {
    store.save_token(&origin, &token, expected_gen)
}

#[tauri::command]
fn desktop_auth_load_token(
    store: State<'_, Arc<CredentialStore>>,
    origin: String,
) -> Result<LoadTokenResult, CredentialError> {
    store.load_token(&origin)
}

#[tauri::command]
fn desktop_auth_clear_token(
    store: State<'_, Arc<CredentialStore>>,
    origin: String,
    expected_token_sha256: String,
    expected_gen: u64,
) -> Result<ClearTokenResult, CredentialError> {
    store.clear_token(&origin, &expected_token_sha256, expected_gen)
}

#[tauri::command]
async fn local_gateway_list_models(
    gateway: State<'_, Arc<LocalGatewayManager>>,
    req: ListModelsRequest,
) -> Result<ListModelsResponse, GatewayError> {
    gateway.list_models(req).await
}

#[tauri::command]
async fn local_gateway_chat_start(
    app: AppHandle,
    gateway: State<'_, Arc<LocalGatewayManager>>,
    req: ChatStartRequest,
) -> Result<ChatStartResponse, GatewayError> {
    let app_handle = app.clone();
    gateway
        .start_chat(req, move |event| match event {
            GatewayStreamEvent::Chunk(payload) => {
                let _ = app_handle.emit_to("main", "local-gateway://chunk", payload);
            }
            GatewayStreamEvent::Done(payload) => {
                let _ = app_handle.emit_to("main", "local-gateway://done", payload);
            }
            GatewayStreamEvent::Error(payload) => {
                let _ = app_handle.emit_to("main", "local-gateway://error", payload);
            }
        })
        .await
}

#[tauri::command]
async fn local_gateway_cancel(
    gateway: State<'_, Arc<LocalGatewayManager>>,
    req: ChatCancelRequest,
) -> Result<ChatCancelResponse, GatewayError> {
    gateway.cancel(&req.request_id).await
}

#[tauri::command]
fn desktop_tray_set_focus(
    runtime: State<'_, Arc<DesktopRuntimeState>>,
    req: TrayFocusRequest,
) -> TrayFocusResponse {
    runtime.update_focus(req)
}

#[tauri::command]
fn desktop_reminders_sync(
    runtime: State<'_, Arc<DesktopRuntimeState>>,
    req: RemindersSyncRequest,
) -> Result<RemindersSyncResponse, DesktopError> {
    runtime.sync_reminders(req)
}

#[tauri::command]
fn desktop_get_update_status() -> UpdateStatusResponse {
    get_update_status()
}

pub fn run() {
    // P1-08 / P2-11：NSIS 卸载前内部清理入口，不创建 WebView，不触碰业务数据目录。
    if std::env::args().any(|arg| arg == "--cleanup-credentials") {
        let app_data_dir = resolve_app_data_dir();
        let compile_origin = compile_time_api_origin();
        let backend = WindowsKeyringBackend;
        let removed = cleanup_service_entries_on_uninstall(
            &app_data_dir,
            compile_origin.as_deref(),
            &backend,
        );
        log_line(&format!(
            "[uninstall] cleanup-credentials finished (removed={removed})"
        ));
        std::process::exit(0);
    }

    let app_data_dir = resolve_app_data_dir();
    let api_origin = compile_time_api_origin();
    let (realm_changed, previous_api_origin) =
        detect_and_update_realm(&app_data_dir, api_origin.as_deref());

    let runtime_meta = Arc::new(AppRuntimeMeta {
        api_origin: api_origin.clone(),
        realm_changed,
        previous_api_origin,
        shortcut_registered: AtomicBool::new(false),
    });
    let credential_store = Arc::new(CredentialStore::new_windows(app_data_dir));
    let gateway_manager = Arc::new(LocalGatewayManager::new());
    let desktop_state = Arc::new(DesktopRuntimeState::new());

    log_line(&format!(
        "[startup] mode={} configured={} realm_changed={}",
        if cfg!(debug_assertions) {
            "development"
        } else if config::is_acceptance_loopback_http_enabled() {
            "acceptance"
        } else {
            "production"
        },
        api_origin.is_some(),
        realm_changed,
    ));

    let meta_for_setup = Arc::clone(&runtime_meta);
    let state_for_setup = Arc::clone(&desktop_state);
    let gw_for_setup = Arc::clone(&gateway_manager);
    let gw_for_exit = Arc::clone(&gateway_manager);
    let state_for_exit = Arc::clone(&desktop_state);

    let app = tauri::Builder::default()
        .manage(runtime_meta)
        .manage(credential_store)
        .manage(gateway_manager)
        .manage(desktop_state)
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_and_focus_main_window(app);
        }))
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .invoke_handler(tauri::generate_handler![
            desktop_get_runtime_config,
            desktop_auth_save_token,
            desktop_auth_load_token,
            desktop_auth_clear_token,
            local_gateway_list_models,
            local_gateway_chat_start,
            local_gateway_cancel,
            desktop_tray_set_focus,
            desktop_reminders_sync,
            desktop_get_update_status,
        ])
        .setup(move |app| {
            let app_handle = app.handle().clone();
            let nav_handle = app_handle.clone();
            let new_win_handle = app_handle.clone();

            let window =
                WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                    .title("校园知识服务平台")
                    .inner_size(1280.0, 820.0)
                    .min_inner_size(1024.0, 680.0)
                    .center()
                    .decorations(false)
                    .shadow(true)
                    .resizable(true)
                    .disable_drag_drop_handler()
                    .on_navigation(move |url| {
                        if is_allowed_main_navigation(url) {
                            return true;
                        }
                        let safe = sanitize_blocked_url(url);
                        let _ = nav_handle.emit_to(
                            "main",
                            "desktop://external-link-blocked",
                            serde_json::json!({ "url": safe }),
                        );
                        false
                    })
                    .on_new_window(move |url, _features| {
                        let safe = sanitize_blocked_url(&url);
                        let _ = new_win_handle.emit_to(
                            "main",
                            "desktop://external-link-blocked",
                            serde_json::json!({ "url": safe }),
                        );
                        tauri::webview::NewWindowResponse::Deny
                    })
                    .build()?;

            let state_for_close = Arc::clone(&state_for_setup);
            let win_for_close = window.clone();
            window.on_window_event(move |event| {
                if let WindowEvent::CloseRequested { api, .. } = event {
                    if !state_for_close.is_quitting() {
                        api.prevent_close();
                        let _ = win_for_close.hide();
                    }
                }
            });

            if let Err(err) = setup_tray(&app_handle, Arc::clone(&state_for_setup), gw_for_setup) {
                log_line(&format!("[tray] setup failed: {err}"));
            }
            spawn_background_scheduler(app_handle.clone(), state_for_setup);

            let shortcut_ok = register_global_shortcut(&app_handle);
            meta_for_setup
                .shortcut_registered
                .store(shortcut_ok, Ordering::Relaxed);
            if !shortcut_ok {
                log_line("[shortcut] Alt+Space registration failed (possible conflict); continuing");
            }

            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("构建 Tauri 应用失败");

    app.run(move |_app_handle, event| {
        if let RunEvent::Exit = event {
            state_for_exit.mark_quitting();
            tauri::async_runtime::block_on(async {
                gw_for_exit.cancel_all().await;
            });
        }
    });
}
