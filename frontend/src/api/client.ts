import {
  DESKTOP_NATIVE_AUTH_BRIDGE_ENABLED,
  isTauriRuntime,
  type DesktopRuntimeConfig,
} from "./desktop";

export { DESKTOP_NATIVE_AUTH_BRIDGE_ENABLED };

const BASE = "/api/v1";
const DEFAULT_HYDRATION_TIMEOUT_MS = 2_000;
const DEFAULT_DESKTOP_TIMEOUT_MS = 15_000;

export const API_STREAM_MAX_BYTES = 2 * 1024 * 1024; // 2 MiB
export const API_STREAM_MAX_FRAME_BYTES = 64 * 1024; // 64 KiB
export const API_STREAM_DEFAULT_TIMEOUT_MS = 180_000; // 180s

export type DesktopApiStatus = "web" | "online" | "unconfigured" | "origin_mismatch";

let csrfToken = "";
let activeWorkspaceId = "";
let activeWorkspaceGeneration = 0;
let unauthorizedHandler: (() => void) | null = null;
let workspaceStaleHandler: ((detail?: Record<string, unknown>) => void) | null = null;
let csrfRefreshHandler: ((token: string) => void) | null = null;

let desktopApiStatus: DesktopApiStatus = "web";
let activeDesktopApiOrigin = "";
let desktopApiMismatchReason = "";
let desktopModeOverride: boolean | null = null;
let frontendBuildApiOriginOverride: string | null | undefined = undefined;
let frontendAllowLoopbackOverride: boolean | undefined = undefined;

let hydrating = false;
let hydrationPromise: Promise<void> | null = null;
let resolveHydration: (() => void) | null = null;

export class ApiError extends Error {
  code: string;
  status: number;
  requestId: string;
  detail: Record<string, unknown>;

  constructor(
    code: string,
    message: string,
    status: number,
    requestId = "",
    detail: Record<string, unknown> = {},
  ) {
    super(message);
    this.code = code;
    this.status = status;
    this.requestId = requestId;
    this.detail = detail;
  }
}

function isNonStandardIpv4(host: string): boolean {
  if (!host || host.includes(":")) return false;
  if (/^\d+$/.test(host) || /^0x[0-9a-f]+$/i.test(host)) {
    return true;
  }
  const parts = host.split(".");
  if (parts.length > 0 && parts.length <= 4 && parts.every((p) => /^(0x[0-9a-f]+|\d+)$/i.test(p))) {
    if (parts.length !== 4) return true;
    for (const part of parts) {
      if (part.toLowerCase().startsWith("0x")) return true;
      if (part.length > 1 && part.startsWith("0")) return true;
      const n = Number(part);
      if (!Number.isInteger(n) || n < 0 || n > 255) return true;
    }
  }
  return false;
}

function splitAuthority(authority: string): { rawHost: string; rawPort: string | null } {
  if (authority.startsWith("[")) {
    const closeIdx = authority.indexOf("]");
    if (closeIdx < 0) {
      throw new ApiError("INVALID_API_ORIGIN", "IPv6 主机格式无效", 0);
    }
    const rest = authority.slice(closeIdx + 1);
    if (!rest) {
      return { rawHost: authority.slice(0, closeIdx + 1), rawPort: null };
    }
    if (!rest.startsWith(":") || rest.length < 2) {
      throw new ApiError("INVALID_API_ORIGIN", "IPv6 端口格式无效", 0);
    }
    return { rawHost: authority.slice(0, closeIdx + 1), rawPort: rest.slice(1) };
  }
  const colonIdx = authority.indexOf(":");
  if (colonIdx < 0) {
    return { rawHost: authority, rawPort: null };
  }
  const host = authority.slice(0, colonIdx);
  const port = authority.slice(colonIdx + 1);
  if (!host || !port || port.includes(":")) {
    throw new ApiError("INVALID_API_ORIGIN", "主机与端口格式无效", 0);
  }
  return { rawHost: host, rawPort: port };
}

/**
 * 与 Rust `config.rs::validate_and_normalize_api_origin` 及 `prepare-tauri-config.mjs` 100% 同规：
 * - 拒绝空串、空白、ASCII 控制字符、`?`/`#`/`\`/`@`、尾点域名、非标准 IPv4、子路径前缀；
 * - 生产仅允许 `https://`；仅当 `allowLoopbackHttp=true` 允许精确环回 `http://` 且须显式端口；
 * - 规范化小写 + IDNA Punycode + 剥离默认端口（https:443 / http:80）+ 无尾斜杠。
 */
export function normalizeApiOrigin(raw: string, allowLoopbackHttp = false): string {
  if (typeof raw !== "string" || raw.length === 0) {
    throw new ApiError("INVALID_API_ORIGIN", "API Base 不能为空", 0);
  }
  if (/[\s\u0000-\u001f\u007f]/.test(raw)) {
    throw new ApiError("INVALID_API_ORIGIN", "API Base 不得包含空白或控制字符", 0);
  }
  if (/[?#\\@]/.test(raw)) {
    throw new ApiError("INVALID_API_ORIGIN", "API Base 不得包含 userinfo、查询参数、锚点或反斜杠", 0);
  }
  const sep = raw.indexOf("://");
  if (sep <= 0) {
    throw new ApiError("INVALID_API_ORIGIN", "API Base 必须为绝对 URL", 0);
  }
  const rawScheme = raw.slice(0, sep).toLowerCase();
  const afterScheme = raw.slice(sep + 3);
  if (!afterScheme) {
    throw new ApiError("INVALID_API_ORIGIN", "API Base 缺少主机名", 0);
  }
  const slashIdx = afterScheme.indexOf("/");
  let rawAuthority = afterScheme;
  if (slashIdx >= 0) {
    if (slashIdx !== afterScheme.length - 1) {
      throw new ApiError("INVALID_API_ORIGIN", "API Base 仅允许纯 Origin，不支持子路径前缀", 0);
    }
    rawAuthority = afterScheme.slice(0, slashIdx);
  }
  if (!rawAuthority) {
    throw new ApiError("INVALID_API_ORIGIN", "API Base 缺少主机名", 0);
  }

  const { rawHost, rawPort } = splitAuthority(rawAuthority);
  if (rawHost.endsWith(".")) {
    throw new ApiError("INVALID_API_ORIGIN", "API Base 拒绝带尾部点号的主机名", 0);
  }
  if (isNonStandardIpv4(rawHost)) {
    throw new ApiError("INVALID_API_ORIGIN", "API Base 拒绝非标准 IPv4 主机格式", 0);
  }
  if (rawPort !== null) {
    if (!/^\d+$/.test(rawPort)) {
      throw new ApiError("INVALID_API_ORIGIN", "API Base 端口号必须为纯数字", 0);
    }
    const portNum = Number(rawPort);
    if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) {
      throw new ApiError("INVALID_API_ORIGIN", "API Base 端口号超出 1–65535 范围", 0);
    }
  }

  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new ApiError("INVALID_API_ORIGIN", "API Base 无法解析为有效 URL", 0);
  }
  if (
    parsed.username !== "" ||
    parsed.password !== "" ||
    parsed.search !== "" ||
    parsed.hash !== "" ||
    (parsed.pathname !== "" && parsed.pathname !== "/")
  ) {
    throw new ApiError("INVALID_API_ORIGIN", "API Base 仅允许纯 Origin", 0);
  }

  const hostLower = parsed.hostname.toLowerCase();
  const isLoopback =
    hostLower === "127.0.0.1" || hostLower === "localhost" || hostLower === "[::1]" || hostLower === "::1";

  if (rawScheme === "https") {
    // valid
  } else if (rawScheme === "http") {
    if (!allowLoopbackHttp) {
      throw new ApiError("INVALID_API_ORIGIN", "生产模式仅允许 https:// 协议的 API Base", 0);
    }
    if (!isLoopback) {
      throw new ApiError("INVALID_API_ORIGIN", "HTTP API Base 仅允许精确环回地址", 0);
    }
    if (rawPort === null) {
      throw new ApiError("INVALID_API_ORIGIN", "HTTP 环回 API Base 必须显式指定端口", 0);
    }
  } else {
    throw new ApiError("INVALID_API_ORIGIN", "API Base 协议仅支持 https（开发/验收支持环回 http）", 0);
  }

  const defaultPort = rawScheme === "https" ? 443 : 80;
  const effectivePort = rawPort !== null ? Number(rawPort) : defaultPort;
  const normalizedHost =
    hostLower.includes(":") && !hostLower.startsWith("[") ? `[${hostLower}]` : hostLower;
  const portSuffix = effectivePort === defaultPort ? "" : `:${effectivePort}`;
  return `${rawScheme}://${normalizedHost}${portSuffix}`;
}

export function isDesktopTransportActive(): boolean {
  if (desktopModeOverride !== null) return desktopModeOverride;
  return isTauriRuntime();
}

export function getFrontendBuildApiOrigin(allowLoopbackHttp?: boolean): string | null {
  const allowHttp =
    allowLoopbackHttp ??
    frontendAllowLoopbackOverride ??
    Boolean(import.meta.env?.DEV || import.meta.env?.VITE_ACCEPTANCE_ALLOW_LOOPBACK_HTTP === "1");
  const raw =
    frontendBuildApiOriginOverride !== undefined
      ? frontendBuildApiOriginOverride
      : ((import.meta.env?.VITE_API_BASE_URL as string | undefined) ?? null);
  if (!raw || !raw.trim()) return null;
  try {
    return normalizeApiOrigin(raw, allowHttp);
  } catch {
    return null;
  }
}

/**
 * 启动期核验前端编译期 `VITE_API_BASE_URL` 与 Rust `desktop_get_runtime_config().api_origin` 一致性（P1-06）。
 * 任一不一致立即 fail-closed 进入 `origin_mismatch`（对外表现为未配置服务器、零请求、零 Token 发出）。
 */
export function reconcileDesktopRuntimeConfig(config: DesktopRuntimeConfig): {
  status: DesktopApiStatus;
  apiOrigin: string;
  mismatchReason: string;
} {
  const allowHttp =
    config.mode === "development" ||
    config.mode === "acceptance" ||
    Boolean(config.acceptance_build);
  const rawFrontend =
    frontendBuildApiOriginOverride !== undefined
      ? frontendBuildApiOriginOverride
      : ((import.meta.env?.VITE_API_BASE_URL as string | undefined) ?? null);

  let frontendOrigin: string | null = null;
  let frontendInvalid = false;
  if (rawFrontend && rawFrontend.trim()) {
    try {
      frontendOrigin = normalizeApiOrigin(rawFrontend, allowHttp);
    } catch {
      frontendInvalid = true;
    }
  }

  let rustOrigin: string | null = null;
  let rustInvalid = false;
  if (config.api_origin && config.api_origin.trim()) {
    try {
      rustOrigin = normalizeApiOrigin(config.api_origin, allowHttp);
    } catch {
      rustInvalid = true;
    }
  }

  if (frontendInvalid || rustInvalid) {
    desktopApiStatus = "origin_mismatch";
    activeDesktopApiOrigin = "";
    desktopApiMismatchReason = "编译期 API Base 格式无效，已停止所有在线请求";
    return { status: desktopApiStatus, apiOrigin: "", mismatchReason: desktopApiMismatchReason };
  }

  if (!frontendOrigin && !rustOrigin) {
    desktopApiStatus = "unconfigured";
    activeDesktopApiOrigin = "";
    desktopApiMismatchReason = "";
    return { status: desktopApiStatus, apiOrigin: "", mismatchReason: "" };
  }

  if (frontendOrigin !== rustOrigin) {
    desktopApiStatus = "origin_mismatch";
    activeDesktopApiOrigin = "";
    desktopApiMismatchReason =
      "前后端编译期 API Origin 不一致，已进入安全隔离模式（零出站请求），请使用统一构建入口重新打包";
    return { status: desktopApiStatus, apiOrigin: "", mismatchReason: desktopApiMismatchReason };
  }

  desktopApiStatus = "online";
  activeDesktopApiOrigin = rustOrigin!;
  desktopApiMismatchReason = "";
  return { status: desktopApiStatus, apiOrigin: activeDesktopApiOrigin, mismatchReason: "" };
}

export function getDesktopApiStatus(): DesktopApiStatus {
  if (!isDesktopTransportActive()) return "web";
  return desktopApiStatus;
}

export function getDesktopApiMismatchReason(): string {
  return desktopApiMismatchReason;
}

export function getActiveApiOrigin(): string {
  if (!isDesktopTransportActive()) return "";
  if (desktopApiStatus === "online" && activeDesktopApiOrigin) {
    return activeDesktopApiOrigin;
  }
  return "";
}

export function isDesktopApiConfigured(): boolean {
  if (!isDesktopTransportActive()) return true;
  return desktopApiStatus === "online" && activeDesktopApiOrigin.length > 0;
}

/** 统一构造 REST API 地址：Web 保持 `/api/v1${path}`，桌面使用 `${apiOrigin}/api/v1${path}`。 */
export function apiUrl(path: string): string {
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  if (!isDesktopTransportActive()) {
    return `${BASE}${normalizedPath}`;
  }
  if (!isDesktopApiConfigured()) {
    throw new ApiError(
      desktopApiStatus === "origin_mismatch" ? "API_ORIGIN_MISMATCH" : "DESKTOP_API_UNCONFIGURED",
      desktopApiMismatchReason || "桌面端尚未配置服务器地址，当前仅支持本地离线功能",
      0,
    );
  }
  return `${activeDesktopApiOrigin}${BASE}${normalizedPath}`;
}

export function libraryFileUrl(docId: number, versionId?: number | null): string {
  const prefix = isDesktopTransportActive() && activeDesktopApiOrigin ? `${activeDesktopApiOrigin}${BASE}` : BASE;
  const base = `${prefix}/library/${encodeURIComponent(String(docId))}/file`;
  if (versionId != null && Number.isFinite(versionId) && versionId > 0) {
    return `${base}?version=${encodeURIComponent(String(versionId))}`;
  }
  return base;
}

/* ==================== 凭据内存、工作区上下文与水合门控 ==================== */

export function setCsrf(token: string) {
  csrfToken = token;
}

export function getCsrf(): string {
  return csrfToken;
}

export function onCsrfRefreshed(handler: ((token: string) => void) | null): void {
  csrfRefreshHandler = handler;
}

export function setWorkspaceContext(workspaceId: string, generation: number): void {
  activeWorkspaceId = typeof workspaceId === "string" ? workspaceId.trim() : "";
  activeWorkspaceGeneration =
    typeof generation === "number" && Number.isInteger(generation) && generation > 0 ? generation : 0;
}

export function getWorkspaceContext(): { workspaceId: string; generation: number } {
  return {
    workspaceId: activeWorkspaceId,
    generation: activeWorkspaceGeneration,
  };
}

export function clearWorkspaceContext(): void {
  activeWorkspaceId = "";
  activeWorkspaceGeneration = 0;
}

export function onWorkspaceStale(handler: ((detail?: Record<string, unknown>) => void) | null): void {
  workspaceStaleHandler = handler;
}

export function triggerWorkspaceStale(detail?: Record<string, unknown>): void {
  workspaceStaleHandler?.(detail);
}

/** 首版桌面原生认证桥关闭，JS 层禁止持有明文 Bearer 令牌。 */
export function setDesktopBearerToken(_token: string) {
  if (!DESKTOP_NATIVE_AUTH_BRIDGE_ENABLED) {
    return;
  }
}

export function getDesktopBearerToken(): string {
  if (!DESKTOP_NATIVE_AUTH_BRIDGE_ENABLED) {
    return "";
  }
  return "";
}

export function clearDesktopAuthCredentialMemory(): void {
  // Plaintext token is never retained in JS memory.
}

export function onUnauthorized(handler: () => void) {
  unauthorizedHandler = handler;
}

export function triggerUnauthorized(): void {
  unauthorizedHandler?.();
}

export function beginDesktopHydration(): void {
  if (hydrating && hydrationPromise) return;
  hydrating = true;
  hydrationPromise = new Promise<void>((resolve) => {
    resolveHydration = resolve;
  });
}

export function completeDesktopHydration(): void {
  hydrating = false;
  const resolve = resolveHydration;
  resolveHydration = null;
  hydrationPromise = null;
  resolve?.();
}

export function isDesktopHydrating(): boolean {
  return hydrating;
}

/**
 * 水合期云端请求门控（§2.3）：
 * 水合未完成时等待有界 `hydrationPromise`（默认上限 2000ms），超时或中止返回 `SESSION_HYDRATING`，
 * 绝不发出无 Bearer 请求，绝不误触发 401 清理。
 */
export async function waitForSessionHydration(
  signal?: AbortSignal,
  timeoutMs = DEFAULT_HYDRATION_TIMEOUT_MS,
): Promise<void> {
  if (!hydrating || !hydrationPromise) return;
  if (signal?.aborted) {
    throw new ApiError("SESSION_HYDRATING", "桌面会话正在水合，已取消等待", 0);
  }
  const currentPromise = hydrationPromise;
  await new Promise<void>((resolve, reject) => {
    let settled = false;
    const finish = (err?: ApiError) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
      if (err) reject(err);
      else resolve();
    };
    const onAbort = () => finish(new ApiError("SESSION_HYDRATING", "桌面会话正在水合，已取消请求", 0));
    const timer = setTimeout(() => {
      finish(new ApiError("SESSION_HYDRATING", "桌面凭据恢复超时，请稍后重试", 0));
    }, timeoutMs);
    signal?.addEventListener("abort", onAbort, { once: true });
    currentPromise.then(() => finish(), () => finish());
  });
}

/* ==================== Abort / Timeout 组合工具 ==================== */

function combineTimeoutAndSignal(
  callerSignal?: AbortSignal,
  timeoutMs?: number,
): { signal?: AbortSignal; didTimeout: () => boolean; cleanup: () => void } {
  if (!timeoutMs || timeoutMs <= 0 || typeof AbortController === "undefined") {
    return { signal: callerSignal, didTimeout: () => false, cleanup: () => {} };
  }
  const controller = new AbortController();
  let timedOut = false;
  const onCallerAbort = () => {
    try {
      controller.abort((callerSignal as { reason?: unknown }).reason);
    } catch {
      controller.abort();
    }
  };
  if (callerSignal?.aborted) {
    onCallerAbort();
    return { signal: controller.signal, didTimeout: () => false, cleanup: () => {} };
  }
  callerSignal?.addEventListener("abort", onCallerAbort, { once: true });
  const timer = setTimeout(() => {
    timedOut = true;
    try {
      controller.abort(new ApiError("REQUEST_TIMEOUT", "请求超时，请检查网络连接", 0));
    } catch {
      controller.abort();
    }
  }, timeoutMs);
  return {
    signal: controller.signal,
    didTimeout: () => timedOut,
    cleanup: () => {
      clearTimeout(timer);
      callerSignal?.removeEventListener("abort", onCallerAbort);
    },
  };
}

/* ==================== REST / Blob / Stream 统一传输 ==================== */

type Options = {
  method?: string;
  body?: unknown;
  form?: FormData;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  timeoutMs?: number;
  skipHydrationGate?: boolean;
  omitAuth?: boolean;
  omitCsrf?: boolean;
  omitWorkspaceHeaders?: boolean;
  workspaceId?: string;
  workspaceGeneration?: number;
};

function needsWorkspacePreconditionHeaders(normalizedPath: string, isGetOrHead: boolean): boolean {
  const cleanPath = normalizedPath.split("?")[0].split("#")[0];
  if (cleanPath === "/system/session" || cleanPath === "/system/bootstrap") {
    return false;
  }
  if (!isGetOrHead) return true;
  return cleanPath === "/sync/pull";
}

export async function api<T>(path: string, options: Options = {}): Promise<T> {
  const desktop = isDesktopTransportActive();
  if (desktop && !options.skipHydrationGate) {
    await waitForSessionHydration(options.signal);
  }
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  const cleanPath = normalizedPath.split("?")[0].split("#")[0];
  const url = apiUrl(normalizedPath);
  const method = (options.method || "GET").toUpperCase();
  const isGetOrHead = method === "GET" || method === "HEAD";

  const wsId = options.workspaceId ?? activeWorkspaceId;
  const wsGen = options.workspaceGeneration ?? activeWorkspaceGeneration;

  const buildHeaders = (): Record<string, string> => {
    const headers: Record<string, string> = { ...(options.headers || {}) };
    if (!options.form && !isGetOrHead && options.body !== undefined && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    if (
      !desktop &&
      !isGetOrHead &&
      !options.omitCsrf &&
      cleanPath !== "/system/session" &&
      csrfToken &&
      !headers["X-CSRF-Token"]
    ) {
      headers["X-CSRF-Token"] = csrfToken;
    }
    if (
      !options.omitWorkspaceHeaders &&
      needsWorkspacePreconditionHeaders(cleanPath, isGetOrHead)
    ) {
      if (wsId && !headers["X-Workspace-Id"]) {
        headers["X-Workspace-Id"] = wsId;
      }
      if (wsGen > 0 && !headers["X-Workspace-Generation"]) {
        headers["X-Workspace-Generation"] = String(wsGen);
      }
    }
    return headers;
  };

  const executeFetch = async (headers: Record<string, string>): Promise<Response> => {
    const effectiveTimeout = options.timeoutMs ?? (desktop ? DEFAULT_DESKTOP_TIMEOUT_MS : undefined);
    const timeoutGuard = combineTimeoutAndSignal(options.signal, effectiveTimeout);
    try {
      return await fetch(url, {
        method,
        credentials: desktop ? "omit" : "include",
        ...(desktop ? { redirect: "error" as RequestRedirect } : {}),
        headers,
        body: options.form
          ? options.form
          : options.body !== undefined
            ? JSON.stringify(options.body)
            : undefined,
        signal: timeoutGuard.signal,
      });
    } catch (err) {
      if (timeoutGuard.didTimeout()) {
        throw new ApiError("REQUEST_TIMEOUT", "请求超时，请检查网络连接", 0);
      }
      throw err;
    } finally {
      timeoutGuard.cleanup();
    }
  };

  let response = await executeFetch(buildHeaders());
  let text = await response.text();
  let data = text ? safeJson(text) : null;

  // Web 写请求遇明确 403 CSRF_INVALID：同库同代通过 GET /system/bootstrap 刷新一次 CSRF 并重试
  if (
    !desktop &&
    !isGetOrHead &&
    !options.omitCsrf &&
    cleanPath !== "/system/session" &&
    response.status === 403 &&
    data &&
    typeof data === "object" &&
    (data as Record<string, unknown>).code === "CSRF_INVALID"
  ) {
    const bootRes = await fetch(apiUrl("/system/bootstrap"), {
      method: "GET",
      credentials: "include",
      signal: options.signal,
    });
    if (bootRes.status === 401) {
      unauthorizedHandler?.();
    } else if (bootRes.ok) {
      const bootText = await bootRes.text();
      const bootData = (bootText ? safeJson(bootText) : null) as Record<string, unknown> | null;
      if (bootData && typeof bootData === "object") {
        const bootWsId = typeof bootData.workspace_id === "string" ? bootData.workspace_id : "";
        const bootGen = typeof bootData.generation === "number" ? bootData.generation : 0;
        const sameWorkspace = (!wsId || bootWsId === wsId) && (!wsGen || bootGen === wsGen);
        if (!sameWorkspace) {
          workspaceStaleHandler?.({
            expected_workspace_id: wsId,
            actual_workspace_id: bootWsId,
            expected_generation: wsGen,
            actual_generation: bootGen,
          });
          throw new ApiError("WORKSPACE_STALE", "工作区状态已变更，请刷新工作区后重试", 409);
        }
        if (typeof bootData.csrf_token === "string" && bootData.csrf_token) {
          setCsrf(bootData.csrf_token);
          csrfRefreshHandler?.(bootData.csrf_token);
          const retryHeaders = buildHeaders();
          retryHeaders["X-CSRF-Token"] = bootData.csrf_token;
          response = await executeFetch(retryHeaders);
          text = await response.text();
          data = text ? safeJson(text) : null;
        }
      }
    }
  }

  if (response.status === 401 && cleanPath !== "/system/session") {
    unauthorizedHandler?.();
  }

  if (!response.ok) {
    const payload = (data || {}) as Record<string, unknown>;
    const code = String(payload.code || "REQUEST_FAILED");
    const detail = (payload.detail as Record<string, unknown>) || {};
    if (response.status === 409 && code === "WORKSPACE_STALE") {
      workspaceStaleHandler?.(detail);
    }
    throw new ApiError(
      code,
      String(payload.message || `请求失败（${response.status}）`),
      response.status,
      String(payload.request_id || ""),
      detail,
    );
  }
  return data as T;
}

export async function apiBlob(
  path: string,
  options: {
    headers?: Record<string, string>;
    signal?: AbortSignal;
    timeoutMs?: number;
    skipHydrationGate?: boolean;
  } = {},
): Promise<{ blob: Blob; etag: string | null; contentType: string }> {
  const desktop = isDesktopTransportActive();
  if (desktop && !options.skipHydrationGate) {
    await waitForSessionHydration(options.signal);
  }
  const url = apiUrl(path);
  const headers: Record<string, string> = { ...(options.headers || {}) };

  const timeoutGuard = combineTimeoutAndSignal(options.signal, options.timeoutMs);
  let response: Response;
  try {
    response = await fetch(url, {
      method: "GET",
      credentials: desktop ? "omit" : "include",
      ...(desktop ? { redirect: "error" as RequestRedirect } : {}),
      headers,
      signal: timeoutGuard.signal,
    });
  } catch (err) {
    if (timeoutGuard.didTimeout()) {
      throw new ApiError("REQUEST_TIMEOUT", "文件读取超时，请稍后重试", 0);
    }
    throw err;
  } finally {
    timeoutGuard.cleanup();
  }

  if (response.status === 401) {
    unauthorizedHandler?.();
  }

  if (!response.ok) {
    const text = await response.text().catch(() => "");
    const payload = ((text ? safeJson(text) : null) || {}) as Record<string, unknown>;
    throw new ApiError(
      String(payload.code || "REQUEST_FAILED"),
      String(payload.message || `文件读取失败（${response.status}）`),
      response.status,
      String(payload.request_id || ""),
      (payload.detail as Record<string, unknown>) || {},
    );
  }

  const blob = await response.blob();
  return {
    blob,
    etag: response.headers.get("ETag"),
    contentType: response.headers.get("Content-Type") || "application/pdf",
  };
}

export interface ApiStreamEvent {
  event: string;
  data: string;
}

export interface ApiStreamOptions {
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  timeoutMs?: number;
  maxBytes?: number;
  maxFrameBytes?: number;
  onEvent: (evt: ApiStreamEvent) => void;
}

/**
 * 冻结云端 SSE 传输 Helper（D8 / P2-04）：
 * - 固定 POST `fetch` + Bearer（桌面 `credentials:"omit"`, `redirect:"error"`, 无 CSRF），严禁 `EventSource`；
 * - 硬上限：默认总响应 ≤ 2 MiB、单帧 ≤ 64 KiB、总时长 ≤ 180 秒；
 * - 无论正常结束、取消、超时还是异常，均在 `finally` 中 `reader.cancel()` + `reader.releaseLock()` + 清计时器。
 */
export async function apiStream(path: string, options: ApiStreamOptions): Promise<void> {
  const desktop = isDesktopTransportActive();
  if (desktop) {
    await waitForSessionHydration(options.signal);
  }
  const url = apiUrl(path);
  const maxBytes = options.maxBytes ?? API_STREAM_MAX_BYTES;
  const maxFrameBytes = options.maxFrameBytes ?? API_STREAM_MAX_FRAME_BYTES;
  const timeoutMs = options.timeoutMs ?? API_STREAM_DEFAULT_TIMEOUT_MS;

  const headers: Record<string, string> = {
    Accept: "text/event-stream",
    "Content-Type": "application/json",
    ...(options.headers || {}),
  };
  if (!desktop && csrfToken && !headers["X-CSRF-Token"]) {
    headers["X-CSRF-Token"] = csrfToken;
  }
  if (activeWorkspaceId && !headers["X-Workspace-Id"]) {
    headers["X-Workspace-Id"] = activeWorkspaceId;
  }
  if (activeWorkspaceGeneration > 0 && !headers["X-Workspace-Generation"]) {
    headers["X-Workspace-Generation"] = String(activeWorkspaceGeneration);
  }

  const timeoutGuard = combineTimeoutAndSignal(options.signal, timeoutMs);
  let reader: ReadableStreamDefaultReader<Uint8Array> | null = null;
  const encoder = new TextEncoder();

  try {
    const response = await fetch(url, {
      method: "POST",
      credentials: desktop ? "omit" : "include",
      redirect: "error",
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: timeoutGuard.signal,
    });

    if (response.status === 401) {
      unauthorizedHandler?.();
    }

    if (!response.ok) {
      const text = await response.text().catch(() => "");
      const payload = ((text ? safeJson(text) : null) || {}) as Record<string, unknown>;
      throw new ApiError(
        String(payload.code || "STREAM_REQUEST_FAILED"),
        String(payload.message || `流式请求失败（${response.status}）`),
        response.status,
        String(payload.request_id || ""),
        (payload.detail as Record<string, unknown>) || {},
      );
    }

    if (!response.body || typeof response.body.getReader !== "function") {
      throw new ApiError("STREAM_UNAVAILABLE", "响应不支持流式读取", response.status);
    }

    reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8", { fatal: false });
    let totalBytes = 0;
    let lineBuffer = "";
    let currentEvent = "message";
    let dataLines: string[] = [];
    let currentFrameBytes = 0;

    const flushFrame = () => {
      if (dataLines.length === 0) {
        currentEvent = "message";
        currentFrameBytes = 0;
        return;
      }
      const evt: ApiStreamEvent = {
        event: currentEvent || "message",
        data: dataLines.join("\n"),
      };
      currentEvent = "message";
      dataLines = [];
      currentFrameBytes = 0;
      options.onEvent(evt);
    };

    const processLine = (rawLine: string) => {
      const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
      if (line === "") {
        flushFrame();
        return;
      }
      if (line.startsWith(":")) return;
      currentFrameBytes += encoder.encode(line).byteLength + 1;
      if (currentFrameBytes > maxFrameBytes) {
        throw new ApiError(
          "STREAM_FRAME_TOO_LARGE",
          `单条流式事件超过 ${maxFrameBytes} 字节上限`,
          0,
        );
      }
      const colonIdx = line.indexOf(":");
      const field = colonIdx >= 0 ? line.slice(0, colonIdx) : line;
      let val = colonIdx >= 0 ? line.slice(colonIdx + 1) : "";
      if (val.startsWith(" ")) val = val.slice(1);
      if (field === "event") {
        currentEvent = val || "message";
      } else if (field === "data") {
        dataLines.push(val);
      }
    };

    while (true) {
      if (timeoutGuard.signal?.aborted) {
        if (timeoutGuard.didTimeout()) {
          throw new ApiError("STREAM_TIMEOUT", "流式响应超时，已中止连接", 0);
        }
        throw new ApiError("STREAM_ABORTED", "流式请求已取消", 0);
      }
      const { done, value } = await reader.read();
      if (done) break;
      if (!value || value.byteLength === 0) continue;

      totalBytes += value.byteLength;
      if (totalBytes > maxBytes) {
        throw new ApiError(
          "STREAM_RESPONSE_TOO_LARGE",
          `流式响应超过 ${maxBytes} 字节上限`,
          0,
        );
      }

      lineBuffer += decoder.decode(value, { stream: true });
      if (encoder.encode(lineBuffer).byteLength > maxFrameBytes) {
        throw new ApiError(
          "STREAM_FRAME_TOO_LARGE",
          `单行流式事件超过 ${maxFrameBytes} 字节上限`,
          0,
        );
      }

      let nlIdx = lineBuffer.indexOf("\n");
      while (nlIdx >= 0) {
        const line = lineBuffer.slice(0, nlIdx);
        lineBuffer = lineBuffer.slice(nlIdx + 1);
        processLine(line);
        nlIdx = lineBuffer.indexOf("\n");
      }
    }

    lineBuffer += decoder.decode();
    if (lineBuffer.length > 0) {
      processLine(lineBuffer);
    }
    flushFrame();
  } catch (err) {
    if (timeoutGuard.didTimeout() && !(err instanceof ApiError)) {
      throw new ApiError("STREAM_TIMEOUT", "流式响应超时，已中止连接", 0);
    }
    throw err;
  } finally {
    timeoutGuard.cleanup();
    if (reader) {
      try {
        await reader.cancel();
      } catch {
        /* ignore cancel error */
      }
      try {
        reader.releaseLock();
      } catch {
        /* ignore release error */
      }
    }
  }
}

/** 仅供 Vitest 专项测试复位/覆写桌面传输态（不暴露运行时任意改址 UI）。 */
export function resetDesktopClientStateForTests(overrides?: {
  desktopMode?: boolean | null;
  frontendBuildOrigin?: string | null;
  allowLoopbackHttp?: boolean;
  apiStatus?: DesktopApiStatus;
  activeApiOrigin?: string;
}): void {
  desktopModeOverride = overrides?.desktopMode ?? null;
  frontendBuildApiOriginOverride =
    overrides && "frontendBuildOrigin" in overrides ? overrides.frontendBuildOrigin : undefined;
  frontendAllowLoopbackOverride = overrides?.allowLoopbackHttp;
  desktopApiStatus = overrides?.apiStatus ?? (overrides?.desktopMode ? "unconfigured" : "web");
  activeDesktopApiOrigin = overrides?.activeApiOrigin ?? "";
  desktopApiMismatchReason = "";
  csrfToken = "";
  activeWorkspaceId = "";
  activeWorkspaceGeneration = 0;
  completeDesktopHydration();
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

export function newRequestId(prefix = "req"): string {
  const random = Math.random().toString(36).slice(2, 10);
  return `${prefix}-${Date.now().toString(36)}-${random}`;
}

export function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  return newRequestId("key");
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleDateString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" });
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatMinutes(seconds: number): string {
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} 分钟`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} 小时 ${rest} 分钟` : `${hours} 小时`;
}

export function todayISO(): string {
  const now = new Date();
  const offset = now.getTimezoneOffset() * 60000;
  return new Date(now.getTime() - offset).toISOString().slice(0, 10);
}
