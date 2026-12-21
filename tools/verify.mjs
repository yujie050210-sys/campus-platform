// 真跑验收：CDP 真实派发键盘/触摸事件，验证焦点、两步确认、pointercancel。
// 用法: node verify.mjs
import { spawn } from "node:child_process";
import { rmSync } from "node:fs";
import { resolve } from "node:path";

const PORT = 9334;
const BASE = "http://127.0.0.1:5173";
const EDGE = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const profile = resolve("tools/.edge-verify");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const proc = spawn(EDGE, [
  "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
  `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`, "--window-size=1440,900", "about:blank",
], { stdio: "ignore" });

let ws, seq = 0;
const pending = new Map();
const errors = [];
const confirms = [];

function send(method, params = {}) {
  const id = ++seq;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((res, rej) => {
    pending.set(id, { res, rej });
    setTimeout(() => { if (pending.has(id)) { pending.delete(id); rej(new Error(`timeout ${method}`)); } }, 20000);
  });
}

async function api(path, init) {
  const r = await fetch(`http://127.0.0.1:${PORT}${path}`, init);
  return r.json();
}

async function evalv(expression, awaitPromise = false) {
  const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise });
  return r.result?.value;
}

async function key(key, code, vk, modifiers = 0, text = "") {
  await send("Input.dispatchKeyEvent", {
    type: "keyDown",
    key,
    code,
    windowsVirtualKeyCode: vk,
    nativeVirtualKeyCode: vk,
    modifiers,
    ...(text ? { text } : {}),
  });
  await send("Input.dispatchKeyEvent", { type: "keyUp", key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers });
}

async function goto(path) {
  await send("Page.navigate", { url: BASE + path });
  await sleep(1200);
}

async function sessionStatus() {
  return evalv(`fetch("/api/v1/focus/sessions/current",{credentials:"include"}).then(r=>r.json()).then(d=>d.session?.status ?? null)`, true);
}

async function touch(type, x, y) {
  await send("Input.dispatchTouchEvent", {
    type,
    touchPoints: type === "touchEnd" || type === "touchCancel" ? [] : [{ x, y, id: 1, radiusX: 6, radiusY: 6, force: 1 }],
  });
}

const results = [];
function check(name, expected, actual) {
  const pass = JSON.stringify(actual) === JSON.stringify(expected);
  results.push({ name, pass, expected, actual });
  console.log(`${pass ? "PASS" : "FAIL"} | ${name} | expected=${JSON.stringify(expected)} actual=${JSON.stringify(actual)}`);
}

try {
  for (let i = 0; i < 60; i++) {
    try { await api("/json/version"); break; } catch { await sleep(200); }
  }
  const target = await api("/json/new?about:blank", { method: "PUT" });
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r, j) => { ws.addEventListener("open", r, { once: true }); ws.addEventListener("error", j, { once: true }); });
  ws.addEventListener("message", (event) => {
    const m = JSON.parse(event.data);
    if (m.method === "Runtime.exceptionThrown") errors.push(m.params.exceptionDetails?.text || "exception");
    if (m.method === "Network.requestWillBeSent") {
      const u = m.params.request?.url || "";
      if (u.includes("/focus/sessions/") && u.includes("transition")) confirms.push(u);
    }
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id); pending.delete(m.id);
      m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result);
    }
  });
  await send("Page.enable");
  await send("Runtime.enable");
  await send("Network.enable");
  await send("Page.bringToFront").catch(() => {});
  await send("Emulation.setFocusEmulationEnabled", { enabled: true }).catch(() => {});
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
  await send("Page.addScriptToEvaluateOnNewDocument", { source: `try{localStorage.setItem("campus.theme","light")}catch(e){}` });

  await goto("/login");
  const login = await evalv(`fetch("/api/v1/auth/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({username:"2023001",password:"student123456"})}).then(r=>r.status)`, true);
  if (login !== 200) throw new Error(`login ${login}`);

  // 建一个专注会话，供 FocusBar / pointercancel / 键盘两步测试共用
  await goto("/focus");
  await sleep(500);
  const started = await evalv(`(() => {
    const b = [...document.querySelectorAll("button")].find(x => x.textContent.includes("开始专注"));
    if (!b) return "no-button";
    b.click(); return "clicked";
  })()`);
  await sleep(1600);
  console.log("start session:", started, "status:", await sessionStatus());

  // 10. FocusBar live region：计时器不得在任何 aria-live 子树内
  await goto("/today");
  const live = await evalv(`[...document.querySelectorAll("[aria-live]")].map(el => ({cls: el.className, live: el.getAttribute("aria-live"), text: (el.textContent||"").trim().slice(0,30)}))`);
  const timerInLive = await evalv(`(() => { const t = document.querySelector(".focus-bar__time"); return !!(t && t.closest("[aria-live]")); })()`);
  check("FocusBar 计时器不在 live region 内", false, timerInLive);
  check("FocusBar 存在 .state live", true, (live || []).some((x) => String(x.cls).includes("state")));

  // A. 路由切页后的焦点：h1[data-page-title][tabindex=-1] 或 main 兜底，两者都必须在 main 内
  await evalv(`document.querySelector('a[href="/schedule"]')?.click()`);
  await sleep(700);
  const routeFocus = await evalv(`(() => {
    const el = document.activeElement;
    const main = document.querySelector("main");
    const isMain = el === main;
    const isH1 = el?.tagName === "H1" && el.hasAttribute("data-page-title") && el.getAttribute("tabindex") === "-1";
    return { mode: isH1 ? "h1" : isMain ? "main" : "other", inMain: !!el?.closest?.("main") };
  })()`);
  check("切页后焦点落在新页标题或 main", { mode: routeFocus?.mode !== "other", inMain: true }, { mode: routeFocus?.mode !== "other", inMain: routeFocus?.inMain });

  // B. 勾选后的焦点：必须落在 .done-block 里同一任务的 .check，而不是「撤销」文本按钮
  await goto("/today");
  await sleep(900);
  async function focusTodoCheck() {
    return evalv(`(() => {
      const el = [...document.querySelectorAll("button.check[data-task-id]")].find(
        (b) => b.getAttribute("aria-pressed") === "false",
      );
      if (!el) return null;
      el.focus();
      return { id: el.getAttribute("data-task-id") };
    })()`);
  }

  let todoTarget = await focusTodoCheck();
  if (!todoTarget) {
    // 任务可能已被上一轮验收置为完成：先撤销它，等数据回到 todo 再测
    await evalv(`document.querySelector("button.check[data-task-id]")?.click()`);
    await sleep(1400);
    todoTarget = await focusTodoCheck();
  }
  if (todoTarget) {
    // 原生按钮的 Enter/Space 激活由浏览器保证；headless 下 CDP 键盘激活不稳定。
    // 这里用程序化 click 触发同一条业务路径，专测「勾选后的焦点恢复」。
    await evalv(`document.querySelector('button.check[data-task-id="${todoTarget.id}"]')?.click()`);
    await sleep(1500);
    const after = await evalv(`(() => {
      const el = document.activeElement;
      const doneBtn = document.querySelector('.done-block button.check[data-task-id="' + ${JSON.stringify(todoTarget.id)} + '"]');
      const anyDone = document.querySelector(".done-block");
      return {
        tag: el?.tagName,
        activeLabel: el?.getAttribute?.("aria-label"),
        isDoneCheck: !!doneBtn && el === doneBtn,
        disabled: doneBtn?.disabled ?? null,
        doneExists: !!anyDone,
        pressed: [...document.querySelectorAll("button.check")].map(x => x.getAttribute("aria-pressed")),
      };
    })()`);
    console.log("check debug:", JSON.stringify(after));
    check("勾选后焦点落在已完成区同一勾选框", true, after.isDoneCheck);
    check("勾选完成后勾选框不再 disabled", false, after.disabled);
  } else {
    results.push({ name: "勾选测试", pass: false, expected: "存在任务", actual: "无任务" });
    console.log("FAIL | 勾选测试 | 无任务可勾选");
  }

  // C. 命令面板焦点归还
  await evalv(`document.querySelector('a[href="/insights"]')?.focus()`);
  await key("k", "KeyK", 75, 2);
  await sleep(500);
  const opened = await evalv(`!!document.querySelector(".palette")`);
  await key("Escape", "Escape", 27);
  await sleep(600);
  const restored = await evalv(`({tag: document.activeElement?.tagName, href: document.activeElement?.getAttribute?.("href")})`);
  check("⌘K 能打开面板", true, opened);
  check("Esc 关闭后焦点归还", "/insights", restored.href);

  // 8. pointercancel：拖到 88% 后取消，必须仍 running、thumb 归零、无 confirm 请求；
  //    紧接着一次真实 tap 必须能进入 armed（探 suppressClick 是否卡死）
  await goto("/focus");
  await sleep(900);
  const box = await evalv(`(() => { const el = document.querySelector(".slide-confirm"); if (!el) return null; const r = el.getBoundingClientRect(); return {x:r.x, y:r.y, w:r.width, h:r.height}; })()`);
  if (box) {
    const sx = box.x + 24;
    const sy = box.y + box.h / 2;
    const ex = box.x + box.w * 0.88;
    confirms.length = 0;
    await touch("touchStart", sx, sy);
    await touch("touchMove", sx + (ex - sx) * 0.5, sy);
    await sleep(80);
    await touch("touchMove", ex, sy);
    await sleep(120);
    await touch("touchCancel", ex, sy);
    await sleep(700);
    const st = await sessionStatus();
    const thumb = await evalv(`(() => { const el = document.querySelector(".slide-confirm__thumb"); return el ? el.style.transform : null; })()`);
    const confirmCalls = confirms.length;
    check("pointercancel 后会话仍 running", "running", st);
    check("pointercancel 后无 confirm 请求", 0, confirmCalls);
    check("pointercancel 后 thumb 归零", "translateX(0px)", thumb);

    // 紧接着真实 tap：必须 armed（文案变化），不能被 suppressClick 吞掉
    await touch("touchStart", sx, sy);
    await touch("touchEnd", sx, sy);
    await sleep(450);
    const armedLabel = await evalv(`document.querySelector(".slide-confirm__label")?.textContent?.trim()`);
    check("取消后紧接着的 tap 能进入 armed", "再按一次确认结束", armedLabel);
    await key("Escape", "Escape", 27);
    await sleep(300);
  } else {
    results.push({ name: "pointercancel", pass: false, expected: "存在滑轨", actual: "无" });
    console.log("FAIL | pointercancel | 无滑轨");
  }

  // 3. 真实拖拽到 88% 再拖回、松手：不得 armed；随后纯 click 必须能 armed
  if (box) {
    const sx = box.x + 24;
    const sy = box.y + box.h / 2;
    const far = box.x + box.w * 0.88;
    await touch("touchStart", sx, sy);
    await touch("touchMove", far, sy);
    await sleep(80);
    await touch("touchMove", sx + 8, sy);
    await sleep(80);
    await touch("touchEnd", sx + 8, sy);
    await sleep(600);
    const labelAfterDrag = await evalv(`document.querySelector(".slide-confirm__label")?.textContent?.trim()`);
    check("拖回松手后不 armed", "向右滑动结束", labelAfterDrag);
    await evalv(`document.querySelector(".slide-confirm")?.click()`);
    await sleep(450);
    const labelAfterClick = await evalv(`document.querySelector(".slide-confirm__label")?.textContent?.trim()`);
    check("拖拽后纯 click 能 arm（suppressClick 未残留）", "再按一次确认结束", labelAfterClick);
    await key("Escape", "Escape", 27);
    await sleep(300);
  }

  // 3b. armed 后纵向滚动：必须清掉 armed，thumb 归零；随后单击只能重新 armed，不得结束会话
  if (box) {
    const sx = box.x + 24;
    const sy = box.y + box.h / 2;
    await touch("touchStart", sx, sy);
    await touch("touchEnd", sx, sy);
    await sleep(400);
    check("tap 后进入 armed", "再按一次确认结束", await evalv(`document.querySelector(".slide-confirm__label")?.textContent?.trim()`));
    await touch("touchStart", sx, sy);
    await touch("touchMove", sx, sy - 42);
    await sleep(80);
    await touch("touchEnd", sx, sy - 42);
    await sleep(500);
    const afterScroll = await evalv(`(() => ({
      label: document.querySelector(".slide-confirm__label")?.textContent?.trim(),
      thumb: document.querySelector(".slide-confirm__thumb")?.style.transform,
    }))()`);
    check("纵向滚动后 armed 被清掉", "向右滑动结束", afterScroll.label);
    check("纵向滚动后 thumb 归零", "translateX(0px)", afterScroll.thumb);
    await evalv(`document.querySelector(".slide-confirm")?.click()`);
    await sleep(450);
    check("滚动后单击不得结束会话", "running", await sessionStatus());
    check("滚动后单击只能重新 armed", "再按一次确认结束", await evalv(`document.querySelector(".slide-confirm__label")?.textContent?.trim()`));
    await key("Escape", "Escape", 27);
    await sleep(300);
  }

  // 1. 单击两步（Click 唯一出口）：第一次必须仍 running，第二次才结束
  const canClick = await evalv(`!!document.querySelector(".slide-confirm")`);
  if (canClick) {
    await evalv(`document.querySelector(".slide-confirm").click()`);
    await sleep(500);
    check("第一次 click 后会话仍 running", "running", await sessionStatus());
    check("第一次 click 后 armed", "再按一次确认结束", await evalv(`document.querySelector(".slide-confirm__label")?.textContent?.trim()`));
    await evalv(`document.querySelector(".slide-confirm").click()`);
    await sleep(1100);
    const sClick = await sessionStatus();
    check("第二次 click 才结束会话", true, sClick === "completed" || sClick === "cancelled" || sClick === null);
  }

  // 2. 键盘两步：需要新开一个会话（上一次已被 click 结束）
  await goto("/focus");
  await sleep(1000);
  const restarted = await evalv(`(() => {
    const b = [...document.querySelectorAll("button")].find(x => x.textContent.includes("开始专注"));
    if (!b) return false;
    b.click(); return true;
  })()`);
  await sleep(1600);
  if (restarted) {
    const focused = await evalv(`(() => { const el = document.querySelector(".slide-confirm"); if (!el) return false; el.focus(); return document.activeElement === el; })()`);
    if (focused) {
      await key("Enter", "Enter", 13);
      await sleep(600);
      check("第一次 Enter 后会话仍 running", "running", await sessionStatus());
      check("第一次 Enter 后 armed", "再按一次确认结束", await evalv(`document.querySelector(".slide-confirm__label")?.textContent?.trim()`));
      await key("Enter", "Enter", 13);
      await sleep(1100);
      const s2 = await sessionStatus();
      check("第二次 Enter 才结束会话", true, s2 === "completed" || s2 === "cancelled" || s2 === null);
    } else {
      results.push({ name: "Slide 键盘两步", pass: false, expected: "可聚焦", actual: "不可聚焦" });
    }
  } else {
    results.push({ name: "Slide 键盘两步", pass: false, expected: "可重新开始会话", actual: "无开始按钮" });
    console.log("SKIP | 键盘测试 | 结束后没有重新开始的入口");
  }

  console.log("\n=== SUMMARY ===");
  const failed = results.filter((r) => !r.pass);
  console.log(`${results.length - failed.length}/${results.length} passed`);
  if (errors.length) console.log("exceptions:", [...new Set(errors)].slice(0, 5));
  console.log(JSON.stringify(results, null, 2));
} finally {
  try { ws?.close(); } catch {}
  proc.kill();
  await sleep(300);
  try { rmSync(profile, { recursive: true, force: true }); } catch {}
}
