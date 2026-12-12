/**
 * M4-A 一键显式开发编排：后端 (uvicorn --reload) + 前端 (Vite 5173) + Tauri 窗口（Local devUrl）。
 *
 * 显式开发契约（P0-09 / P1-06）：
 * - 开发编排器通过 `--api-port <port>` 或 `VITE_API_BASE_URL` 确定单一规范化 API Origin，
 *   同步注入 Vite、Rust (`CAMPUS_API_BASE_ORIGIN`) 与精确 `devCsp` overlay；
 * - 不使用 `CAMPUS_DEV_URL` / `WebviewUrl::External`，不扫描未知端口；
 * - 加 `--no-app` 只起后端与前端。
 */
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import http from "node:http";
import { join } from "node:path";
import {
  cleanupCspOverlayFile,
  DESKTOP_DIR,
  FIXED_DEV_URL,
  FRONTEND_DIR,
  normalizeApiOrigin,
  REPO_DIR,
  writeCspOverlayFile,
} from "./prepare-tauri-config.mjs";

const backend = join(REPO_DIR, "backend");
const python = join(REPO_DIR, ".venv", "Scripts", "python.exe");
const viteBin = join(FRONTEND_DIR, "node_modules", "vite", "bin", "vite.js");
const tauriBin = join(DESKTOP_DIR, "node_modules", "@tauri-apps", "cli", "tauri.js");

const SKIP_APP = process.argv.includes("--no-app");
const COLORS = { api: "\u001b[36m", web: "\u001b[35m", app: "\u001b[33m", sys: "\u001b[90m" };
const children = [];
let shuttingDown = false;

function log(tag, text) {
  console.log(`${COLORS[tag] ?? ""}[${tag}]\u001b[0m ${text}`);
}

function parseExplicitApiTarget() {
  const portArgIdx = process.argv.indexOf("--api-port");
  if (portArgIdx >= 0 && process.argv[portArgIdx + 1]) {
    const port = Number(process.argv[portArgIdx + 1]);
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      throw new Error("--api-port 必须为 1–65535 的整数");
    }
    return {
      apiOrigin: normalizeApiOrigin(`http://127.0.0.1:${port}`, { allowLoopbackHttp: true }),
      localPort: port,
    };
  }

  const envRaw = (process.env.VITE_API_BASE_URL ?? "").trim();
  const targetRaw = envRaw;
  if (!targetRaw) {
    throw new Error("请显式提供 --api-port 或 VITE_API_BASE_URL，禁止默认补全或扫描 8000");
  }
  const apiOrigin = normalizeApiOrigin(targetRaw, { allowLoopbackHttp: true });
  const parsed = new URL(apiOrigin);
  const localPort =
    parsed.protocol === "http:" &&
    (parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost")
      ? Number(parsed.port || 80)
      : null;
  return { apiOrigin, localPort };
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
  cleanupCspOverlayFile();
  for (const child of children) {
    if (!child.killed) child.kill();
  }
  setTimeout(() => process.exit(0), 600);
}

process.on("SIGINT", shutdown);
process.on("SIGTERM", shutdown);

async function main() {
  const { apiOrigin, localPort } = parseExplicitApiTarget();
  log("sys", `显式开发 API Origin: ${apiOrigin}（Vite devUrl: ${FIXED_DEV_URL}）`);

  if (!existsSync(viteBin) || (!SKIP_APP && !existsSync(tauriBin))) {
    log("sys", "依赖缺失：请先在 frontend 与 desktop 目录执行 npm install");
    process.exit(1);
  }

  // 1) 若目标为本机开发后端，显式启动或复用该指定端口的 uvicorn（不扫描其他端口）
  if (localPort !== null) {
    if (!existsSync(python)) {
      log("sys", `找不到 Python：${python}`);
      process.exit(1);
    }
    if (await probe(localPort, "/health/live")) {
      log("api", `检测到指定端口 ${localPort} 已有后端，直接复用`);
    } else {
      log("api", `在指定端口 ${localPort} 启动 uvicorn --reload`);
      start(
        "api",
        python,
        ["-m", "uvicorn", "app.main:app", "--reload", "--port", String(localPort)],
        backend,
      );
      await waitFor(localPort, "/health/live", 30000, "后端");
    }
  }

  const sharedOriginEnv = {
    VITE_API_BASE_URL: apiOrigin,
    CAMPUS_API_BASE_ORIGIN: apiOrigin,
  };

  // 2) 前端固定 5173（与 tauri.conf.json build.devUrl 保持一致）
  let webReady = await probe(5173, "/");
  if (webReady) {
    log("web", "检测到 5173 已有前端，直接复用（请确保其 VITE_API_BASE_URL 一致）");
  } else {
    log("web", "启动 Vite (127.0.0.1:5173)");
    start(
      "web",
      process.execPath,
      [viteBin, "--port", "5173", "--strictPort"],
      FRONTEND_DIR,
      sharedOriginEnv,
    );
    webReady = await waitFor(5173, "/", 40000, "Vite");
  }
  if (!webReady) {
    log("sys", "前端没起来，窗口可能白屏；请查看上面的 [web] 输出");
  }

  if (SKIP_APP) {
    log("sys", `已跳过 Tauri 窗口（--no-app）。浏览器打开 ${FIXED_DEV_URL} 即可预览。`);
    return;
  }

  // 3) Tauri 窗口通过 Local build.devUrl 加载，并注入精确 devCsp overlay
  const overlayPath = writeCspOverlayFile({ apiOrigin, devMode: true });
  log("app", "启动 Tauri 窗口（Local devUrl 模式）");
  start(
    "app",
    process.execPath,
    [tauriBin, "dev", "--config", overlayPath],
    DESKTOP_DIR,
    sharedOriginEnv,
  );

  log("sys", "就绪。改前端会自动刷新；Ctrl+C 停止全部。");
}

main().catch((error) => {
  log("sys", `启动失败：${error.message}`);
  shutdown();
});
