import { ElMessage } from "element-plus";
import {
  apiUrl,
  getWorkspaceContext,
  isDesktopTransportActive,
  triggerWorkspaceStale,
  waitForSessionHydration,
} from "../api/client";
import type {
  ConflictRecord,
  LibraryDocument,
  SyncEntity,
  SyncPullItem,
  SyncPullResponse,
  SyncPushResponse,
  SyncPushResult,
  User,
  WikiPageStatus,
} from "../api/types";
import { invalidateBm25Cache } from "./bm25";
import {
  appendConflictInTx,
  assertWriteGate,
  bumpPersistedAuthEpochIfOpen,
  bumpRuntimeAuthEpochSync,
  closeActiveUserDb,
  getActiveLocalDb,
  getActiveOfflineUserId,
  getConflicts,
  getMetaValue,
  getRuntimeAuthEpoch,
  hasIndexedDB,
  openUserDb,
  removeConflictsForEntityInTx,
  WriteGateError,
  type CampusLocalDB,
} from "./db";
import {
  attachNetworkListeners,
  bumpAuthSessionGen,
  consumeLast401Context,
  getAuthSessionGen,
  installAuthFetchGuard,
  isBrowserOnline,
  isEffectiveOnline,
  isNetworkError,
  isSessionStaleError,
  markLastUserExpiredIfExists,
  markNetworkDegraded,
} from "./network";
import {
  computeBackoffMs,
  normalizeIntervals,
  projectWireOp,
  selectPushBatch,
  toUtcIso,
  updateSubsequentPendingBaseVersionInTx,
} from "./outbox";
import {
  localDateISO,
  normalizeFocusTargetMinutes,
  reconcilePersonalDocCachesLocal,
} from "./repository";
import type {
  LocalDailyCheckin,
  LocalFocusInterval,
  LocalFocusSession,
  LocalPersonalWikiPage,
  LocalPreferencePeriod,
  LocalStudyPlan,
  LocalStudyTask,
  LocalUserPreference,
  OutboxOp,
} from "./types";
import { uuidv7 } from "./uuidv7";

export type SyncStatus = "idle" | "syncing" | "offline" | "paused_auth" | "error";

export interface SyncSnapshot {
  status: SyncStatus;
  pendingCount: number;
  failedCount: number;
  reconcilingCount: number;
  failedOps: OutboxOp[];
  conflicts: ConflictRecord[];
  lastSyncedAt: string | null;
  lastError: string | null;
}

const PULL_ORDER: Record<SyncEntity, number> = {
  study_plan: 0,
  study_task: 1,
  focus_session: 2,
  daily_checkin: 3,
  user_preference: 4,
  personal_wiki_page: 5,
};

function parseWikiBacklinks(raw: unknown): string[] {
  if (Array.isArray(raw)) {
    return raw.map((x) => String(x).trim()).filter((x) => x.length > 0).slice(0, 64);
  }
  if (typeof raw === "string") {
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        return parsed.map((x) => String(x).trim()).filter((x) => x.length > 0).slice(0, 64);
      }
    } catch {
      return [];
    }
  }
  return [];
}

function isPrivacyPurgeWikiItem(item: SyncPullItem): boolean {
  if (item.entity !== "personal_wiki_page") return false;
  const reason = item.delete_reason ?? (item.payload?.delete_reason as string | undefined);
  return reason === "privacy_purge";
}

/** R3 通道 B（隐私 Purge）：彻底清除本地 Wiki 行、Outbox 与该 client_uuid 全部历史冲突，严禁写冲突正文。 */
async function purgePersonalWikiLocalInTx(
  db: CampusLocalDB,
  clientUuid: string,
): Promise<void> {
  await db.personal_wiki_pages.delete(clientUuid);
  const ops = await db.sync_outbox.where("client_uuid").equals(clientUuid).toArray();
  for (const op of ops) {
    if (op.entity === "personal_wiki_page" && op.seq != null) {
      await db.sync_outbox.delete(op.seq);
    }
  }
  await removeConflictsForEntityInTx(db, "personal_wiki_page", clientUuid);
}

/** R3 通道 A（普通远端删除 user_delete / doc_delete）：先保存本地未同步 Markdown 副本至 sync_meta.conflicts，再删本地行与 Outbox。 */
async function preserveWikiDraftConflictAndRemoveInTx(
  db: CampusLocalDB,
  clientUuid: string,
  entityTitle: string,
  localPayload: Record<string, unknown>,
  serverPayload: Record<string, unknown> | null,
  reason = "ENTITY_DELETED",
): Promise<void> {
  const existing = await db.personal_wiki_pages.get(clientUuid);
  const mergedLocalPayload: Record<string, unknown> = { ...localPayload };
  if (existing && mergedLocalPayload.body_md === undefined && existing.body_md) {
    mergedLocalPayload.body_md = existing.body_md;
  }
  if (existing && mergedLocalPayload.title === undefined && existing.title) {
    mergedLocalPayload.title = existing.title;
  }
  if (existing && mergedLocalPayload.slug === undefined && existing.slug) {
    mergedLocalPayload.slug = existing.slug;
  }

  await appendConflictInTx(db, {
    id: uuidv7(),
    entity: "personal_wiki_page",
    client_uuid: clientUuid,
    entity_title: entityTitle || existing?.title || existing?.slug || "个人 Wiki",
    reason,
    local_summary: summarizeRecord(mergedLocalPayload),
    server_summary: "服务端已删除（原稿已保留于冲突中心供复制）",
    local_payload: mergedLocalPayload,
    server_payload: serverPayload,
    created_at: new Date().toISOString(),
    unread: true,
  });

  const ops = await db.sync_outbox.where("client_uuid").equals(clientUuid).toArray();
  for (const op of ops) {
    if (op.entity === "personal_wiki_page" && op.seq != null) {
      await db.sync_outbox.delete(op.seq);
    }
  }
  await db.personal_wiki_pages.delete(clientUuid);
}

let syncCsrfToken = "";
let syncStatus: SyncStatus = isBrowserOnline() ? "idle" : "offline";
let currentLastError: string | null = null;
let inFlightPromise: Promise<void> | null = null;
let rerunRequested = false;
let debounceTimer: ReturnType<typeof setTimeout> | null = null;
let retryTimer: ReturnType<typeof setTimeout> | null = null;
let visibilityBound = false;
let syncSessionToken = 1;

let hooks: {
  onAuthExpired?: (userId: number | null) => void;
  onCsrfRefreshed?: (token: string) => void;
  onDataChanged?: () => void;
  onWorkspaceStale?: () => void;
} = {};

const subscribers = new Set<(snap: SyncSnapshot) => void>();

export function setSyncCsrf(token: string): void {
  syncCsrfToken = token;
}

export function setSyncHooks(next: typeof hooks): void {
  hooks = { ...hooks, ...next };
}

function notifyWarning(message: string, duration = 5000): void {
  try {
    ElMessage.warning({ message, duration });
  } catch {
    /* ignore in headless env without DOM mount */
  }
}

function notifyError(message: string): void {
  try {
    ElMessage.error(message);
  } catch {
    /* ignore in headless env without DOM mount */
  }
}

export async function getSyncSnapshot(): Promise<SyncSnapshot> {
  const db = getActiveLocalDb();
  if (!db || !db.isOpen()) {
    return {
      status: syncStatus,
      pendingCount: 0,
      failedCount: 0,
      reconcilingCount: 0,
      failedOps: [],
      conflicts: [],
      lastSyncedAt: null,
      lastError: currentLastError,
    };
  }
  try {
    const [outbox, conflicts, lastSyncedAt] = await Promise.all([
      db.sync_outbox.toArray(),
      getConflicts(db),
      getMetaValue<string | null>(db, "last_synced_at", null),
    ]);
    return {
      status: syncStatus,
      pendingCount: outbox.filter((o) => o.status === "pending").length,
      failedCount: outbox.filter((o) => o.status === "failed_permanent").length,
      reconcilingCount: outbox.filter((o) => o.status === "reconciling").length,
      failedOps: outbox.filter((o) => o.status === "failed_permanent"),
      conflicts,
      lastSyncedAt,
      lastError: currentLastError,
    };
  } catch {
    return {
      status: syncStatus,
      pendingCount: 0,
      failedCount: 0,
      reconcilingCount: 0,
      failedOps: [],
      conflicts: [],
      lastSyncedAt: null,
      lastError: currentLastError,
    };
  }
}

export function subscribeSyncState(
  fn: (snap: SyncSnapshot) => void,
): () => void {
  subscribers.add(fn);
  void emitSnapshot();
  return () => {
    subscribers.delete(fn);
  };
}

export async function emitSnapshot(): Promise<void> {
  if (subscribers.size === 0) return;
  const snap = await getSyncSnapshot();
  for (const fn of subscribers) {
    fn(snap);
  }
}

function clearTimers(): void {
  if (debounceTimer) {
    clearTimeout(debounceTimer);
    debounceTimer = null;
  }
  if (retryTimer) {
    clearTimeout(retryTimer);
    retryTimer = null;
  }
}

function ensureGlobalSyncListeners(): void {
  attachNetworkListeners({
    onOnline: () => {
      currentLastError = null;
      if (syncStatus === "offline" && getActiveLocalDb()) {
        syncStatus = "idle";
      }
      if (getActiveLocalDb() && syncStatus !== "paused_auth") {
        void syncNow();
      } else {
        void emitSnapshot();
      }
    },
    onOffline: () => {
      syncStatus = "offline";
      void emitSnapshot();
    },
  });
  if (!visibilityBound && typeof document !== "undefined") {
    document.addEventListener("visibilitychange", () => {
      if (
        document.visibilityState === "visible" &&
        getActiveLocalDb() &&
        syncStatus !== "paused_auth" &&
        isEffectiveOnline()
      ) {
        void syncNow();
      }
    });
    visibilityBound = true;
  }
}

/** Synchronously verify that active DB, user ID, auth epoch, and optional session generation still match. */
function isSameAuthContext(
  db: CampusLocalDB,
  userId: number,
  epoch: number,
  authGen?: number,
): boolean {
  if (authGen !== undefined && getAuthSessionGen() !== authGen) {
    return false;
  }
  return (
    getActiveLocalDb() === db &&
    getActiveOfflineUserId() === userId &&
    getRuntimeAuthEpoch() === epoch
  );
}

/** Pause sync synchronously in memory without opening or touching IndexedDB. */
export function pauseSyncMemoryOnly(): void {
  syncSessionToken += 1;
  bumpRuntimeAuthEpochSync();
  clearTimers();
  syncStatus = "paused_auth";
  inFlightPromise = null;
  rerunRequested = false;
  void emitSnapshot();
}

async function pauseSyncForAuthWithToken(pauseToken: number): Promise<number> {
  clearTimers();
  syncStatus = "paused_auth";
  inFlightPromise = null;
  rerunRequested = false;
  const ownEpoch = await bumpPersistedAuthEpochIfOpen();
  if (syncSessionToken === pauseToken) {
    void emitSnapshot();
  }
  return ownEpoch;
}

/** Pause sync immediately on 401 and conditionally persist auth_epoch if DB is already open. */
export async function pauseSyncForAuth(): Promise<void> {
  const pauseToken = ++syncSessionToken;
  await pauseSyncForAuthWithToken(pauseToken);
}

/**
 * Create the global api/client.ts unauthorized handler anchored on the active session generation
 * captured when fetch ran, preventing stale User A REST 401s or login-form 401s from resetting User B.
 */
export function createAppUnauthorizedHandler(deps: {
  onReset: () => void;
  onRedirect?: () => void;
}): () => void {
  installAuthFetchGuard();
  return () => {
    const meta = consumeLast401Context();
    if (meta) {
      if (meta.gen !== getAuthSessionGen()) {
        return;
      }
      if (meta.url === "/api/v1/system/session") {
        return;
      }
      if (meta.url === "/api/v1/system/bootstrap") {
        pauseSyncMemoryOnly();
        markLastUserExpiredIfExists();
        deps.onReset();
        deps.onRedirect?.();
        return;
      }
    }

    markLastUserExpiredIfExists();
    const db = getActiveLocalDb();
    const uid = getActiveOfflineUserId();
    if (db && uid != null) {
      const pauseToken = ++syncSessionToken;
      clearTimers();
      syncStatus = "paused_auth";
      inFlightPromise = null;
      rerunRequested = false;
      deps.onReset();
      void bumpPersistedAuthEpochIfOpen().then(() => {
        if (syncSessionToken === pauseToken) {
          void emitSnapshot();
        }
      });
    } else {
      pauseSyncMemoryOnly();
      deps.onReset();
    }
    deps.onRedirect?.();
  };
}

export async function startSyncForUser(
  user: User,
  options: {
    bumpPersistedEpoch?: boolean;
    expectedAuthSessionGen?: number;
    workspaceId?: string;
    generation?: number;
  } = {},
): Promise<CampusLocalDB | null> {
  installAuthFetchGuard();
  ensureGlobalSyncListeners();
  if (
    options.expectedAuthSessionGen !== undefined &&
    getAuthSessionGen() !== options.expectedAuthSessionGen
  ) {
    return null;
  }
  const prevUserId = getActiveOfflineUserId();
  if (
    options.expectedAuthSessionGen === undefined &&
    prevUserId !== null &&
    prevUserId !== user.id
  ) {
    bumpAuthSessionGen();
  }
  const startGen = options.expectedAuthSessionGen ?? getAuthSessionGen();
  syncSessionToken += 1;
  clearTimers();
  inFlightPromise = null;
  rerunRequested = false;
  if (!hasIndexedDB()) {
    return null;
  }
  const db = await openUserDb(user.id, {
    bumpPersistedEpoch: options.bumpPersistedEpoch ?? true,
    expectedAuthSessionGen: startGen,
    workspaceId: options.workspaceId,
    generation: options.generation,
  });
  if (!db || getAuthSessionGen() !== startGen) {
    return null;
  }
  syncSessionToken += 1;
  syncStatus = isBrowserOnline() ? "idle" : "offline";
  currentLastError = null;
  await emitSnapshot();
  if (isEffectiveOnline() && db && getAuthSessionGen() === startGen) {
    void syncNow();
  }
  return db;
}

export async function stopSync(options?: {
  bumpEpoch?: boolean;
  clearReadOnlyCachesIfOutboxEmpty?: boolean;
  expectedAuthSessionGen?: number;
}): Promise<void> {
  if (
    options?.expectedAuthSessionGen !== undefined &&
    getAuthSessionGen() !== options.expectedAuthSessionGen
  ) {
    return;
  }
  syncSessionToken += 1;
  clearTimers();
  inFlightPromise = null;
  rerunRequested = false;
  syncStatus = isBrowserOnline() ? "idle" : "offline";
  await closeActiveUserDb({
    bumpEpoch: options?.bumpEpoch ?? true,
    clearReadOnlyCachesIfOutboxEmpty:
      options?.clearReadOnlyCachesIfOutboxEmpty ?? false,
    expectedAuthSessionGen: options?.expectedAuthSessionGen,
  });
  if (
    options?.expectedAuthSessionGen === undefined ||
    getAuthSessionGen() === options.expectedAuthSessionGen
  ) {
    await emitSnapshot();
  }
}

export function triggerPushDebounced(delayMs = 500): void {
  ensureGlobalSyncListeners();
  if (!getActiveLocalDb()) return;
  if (syncStatus === "paused_auth") return;
  void emitSnapshot();
  if (!isBrowserOnline()) {
    syncStatus = "offline";
    void emitSnapshot();
    return;
  }
  if (debounceTimer) clearTimeout(debounceTimer);
  debounceTimer = setTimeout(() => {
    debounceTimer = null;
    void syncNow();
  }, delayMs);
}

function getSyncStatusNow(): SyncStatus {
  return syncStatus;
}

/** Single-flight sync coordinator: flush reconciling -> push pending -> pull from pre-push cursor. */
export async function syncNow(): Promise<void> {
  ensureGlobalSyncListeners();
  const db = getActiveLocalDb();
  const userId = getActiveOfflineUserId();
  if (!db || userId == null || getSyncStatusNow() === "paused_auth") {
    return;
  }
  if (!isBrowserOnline()) {
    syncStatus = "offline";
    await emitSnapshot();
    return;
  }
  if (inFlightPromise) {
    rerunRequested = true;
    return inFlightPromise;
  }

  let myPromise: Promise<void> | null = null;
  const run = async () => {
    let lastCtx: { db: CampusLocalDB; userId: number; epoch: number; authGen: number } | null =
      null;
    try {
      do {
        rerunRequested = false;
        const capturedDb = getActiveLocalDb();
        const capturedUserId = getActiveOfflineUserId();
        const capturedEpoch = getRuntimeAuthEpoch();
        const capturedAuthGen = getAuthSessionGen();
        if (!capturedDb || capturedUserId == null || getSyncStatusNow() === "paused_auth") {
          break;
        }
        lastCtx = {
          db: capturedDb,
          userId: capturedUserId,
          epoch: capturedEpoch,
          authGen: capturedAuthGen,
        };
        if (!isBrowserOnline()) {
          syncStatus = "offline";
          break;
        }
        syncStatus = "syncing";
        currentLastError = null;
        await emitSnapshot();
        if (!isSameAuthContext(capturedDb, capturedUserId, capturedEpoch, capturedAuthGen)) {
          break;
        }

        await assertWriteGate(capturedDb, capturedUserId, capturedEpoch);

        const prePushCursor = {
          cursor: await getMetaValue<number>(capturedDb, "cursor", -1),
          cursorEntity: await getMetaValue<SyncEntity | null>(
            capturedDb,
            "cursor_entity",
            null,
          ),
          cursorId: await getMetaValue<number | null>(
            capturedDb,
            "cursor_id",
            null,
          ),
        };
        if (!isSameAuthContext(capturedDb, capturedUserId, capturedEpoch, capturedAuthGen)) {
          break;
        }

        await reconcileReconcilingOps(
          capturedDb,
          capturedUserId,
          capturedEpoch,
          capturedAuthGen,
        );
        if (!isSameAuthContext(capturedDb, capturedUserId, capturedEpoch, capturedAuthGen)) {
          break;
        }
        const statusAfterReconcile = getSyncStatusNow();
        const pushedCount =
          statusAfterReconcile !== "paused_auth" &&
          statusAfterReconcile !== "offline" &&
          statusAfterReconcile !== "error"
            ? await flushOutbox(
                capturedDb,
                capturedUserId,
                capturedEpoch,
                capturedAuthGen,
              )
            : 0;

        if (!isSameAuthContext(capturedDb, capturedUserId, capturedEpoch, capturedAuthGen)) {
          break;
        }
        const statusAfterPush = getSyncStatusNow();
        if (
          statusAfterPush !== "paused_auth" &&
          statusAfterPush !== "offline" &&
          statusAfterPush !== "error"
        ) {
          if (pushedCount > 0) {
            await pullSince(
              capturedDb,
              capturedUserId,
              capturedEpoch,
              prePushCursor,
              capturedAuthGen,
            );
          } else {
            await pullSince(
              capturedDb,
              capturedUserId,
              capturedEpoch,
              undefined,
              capturedAuthGen,
            );
          }
        }

        if (
          isSameAuthContext(capturedDb, capturedUserId, capturedEpoch, capturedAuthGen) &&
          getSyncStatusNow() === "syncing"
        ) {
          await reconcileCachedPersonalCatalogOnline(
            capturedDb,
            capturedUserId,
            capturedEpoch,
            capturedAuthGen,
          );
        }

        if (
          isSameAuthContext(capturedDb, capturedUserId, capturedEpoch, capturedAuthGen) &&
          getSyncStatusNow() === "syncing"
        ) {
          await assertWriteGate(capturedDb, capturedUserId, capturedEpoch);
          await capturedDb.sync_meta.put({
            key: "last_synced_at",
            value: new Date().toISOString(),
          });
          if (isSameAuthContext(capturedDb, capturedUserId, capturedEpoch, capturedAuthGen)) {
            syncStatus = "idle";
            hooks.onDataChanged?.();
          }
        }
      } while (
        rerunRequested &&
        getSyncStatusNow() !== "paused_auth" &&
        inFlightPromise === myPromise &&
        (!lastCtx ||
          isSameAuthContext(lastCtx.db, lastCtx.userId, lastCtx.epoch, lastCtx.authGen))
      );
    } catch (err) {
      if (err instanceof WriteGateError || isSessionStaleError(err)) {
        return;
      }
      if (
        lastCtx &&
        !isSameAuthContext(lastCtx.db, lastCtx.userId, lastCtx.epoch, lastCtx.authGen)
      ) {
        return;
      }
      if (getSyncStatusNow() === "syncing") {
        syncStatus = isBrowserOnline() ? "error" : "offline";
      }
    } finally {
      if (inFlightPromise === myPromise) {
        inFlightPromise = null;
      }
      if (
        lastCtx &&
        isSameAuthContext(lastCtx.db, lastCtx.userId, lastCtx.epoch, lastCtx.authGen)
      ) {
        await emitSnapshot();
      }
    }
  };

  myPromise = run();
  inFlightPromise = myPromise;
  return myPromise;
}

function parseRetryAfterMs(headerVal: string | null, retryCount: number): number {
  if (headerVal) {
    const trimmed = headerVal.trim();
    if (/^\d+$/.test(trimmed)) {
      return Math.max(0, Number(trimmed) * 1000);
    }
    const parsed = Date.parse(trimmed);
    if (!Number.isNaN(parsed)) {
      return Math.max(0, parsed - Date.now());
    }
  }
  return computeBackoffMs(retryCount);
}

function scheduleRetryTimer(
  db: CampusLocalDB,
  userId: number,
  epoch: number,
  authGen: number,
): void {
  if (!isSameAuthContext(db, userId, epoch, authGen)) return;
  if (retryTimer) clearTimeout(retryTimer);
  void db.sync_outbox
    .where("status")
    .equals("pending")
    .toArray()
    .then((ops) => {
      if (
        !isSameAuthContext(db, userId, epoch, authGen) ||
        ops.length === 0 ||
        syncStatus === "paused_auth"
      ) {
        return;
      }
      const earliest = Math.min(...ops.map((o) => o.next_retry_at || 0));
      const delay = Math.max(50, earliest - Date.now());
      retryTimer = setTimeout(() => {
        retryTimer = null;
        if (
          isBrowserOnline() &&
          syncStatus !== "paused_auth" &&
          isSameAuthContext(db, userId, epoch, authGen)
        ) {
          void syncNow();
        }
      }, delay);
    })
    .catch(() => {});
}

function resolveSyncTargetUrl(rawPath: string): string {
  const subPath = rawPath.startsWith("/api/v1/")
    ? rawPath.slice("/api/v1".length)
    : rawPath.startsWith("/")
      ? rawPath
      : `/${rawPath}`;
  return apiUrl(subPath);
}

async function fetchSyncWithCsrfRetry(
  url: string,
  init: RequestInit,
  db: CampusLocalDB,
  userId: number,
  epoch: number,
  authGen: number,
): Promise<Response> {
  const desktop = isDesktopTransportActive();
  if (desktop) {
    await waitForSessionHydration(init.signal ?? undefined);
  }
  const targetUrl = resolveSyncTargetUrl(url);
  const method = (init.method || "GET").toUpperCase();
  const fallbackWs = getWorkspaceContext();
  const wsId = db.workspaceId || fallbackWs.workspaceId;
  const wsGen = db.workspaceGeneration > 0 ? db.workspaceGeneration : fallbackWs.generation;

  const send = async () => {
    const headers: Record<string, string> = {
      ...(init.headers as Record<string, string> | undefined),
    };
    if (!desktop && method !== "GET" && method !== "HEAD" && syncCsrfToken) {
      headers["X-CSRF-Token"] = syncCsrfToken;
    }
    if (wsId && !headers["X-Workspace-Id"]) {
      headers["X-Workspace-Id"] = wsId;
    }
    if (wsGen > 0 && !headers["X-Workspace-Generation"]) {
      headers["X-Workspace-Generation"] = String(wsGen);
    }
    if (desktop) {
      // 首版原生认证桥关闭，JS 层不附带明文 Bearer，也不附带 CSRF
      delete headers["X-CSRF-Token"];
      delete headers.Authorization;
    }
    return globalThis.fetch(targetUrl, {
      ...init,
      credentials: desktop ? "omit" : "include",
      ...(desktop ? { redirect: "error" as RequestRedirect } : {}),
      headers,
    });
  };

  let res = await send();
  if (!isSameAuthContext(db, userId, epoch, authGen)) return res;
  // 桌面原生桥未启用 CSRF 通道，收到 403 不走 Web /system/bootstrap CSRF 重试
  if (desktop) {
    return res;
  }
  if (res.status === 403 && method !== "GET") {
    // 仅明确 code === "CSRF_INVALID" 时，同库同代经 GET /system/bootstrap 刷新一次 CSRF 并重试
    let errorCode = "";
    try {
      const clonedText = typeof res.clone === "function" ? await res.clone().text() : "";
      if (clonedText) {
        const parsed = JSON.parse(clonedText) as { code?: unknown };
        if (parsed && typeof parsed.code === "string") {
          errorCode = parsed.code;
        }
      }
    } catch {
      errorCode = "";
    }
    if (errorCode !== "CSRF_INVALID") {
      return res;
    }

    const bootRes = await globalThis.fetch(resolveSyncTargetUrl("/api/v1/system/bootstrap"), {
      method: "GET",
      credentials: "include",
    });
    if (!isSameAuthContext(db, userId, epoch, authGen)) return res;
    if (bootRes.status === 401 || !bootRes.ok) {
      await handleSync401(db, userId, epoch, authGen);
      return res;
    }
    try {
      const bootJson = (await bootRes.json()) as {
        csrf_token?: string;
        workspace_id?: string;
        generation?: number;
        owner_id?: number;
      };
      if (!isSameAuthContext(db, userId, epoch, authGen)) return res;
      const sameWorkspace =
        (!wsId || !bootJson.workspace_id || bootJson.workspace_id === wsId) &&
        (!wsGen || !bootJson.generation || bootJson.generation === wsGen) &&
        (bootJson.owner_id === undefined || bootJson.owner_id === userId);
      if (!sameWorkspace) {
        await handleSyncWorkspaceStale(db, userId, epoch, authGen);
        return res;
      }
      if (bootJson?.csrf_token) {
        setSyncCsrf(bootJson.csrf_token);
        hooks.onCsrfRefreshed?.(bootJson.csrf_token);
      }
    } catch {
      /* ignore parse failure */
    }
    res = await send();
    if (!isSameAuthContext(db, userId, epoch, authGen)) return res;
    if (res.status === 403) {
      let retryCode = "HTTP_403";
      try {
        const retryText = typeof res.clone === "function" ? await res.clone().text() : "";
        if (retryText) {
          const parsed = JSON.parse(retryText) as { code?: unknown };
          if (parsed && typeof parsed.code === "string" && parsed.code) {
            retryCode = parsed.code;
          }
        }
      } catch {
        retryCode = "HTTP_403";
      }
      await handleSync403Pause(db, userId, epoch, authGen, retryCode);
    }
  }
  return res;
}

async function handleSync403Pause(
  db: CampusLocalDB,
  userId: number,
  epoch: number,
  authGen: number,
  errorCode: string,
): Promise<void> {
  if (!isSameAuthContext(db, userId, epoch, authGen)) {
    return;
  }
  const pauseToken = ++syncSessionToken;
  const code = errorCode || "HTTP_403";
  currentLastError = code;
  const pausedEpoch = await pauseSyncForAuthWithToken(pauseToken);
  if (
    syncSessionToken === pauseToken &&
    getAuthSessionGen() === authGen &&
    getActiveLocalDb() === db &&
    getActiveOfflineUserId() === userId &&
    getRuntimeAuthEpoch() === pausedEpoch
  ) {
    notifyWarning(`同步请求被拒绝（${code}），已暂停同步并保留待传数据`);
  }
}

async function handleSyncWorkspaceStale(
  db: CampusLocalDB,
  userId: number,
  epoch: number,
  authGen?: number,
): Promise<void> {
  const expectedAuthGen = authGen ?? getAuthSessionGen();
  if (!isSameAuthContext(db, userId, epoch, expectedAuthGen)) {
    return;
  }
  const pauseToken = ++syncSessionToken;
  currentLastError = "WORKSPACE_STALE";
  const pausedEpoch = await pauseSyncForAuthWithToken(pauseToken);
  if (
    syncSessionToken === pauseToken &&
    getAuthSessionGen() === expectedAuthGen &&
    getActiveLocalDb() === db &&
    getActiveOfflineUserId() === userId &&
    getRuntimeAuthEpoch() === pausedEpoch
  ) {
    hooks.onWorkspaceStale?.();
    triggerWorkspaceStale();
    notifyWarning("工作区代次已更新，已暂停旧代次同步并保留待传数据，请刷新工作区");
  }
}

async function handleSync401(
  db: CampusLocalDB,
  userId: number,
  epoch: number,
  authGen?: number,
): Promise<void> {
  const expectedAuthGen = authGen ?? getAuthSessionGen();
  if (!isSameAuthContext(db, userId, epoch, expectedAuthGen)) {
    return;
  }
  const pauseToken = ++syncSessionToken;
  markLastUserExpiredIfExists();
  const pausedEpoch = await pauseSyncForAuthWithToken(pauseToken);
  if (
    syncSessionToken === pauseToken &&
    getAuthSessionGen() === expectedAuthGen &&
    getActiveLocalDb() === db &&
    getActiveOfflineUserId() === userId &&
    getRuntimeAuthEpoch() === pausedEpoch
  ) {
    hooks.onAuthExpired?.(userId);
  }
}

/**
 * M3-C：升级前 pending outbox 仅在发送前做确定性规范化：
 * 1) 清除冗余 start_at == end_at 占位；
 * 2) 仅对本地新建（base_version == null）的旧超 cap op 按 cap 封顶并截断末段；
 * 严禁修改或裁剪任何已从服务端拉取（base_version != null）的历史 stale 区间。
 */
export function normalizePendingFocusOpForWire(op: OutboxOp): OutboxOp {
  if (op.entity !== "focus_session" || op.action !== "upsert") return op;
  const rawPayload = op.payload ?? {};
  const payload: Record<string, unknown> = { ...rawPayload };

  if (Array.isArray(payload.intervals)) {
    const cleaned: Array<{ start_at: string; end_at: string }> = [];
    for (const item of payload.intervals) {
      if (!item || typeof item !== "object") continue;
      const sRaw = (item as { start_at?: unknown }).start_at;
      const eRaw = (item as { end_at?: unknown }).end_at;
      if (typeof sRaw !== "string" || typeof eRaw !== "string") continue;
      const sIso = toUtcIso(sRaw);
      const eIso = toUtcIso(eRaw);
      const sMs = Date.parse(sIso);
      const eMs = Date.parse(eIso);
      if (!Number.isNaN(sMs) && !Number.isNaN(eMs) && eMs > sMs) {
        cleaned.push({ start_at: sIso, end_at: eIso });
      }
    }

    if (op.base_version == null) {
      const targetMin = normalizeFocusTargetMinutes(payload.target_minutes, 25);
      const cap = targetMin * 60;
      const sorted = [...cleaned].sort(
        (a, b) => Date.parse(a.start_at) - Date.parse(b.start_at) || Date.parse(a.end_at) - Date.parse(b.end_at),
      );
      const capped: Array<{ start_at: string; end_at: string }> = [];
      let usedFloor = 0;
      for (const iv of sorted) {
        const sMs = Date.parse(iv.start_at);
        const eMs = Date.parse(iv.end_at);
        const durSec = Math.floor((eMs - sMs) / 1000);
        if (usedFloor >= cap) break;
        if (usedFloor + durSec > cap) {
          const rem = cap - usedFloor;
          if (rem > 0) {
            capped.push({
              start_at: iv.start_at,
              end_at: new Date(sMs + rem * 1000).toISOString(),
            });
            usedFloor = cap;
          }
          break;
        }
        capped.push(iv);
        usedFloor += durSec;
      }
      payload.intervals = capped;
      if (typeof payload.accumulated_seconds === "number" && payload.accumulated_seconds > cap) {
        payload.accumulated_seconds = Math.min(cap, usedFloor);
      }
    } else {
      payload.intervals = cleaned;
    }
  } else if (op.base_version == null && typeof payload.accumulated_seconds === "number") {
    const targetMin = normalizeFocusTargetMinutes(payload.target_minutes, 25);
    const cap = targetMin * 60;
    if (payload.accumulated_seconds > cap) {
      payload.accumulated_seconds = cap;
    }
  }

  return { ...op, payload };
}

/** Push all due batches sequentially by causal seq ASC. Returns total ops processed. */
export async function flushOutbox(
  dbArg?: CampusLocalDB,
  userIdArg?: number,
  epochArg?: number,
  authGenArg?: number,
): Promise<number> {
  const db = dbArg ?? getActiveLocalDb();
  const userId = userIdArg ?? getActiveOfflineUserId();
  const epoch = epochArg ?? getRuntimeAuthEpoch();
  const authGen = authGenArg ?? getAuthSessionGen();
  if (!db || userId == null) return 0;

  let totalProcessed = 0;
  while (true) {
    await assertWriteGate(db, userId, epoch);
    if (
      !isSameAuthContext(db, userId, epoch, authGen) ||
      !isBrowserOnline() ||
      syncStatus === "paused_auth"
    ) {
      break;
    }

    const batch = await selectPushBatch(db, Date.now());
    if (!isSameAuthContext(db, userId, epoch, authGen) || batch.length === 0) break;

    const wireOps = batch.map((op) => projectWireOp(normalizePendingFocusOpForWire(op)));

    // Record attempt_count += 1 BEFORE sending over network so op becomes immutable.
    await db.transaction("rw", [db.sync_outbox, db.sync_meta], async () => {
      await assertWriteGate(db, userId, epoch);
      for (const op of batch) {
        if (op.seq != null) {
          await db.sync_outbox.update(op.seq, {
            attempt_count: op.attempt_count + 1,
          });
        }
      }
    });

    if (!isSameAuthContext(db, userId, epoch, authGen)) break;

    let res: Response;
    try {
      res = await fetchSyncWithCsrfRetry(
        "/api/v1/sync/push",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ops: wireOps }),
        },
        db,
        userId,
        epoch,
        authGen,
      );
    } catch (err) {
      if (isSessionStaleError(err) || !isSameAuthContext(db, userId, epoch, authGen)) {
        break;
      }
      const errMsg = err instanceof Error ? err.message : "网络请求失败";
      await markBatchTransientFailure(db, userId, epoch, batch, errMsg);
      if (!isSameAuthContext(db, userId, epoch, authGen)) {
        break;
      }
      if (isNetworkError(err) || err instanceof TypeError) {
        markNetworkDegraded(true);
        syncStatus = "offline";
      } else {
        syncStatus = "error";
      }
      currentLastError = errMsg;
      scheduleRetryTimer(db, userId, epoch, authGen);
      break;
    }

    if (!isSameAuthContext(db, userId, epoch, authGen)) break;
    if (getSyncStatusNow() === "paused_auth") break;

    if (res.status === 401) {
      await handleSync401(db, userId, epoch, authGen);
      break;
    }

    markNetworkDegraded(false);

    if (res.status === 429) {
      await handleBatchRateLimit(db, userId, epoch, batch, res.headers.get("Retry-After"));
      if (isSameAuthContext(db, userId, epoch, authGen)) {
        scheduleRetryTimer(db, userId, epoch, authGen);
      }
      break;
    }

    let bodyJson: unknown = null;
    try {
      const txt = await res.text();
      if (!isSameAuthContext(db, userId, epoch, authGen)) break;
      bodyJson = txt ? JSON.parse(txt) : null;
    } catch {
      if (!isSameAuthContext(db, userId, epoch, authGen)) break;
      bodyJson = null;
    }

    if (!isSameAuthContext(db, userId, epoch, authGen)) break;
    if (getSyncStatusNow() === "paused_auth") break;

    if (res.status === 409) {
      const code = String((bodyJson as { code?: unknown } | null)?.code || "");
      if (code === "WORKSPACE_STALE") {
        await handleSyncWorkspaceStale(db, userId, epoch, authGen);
        break;
      }
      if (code === "MUTATION_IN_PROGRESS" || code === "WORKSPACE_BUSY") {
        await markBatchTransientFailure(db, userId, epoch, batch, code);
        if (isSameAuthContext(db, userId, epoch, authGen)) {
          scheduleRetryTimer(db, userId, epoch, authGen);
        }
        break;
      }
    }

    if (res.status >= 500) {
      const errText = `HTTP ${res.status}`;
      await markBatchTransientFailure(db, userId, epoch, batch, errText);
      if (!isSameAuthContext(db, userId, epoch, authGen)) break;
      currentLastError = errText;
      syncStatus = "error";
      scheduleRetryTimer(db, userId, epoch, authGen);
      break;
    }

    if (!res.ok) {
      const code = String((bodyJson as { code?: unknown } | null)?.code || `HTTP_${res.status}`);
      const msg = String((bodyJson as { message?: unknown } | null)?.message || `同步校验失败（${code}）`);
      await db.transaction("rw", [db.sync_outbox, db.sync_meta], async () => {
        await assertWriteGate(db, userId, epoch);
        for (const op of batch) {
          if (op.seq != null) {
            await db.sync_outbox.update(op.seq, {
              status: "failed_permanent",
              last_error: code,
            });
          }
        }
      });
      if (!isSameAuthContext(db, userId, epoch, authGen)) break;
      currentLastError = msg;
      notifyError(msg);
      break;
    }

    const pushResponse = bodyJson as SyncPushResponse;
    await handlePushResults(db, userId, epoch, batch, pushResponse, authGen);
    totalProcessed += batch.length;
  }
  return totalProcessed;
}

async function markBatchTransientFailure(
  db: CampusLocalDB,
  userId: number,
  epoch: number,
  batch: OutboxOp[],
  errMsg: string,
): Promise<void> {
  const now = Date.now();
  await db.transaction("rw", [db.sync_outbox, db.sync_meta], async () => {
    await assertWriteGate(db, userId, epoch);
    for (const op of batch) {
      if (op.seq == null) continue;
      const retryCount = op.retry_count + 1;
      await db.sync_outbox.update(op.seq, {
        status: "pending",
        retry_count: retryCount,
        next_retry_at: now + computeBackoffMs(retryCount),
        last_error: errMsg,
      });
    }
  });
}

async function handleBatchRateLimit(
  db: CampusLocalDB,
  userId: number,
  epoch: number,
  batch: OutboxOp[],
  retryAfterHeader: string | null,
): Promise<void> {
  const now = Date.now();
  await db.transaction("rw", [db.sync_outbox, db.sync_meta], async () => {
    await assertWriteGate(db, userId, epoch);
    for (const op of batch) {
      if (op.seq == null) continue;
      const retryCount = op.retry_count + 1;
      const delayMs = parseRetryAfterMs(retryAfterHeader, retryCount);
      await db.sync_outbox.update(op.seq, {
        status: "pending",
        retry_count: retryCount,
        next_retry_at: now + delayMs,
        last_error: "RATE_LIMITED",
      });
    }
  });
}

function summarizeRecord(payload: Record<string, unknown> | null): string {
  if (!payload) return "已删除或无内容";
  const parts: string[] = [];
  for (const key of ["title", "scheduled_date", "planned_start_time", "status", "note", "goal"]) {
    if (payload[key] !== undefined && payload[key] !== null && payload[key] !== "") {
      parts.push(`${key}: ${String(payload[key])}`);
    }
  }
  return parts.length > 0 ? parts.join(" | ") : JSON.stringify(payload).slice(0, 120);
}

async function handlePushResults(
  db: CampusLocalDB,
  userId: number,
  epoch: number,
  batch: OutboxOp[],
  response: SyncPushResponse,
  authGen?: number,
): Promise<void> {
  const expectedAuthGen = authGen ?? getAuthSessionGen();
  const opById = new Map(batch.map((o) => [o.op_id, o]));
  const notifications: Array<{ level: "warn" | "error"; text: string }> = [];
  let needPull = false;
  let wikiChanged = false;
  const reconcilingToResolve: OutboxOp[] = [];

  await db.transaction(
    "rw",
    [
      db.study_plans,
      db.study_tasks,
      db.focus_sessions,
      db.daily_checkins,
      db.user_preferences,
      db.personal_wiki_pages,
      db.sync_outbox,
      db.sync_meta,
    ],
    async () => {
      await assertWriteGate(db, userId, epoch);
      for (const result of response.results ?? []) {
        const op = opById.get(result.op_id);
        if (!op) continue;
        if (op.entity === "personal_wiki_page") {
          wikiChanged = true;
        }

        if (result.status === "purged") {
          if (op.entity === "personal_wiki_page") {
            // R3 通道 B：隐私 purge 严禁保留任何冲突正文，彻底抹除本地行、Outbox 与历史冲突
            await purgePersonalWikiLocalInTx(db, op.client_uuid);
            notifications.push({
              level: "warn",
              text: "个人 Wiki 已按隐私清理指令从本机彻底清除",
            });
            continue;
          }
          await removeLocalEntityInTx(db, op.entity, op.client_uuid, op.payload);
          if (op.seq != null) await db.sync_outbox.delete(op.seq);
          await appendConflictInTx(db, {
            id: uuidv7(),
            entity: op.entity,
            client_uuid: op.client_uuid,
            entity_title: op.entity_title,
            reason: "purged",
            local_summary: summarizeRecord(op.payload),
            server_summary: "隐私清理已移除",
            local_payload: op.payload,
            server_payload: null,
            created_at: new Date().toISOString(),
            unread: true,
          });
          notifications.push({
            level: "warn",
            text: `「${op.entity_title}」已因隐私清理被服务端移除，本地副本已同步清理`,
          });
          continue;
        }

        if (result.status === "replayed") {
          if (result.code) {
            const rejectedOutcome = await applyRejectedCodeInTx(
              db,
              op,
              result.code,
              notifications,
            );
            if (rejectedOutcome.triggerPull) needPull = true;
          } else {
            // Q1 Phase A: mark reconciling without deleting op or clobbering local entity!
            const seqVal = result.sync_seq ?? null;
            if (op.seq != null) {
              await db.sync_outbox.update(op.seq, {
                status: "reconciling",
                reconcile_sync_seq: seqVal,
              });
              reconcilingToResolve.push({
                ...op,
                status: "reconciling",
                reconcile_sync_seq: seqVal,
              });
            }
          }
          continue;
        }

        switch (result.status) {
          case "created":
          case "applied":
          case "applied_lww": {
            await applyCommittedAckInTx(db, op, result);
            break;
          }
          case "merged": {
            await applyCheckinMergedAckInTx(db, op, result);
            break;
          }
          case "deleted":
          case "already_deleted": {
            await applyDeletedAckInTx(db, op, result);
            break;
          }
          case "conflict_server_won": {
            const hasNewerPending = await remainingPendingForRow(
              db,
              op.entity,
              op.client_uuid,
              op.seq,
            );
            if (result.server_snapshot) {
              if (!hasNewerPending) {
                await overwriteLocalFromPullItemInTx(db, result.server_snapshot, false);
              } else {
                await backfillServerIdOnlyInTx(db, result.server_snapshot);
              }
            }
            if (op.seq != null) await db.sync_outbox.delete(op.seq);
            await appendConflictInTx(db, {
              id: uuidv7(),
              entity: op.entity,
              client_uuid: op.client_uuid,
              entity_title: op.entity_title,
              reason: "conflict_server_won",
              local_summary: summarizeRecord(op.payload),
              server_summary: summarizeRecord(result.server_snapshot?.payload ?? null),
              local_payload: op.payload,
              server_payload: result.server_snapshot?.payload ?? null,
              created_at: new Date().toISOString(),
              unread: true,
            });
            notifications.push({
              level: "warn",
              text: `「${op.entity_title}」在其他设备已有更新，已保留服务端版本，可在同步状态中查看本地内容`,
            });
            break;
          }
          case "rejected": {
            const rejectedOutcome = await applyRejectedCodeInTx(
              db,
              op,
              result.code || "VALIDATION_ERROR",
              notifications,
            );
            if (rejectedOutcome.triggerPull) needPull = true;
            break;
          }
        }
      }
    },
  );

  if (!isSameAuthContext(db, userId, epoch, expectedAuthGen)) {
    return;
  }
  if (wikiChanged) {
    invalidateBm25Cache();
  }

  for (const note of notifications) {
    if (note.level === "warn") notifyWarning(note.text);
    else notifyError(note.text);
  }

  if (reconcilingToResolve.length > 0) {
    await reconcileReconcilingOps(db, userId, epoch, expectedAuthGen);
  }
  if (
    needPull &&
    isSameAuthContext(db, userId, epoch, expectedAuthGen) &&
    getSyncStatusNow() !== "paused_auth" &&
    getSyncStatusNow() !== "offline" &&
    getSyncStatusNow() !== "error"
  ) {
    await pullSince(db, userId, epoch, undefined, expectedAuthGen);
  }
}

async function remainingPendingForRow(
  db: CampusLocalDB,
  entity: SyncEntity,
  clientUuid: string,
  excludeSeq?: number,
): Promise<boolean> {
  const ops = await db.sync_outbox.where("client_uuid").equals(clientUuid).toArray();
  return ops.some(
    (o) =>
      o.entity === entity &&
      o.seq !== excludeSeq &&
      (o.status === "pending" || o.status === "reconciling"),
  );
}

async function applyCommittedAckInTx(
  db: CampusLocalDB,
  op: OutboxOp,
  result: SyncPushResult,
): Promise<void> {
  const hasMorePending = await remainingPendingForRow(
    db,
    op.entity,
    op.client_uuid,
    op.seq,
  );
  const localPendingVal = hasMorePending ? 1 : 0;

  if (op.entity === "study_plan") {
    const existing = await db.study_plans.get(op.client_uuid);
    if (existing) {
      await db.study_plans.update(op.client_uuid, {
        server_id: result.server_id ?? existing.server_id,
        version: result.server_version ?? existing.version,
        sync_seq: result.sync_seq ?? existing.sync_seq,
        local_pending: localPendingVal,
      });
      if (result.server_id != null) {
        await db.study_tasks
          .where("plan_client_uuid")
          .equals(op.client_uuid)
          .modify({ plan_server_id: result.server_id });
      }
    }
  } else if (op.entity === "study_task") {
    const existing = await db.study_tasks.get(op.client_uuid);
    if (existing) {
      await db.study_tasks.update(op.client_uuid, {
        server_id: result.server_id ?? existing.server_id,
        version: result.server_version ?? existing.version,
        sync_seq: result.sync_seq ?? existing.sync_seq,
        local_pending: localPendingVal,
      });
      if (result.server_id != null) {
        await db.focus_sessions
          .where("task_client_uuid")
          .equals(op.client_uuid)
          .modify({ task_server_id: result.server_id });
      }
    }
  } else if (op.entity === "focus_session") {
    const existing = await db.focus_sessions.get(op.client_uuid);
    if (existing) {
      await db.focus_sessions.update(op.client_uuid, {
        server_id: result.server_id ?? existing.server_id,
        version: result.server_version ?? existing.version,
        sync_seq: result.sync_seq ?? existing.sync_seq,
        local_pending: localPendingVal,
      });
    }
  } else if (op.entity === "daily_checkin") {
    const localDate = String(op.payload.local_date || "");
    const existing = localDate ? await db.daily_checkins.get(localDate) : undefined;
    if (existing) {
      await db.daily_checkins.update(localDate, {
        server_id: result.server_id ?? existing.server_id,
        client_uuid: result.server_client_uuid ?? existing.client_uuid,
        sync_seq: result.sync_seq ?? existing.sync_seq,
        local_pending: localPendingVal,
      });
    }
  } else if (op.entity === "user_preference") {
    const existing = await db.user_preferences.get("singleton");
    if (existing) {
      await db.user_preferences.update("singleton", {
        server_id: result.server_id ?? existing.server_id,
        version: result.server_version ?? existing.version,
        sync_seq: result.sync_seq ?? existing.sync_seq,
        local_pending: localPendingVal,
      });
    }
  } else if (op.entity === "personal_wiki_page") {
    const existing = await db.personal_wiki_pages.get(op.client_uuid);
    if (existing) {
      await db.personal_wiki_pages.update(op.client_uuid, {
        server_id: result.server_id ?? existing.server_id,
        version: result.server_version ?? existing.version,
        sync_seq: result.sync_seq ?? existing.sync_seq,
        local_pending: localPendingVal,
      });
    }
  }

  await updateSubsequentPendingBaseVersionInTx(
    db,
    op.entity,
    op.client_uuid,
    result.server_version,
    op.seq,
  );
  if (op.seq != null) {
    await db.sync_outbox.delete(op.seq);
  }
}

async function applyCheckinMergedAckInTx(
  db: CampusLocalDB,
  op: OutboxOp,
  result: SyncPushResult,
): Promise<void> {
  const localDate = String(op.payload.local_date || "");
  if (localDate) {
    const existing = await db.daily_checkins.get(localDate);
    if (existing) {
      await db.daily_checkins.update(localDate, {
        server_id: result.server_id ?? existing.server_id,
        client_uuid: result.server_client_uuid ?? op.client_uuid,
        sync_seq: result.sync_seq ?? existing.sync_seq,
        local_pending: 0,
      });
    }
  }
  if (op.seq != null) {
    await db.sync_outbox.delete(op.seq);
  }
}

async function applyDeletedAckInTx(
  db: CampusLocalDB,
  op: OutboxOp,
  result: SyncPushResult,
): Promise<void> {
  const nowIso = new Date().toISOString();
  if (op.entity === "study_plan") {
    const existing = await db.study_plans.get(op.client_uuid);
    if (existing) {
      await db.study_plans.update(op.client_uuid, {
        deleted_at: existing.deleted_at ?? nowIso,
        version: result.server_version ?? existing.version,
        sync_seq: result.sync_seq ?? existing.sync_seq,
        local_pending: 0,
      });
    }
    if (result.status === "deleted") {
      await unlinkNonPendingPlanChildrenInTx(db, op.client_uuid, result.server_id ?? null);
    }
  } else if (op.entity === "study_task") {
    const existing = await db.study_tasks.get(op.client_uuid);
    if (existing) {
      await db.study_tasks.update(op.client_uuid, {
        deleted_at: existing.deleted_at ?? nowIso,
        version: result.server_version ?? existing.version,
        sync_seq: result.sync_seq ?? existing.sync_seq,
        local_pending: 0,
      });
    }
  } else if (op.entity === "personal_wiki_page") {
    await db.personal_wiki_pages.delete(op.client_uuid);
  }
  if (op.seq != null) {
    await db.sync_outbox.delete(op.seq);
  }
}

async function unlinkNonPendingPlanChildrenInTx(
  db: CampusLocalDB,
  planClientUuid: string | null,
  planServerId: number | null,
): Promise<void> {
  const pendingTaskOps = await db.sync_outbox
    .where("entity")
    .equals("study_task")
    .toArray();
  const pendingUpsertUuids = new Set(
    pendingTaskOps
      .filter(
        (o) =>
          (o.status === "pending" || o.status === "reconciling") &&
          o.action === "upsert",
      )
      .map((o) => o.client_uuid),
  );
  const allTasks = await db.study_tasks.toArray();
  for (const t of allTasks) {
    const matches =
      (planClientUuid != null && t.plan_client_uuid === planClientUuid) ||
      (planServerId != null && t.plan_server_id === planServerId);
    if (matches && !pendingUpsertUuids.has(t.client_uuid)) {
      await db.study_tasks.update(t.client_uuid, {
        plan_client_uuid: null,
        plan_server_id: null,
      });
    }
  }
}

async function applyTombstoneInTx(
  db: CampusLocalDB,
  entity: SyncEntity,
  clientUuid: string,
  deletedAt?: string | null,
  payload?: Record<string, unknown>,
): Promise<void> {
  const ts = deletedAt ?? new Date().toISOString();
  if (entity === "study_plan") {
    const existing = await db.study_plans.get(clientUuid);
    if (existing) {
      await db.study_plans.update(clientUuid, {
        deleted_at: existing.deleted_at ?? ts,
        local_pending: 0,
      });
    }
    await unlinkNonPendingPlanChildrenInTx(db, clientUuid, existing?.server_id ?? null);
  } else if (entity === "study_task") {
    const existing = await db.study_tasks.get(clientUuid);
    if (existing) {
      await db.study_tasks.update(clientUuid, {
        deleted_at: existing.deleted_at ?? ts,
        local_pending: 0,
      });
    }
  } else {
    await removeLocalEntityInTx(db, entity, clientUuid, payload);
  }
}

async function removeLocalEntityInTx(
  db: CampusLocalDB,
  entity: SyncEntity,
  clientUuid: string,
  payload?: Record<string, unknown>,
): Promise<void> {
  if (entity === "study_plan") {
    await db.study_plans.delete(clientUuid);
    await unlinkNonPendingPlanChildrenInTx(db, clientUuid, null);
  } else if (entity === "study_task") {
    await db.study_tasks.delete(clientUuid);
  } else if (entity === "focus_session") {
    await db.focus_sessions.delete(clientUuid);
  } else if (entity === "daily_checkin") {
    const localDate = payload?.local_date ? String(payload.local_date) : "";
    if (localDate) {
      await db.daily_checkins.delete(localDate);
    } else {
      const row = await db.daily_checkins.where("client_uuid").equals(clientUuid).first();
      if (row) await db.daily_checkins.delete(row.local_date);
    }
  } else if (entity === "user_preference") {
    await db.user_preferences.delete("singleton");
  } else if (entity === "personal_wiki_page") {
    await db.personal_wiki_pages.delete(clientUuid);
  }
}

async function applyRejectedCodeInTx(
  db: CampusLocalDB,
  op: OutboxOp,
  code: string,
  notifications: Array<{ level: "warn" | "error"; text: string }>,
): Promise<{ triggerPull: boolean }> {
  if (code === "ENTITY_PURGED") {
    if (op.entity === "personal_wiki_page") {
      // R3 通道 B：隐私 purge 彻底抹除本地行、Outbox 与历史冲突，严禁写冲突正文
      await purgePersonalWikiLocalInTx(db, op.client_uuid);
      notifications.push({
        level: "warn",
        text: "个人 Wiki 已因隐私清理被永久移除，本机副本已清除",
      });
      return { triggerPull: true };
    }
    await removeLocalEntityInTx(db, op.entity, op.client_uuid, op.payload);
    if (op.seq != null) await db.sync_outbox.delete(op.seq);
    return { triggerPull: true };
  }

  if (code === "ENTITY_DELETED") {
    if (op.entity === "personal_wiki_page") {
      // R3 通道 A：普通远端删除，先保存未同步 Markdown 正文到冲突中心再清本地行与 Outbox
      await preserveWikiDraftConflictAndRemoveInTx(
        db,
        op.client_uuid,
        op.entity_title,
        op.payload,
        null,
        "ENTITY_DELETED",
      );
      notifications.push({
        level: "warn",
        text: `「${op.entity_title}」已在其他设备或因源文档删除被移除，本地草稿已保留在冲突中心供复制`,
      });
      return { triggerPull: true };
    }
    await applyTombstoneInTx(db, op.entity, op.client_uuid, null, op.payload);
    if (op.seq != null) await db.sync_outbox.delete(op.seq);
    await appendConflictInTx(db, {
      id: uuidv7(),
      entity: op.entity,
      client_uuid: op.client_uuid,
      entity_title: op.entity_title,
      reason: "ENTITY_DELETED",
      local_summary: summarizeRecord(op.payload),
      server_summary: "服务端已删除",
      local_payload: op.payload,
      server_payload: null,
      created_at: new Date().toISOString(),
      unread: true,
    });
    notifications.push({
      level: "warn",
      text: `「${op.entity_title}」已在其他设备被删除，本地修改未生效`,
    });
    return { triggerPull: false };
  }

  if (code === "PLAN_DELETED" || code === "PLAN_ARCHIVED") {
    if (op.seq != null) await db.sync_outbox.delete(op.seq);
    if (op.entity === "study_task") {
      const row = await db.study_tasks.get(op.client_uuid);
      if (row && row.server_id == null) {
        await db.study_tasks.update(op.client_uuid, {
          plan_client_uuid: null,
          plan_server_id: null,
          local_pending: 0,
        });
      }
    }
    await appendConflictInTx(db, {
      id: uuidv7(),
      entity: op.entity,
      client_uuid: op.client_uuid,
      entity_title: op.entity_title,
      reason: code,
      local_summary: summarizeRecord(op.payload),
      server_summary: "所属学习计划已删除或归档",
      local_payload: op.payload,
      server_payload: null,
      created_at: new Date().toISOString(),
      unread: true,
    });
    notifications.push({
      level: "warn",
      text: "所属学习计划已删除或归档，相关任务修改未生效",
    });
    return { triggerPull: true };
  }

  if (code === "BASE_VERSION_REQUIRED" || code === "ENTITY_NOT_FOUND") {
    if (op.seq != null) {
      await db.sync_outbox.update(op.seq, {
        status: "failed_permanent",
        last_error: code,
      });
    }
    notifications.push({
      level: "warn",
      text: `「${op.entity_title}」本地版本已过期并已触发刷新，请核对后重试`,
    });
    return { triggerPull: true };
  }

  // PAYLOAD_FIELD_FORBIDDEN / ACTION_NOT_ALLOWED / VALIDATION_ERROR / etc.
  if (op.seq != null) {
    await db.sync_outbox.update(op.seq, {
      status: "failed_permanent",
      last_error: code,
    });
  }
  notifications.push({
    level: "error",
    text: `「${op.entity_title}」同步校验失败（${code}），请在同步面板处理或丢弃`,
  });
  return { triggerPull: false };
}

/* ---------- Q1 Phase B & C Reconciler for status="replayed" (no code) ---------- */

export async function reconcileReconcilingOps(
  dbArg?: CampusLocalDB,
  userIdArg?: number,
  epochArg?: number,
  authGenArg?: number,
): Promise<void> {
  const db = dbArg ?? getActiveLocalDb();
  const userId = userIdArg ?? getActiveOfflineUserId();
  const epoch = epochArg ?? getRuntimeAuthEpoch();
  const authGen = authGenArg ?? getAuthSessionGen();
  if (!db || userId == null || !isSameAuthContext(db, userId, epoch, authGen)) return;

  const reconciling = await db.sync_outbox
    .where("status")
    .equals("reconciling")
    .toArray();
  if (!isSameAuthContext(db, userId, epoch, authGen) || reconciling.length === 0) return;

  const localCursor = await getMetaValue<number>(db, "cursor", -1);
  if (!isSameAuthContext(db, userId, epoch, authGen)) return;
  const hasNullSeq = reconciling.some((o) => o.reconcile_sync_seq == null);
  const minTargetSeq = hasNullSeq
    ? -1
    : Math.min(...reconciling.map((o) => o.reconcile_sync_seq!));
  const reconcileCursor = hasNullSeq
    ? -1
    : Math.max(-1, Math.min(localCursor, minTargetSeq - 1));

  const pulledItems: SyncPullItem[] = [];
  let reqCursor = reconcileCursor;
  let reqEntity: SyncEntity | null = null;
  let reqId: number | null = null;
  let finalCursorMeta: {
    next_cursor: number;
    next_entity: SyncEntity | null;
    next_id: number | null;
  } | null = null;

  // Fetch ALL targeted pull pages before any DB write or main-cursor advancement.
  while (true) {
    await assertWriteGate(db, userId, epoch);
    if (!isSameAuthContext(db, userId, epoch, authGen)) return;
    const qs = new URLSearchParams({ cursor: String(reqCursor), limit: "200" });
    if (reqEntity != null && reqId != null) {
      qs.set("cursor_entity", reqEntity);
      qs.set("cursor_id", String(reqId));
    }
    let res: Response;
    try {
      res = await fetchSyncWithCsrfRetry(
        `/api/v1/sync/pull?${qs.toString()}`,
        { method: "GET" },
        db,
        userId,
        epoch,
        authGen,
      );
    } catch (err) {
      if (isSessionStaleError(err) || !isSameAuthContext(db, userId, epoch, authGen)) return;
      if (isNetworkError(err)) {
        markNetworkDegraded(true);
        syncStatus = "offline";
      } else {
        syncStatus = "error";
      }
      return;
    }
    if (!isSameAuthContext(db, userId, epoch, authGen)) return;
    if (res.status === 401) {
      await handleSync401(db, userId, epoch, authGen);
      return;
    }
    if (res.status === 409) {
      try {
        const body = (await res.json()) as { code?: string };
        if (body?.code === "WORKSPACE_STALE") {
          await handleSyncWorkspaceStale(db, userId, epoch, authGen);
          return;
        }
      } catch {
        /* fall through to error */
      }
    }
    if (!res.ok) {
      syncStatus = "error";
      currentLastError = `Reconcile pull HTTP ${res.status}`;
      return;
    }
    let page: SyncPullResponse;
    try {
      page = (await res.json()) as SyncPullResponse;
    } catch (err) {
      if (isSessionStaleError(err) || !isSameAuthContext(db, userId, epoch, authGen)) return;
      syncStatus = "error";
      currentLastError = "Reconcile pull invalid JSON";
      return;
    }
    if (!isSameAuthContext(db, userId, epoch, authGen)) return;
    const items = page.items ?? [];
    pulledItems.push(...items);
    if (items.length > 0) {
      finalCursorMeta = {
        next_cursor: page.next_cursor,
        next_entity: page.next_entity ?? null,
        next_id: page.next_id ?? null,
      };
    }

    if (!page.has_more || items.length === 0) break;
    reqCursor = page.next_cursor;
    reqEntity = page.next_entity ?? null;
    reqId = page.next_id ?? null;
  }

  await applyReconciliationComparison(
    db,
    userId,
    epoch,
    reconciling,
    pulledItems,
    finalCursorMeta,
    authGen,
  );
}

function findMatchingPullItem(
  op: OutboxOp,
  items: SyncPullItem[],
): SyncPullItem | undefined {
  // Iterate backwards so duplicate snapshots across pages resolve to the freshest sync_seq.
  for (let idx = items.length - 1; idx >= 0; idx -= 1) {
    const i = items[idx];
    if (i.entity !== op.entity) continue;
    if (op.entity === "user_preference") {
      return i;
    }
    if (op.entity === "daily_checkin") {
      const targetDate = String(op.payload.local_date || "");
      if (String(i.payload.local_date || "") === targetDate) {
        return i;
      }
      continue;
    }
    if (
      i.client_uuid === op.client_uuid ||
      (op.entity === "study_plan" && i.server_id != null && op.payload?.id === i.server_id)
    ) {
      return i;
    }
  }
  return undefined;
}

function normalizeTimeHMS(v: unknown): string | null {
  if (v == null || v === "") return null;
  const s = String(v).trim();
  return s.length === 5 ? `${s}:00` : s;
}

function normalizeIsoSec(v: unknown): number | null {
  if (v == null || v === "") return null;
  const ms = Date.parse(toUtcIso(String(v)));
  return Number.isNaN(ms) ? null : Math.floor(ms / 1000);
}

async function isSubmittedPayloadMatchingServer(
  db: CampusLocalDB,
  op: OutboxOp,
  serverItem: SyncPullItem,
): Promise<boolean> {
  const sp = serverItem.payload;
  for (const [key, localVal] of Object.entries(op.payload)) {
    if (localVal === undefined) continue;

    if (op.entity === "study_task" && key === "completed_local_date") {
      if (sp.status !== "done" || !sp.completed_at) return false;
      continue;
    }

    if (op.entity === "study_task" && key === "plan_client_uuid") {
      if (localVal === null) {
        if (sp.plan_id !== null && sp.plan_id !== undefined) return false;
      } else {
        const plan = await db.study_plans.get(String(localVal));
        const expectedId = plan?.server_id ?? null;
        if (sp.plan_id !== expectedId) return false;
      }
      continue;
    }

    if (op.entity === "focus_session" && key === "task_client_uuid") {
      if (localVal === null) {
        if (sp.task_id !== null && sp.task_id !== undefined) return false;
      } else {
        const task = await db.study_tasks.get(String(localVal));
        const expectedId = task?.deleted_at ? null : (task?.server_id ?? null);
        if (sp.task_id !== expectedId) return false;
      }
      continue;
    }

    if (key === "planned_start_time") {
      if (normalizeTimeHMS(localVal) !== normalizeTimeHMS(sp.planned_start_time)) {
        return false;
      }
      continue;
    }

    if (key === "started_at" || key === "ended_at" || key === "due_at") {
      if (normalizeIsoSec(localVal) !== normalizeIsoSec(sp[key])) {
        return false;
      }
      continue;
    }

    if (key === "intervals") {
      const localArr = normalizeIntervals(localVal) ?? [];
      const serverArr = Array.isArray(sp.intervals) ? sp.intervals : [];
      if (localArr.length !== serverArr.length) return false;
      for (let i = 0; i < localArr.length; i += 1) {
        const ls = normalizeIsoSec(localArr[i].start_at);
        const le = normalizeIsoSec(localArr[i].end_at);
        const ss = normalizeIsoSec((serverArr[i] as { start_at?: unknown })?.start_at);
        const se = normalizeIsoSec((serverArr[i] as { end_at?: unknown })?.end_at);
        if (ls !== ss || le !== se) return false;
      }
      continue;
    }

    if (key === "custom_period_times_json") {
      if (JSON.stringify(localVal) !== JSON.stringify(sp.custom_period_times_json)) {
        return false;
      }
      continue;
    }

    if (op.entity === "personal_wiki_page" && key === "backlinks_json") {
      if (
        JSON.stringify(parseWikiBacklinks(localVal)) !==
        JSON.stringify(parseWikiBacklinks(sp.backlinks_json))
      ) {
        return false;
      }
      continue;
    }

    if (key === "title" || key === "goal" || key === "note") {
      if (String(localVal).trim() !== String(sp[key] ?? "").trim()) {
        return false;
      }
      continue;
    }

    if (localVal !== sp[key]) {
      return false;
    }
  }
  return true;
}

async function backfillServerIdOnlyInTx(
  db: CampusLocalDB,
  item: SyncPullItem,
): Promise<void> {
  const { clientUuid, existing } = await resolveTargetKeyAndExisting(db, item);
  if (!existing || (existing as { server_id?: number | null }).server_id != null) {
    return;
  }
  if (item.entity === "study_plan") {
    await db.study_plans.update(clientUuid, { server_id: item.server_id });
  } else if (item.entity === "study_task") {
    await db.study_tasks.update(clientUuid, { server_id: item.server_id });
  } else if (item.entity === "focus_session") {
    await db.focus_sessions.update(clientUuid, { server_id: item.server_id });
  } else if (item.entity === "daily_checkin") {
    const localDate = String((existing as { local_date?: string }).local_date || "");
    if (localDate) {
      await db.daily_checkins.update(localDate, { server_id: item.server_id });
    }
  } else if (item.entity === "user_preference") {
    await db.user_preferences.update("singleton", { server_id: item.server_id });
  } else if (item.entity === "personal_wiki_page") {
    await db.personal_wiki_pages.update(clientUuid, { server_id: item.server_id });
  }
}

async function reconcileSingleOpWithItemInTx(
  db: CampusLocalDB,
  op: OutboxOp,
  serverItem: SyncPullItem | undefined,
  hasNewerPending: boolean,
  notifications: string[],
): Promise<void> {
  // Branch 3a: daily_checkin
  if (op.entity === "daily_checkin") {
    if (serverItem) {
      await overwriteLocalFromPullItemInTx(db, serverItem, hasNewerPending);
      const localNote = String(op.payload.note ?? "").trim();
      const serverNote = String(serverItem.payload.note ?? "").trim();
      const noteDiffers = localNote.length > 0 && localNote !== serverNote;
      if (noteDiffers) {
        await appendConflictInTx(db, {
          id: uuidv7(),
          entity: op.entity,
          client_uuid: serverItem.client_uuid ?? op.client_uuid,
          entity_title: op.entity_title,
          reason: "checkin_merged_replay",
          local_summary: summarizeRecord(op.payload),
          server_summary: summarizeRecord(serverItem.payload),
          local_payload: op.payload,
          server_payload: serverItem.payload,
          created_at: new Date().toISOString(),
          unread: true,
        });
        notifications.push(
          `「${op.entity_title}」当日打卡已合并，部分本地备注未覆盖服务端内容`,
        );
      }
    }
    if (op.seq != null) await db.sync_outbox.delete(op.seq);
    return;
  }

  // Branch 3b: delete
  if (op.action === "delete") {
    if (!serverItem || serverItem.deleted) {
      if (serverItem) {
        await overwriteLocalFromPullItemInTx(db, serverItem, hasNewerPending);
      } else {
        await applyTombstoneInTx(db, op.entity, op.client_uuid, null, op.payload);
      }
      if (op.entity === "study_plan") {
        await unlinkNonPendingPlanChildrenInTx(
          db,
          op.client_uuid,
          serverItem?.server_id ?? null,
        );
      }
      if (op.seq != null) await db.sync_outbox.delete(op.seq);
    } else {
      if (!hasNewerPending) {
        await overwriteLocalFromPullItemInTx(db, serverItem, false);
      } else {
        await backfillServerIdOnlyInTx(db, serverItem);
      }
      if (op.seq != null) await db.sync_outbox.delete(op.seq);
      await appendConflictInTx(db, {
        id: uuidv7(),
        entity: op.entity,
        client_uuid: op.client_uuid,
        entity_title: op.entity_title,
        reason: "conflict_server_won_replay",
        local_summary: "删除请求未生效（响应丢失后对账发现服务端已更新）",
        server_summary: summarizeRecord(serverItem.payload),
        local_payload: op.payload,
        server_payload: serverItem.payload,
        created_at: new Date().toISOString(),
        unread: true,
      });
      notifications.push(
        `「${op.entity_title}」删除请求因服务端已有更新未生效，已保留服务端版本`,
      );
    }
    return;
  }

  // Branch 3c: upsert
  if (!serverItem || serverItem.deleted) {
    if (op.entity === "personal_wiki_page" && serverItem && isPrivacyPurgeWikiItem(serverItem)) {
      // R3 通道 B：隐私 purge 彻底抹除本地行、Outbox 与该 UUID 全部历史冲突，严禁写冲突正文
      await purgePersonalWikiLocalInTx(db, op.client_uuid);
      notifications.push("个人 Wiki 已按隐私清理指令从本机彻底清除");
      return;
    }
    if (op.entity === "personal_wiki_page") {
      await preserveWikiDraftConflictAndRemoveInTx(
        db,
        op.client_uuid,
        op.entity_title,
        op.payload,
        serverItem?.payload ?? null,
        "ENTITY_DELETED_replay",
      );
      notifications.push(`「${op.entity_title}」已在其他设备被删除，本地草稿已保留在冲突中心供复制`);
      return;
    }
    if (serverItem?.deleted && hasNewerPending) {
      const otherPending = (
        await db.sync_outbox.where("client_uuid").equals(op.client_uuid).toArray()
      ).filter(
        (o) => o.entity === op.entity && o.seq !== op.seq && o.status === "pending",
      );
      for (const po of otherPending) {
        if (po.seq != null) await db.sync_outbox.delete(po.seq);
      }
    }
    if (serverItem?.deleted) {
      await overwriteLocalFromPullItemInTx(db, serverItem, false);
    } else {
      await applyTombstoneInTx(db, op.entity, op.client_uuid, null, op.payload);
    }
    if (op.seq != null) await db.sync_outbox.delete(op.seq);
    await appendConflictInTx(db, {
      id: uuidv7(),
      entity: op.entity,
      client_uuid: op.client_uuid,
      entity_title: op.entity_title,
      reason: "ENTITY_DELETED_replay",
      local_summary: summarizeRecord(op.payload),
      server_summary: "服务端已删除",
      local_payload: op.payload,
      server_payload: serverItem?.payload ?? null,
      created_at: new Date().toISOString(),
      unread: true,
    });
    notifications.push(`「${op.entity_title}」已在其他设备被删除，本地修改未生效`);
    return;
  }

  const matched = await isSubmittedPayloadMatchingServer(db, op, serverItem);
  if (matched) {
    if (!hasNewerPending) {
      await overwriteLocalFromPullItemInTx(db, serverItem, false);
    } else {
      await backfillServerIdOnlyInTx(db, serverItem);
      await updateSubsequentPendingBaseVersionInTx(
        db,
        op.entity,
        op.client_uuid,
        serverItem.version,
        op.seq,
      );
    }
    if (op.seq != null) await db.sync_outbox.delete(op.seq);
  } else {
    // Q3 Rule ②: keep newer local pending edits & their base_version intact for push resolution.
    if (!hasNewerPending) {
      await overwriteLocalFromPullItemInTx(db, serverItem, false);
    } else {
      await backfillServerIdOnlyInTx(db, serverItem);
    }
    if (op.seq != null) await db.sync_outbox.delete(op.seq);
    await appendConflictInTx(db, {
      id: uuidv7(),
      entity: op.entity,
      client_uuid: op.client_uuid,
      entity_title: op.entity_title,
      reason: "conflict_server_won_replay",
      local_summary: summarizeRecord(op.payload),
      server_summary: summarizeRecord(serverItem.payload),
      local_payload: op.payload,
      server_payload: serverItem.payload,
      created_at: new Date().toISOString(),
      unread: true,
    });
    notifications.push(
      `「${op.entity_title}」在其他设备已有更新，已保留服务端版本，可在同步状态中查看本地内容`,
    );
  }
}

async function applyReconciliationComparison(
  db: CampusLocalDB,
  userId: number,
  epoch: number,
  reconcilingOps: OutboxOp[],
  pulledItems: SyncPullItem[],
  finalCursorMeta: {
    next_cursor: number;
    next_entity: SyncEntity | null;
    next_id: number | null;
  } | null = null,
  authGen?: number,
): Promise<void> {
  const expectedAuthGen = authGen ?? getAuthSessionGen();
  const notifications: string[] = [];
  const orderedPulled = [...pulledItems].sort(
    (a, b) => PULL_ORDER[a.entity] - PULL_ORDER[b.entity] || a.sync_seq - b.sync_seq,
  );
  const orderedReconciling = [...reconcilingOps].sort(
    (a, b) => (a.seq ?? 0) - (b.seq ?? 0),
  );

  await db.transaction(
    "rw",
    [
      db.study_plans,
      db.study_tasks,
      db.focus_sessions,
      db.daily_checkins,
      db.user_preferences,
      db.personal_wiki_pages,
      db.sync_outbox,
      db.sync_meta,
    ],
    async () => {
      await assertWriteGate(db, userId, epoch);

      // First update parents/siblings pulled in non-pending tables so FK lookups work cleanly
      const reconcilingKeys = new Set(
        orderedReconciling.map((o) => `${o.entity}:${o.client_uuid}`),
      );
      for (const item of orderedPulled) {
        const key = `${item.entity}:${item.client_uuid ?? ""}`;
        if (!reconcilingKeys.has(key)) {
          await applyNonReconcilingPullItemInTx(db, item, notifications);
        }
      }

      for (const op of orderedReconciling) {
        const liveOp = op.seq != null ? await db.sync_outbox.get(op.seq) : null;
        if (!liveOp || liveOp.status !== "reconciling") continue;

        const hasNewerPending = await remainingPendingForRow(
          db,
          op.entity,
          op.client_uuid,
          op.seq,
        );
        const serverItem = findMatchingPullItem(op, orderedPulled);
        await reconcileSingleOpWithItemInTx(
          db,
          op,
          serverItem,
          hasNewerPending,
          notifications,
        );
      }

      // Advance main cursor atomically inside this same tx ONLY after full pull + reconcile succeeded.
      if (finalCursorMeta) {
        const curNow = await getMetaValue<number>(db, "cursor", -1);
        if (finalCursorMeta.next_cursor > curNow) {
          await db.sync_meta.put({ key: "cursor", value: finalCursorMeta.next_cursor });
          await db.sync_meta.put({
            key: "cursor_entity",
            value: finalCursorMeta.next_entity,
          });
          await db.sync_meta.put({
            key: "cursor_id",
            value: finalCursorMeta.next_id,
          });
        }
      }
    },
  );

  if (!isSameAuthContext(db, userId, epoch, expectedAuthGen)) return;
  if (
    pulledItems.some((item) => item.entity === "personal_wiki_page") ||
    reconcilingOps.some((op) => op.entity === "personal_wiki_page")
  ) {
    invalidateBm25Cache();
  }
  for (const msg of notifications) {
    notifyWarning(msg, 5000);
  }
  if (
    pulledItems.some(
      (item) => item.entity === "user_preference" || item.entity === "personal_wiki_page",
    )
  ) {
    hooks.onDataChanged?.();
  }
}

/* ---------- Pull 5-Rule Atomic Merge (Freeze v5 §2.6 Q3) ---------- */

export async function pullSince(
  dbArg?: CampusLocalDB,
  userIdArg?: number,
  epochArg?: number,
  startCursorOverride?: {
    cursor: number;
    cursorEntity: SyncEntity | null;
    cursorId: number | null;
  },
  authGenArg?: number,
): Promise<void> {
  const db = dbArg ?? getActiveLocalDb();
  const userId = userIdArg ?? getActiveOfflineUserId();
  const epoch = epochArg ?? getRuntimeAuthEpoch();
  const authGen = authGenArg ?? getAuthSessionGen();
  if (!db || userId == null || !isSameAuthContext(db, userId, epoch, authGen)) return;

  let cursor =
    startCursorOverride?.cursor ?? (await getMetaValue<number>(db, "cursor", -1));
  if (!isSameAuthContext(db, userId, epoch, authGen)) return;
  let cursorEntity =
    startCursorOverride !== undefined
      ? startCursorOverride.cursorEntity
      : await getMetaValue<SyncEntity | null>(db, "cursor_entity", null);
  if (!isSameAuthContext(db, userId, epoch, authGen)) return;
  let cursorId =
    startCursorOverride !== undefined
      ? startCursorOverride.cursorId
      : await getMetaValue<number | null>(db, "cursor_id", null);
  if (!isSameAuthContext(db, userId, epoch, authGen)) return;

  while (true) {
    await assertWriteGate(db, userId, epoch);
    if (
      !isSameAuthContext(db, userId, epoch, authGen) ||
      !isBrowserOnline() ||
      syncStatus === "paused_auth"
    ) {
      break;
    }

    const qs = new URLSearchParams({ cursor: String(cursor), limit: "200" });
    if (cursorEntity != null && cursorId != null) {
      qs.set("cursor_entity", cursorEntity);
      qs.set("cursor_id", String(cursorId));
    }

    let res: Response;
    try {
      res = await fetchSyncWithCsrfRetry(
        `/api/v1/sync/pull?${qs.toString()}`,
        { method: "GET" },
        db,
        userId,
        epoch,
        authGen,
      );
    } catch (err) {
      if (isSessionStaleError(err) || !isSameAuthContext(db, userId, epoch, authGen)) return;
      if (isNetworkError(err)) {
        markNetworkDegraded(true);
        syncStatus = "offline";
      } else {
        syncStatus = "error";
      }
      return;
    }

    if (!isSameAuthContext(db, userId, epoch, authGen)) return;
    if (res.status === 401) {
      await handleSync401(db, userId, epoch, authGen);
      return;
    }
    if (res.status === 409) {
      try {
        const body = (await res.json()) as { code?: string };
        if (body?.code === "WORKSPACE_STALE") {
          await handleSyncWorkspaceStale(db, userId, epoch, authGen);
          return;
        }
      } catch {
        /* fall through to error */
      }
    }
    if (!res.ok) {
      syncStatus = "error";
      currentLastError = `Pull HTTP ${res.status}`;
      return;
    }

    markNetworkDegraded(false);
    let page: SyncPullResponse;
    try {
      page = (await res.json()) as SyncPullResponse;
    } catch (err) {
      if (isSessionStaleError(err) || !isSameAuthContext(db, userId, epoch, authGen)) return;
      syncStatus = "error";
      currentLastError = "Pull invalid JSON";
      return;
    }
    if (!isSameAuthContext(db, userId, epoch, authGen)) return;
    await applyPullPage(db, userId, epoch, page, authGen);

    if (!page.has_more || !page.items || page.items.length === 0) {
      break;
    }
    cursor = page.next_cursor;
    cursorEntity = page.next_entity ?? null;
    cursorId = page.next_id ?? null;
  }
}

export async function applyPullPage(
  db: CampusLocalDB,
  userId: number,
  epoch: number,
  page: SyncPullResponse,
  authGen?: number,
): Promise<void> {
  const expectedAuthGen = authGen ?? getAuthSessionGen();
  const items = page.items ?? [];
  const notifications: string[] = [];

  await db.transaction(
    "rw",
    [
      db.study_plans,
      db.study_tasks,
      db.focus_sessions,
      db.daily_checkins,
      db.user_preferences,
      db.personal_wiki_pages,
      db.sync_outbox,
      db.sync_meta,
    ],
    async () => {
      await assertWriteGate(db, userId, epoch);
      const ordered = [...items].sort(
        (a, b) => PULL_ORDER[a.entity] - PULL_ORDER[b.entity] || a.sync_seq - b.sync_seq,
      );
      for (const item of ordered) {
        await applyNonReconcilingPullItemInTx(db, item, notifications);
      }
      // Rule 5: Only update cursor / cursor_entity / cursor_id when items.length > 0.
      if (items.length > 0) {
        await db.sync_meta.put({ key: "cursor", value: page.next_cursor });
        await db.sync_meta.put({
          key: "cursor_entity",
          value: page.next_entity ?? null,
        });
        await db.sync_meta.put({
          key: "cursor_id",
          value: page.next_id ?? null,
        });
      }
    },
  );

  if (!isSameAuthContext(db, userId, epoch, expectedAuthGen)) return;
  if (items.some((item) => item.entity === "personal_wiki_page")) {
    invalidateBm25Cache();
  }
  for (const msg of notifications) {
    notifyWarning(msg, 5000);
  }
  if (
    items.some(
      (item) =>
        item.entity === "user_preference" ||
        item.entity === "personal_wiki_page" ||
        item.entity === "study_task",
    )
  ) {
    hooks.onDataChanged?.();
  }
}

async function reconcileCachedPersonalCatalogOnline(
  db: CampusLocalDB,
  userId: number,
  epoch: number,
  authGen: number,
): Promise<void> {
  if (!isSameAuthContext(db, userId, epoch, authGen)) return;
  const cachedPersonalDocs = await db.cached_documents.where("scope").equals("personal").count();
  const cachedPersonalBlobs = db.offline_pdf_blobs
    ? await db.offline_pdf_blobs.where("scope").equals("personal").count()
    : 0;
  if (cachedPersonalDocs === 0 && cachedPersonalBlobs === 0) return;

  try {
    const res = await fetchSyncWithCsrfRetry(
      "/api/v1/library?scope=personal",
      { method: "GET" },
      db,
      userId,
      epoch,
      authGen,
    );
    if (!isSameAuthContext(db, userId, epoch, authGen) || !res.ok) return;
    const data = (await res.json()) as { items?: LibraryDocument[] };
    if (!isSameAuthContext(db, userId, epoch, authGen) || !Array.isArray(data?.items)) return;
    const activeIds = data.items
      .filter((doc) => doc && typeof doc.id === "number")
      .map((doc) => doc.id);
    await reconcilePersonalDocCachesLocal(db, activeIds, userId, epoch);
  } catch {
    // 目录差集对账为静默增强，不影响主同步结果
  }
}

async function resolveTargetKeyAndExisting(
  db: CampusLocalDB,
  item: SyncPullItem,
): Promise<{ clientUuid: string; existing: Record<string, unknown> | undefined }> {
  if (item.entity === "user_preference") {
    const existing = await db.user_preferences.get("singleton");
    const prefUuid =
      item.client_uuid ||
      (await getMetaValue<string>(db, "pref_client_uuid", uuidv7()));
    return {
      clientUuid: prefUuid,
      existing: existing as unknown as Record<string, unknown> | undefined,
    };
  }
  if (item.entity === "daily_checkin") {
    const localDate = String(item.payload.local_date || "");
    const existing = localDate
      ? await db.daily_checkins.get(localDate)
      : undefined;
    return {
      clientUuid:
        item.client_uuid ||
        existing?.client_uuid ||
        `legacy:daily_checkin:${item.server_id}`,
      existing: existing as unknown as Record<string, unknown> | undefined,
    };
  }
  if (item.entity === "study_plan") {
    let existing = item.client_uuid
      ? await db.study_plans.get(item.client_uuid)
      : undefined;
    if (!existing) {
      existing = await db.study_plans.where("server_id").equals(item.server_id).first();
    }
    return {
      clientUuid:
        existing?.client_uuid ??
        item.client_uuid ??
        `legacy:study_plan:${item.server_id}`,
      existing: existing as unknown as Record<string, unknown> | undefined,
    };
  }
  if (item.entity === "study_task") {
    let existing = item.client_uuid
      ? await db.study_tasks.get(item.client_uuid)
      : undefined;
    if (!existing) {
      existing = await db.study_tasks.where("server_id").equals(item.server_id).first();
    }
    return {
      clientUuid:
        existing?.client_uuid ??
        item.client_uuid ??
        `legacy:study_task:${item.server_id}`,
      existing: existing as unknown as Record<string, unknown> | undefined,
    };
  }
  if (item.entity === "personal_wiki_page") {
    let existing = item.client_uuid
      ? await db.personal_wiki_pages.get(item.client_uuid)
      : undefined;
    if (!existing) {
      existing = await db.personal_wiki_pages.where("server_id").equals(item.server_id).first();
    }
    return {
      clientUuid:
        existing?.client_uuid ??
        item.client_uuid ??
        `legacy:personal_wiki_page:${item.server_id}`,
      existing: existing as unknown as Record<string, unknown> | undefined,
    };
  }
  let existing = item.client_uuid
    ? await db.focus_sessions.get(item.client_uuid)
    : undefined;
  if (!existing) {
    existing = await db.focus_sessions.where("server_id").equals(item.server_id).first();
  }
  return {
    clientUuid:
      existing?.client_uuid ??
      item.client_uuid ??
      `legacy:focus_session:${item.server_id}`,
    existing: existing as unknown as Record<string, unknown> | undefined,
  };
}

function isPullItemFresher(
  item: SyncPullItem,
  existing: {
    sync_seq?: number;
    version?: number | null;
    server_id?: number | null;
    deleted_at?: string | null;
  },
): boolean {
  if (item.sync_seq > (existing.sync_seq ?? -1)) return true;
  if (
    item.version != null &&
    existing.version != null &&
    item.version > existing.version
  ) {
    return true;
  }
  if (existing.server_id == null) return true;
  if (item.deleted && !existing.deleted_at) return true;
  return false;
}

async function applyNonReconcilingPullItemInTx(
  db: CampusLocalDB,
  item: SyncPullItem,
  notifications: string[],
): Promise<void> {
  const { clientUuid, existing } = await resolveTargetKeyAndExisting(db, item);

  // R3 通道 B（隐私 purge）：无论是否存在本地 pending/reconciling/历史冲突，一律彻底抹除且严禁写入任何冲突正文
  if (item.entity === "personal_wiki_page" && item.deleted && isPrivacyPurgeWikiItem(item)) {
    await purgePersonalWikiLocalInTx(db, clientUuid);
    return;
  }

  const candidateOps = (
    await db.sync_outbox.where("client_uuid").equals(clientUuid).toArray()
  ).filter((o) => o.entity === item.entity);

  const pendingOps = candidateOps.filter((o) => o.status === "pending");
  const reconcilingOps = candidateOps.filter((o) => o.status === "reconciling");
  if (reconcilingOps.length > 0 && pendingOps.length === 0) {
    for (const rOp of reconcilingOps) {
      await reconcileSingleOpWithItemInTx(db, rOp, item, false, notifications);
    }
    return;
  }
  if (pendingOps.length > 0) {
    // Rule 2: local pending exists!
    if (item.deleted) {
      if (item.entity === "personal_wiki_page") {
        // R3 通道 A（普通 user_delete / doc_delete）：先保存未同步草稿到 sync_meta.conflicts 供复制，再删本地行与 Outbox
        const hasUpsert = pendingOps.some((o) => o.action === "upsert");
        if (hasUpsert) {
          const title = String(
            (existing as { title?: string } | undefined)?.title ||
              pendingOps[0]?.entity_title ||
              "个人 Wiki",
          );
          await preserveWikiDraftConflictAndRemoveInTx(
            db,
            clientUuid,
            title,
            pendingOps[0]?.payload ?? {},
            item.payload,
            "ENTITY_DELETED",
          );
          notifications.push(`「${title}」已在其他设备或因源文档删除被移除，本地草稿已保留在冲突中心供复制`);
        } else {
          for (const po of pendingOps) {
            if (po.seq != null) await db.sync_outbox.delete(po.seq);
          }
          await db.personal_wiki_pages.delete(clientUuid);
        }
        return;
      }
      const hasUpsert = pendingOps.some((o) => o.action === "upsert");
      for (const po of pendingOps) {
        if (po.seq != null) await db.sync_outbox.delete(po.seq);
      }
      await overwriteLocalFromPullItemInTx(db, item, false);
      if (hasUpsert) {
        const title = String(
          (existing as { title?: string } | undefined)?.title ||
            pendingOps[0]?.entity_title ||
            item.entity,
        );
        await appendConflictInTx(db, {
          id: uuidv7(),
          entity: item.entity,
          client_uuid: clientUuid,
          entity_title: title,
          reason: "ENTITY_DELETED",
          local_summary: summarizeRecord(pendingOps[0]?.payload ?? null),
          server_summary: "服务端已删除",
          local_payload: pendingOps[0]?.payload ?? {},
          server_payload: item.payload,
          created_at: new Date().toISOString(),
          unread: true,
        });
        notifications.push(`「${title}」已在其他设备被删除，本地修改未生效`);
      }
    } else if (existing && (existing as { server_id?: number | null }).server_id == null) {
      // Only fill server_id if null; do NOT overwrite local edits or modify base_version!
      if (item.entity === "study_plan") {
        await db.study_plans.update(clientUuid, { server_id: item.server_id });
      } else if (item.entity === "study_task") {
        await db.study_tasks.update(clientUuid, { server_id: item.server_id });
      } else if (item.entity === "focus_session") {
        await db.focus_sessions.update(clientUuid, { server_id: item.server_id });
      } else if (item.entity === "personal_wiki_page") {
        await db.personal_wiki_pages.update(clientUuid, { server_id: item.server_id });
      }
    }
    return;
  }

  // Rule 1: no local pending
  if (
    existing &&
    !isPullItemFresher(
      item,
      existing as {
        sync_seq?: number;
        version?: number | null;
        server_id?: number | null;
        deleted_at?: string | null;
      },
    )
  ) {
    return;
  }

  await overwriteLocalFromPullItemInTx(db, item, false);
}

async function overwriteLocalFromPullItemInTx(
  db: CampusLocalDB,
  item: SyncPullItem,
  keepLocalPending = false,
): Promise<void> {
  const { clientUuid, existing } = await resolveTargetKeyAndExisting(db, item);
  const p = item.payload;
  const nowIso = new Date().toISOString();
  const deletedAt = item.deleted ? (item.deleted_at ?? nowIso) : null;
  const localPending = keepLocalPending ? 1 : 0;

  if (item.entity === "study_plan") {
    const existingTyped = existing as LocalStudyPlan | undefined;
    const row: LocalStudyPlan = {
      client_uuid: clientUuid,
      server_id: item.server_id,
      local_id: existingTyped?.local_id ?? item.server_id,
      title: String(p.title ?? existingTyped?.title ?? ""),
      goal: String(p.goal ?? existingTyped?.goal ?? ""),
      start_date: String(p.start_date ?? existingTyped?.start_date ?? localDateISO()),
      end_date: String(p.end_date ?? existingTyped?.end_date ?? localDateISO()),
      daily_minutes: Number(p.daily_minutes ?? existingTyped?.daily_minutes ?? 60),
      status: p.status === "archived" ? "archived" : "active",
      version: item.version,
      sync_seq: item.sync_seq,
      deleted_at: deletedAt,
      created_at: String(p.created_at ?? existingTyped?.created_at ?? nowIso),
      updated_at: String(p.updated_at ?? nowIso),
      local_pending: localPending,
    };
    await db.study_plans.put(row);
    if (item.deleted) {
      await unlinkNonPendingPlanChildrenInTx(db, clientUuid, item.server_id);
    } else {
      // Bidirectional FK backfill: update study_tasks referencing plan_server_id
      const waitingTasks = await db.study_tasks
        .where("plan_server_id")
        .equals(item.server_id)
        .toArray();
      for (const t of waitingTasks) {
        if (!t.plan_client_uuid) {
          await db.study_tasks.update(t.client_uuid, { plan_client_uuid: clientUuid });
        }
      }
    }
    return;
  }

  if (item.entity === "study_task") {
    const existingTyped = existing as LocalStudyTask | undefined;
    const planServerId =
      typeof p.plan_id === "number" ? p.plan_id : null;
    let planClientUuid: string | null = null;
    if (planServerId != null) {
      const parentPlan = await db.study_plans
        .where("server_id")
        .equals(planServerId)
        .first();
      if (parentPlan && !parentPlan.deleted_at) {
        planClientUuid = parentPlan.client_uuid;
      }
    }
    const row: LocalStudyTask = {
      client_uuid: clientUuid,
      server_id: item.server_id,
      local_id: existingTyped?.local_id ?? item.server_id,
      plan_client_uuid: planClientUuid,
      plan_server_id: planServerId,
      title: String(p.title ?? existingTyped?.title ?? ""),
      scheduled_date: String(p.scheduled_date ?? existingTyped?.scheduled_date ?? localDateISO()),
      planned_start_time:
        p.planned_start_time != null ? String(p.planned_start_time) : null,
      estimated_minutes: Number(p.estimated_minutes ?? existingTyped?.estimated_minutes ?? 25),
      priority:
        p.priority === "high" || p.priority === "low" ? p.priority : "normal",
      status:
        p.status === "done" || p.status === "archived" ? p.status : "todo",
      kind: p.kind === "deadline" ? "deadline" : "task",
      due_at: p.due_at != null ? String(p.due_at) : null,
      completed_at: p.completed_at != null ? String(p.completed_at) : null,
      version: item.version,
      sync_seq: item.sync_seq,
      deleted_at: deletedAt,
      created_at: String(p.created_at ?? existingTyped?.created_at ?? nowIso),
      updated_at: String(p.updated_at ?? nowIso),
      local_pending: localPending,
    };
    await db.study_tasks.put(row);
    // Bidirectional FK backfill: update focus_sessions referencing task_server_id (only when task is not deleted)
    if (!item.deleted) {
      await db.focus_sessions
        .filter((s) => s.task_server_id === item.server_id && s.task_client_uuid == null)
        .modify({ task_client_uuid: clientUuid, task_title: row.title });
    }
    return;
  }

  if (item.entity === "focus_session") {
    const existingTyped = existing as LocalFocusSession | undefined;
    const taskServerId = typeof p.task_id === "number" ? p.task_id : null;
    let taskClientUuid: string | null = null;
    let taskTitle: string | null = existingTyped?.task_title ?? null;
    if (taskServerId != null) {
      const parentTask = await db.study_tasks
        .where("server_id")
        .equals(taskServerId)
        .first();
      if (parentTask && !parentTask.deleted_at) {
        taskClientUuid = parentTask.client_uuid;
        taskTitle = parentTask.title;
      }
    }
    const targetMin = normalizeFocusTargetMinutes(p.target_minutes, 25);
    const intervalsRaw = Array.isArray(p.intervals)
      ? (p.intervals as LocalFocusInterval[])
      : [];
    const realUuid =
      item.client_uuid && !item.client_uuid.startsWith("legacy:") ? item.client_uuid : null;
    const finalUuid = realUuid ?? clientUuid;
    if (existingTyped && existingTyped.client_uuid !== finalUuid) {
      await db.focus_sessions.delete(existingTyped.client_uuid);
    }
    const row: LocalFocusSession = {
      client_uuid: finalUuid,
      server_id: item.server_id,
      local_id: existingTyped?.local_id ?? item.server_id,
      task_client_uuid: taskClientUuid,
      task_server_id: taskServerId,
      task_title: taskTitle,
      status:
        p.status === "paused" || p.status === "completed" || p.status === "cancelled"
          ? p.status
          : "running",
      target_minutes: targetMin,
      started_at: String(p.started_at ?? existingTyped?.started_at ?? nowIso),
      ended_at: p.ended_at != null ? String(p.ended_at) : null,
      last_resumed_at: p.last_resumed_at != null ? String(p.last_resumed_at) : null,
      accumulated_seconds: Number(p.accumulated_seconds ?? 0),
      intervals: intervalsRaw,
      version: item.version,
      sync_seq: item.sync_seq,
      created_at: String(p.created_at ?? existingTyped?.created_at ?? nowIso),
      local_pending: localPending,
    };
    await db.focus_sessions.put(row);
    return;
  }

  if (item.entity === "daily_checkin") {
    const existingTyped = existing as LocalDailyCheckin | undefined;
    const localDate = String(p.local_date ?? existingTyped?.local_date ?? "");
    if (!localDate) return;
    await db.daily_checkins.put({
      local_date: localDate,
      client_uuid: item.client_uuid ?? existingTyped?.client_uuid ?? clientUuid,
      server_id: item.server_id,
      note: String(p.note ?? ""),
      share_note: false,
      sync_seq: item.sync_seq,
      created_at: String(p.created_at ?? existingTyped?.created_at ?? nowIso),
      local_pending: localPending,
    });
    return;
  }

  if (item.entity === "user_preference") {
    const existingTyped = existing as LocalUserPreference | undefined;
    const periods = Array.isArray(p.custom_period_times_json)
      ? (p.custom_period_times_json as LocalPreferencePeriod[])
      : (existingTyped?.custom_period_times_json ?? []);
    const row: LocalUserPreference = {
      key: "singleton",
      server_id: item.server_id,
      current_term: String(p.current_term ?? existingTyped?.current_term ?? ""),
      term_start_monday:
        p.term_start_monday !== undefined
          ? (p.term_start_monday as string | null)
          : (existingTyped?.term_start_monday ?? null),
      gpa_scale:
        p.gpa_scale === "5.0"
          ? "5.0"
          : p.gpa_scale === "4.0"
            ? "4.0"
            : (existingTyped?.gpa_scale ?? "4.0"),
      custom_period_times_json: periods,
      weekly_focus_target_minutes: Number(
        p.weekly_focus_target_minutes ?? existingTyped?.weekly_focus_target_minutes ?? 150,
      ),
      pomodoro_minutes: Number(p.pomodoro_minutes ?? existingTyped?.pomodoro_minutes ?? 25),
      short_break_minutes: Number(
        p.short_break_minutes ?? existingTyped?.short_break_minutes ?? 5,
      ),
      long_break_minutes: Number(
        p.long_break_minutes ?? existingTyped?.long_break_minutes ?? 15,
      ),
      auto_start_break: Boolean(
        p.auto_start_break ?? existingTyped?.auto_start_break ?? false,
      ),
      sound_enabled: Boolean(p.sound_enabled ?? existingTyped?.sound_enabled ?? true),
      default_task_minutes: Number(
        p.default_task_minutes ?? existingTyped?.default_task_minutes ?? 30,
      ),
      conflict_alert_enabled: Boolean(
        p.conflict_alert_enabled ?? existingTyped?.conflict_alert_enabled ?? true,
      ),
      theme_mode:
        p.theme_mode === "light" || p.theme_mode === "dark" ? p.theme_mode : "system",
      ui_density: p.ui_density === "compact" ? "compact" : "comfortable",
      notify_before_class_minutes: Number(
        p.notify_before_class_minutes ?? existingTyped?.notify_before_class_minutes ?? 15,
      ),
      notify_ddl_enabled: Boolean(
        p.notify_ddl_enabled ?? existingTyped?.notify_ddl_enabled ?? true,
      ),
      default_rag_scope:
        p.default_rag_scope === "campus" || p.default_rag_scope === "personal"
          ? p.default_rag_scope
          : "all",
      web_search_policy:
        p.web_search_policy === "always" || p.web_search_policy === "never"
          ? p.web_search_policy
          : "ask",
      answer_style: p.answer_style === "detailed" ? "detailed" : "concise",
      version: item.version,
      sync_seq: item.sync_seq,
      updated_at: String(p.updated_at ?? nowIso),
      local_pending: localPending,
    };
    await db.user_preferences.put(row);
    return;
  }

  if (item.entity === "personal_wiki_page") {
    if (item.deleted) {
      await db.personal_wiki_pages.delete(clientUuid);
      return;
    }
    const existingTyped = existing as LocalPersonalWikiPage | undefined;
    const statusRaw = String(p.status ?? existingTyped?.status ?? "fresh");
    const status: WikiPageStatus =
      statusRaw === "edited" || statusRaw === "stale" ? statusRaw : "fresh";
    const row: LocalPersonalWikiPage = {
      client_uuid: clientUuid,
      server_id: item.server_id,
      local_id: existingTyped?.local_id ?? item.server_id,
      slug: String(p.slug ?? existingTyped?.slug ?? `wiki-${item.server_id}`),
      title: String(p.title ?? existingTyped?.title ?? ""),
      category: String(p.category ?? existingTyped?.category ?? ""),
      body_md: String(p.body_md ?? existingTyped?.body_md ?? ""),
      backlinks_json:
        p.backlinks_json !== undefined
          ? parseWikiBacklinks(p.backlinks_json)
          : (existingTyped?.backlinks_json ?? []),
      status,
      has_user_edits: Boolean(p.has_user_edits ?? existingTyped?.has_user_edits ?? false),
      has_pending_candidate: Boolean(
        p.has_pending_candidate ?? existingTyped?.has_pending_candidate ?? false,
      ),
      source_document_ids: Array.isArray(p.source_document_ids)
        ? (p.source_document_ids as number[])
        : (existingTyped?.source_document_ids ?? []),
      version: item.version,
      sync_seq: item.sync_seq,
      deleted_at: null,
      delete_reason: null,
      created_at: String(p.created_at ?? existingTyped?.created_at ?? nowIso),
      updated_at: String(p.updated_at ?? nowIso),
      local_pending: localPending,
    };
    await db.personal_wiki_pages.put(row);
  }
}

export async function markAllConflictsRead(): Promise<void> {
  const db = getActiveLocalDb();
  if (!db) return;
  await db.transaction("rw", db.sync_meta, async () => {
    const conflicts = await getConflicts(db);
    await db.sync_meta.put({
      key: "conflicts",
      value: conflicts.map((c) => ({ ...c, unread: false })),
    });
  });
  await emitSnapshot();
}

export async function dismissConflict(id: string): Promise<void> {
  const db = getActiveLocalDb();
  if (!db) return;
  await db.transaction("rw", db.sync_meta, async () => {
    const conflicts = await getConflicts(db);
    await db.sync_meta.put({
      key: "conflicts",
      value: conflicts.filter((c) => c.id !== id),
    });
  });
  await emitSnapshot();
}

export async function discardFailedOp(seq: number): Promise<void> {
  const db = getActiveLocalDb();
  if (!db) return;
  await db.sync_outbox.delete(seq);
  await emitSnapshot();
}
