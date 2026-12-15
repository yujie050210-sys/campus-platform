import Dexie, { type Table } from "dexie";
import type { ConflictRecord, SyncEntity } from "../api/types";
import type {
  CachedDocument,
  CachedSearchChunk,
  CachedSnapshot,
  LocalDailyCheckin,
  LocalFocusSession,
  LocalPersonalWikiPage,
  LocalStudyPlan,
  LocalStudyTask,
  LocalUserPreference,
  OfflinePdfBlob,
  OutboxOp,
  SyncMetaEntry,
  SyncMetaKey,
} from "./types";
import { uuidv7 } from "./uuidv7";
import { bumpAuthSessionGen, getAuthSessionGen, installAuthFetchGuard } from "./network";

export const DB_NAME_PREFIX = "campus_local_u";
export const WORKSPACE_DB_NAME_PREFIX = "campus_local_w_";

export interface WorkspaceDbScope {
  workspaceId?: string;
  generation?: number;
}

export function buildLocalDbName(userId: number, scope?: WorkspaceDbScope): string {
  const wsId = scope?.workspaceId?.trim() || "";
  const gen = scope?.generation;
  if (wsId && typeof gen === "number" && Number.isInteger(gen) && gen > 0) {
    return `${WORKSPACE_DB_NAME_PREFIX}${wsId}_g${gen}_u${userId}`;
  }
  return `${DB_NAME_PREFIX}${userId}`;
}

export class CampusLocalDB extends Dexie {
  study_plans!: Table<LocalStudyPlan, string>;
  study_tasks!: Table<LocalStudyTask, string>;
  focus_sessions!: Table<LocalFocusSession, string>;
  daily_checkins!: Table<LocalDailyCheckin, string>;
  user_preferences!: Table<LocalUserPreference, string>;
  sync_outbox!: Table<OutboxOp, number>;
  sync_meta!: Table<SyncMetaEntry, SyncMetaKey>;
  cached_documents!: Table<CachedDocument, number>;
  cached_search_chunks!: Table<CachedSearchChunk, string>;
  cached_snapshots!: Table<CachedSnapshot, string>;
  personal_wiki_pages!: Table<LocalPersonalWikiPage, string>;
  offline_pdf_blobs!: Table<OfflinePdfBlob, string>;

  readonly ownerUserId: number;
  readonly workspaceId: string;
  readonly workspaceGeneration: number;

  constructor(userId: number, scope?: WorkspaceDbScope) {
    super(buildLocalDbName(userId, scope));
    this.ownerUserId = userId;
    this.workspaceId = scope?.workspaceId?.trim() || "";
    this.workspaceGeneration =
      typeof scope?.generation === "number" && Number.isInteger(scope.generation) && scope.generation > 0
        ? scope.generation
        : 0;
    // Exact frozen v5 §2.2 stores() definition — do not alter table names, keys, or indexes.
    this.version(1).stores({
      // 1–5：对应后端 /sync/push & /sync/pull 五类可写实体
      study_plans: "client_uuid, server_id, status, sync_seq, deleted_at, updated_at",
      study_tasks:
        "client_uuid, server_id, plan_client_uuid, plan_server_id, scheduled_date, status, [scheduled_date+status], sync_seq, deleted_at",
      focus_sessions: "client_uuid, server_id, task_client_uuid, status, started_at, sync_seq",
      daily_checkins: "local_date, client_uuid, server_id, sync_seq",
      user_preferences: "key, server_id, sync_seq",

      // 6–7：Outbox 与同步控制元数据
      sync_outbox: "++seq, &op_id, status, [status+next_retry_at], entity, client_uuid, created_at",
      sync_meta: "key",

      // 8–9：离线文档全文缓存与本地 BM25 切片（严禁把正文 text/content 放进索引）
      cached_documents: "doc_id, scope, updated_at, cached_at",
      cached_search_chunks: "chunk_key, doc_id, version_id, scope",

      // 10：只读页面降级快照（timetable:<term> / graduation / grades / summary:<start>:<end>）
      cached_snapshots: "cache_key, updated_at",
    });

    // M3-D Dexie v2：完整保留 v1 10 表结构与 sync_meta 9 固定 key，新增 2 表（总计 12 表）
    this.version(2).stores({
      study_plans: "client_uuid, server_id, status, sync_seq, deleted_at, updated_at",
      study_tasks:
        "client_uuid, server_id, plan_client_uuid, plan_server_id, scheduled_date, status, [scheduled_date+status], sync_seq, deleted_at",
      focus_sessions: "client_uuid, server_id, task_client_uuid, status, started_at, sync_seq",
      daily_checkins: "local_date, client_uuid, server_id, sync_seq",
      user_preferences: "key, server_id, sync_seq",
      sync_outbox: "++seq, &op_id, status, [status+next_retry_at], entity, client_uuid, created_at",
      sync_meta: "key",
      cached_documents: "doc_id, scope, updated_at, cached_at",
      cached_search_chunks: "chunk_key, doc_id, version_id, scope",
      cached_snapshots: "cache_key, updated_at",
      // 11：个人 LLM-Wiki 页面（严禁索引 body_md 或 compiled_candidate_md）
      personal_wiki_pages:
        "client_uuid, server_id, slug, category, status, sync_seq, deleted_at, updated_at",
      // 12：按需离线 PDF Blob 缓存（每用户 50 MiB LRU 上限）
      offline_pdf_blobs: "blob_key, doc_id, version_id, scope, cached_at",
    });
  }
}

interface InFlightOpenEntry {
  promise: Promise<CampusLocalDB | null>;
  bumpedEpoch: boolean;
}

class StaleOpenAbortError extends Error {
  constructor() {
    super("auth session changed during db open");
    this.name = "StaleOpenAbortError";
  }
}

let activeDb: CampusLocalDB | null = null;
let activeUserId: number | null = null;
let lastOpenedUserId: number | null = null;
let lastOpenedDbName: string | null = null;
let runtimeAuthEpoch = 1;
const inFlightOpens = new Map<string, InFlightOpenEntry>();
const dbCacheInvalidators = new Set<() => void>();

export function registerDbCacheInvalidator(fn: () => void): void {
  dbCacheInvalidators.add(fn);
}

function notifyDbCacheInvalidators(): void {
  for (const fn of dbCacheInvalidators) {
    try {
      fn();
    } catch {
      /* ignore cache invalidator errors */
    }
  }
}

export function hasIndexedDB(): boolean {
  return typeof globalThis.indexedDB !== "undefined";
}

export function getActiveLocalDb(): CampusLocalDB | null {
  return activeDb;
}

export function getActiveOfflineUserId(): number | null {
  return activeUserId;
}

export function getRuntimeAuthEpoch(): number {
  return runtimeAuthEpoch;
}

/**
 * Synchronously bump in-memory auth epoch without touching Dexie.
 * Used when HTTP 401 arrives outside sync (e.g. fetchMe) to satisfy zero-Dexie redline.
 */
export function bumpRuntimeAuthEpochSync(): number {
  runtimeAuthEpoch += 1;
  return runtimeAuthEpoch;
}

export function setActiveOfflineUserId(userId: number | null): void {
  activeUserId = userId;
}

export class WriteGateError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "WriteGateError";
  }
}

/**
 * Triple write-gate assertion required by freeze v5 §2.2 before any async callback writes to IDB:
 * 1. activeDb === db and db.ownerUserId === expectedUserId
 * 2. sync_meta["owner_user_id"] === expectedUserId
 * 3. capturedEpoch === runtimeAuthEpoch
 */
export async function assertWriteGate(
  db: CampusLocalDB,
  expectedUserId: number,
  capturedEpoch: number,
): Promise<void> {
  if (capturedEpoch !== runtimeAuthEpoch) {
    throw new WriteGateError("auth epoch mismatch");
  }
  if (!activeDb || activeDb !== db || db.ownerUserId !== expectedUserId || activeUserId !== expectedUserId) {
    throw new WriteGateError("active database owner mismatch");
  }
  const ownerRow = await db.sync_meta.get("owner_user_id");
  if (!ownerRow || ownerRow.value !== expectedUserId) {
    throw new WriteGateError("sync_meta owner_user_id mismatch");
  }
  if (capturedEpoch !== runtimeAuthEpoch || !activeDb || activeDb !== db) {
    throw new WriteGateError("auth state changed during gate check");
  }
}

async function ensureMetaDefaultsInTx(
  db: CampusLocalDB,
  userId: number,
  bumpPersistedEpoch: boolean,
  expectedAuthSessionGen?: number,
): Promise<number> {
  if (expectedAuthSessionGen !== undefined && getAuthSessionGen() !== expectedAuthSessionGen) {
    throw new StaleOpenAbortError();
  }
  const defaults: Array<[SyncMetaKey, unknown]> = [
    ["owner_user_id", userId],
    ["cursor", -1],
    ["cursor_entity", null],
    ["cursor_id", null],
    ["pref_client_uuid", uuidv7()],
    ["last_synced_at", null],
    ["conflicts", []],
    ["next_local_id", -1],
    ["auth_epoch", 1],
  ];
  for (const [key, value] of defaults) {
    if (expectedAuthSessionGen !== undefined && getAuthSessionGen() !== expectedAuthSessionGen) {
      throw new StaleOpenAbortError();
    }
    const existing = await db.sync_meta.get(key);
    if (expectedAuthSessionGen !== undefined && getAuthSessionGen() !== expectedAuthSessionGen) {
      throw new StaleOpenAbortError();
    }
    if (!existing) {
      await db.sync_meta.put({ key, value });
    }
  }
  const row = await db.sync_meta.get("auth_epoch");
  const cur = typeof row?.value === "number" ? row.value : 1;
  if (bumpPersistedEpoch) {
    if (expectedAuthSessionGen !== undefined && getAuthSessionGen() !== expectedAuthSessionGen) {
      throw new StaleOpenAbortError();
    }
    const nextEpoch = Math.max(cur + 1, runtimeAuthEpoch);
    await db.sync_meta.put({ key: "auth_epoch", value: nextEpoch });
    return nextEpoch;
  }
  return cur;
}

export async function openUserDb(
  userId: number,
  options: {
    bumpPersistedEpoch?: boolean;
    expectedAuthSessionGen?: number;
    workspaceId?: string;
    generation?: number;
  } = {},
): Promise<CampusLocalDB | null> {
  installAuthFetchGuard();
  if (!hasIndexedDB()) return null;
  const explicitGen = options.expectedAuthSessionGen;
  if (explicitGen !== undefined && getAuthSessionGen() !== explicitGen) {
    return null;
  }
  const scope: WorkspaceDbScope = {
    workspaceId: options.workspaceId,
    generation: options.generation,
  };
  const targetDbName = buildLocalDbName(userId, scope);

  for (let attempt = 0; attempt < 4; attempt += 1) {
    if (explicitGen !== undefined && getAuthSessionGen() !== explicitGen) {
      return null;
    }

    if (
      activeDb &&
      activeDb.ownerUserId === userId &&
      activeDb.name === targetDbName &&
      activeDb.isOpen()
    ) {
      const targetDb = activeDb;
      const checkGen = explicitGen ?? getAuthSessionGen();
      if (options.bumpPersistedEpoch) {
        let persisted: number;
        try {
          persisted = await targetDb.transaction("rw", targetDb.sync_meta, () =>
            ensureMetaDefaultsInTx(targetDb, userId, true, checkGen),
          );
        } catch (err) {
          if (err instanceof StaleOpenAbortError) {
            return null;
          }
          throw err;
        }
        if (
          (explicitGen !== undefined && getAuthSessionGen() !== explicitGen) ||
          getAuthSessionGen() !== checkGen
        ) {
          return null;
        }
        runtimeAuthEpoch = Math.max(runtimeAuthEpoch, persisted);
      }
      if (
        (explicitGen !== undefined && getAuthSessionGen() !== explicitGen) ||
        getAuthSessionGen() !== checkGen
      ) {
        return null;
      }
      if (activeDb !== targetDb || !targetDb.isOpen()) {
        continue;
      }
      activeUserId = userId;
      lastOpenedUserId = userId;
      lastOpenedDbName = targetDbName;
      return targetDb;
    }

    const prevUserId = activeUserId;
    const switchedUser = Boolean(
      (activeDb && (activeDb.ownerUserId !== userId || activeDb.name !== targetDbName)) ||
        (lastOpenedUserId !== null && lastOpenedUserId !== userId) ||
        (lastOpenedDbName !== null && lastOpenedDbName !== targetDbName),
    );
    if (attempt === 0 && switchedUser && explicitGen === undefined) {
      bumpAuthSessionGen();
    }
    const guardGen = explicitGen ?? getAuthSessionGen();
    const openKey = `${targetDbName}:${guardGen}`;

    const existing = inFlightOpens.get(openKey);
    if (existing) {
      const opened = await existing.promise;
      if (
        (explicitGen !== undefined && getAuthSessionGen() !== explicitGen) ||
        getAuthSessionGen() !== guardGen
      ) {
        return null;
      }
      if (!opened || activeDb !== opened || !opened.isOpen()) {
        continue;
      }
      if (options.bumpPersistedEpoch && !existing.bumpedEpoch) {
        continue;
      }
      return opened;
    }

    if (activeDb && (activeDb.ownerUserId !== userId || activeDb.name !== targetDbName)) {
      await closeActiveUserDb({
        bumpEpoch: true,
        clearReadOnlyCachesIfOutboxEmpty: false,
        expectedPrevUserId: prevUserId,
        expectedAuthSessionGen: guardGen,
      });
      if (getAuthSessionGen() !== guardGen) {
        return null;
      }
    }

    const shouldBumpPersisted = Boolean(options.bumpPersistedEpoch || switchedUser);
    const run = (async () => {
      const db = new CampusLocalDB(userId, scope);
      await db.open();
      if (getAuthSessionGen() !== guardGen) {
        try {
          db.close();
        } catch {
          /* ignore */
        }
        return null;
      }
      let persistedEpoch: number;
      try {
        persistedEpoch = await db.transaction("rw", db.sync_meta, () =>
          ensureMetaDefaultsInTx(db, userId, shouldBumpPersisted, guardGen),
        );
      } catch (err) {
        if (err instanceof StaleOpenAbortError) {
          try {
            db.close();
          } catch {
            /* ignore */
          }
          return null;
        }
        throw err;
      }
      if (getAuthSessionGen() !== guardGen) {
        try {
          db.close();
        } catch {
          /* ignore */
        }
        return null;
      }
      if (activeDb && activeDb !== db) {
        try {
          activeDb.close();
        } catch {
          /* ignore */
        }
      }
      activeDb = db;
      activeUserId = userId;
      lastOpenedUserId = userId;
      lastOpenedDbName = targetDbName;
      runtimeAuthEpoch = Math.max(runtimeAuthEpoch, persistedEpoch);
      return db;
    })();

    const entry: InFlightOpenEntry = { promise: run, bumpedEpoch: shouldBumpPersisted };
    inFlightOpens.set(openKey, entry);
    let opened: CampusLocalDB | null;
    try {
      opened = await entry.promise;
    } finally {
      if (inFlightOpens.get(openKey) === entry) {
        inFlightOpens.delete(openKey);
      }
    }

    if (
      (explicitGen !== undefined && getAuthSessionGen() !== explicitGen) ||
      getAuthSessionGen() !== guardGen
    ) {
      return null;
    }
    if (opened) {
      return opened;
    }
  }
  return null;
}

/**
 * Bump runtimeAuthEpoch synchronously; if activeDb is already open, also persist sync_meta.auth_epoch.
 * Returns the epoch owned by this bump call (never a later session's epoch).
 */
export async function bumpPersistedAuthEpochIfOpen(): Promise<number> {
  const capturedAuthGen = getAuthSessionGen();
  const nextRuntime = bumpRuntimeAuthEpochSync();
  const db = activeDb;
  if (!db || !db.isOpen()) return nextRuntime;
  try {
    const persisted = await db.transaction("rw", db.sync_meta, async () => {
      if (
        activeDb !== db ||
        runtimeAuthEpoch !== nextRuntime ||
        getAuthSessionGen() !== capturedAuthGen
      ) {
        return nextRuntime;
      }
      const row = await db.sync_meta.get("auth_epoch");
      const nextVal = Math.max((typeof row?.value === "number" ? row.value : 1) + 1, nextRuntime);
      await db.sync_meta.put({ key: "auth_epoch", value: nextVal });
      return nextVal;
    });
    const ownEpoch = Math.max(nextRuntime, persisted);
    if (
      activeDb === db &&
      getAuthSessionGen() === capturedAuthGen &&
      runtimeAuthEpoch === nextRuntime
    ) {
      runtimeAuthEpoch = Math.max(runtimeAuthEpoch, ownEpoch);
    }
    return ownEpoch;
  } catch {
    return nextRuntime;
  }
}

export async function closeActiveUserDb(options?: {
  bumpEpoch?: boolean;
  clearReadOnlyCachesIfOutboxEmpty?: boolean;
  expectedPrevUserId?: number | null;
  expectedAuthSessionGen?: number;
}): Promise<void> {
  if (
    options?.expectedAuthSessionGen !== undefined &&
    getAuthSessionGen() !== options.expectedAuthSessionGen
  ) {
    return;
  }
  if (options?.bumpEpoch) {
    bumpRuntimeAuthEpochSync();
  }
  const db = activeDb;
  activeDb = null;
  activeUserId = null;
  if (!db) return;

  try {
    if (db.isOpen()) {
      if (options?.bumpEpoch) {
        await db.transaction("rw", db.sync_meta, async () => {
          const row = await db.sync_meta.get("auth_epoch");
          const nextVal = Math.max((typeof row?.value === "number" ? row.value : 1) + 1, runtimeAuthEpoch);
          await db.sync_meta.put({ key: "auth_epoch", value: nextVal });
        });
      }
      if (options?.clearReadOnlyCachesIfOutboxEmpty) {
        const outboxCount = await db.sync_outbox
          .where("status")
          .anyOf(["pending", "reconciling"])
          .count();
        if (outboxCount === 0) {
          await db.transaction(
            "rw",
            [db.cached_documents, db.cached_search_chunks, db.cached_snapshots, db.offline_pdf_blobs],
            async () => {
              await db.cached_documents.clear();
              await db.cached_search_chunks.clear();
              await db.cached_snapshots.clear();
              await db.offline_pdf_blobs.clear();
            },
          );
        }
      }
    }
  } catch {
    /* ignore cleanup errors on close */
  } finally {
    try {
      db.close();
    } catch {
      /* ignore */
    }
    notifyDbCacheInvalidators();
  }
}

export async function getMetaValue<T>(db: CampusLocalDB, key: SyncMetaKey, fallback: T): Promise<T> {
  const row = await db.sync_meta.get(key);
  if (!row || row.value === undefined) return fallback;
  return row.value as T;
}

export async function allocateLocalIdInTx(db: CampusLocalDB): Promise<number> {
  const row = await db.sync_meta.get("next_local_id");
  const current = typeof row?.value === "number" ? row.value : -1;
  await db.sync_meta.put({ key: "next_local_id", value: current - 1 });
  return current;
}

export async function appendConflictInTx(db: CampusLocalDB, record: ConflictRecord): Promise<void> {
  const row = await db.sync_meta.get("conflicts");
  const list = Array.isArray(row?.value) ? ([...row.value] as ConflictRecord[]) : [];
  const next = [record, ...list].slice(0, 20);
  await db.sync_meta.put({ key: "conflicts", value: next });
}

export async function removeConflictsForEntityInTx(
  db: CampusLocalDB,
  entity: SyncEntity,
  clientUuid: string,
): Promise<void> {
  const row = await db.sync_meta.get("conflicts");
  const list = Array.isArray(row?.value) ? (row.value as ConflictRecord[]) : [];
  const next = list.filter((c) => !(c.entity === entity && c.client_uuid === clientUuid));
  if (next.length !== list.length) {
    await db.sync_meta.put({ key: "conflicts", value: next });
  }
}

export async function getConflicts(db: CampusLocalDB): Promise<ConflictRecord[]> {
  const row = await db.sync_meta.get("conflicts");
  return Array.isArray(row?.value) ? (row.value as ConflictRecord[]) : [];
}

/** Count pending/reconciling ops for a specific user/workspace DB without mutating activeDb if unopened. */
export async function countPendingOpsForUser(
  userId: number,
  scope?: WorkspaceDbScope,
): Promise<number> {
  if (!hasIndexedDB()) return 0;
  const targetDbName = buildLocalDbName(userId, scope);
  if (
    activeDb &&
    activeDb.ownerUserId === userId &&
    activeDb.name === targetDbName &&
    activeDb.isOpen()
  ) {
    return activeDb.sync_outbox.where("status").anyOf(["pending", "reconciling"]).count();
  }
  const temp = new CampusLocalDB(userId, scope);
  try {
    await temp.open();
    return await temp.sync_outbox.where("status").anyOf(["pending", "reconciling"]).count();
  } catch {
    return 0;
  } finally {
    try {
      temp.close();
    } catch {
      /* ignore */
    }
  }
}

/**
 * Apply privacy deletion scopes locally so deleted data cannot be resurrected on reconnect
 * and deleted personal docs / academic snapshots are removed immediately.
 */
export async function clearPrivacyScopesLocal(
  db: CampusLocalDB,
  scopes: string[],
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<void> {
  const uid = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? runtimeAuthEpoch;
  await assertWriteGate(db, uid, epoch);

  const hasStudy = scopes.includes("study");
  const hasPersonalDocs = scopes.includes("personal_documents");
  const hasAcademics = scopes.includes("academics");
  if (!hasStudy && !hasPersonalDocs && !hasAcademics) return;

  await db.transaction(
    "rw",
    [
      db.study_plans,
      db.study_tasks,
      db.focus_sessions,
      db.daily_checkins,
      db.personal_wiki_pages,
      db.sync_outbox,
      db.sync_meta,
      db.cached_documents,
      db.cached_search_chunks,
      db.cached_snapshots,
      db.offline_pdf_blobs,
    ],
    async () => {
      await assertWriteGate(db, uid, epoch);
      if (hasStudy) {
        await db.study_plans.clear();
        await db.study_tasks.clear();
        await db.focus_sessions.clear();
        await db.daily_checkins.clear();
        await db.sync_outbox
          .where("entity")
          .anyOf(["study_plan", "study_task", "focus_session", "daily_checkin"])
          .delete();
        await db.sync_meta.put({ key: "cursor", value: -1 });
        await db.sync_meta.put({ key: "cursor_entity", value: null });
        await db.sync_meta.put({ key: "cursor_id", value: null });
        const existingConflicts = await getConflicts(db);
        const studyEntities = new Set(["study_plan", "study_task", "focus_session", "daily_checkin"]);
        await db.sync_meta.put({
          key: "conflicts",
          value: existingConflicts.filter((c) => !studyEntities.has(c.entity)),
        });
      }

      if (hasPersonalDocs) {
        const personalDocs = await db.cached_documents.where("scope").equals("personal").toArray();
        const personalIds = personalDocs.map((d) => d.doc_id);
        await db.cached_documents.where("scope").equals("personal").delete();
        for (const docId of personalIds) {
          await db.cached_search_chunks.where("doc_id").equals(docId).delete();
        }
        await db.cached_search_chunks.where("scope").equals("personal").delete();
        // M3-D：personal_documents 域联动清除个人 Wiki、离线 PDF、Wiki Outbox 与全部 Wiki 冲突记录
        await db.personal_wiki_pages.clear();
        await db.offline_pdf_blobs.where("scope").equals("personal").delete();
        await db.sync_outbox.where("entity").equals("personal_wiki_page").delete();
        const existingConflicts = await getConflicts(db);
        await db.sync_meta.put({
          key: "conflicts",
          value: existingConflicts.filter((c) => c.entity !== "personal_wiki_page"),
        });
      }

      if (hasAcademics) {
        const snapshots = await db.cached_snapshots.toArray();
        const keys = snapshots
          .map((s) => s.cache_key)
          .filter(
            (key) =>
              key.startsWith("timetable:") || key === "graduation" || key === "grades",
          );
        if (keys.length > 0) {
          await db.cached_snapshots.bulkDelete(keys);
        }
      }
    },
  );
  notifyDbCacheInvalidators();
}
