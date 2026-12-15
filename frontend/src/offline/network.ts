import { ref } from "vue";
import { ApiError, getActiveApiOrigin, isDesktopTransportActive } from "../api/client";
import type { CachedUserProfile, User } from "../api/types";

export const LAST_USER_STORAGE_KEY = "campus.offline.last_user";

const AUTH_SESSION_STATE_SYMBOL = Symbol.for("campus.offline.authSessionState");
const AUTH_FETCH_WRAPPED_SYMBOL = Symbol.for("campus.offline.authFetchWrapped");
const AUTH_FETCH_RAW_SYMBOL = Symbol.for("campus.offline.authFetchRaw");
const AUTH_FETCH_OWNER_SYMBOL = Symbol.for("campus.offline.authFetchOwner");
const MODULE_GUARD_OWNER = Symbol("campus.offline.authFetchGuardOwner");
const AUTH_ABORT_EXCLUDED_PATHS = new Set([
  "/api/v1/system/session",
]);

export class SessionStaleAbortError extends Error {
  readonly code = "SESSION_STALE";

  constructor(message = "auth session changed while request was in flight") {
    super(message);
    this.name = "AbortError";
  }
}

export class AuthFormUnauthorizedError extends ApiError {
  constructor(
    code = "REQUEST_FAILED",
    message = "请求失败（401）",
    requestId = "",
    detail: Record<string, unknown> = {},
  ) {
    super(code, message, 401, requestId, detail);
    this.name = "ApiError";
  }
}

export function isSessionStaleError(err: unknown): boolean {
  if (err instanceof SessionStaleAbortError) return true;
  if (err && typeof err === "object") {
    const e = err as { name?: unknown; code?: unknown };
    return e.name === "AbortError" && e.code === "SESSION_STALE";
  }
  return false;
}

type Auth401Context = { url: string; gen: number };

interface SharedAuthSessionState {
  authSessionGen: number;
  sessionAbortController: AbortController | null;
  pending401Queue: Auth401Context[];
}

function getSharedAuthSessionState(): SharedAuthSessionState {
  const g = globalThis as Record<symbol, unknown>;
  let state = g[AUTH_SESSION_STATE_SYMBOL] as SharedAuthSessionState | undefined;
  if (!state) {
    state = {
      authSessionGen: 1,
      sessionAbortController:
        typeof AbortController !== "undefined" ? new AbortController() : null,
      pending401Queue: [],
    };
    g[AUTH_SESSION_STATE_SYMBOL] = state;
  } else if (!state.sessionAbortController && typeof AbortController !== "undefined") {
    state.sessionAbortController = new AbortController();
  }
  return state;
}

export function getAuthSessionGen(): number {
  return getSharedAuthSessionState().authSessionGen;
}

export function getActiveSessionAbortSignal(): AbortSignal | undefined {
  return getSharedAuthSessionState().sessionAbortController?.signal;
}

export function bumpAuthSessionGen(): number {
  const state = getSharedAuthSessionState();
  const prev = state.sessionAbortController;
  state.authSessionGen += 1;
  state.sessionAbortController =
    typeof AbortController !== "undefined" ? new AbortController() : null;
  if (prev && !prev.signal.aborted) {
    try {
      prev.abort(new SessionStaleAbortError());
    } catch {
      try {
        prev.abort();
      } catch {
        /* ignore abort errors in older DOM shims */
      }
    }
  }
  return state.authSessionGen;
}

function enqueue401Context(url: string, gen: number): void {
  const state = getSharedAuthSessionState();
  const meta: Auth401Context = { url, gen };
  state.pending401Queue.push(meta);
  setTimeout(() => {
    const idx = state.pending401Queue.indexOf(meta);
    if (idx >= 0) {
      state.pending401Queue.splice(idx, 1);
    }
  }, 0);
}

export function consumeLast401Context(): { url: string; gen: number } | null {
  return getSharedAuthSessionState().pending401Queue.shift() ?? null;
}

/**
 * 仅提取属于当前目标校园 API 的 `/api/v1/...` 路径；
 * 桌面端严格比对 `apiOrigin`（绝不误拦截本机网关 127.0.0.1:3425/11434/1234 或第三方 URL）；
 * Web 端仅匹配相对 `/api/v1/` 或同源 `/api/v1/`。
 */
function extractTargetApiPathname(input: RequestInfo | URL): string | null {
  const rawUrl =
    typeof input === "string"
      ? input
      : input instanceof URL
        ? input.toString()
        : typeof Request !== "undefined" && input instanceof Request
          ? input.url
          : String(input);

  const desktop = isDesktopTransportActive();
  const activeOrigin = getActiveApiOrigin();

  if (rawUrl.startsWith("/")) {
    if (desktop) {
      // 桌面端业务请求走绝对 `${apiOrigin}/api/v1/...`；仍保留仅当无活跃 origin 时的相对路径兼容
      if (activeOrigin) return null;
    }
    const qIdx = rawUrl.indexOf("?");
    const noQuery = qIdx >= 0 ? rawUrl.slice(0, qIdx) : rawUrl;
    const hIdx = noQuery.indexOf("#");
    const clean = hIdx >= 0 ? noQuery.slice(0, hIdx) : noQuery;
    return clean.startsWith("/api/v1/") ? clean : null;
  }

  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return null;
  }

  if (desktop) {
    if (!activeOrigin || parsed.origin.toLowerCase() !== activeOrigin.toLowerCase()) {
      return null;
    }
  } else if (typeof window !== "undefined" && window.location?.origin) {
    if (parsed.origin.toLowerCase() !== window.location.origin.toLowerCase()) {
      return null;
    }
  }

  return parsed.pathname.startsWith("/api/v1/") ? parsed.pathname : null;
}

function combineAbortSignals(
  callerSignal?: AbortSignal | null,
  sessionSignal?: AbortSignal,
): { signal?: AbortSignal; cleanup: () => void } {
  if (!callerSignal && !sessionSignal) {
    return { signal: undefined, cleanup: () => {} };
  }
  if (!callerSignal) {
    return { signal: sessionSignal, cleanup: () => {} };
  }
  if (!sessionSignal) {
    return { signal: callerSignal, cleanup: () => {} };
  }
  if (typeof AbortController === "undefined") {
    return { signal: sessionSignal, cleanup: () => {} };
  }
  const combined = new AbortController();
  const abortFromCaller = () => {
    try {
      combined.abort((callerSignal as { reason?: unknown }).reason);
    } catch {
      combined.abort();
    }
  };
  const abortFromSession = () => {
    try {
      combined.abort(new SessionStaleAbortError());
    } catch {
      combined.abort();
    }
  };
  if (callerSignal.aborted) {
    abortFromCaller();
    return { signal: combined.signal, cleanup: () => {} };
  }
  if (sessionSignal.aborted) {
    abortFromSession();
    return { signal: combined.signal, cleanup: () => {} };
  }
  callerSignal.addEventListener("abort", abortFromCaller, { once: true });
  sessionSignal.addEventListener("abort", abortFromSession, { once: true });
  return {
    signal: combined.signal,
    cleanup: () => {
      callerSignal.removeEventListener("abort", abortFromCaller);
      sessionSignal.removeEventListener("abort", abortFromSession);
    },
  };
}

type TaggedFetch = typeof fetch & {
  [AUTH_FETCH_WRAPPED_SYMBOL]?: boolean;
  [AUTH_FETCH_RAW_SYMBOL]?: typeof fetch;
  [AUTH_FETCH_OWNER_SYMBOL]?: symbol;
};

/**
 * Idempotently wrap globalThis.fetch with auth-session generation tagging and per-session aborting
 * so stale REST 401/200 responses from an earlier session never trigger unauthorizedHandler or
 * leak back to callers without modifying locked api/client.ts.
 */
export function installAuthFetchGuard(): void {
  const current = globalThis.fetch as TaggedFetch | undefined;
  if (typeof current !== "function") {
    return;
  }
  if (
    current[AUTH_FETCH_WRAPPED_SYMBOL] &&
    current[AUTH_FETCH_OWNER_SYMBOL] === MODULE_GUARD_OWNER
  ) {
    return;
  }
  const rawFetch =
    current[AUTH_FETCH_WRAPPED_SYMBOL] && typeof current[AUTH_FETCH_RAW_SYMBOL] === "function"
      ? current[AUTH_FETCH_RAW_SYMBOL]
      : current;
  const wrapped: TaggedFetch = async function authGuardedFetch(
    input: RequestInfo | URL,
    init?: RequestInit,
  ): Promise<Response> {
    const pathname = extractTargetApiPathname(input);
    if (!pathname) {
      return rawFetch.call(globalThis, input, init);
    }

    const reqGen = getAuthSessionGen();
    if (AUTH_ABORT_EXCLUDED_PATHS.has(pathname)) {
      const res = await rawFetch.call(globalThis, input, init);
      if (res && res.status === 401) {
        let text = "";
        try {
          text = typeof res.text === "function" ? await res.text() : "";
        } catch {
          text = "";
        }
        let payload: Record<string, unknown> = {};
        if (text) {
          try {
            const parsed = JSON.parse(text);
            if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
              payload = parsed as Record<string, unknown>;
            }
          } catch {
            payload = {};
          }
        }
        const detail =
          payload.detail && typeof payload.detail === "object" && !Array.isArray(payload.detail)
            ? (payload.detail as Record<string, unknown>)
            : {};
        throw new AuthFormUnauthorizedError(
          String(payload.code || "REQUEST_FAILED"),
          String(payload.message || `请求失败（${res.status}）`),
          String(payload.request_id || ""),
          detail,
        );
      }
      return res;
    }

    const sessionSignal = getActiveSessionAbortSignal();
    if (sessionSignal?.aborted || reqGen !== getAuthSessionGen()) {
      throw new SessionStaleAbortError();
    }

    const reqSignal =
      init?.signal ??
      (typeof Request !== "undefined" && input instanceof Request ? input.signal : undefined);
    const combined = combineAbortSignals(reqSignal, sessionSignal);
    const nextInit = combined.signal ? { ...(init || {}), signal: combined.signal } : init;
    const fetchPromise = Promise.resolve(rawFetch.call(globalThis, input, nextInit));
    void fetchPromise.catch(() => {});

    let res: Response;
    try {
      res = await new Promise<Response>((resolve, reject) => {
        if (sessionSignal?.aborted || reqGen !== getAuthSessionGen()) {
          reject(new SessionStaleAbortError());
          return;
        }
        const onSessionAbort = () => {
          reject(new SessionStaleAbortError());
        };
        sessionSignal?.addEventListener("abort", onSessionAbort, { once: true });
        fetchPromise.then(
          (r) => {
            sessionSignal?.removeEventListener("abort", onSessionAbort);
            resolve(r);
          },
          (err) => {
            sessionSignal?.removeEventListener("abort", onSessionAbort);
            reject(err);
          },
        );
      });
    } finally {
      combined.cleanup();
    }

    if (reqGen !== getAuthSessionGen()) {
      throw new SessionStaleAbortError();
    }

    if (res && res.status === 401) {
      enqueue401Context(pathname, reqGen);
    }
    return res;
  };
  wrapped[AUTH_FETCH_WRAPPED_SYMBOL] = true;
  wrapped[AUTH_FETCH_RAW_SYMBOL] = rawFetch;
  wrapped[AUTH_FETCH_OWNER_SYMBOL] = MODULE_GUARD_OWNER;
  globalThis.fetch = wrapped;
}

export function uninstallAuthFetchGuard(): void {
  const current = globalThis.fetch as TaggedFetch | undefined;
  if (current && current[AUTH_FETCH_WRAPPED_SYMBOL] && current[AUTH_FETCH_RAW_SYMBOL]) {
    globalThis.fetch = current[AUTH_FETCH_RAW_SYMBOL];
  }
}

function readNavigatorOnline(): boolean {
  if (typeof navigator === "undefined" || typeof navigator.onLine !== "boolean") {
    return true;
  }
  return navigator.onLine;
}

export const isOnlineRef = ref<boolean>(readNavigatorOnline());
export const isNetworkDegradedRef = ref<boolean>(false);

let listenersAttached = false;
let onOnlineHook: (() => void) | null = null;
let onOfflineHook: (() => void) | null = null;

function handleOnline() {
  isOnlineRef.value = true;
  isNetworkDegradedRef.value = false;
  onOnlineHook?.();
}

function handleOffline() {
  isOnlineRef.value = false;
  onOfflineHook?.();
}

export function attachNetworkListeners(hooks?: { onOnline?: () => void; onOffline?: () => void }): void {
  if (hooks?.onOnline) onOnlineHook = hooks.onOnline;
  if (hooks?.onOffline) onOfflineHook = hooks.onOffline;
  isOnlineRef.value = readNavigatorOnline();
  if (listenersAttached || typeof window === "undefined") return;
  window.addEventListener("online", handleOnline);
  window.addEventListener("offline", handleOffline);
  listenersAttached = true;
}

export function syncOnlineFromNavigator(): boolean {
  const online = readNavigatorOnline();
  isOnlineRef.value = online;
  if (!online) return false;
  return true;
}

export function isBrowserOnline(): boolean {
  return syncOnlineFromNavigator();
}

export function markNetworkDegraded(degraded: boolean): void {
  isNetworkDegradedRef.value = degraded;
}

export function isEffectiveOnline(): boolean {
  return syncOnlineFromNavigator() && !isNetworkDegradedRef.value;
}

/**
 * Determine whether an error represents an offline / transport failure rather than an HTTP response.
 * Any error with positive HTTP status (including mocked ApiError classes) returns false.
 */
export function isNetworkError(err: unknown): boolean {
  if (!readNavigatorOnline()) return true;
  if (err && typeof err === "object") {
    const status = (err as { status?: unknown }).status;
    if (typeof status === "number" && status > 0) {
      return false;
    }
    const name = (err as { name?: unknown }).name;
    if (name === "AbortError") return false;
  }
  if (err instanceof TypeError) return true;
  if (err && typeof err === "object") {
    const code = (err as { code?: unknown }).code;
    if (
      code === "NETWORK_ERROR" ||
      code === "ECONNREFUSED" ||
      code === "ERR_NETWORK" ||
      code === "REQUEST_TIMEOUT"
    ) {
      return true;
    }
  }
  return false;
}

const SHA256_HEX_RE = /^[0-9a-f]{64}$/;

export function readLastUser(): CachedUserProfile | null {
  try {
    const raw = localStorage.getItem(LAST_USER_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<CachedUserProfile> | null;
    if (
      !parsed ||
      typeof parsed !== "object" ||
      typeof parsed.id !== "number" ||
      typeof parsed.username !== "string" ||
      (parsed.role !== "student" && parsed.role !== "admin")
    ) {
      return null;
    }
    const profile: CachedUserProfile = {
      id: parsed.id,
      username: parsed.username,
      role: parsed.role,
      display_name: typeof parsed.display_name === "string" ? parsed.display_name : "",
      department: typeof parsed.department === "string" ? parsed.department : "",
      grade: typeof parsed.grade === "string" ? parsed.grade : "",
      expired: parsed.expired === true,
    };
    if (typeof parsed.workspace_id === "string" && parsed.workspace_id.trim()) {
      profile.workspace_id = parsed.workspace_id.trim();
    }
    if (typeof parsed.generation === "number" && Number.isInteger(parsed.generation) && parsed.generation > 0) {
      profile.generation = parsed.generation;
    }
    if (typeof parsed.is_demo === "boolean") {
      profile.is_demo = parsed.is_demo;
    }
    if (typeof parsed.major === "string") {
      profile.major = parsed.major;
    }
    if (typeof parsed.graduation_year === "number" || parsed.graduation_year === null) {
      profile.graduation_year = parsed.graduation_year;
    }
    if (typeof parsed.school_id === "number") {
      profile.school_id = parsed.school_id;
    }
    if (typeof parsed.school_name === "string") {
      profile.school_name = parsed.school_name;
    }
    if (typeof parsed.token_fingerprint === "string" && SHA256_HEX_RE.test(parsed.token_fingerprint)) {
      profile.token_fingerprint = parsed.token_fingerprint;
    }
    return profile;
  } catch {
    return null;
  }
}

export function saveLastUser(
  user: User,
  expired = false,
  workspaceOrFingerprint?:
    | string
    | { workspace_id?: string; generation?: number; is_demo?: boolean; token_fingerprint?: string },
): void {
  if (!user || typeof user.id !== "number") return;
  try {
    const profile: CachedUserProfile = {
      id: user.id,
      username: user.username,
      role: user.role,
      display_name: user.display_name || "",
      department: user.department || "",
      grade: user.grade || "",
      expired: Boolean(expired),
    };
    if (typeof user.major === "string") profile.major = user.major;
    if (user.graduation_year !== undefined) profile.graduation_year = user.graduation_year;
    if (typeof user.school_id === "number") profile.school_id = user.school_id;
    if (typeof user.school_name === "string") profile.school_name = user.school_name;

    if (typeof workspaceOrFingerprint === "string") {
      if (SHA256_HEX_RE.test(workspaceOrFingerprint)) {
        profile.token_fingerprint = workspaceOrFingerprint;
      }
    } else if (workspaceOrFingerprint && typeof workspaceOrFingerprint === "object") {
      if (typeof workspaceOrFingerprint.workspace_id === "string" && workspaceOrFingerprint.workspace_id.trim()) {
        profile.workspace_id = workspaceOrFingerprint.workspace_id.trim();
      }
      if (
        typeof workspaceOrFingerprint.generation === "number" &&
        Number.isInteger(workspaceOrFingerprint.generation) &&
        workspaceOrFingerprint.generation > 0
      ) {
        profile.generation = workspaceOrFingerprint.generation;
      }
      if (typeof workspaceOrFingerprint.is_demo === "boolean") {
        profile.is_demo = workspaceOrFingerprint.is_demo;
      }
      if (
        typeof workspaceOrFingerprint.token_fingerprint === "string" &&
        SHA256_HEX_RE.test(workspaceOrFingerprint.token_fingerprint)
      ) {
        profile.token_fingerprint = workspaceOrFingerprint.token_fingerprint;
      }
    }
    localStorage.setItem(LAST_USER_STORAGE_KEY, JSON.stringify(profile));
  } catch {
    /* ignore storage quota failures */
  }
}

/** Mark last_user expired ONLY if an entry already exists; never fabricate one on anonymous boot. */
export function markLastUserExpiredIfExists(): void {
  try {
    const raw = localStorage.getItem(LAST_USER_STORAGE_KEY);
    if (!raw) return;
    const existing = readLastUser();
    if (!existing) return;
    existing.expired = true;
    localStorage.setItem(LAST_USER_STORAGE_KEY, JSON.stringify(existing));
  } catch {
    /* ignore storage errors */
  }
}

export function clearLastUser(): void {
  try {
    localStorage.removeItem(LAST_USER_STORAGE_KEY);
  } catch {
    /* ignore */
  }
}
