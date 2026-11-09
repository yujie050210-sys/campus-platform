/**
 * 一键开发：后端(reload) + 前端(HMR) + Tauri 窗口，三者热更新。
 *
 * 改 Vue 组件或样式 → 窗口里立刻变（Vite HMR）
 * 改 Python 业务代码   → uvicorn 自动重启，刷新页面即生效
 * 改 lib.rs            → cargo 增量编译，窗口重启（20~60 秒）
 *
 * 只影响开发窗口，不影响已安装的版本。
 *
 * 加 --no-app 只起后端与前端（用浏览器调页面，省掉 Rust 编译）。
 */
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import http from "node:http";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const desktop = resolve(here, "..");
const repo = resolve(desktop, "..");
const frontend = join(repo, "frontend");
const backend = join(repo, "backend");
const python = join(repo, ".venv", "Scripts", "python.exe");
const viteBin = join(frontend, "node_modules", "vite", "bin", "vite.js");
const tauriBin = join(desktop, "node_modules", "@tauri-apps", "cli", "tauri.js");

const SKIP_APP = process.argv.includes("--no-app");
const COLORS = { api: "\u001b[36m", web: "\u001b[35m", app: "\u001b[33m", sys: "\u001b[90m" };
const children = [];
let shuttingDown = false;

function log(tag, text) {
  console.log(`${COLORS[tag] ?? ""}[${tag}]\u001b[0m ${text}`);
}

function start(tag, command, args, cwd, env = {}) {
  const child = spawn(command, args, {
    cwd,
    env: { ...process.env, ...env },
    stdio: ["ignore", "pipe", "pipe"],
  });
  const forward = (stream) => {
    stream.on("data", (chunk) => {
      for (const line of chunk.toString().split(/\r?\n/)) {
        if (line.trim()) log(tag, line);
      }
    });
  };
  forward(child.stdout);
  forward(child.stderr);
  child.on("exit", (code) => {
    if (!shuttingDown) log("sys", `${tag} 已退出（code ${code}）`);
  });
  children.push(child);
  return child;
}

function probe(port, path = "/") {
  return new Promise((resolvePromise) => {
    const request = http.get({ host: "127.0.0.1", port, path, timeout: 1200 }, (response) => {
      response.resume();
      resolvePromise(response.statusCode === 200);
    });
    request.on("timeout", () => {
      request.destroy();
      resolvePromise(false);
    });
    request.on("error", () => resolvePromise(false));
  });
}

async function waitFor(port, path, timeoutMs, label) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (await probe(port, path)) return true;
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 400));
  }
  log("sys", `${label} 在 ${Math.round(timeoutMs / 1000)} 秒内没有就绪`);
  return false;
}

function shutdown() {
  if (shuttingDown) return;
  shuttingDown = true;
  log("sys", "正在停止…");
  for (const child of children) {
    if (!child.killed) child.kill();
  }
  setTimeout(() => process.exit(0), 600);
}

process.on("SIGINT", shutdown);
process.on("SIGTERM", shutdown);

async function main() {
  if (!existsSync(python)) {
    log("sys", `找不到 Python：${python}`);
    process.exit(1);
  }
  if (!existsSync(viteBin) || !existsSync(tauriBin)) {
    log("sys", "依赖缺失：请先在 frontend 与 desktop 目录执行 npm install");
    process.exit(1);
  }

  // 1) 后端：已在 8000 跑就复用，不重复起（避免端口冲突）
  if (await probe(8000, "/health/live")) {
    log("api", "检测到 8000 已有后端，直接复用（改了 Python 需重启它）");
  } else {
    log("api", "启动 uvicorn --reload（改 Python 自动重启）");
    start("api", python, ["-m", "uvicorn", "app.main:app", "--reload", "--port", "8000"], backend);
    await waitFor(8000, "/health/live", 30000, "后端");
  }

  // 2) 前端：已在 5173 跑就复用（你自己开的 dev server 不会被顶掉）
  let webReady = await probe(5173, "/");
  if (webReady) {
    log("web", "检测到 5173 已有前端，直接复用");
  } else {
    log("web", "启动 Vite（改 Vue / CSS 立即生效）");
    start("web", process.execPath, [viteBin, "--port", "5173", "--strictPort"], frontend);
    webReady = await waitFor(5173, "/", 40000, "Vite");
  }
  if (!webReady) {
    log("sys", "前端没起来，窗口可能白屏；请查看上面的 [web] 输出");
  }

  if (SKIP_APP) {
    log("sys", "已跳过 Tauri 窗口（--no-app）。浏览器打开 http://127.0.0.1:5173 即可预览。");
    return;
  }

  // 3) 窗口：指向 5173，不启动内置 sidecar
  log("app", "启动 Tauri 窗口（首次编译 Rust 需几分钟）");
  start("app", process.execPath, [tauriBin, "dev"], desktop, {
    CAMPUS_DEV_URL: "http://127.0.0.1:5173",
  });

  log("sys", "就绪。改前端会自动刷新；Ctrl+C 停止全部。");
}

main().catch((error) => {
  log("sys", `启动失败：${error.message}`);
  shutdown();
});
