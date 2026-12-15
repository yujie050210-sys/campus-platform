import Dexie from "dexie";
import type { SyncEntity, SyncOpAction, SyncPushOp } from "../api/types";
import type { CampusLocalDB } from "./db";
import type { OutboxOp } from "./types";
import { uuidv7 } from "./uuidv7";

export const MAX_PUSH_BATCH_SIZE = 50;
export const MAX_BACKOFF_MS = 60_000;

export const PREFERENCE_FIELDS = [
  "current_term",
  "term_start_monday",
  "gpa_scale",
  "custom_period_times_json",
  "weekly_focus_target_minutes",
  "pomodoro_minutes",
  "short_break_minutes",
  "long_break_minutes",
  "auto_start_break",
  "sound_enabled",
  "default_task_minutes",
  "conflict_alert_enabled",
  "theme_mode",
  "ui_density",
  "notify_before_class_minutes",
  "notify_ddl_enabled",
  "default_rag_scope",
  "web_search_policy",
  "answer_style",
] as const;

export const ALLOWED_FIELDS: Record<SyncEntity, readonly string[]> = {
  study_plan: ["title", "goal", "start_date", "end_date", "daily_minutes", "status"],
  study_task: [
    "title",
    "scheduled_date",
    "planned_start_time",
    "estimated_minutes",
    "priority",
    "status",
    "kind",
    "due_at",
    "plan_client_uuid",
    "completed_local_date",
  ],
  focus_session: [
    "task_client_uuid",
    "status",
    "target_minutes",
    "started_at",
    "ended_at",
    "last_resumed_at",
    "accumulated_seconds",
    "intervals",
  ],
  daily_checkin: ["local_date", "note", "share_note"],
  user_preference: PREFERENCE_FIELDS,
  personal_wiki_page: ["slug", "title", "category", "body_md", "backlinks_json"],
};

const TIMESTAMP_FIELDS = new Set(["started_at", "ended_at", "last_resumed_at", "due_at"]);

export function toUtcIso(value: string | Date): string {
  if (value instanceof Date) {
    return value.toISOString();
  }
  const trimmed = value.trim();
  const hasOffset = /(?:Z|[+-]\d{2}:\d{2})$/i.test(trimmed);
  const parsed = new Date(hasOffset ? trimmed : `${trimmed}Z`);
  if (Number.isNaN(parsed.getTime())) {
    return trimmed;
  }
  return parsed.toISOString();
}

export function normalizeIntervals(
  raw: unknown,
): Array<{ start_at: string; end_at: string }> | undefined {
  if (!Array.isArray(raw)) return undefined;
  const normalized: Array<{ start_at: string; end_at: string }> = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const startRaw = (item as { start_at?: unknown }).start_at;
    const endRaw = (item as { end_at?: unknown }).end_at;
    if (typeof startRaw !== "string" || typeof endRaw !== "string") continue;
    const startIso = toUtcIso(startRaw);
    const endIso = toUtcIso(endRaw);
    if (Date.parse(endIso) > Date.parse(startIso)) {
      normalized.push({ start_at: startIso, end_at: endIso });
    }
    if (normalized.length >= 64) break;
  }
  return normalized;
}

/** Strictly project raw entity properties onto backend FIELDS[entity]. */
export function projectPayload(
  entity: SyncEntity,
  raw: Record<string, unknown>,
): Record<string, unknown> {
  const allowed = new Set(ALLOWED_FIELDS[entity]);
  const out: Record<string, unknown> = {};
  for (const [key, val] of Object.entries(raw)) {
    if (!allowed.has(key) || val === undefined) continue;
    if (TIMESTAMP_FIELDS.has(key) && typeof val === "string") {
      out[key] = toUtcIso(val);
      continue;
    }
    if (entity === "focus_session" && key === "intervals") {
      const ivs = normalizeIntervals(val);
      if (ivs !== undefined) out[key] = ivs;
      continue;
    }
    if (entity === "study_task" && key === "planned_start_time" && val === "") {
      out[key] = null;
      continue;
    }
    if (entity === "daily_checkin" && key === "share_note") {
      out[key] = false;
      continue;
    }
    if (entity === "personal_wiki_page" && key === "backlinks_json") {
      if (Array.isArray(val)) {
        out[key] = val
          .map((item) => String(item).trim())
          .filter((item) => item.length > 0)
          .slice(0, 64);
        continue;
      }
      if (typeof val === "string") {
        try {
          const parsed = JSON.parse(val);
          if (Array.isArray(parsed)) {
            out[key] = parsed
              .map((item) => String(item).trim())
              .filter((item) => item.length > 0)
              .slice(0, 64);
            continue;
          }
        } catch {
          out[key] = [];
          continue;
        }
      }
    }
    out[key] = val;
  }
  return out;
}

/** Build wire-safe SyncPushOp omitting local control fields and invalid base_version. */
export function projectWireOp(op: OutboxOp): SyncPushOp {
  const wire: SyncPushOp = {
    op_id: op.op_id,
    entity: op.entity,
    client_uuid: op.client_uuid,
    action: op.action,
    client_updated_at: toUtcIso(op.client_updated_at),
    payload: op.action === "delete" ? {} : projectPayload(op.entity, op.payload),
  };
  if (
    op.entity !== "daily_checkin" &&
    typeof op.base_version === "number" &&
    Number.isInteger(op.base_version)
  ) {
    wire.base_version = op.base_version;
  }
  return wire;
}

/** Exponential backoff 1s -> 2s -> 4s -> 8s -> 16s -> 32s -> 60s plus 0-20% jitter, capped at 60s. */
export function computeBackoffMs(
  retryCount: number,
  randomFn: () => number = Math.random,
): number {
  const step = Math.max(0, retryCount - 1);
  const base = Math.min(MAX_BACKOFF_MS, 1000 * Math.pow(2, step));
  const jitter = 1 + Math.max(0, Math.min(1, randomFn())) * 0.2;
  return Math.min(MAX_BACKOFF_MS, Math.round(base * jitter));
}

export interface EnqueueOpInput {
  entity: SyncEntity;
  client_uuid: string;
  action: SyncOpAction;
  base_version?: number;
  client_updated_at?: string;
  payload: Record<string, unknown>;
  entity_title: string;
  is_synced_entity?: boolean;
}

/**
 * Enqueue or coalesce an outbox mutation inside an active Dexie rw transaction.
 * Enforces immutability for attempt_count > 0 ops, in-place upsert coalescing,
 * unsynced create+delete cancellation (including unsynced child tasks under a plan),
 * and synced upsert->delete replacement preserving base_version.
 */
export async function enqueueOpInTx(
  db: CampusLocalDB,
  input: EnqueueOpInput,
): Promise<OutboxOp | null> {
  const nowIso = toUtcIso(input.client_updated_at ?? new Date());
  const existingAll = await db.sync_outbox
    .where("client_uuid")
    .equals(input.client_uuid)
    .toArray();
  const sameEntityPending = existingAll
    .filter((o) => o.entity === input.entity && o.status === "pending")
    .sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0));

  const latest = sameEntityPending.length > 0 ? sameEntityPending[sameEntityPending.length - 1] : null;
  const hasAttemptedOnEntity = existingAll.some(
    (o) => o.entity === input.entity && o.attempt_count > 0,
  );
  const projected = input.action === "delete" ? {} : projectPayload(input.entity, input.payload);

  if (latest && latest.attempt_count === 0) {
    if (latest.action === "upsert" && input.action === "upsert") {
      const mergedPayload = { ...latest.payload, ...projected };
      await db.sync_outbox.update(latest.seq!, {
        payload: mergedPayload,
        client_updated_at: nowIso,
        entity_title: input.entity_title || latest.entity_title,
      });
      return {
        ...latest,
        payload: mergedPayload,
        client_updated_at: nowIso,
        entity_title: input.entity_title || latest.entity_title,
      };
    }

    if (latest.action === "upsert" && input.action === "delete") {
      const hasBaseVersion = typeof latest.base_version === "number";
      const synced = Boolean(input.is_synced_entity) || hasBaseVersion || hasAttemptedOnEntity;
      if (!synced) {
        // Unsynced create + delete: remove both entity and pending op cleanly.
        if (latest.seq != null) {
          await db.sync_outbox.delete(latest.seq);
        }
        if (input.entity === "study_plan") {
          await cancelUnsyncedPlanChildrenInTx(db, input.client_uuid);
        }
        return null;
      }

      // Synced row upsert -> delete: replace with delete preserving base_version.
      await db.sync_outbox.update(latest.seq!, {
        action: "delete",
        payload: {},
        client_updated_at: nowIso,
        entity_title: input.entity_title || latest.entity_title,
      });
      return {
        ...latest,
        action: "delete",
        payload: {},
        client_updated_at: nowIso,
        entity_title: input.entity_title || latest.entity_title,
      };
    }

    if (latest.action === "delete" && input.action === "delete") {
      return latest;
    }
  }

  // If deleting an unsynced plan with no pending op (edge fallback), ensure children clean up.
  if (input.action === "delete" && input.entity === "study_plan") {
    const synced =
      Boolean(input.is_synced_entity) ||
      typeof input.base_version === "number" ||
      hasAttemptedOnEntity;
    if (!synced) {
      await cancelUnsyncedPlanChildrenInTx(db, input.client_uuid);
      return null;
    }
  }

  const record: OutboxOp = {
    op_id: uuidv7(),
    entity: input.entity,
    client_uuid: input.client_uuid,
    action: input.action,
    ...(input.entity !== "daily_checkin" &&
    typeof input.base_version === "number" &&
    Number.isInteger(input.base_version)
      ? { base_version: input.base_version }
      : {}),
    client_updated_at: nowIso,
    payload: projected,
    status: "pending",
    attempt_count: 0,
    retry_count: 0,
    next_retry_at: 0,
    last_error: null,
    created_at: new Date().toISOString(),
    entity_title: input.entity_title,
    reconcile_sync_seq: null,
  };
  const seq = await db.sync_outbox.add(record);
  return { ...record, seq };
}

async function cancelUnsyncedPlanChildrenInTx(
  db: CampusLocalDB,
  planClientUuid: string,
): Promise<void> {
  const tx = Dexie.currentTransaction;
  const hasTasksTable = !tx || tx.storeNames.includes("study_tasks");
  const removedTaskUuids = new Set<string>();
  if (hasTasksTable) {
    const childTasks = await db.study_tasks
      .where("plan_client_uuid")
      .equals(planClientUuid)
      .toArray();
    for (const task of childTasks) {
      if (task.server_id == null) {
        removedTaskUuids.add(task.client_uuid);
        await db.study_tasks.delete(task.client_uuid);
      } else {
        await db.study_tasks.update(task.client_uuid, {
          plan_client_uuid: null,
          plan_server_id: null,
        });
      }
    }
  }

  const taskOps = await db.sync_outbox.where("entity").equals("study_task").toArray();
  for (const op of taskOps) {
    const refsPlan = op.payload?.plan_client_uuid === planClientUuid;
    const isRemovedChild = removedTaskUuids.has(op.client_uuid);
    if ((refsPlan || isRemovedChild) && op.base_version == null && op.attempt_count === 0) {
      if (op.seq != null) {
        await db.sync_outbox.delete(op.seq);
      }
      if (hasTasksTable && !isRemovedChild) {
        const maybeRow = await db.study_tasks.get(op.client_uuid);
        if (maybeRow && maybeRow.server_id == null) {
          await db.study_tasks.delete(op.client_uuid);
        }
      }
    }
  }
}

/**
 * Select up to maxBatch pending ops ordered strictly by seq ASC.
 * Enforces max 1 op per (entity, client_uuid) per batch and prevents later ops
 * or dependent child ops (task -> plan, focus -> task) from overtaking deferred/reconciling parents.
 */
export async function selectPushBatch(
  db: CampusLocalDB,
  nowMs = Date.now(),
  maxBatch = MAX_PUSH_BATCH_SIZE,
): Promise<OutboxOp[]> {
  const activeOps = await db.sync_outbox
    .where("status")
    .anyOf(["pending", "reconciling"])
    .toArray();
  activeOps.sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0));

  const seenEntityRows = new Set<string>();
  const deferredPlanUuids = new Set<string>();
  const deferredTaskUuids = new Set<string>();
  const batch: OutboxOp[] = [];
  for (const op of activeOps) {
    const rowKey = `${op.entity}:${op.client_uuid}`;
    if (seenEntityRows.has(rowKey)) {
      if (op.entity === "study_task") deferredTaskUuids.add(op.client_uuid);
      continue;
    }
    seenEntityRows.add(rowKey);

    const parentPlanRef =
      op.entity === "study_task" && typeof op.payload?.plan_client_uuid === "string"
        ? op.payload.plan_client_uuid
        : null;
    const parentTaskRef =
      op.entity === "focus_session" && typeof op.payload?.task_client_uuid === "string"
        ? op.payload.task_client_uuid
        : null;
    const blockedByParent =
      (parentPlanRef !== null && deferredPlanUuids.has(parentPlanRef)) ||
      (parentTaskRef !== null && deferredTaskUuids.has(parentTaskRef));

    if (op.status === "pending" && op.next_retry_at <= nowMs && !blockedByParent) {
      batch.push(op);
      if (batch.length >= maxBatch) break;
    } else {
      if (op.entity === "study_plan") deferredPlanUuids.add(op.client_uuid);
      if (op.entity === "study_task") deferredTaskUuids.add(op.client_uuid);
    }
  }
  return batch;
}

/** Backfill server_version into subsequent queued ops for the same entity after an earlier op commits. */
export async function updateSubsequentPendingBaseVersionInTx(
  db: CampusLocalDB,
  entity: SyncEntity,
  clientUuid: string,
  serverVersion: number | null | undefined,
  afterSeq: number | undefined,
): Promise<void> {
  if (entity === "daily_checkin" || typeof serverVersion !== "number" || afterSeq == null) {
    return;
  }
  const peers = await db.sync_outbox.where("client_uuid").equals(clientUuid).toArray();
  for (const peer of peers) {
    if (
      peer.entity === entity &&
      peer.status === "pending" &&
      peer.seq != null &&
      peer.seq > afterSeq &&
      (peer.base_version == null || peer.base_version < serverVersion)
    ) {
      await db.sync_outbox.update(peer.seq, { base_version: serverVersion });
    }
  }
}
