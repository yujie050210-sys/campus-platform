import type {
  LibraryDocument,
  ReaderDocument,
  SyncEntity,
  SyncPullItem,
  SyncPullResponse,
  SyncPushOp,
  SyncPushResponse,
  SyncPushResult,
  WikiDeleteReason,
  WikiPageStatus,
} from "../../api/types";
import { ALLOWED_FIELDS, PREFERENCE_FIELDS } from "../outbox";

const VALID_ENTITIES = new Set<SyncEntity>([
  "study_plan",
  "study_task",
  "focus_session",
  "daily_checkin",
  "user_preference",
  "personal_wiki_page",
]);

const MAX_WIKI_BATCH_BYTES = 1024 * 1024;

export interface ServerPlanRow {
  entity: "study_plan";
  id: number;
  user_id: number;
  client_uuid: string;
  title: string;
  goal: string;
  start_date: string;
  end_date: string;
  daily_minutes: number;
  status: "active" | "archived";
  version: number;
  sync_seq: number;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ServerTaskRow {
  entity: "study_task";
  id: number;
  user_id: number;
  client_uuid: string;
  plan_id: number | null;
  title: string;
  scheduled_date: string;
  planned_start_time: string | null;
  estimated_minutes: number;
  priority: "low" | "normal" | "high";
  status: "todo" | "done" | "archived";
  kind: "task" | "deadline";
  due_at: string | null;
  completed_at: string | null;
  version: number;
  sync_seq: number;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ServerFocusRow {
  entity: "focus_session";
  id: number;
  user_id: number;
  client_uuid: string;
  task_id: number | null;
  status: "running" | "paused" | "completed" | "cancelled";
  target_minutes: number;
  started_at: string;
  ended_at: string | null;
  last_resumed_at: string | null;
  accumulated_seconds: number;
  intervals: Array<{ start_at: string; end_at: string }>;
  version: number;
  sync_seq: number;
  created_at: string;
}

export interface ServerCheckinRow {
  entity: "daily_checkin";
  id: number;
  user_id: number;
  client_uuid: string;
  local_date: string;
  note: string;
  share_note: boolean;
  sync_seq: number;
  created_at: string;
}

export interface ServerPrefRow {
  entity: "user_preference";
  id: number;
  user_id: number;
  client_uuid: null;
  values: Record<string, unknown>;
  version: number;
  sync_seq: number;
  updated_at: string;
}

export interface ServerWikiRow {
  entity: "personal_wiki_page";
  id: number;
  user_id: number;
  client_uuid: string;
  slug: string;
  title: string;
  category: string;
  body_md: string;
  backlinks_json: string[];
  status: WikiPageStatus;
  has_user_edits: boolean;
  has_pending_candidate: boolean;
  compiled_candidate_md: string | null;
  version: number;
  sync_seq: number;
  deleted_at: string | null;
  delete_reason: WikiDeleteReason | null;
  created_at: string;
  updated_at: string;
}

type SavedOpLog = {
  status: SyncPushResult["status"];
  code?: string;
  server_id?: number;
  client_uuid?: string;
  sync_seq?: number;
  version?: number | null;
};

export interface MockTraceEvent {
  type: "push_commit" | "response_dropped" | "push_replay" | "pull";
  at: string;
  detail: string;
}

function hasTzOffset(val: unknown): boolean {
  return (
    typeof val === "string" &&
    /(?:Z|[+-]\d{2}:\d{2})$/i.test(val.trim()) &&
    !Number.isNaN(Date.parse(val))
  );
}

/**
 * 解析带时区 ISO 字符串为精确 UTC 微秒数（保留 Python 6 位微秒精度）。
 */
function parseIsoMicros(val: string): number {
  const s = val.trim();
  const m = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})$/i.exec(s);
  if (!m) {
    const ms = Date.parse(s);
    return Number.isNaN(ms) ? NaN : ms * 1000;
  }
  const baseMs = Date.parse(`${m[1]}${m[3]}`);
  if (Number.isNaN(baseMs)) return NaN;
  const fracRaw = (m[2] ?? "").slice(0, 6).padEnd(6, "0");
  const fracMicros = Number(fracRaw);
  return baseMs * 1000 + fracMicros;
}

function floorIntervalMicrosSec(iv: { start_at: string; end_at: string }): number {
  const s = parseIsoMicros(iv.start_at);
  const e = parseIsoMicros(iv.end_at);
  if (!Number.isFinite(s) || !Number.isFinite(e) || e <= s) return 0;
  return Math.floor((e - s) / 1_000_000);
}

function toHMS(val: string | null | undefined): string | null {
  if (!val) return null;
  const t = val.trim();
  return t.length === 5 ? `${t}:00` : t;
}

export class MockSyncServer {
  private nextId = 1;
  private seqByUser = new Map<number, number>();
  public plans = new Map<number, ServerPlanRow[]>();
  public tasks = new Map<number, ServerTaskRow[]>();
  public focuses = new Map<number, ServerFocusRow[]>();
  public checkins = new Map<number, ServerCheckinRow[]>();
  public prefs = new Map<number, ServerPrefRow>();
  public wikis = new Map<number, ServerWikiRow[]>();
  public opLogs = new Map<string, SavedOpLog>();

  public libraryCatalog = new Map<string, LibraryDocument[]>();
  public readerDocs = new Map<number, ReaderDocument>();

  public activeUserId = 1;
  public currentCsrf = "csrf-initial";
  public refreshedCsrf = "csrf-refreshed";
  public nextErrorQueue: Array<{
    target: "push" | "pull" | "any";
    status: number;
    body?: unknown;
    headers?: Record<string, string>;
    dropAfterCommit?: boolean;
  }> = [];

  public dropNextPushResponseAfterCommit = false;
  public calls: Array<{ method: string; url: string; body?: unknown }> = [];
  public trace: MockTraceEvent[] = [];

  installOnGlobalFetch(): () => void {
    const prev = globalThis.fetch;
    globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) =>
      this.handleFetch(input, init);
    return () => {
      globalThis.fetch = prev;
    };
  }

  private allocId(): number {
    return this.nextId++;
  }

  private nextSeq(userId: number): number {
    const next = (this.seqByUser.get(userId) ?? 0) + 1;
    this.seqByUser.set(userId, next);
    return next;
  }

  private getPlans(userId: number): ServerPlanRow[] {
    let arr = this.plans.get(userId);
    if (!arr) {
      arr = [];
      this.plans.set(userId, arr);
    }
    return arr;
  }

  private getTasks(userId: number): ServerTaskRow[] {
    let arr = this.tasks.get(userId);
    if (!arr) {
      arr = [];
      this.tasks.set(userId, arr);
    }
    return arr;
  }

  private getFocuses(userId: number): ServerFocusRow[] {
    let arr = this.focuses.get(userId);
    if (!arr) {
      arr = [];
      this.focuses.set(userId, arr);
    }
    return arr;
  }

  private getCheckins(userId: number): ServerCheckinRow[] {
    let arr = this.checkins.get(userId);
    if (!arr) {
      arr = [];
      this.checkins.set(userId, arr);
    }
    return arr;
  }

  private getWikis(userId: number): ServerWikiRow[] {
    let arr = this.wikis.get(userId);
    if (!arr) {
      arr = [];
      this.wikis.set(userId, arr);
    }
    return arr;
  }

  seedWiki(
    userId: number,
    partial: Partial<ServerWikiRow> & { title: string; slug: string },
  ): ServerWikiRow {
    const seq = this.nextSeq(userId);
    const now = new Date().toISOString();
    const row: ServerWikiRow = {
      entity: "personal_wiki_page",
      id: partial.id ?? this.allocId(),
      user_id: userId,
      client_uuid: partial.client_uuid ?? `srv-wiki-${Math.random().toString(36).slice(2)}`,
      slug: partial.slug,
      title: partial.title,
      category: partial.category ?? "",
      body_md: partial.body_md ?? "",
      backlinks_json: partial.backlinks_json ?? [],
      status: partial.status ?? "fresh",
      has_user_edits: partial.has_user_edits ?? false,
      has_pending_candidate: partial.has_pending_candidate ?? false,
      compiled_candidate_md: partial.compiled_candidate_md ?? null,
      version: partial.version ?? 1,
      sync_seq: seq,
      deleted_at: partial.deleted_at ?? null,
      delete_reason: partial.delete_reason ?? null,
      created_at: partial.created_at ?? now,
      updated_at: partial.updated_at ?? now,
    };
    this.getWikis(userId).push(row);
    return row;
  }

  bumpWikiOnOtherDevice(
    userId: number,
    clientUuid: string,
    patch: Partial<
      Pick<ServerWikiRow, "title" | "body_md" | "category" | "status" | "has_pending_candidate" | "compiled_candidate_md">
    >,
  ): ServerWikiRow {
    const row = this.getWikis(userId).find((w) => w.client_uuid === clientUuid);
    if (!row) throw new Error(`Wiki not found: ${clientUuid}`);
    Object.assign(row, patch);
    row.version += 1;
    row.sync_seq = this.nextSeq(userId);
    row.updated_at = new Date().toISOString();
    return row;
  }

  deleteWikiOnOtherDevice(
    userId: number,
    clientUuid: string,
    reason: "user_delete" | "doc_delete" | "privacy_purge" = "user_delete",
  ): ServerWikiRow {
    const row = this.getWikis(userId).find((w) => w.client_uuid === clientUuid);
    if (!row) throw new Error(`Wiki not found: ${clientUuid}`);
    const now = new Date().toISOString();
    row.title = "";
    row.category = "";
    row.body_md = "";
    row.backlinks_json = [];
    row.compiled_candidate_md = null;
    row.has_user_edits = false;
    row.has_pending_candidate = false;
    row.status = "stale";
    row.slug = reason === "privacy_purge" ? `purged-${row.id}` : `deleted-${row.id}`;
    row.deleted_at = now;
    row.delete_reason = reason;
    row.version += 1;
    row.sync_seq = this.nextSeq(userId);
    row.updated_at = now;
    if (reason === "privacy_purge") {
      for (const [k, log] of this.opLogs.entries()) {
        if (k.startsWith(`${userId}:`) && log.client_uuid === clientUuid) {
          this.opLogs.set(k, { status: "purged", client_uuid: clientUuid });
        }
      }
    }
    return row;
  }

  private ensurePref(userId: number): ServerPrefRow {
    let pref = this.prefs.get(userId);
    if (!pref) {
      pref = {
        entity: "user_preference",
        id: this.allocId(),
        user_id: userId,
        client_uuid: null,
        values: {
          current_term: "",
          term_start_monday: null,
          gpa_scale: "4.0",
          custom_period_times_json: [],
          weekly_focus_target_minutes: 150,
          pomodoro_minutes: 25,
          short_break_minutes: 5,
          long_break_minutes: 15,
          auto_start_break: false,
          sound_enabled: true,
          default_task_minutes: 30,
          conflict_alert_enabled: true,
          theme_mode: "system",
          ui_density: "comfortable",
          notify_before_class_minutes: 15,
          notify_ddl_enabled: true,
          default_rag_scope: "all",
          web_search_policy: "ask",
          answer_style: "concise",
        },
        version: 1,
        sync_seq: 0,
        updated_at: new Date().toISOString(),
      };
      this.prefs.set(userId, pref);
    }
    return pref;
  }

  seedPurgedOp(userId: number, opId: string, clientUuid: string): void {
    this.opLogs.set(`${userId}:${opId}`, {
      status: "purged",
      client_uuid: clientUuid,
    });
  }

  seedPlan(userId: number, partial: Partial<ServerPlanRow> & { title: string }): ServerPlanRow {
    const seq = this.nextSeq(userId);
    const now = new Date().toISOString();
    const row: ServerPlanRow = {
      entity: "study_plan",
      id: partial.id ?? this.allocId(),
      user_id: userId,
      client_uuid: partial.client_uuid ?? `srv-plan-${Math.random().toString(36).slice(2)}`,
      title: partial.title,
      goal: partial.goal ?? "",
      start_date: partial.start_date ?? now.slice(0, 10),
      end_date: partial.end_date ?? now.slice(0, 10),
      daily_minutes: partial.daily_minutes ?? 60,
      status: partial.status ?? "active",
      version: partial.version ?? 1,
      sync_seq: seq,
      deleted_at: partial.deleted_at ?? null,
      created_at: partial.created_at ?? now,
      updated_at: partial.updated_at ?? now,
    };
    this.getPlans(userId).push(row);
    return row;
  }

  seedTask(userId: number, partial: Partial<ServerTaskRow> & { title: string }): ServerTaskRow {
    const seq = this.nextSeq(userId);
    const now = new Date().toISOString();
    const row: ServerTaskRow = {
      entity: "study_task",
      id: partial.id ?? this.allocId(),
      user_id: userId,
      client_uuid: partial.client_uuid ?? `srv-task-${Math.random().toString(36).slice(2)}`,
      plan_id: partial.plan_id ?? null,
      title: partial.title,
      scheduled_date: partial.scheduled_date ?? now.slice(0, 10),
      planned_start_time: toHMS(partial.planned_start_time ?? null),
      estimated_minutes: partial.estimated_minutes ?? 25,
      priority: partial.priority ?? "normal",
      status: partial.status ?? "todo",
      kind: partial.kind ?? "task",
      due_at: partial.due_at ?? null,
      completed_at: partial.completed_at ?? null,
      version: partial.version ?? 1,
      sync_seq: seq,
      deleted_at: partial.deleted_at ?? null,
      created_at: partial.created_at ?? now,
      updated_at: partial.updated_at ?? now,
    };
    this.getTasks(userId).push(row);
    return row;
  }

  seedCheckin(
    userId: number,
    partial: { client_uuid?: string; local_date: string; note?: string; share_note?: boolean },
  ): ServerCheckinRow {
    const seq = this.nextSeq(userId);
    const now = new Date().toISOString();
    const row: ServerCheckinRow = {
      entity: "daily_checkin",
      id: this.allocId(),
      user_id: userId,
      client_uuid: partial.client_uuid ?? `srv-ck-${Math.random().toString(36).slice(2)}`,
      local_date: partial.local_date,
      note: partial.note ?? "",
      share_note: Boolean(partial.share_note),
      sync_seq: seq,
      created_at: now,
    };
    this.getCheckins(userId).push(row);
    return row;
  }

  bumpPlanOnOtherDevice(
    userId: number,
    clientUuid: string,
    patch: Partial<Pick<ServerPlanRow, "title" | "deleted_at" | "status" | "updated_at">>,
  ): ServerPlanRow {
    const row = this.getPlans(userId).find((p) => p.client_uuid === clientUuid);
    if (!row) throw new Error(`Plan not found: ${clientUuid}`);
    Object.assign(row, patch);
    row.version += 1;
    row.sync_seq = this.nextSeq(userId);
    if (!patch.updated_at) row.updated_at = "2099-01-01T00:00:00.000Z";
    return row;
  }

  bumpTaskOnOtherDevice(
    userId: number,
    clientUuid: string,
    patch: Partial<Pick<ServerTaskRow, "title" | "deleted_at" | "status" | "updated_at">>,
  ): ServerTaskRow {
    const row = this.getTasks(userId).find((t) => t.client_uuid === clientUuid);
    if (!row) throw new Error(`Task not found: ${clientUuid}`);
    Object.assign(row, patch);
    row.version += 1;
    row.sync_seq = this.nextSeq(userId);
    if (!patch.updated_at) row.updated_at = "2099-01-01T00:00:00.000Z";
    return row;
  }

  private snapshot(
    entity: SyncEntity,
    row: ServerPlanRow | ServerTaskRow | ServerFocusRow | ServerCheckinRow | ServerPrefRow | ServerWikiRow,
  ): SyncPullItem {
    if (entity === "personal_wiki_page") {
      const r = row as ServerWikiRow;
      // D7 边界：_snapshot 仅携带 has_pending_candidate，严禁透出 compiled_candidate_md 全文
      return {
        entity,
        client_uuid: r.client_uuid,
        server_id: r.id,
        version: r.version,
        sync_seq: r.sync_seq,
        deleted: r.deleted_at != null,
        ...(r.deleted_at ? { deleted_at: r.deleted_at } : {}),
        ...(r.delete_reason ? { delete_reason: r.delete_reason } : {}),
        payload: {
          slug: r.slug,
          title: r.title,
          category: r.category,
          body_md: r.body_md,
          backlinks_json: r.backlinks_json,
          status: r.status,
          has_user_edits: r.has_user_edits,
          has_pending_candidate: r.has_pending_candidate,
          delete_reason: r.delete_reason ?? "",
          created_at: r.created_at,
          updated_at: r.updated_at,
        },
      };
    }
    if (entity === "study_plan") {
      const r = row as ServerPlanRow;
      return {
        entity,
        client_uuid: r.client_uuid,
        server_id: r.id,
        version: r.version,
        sync_seq: r.sync_seq,
        deleted: r.deleted_at != null,
        ...(r.deleted_at ? { deleted_at: r.deleted_at } : {}),
        payload: {
          title: r.title,
          goal: r.goal,
          start_date: r.start_date,
          end_date: r.end_date,
          daily_minutes: r.daily_minutes,
          status: r.status,
          created_at: r.created_at,
          updated_at: r.updated_at,
        },
      };
    }
    if (entity === "study_task") {
      const r = row as ServerTaskRow;
      return {
        entity,
        client_uuid: r.client_uuid,
        server_id: r.id,
        version: r.version,
        sync_seq: r.sync_seq,
        deleted: r.deleted_at != null,
        ...(r.deleted_at ? { deleted_at: r.deleted_at } : {}),
        payload: {
          title: r.title,
          scheduled_date: r.scheduled_date,
          planned_start_time: r.planned_start_time,
          estimated_minutes: r.estimated_minutes,
          priority: r.priority,
          status: r.status,
          kind: r.kind,
          due_at: r.due_at,
          plan_id: r.plan_id,
          completed_at: r.completed_at,
          created_at: r.created_at,
          updated_at: r.updated_at,
        },
      };
    }
    if (entity === "focus_session") {
      const r = row as ServerFocusRow;
      return {
        entity,
        client_uuid: r.client_uuid,
        server_id: r.id,
        version: r.version,
        sync_seq: r.sync_seq,
        deleted: false,
        payload: {
          task_id: r.task_id,
          status: r.status,
          target_minutes: r.target_minutes,
          started_at: r.started_at,
          ended_at: r.ended_at,
          accumulated_seconds: r.accumulated_seconds,
          last_resumed_at: r.last_resumed_at,
          created_at: r.created_at,
          intervals: r.intervals,
        },
      };
    }
    if (entity === "daily_checkin") {
      const r = row as ServerCheckinRow;
      return {
        entity,
        client_uuid: r.client_uuid,
        server_id: r.id,
        version: null,
        sync_seq: r.sync_seq,
        deleted: false,
        payload: {
          local_date: r.local_date,
          note: r.note,
          share_note: r.share_note,
          created_at: r.created_at,
        },
      };
    }
    const r = row as ServerPrefRow;
    return {
      entity: "user_preference",
      client_uuid: null,
      server_id: r.id,
      version: r.version,
      sync_seq: r.sync_seq,
      deleted: false,
      payload: { ...r.values },
    };
  }

  private jsonResponse(status: number, data: unknown, headers?: Record<string, string>): Response {
    return new Response(JSON.stringify(data), {
      status,
      headers: {
        "Content-Type": "application/json",
        ...(headers || {}),
      },
    });
  }

  public processPush(userId: number, rawBody: unknown): { status: number; body: unknown } {
    if (!rawBody || typeof rawBody !== "object" || !Array.isArray((rawBody as { ops?: unknown }).ops)) {
      return { status: 422, body: { code: "VALIDATION_ERROR", message: "Invalid batch body" } };
    }
    const ops = (rawBody as { ops: unknown[] }).ops;
    if (ops.length < 1 || ops.length > 100) {
      return { status: 422, body: { code: "VALIDATION_ERROR", message: "Batch must contain 1..100 ops" } };
    }
    let wikiBatchBytes = 0;
    for (const raw of ops) {
      if (!raw || typeof raw !== "object") {
        return { status: 422, body: { code: "VALIDATION_ERROR", message: "Invalid op item" } };
      }
      const o = raw as Record<string, unknown>;
      if (
        typeof o.op_id !== "string" ||
        o.op_id.length < 1 ||
        o.op_id.length > 36 ||
        typeof o.client_uuid !== "string" ||
        o.client_uuid.length < 1 ||
        o.client_uuid.length > 36 ||
        typeof o.entity !== "string" ||
        !VALID_ENTITIES.has(o.entity as SyncEntity)
      ) {
        return { status: 422, body: { code: "VALIDATION_ERROR", message: "Invalid batch op envelope" } };
      }
      if (o.entity === "personal_wiki_page") {
        wikiBatchBytes += new TextEncoder().encode(JSON.stringify(o.payload ?? {})).byteLength;
      }
    }
    if (wikiBatchBytes > MAX_WIKI_BATCH_BYTES) {
      return { status: 422, body: { code: "PAYLOAD_TOO_LARGE", message: "Wiki batch exceeds 1 MiB" } };
    }

    const results: SyncPushResult[] = [];
    let cursor = this.seqByUser.get(userId) ?? null;
    let last: { entity: SyncEntity; id: number } | null = null;
    const now = new Date();
    const todayStr = new Date(now.getTime() - now.getTimezoneOffset() * 60_000)
      .toISOString()
      .slice(0, 10);

    for (const op of ops as SyncPushOp[]) {
      const logKey = `${userId}:${op.op_id}`;
      const existingLog = this.opLogs.get(logKey);
      if (existingLog) {
        this.trace.push({
          type: "push_replay",
          at: new Date().toISOString(),
          detail: `op_id=${op.op_id} saved=${existingLog.status}`,
        });
        if (existingLog.status === "purged") {
          results.push({
            op_id: op.op_id,
            entity: op.entity,
            client_uuid: op.client_uuid,
            status: "purged",
          });
        } else {
          // Rule 7: Faithful replay flattening — drops server_snapshot & server_client_uuid
          results.push({
            op_id: op.op_id,
            entity: op.entity,
            client_uuid: op.client_uuid,
            status: "replayed",
            ...(existingLog.code ? { code: existingLog.code } : {}),
            ...(existingLog.server_id != null ? { server_id: existingLog.server_id } : {}),
            ...(existingLog.version !== undefined ? { server_version: existingLog.version } : {}),
            ...(existingLog.sync_seq != null ? { sync_seq: existingLog.sync_seq } : {}),
          });
        }
        continue;
      }

      const result = this.applySinglePushOp(userId, op, todayStr);
      this.trace.push({
        type: "push_commit",
        at: new Date().toISOString(),
        detail: `op_id=${op.op_id} entity=${op.entity} status=${result.status} code=${result.code ?? ""}`,
      });
      if (result.sync_seq != null) {
        cursor = Math.max(cursor ?? 0, result.sync_seq);
      }
      if (result.server_id != null && result.status !== "rejected" && result.status !== "conflict_server_won") {
        last = { entity: op.entity, id: result.server_id };
      }
      this.opLogs.set(logKey, {
        status: result.status,
        ...(result.code ? { code: result.code } : {}),
        ...(result.server_id != null ? { server_id: result.server_id } : {}),
        client_uuid: op.client_uuid,
        ...(result.sync_seq != null ? { sync_seq: result.sync_seq } : {}),
        ...(result.server_version !== undefined ? { version: result.server_version } : {}),
      });
      results.push(result);
    }

    const body: SyncPushResponse = {
      results,
      cursor,
      ...(last ? { next_entity: last.entity, next_id: last.id } : {}),
    };
    return { status: 200, body };
  }

  private rejectResult(op: SyncPushOp, code: string): SyncPushResult {
    return { op_id: op.op_id, entity: op.entity, client_uuid: op.client_uuid, status: "rejected", code };
  }

  private applySinglePushOp(userId: number, op: SyncPushOp, todayStr: string): SyncPushResult {
    if (op.action !== "upsert" && op.action !== "delete") {
      return this.rejectResult(op, "VALIDATION_ERROR");
    }
    if (
      op.action === "delete" &&
      op.entity !== "study_plan" &&
      op.entity !== "study_task" &&
      op.entity !== "personal_wiki_page"
    ) {
      return this.rejectResult(op, "ACTION_NOT_ALLOWED");
    }
    if (op.client_updated_at !== undefined && !hasTzOffset(op.client_updated_at)) {
      return this.rejectResult(op, "VALIDATION_ERROR");
    }
    if ("base_version" in op && (typeof op.base_version !== "number" || !Number.isInteger(op.base_version))) {
      return this.rejectResult(op, "VALIDATION_ERROR");
    }

    if (op.action === "delete") {
      if (op.entity === "personal_wiki_page") {
        const wiki = this.getWikis(userId).find((w) => w.client_uuid === op.client_uuid);
        if (!wiki || wiki.deleted_at != null) {
          if (wiki?.delete_reason === "privacy_purge") {
            return this.rejectResult(op, "ENTITY_PURGED");
          }
          return {
            op_id: op.op_id,
            entity: op.entity,
            client_uuid: op.client_uuid,
            status: "already_deleted",
            ...(wiki ? { server_id: wiki.id, server_version: wiki.version, sync_seq: wiki.sync_seq } : {}),
          };
        }
        if ("base_version" in op && op.base_version !== wiki.version) {
          return {
            op_id: op.op_id,
            entity: op.entity,
            client_uuid: op.client_uuid,
            status: "conflict_server_won",
            server_id: wiki.id,
            server_version: wiki.version,
            sync_seq: wiki.sync_seq,
            server_snapshot: this.snapshot("personal_wiki_page", wiki),
          };
        }
        const now = new Date().toISOString();
        wiki.title = "";
        wiki.category = "";
        wiki.body_md = "";
        wiki.backlinks_json = [];
        wiki.compiled_candidate_md = null;
        wiki.has_user_edits = false;
        wiki.has_pending_candidate = false;
        wiki.status = "stale";
        wiki.slug = `deleted-${wiki.id}`;
        wiki.deleted_at = now;
        wiki.delete_reason = "user_delete";
        wiki.updated_at = now;
        wiki.version += 1;
        wiki.sync_seq = this.nextSeq(userId);
        return {
          op_id: op.op_id,
          entity: op.entity,
          client_uuid: op.client_uuid,
          status: "deleted",
          server_id: wiki.id,
          server_version: wiki.version,
          sync_seq: wiki.sync_seq,
        };
      }
      if (op.entity === "study_plan") {
        const plan = this.getPlans(userId).find((p) => p.client_uuid === op.client_uuid);
        if (!plan || plan.deleted_at != null) {
          return {
            op_id: op.op_id,
            entity: op.entity,
            client_uuid: op.client_uuid,
            status: "already_deleted",
            ...(plan ? { server_id: plan.id, server_version: plan.version, sync_seq: plan.sync_seq } : {}),
          };
        }
        if ("base_version" in op && op.base_version !== plan.version) {
          return {
            op_id: op.op_id,
            entity: op.entity,
            client_uuid: op.client_uuid,
            status: "conflict_server_won",
            server_id: plan.id,
            server_version: plan.version,
            sync_seq: plan.sync_seq,
            server_snapshot: this.snapshot("study_plan", plan),
          };
        }
        const now = new Date().toISOString();
        plan.deleted_at = now;
        plan.updated_at = now;
        plan.version += 1;
        plan.sync_seq = this.nextSeq(userId);
        // Cascade unlink child tasks
        for (const t of this.getTasks(userId)) {
          if (t.plan_id === plan.id && t.deleted_at == null) {
            t.plan_id = null;
            t.version += 1;
            t.sync_seq = this.nextSeq(userId);
            t.updated_at = now;
          }
        }
        return {
          op_id: op.op_id,
          entity: op.entity,
          client_uuid: op.client_uuid,
          status: "deleted",
          server_id: plan.id,
          server_version: plan.version,
          sync_seq: plan.sync_seq,
        };
      }

      const task = this.getTasks(userId).find((t) => t.client_uuid === op.client_uuid);
      if (!task || task.deleted_at != null) {
        return {
          op_id: op.op_id,
          entity: op.entity,
          client_uuid: op.client_uuid,
          status: "already_deleted",
          ...(task ? { server_id: task.id, server_version: task.version, sync_seq: task.sync_seq } : {}),
        };
      }
      if ("base_version" in op && op.base_version !== task.version) {
        return {
          op_id: op.op_id,
          entity: op.entity,
          client_uuid: op.client_uuid,
          status: "conflict_server_won",
          server_id: task.id,
          server_version: task.version,
          sync_seq: task.sync_seq,
          server_snapshot: this.snapshot("study_task", task),
        };
      }
      const now = new Date().toISOString();
      task.deleted_at = now;
      task.updated_at = now;
      task.version += 1;
      task.sync_seq = this.nextSeq(userId);
      return {
        op_id: op.op_id,
        entity: op.entity,
        client_uuid: op.client_uuid,
        status: "deleted",
        server_id: task.id,
        server_version: task.version,
        sync_seq: task.sync_seq,
      };
    }

    // Validate payload allowlist (Rule 2)
    const allowed = new Set(ALLOWED_FIELDS[op.entity]);
    const raw = op.payload ?? {};
    for (const k of Object.keys(raw)) {
      if (!allowed.has(k)) {
        return this.rejectResult(op, "PAYLOAD_FIELD_FORBIDDEN");
      }
    }
    const p: Record<string, unknown> = { ...raw };

    // Validate payload timestamps
    for (const tsKey of ["started_at", "ended_at", "due_at"]) {
      if (tsKey in p && p[tsKey] != null && !hasTzOffset(p[tsKey])) {
        return this.rejectResult(op, "VALIDATION_ERROR");
      }
    }

    if (op.entity === "personal_wiki_page") {
      const list = this.getWikis(userId);
      const existing = list.find((r) => r.client_uuid === op.client_uuid);
      if (existing?.deleted_at != null) {
        return this.rejectResult(
          op,
          existing.delete_reason === "privacy_purge" ? "ENTITY_PURGED" : "ENTITY_DELETED",
        );
      }
      const now = new Date().toISOString();
      const title = typeof p.title === "string" ? p.title.trim() : existing?.title ?? "";
      const slug = typeof p.slug === "string" ? p.slug.trim() : existing?.slug ?? "";
      const bodyMd = typeof p.body_md === "string" ? p.body_md : existing?.body_md ?? "";
      if (!title || title.length > 160 || !slug || slug.length > 120 || bodyMd.length > 65_536) {
        return this.rejectResult(op, "VALIDATION_ERROR");
      }
      if (!existing) {
        if ("base_version" in op) return this.rejectResult(op, "ENTITY_NOT_FOUND");
        const row: ServerWikiRow = {
          entity: "personal_wiki_page",
          id: this.allocId(),
          user_id: userId,
          client_uuid: op.client_uuid,
          slug,
          title,
          category: typeof p.category === "string" ? p.category.trim() : "",
          body_md: bodyMd,
          backlinks_json: Array.isArray(p.backlinks_json)
            ? p.backlinks_json.map((x) => String(x)).slice(0, 64)
            : [],
          status: "edited",
          has_user_edits: true,
          has_pending_candidate: false,
          compiled_candidate_md: null,
          version: 1,
          sync_seq: this.nextSeq(userId),
          deleted_at: null,
          delete_reason: null,
          created_at: now,
          updated_at: now,
        };
        list.push(row);
        return {
          op_id: op.op_id,
          entity: op.entity,
          client_uuid: op.client_uuid,
          status: "created",
          server_id: row.id,
          server_version: row.version,
          sync_seq: row.sync_seq,
        };
      }
      // D7 严格 CAS：更新缺 base_version 拒 BASE_VERSION_REQUIRED；版本不等直接 conflict_server_won（禁止静默 LWW）
      if (!("base_version" in op) || op.base_version == null) {
        return this.rejectResult(op, "BASE_VERSION_REQUIRED");
      }
      if (op.base_version !== existing.version) {
        return {
          op_id: op.op_id,
          entity: op.entity,
          client_uuid: op.client_uuid,
          status: "conflict_server_won",
          server_id: existing.id,
          server_version: existing.version,
          sync_seq: existing.sync_seq,
          server_snapshot: this.snapshot("personal_wiki_page", existing),
        };
      }
      existing.slug = slug;
      existing.title = title;
      if (typeof p.category === "string") existing.category = p.category.trim();
      existing.body_md = bodyMd;
      if (Array.isArray(p.backlinks_json)) {
        existing.backlinks_json = p.backlinks_json.map((x) => String(x)).slice(0, 64);
      }
      existing.has_user_edits = true;
      existing.has_pending_candidate = false;
      existing.compiled_candidate_md = null;
      existing.status = "edited";
      existing.version += 1;
      existing.sync_seq = this.nextSeq(userId);
      existing.updated_at = now;
      return {
        op_id: op.op_id,
        entity: op.entity,
        client_uuid: op.client_uuid,
        status: "applied",
        server_id: existing.id,
        server_version: existing.version,
        sync_seq: existing.sync_seq,
      };
    }

    if (op.entity === "daily_checkin") {
      const localDate = p.local_date;
      if (typeof localDate !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(localDate) || localDate > todayStr) {
        return this.rejectResult(op, "VALIDATION_ERROR");
      }
      const list = this.getCheckins(userId);
      let row = list.find((c) => c.local_date === localDate) ?? list.find((c) => c.client_uuid === op.client_uuid);
      const seq = this.nextSeq(userId);
      if (!row) {
        row = {
          entity: "daily_checkin",
          id: this.allocId(),
          user_id: userId,
          client_uuid: op.client_uuid,
          local_date: localDate,
          note: typeof p.note === "string" ? p.note.trim() : "",
          share_note: Boolean(p.share_note),
          sync_seq: seq,
          created_at: new Date().toISOString(),
        };
        list.push(row);
        return {
          op_id: op.op_id,
          entity: op.entity,
          client_uuid: op.client_uuid,
          status: "created",
          server_id: row.id,
          server_version: null,
          sync_seq: row.sync_seq,
          server_client_uuid: row.client_uuid,
        };
      }
      if (typeof p.note === "string" && p.note.trim()) {
        row.note = p.note.trim();
      }
      row.share_note = row.share_note || Boolean(p.share_note);
      row.sync_seq = seq;
      return {
        op_id: op.op_id,
        entity: op.entity,
        client_uuid: op.client_uuid,
        status: "merged",
        server_id: row.id,
        server_version: null,
        sync_seq: row.sync_seq,
        server_client_uuid: row.client_uuid,
      };
    }

    if (op.entity === "study_plan") {
      const list = this.getPlans(userId);
      const existing = list.find((r) => r.client_uuid === op.client_uuid);
      if (existing?.deleted_at != null) return this.rejectResult(op, "ENTITY_DELETED");
      const now = new Date().toISOString();
      if (!existing) {
        if ("base_version" in op) return this.rejectResult(op, "ENTITY_NOT_FOUND");
        if (!p.title || !p.start_date || !p.end_date) return this.rejectResult(op, "VALIDATION_ERROR");
        const row: ServerPlanRow = {
          entity: "study_plan",
          id: this.allocId(),
          user_id: userId,
          client_uuid: op.client_uuid,
          title: String(p.title).trim(),
          goal: String(p.goal ?? "").trim(),
          start_date: String(p.start_date),
          end_date: String(p.end_date),
          daily_minutes: Number(p.daily_minutes ?? 60),
          status: p.status === "archived" ? "archived" : "active",
          version: 1,
          sync_seq: this.nextSeq(userId),
          deleted_at: null,
          created_at: now,
          updated_at: now,
        };
        list.push(row);
        return {
          op_id: op.op_id,
          entity: op.entity,
          client_uuid: op.client_uuid,
          status: "created",
          server_id: row.id,
          server_version: row.version,
          sync_seq: row.sync_seq,
        };
      }
      const clientMs = op.client_updated_at ? Date.parse(op.client_updated_at) : NaN;
      let status: "applied" | "applied_lww" | "conflict_server_won" = "applied";
      if (op.base_version !== existing.version) {
        if (!Number.isNaN(clientMs) && clientMs > Date.parse(existing.updated_at)) {
          status = "applied_lww";
        } else {
          return {
            op_id: op.op_id,
            entity: op.entity,
            client_uuid: op.client_uuid,
            status: "conflict_server_won",
            server_id: existing.id,
            server_version: existing.version,
            sync_seq: existing.sync_seq,
            server_snapshot: this.snapshot("study_plan", existing),
          };
        }
      }
      if (p.title !== undefined) existing.title = String(p.title).trim();
      if (p.goal !== undefined) existing.goal = String(p.goal).trim();
      if (p.start_date !== undefined) existing.start_date = String(p.start_date);
      if (p.end_date !== undefined) existing.end_date = String(p.end_date);
      if (p.daily_minutes !== undefined) existing.daily_minutes = Number(p.daily_minutes);
      if (p.status !== undefined) existing.status = p.status === "archived" ? "archived" : "active";
      existing.version += 1;
      existing.sync_seq = this.nextSeq(userId);
      existing.updated_at = now;
      return {
        op_id: op.op_id,
        entity: op.entity,
        client_uuid: op.client_uuid,
        status,
        server_id: existing.id,
        server_version: existing.version,
        sync_seq: existing.sync_seq,
      };
    }

    if (op.entity === "study_task") {
      if (p.completed_local_date && String(p.completed_local_date) > todayStr) {
        return this.rejectResult(op, "VALIDATION_ERROR");
      }
      const list = this.getTasks(userId);
      const existing = list.find((r) => r.client_uuid === op.client_uuid);
      if (existing?.deleted_at != null) return this.rejectResult(op, "ENTITY_DELETED");

      let resolvedPlanId: number | null | undefined = undefined;
      if ("plan_client_uuid" in p) {
        if (p.plan_client_uuid == null) {
          resolvedPlanId = null;
        } else {
          const plan = this.getPlans(userId).find((pl) => pl.client_uuid === String(p.plan_client_uuid));
          if (plan?.deleted_at != null) return this.rejectResult(op, "PLAN_DELETED");
          if (plan?.status === "archived") return this.rejectResult(op, "PLAN_ARCHIVED");
          resolvedPlanId = plan ? plan.id : null;
        }
      }
      if (existing?.plan_id != null) {
        const curPlan = this.getPlans(userId).find((pl) => pl.id === existing.plan_id);
        if (curPlan?.deleted_at != null) return this.rejectResult(op, "PLAN_DELETED");
        if (curPlan?.status === "archived") return this.rejectResult(op, "PLAN_ARCHIVED");
      }

      const now = new Date().toISOString();
      if (!existing) {
        if ("base_version" in op) return this.rejectResult(op, "ENTITY_NOT_FOUND");
        if (!p.title || !p.scheduled_date) return this.rejectResult(op, "VALIDATION_ERROR");
        const row: ServerTaskRow = {
          entity: "study_task",
          id: this.allocId(),
          user_id: userId,
          client_uuid: op.client_uuid,
          plan_id: resolvedPlanId ?? null,
          title: String(p.title).trim(),
          scheduled_date: String(p.scheduled_date),
          planned_start_time: toHMS(p.planned_start_time as string | null | undefined),
          estimated_minutes: Number(p.estimated_minutes ?? 25),
          priority: p.priority === "high" || p.priority === "low" ? p.priority : "normal",
          status: p.status === "done" || p.status === "archived" ? p.status : "todo",
          kind: p.kind === "deadline" ? "deadline" : "task",
          due_at: p.due_at ? String(p.due_at) : null,
          completed_at: p.status === "done" ? now : null,
          version: 1,
          sync_seq: this.nextSeq(userId),
          deleted_at: null,
          created_at: now,
          updated_at: now,
        };
        list.push(row);
        return {
          op_id: op.op_id,
          entity: op.entity,
          client_uuid: op.client_uuid,
          status: "created",
          server_id: row.id,
          server_version: row.version,
          sync_seq: row.sync_seq,
        };
      }

      const clientMs = op.client_updated_at ? Date.parse(op.client_updated_at) : NaN;
      let status: "applied" | "applied_lww" | "conflict_server_won" = "applied";
      if (op.base_version !== existing.version) {
        if (!Number.isNaN(clientMs) && clientMs > Date.parse(existing.updated_at)) {
          status = "applied_lww";
        } else {
          return {
            op_id: op.op_id,
            entity: op.entity,
            client_uuid: op.client_uuid,
            status: "conflict_server_won",
            server_id: existing.id,
            server_version: existing.version,
            sync_seq: existing.sync_seq,
            server_snapshot: this.snapshot("study_task", existing),
          };
        }
      }
      if (p.title !== undefined) existing.title = String(p.title).trim();
      if (p.scheduled_date !== undefined) existing.scheduled_date = String(p.scheduled_date);
      if ("planned_start_time" in p) {
        existing.planned_start_time = toHMS(p.planned_start_time as string | null | undefined);
      }
      if (p.estimated_minutes !== undefined) existing.estimated_minutes = Number(p.estimated_minutes);
      if (p.priority !== undefined) existing.priority = p.priority as ServerTaskRow["priority"];
      if (p.status !== undefined) {
        existing.status = p.status as ServerTaskRow["status"];
        existing.completed_at = existing.status === "done" ? (existing.completed_at ?? now) : null;
      }
      if (resolvedPlanId !== undefined) existing.plan_id = resolvedPlanId;
      existing.version += 1;
      existing.sync_seq = this.nextSeq(userId);
      existing.updated_at = now;
      return {
        op_id: op.op_id,
        entity: op.entity,
        client_uuid: op.client_uuid,
        status,
        server_id: existing.id,
        server_version: existing.version,
        sync_seq: existing.sync_seq,
      };
    }

    if (op.entity === "focus_session") {
      const nowMs = Date.now();
      const nowIso = new Date(nowMs).toISOString();
      const maxFutureMicros = (nowMs + 60_000) * 1000;

      if (p.target_minutes !== undefined) {
        if (
          typeof p.target_minutes !== "number" ||
          !Number.isInteger(p.target_minutes) ||
          p.target_minutes < 1 ||
          p.target_minutes > 180
        ) {
          return this.rejectResult(op, "VALIDATION_ERROR");
        }
      }
      if (p.started_at !== undefined) {
        if (!hasTzOffset(p.started_at) || parseIsoMicros(String(p.started_at)) > maxFutureMicros) {
          return this.rejectResult(op, "VALIDATION_ERROR");
        }
      }
      if (p.ended_at !== undefined && p.ended_at !== null) {
        if (!hasTzOffset(p.ended_at) || parseIsoMicros(String(p.ended_at)) > maxFutureMicros) {
          return this.rejectResult(op, "VALIDATION_ERROR");
        }
      }
      if (p.last_resumed_at !== undefined && p.last_resumed_at !== null) {
        if (
          !hasTzOffset(p.last_resumed_at) ||
          parseIsoMicros(String(p.last_resumed_at)) > maxFutureMicros
        ) {
          return this.rejectResult(op, "VALIDATION_ERROR");
        }
      }

      const rawInClosed: Array<{ start_at: string; end_at: string }> = [];
      let rawTrailingPlaceholder: string | null = null;
      if (p.intervals !== undefined) {
        if (!Array.isArray(p.intervals) || p.intervals.length > 64) {
          return this.rejectResult(op, "VALIDATION_ERROR");
        }
        for (const iv of p.intervals as Array<{ start_at?: unknown; end_at?: unknown }>) {
          if (!hasTzOffset(iv?.start_at) || !hasTzOffset(iv?.end_at)) {
            return this.rejectResult(op, "VALIDATION_ERROR");
          }
          const sIso = String(iv.start_at);
          const eIso = String(iv.end_at);
          const sMic = parseIsoMicros(sIso);
          const eMic = parseIsoMicros(eIso);
          if (sMic > maxFutureMicros || eMic > maxFutureMicros || eMic < sMic) {
            return this.rejectResult(op, "VALIDATION_ERROR");
          }
          if (eMic === sMic) {
            rawTrailingPlaceholder = sIso;
          } else {
            rawInClosed.push({ start_at: sIso, end_at: eIso });
          }
        }
      }

      const list = this.getFocuses(userId);
      const existing = list.find((r) => r.client_uuid === op.client_uuid);
      let resolvedTaskId: number | null | undefined = undefined;
      if ("task_client_uuid" in p) {
        if (p.task_client_uuid == null) {
          resolvedTaskId = null;
        } else {
          const task = this.getTasks(userId).find(
            (t) => t.client_uuid === String(p.task_client_uuid) && t.deleted_at == null,
          );
          resolvedTaskId = task ? task.id : null;
        }
      }

      if (!existing) {
        if ("base_version" in op) return this.rejectResult(op, "ENTITY_NOT_FOUND");
        if (!p.started_at) return this.rejectResult(op, "VALIDATION_ERROR");
      } else {
        if (!("base_version" in op) || op.base_version == null) {
          return this.rejectResult(op, "BASE_VERSION_REQUIRED");
        }
        if (op.base_version !== existing.version) {
          return {
            op_id: op.op_id,
            entity: op.entity,
            client_uuid: op.client_uuid,
            status: "conflict_server_won",
            server_id: existing.id,
            server_version: existing.version,
            sync_seq: existing.sync_seq,
            server_snapshot: this.snapshot("focus_session", existing),
          };
        }
      }

      const targetStatus =
        (p.status as ServerFocusRow["status"] | undefined) ?? existing?.status ?? "running";
      if (!["running", "paused", "completed", "cancelled"].includes(targetStatus)) {
        return this.rejectResult(op, "VALIDATION_ERROR");
      }
      const targetMinutes =
        p.target_minutes !== undefined
          ? Number(p.target_minutes)
          : (existing?.target_minutes ?? 25);
      const cap = targetMinutes * 60;
      const targetStartedAt =
        p.started_at !== undefined ? String(p.started_at) : (existing?.started_at ?? nowIso);
      const targetStartedMic = parseIsoMicros(targetStartedAt);
      const targetEndedAt =
        p.ended_at !== undefined
          ? p.ended_at
            ? String(p.ended_at)
            : null
          : (existing?.ended_at ?? null);
      if (targetEndedAt !== null && parseIsoMicros(targetEndedAt) < targetStartedMic) {
        return this.rejectResult(op, "VALIDATION_ERROR");
      }
      const targetAccumulated =
        p.accumulated_seconds !== undefined
          ? Number(p.accumulated_seconds)
          : (existing?.accumulated_seconds ?? 0);
      if (
        !Number.isInteger(targetAccumulated) ||
        targetAccumulated < 0 ||
        targetAccumulated > cap
      ) {
        return this.rejectResult(op, "VALIDATION_ERROR");
      }

      // 既有闭合区间（按 start_at, end_at 升序）
      const existingClosed = (existing?.intervals ?? [])
        .filter((iv) => parseIsoMicros(iv.end_at) > parseIsoMicros(iv.start_at))
        .sort(
          (a, b) =>
            parseIsoMicros(a.start_at) - parseIsoMicros(b.start_at) ||
            parseIsoMicros(a.end_at) - parseIsoMicros(b.end_at),
        );

      // 规则 2：通用 <1ms 原精确时间戳还原
      const matchedExistingIdx = new Set<number>();
      const normalizedInClosed = rawInClosed
        .map((iv) => {
          const sMic = parseIsoMicros(iv.start_at);
          const eMic = parseIsoMicros(iv.end_at);
          for (let i = 0; i < existingClosed.length; i += 1) {
            if (matchedExistingIdx.has(i)) continue;
            const old = existingClosed[i];
            if (
              Math.abs(sMic - parseIsoMicros(old.start_at)) < 1000 &&
              Math.abs(eMic - parseIsoMicros(old.end_at)) < 1000
            ) {
              matchedExistingIdx.add(i);
              return { start_at: old.start_at, end_at: old.end_at };
            }
          }
          return iv;
        })
        .sort(
          (a, b) =>
            parseIsoMicros(a.start_at) - parseIsoMicros(b.start_at) ||
            parseIsoMicros(a.end_at) - parseIsoMicros(b.end_at),
        );

      // 规则 3：非破坏性合并（prefix / suffix 任一非空均按时间排序保留合并）
      let mergedClosed: Array<{ start_at: string; end_at: string }>;
      if (!existing) {
        mergedClosed = normalizedInClosed;
        if (
          p.intervals === undefined &&
          (targetStatus === "completed" || targetStatus === "cancelled") &&
          targetAccumulated > 0
        ) {
          if (!targetEndedAt || parseIsoMicros(targetEndedAt) <= targetStartedMic) {
            return this.rejectResult(op, "VALIDATION_ERROR");
          }
          const spanSec = Math.floor(
            (parseIsoMicros(targetEndedAt) - targetStartedMic) / 1_000_000,
          );
          if (targetAccumulated > Math.min(cap, spanSec)) {
            return this.rejectResult(op, "VALIDATION_ERROR");
          }
          mergedClosed = [
            {
              start_at: targetStartedAt,
              end_at: new Date(Date.parse(targetStartedAt) + targetAccumulated * 1000).toISOString(),
            },
          ];
        }
      } else if (p.intervals === undefined || normalizedInClosed.length === 0) {
        mergedClosed = [...existingClosed];
        if (
          mergedClosed.length === 0 &&
          p.intervals === undefined &&
          (targetStatus === "completed" || targetStatus === "cancelled") &&
          targetAccumulated > 0 &&
          targetEndedAt &&
          parseIsoMicros(targetEndedAt) > targetStartedMic
        ) {
          mergedClosed = [
            {
              start_at: targetStartedAt,
              end_at: new Date(Date.parse(targetStartedAt) + targetAccumulated * 1000).toISOString(),
            },
          ];
        }
      } else {
        const minInStart = parseIsoMicros(normalizedInClosed[0].start_at);
        const maxInEnd = parseIsoMicros(normalizedInClosed[normalizedInClosed.length - 1].end_at);
        const preservedPrefix = existingClosed.filter(
          (old) => parseIsoMicros(old.end_at) <= minInStart,
        );
        const preservedSuffix = existingClosed.filter(
          (old) => parseIsoMicros(old.start_at) >= maxInEnd,
        );
        if (
          existingClosed.length > 0 &&
          preservedPrefix.length === 0 &&
          preservedSuffix.length === 0 &&
          (minInStart > parseIsoMicros(existingClosed[0].start_at) ||
            maxInEnd < parseIsoMicros(existingClosed[existingClosed.length - 1].end_at))
        ) {
          return this.rejectResult(op, "VALIDATION_ERROR");
        }
        mergedClosed = [...preservedPrefix, ...normalizedInClosed, ...preservedSuffix].sort(
          (a, b) =>
            parseIsoMicros(a.start_at) - parseIsoMicros(b.start_at) ||
            parseIsoMicros(a.end_at) - parseIsoMicros(b.end_at),
        );
      }

      // 规则 5：op 内区间不得重叠
      for (let i = 1; i < mergedClosed.length; i += 1) {
        if (parseIsoMicros(mergedClosed[i - 1].end_at) > parseIsoMicros(mergedClosed[i].start_at)) {
          return this.rejectResult(op, "VALIDATION_ERROR");
        }
      }

      // 规则 5：跨会话区间重叠拦截
      for (const other of list) {
        if (existing && other.id === existing.id) continue;
        for (const oiv of other.intervals) {
          const oStart = parseIsoMicros(oiv.start_at);
          const oEnd = parseIsoMicros(oiv.end_at);
          if (oEnd <= oStart) continue;
          for (const niv of mergedClosed) {
            const nStart = parseIsoMicros(niv.start_at);
            const nEnd = parseIsoMicros(niv.end_at);
            if (nStart < oEnd && oStart < nEnd) {
              return this.rejectResult(op, "FOCUS_INTERVAL_OVERLAP");
            }
          }
        }
      }

      // 规则 2 & 规则 4：floor_sum 严格校验 + 历史 stale 双冻结窄豁免（与后端 existing.target_minutes * 60 一致）
      const floorSum = mergedClosed.reduce((s, iv) => s + floorIntervalMicrosSec(iv), 0);
      const existingFloorSum = existingClosed.reduce((s, iv) => s + floorIntervalMicrosSec(iv), 0);
      const isClosedEqualToExisting =
        mergedClosed.length === existingClosed.length &&
        mergedClosed.every(
          (iv, idx) =>
            parseIsoMicros(iv.start_at) === parseIsoMicros(existingClosed[idx].start_at) &&
            parseIsoMicros(iv.end_at) === parseIsoMicros(existingClosed[idx].end_at),
        );
      const historicalStale =
        Boolean(existing) && existingFloorSum > existing!.target_minutes * 60;
      const unchangedStale =
        historicalStale &&
        isClosedEqualToExisting &&
        targetAccumulated === existing!.accumulated_seconds;

      if (historicalStale && !unchangedStale) {
        return this.rejectResult(op, "VALIDATION_ERROR");
      }

      if (!unchangedStale) {
        if (floorSum > cap || targetAccumulated !== floorSum) {
          return this.rejectResult(op, "VALIDATION_ERROR");
        }
      }

      // 规则 1：开放段起点协议与尾部占位持久化
      let persistedLastResumedAt: string | null = null;
      let persistedIntervals: Array<{ start_at: string; end_at: string }> = [...mergedClosed];

      if (targetStatus === "running") {
        let activeStart: string | null = null;
        if (typeof p.last_resumed_at === "string" && p.last_resumed_at.trim() !== "") {
          activeStart = p.last_resumed_at;
        } else if (rawTrailingPlaceholder !== null) {
          activeStart = rawTrailingPlaceholder;
        } else if (!existing) {
          activeStart = targetStartedAt;
        } else if (existing.status === "running") {
          activeStart = existing.last_resumed_at ?? existing.started_at;
        } else {
          // paused -> running 缺起点必须 rejected
          return this.rejectResult(op, "VALIDATION_ERROR");
        }

        const activeMic = parseIsoMicros(activeStart);
        if (activeMic > maxFutureMicros || activeMic < targetStartedMic) {
          return this.rejectResult(op, "VALIDATION_ERROR");
        }
        if (mergedClosed.length > 0) {
          const maxClosedEnd = Math.max(...mergedClosed.map((iv) => parseIsoMicros(iv.end_at)));
          if (activeMic < maxClosedEnd) {
            return this.rejectResult(op, "VALIDATION_ERROR");
          }
        }
        persistedLastResumedAt = activeStart;
        persistedIntervals = [...mergedClosed, { start_at: activeStart, end_at: activeStart }];
      } else {
        if (p.last_resumed_at !== undefined && p.last_resumed_at !== null) {
          return this.rejectResult(op, "VALIDATION_ERROR");
        }
        persistedLastResumedAt = null;
        persistedIntervals = [...mergedClosed];
      }

      if (!existing) {
        const row: ServerFocusRow = {
          entity: "focus_session",
          id: this.allocId(),
          user_id: userId,
          client_uuid: op.client_uuid,
          task_id: resolvedTaskId ?? null,
          status: targetStatus,
          target_minutes: targetMinutes,
          started_at: targetStartedAt,
          ended_at: targetEndedAt,
          last_resumed_at: persistedLastResumedAt,
          accumulated_seconds: targetAccumulated,
          intervals: persistedIntervals,
          version: 1,
          sync_seq: this.nextSeq(userId),
          created_at: nowIso,
        };
        list.push(row);
        return {
          op_id: op.op_id,
          entity: op.entity,
          client_uuid: op.client_uuid,
          status: "created",
          server_id: row.id,
          server_version: row.version,
          sync_seq: row.sync_seq,
        };
      }

      existing.status = targetStatus;
      existing.target_minutes = targetMinutes;
      existing.started_at = targetStartedAt;
      existing.ended_at = targetEndedAt;
      existing.last_resumed_at = persistedLastResumedAt;
      existing.accumulated_seconds = targetAccumulated;
      existing.intervals = persistedIntervals;
      if (resolvedTaskId !== undefined) existing.task_id = resolvedTaskId;
      existing.version += 1;
      existing.sync_seq = this.nextSeq(userId);
      return {
        op_id: op.op_id,
        entity: op.entity,
        client_uuid: op.client_uuid,
        status: "applied",
        server_id: existing.id,
        server_version: existing.version,
        sync_seq: existing.sync_seq,
      };
    }

    // user_preference
    const pref = this.ensurePref(userId);
    const clientMs = op.client_updated_at ? Date.parse(op.client_updated_at) : NaN;
    let status: "created" | "applied" | "applied_lww" = pref.sync_seq === 0 ? "created" : "applied";
    if (pref.sync_seq > 0 && op.base_version !== pref.version) {
      if (!Number.isNaN(clientMs) && clientMs > Date.parse(pref.updated_at)) {
        status = "applied_lww";
      } else {
        return {
          op_id: op.op_id,
          entity: op.entity,
          client_uuid: op.client_uuid,
          status: "conflict_server_won",
          server_id: pref.id,
          server_version: pref.version,
          sync_seq: pref.sync_seq,
          server_snapshot: this.snapshot("user_preference", pref),
        };
      }
    }
    for (const k of PREFERENCE_FIELDS) {
      if (k in p) pref.values[k] = p[k];
    }
    pref.version += 1;
    pref.sync_seq = this.nextSeq(userId);
    pref.updated_at = new Date().toISOString();
    return {
      op_id: op.op_id,
      entity: op.entity,
      client_uuid: op.client_uuid,
      status,
      server_id: pref.id,
      server_version: pref.version,
      sync_seq: pref.sync_seq,
    };
  }

  public processPull(
    userId: number,
    cursor = -1,
    cursorEntity: SyncEntity | null = null,
    cursorId: number | null = null,
    limit = 200,
  ): { status: number; body: unknown } {
    if (cursor < -1) {
      return { status: 422, body: { code: "VALIDATION_ERROR", message: "Invalid cursor" } };
    }
    if ((cursorEntity == null) !== (cursorId == null)) {
      return { status: 422, body: { code: "INCOMPLETE_CURSOR", message: "Incomplete cursor" } };
    }

    const combined: Array<{
      seq: number;
      entity: SyncEntity;
      id: number;
      row: ServerPlanRow | ServerTaskRow | ServerFocusRow | ServerCheckinRow | ServerPrefRow | ServerWikiRow;
    }> = [];
    for (const r of this.getPlans(userId)) combined.push({ seq: r.sync_seq, entity: "study_plan", id: r.id, row: r });
    for (const r of this.getTasks(userId)) combined.push({ seq: r.sync_seq, entity: "study_task", id: r.id, row: r });
    for (const r of this.getFocuses(userId)) combined.push({ seq: r.sync_seq, entity: "focus_session", id: r.id, row: r });
    for (const r of this.getCheckins(userId)) combined.push({ seq: r.sync_seq, entity: "daily_checkin", id: r.id, row: r });
    for (const r of this.getWikis(userId)) combined.push({ seq: r.sync_seq, entity: "personal_wiki_page", id: r.id, row: r });
    const pref = this.prefs.get(userId);
    if (pref && pref.sync_seq > 0) {
      combined.push({ seq: pref.sync_seq, entity: "user_preference", id: pref.id, row: pref });
    }

    combined.sort(
      (a, b) => a.seq - b.seq || a.entity.localeCompare(b.entity) || a.id - b.id,
    );

    const filtered = combined.filter((entry) => {
      if (entry.seq > cursor) return true;
      if (entry.seq < cursor || cursorEntity == null || cursorId == null) return false;
      const cmp = entry.entity.localeCompare(cursorEntity);
      if (cmp > 0) return true;
      if (cmp < 0) return false;
      return entry.id > cursorId;
    });

    const pageRows = filtered.slice(0, limit);
    const items = pageRows.map((entry) => this.snapshot(entry.entity, entry.row));
    const hasMore = filtered.length > limit;
    const response: SyncPullResponse = {
      items,
      next_cursor: items.length > 0 ? items[items.length - 1].sync_seq : cursor,
      has_more: hasMore,
      ...(items.length > 0
        ? {
            next_entity: items[items.length - 1].entity,
            next_id: items[items.length - 1].server_id,
          }
        : {}),
    };
    this.trace.push({
      type: "pull",
      at: new Date().toISOString(),
      detail: `cursor=${cursor} count=${items.length} has_more=${hasMore}`,
    });
    return { status: 200, body: response };
  }

  private async handleFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
    const rawUrl = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const method = (init?.method || "GET").toUpperCase();
    const parsedBody =
      typeof init?.body === "string" ? JSON.parse(init.body) : init?.body;
    this.calls.push({ method, url: rawUrl, body: parsedBody });

    const uid = this.activeUserId;
    const targetKind = rawUrl.includes("/sync/push")
      ? "push"
      : rawUrl.includes("/sync/pull")
        ? "pull"
        : "other";

    const errIdx = this.nextErrorQueue.findIndex(
      (e) => e.target === "any" || e.target === targetKind,
    );
    if (errIdx >= 0) {
      const injected = this.nextErrorQueue.splice(errIdx, 1)[0];
      if (!injected.dropAfterCommit) {
        return this.jsonResponse(
          injected.status,
          injected.body ?? { code: `HTTP_${injected.status}`, message: "injected failure" },
          injected.headers,
        );
      }
    }

    if (rawUrl.endsWith("/api/v1/system/bootstrap")) {
      return this.jsonResponse(200, {
        auth_mode: "local",
        workspace_id: "ws-mock-sync",
        generation: 1,
        owner_id: uid,
        is_demo: false,
        profile: {
          display_name: `Student ${uid}`,
          department: "计算机学院",
          grade: "2023",
          major: "",
          graduation_year: null,
          school_id: 3442,
          school_name: "重庆文理学院",
        },
        capabilities: {
          study: true,
          govern: true,
          sync: true,
          demo_reset: false,
          desktop_gateway: false,
        },
        generation_model: { provider: "mock", model: "mock-extractive-v1" },
        embedding_model: { provider: "hash", model: "mock-hash-bigram-v1", dimension: 256 },
        csrf_token: this.refreshedCsrf,
        expires_at: "2026-12-16T04:00:00Z",
      });
    }

    if (rawUrl.endsWith("/api/v1/sync/push") && method === "POST") {
      const out = this.processPush(uid, parsedBody);
      if (this.dropNextPushResponseAfterCommit) {
        this.dropNextPushResponseAfterCommit = false;
        this.trace.push({
          type: "response_dropped",
          at: new Date().toISOString(),
          detail: "HTTP response lost after server commit",
        });
        throw new TypeError("Failed to fetch (simulated HTTP response lost after commit)");
      }
      return this.jsonResponse(out.status, out.body);
    }

    if (rawUrl.includes("/api/v1/sync/pull") && method === "GET") {
      const u = new URL(rawUrl, "http://localhost");
      const cursor = Number(u.searchParams.get("cursor") ?? "-1");
      const cursorEntity = (u.searchParams.get("cursor_entity") as SyncEntity | null) ?? null;
      const cursorIdParam = u.searchParams.get("cursor_id");
      const cursorId = cursorIdParam != null ? Number(cursorIdParam) : null;
      const limit = Number(u.searchParams.get("limit") ?? "200");
      const out = this.processPull(uid, cursor, cursorEntity, cursorId, limit);
      return this.jsonResponse(out.status, out.body);
    }

    if (rawUrl.includes("/api/v1/today")) {
      const today = new Date().toISOString().slice(0, 10);
      const userTasks = this.getTasks(uid).filter((t) => !t.deleted_at);
      return this.jsonResponse(200, {
        date: today,
        weekday: "周二",
        tasks: userTasks
          .filter((t) => t.scheduled_date === today && t.status !== "archived")
          .map((t) => ({ ...t, plan_title: null, is_overdue: false })),
        unplanned: [],
        plans: this.getPlans(uid)
          .filter((p) => !p.deleted_at)
          .map((p) => ({ ...p, task_total: 0, task_done: 0 })),
        focus: null,
        checkin: this.getCheckins(uid).find((c) => c.local_date === today) ?? null,
        summary: {
          start: today,
          end: today,
          days: [{ date: today, focus_seconds: 0, tasks_done: 0, checked_in: false }],
          totals: {
            focus_seconds: 0,
            tasks_done: 0,
            full_pomodoros: 0,
            checkin_days: 0,
            todo_tasks: userTasks.length,
            active_plans: this.getPlans(uid).filter((p) => !p.deleted_at).length,
          },
          streak: 0,
        },
      });
    }

    if (rawUrl.includes("/api/v1/plans")) {
      return this.jsonResponse(200, {
        items: this.getPlans(uid)
          .filter((p) => !p.deleted_at)
          .map((p) => ({ ...p, task_total: 0, task_done: 0 })),
      });
    }

    if (rawUrl.includes("/api/v1/tasks")) {
      return this.jsonResponse(200, {
        items: this.getTasks(uid)
          .filter((t) => !t.deleted_at)
          .map((t) => ({ ...t, plan_title: null, is_overdue: false })),
      });
    }

    if (rawUrl.includes("/api/v1/study/summary")) {
      const today = new Date().toISOString().slice(0, 10);
      return this.jsonResponse(200, {
        start: today,
        end: today,
        days: [{ date: today, focus_seconds: 0, tasks_done: 0, checked_in: false }],
        totals: {
          focus_seconds: 0,
          tasks_done: 0,
          full_pomodoros: 0,
          checkin_days: 0,
          todo_tasks: 0,
          active_plans: 0,
        },
        streak: 0,
      });
    }

    if (rawUrl.includes("/api/v1/focus/sessions/current")) {
      const active = this.getFocuses(uid)
        .filter((f) => f.status === "running" || f.status === "paused")
        .sort((a, b) => b.started_at.localeCompare(a.started_at))[0];
      if (!active) {
        return this.jsonResponse(200, { session: null });
      }
      const nowMs = Date.now();
      const nowIso = new Date(nowMs).toISOString();
      const cap = active.target_minutes * 60;
      let liveDelta = 0;
      if (active.status === "running" && active.last_resumed_at) {
        const resMs = Date.parse(active.last_resumed_at);
        if (!Number.isNaN(resMs) && nowMs > resMs) {
          liveDelta = Math.floor((nowMs - resMs) / 1000);
        }
      }
      const acc = Math.min(cap, active.accumulated_seconds + liveDelta);
      const rem = Math.max(0, cap - acc);
      const task = active.task_id
        ? this.getTasks(uid).find((t) => t.id === active.task_id && !t.deleted_at)
        : null;
      return this.jsonResponse(200, {
        session: {
          id: active.id,
          client_uuid: active.client_uuid,
          status: active.status,
          target_minutes: active.target_minutes,
          accumulated_seconds: acc,
          remaining_seconds: rem,
          progress: Math.min(1, Number((acc / Math.max(1, cap)).toFixed(4))),
          server_now: nowIso,
          started_at: active.started_at,
          ended_at: active.ended_at,
          last_resumed_at: active.last_resumed_at,
          version: active.version,
          task: task ? { id: task.id, title: task.title } : null,
        },
      });
    }

    if (rawUrl.includes("/api/v1/library?")) {
      const u = new URL(rawUrl, "http://localhost");
      const scope = u.searchParams.get("scope") || "campus";
      return this.jsonResponse(200, {
        items: this.libraryCatalog.get(scope) ?? [],
      });
    }

    const readerMatch = rawUrl.match(/\/api\/v1\/library\/(\d+)/);
    if (readerMatch) {
      const doc = this.readerDocs.get(Number(readerMatch[1]));
      if (!doc) return this.jsonResponse(404, { code: "NOT_FOUND", message: "未找到文档" });
      return this.jsonResponse(200, doc);
    }

    return this.jsonResponse(200, {});
  }
}
