# 桌面端（Tauri 2 轻量瘦身架构 · 零 Sidecar）

M4-A 彻底剥离 Python / PyInstaller sidecar，将桌面端重构为「**Tauri 2 内嵌静态前端 + 编译期显式远端 HTTPS API + Windows Credential Manager Bearer 鉴权 + Rust 受限环回本机模型网关**」。

```text
Tauri 2 窗口 (WebView2 · WebviewUrl::App("index.html"))
   │  Release: Origin http://tauri.localhost（零后端等待，<0.5s 断网瞬开）
   │  Debug:   build.devUrl http://127.0.0.1:5173（Local capability）
   ├─▶ HTTPS + Bearer / WSS 首帧 Auth ──▶ 编译期固定远端 FastAPI（/api/v1 & /ws）
   ├─▶ IndexedDB / Dexie + BM25 ──▶ Local-First 离线工作台
   └─▶ 17 项最小 IPC ──▶ Rust 原生层
                          ├─ Windows Credential Manager（com.yujie.campus.desktop，双侧 CAS）
                          ├─ 受限环回网关（Magpie :3425 / Ollama :11434 / LM Studio :1234）
                          └─ 系统托盘 / Rust 番茄·课前·DDL 后台定时通知 / Alt+Space 快捷键
```

## 一、三种构建与运行模式

| 模式 | 命令 | API Base 来源与规则 | 说明 |
| :--- | :--- | :--- | :--- |
| **生产 Release（在线）** | `VITE_API_BASE_URL=https://你的域名 npm run build` | 编译期唯一权威，仅接受 `https://` 纯 Origin | 单一入口 `prepare-tauri-config.mjs` 同步注入 Vite、Rust `option_env!` 与精确 CSP overlay |
| **生产 Release（未配置/离线）** | `npm run build`（未设 `VITE_API_BASE_URL`） | 空值（`unconfigured`），零外连 CSP | 进入「本地优先 / 未配置服务器」态，绝不猜测或回退 `127.0.0.1:8000` |
| **不发布的本地验收构建** | `VITE_API_BASE_URL=http://127.0.0.1:8000 npm run build:acceptance` | 编译期 `CAMPUS_ACCEPTANCE_ALLOW_LOOPBACK_HTTP=1` + 显式 loopback Origin | 仅供本地端到端验收，禁止对外分发 |
| **日常开发（热更新）** | `npm run dev:all` 或 `VITE_API_BASE_URL=http://127.0.0.1:8000 npm run dev` | 固定 `build.devUrl = http://127.0.0.1:5173` + 显式 `VITE_API_BASE_URL` | Debug 与 Release 均为 Local Origin，无 `remote` capability |

> **安全边界**：临时 CSP overlay 仅生成于 `desktop/src-tauri/target/m4a-csp-overlay.json` 并在构建后自动清理，不污染任何源码目录。

## 二、原生能力与最小权限（10 自定义命令 / 17 项权限）

- **无边框自绘标题栏**：`decorations(false)` + `shadow(true)` + `disable_drag_drop_handler()`（根治一周安排 HTML5 拖拽在 Windows WebView2 下被拦截的问题）；标题栏禁用 `data-tauri-drag-region`，统一由显式 `@mousedown` 拖拽与 `@dblclick`/按钮最大化。
- **最小逐项权限**：`capabilities/default.json` 彻底移除 `core:default` 与 `core:event:default`，仅授予 `windows: ["main"]` 17 项权限（2 事件只读 + 5 标题栏窗口 + 10 `AppManifest` 自定义命令）；`on_navigation`/`on_new_window` 拦截一切外部导航。
- **Windows Credential Manager**：服务名 `com.yujie.campus.desktop`，账号 `session:<normalized_api_origin>`；`sha2` 摘要 + per-origin 串行 + save/clear 双侧 CAS，IPC 不暴露 `force:true`。
- **Rust 受限本机环回网关**：仅接受 `magpie` / `ollama` / `lmstudio` 预设枚举，IP literal 直连（无 TLS、无系统代理、无 3xx 重定向、不透传校园 Token），内置完整增量 UTF-8/SSE 解析、4000 字符上限与 64 消息槽 / 256 KiB 字节信号量双界背压。
- **系统托盘、后台提醒与快捷键**：关闭默认最小化到托盘；Rust 独立后台定时调度番茄钟、课前 15 分钟与 DDL 提醒（免疫 WebView2 隐藏态 JS 降频，含 2/s 限流与 30 分钟内存去重）；全局快捷键 `Alt+Space` 呼出 AI 助手，冲突时自动降级不阻断启动。
- **自动更新**：仅暴露只读接口 `desktop_get_update_status()`（`not_configured`），未引入 updater 插件。

## 三、存储迁移、卸载清理与回滚

1. **WebView Origin 变更披露（D12）**：新版固定 Origin 为 `http://tauri.localhost`（不再随 sidecar 动态端口变化），**不自动迁移**旧动态端口的 IndexedDB / `localStorage`。升级后需重新登录并从服务器同步数据。
2. **旧数据零破坏**：`%APPDATA%\com.yujie.campus` 下旧 sidecar 时代的 SQLite 数据库与上传文件目录完整保留，安装、运行与卸载均不删除、不覆写。
3. **卸载凭据清理**：NSIS `NSIS_HOOK_PREUNINSTALL`（`src-tauri/nsis/hooks.nsh`）在卸载前调用 `campus-desktop.exe --cleanup-credentials`，依据元数据 `known_origins` 列表逐项删除 `com.yujie.campus.desktop` 下的本应用凭据，避免共享机 Token 残留。
4. **回滚路径**：旧 `desktop/sidecar/`、`desktop/scripts/build-sidecar.mjs`、`desktop/placeholder/` 保留在磁盘但已彻底移出构建与安装包链路；如需回滚只需卸载新包并重装旧安装包。
