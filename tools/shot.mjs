// 无依赖截图工具：用 Edge headless + CDP，支持登录与深浅色。
// 用法: node shot.mjs <url> <out.png> [--login=2023001] [--theme=dark] [--full] [--wait=1500] [--w=390] [--h=844]
import { spawn } from "node:child_process";
import { writeFileSync, mkdirSync, rmSync } from "node:fs";
import { dirname, resolve } from "node:path";

const args = process.argv.slice(2);
const url = args[0];
const out = resolve(args[1]);
const opt = Object.fromEntries(
  args.slice(2).filter((a) => a.startsWith("--")).map((a) => {
    const [k, v] = a.replace(/^--/, "").split("=");
    return [k, v === undefined ? true : v];
  })
);

const PORT = 9300 + Math.floor(Math.random() * 180);
const profile = resolve(`tools/.edge-profile-${Date.now()}-${Math.floor(Math.random() * 1000)}`);
const EDGE = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function json(path, init) {
  const res = await fetch(`http://127.0.0.1:${PORT}${path}`, init);
  return res.json();
}

const proc = spawn(EDGE, [
  "--headless=new",
  "--disable-gpu",
  "--hide-scrollbars",
  "--no-first-run",
  "--no-default-browser-check",
  `--remote-debugging-port=${PORT}`,
  `--user-data-dir=${profile}`,
  `--window-size=${Number(opt.w || 1440)},${Number(opt.h || 900)}`,
  "about:blank",
], { stdio: "ignore" });

let ws;
let seq = 0;
const pending = new Map();
const consoleErrors = [];

function send(method, params = {}) {
  const id = ++seq;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((resolve_, reject) => {
    pending.set(id, { resolve: resolve_, reject });
    setTimeout(() => {
      if (pending.has(id)) {
        pending.delete(id);
        reject(new Error(`timeout: ${method}`));
      }
    }, 30000);
  });
}

try {
  // 等 CDP 就绪
  for (let i = 0; i < 60; i++) {
    try {
      await json("/json/version");
      break;
    } catch {
      await sleep(200);
    }
  }

  const target = await json("/json/new?about:blank", { method: "PUT" });
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r, j) => {
    ws.addEventListener("open", r, { once: true });
    ws.addEventListener("error", j, { once: true });
  });
  ws.addEventListener("message", (event) => {
    const msg = JSON.parse(event.data);
    if (msg.method === "Runtime.consoleAPICalled" && ["error", "warning"].includes(msg.params.type)) {
      const text = msg.params.args.map((a) => a.value ?? a.description ?? "").join(" ");
      if (text) consoleErrors.push(`[${msg.params.type}] ${text}`);
    }
    if (msg.method === "Runtime.exceptionThrown") {
      consoleErrors.push(`[exception] ${msg.params.exceptionDetails?.text || ""}`);
    }
    if (msg.id && pending.has(msg.id)) {
      const { resolve: res, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(JSON.stringify(msg.error)));
      else res(msg.result);
    }
  });

  await send("Page.enable");
  await send("Runtime.enable");
  await send("Emulation.setDeviceMetricsOverride", {
    width: Number(opt.w || 1440),
    height: Number(opt.h || 900),
    deviceScaleFactor: 1,
    mobile: false,
  });
  await send("Emulation.setEmulatedMedia", {
    features: [{ name: "prefers-color-scheme", value: opt.theme === "dark" ? "dark" : "light" }],
  });
  await send("Page.addScriptToEvaluateOnNewDocument", {
    source: `try{localStorage.setItem("campus.theme", ${JSON.stringify(opt.theme === "dark" ? "dark" : "light")})}catch(e){}`,
  });

  async function goto(u) {
    await send("Page.navigate", { url: u });
    await sleep(900);
    // 等 Vue 挂载
    for (let i = 0; i < 30; i++) {
      const r = await send("Runtime.evaluate", {
        expression: "document.querySelector('#app') && document.querySelector('#app').children.length > 0",
        returnByValue: true,
      });
      if (r.result?.value) break;
      await sleep(150);
    }
    await sleep(Number(opt.wait || 1200));
  }

  await goto(url);

  if (opt.login) {
    const r = await send("Runtime.evaluate", {
      expression: `fetch("/api/v1/auth/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({username:${JSON.stringify(opt.login)},password:${JSON.stringify(opt.password || "student123456")}})}).then(r=>r.status)`,
      awaitPromise: true,
      returnByValue: true,
    });
    if (r.result?.value !== 200) throw new Error(`login failed: ${r.result?.value}`);
    await goto(url);
  }

  if (opt["start-focus"]) {
    await send("Runtime.evaluate", {
      expression: `(() => { const b = [...document.querySelectorAll("button")].find(x => x.textContent.includes("开始专注")); if (b) b.click(); })()`,
    });
    await sleep(1600);
  }

  if (opt.click) {
    await send("Runtime.evaluate", {
      expression: `document.querySelector(${JSON.stringify(opt.click)})?.click()`,
    });
    await sleep(Number(opt["click-wait"] || 800));
  }

  if (opt.scroll) {
    await send("Runtime.evaluate", { expression: `window.scrollTo(0, ${Number(opt.scroll)})` });
    await sleep(700);
  }

  const shot = await send("Page.captureScreenshot", {
    format: "png",
    captureBeyondViewport: Boolean(opt.full),
  });
  mkdirSync(dirname(out), { recursive: true });
  writeFileSync(out, Buffer.from(shot.data, "base64"));
  console.log(`saved ${out}`);
  if (consoleErrors.length) {
    console.log("--- console errors/warnings ---");
    for (const line of [...new Set(consoleErrors)].slice(0, 12)) console.log(line);
  }
} finally {
  try { ws?.close(); } catch {}
  proc.kill();
  await sleep(300);
  try { rmSync(profile, { recursive: true, force: true }); } catch {}
}
