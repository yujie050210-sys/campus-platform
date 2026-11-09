/**
 * 开发模式启动：默认把窗口指向 Vite（5173），改前端即时生效。
 *
 * 三个终端的正确姿势：
 *   1) backend: ../.venv/Scripts/python -m uvicorn app.main:app --reload --port 8000
 *   2) frontend: npm run dev
 *   3) desktop: npm run dev
 *
 * 不想开前端 dev server 时，也可以先 npm run build 让后端托管 dist，
 * 然后 CAMPUS_DEV_URL=http://127.0.0.1:8000 npm run dev。
 */
import { spawn } from "node:child_process";

const env = {
  ...process.env,
  CAMPUS_DEV_URL: process.env.CAMPUS_DEV_URL || "http://127.0.0.1:5173",
};

console.log(`[dev] 窗口将加载 ${env.CAMPUS_DEV_URL}`);
console.log("[dev] 前提：后端已在 8000（托管 dist 或 dev server 代理）");
console.log("[dev] 首次编译 Rust 需要几分钟，之后增量约 20~60 秒\n");

const isWindows = process.platform === "win32";
const child = spawn(isWindows ? "npx.cmd" : "npx", ["tauri", "dev"], {
  stdio: "inherit",
  env,
  shell: isWindows,
});

child.on("exit", (code) => process.exit(code ?? 0));
