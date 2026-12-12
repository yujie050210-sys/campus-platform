fn main() {
    println!("cargo:rerun-if-env-changed=VITE_API_BASE_URL");
    println!("cargo:rerun-if-env-changed=CAMPUS_API_BASE_ORIGIN");
    println!("cargo:rerun-if-env-changed=CAMPUS_ACCEPTANCE_ALLOW_LOOPBACK_HTTP");

    let app_manifest = tauri_build::AppManifest::new().commands(&[
        "desktop_get_runtime_config",
        "desktop_auth_save_token",
        "desktop_auth_load_token",
        "desktop_auth_clear_token",
        "local_gateway_list_models",
        "local_gateway_chat_start",
        "local_gateway_cancel",
        "desktop_tray_set_focus",
        "desktop_reminders_sync",
        "desktop_get_update_status",
    ]);

    if let Err(err) = tauri_build::try_build(
        tauri_build::Attributes::new().app_manifest(app_manifest),
    ) {
        panic!("failed to run tauri-build: {err}");
    }
}
