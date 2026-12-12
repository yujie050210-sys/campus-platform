/**
 * M4-A 开发模式启动（P0-09 / P1-06）：
 * - 窗口通过 `tauri.conf.json` 的 `build.devUrl = http://127.0.0.1:5173` 与 `WebviewUrl::App("index.html")`
 *   归类为 Local Origin（严禁使用 `WebviewUrl::External(CAMPUS_DEV_URL)`）；
 * - 必须显式提供 `VITE_API_BASE_URL`（如 `VITE_API_BASE_URL=http://127.0.0.1:8000 npm run dev`），
 *   同步注入 Rust `CAMPUS_API_BASE_ORIGIN` 与精确 `devCsp` overlay；禁止盲扫端口或静默回退 8000。
 */
import { spawn } from "node:child_process";
import { join } from "node:path";
import {
  cleanupCspOverlayFile,
  DESKTOP_DIR,
  FIXED_DEV_URL,
  normalizeApiOrigin,
  writeCspOverlayFile,
} from "./prepare-tauri-config.mjs";

const rawApiBase = process.env.VITE_API_BASE_URL ?? "";
if (!rawApiBase.trim()) {
  console.error(
    "[dev] 请显式设置 VITE_API_BASE_URL（例如 PowerShell：$env:VITE_API_BASE_URL='http://127.0.0.1:8000'; npm run dev），禁止静默回退或扫描端口。",
  );
  process.exit(1);
}

let normalizedOrigin;
try {
  normalizedOrigin = normalizeApiOrigin(rawApiBase, { allowLoopbackHttp: true });
} catch (err) {
  console.error(`[dev] VITE_API_BASE_URL 校验失败：${err.message}`);
  process.exit(1);
}

const overlayPath = writeCspOverlayFile({
  apiOrigin: normalizedOrigin,
  devMode: true,
});

console.log(`[dev] Tauri Local devUrl: ${FIXED_DEV_URL}`);
console.log(`[dev] 显式 API Origin: ${normalizedOrigin}`);
console.log("[dev] 前提：请在同一终端或独立终端以相同 VITE_API_BASE_URL 启动 Vite (5173) 与后端。");

const tauriBin = join(DESKTOP_DIR, "node_modules", "@tauri-apps", "cli", "tauri.js");
const env = {
  ...process.env,
  VITE_API_BASE_URL: normalizedOrigin,
  CAMPUS_API_BASE_ORIGIN: normalizedOrigin,
};
delete env.CAMPUS_DEV_URL;

const child = spawn(
  process.execPath,
  [tauriBin, "dev", "--config", overlayPath],
  {
    cwd: DESKTOP_DIR,
    stdio: "inherit",
    env,
  },
);

const cleanup = () => cleanupCspOverlayFile();
process.on("SIGINT", () => {
  cleanup();
  child.kill("SIGINT");
});
process.on("SIGTERM", () => {
  cleanup();
  child.kill("SIGTERM");
});
child.on("exit", (code) => {
  cleanup();
  process.exit(code ?? 0);
});
