//! Tauri 2 桌面壳：启动 Python sidecar，等健康检查通过后把窗口指向本地 HTTP。
//!
//! 设计要点（这些是踩过坑之后的选择，改动前先看 desktop/README.md）：
//! 1. 窗口加载 `http://127.0.0.1:<port>` 而不是内置资源 —— 保证与后端同源，
//!    Cookie / CSRF / Origin / WebSocket 四处都不用改。
//! 2. sidecar 用 `resources` 分发目录而不是 `externalBin` —— 允许 PyInstaller `--onedir`，
//!    启动比 `--onefile` 快 2~5 秒，也不用配 shell 插件权限。
//! 3. 端口每次启动动态分配，数据库与上传目录放 %APPDATA%，不写安装目录。

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::process::{Child, Command};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::Manager;

/// 保存 sidecar 句柄，退出时统一回收，避免残留进程。
struct ApiProcess(Mutex<Option<Child>>);

/// release 构建是 windows 子系统，没有控制台，eprintln 会被丢掉。
/// 把关键节点同时写进 %APPDATA%\com.yujie.campus\desktop.log，白屏时能查。
fn log(app: &tauri::App, message: &str) {
    eprintln!("[desktop] {message}");
    let Ok(dir) = app.path().app_data_dir() else {
        return;
    };
    let _ = std::fs::create_dir_all(&dir);
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|value| value.as_secs())
        .unwrap_or(0);
    if let Ok(mut file) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(dir.join("desktop.log"))
    {
        let _ = writeln!(file, "[{stamp}] {message}");
    }
}

/// 拿一个空闲端口：bind 到 0 让系统分配，读出来立刻释放。
fn free_port() -> u16 {
    match TcpListener::bind("127.0.0.1:0") {
        Ok(listener) => listener.local_addr().map(|addr| addr.port()).unwrap_or(8000),
        Err(_) => 8000,
    }
}

/// 极简 HTTP GET，只判断状态行是不是 200，避免为一次探活引入 http 客户端依赖。
fn http_ok(port: u16, path: &str) -> bool {
    let addr = format!("127.0.0.1:{port}");
    let Ok(mut stream) = TcpStream::connect(&addr) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(600)));
    let request = format!("GET {path} HTTP/1.1\r\nHost: {addr}\r\nConnection: close\r\n\r\n");
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut buffer = String::new();
    if stream.read_to_string(&mut buffer).is_err() {
        return false;
    }
    buffer.starts_with("HTTP/1.1 200") || buffer.starts_with("HTTP/1.0 200")
}

/// 轮询 /health/ready，直到就绪或超时。
fn wait_ready(port: u16, timeout: Duration) -> bool {
    let started = Instant::now();
    while started.elapsed() < timeout {
        if http_ok(port, "/health/ready") {
            return true;
        }
        std::thread::sleep(Duration::from_millis(250));
    }
    false
}

/// 打包后 sidecar 的位置：resource_dir/binaries/campus-api/campus-api.exe
fn sidecar_exe(app: &tauri::App) -> Option<PathBuf> {
    let dir = app.path().resource_dir().ok()?;
    let exe = dir.join("binaries").join("campus-api").join("campus-api.exe");
    if exe.exists() {
        Some(exe)
    } else {
        None
    }
}

/// 启动 sidecar，注入端口与数据目录。
fn spawn_sidecar(app: &tauri::App, port: u16) -> Result<Child, Box<dyn std::error::Error>> {
    let exe = sidecar_exe(app).ok_or("未找到内置后端，请先运行 npm run sidecar:build")?;
    let data_dir = app.path().app_data_dir()?;
    let files_dir = data_dir.join("files");
    std::fs::create_dir_all(&files_dir)?;

    // SQLAlchemy 的 sqlite URL 需要正斜杠；Windows 路径要手工替换。
    let db_path = data_dir.join("app.db");
    let db_url = format!("sqlite:///{}", db_path.to_string_lossy().replace('\\', "/"));

    let child = Command::new(&exe)
        .env("PORT", port.to_string())
        .env("DATABASE_URL", db_url)
        .env("FILE_STORAGE_ROOT", files_dir.to_string_lossy().to_string())
        .env("DEMO_MODE", "true")
        .env("LOG_LEVEL", "warning")
        .spawn()?;
    Ok(child)
}

/// 兜底：开发时本机已经用 venv 起过后端，就直接连它。
fn local_backend_port() -> Option<u16> {
    [8000u16, 8010, 8080]
        .into_iter()
        .find(|port| http_ok(*port, "/health/live"))
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .manage(ApiProcess(Mutex::new(None)))
        .setup(|app| {
            // 1) 开发模式：显式指定前端地址（通常是 Vite 的 5173），不启 sidecar。
            let mut target = std::env::var("CAMPUS_DEV_URL").ok();

            // 2) 打包模式：启 sidecar，等就绪。
            if target.is_none() && sidecar_exe(app).is_some() {
                let port = free_port();
                match spawn_sidecar(app, port) {
                    Ok(child) => {
                        *app.state::<ApiProcess>().0.lock().unwrap() = Some(child);
                        log(app, &format!("sidecar 已启动，端口 {port}，等待就绪…"));
                        if wait_ready(port, Duration::from_secs(40)) {
                            log(app, "sidecar 就绪");
                            target = Some(format!("http://127.0.0.1:{port}"));
                        } else {
                            log(app, "后端在 40 秒内未就绪，改用已在本机运行的后端");
                        }
                    }
                    Err(error) => log(app, &format!("启动内置后端失败：{error}")),
                }
            }

            // 3) 兜底：连本机已在运行的后端（开发常用）。
            if target.is_none() {
                target = local_backend_port().map(|port| format!("http://127.0.0.1:{port}"));
            }

            log(app, &format!("窗口将加载 {target:?}"));
            let url: tauri::Url = match target {
                Some(value) => value.parse()?,
                None => {
                    log(app, "没有可用后端：请先启动 backend，或运行 npm run sidecar:build");
                    "http://127.0.0.1:8000".parse()?
                }
            };

            tauri::WebviewWindowBuilder::new(app, "main", tauri::WebviewUrl::External(url))
                .title("校园知识服务平台")
                .inner_size(1280.0, 860.0)
                .min_inner_size(960.0, 620.0)
                .center()
                .build()?;

            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("构建 Tauri 应用失败")
        .run(|app, event| {
            if let tauri::RunEvent::Exit = event {
                if let Some(mut child) = app.state::<ApiProcess>().0.lock().unwrap().take() {
                    let _ = child.kill();
                    let _ = child.wait();
                }
            }
        });
}
