/**
 * M4-A Tauri 2 桌面原生桥接层（零新增 npm 依赖，基于官方 withGlobalTauri window.__TAURI__）。
 *
 * 严格遵循冻结 v1.3 §4、§5、§6、§7.2（10 个自定义命令 + 5 项标题栏窗口控制 + 2 项事件监听）：
 * - 禁止引入 @tauri-apps/api；
 * - 禁止调用未授权的 hide/show/unminimize/setFocus/internalToggleMaximize/emit/desktop_notify；
 * - Web 浏览器环境下零副作用安全降级。
 */
import type { LlmLocalPreset } from "./types";

export type DesktopLoopbackHost = "ipv4" | "localhost" | "ipv6";

export interface DesktopRuntimeConfig {
  api_origin: string | null;
  mode: "development" | "acceptance" | "production" | string;
  acceptance_build: boolean;
  desktop_origin: string;
  realm_changed: boolean;
  previous_api_origin: string | null;
  global_shortcut: string;
  shortcut_registered: boolean;
  app_version: string;
}

export interface DesktopLoadTokenResult {
  token: string | null;
  token_sha256: string | null;
  gen: number;
}

export interface DesktopSaveTokenResult {
  saved: boolean;
  token_sha256: string | null;
  gen: number;
}

export interface DesktopClearTokenResult {
  cleared: boolean;
  gen: number;
}

export interface DesktopListModelsRequest {
  preset: LlmLocalPreset;
  loopback_host?: DesktopLoopbackHost;
}

export interface DesktopListModelsResponse {
  models: string[];
  endpoint_used: string;
}

export interface DesktopGatewayChatMessage {
  role: "system" | "user" | "assistant";
  content: string;
}

export interface DesktopChatStartRequest {
  request_id: string;
  preset: LlmLocalPreset;
  loopback_host?: DesktopLoopbackHost;
  model: string;
  messages: DesktopGatewayChatMessage[];
  temperature?: number;
  max_tokens?: number;
  top_p?: number;
}

export interface DesktopChatStartResponse {
  accepted: boolean;
}

export interface DesktopChatCancelResponse {
  cancelled: boolean;
}

export interface DesktopGatewayChunkPayload {
  request_id: string;
  delta: string;
}

export interface DesktopGatewayDonePayload {
  request_id: string;
  text: string;
  finish_reason: string | null;
}

export interface DesktopGatewayErrorPayload {
  request_id: string;
  code: string;
  message: string;
}

export type DesktopFocusPhase = "idle" | "running" | "paused" | "break";

export interface DesktopTrayFocusRequest {
  phase: DesktopFocusPhase;
  remaining_seconds: number;
  ends_at_ms?: number | null;
  session_key?: string | null;
}

export interface DesktopTrayFocusResponse {
  updated: boolean;
}

export type DesktopReminderKind = "class_soon" | "ddl_due";

export interface DesktopReminderDescriptor {
  dedup_key: string;
  kind: DesktopReminderKind;
  due_at_ms: number;
  title: string;
  body: string;
  route_path?: string | null;
}

export interface DesktopRemindersSyncResponse {
  accepted: number;
  rejected: number;
}

export interface DesktopUpdateStatus {
  enabled: boolean;
  status: string;
  current_version: string;
}

export interface DesktopExternalLinkBlockedPayload {
  url: string;
}

export interface TauriEventObject<T> {
  event: string;
  id: number;
  payload: T;
}

export interface TauriGlobalWindowHandle {
  startDragging: () => Promise<void>;
  minimize: () => Promise<void>;
  toggleMaximize: () => Promise<void>;
  close: () => Promise<void>;
  isMaximized: () => Promise<boolean>;
}

export interface TauriGlobalApi {
  core: {
    invoke: <T = unknown>(cmd: string, args?: Record<string, unknown>) => Promise<T>;
  };
  event: {
    listen: <T = unknown>(
      event: string,
      handler: (event: TauriEventObject<T>) => void,
    ) => Promise<() => void>;
  };
  window: {
    getCurrentWindow: () => TauriGlobalWindowHandle;
  };
}

declare global {
  interface Window {
    __TAURI__?: TauriGlobalApi;
    __TAURI_INTERNALS__?: Record<string, unknown>;
  }
}

/** 统一桌面运行时检测：优先检查官方 withGlobalTauri 桥，兼顾既有 __TAURI_INTERNALS__ 探测。 */
export function isTauriRuntime(): boolean {
  if (typeof window === "undefined") return false;
  if (window.__TAURI__?.core && typeof window.__TAURI__.core.invoke === "function") {
    return true;
  }
  return Boolean(window.__TAURI_INTERNALS__);
}

function getTauriBridge(): TauriGlobalApi | null {
  if (typeof window === "undefined") return null;
  const bridge = window.__TAURI__;
  if (bridge?.core && typeof bridge.core.invoke === "function") {
    return bridge;
  }
  return null;
}

export class DesktopBridgeError extends Error {
  code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = "DesktopBridgeError";
    this.code = code;
  }
}

function normalizeInvokeError(err: unknown): DesktopBridgeError {
  if (err instanceof DesktopBridgeError) return err;
  if (err && typeof err === "object") {
    const rec = err as { code?: unknown; message?: unknown };
    if (typeof rec.code === "string" && rec.code) {
      return new DesktopBridgeError(
        rec.code,
        typeof rec.message === "string" && rec.message ? rec.message : rec.code,
      );
    }
    if (typeof rec.message === "string" && rec.message) {
      return new DesktopBridgeError("DESKTOP_IPC_ERROR", rec.message);
    }
  }
  if (typeof err === "string" && err) {
    try {
      const parsed = JSON.parse(err) as { code?: unknown; message?: unknown };
      if (typeof parsed?.code === "string") {
        return new DesktopBridgeError(
          parsed.code,
          typeof parsed.message === "string" ? parsed.message : parsed.code,
        );
      }
    } catch {
      /* plain string error */
    }
    return new DesktopBridgeError("DESKTOP_IPC_ERROR", err);
  }
  return new DesktopBridgeError("DESKTOP_IPC_ERROR", "桌面原生调用失败");
}

async function invokeDesktop<T>(cmd: string, args?: Record<string, unknown>): Promise<T> {
  const bridge = getTauriBridge();
  if (!bridge) {
    throw new DesktopBridgeError("DESKTOP_BRIDGE_UNAVAILABLE", "当前环境不支持桌面原生桥接");
  }
  try {
    return await bridge.core.invoke<T>(cmd, args);
  } catch (err) {
    throw normalizeInvokeError(err);
  }
}

/**
 * Per-origin 凭据串行辅助队列（§4.1）：
 * 作为前端顺序优化，真正并发安全由 Rust per-origin Mutex + save/clear 双侧 CAS 兜底。
 */
const credentialOriginQueues = new Map<string, Promise<unknown>>();

function enqueueOriginCredentialOp<T>(origin: string, task: () => Promise<T>): Promise<T> {
  const key = origin || "__default__";
  const prev = credentialOriginQueues.get(key) ?? Promise.resolve();
  const next = prev.catch(() => {}).then(task);
  const tail = next.finally(() => {
    if (credentialOriginQueues.get(key) === tail) {
      credentialOriginQueues.delete(key);
    }
  });
  credentialOriginQueues.set(key, tail);
  return next;
}

/* ==================== 10 个自定义命令封装（§7.2 #8–#17） ==================== */

export function getDesktopRuntimeConfig(): Promise<DesktopRuntimeConfig> {
  return invokeDesktop<DesktopRuntimeConfig>("desktop_get_runtime_config");
}

export function saveDesktopToken(params: {
  origin: string;
  token: string;
  expectedGen: number;
}): Promise<DesktopSaveTokenResult> {
  return enqueueOriginCredentialOp(params.origin, () =>
    invokeDesktop<DesktopSaveTokenResult>("desktop_auth_save_token", {
      origin: params.origin,
      token: params.token,
      expectedGen: params.expectedGen,
    }),
  );
}

export function loadDesktopToken(origin: string): Promise<DesktopLoadTokenResult> {
  return enqueueOriginCredentialOp(origin, () =>
    invokeDesktop<DesktopLoadTokenResult>("desktop_auth_load_token", {
      origin,
    }),
  );
}

/**
 * CAS 删除凭据（P1-02 / P2-10）：严禁暴露 force:true，必须传入 expectedTokenSha256 与 expectedGen。
 */
export function clearDesktopToken(params: {
  origin: string;
  expectedTokenSha256: string;
  expectedGen: number;
}): Promise<DesktopClearTokenResult> {
  return enqueueOriginCredentialOp(params.origin, () =>
    invokeDesktop<DesktopClearTokenResult>("desktop_auth_clear_token", {
      origin: params.origin,
      expectedTokenSha256: params.expectedTokenSha256,
      expectedGen: params.expectedGen,
    }),
  );
}

export function listLocalGatewayModels(
  req: DesktopListModelsRequest,
): Promise<DesktopListModelsResponse> {
  return invokeDesktop<DesktopListModelsResponse>("local_gateway_list_models", { req });
}

export function startLocalGatewayChat(
  req: DesktopChatStartRequest,
): Promise<DesktopChatStartResponse> {
  return invokeDesktop<DesktopChatStartResponse>("local_gateway_chat_start", { req });
}

export function cancelLocalGatewayChat(requestId: string): Promise<DesktopChatCancelResponse> {
  return invokeDesktop<DesktopChatCancelResponse>("local_gateway_cancel", {
    req: { request_id: requestId },
  });
}

export async function syncDesktopTrayFocus(
  req: DesktopTrayFocusRequest,
): Promise<DesktopTrayFocusResponse | null> {
  if (!getTauriBridge()) return null;
  try {
    return await invokeDesktop<DesktopTrayFocusResponse>("desktop_tray_set_focus", { req });
  } catch {
    return null;
  }
}

export async function syncDesktopReminders(
  items: DesktopReminderDescriptor[],
): Promise<DesktopRemindersSyncResponse | null> {
  if (!getTauriBridge()) return null;
  return invokeDesktop<DesktopRemindersSyncResponse>("desktop_reminders_sync", {
    req: { items },
  });
}

export function getDesktopUpdateStatus(): Promise<DesktopUpdateStatus> {
  return invokeDesktop<DesktopUpdateStatus>("desktop_get_update_status");
}

/* ==================== 5 项标题栏窗口控制（§7.2 #3–#7） ==================== */

function getCurrentDesktopWindow(): TauriGlobalWindowHandle | null {
  const bridge = getTauriBridge();
  if (!bridge?.window || typeof bridge.window.getCurrentWindow !== "function") {
    return null;
  }
  try {
    return bridge.window.getCurrentWindow();
  } catch {
    return null;
  }
}

export async function startWindowDrag(): Promise<void> {
  const win = getCurrentDesktopWindow();
  if (!win) return;
  await win.startDragging();
}

export async function minimizeWindow(): Promise<void> {
  const win = getCurrentDesktopWindow();
  if (!win) return;
  await win.minimize();
}

export async function toggleMaximizeWindow(): Promise<void> {
  const win = getCurrentDesktopWindow();
  if (!win) return;
  await win.toggleMaximize();
}

export async function closeWindow(): Promise<void> {
  const win = getCurrentDesktopWindow();
  if (!win) return;
  await win.close();
}

export async function isWindowMaximized(): Promise<boolean> {
  const win = getCurrentDesktopWindow();
  if (!win) return false;
  try {
    return Boolean(await win.isMaximized());
  } catch {
    return false;
  }
}

/* ==================== 2 项事件只读监听（§7.2 #1–#2） ==================== */

export async function listenDesktopEvent<T>(
  eventName: string,
  handler: (payload: T) => void,
): Promise<() => void> {
  const bridge = getTauriBridge();
  if (!bridge?.event || typeof bridge.event.listen !== "function") {
    return () => {};
  }
  const unlisten = await bridge.event.listen<T>(eventName, (evt) => {
    handler(evt.payload);
  });
  return () => {
    try {
      unlisten();
    } catch {
      /* ignore unlisten error */
    }
  };
}

export function listenFocusAssistant(handler: () => void): Promise<() => void> {
  return listenDesktopEvent<Record<string, unknown>>("desktop://focus-assistant", () => {
    handler();
  });
}

export function listenExternalLinkBlocked(
  handler: (payload: DesktopExternalLinkBlockedPayload) => void,
): Promise<() => void> {
  return listenDesktopEvent<DesktopExternalLinkBlockedPayload>(
    "desktop://external-link-blocked",
    (payload) => {
      if (payload && typeof payload.url === "string") {
        handler(payload);
      }
    },
  );
}

export function listenWindowResize(handler: () => void): Promise<() => void> {
  return listenDesktopEvent<unknown>("tauri://resize", () => {
    handler();
  });
}

/* ==================== 活跃流与会话隔离钩子（供 A→B 切换 / 登出统一中止） ==================== */

const activeLocalGatewayRequests = new Set<string>();
const sessionCleanupHooks = new Set<() => void>();

export function registerActiveGatewayRequest(requestId: string): void {
  if (requestId) activeLocalGatewayRequests.add(requestId);
}

export function unregisterActiveGatewayRequest(requestId: string): void {
  activeLocalGatewayRequests.delete(requestId);
}

export async function cancelAllActiveLocalGatewayStreams(): Promise<void> {
  const ids = Array.from(activeLocalGatewayRequests);
  activeLocalGatewayRequests.clear();
  if (!getTauriBridge() || ids.length === 0) return;
  await Promise.allSettled(ids.map((id) => cancelLocalGatewayChat(id)));
}

export function registerSessionCleanupHook(fn: () => void): () => void {
  sessionCleanupHooks.add(fn);
  return () => {
    sessionCleanupHooks.delete(fn);
  };
}

export function runSessionCleanupHooks(): void {
  for (const fn of Array.from(sessionCleanupHooks)) {
    try {
      fn();
    } catch {
      /* ignore individual cleanup hook errors */
    }
  }
}
