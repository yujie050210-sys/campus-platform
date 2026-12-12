/**
 * M4-A 单一权威构建/配置入口（P1-06 / P0-06）：
 * - 统一规范化一次 `VITE_API_BASE_URL`，保证前端 Vite、Rust `option_env!` 与精确 CSP 完全一致；
 * - 产出瞬态 CSP overlay 至 `desktop/src-tauri/target/m4a-csp-overlay.json`（不写入源码目录），
 *   并在构建结束后自动清理；
 * - Release 仅允许 `https://` 纯 Origin（空值进入纯离线零外连 CSP）；
 * - 仅非发布验收模式（`--build-acceptance` / `CAMPUS_ACCEPTANCE_ALLOW_LOOPBACK_HTTP=1`）
 *   或开发模式（`--dev`）允许显式 loopback `http://<loopback>:<port>`；绝不盲扫端口、绝不默认回退 8000。
 */
import { spawnSync } from "node:child_process";
import { mkdirSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
export const DESKTOP_DIR = resolve(here, "..");
export const REPO_DIR = resolve(DESKTOP_DIR, "..");
export const FRONTEND_DIR = join(REPO_DIR, "frontend");
export const TAURI_DIR = join(DESKTOP_DIR, "src-tauri");
export const TARGET_DIR = join(TAURI_DIR, "target");
export const CSP_OVERLAY_PATH = join(TARGET_DIR, "m4a-csp-overlay.json");
export const FIXED_DEV_URL = "http://127.0.0.1:5173";

const CONTROL_OR_SPACE_RE = /[\s\u0000-\u001f\u007f]/;
const IPV4_CANONICAL_RE = /^(?:\d{1,3}\.){3}\d{1,3}$/;

/**
 * 与 Rust `config::validate_and_normalize_api_origin` 保持 100% 一致的严格 Origin 校验与规范化。
 */
export function normalizeApiOrigin(raw, { allowLoopbackHttp = false } = {}) {
  if (raw == null || String(raw).trim() === "") {
    return null;
  }
  const str = String(raw);
  if (CONTROL_OR_SPACE_RE.test(str)) {
    throw new Error("API Base 不得包含空白或控制字符");
  }
  if (/[?#\\@]/.test(str)) {
    throw new Error("API Base 不得包含 userinfo、查询参数、锚点或反斜杠");
  }

  const sep = str.indexOf("://");
  if (sep <= 0) {
    throw new Error("API Base 必须为绝对 URL");
  }
  const rawScheme = str.slice(0, sep).toLowerCase();
  const afterScheme = str.slice(sep + 3);
  if (!afterScheme) {
    throw new Error("API Base 缺少主机名");
  }

  const slashIdx = afterScheme.indexOf("/");
  let rawAuthority = afterScheme;
  if (slashIdx >= 0) {
    if (slashIdx !== afterScheme.length - 1) {
      throw new Error("API Base 仅允许纯 Origin，不支持子路径前缀");
    }
    rawAuthority = afterScheme.slice(0, slashIdx);
  }
  if (!rawAuthority) {
    throw new Error("API Base 缺少主机名");
  }

  let rawHost = "";
  let rawPort = null;
  if (rawAuthority.startsWith("[")) {
    const closeIdx = rawAuthority.indexOf("]");
    if (closeIdx < 0) {
      throw new Error("IPv6 地址缺少右括号");
    }
    rawHost = rawAuthority.slice(0, closeIdx + 1);
    const tail = rawAuthority.slice(closeIdx + 1);
    if (tail.startsWith(":")) {
      rawPort = tail.slice(1);
      if (!rawPort) throw new Error("端口号不能为空");
    } else if (tail !== "") {
      throw new Error("IPv6 authority 格式无效");
    }
  } else {
    const colonIdx = rawAuthority.indexOf(":");
    if (colonIdx >= 0) {
      rawHost = rawAuthority.slice(0, colonIdx);
      rawPort = rawAuthority.slice(colonIdx + 1);
      if (!rawHost || !rawPort || rawPort.includes(":")) {
        throw new Error("主机与端口格式无效");
      }
    } else {
      rawHost = rawAuthority;
    }
  }

  if (rawHost.includes("*") || rawHost.endsWith(".")) {
    throw new Error("API Base 主机名不得包含通配符或尾点");
  }

  let parsed;
  try {
    parsed = new URL(str);
  } catch {
    throw new Error("无法解析 API Base");
  }

  if (parsed.username !== "" || parsed.password !== "") {
    throw new Error("API Base 不得包含用户名或密码");
  }
  if (parsed.search !== "" || parsed.hash !== "") {
    throw new Error("API Base 不得包含查询参数或锚点");
  }
  if (parsed.pathname !== "" && parsed.pathname !== "/") {
    throw new Error("API Base 不得包含子路径");
  }

  const parsedHost = parsed.hostname.toLowerCase();
  if (!parsedHost || parsedHost.endsWith(".")) {
    throw new Error("API Base 域名无效");
  }

  // 拒绝非标准 IPv4（如整数/十六进制/八进制被 URL 解析器归一化）
  if (IPV4_CANONICAL_RE.test(parsedHost) && rawHost !== parsedHost) {
    throw new Error("API Base 拒绝非标准 IPv4 写法");
  }

  let explicitPort = null;
  if (rawPort !== null) {
    if (!/^\d+$/.test(rawPort)) {
      throw new Error("API Base 端口必须为整数");
    }
    const num = Number(rawPort);
    if (!Number.isInteger(num) || num < 1 || num > 65535) {
      throw new Error("API Base 端口必须为 1–65535 的整数");
    }
    explicitPort = num;
  }

  const formattedHost =
    parsedHost.includes(":") && !parsedHost.startsWith("[")
      ? `[${parsedHost}]`
      : parsedHost;

  if (rawScheme === "https") {
    const portSuffix =
      explicitPort === null || explicitPort === 443 ? "" : `:${explicitPort}`;
    return `https://${formattedHost}${portSuffix}`;
  }

  if (rawScheme === "http") {
    if (!allowLoopbackHttp) {
      throw new Error("Release 构建仅允许 https:// API Origin，禁止 http://");
    }
    const isLoopback =
      parsedHost === "127.0.0.1" ||
      parsedHost === "localhost" ||
      parsedHost === "[::1]" ||
      parsedHost === "::1";
    if (!isLoopback) {
      throw new Error("HTTP API Origin 仅允许本机回环地址 (127.0.0.1 / localhost / [::1])");
    }
    if (explicitPort === null) {
      throw new Error("HTTP 本机回环 API Origin 必须显式指定端口");
    }
    const portSuffix = explicitPort === 80 ? "" : `:${explicitPort}`;
    return `http://${formattedHost}${portSuffix}`;
  }

  throw new Error("API Base 仅支持 https://（开发/验收支持本机 http://）");
}

function wsOriginFromHttpOrigin(origin) {
  if (origin.startsWith("https://")) {
    return `wss://${origin.slice("https://".length)}`;
  }
  if (origin.startsWith("http://")) {
    return `ws://${origin.slice("http://".length)}`;
  }
  throw new Error(`无法派生 WebSocket Origin：${origin}`);
}

export function buildCspOverlay({ apiOrigin, devMode = false }) {
  const prodConnect = ["'self'", "ipc:", "http://ipc.localhost"];
  if (apiOrigin) {
    prodConnect.push(apiOrigin, wsOriginFromHttpOrigin(apiOrigin));
  }
  const prodCsp = [
    "default-src 'self'",
    "script-src 'self'",
    "worker-src 'self' blob:",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self' data:",
    "media-src 'self' blob:",
    `connect-src ${prodConnect.join(" ")}`,
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
  ].join("; ");

  const devConnect = [
    "'self'",
    "ipc:",
    "http://ipc.localhost",
    FIXED_DEV_URL,
    wsOriginFromHttpOrigin(FIXED_DEV_URL),
  ];
  if (apiOrigin) {
    devConnect.push(apiOrigin, wsOriginFromHttpOrigin(apiOrigin));
  }
  const devCsp = [
    `default-src 'self' ${FIXED_DEV_URL}`,
    `script-src 'self' 'unsafe-inline' ${FIXED_DEV_URL}`,
    `worker-src 'self' blob: ${FIXED_DEV_URL}`,
    `style-src 'self' 'unsafe-inline' ${FIXED_DEV_URL}`,
    `img-src 'self' data: blob: ${FIXED_DEV_URL}`,
    `font-src 'self' data: ${FIXED_DEV_URL}`,
    `media-src 'self' blob: ${FIXED_DEV_URL}`,
    `connect-src ${Array.from(new Set(devConnect)).join(" ")}`,
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
  ].join("; ");

  return {
    app: {
      security: devMode
        ? {
            csp: prodCsp,
            devCsp,
          }
        : {
            csp: prodCsp,
          },
    },
  };
}

export function writeCspOverlayFile({ apiOrigin, devMode = false }) {
  mkdirSync(TARGET_DIR, { recursive: true });
  const overlay = buildCspOverlay({ apiOrigin, devMode });
  writeFileSync(CSP_OVERLAY_PATH, JSON.stringify(overlay, null, 2), "utf8");
  return CSP_OVERLAY_PATH;
}

export function cleanupCspOverlayFile() {
  try {
    rmSync(CSP_OVERLAY_PATH, { force: true });
  } catch {
    /* ignore cleanup failure */
  }
}

function runChecked(command, args, cwd, env) {
  const isWin = process.platform === "win32";
  const result = spawnSync(command, args, {
    cwd,
    env,
    stdio: "inherit",
    shell: isWin && command.endsWith(".cmd"),
  });
  if (result.error) {
    throw result.error;
  }
  if (result.status !== 0) {
    process.exit(result.status ?? 1);
  }
}

function main() {
  const argv = process.argv.slice(2);
  const modeBuild = argv.includes("--build");
  const modeAcceptance = argv.includes("--build-acceptance");
  const modePrepareOnly = argv.includes("--prepare-only");
  const modeDev = argv.includes("--dev");

  const allowLoopbackHttp =
    modeDev ||
    modeAcceptance ||
    process.env.CAMPUS_ACCEPTANCE_ALLOW_LOOPBACK_HTTP === "1";

  const rawOrigin = process.env.VITE_API_BASE_URL ?? "";
  if (modeAcceptance && !rawOrigin.trim()) {
    console.error(
      "[prepare-tauri-config] 验收构建必须显式提供 VITE_API_BASE_URL（如 http://127.0.0.1:8000），禁止盲扫端口。",
    );
    process.exit(1);
  }

  let normalizedOrigin = null;
  try {
    normalizedOrigin = normalizeApiOrigin(rawOrigin, { allowLoopbackHttp });
  } catch (err) {
    console.error(`[prepare-tauri-config] API Base 校验失败：${err.message}`);
    process.exit(1);
  }

  const overlayPath = writeCspOverlayFile({
    apiOrigin: normalizedOrigin,
    devMode: modeDev,
  });

  console.log(
    `[prepare-tauri-config] mode=${
      modeAcceptance ? "acceptance" : modeDev ? "dev" : "production"
    } origin=${normalizedOrigin ?? "<unconfigured>"} overlay=${overlayPath}`,
  );

  if (modePrepareOnly || (!modeBuild && !modeAcceptance)) {
    return;
  }

  const sharedEnv = {
    ...process.env,
    VITE_API_BASE_URL: normalizedOrigin ?? "",
    CAMPUS_API_BASE_ORIGIN: normalizedOrigin ?? "",
  };
  if (modeAcceptance) {
    sharedEnv.CAMPUS_ACCEPTANCE_ALLOW_LOOPBACK_HTTP = "1";
    sharedEnv.VITE_ACCEPTANCE_LOOPBACK_HTTP = "1";
  } else {
    delete sharedEnv.CAMPUS_ACCEPTANCE_ALLOW_LOOPBACK_HTTP;
    delete sharedEnv.VITE_ACCEPTANCE_LOOPBACK_HTTP;
  }

  const npmBin = process.platform === "win32" ? "npm.cmd" : "npm";
  const tauriBin = join(DESKTOP_DIR, "node_modules", "@tauri-apps", "cli", "tauri.js");

  try {
    // 1) 单一入口同步编译期 Origin 构建前端静态产物
    runChecked(npmBin, ["run", "build"], FRONTEND_DIR, sharedEnv);
    // 2) 使用同一规范化 Origin 与精确 CSP overlay 构建 Tauri 安装包
    runChecked(
      process.execPath,
      [tauriBin, "build", "--config", overlayPath],
      DESKTOP_DIR,
      sharedEnv,
    );
  } finally {
    cleanupCspOverlayFile();
  }
}

const isEntry =
  process.argv[1] &&
  resolve(process.argv[1]) === resolve(fileURLToPath(import.meta.url));
if (isEntry) {
  main();
}
