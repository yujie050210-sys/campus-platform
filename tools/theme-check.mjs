// 主题持久化验收：默认亮色 → 设置切暗 → 退出登录 → 登录页仍暗 → 刷新仍暗 → 切回亮。
import { spawn } from "node:child_process";
import { rmSync } from "node:fs";
import { resolve } from "node:path";

const EDGE = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const PORT = 9444;
const BASE = "http://127.0.0.1:5173";
const profile = resolve(`tools/.edge-theme-${Date.now()}`);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const proc = spawn(
  EDGE,
  [
    "--headless=new",
    "--disable-gpu",
    "--hide-scrollbars",
    "--no-first-run",
    "--no-default-browser-check",
    `--remote-debugging-port=${PORT}`,
    `--user-data-dir=${profile}`,
    "--window-size=1440,900",
    "about:blank",
  ],
  { stdio: ["ignore", "pipe", "pipe"] },
);
proc.stderr?.on("data", (d) => console.log("[edge]", String(d).trim().slice(0, 300)));
proc.on("exit", (code) => console.log("[edge exit]", code));

let ws;
let seq = 0;
const pending = new Map();

function send(method, params = {}) {
  const id = ++seq;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
    setTimeout(() => {
      if (pending.has(id)) {
        pending.delete(id);
        reject(new Error(`timeout ${method}`));
      }
    }, 20000);
  });
}

async function evalv(expression, awaitPromise = false) {
  const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise });
  return r.result?.value;
}

async function goto(path) {
  await send("Page.navigate", { url: BASE + path });
  await sleep(1300);
}

async function state() {
  return JSON.parse(
    await evalv(
      `JSON.stringify({path:location.pathname,theme:document.documentElement.dataset.theme,stored:localStorage.getItem('campus.theme'),cards:document.querySelectorAll('.theme-card').length})`,
    ),
  );
}

const results = [];
function check(name, expected, actual) {
  const pass = Object.keys(expected).every(
    (key) => JSON.stringify(expected[key]) === JSON.stringify(actual?.[key]),
  );
  results.push({ name, pass, expected, actual });
  console.log(`${pass ? "PASS" : "FAIL"} | ${name} | expected=${JSON.stringify(expected)} actual=${JSON.stringify(actual)}`);
}

try {
  for (let i = 0; i < 60; i++) {
    try {
      await fetch(`http://127.0.0.1:${PORT}/json/version`);
      break;
    } catch {
      await sleep(200);
    }
  }

  const target = await (await fetch(`http://127.0.0.1:${PORT}/json/new?about:blank`, { method: "PUT" })).json();
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, { once: true });
    ws.addEventListener("error", reject, { once: true });
  });
  ws.addEventListener("message", (event) => {
    const msg = JSON.parse(event.data);
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(JSON.stringify(msg.error)));
      else resolve(msg.result);
    }
  });

  await send("Page.enable");
  await send("Runtime.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });

  // 1) 全新 profile：默认亮色
  await goto("/login");
  await evalv("localStorage.clear()");
  await send("Page.reload");
  await sleep(1400);
  check("首次进入登录页默认亮色", { path: "/login", theme: "light", stored: "light" }, await state());

  // 2) 通过登录表单登录 → 设置 → 切暗色（走真实表单，不用 fetch 抄近路）
  await evalv("document.querySelectorAll('.login__chip')[0]?.click()");
  await sleep(300);
  await evalv("document.querySelector('.login__submit')?.click()");
  await sleep(2200);
  check("登录表单可提交并进入今日学习", { path: "/today" }, await state());
  await goto("/account/password");
  check("设置页存在两张主题卡", 2, (await state()).cards);
  await evalv("document.querySelectorAll('.theme-card')[1]?.click()");
  await sleep(400);
  check("设置中切到暗色并写入本地", { path: "/account/password", theme: "dark", stored: "dark" }, await state());

  // 3) 退出登录 → 登录页仍为暗色
  await evalv("document.querySelector('.account__out')?.click()");
  await sleep(1500);
  check("退出登录后登录页保持暗色", { path: "/login", theme: "dark", stored: "dark" }, await state());

  // 4) 刷新登录页 → 仍为暗色
  await send("Page.reload");
  await sleep(1500);
  check("刷新登录页仍为暗色（持久化）", { path: "/login", theme: "dark", stored: "dark" }, await state());

  // 5) 再登录 → 设置切回亮色 → 退出 → 登录页亮色
  await evalv(
    `fetch('/api/v1/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:'2023001',password:'student123456'})})`,
    true,
  );
  await goto("/account/password");
  await evalv("document.querySelectorAll('.theme-card')[0]?.click()");
  await sleep(400);
  check("设置中切回亮色", { path: "/account/password", theme: "light", stored: "light" }, await state());
  await evalv("document.querySelector('.account__out')?.click()");
  await sleep(1500);
  check("退出登录后登录页恢复亮色", { path: "/login", theme: "light", stored: "light" }, await state());

  const failed = results.filter((r) => !r.pass);
  console.log(`\nSUMMARY ${results.length - failed.length}/${results.length}`);
  if (failed.length) process.exitCode = 1;
} finally {
  try {
    ws?.close();
  } catch {}
  proc.kill();
  await sleep(300);
  try {
    rmSync(profile, { recursive: true, force: true });
  } catch {}
}
