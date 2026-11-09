# 桌面端（Tauri 2 + Python sidecar）

把现有的「FastAPI 托管 Vue 产物」原样装进一个 Windows 窗口：壳负责起后端、等就绪、开窗口，页面本身没有任何改动。

```
Tauri 窗口 (WebView2)
   │  加载 http://127.0.0.1:<随机端口>
   ▼
Python sidecar（campus-api.exe，PyInstaller onedir）
   │  托管 frontend/dist + 提供 /api/v1 与 /ws
   ▼
%APPDATA%\com.yujie.campus\data\app.db  +  files\
```

## 一、两种用法，别混在一起

| | 日常打磨（99% 时间） | 出安装包（里程碑） |
|---|---|---|
| 命令 | `npm run dev` | `npm run sidecar:build` + `npm run build` |
| 前端 | Vite 5173，改完即时刷新 | 打进 sidecar，改完要重新打包 |
| 后端 | 本地 `.venv` + `--reload` | PyInstaller 产物 |
| 耗时 | 增量编译 20~60 秒 | 打包 1~2 分钟 + 编译 1~2 分钟 |
| 产物 | 一个窗口 | `src-tauri/target/release/bundle/nsis/*.exe` |

**结论：装安装包不影响你改前端**，只要日常走左边这一列。真正会拖慢你的，是把「改一行也要重新打包」当成流程。

## 二、环境准备（一次性）

**先探测再装**：机器上只要已经有 Visual Studio（含 C++ 桌面开发工作负载）或 Build Tools，`link.exe` 就够了，不必再下几 GB。本机就是复用了已有的 VS 18 Insiders（MSVC 14.52 + SDK 26100），只装了 Rust。

```powershell
# 有输出说明已有编译器，可跳过 Build Tools 那条
Get-ChildItem "C:\Program Files\Microsoft Visual Studio","C:\Program Files (x86)\Microsoft Visual Studio" -Recurse -Filter link.exe -ErrorAction SilentlyContinue | Select-Object -First 1
```

```powershell
# Rust 工具链
winget install --id Rustlang.Rustup -e

# MSVC 生成工具（Tauri 在 Windows 上必须有；没装会报 linker 找不到）
winget install --id Microsoft.VisualStudio.2022.BuildTools -e `
  --override "--wait --quiet --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"

# 装完重开终端，确认
cargo --version
```

WebView2 Runtime：Win11 自带，无需额外安装。

```bash
cd desktop
npm install                                   # 装 @tauri-apps/cli
../.venv/Scripts/python -m pip install pyinstaller
```

## 三、首次跑通

```bash
# 1) 图标（已生成，换 logo 时再跑）
npm run icons

# 2) 前端产物（sidecar 要打进去）
cd ../frontend && npm run build && cd ../desktop

# 3) 打包后端
npm run sidecar:build

# 4) 出安装包
npm run build
# 产物：src-tauri/target/release/bundle/nsis/校园知识服务平台_0.1.0_x64-setup.exe
```

开发时不要走上面四步，直接：

```bash
# 终端 A：后端
cd backend && ../.venv/Scripts/python -m uvicorn app.main:app --reload --port 8000
# 终端 B：前端
cd frontend && npm run dev
# 终端 C：壳
cd desktop && npm run dev      # 窗口加载 5173
```

## 三·五、本机已验证（2026-11-07）

| 项目 | 结果 |
|---|---|
| Rust | rustup 1.99.1，装在 `%USERPROFILE%\.cargo\bin` |
| 编译器 | 复用已有 VS 18 Insiders 的 MSVC 14.52 + Windows SDK 26100，未额外安装 |
| `cargo check` | 通过，2m10s |
| `cargo build`（debug） | 通过，1m07s，`target/debug/campus-desktop.exe` 12 MB |
| `tauri build`（release） | 通过，2m38s 首编 / 1m14s 增量 |
| 安装包 | `target/release/bundle/nsis/校园知识服务平台_0.1.0_x64-setup.exe`，22.48 MiB |
| 壳本体 | `target/release/campus-desktop.exe` 3.0 MB |
| 磁盘占用 | `src-tauri/target` 约 4.8 GB（debug + release），可随时 `cargo clean` |

运行时没有做自动化验证（避免在别人桌面上弹窗），按第六节清单手工点一遍即可。

## 四、关键设计决策（改之前先读）

1. **窗口加载本地 HTTP，不加载内置资源。** 这是整套方案成立的前提。改成 `file://` 或 Tauri 内置资源后，`fetch('/api/...')` 相对路径、Cookie 域、`Origin` 校验、`/ws` 握手四处会同时失效。
2. **sidecar 走 `bundle.resources`，不走 `externalBin`。** `externalBin` 只接受单文件，逼你用 `--onefile`（每次启动解压，多等 2~5 秒）；用 resources 分发目录就能 `--onedir`，启动快，也不用配 `shell:allow-spawn` 权限。
3. **端口每次动态分配。** `bind(127.0.0.1:0)` 读端口后释放，再传给 sidecar，避免和已占用的 8000 打架。
4. **数据写 `%APPDATA%`。** 安装目录只读，SQLite 和上传文件写进去会失败。路径在 `lib.rs` 里注入 `DATABASE_URL` / `FILE_STORAGE_ROOT`。
5. **`identifier` 定死 `com.yujie.campus`。** 它决定 APPDATA 目录与升级身份，发版后再改等于换应用。

## 五、坑清单

| 现象 | 原因 | 处理 |
|---|---|---|
| 窗口白屏，后端其实已启动 | 健康检查没等就 loadURL | `lib.rs` 已轮询 `/health/ready`，超时 40 秒 |
| 关掉窗口后 `campus-api.exe` 还活着 | 没在退出时回收 | `RunEvent::Exit` 里 `kill + wait`，已实现 |
| `打包失败：找不到 campus-api` | 没跑 `sidecar:build` | 先打包 sidecar，`resources` 指向的目录必须存在 |
| sidecar 起来但页面 404 | 前端产物没打进去 | `build-sidecar.mjs` 里 `--add-data` 指向 `frontend/dist` |
| 打包后接口 500，提示找不到模板/模块 | PyInstaller 静态分析漏了动态导入 | 在脚本的 `--hidden-import` 里补 |
| 安装包双击提示「未知发布者」 | 未做代码签名 | 正常现象，交付前买证书签即可，不影响功能 |
| 首次启动慢 3~5 秒 | 建表 + 播种 | 正常；要更快就把播种改成后台任务 |
| PowerShell 报 `npx.ps1 无法加载` | 执行策略禁止运行脚本 | 改用 `npm run build`，或 `node node_modules/@tauri-apps/cli/tauri.js build` |
| 安装版白屏、没有任何提示 | release 是 windows 子系统，控制台输出被丢弃 | 看 `%APPDATA%\com.yujie.campus\desktop.log`，启动全过程已写在这里 |
| 编译很慢、磁盘占用大 | `target` 同时留着 debug 与 release | `cargo clean`，或只删 `target/debug` |
| 窗口白屏，但浏览器打开 5173 正常 | Vite 默认只监听 `[::1]`，窗口连的是 `127.0.0.1` | 已在 `vite.config.ts` 固定 `host: "127.0.0.1"` |
| 本地 curl 127.0.0.1 返回 502 `upstream connect failed` | shell 里配了 `HTTP_PROXY`，本地请求被送去代理 | 调试时加 `--noproxy '*'`，与项目无关 |

## 六、验证清单

- [ ] `npm run dev` 能开窗口，页面与浏览器一致，登录可用
- [ ] 改一行 Vue，窗口内 HMR 生效（说明走的是 5173）
- [ ] `npm run sidecar:build` 后 `src-tauri/binaries/campus-api/campus-api.exe` 存在
- [ ] 直接双击该 exe，用浏览器访问提示的端口，页面能打开（验证 sidecar 独立可用）
- [ ] `npm run build` 产出 setup.exe，安装后从开始菜单启动
- [ ] 安装版登录一次，关闭，重新打开仍在登录态（Cookie + 数据目录都对）
- [ ] 任务管理器里关掉窗口后没有残留 `campus-api.exe`
- [ ] `%APPDATA%\com.yujie.campus\data\app.db` 存在且有数据
- [ ] 出问题时先看 `%APPDATA%\com.yujie.campus\desktop.log`

## 七、暂不做的事

- **代码签名**：等最终交付再买证书，现在不影响功能。
- **自动更新**：需要更新服务器 + 签名，纯增负担。
- **macOS / Linux**：先只做 Win11。跨平台时要补 `.icns`、`minimumSystemVersion`，sidecar 也要在对应平台打包。
- **离线降级开关**：当前 `MODEL_PROVIDER=mock`，AI 助手本来就是本地检索 + 抽取式拼接，断网仍可用。等接入真实模型后，再按 `/health/ready` 返回的 `provider` 做入口级降级，不要做成全局联网开关。
