import type {
  Checkin,
  FocusSession,
  PersonalWikiPage,
  Plan,
  Summary,
  Task,
  TodayResponse,
  UserPreferences,
  WikiPageStatus,
} from "../api/types";
import { invalidateBm25Cache } from "./bm25";
import {
  allocateLocalIdInTx,
  assertWriteGate,
  getMetaValue,
  getRuntimeAuthEpoch,
  type CampusLocalDB,
} from "./db";
import { enqueueOpInTx, toUtcIso } from "./outbox";
import type {
  LocalDailyCheckin,
  LocalFocusInterval,
  LocalFocusSession,
  LocalPersonalWikiPage,
  LocalStudyPlan,
  LocalStudyTask,
  LocalUserPreference,
  OfflinePdfBlob,
} from "./types";
import { uuidv7 } from "./uuidv7";
import {
  addBizDays,
  bizWeekdayLabel,
  deadlineWindowUtcBounds,
  toBizDateISO,
} from "../utils/timeline";

export function localDateISO(d: Date = new Date()): string {
  return toBizDateISO(d);
}

export function weekdayLabel(isoDate: string): string {
  return bizWeekdayLabel(isoDate);
}

export function normalizeFocusTargetMinutes(raw: unknown, fallback = 25): number {
  if (typeof raw === "number" && Number.isInteger(raw) && raw >= 1 && raw <= 180) {
    return raw;
  }
  return fallback;
}

export function computeFocusStaleLimitSeconds(targetMinutes: number): number {
  const safeTarget = normalizeFocusTargetMinutes(targetMinutes, 25);
  return Math.max(3600, safeTarget * 60);
}

export function computeFocusMetrics(
  row: LocalFocusSession,
  nowMs: number = Date.now(),
): { accumulated_seconds: number; remaining_seconds: number; progress: number } {
  const totalSec = Math.max(60, normalizeFocusTargetMinutes(row.target_minutes, 25) * 60);
  let activeDelta = 0;
  if (row.status === "running" && row.last_resumed_at) {
    const resumedMs = Date.parse(toUtcIso(row.last_resumed_at));
    if (!Number.isNaN(resumedMs) && nowMs > resumedMs) {
      const staleLimitSec = computeFocusStaleLimitSeconds(row.target_minutes);
      activeDelta = Math.min(staleLimitSec, Math.floor((nowMs - resumedMs) / 1000));
    }
  }
  const accumulated_seconds = Math.min(
    totalSec,
    Math.max(0, row.accumulated_seconds + activeDelta),
  );
  const remaining_seconds = Math.max(0, totalSec - accumulated_seconds);
  const progress = Math.min(1, Number((accumulated_seconds / totalSec).toFixed(4)));
  return { accumulated_seconds, remaining_seconds, progress };
}

export type PlanViewModel = Plan & {
  client_uuid?: string;
  server_id?: number | null;
  local_pending?: number;
};

export type TaskViewModel = Task & {
  client_uuid?: string;
  server_id?: number | null;
  plan_client_uuid?: string | null;
  kind?: "task" | "deadline";
  due_at?: string | null;
  local_pending?: number;
};

export type FocusViewModel = FocusSession & {
  client_uuid?: string;
  server_id?: number | null;
  task_client_uuid?: string | null;
  local_pending?: number;
};

export type CheckinViewModel = Checkin & {
  client_uuid?: string;
  local_pending?: number;
};

function toPlanViewModel(
  row: LocalStudyPlan,
  taskTotal = 0,
  taskDone = 0,
): PlanViewModel {
  return {
    id: row.server_id ?? row.local_id,
    title: row.title,
    goal: row.goal,
    start_date: row.start_date,
    end_date: row.end_date,
    daily_minutes: row.daily_minutes,
    status: row.status,
    version: row.version ?? 0,
    task_total: taskTotal,
    task_done: taskDone,
    client_uuid: row.client_uuid,
    server_id: row.server_id,
    local_pending: row.local_pending,
  };
}

function toTaskViewModel(
  row: LocalStudyTask,
  planByUuid: Map<string, LocalStudyPlan>,
  planByServerId: Map<number, LocalStudyPlan>,
  todayStr: string = localDateISO(),
): TaskViewModel {
  const linkedPlan =
    (row.plan_client_uuid ? planByUuid.get(row.plan_client_uuid) : undefined) ??
    (row.plan_server_id != null ? planByServerId.get(row.plan_server_id) : undefined);
  const validPlan = linkedPlan && !linkedPlan.deleted_at ? linkedPlan : undefined;
  const planId =
    validPlan ? (validPlan.server_id ?? validPlan.local_id) : row.plan_server_id;
  const isOverdue =
    row.status === "todo" &&
    (row.scheduled_date < todayStr ||
      Boolean(row.due_at && Date.parse(row.due_at) < Date.now()));
  return {
    id: row.server_id ?? row.local_id,
    plan_id: planId ?? null,
    plan_title: validPlan?.title ?? null,
    title: row.title,
    scheduled_date: row.scheduled_date,
    planned_start_time: row.planned_start_time,
    estimated_minutes: row.estimated_minutes,
    priority: row.priority,
    status: row.status,
    version: row.version ?? 0,
    completed_at: row.completed_at,
    is_overdue: isOverdue,
    client_uuid: row.client_uuid,
    server_id: row.server_id,
    plan_client_uuid: row.plan_client_uuid,
    kind: row.kind,
    due_at: row.due_at,
    local_pending: row.local_pending,
  };
}

function toFocusViewModel(
  row: LocalFocusSession,
  taskMap: Map<string, LocalStudyTask>,
  taskByServerId: Map<number, LocalStudyTask>,
): FocusViewModel {
  const nowMs = Date.now();
  const metrics = computeFocusMetrics(row, nowMs);
  const linkedTask =
    (row.task_client_uuid ? taskMap.get(row.task_client_uuid) : undefined) ??
    (row.task_server_id != null ? taskByServerId.get(row.task_server_id) : undefined);
  const taskId = linkedTask ? (linkedTask.server_id ?? linkedTask.local_id) : row.task_server_id;
  const taskTitle = linkedTask?.title ?? row.task_title;
  return {
    id: row.server_id ?? row.local_id,
    status: row.status,
    target_minutes: row.target_minutes,
    accumulated_seconds: metrics.accumulated_seconds,
    remaining_seconds: metrics.remaining_seconds,
    progress: metrics.progress,
    server_now: new Date(nowMs).toISOString(),
    started_at: row.started_at,
    ended_at: row.ended_at,
    version: row.version ?? 0,
    task:
      taskId != null && taskTitle
        ? { id: taskId, title: taskTitle }
        : null,
    client_uuid: row.client_uuid,
    last_resumed_at: row.last_resumed_at,
    server_id: row.server_id,
    task_client_uuid: row.task_client_uuid,
    local_pending: row.local_pending,
  };
}

function toCheckinViewModel(row: LocalDailyCheckin, syntheticId = -1): CheckinViewModel {
  return {
    id: row.server_id ?? syntheticId,
    local_date: row.local_date,
    note: row.note,
    share_note: row.share_note,
    created_at: row.created_at,
    client_uuid: row.client_uuid,
    local_pending: row.local_pending,
  };
}

export async function resolvePlanByParam(
  db: CampusLocalDB,
  idParam: string | number,
  options: { includeDeleted?: boolean } = {},
): Promise<LocalStudyPlan | null> {
  const filterMatch = (p: LocalStudyPlan | undefined | null): LocalStudyPlan | null => {
    if (!p) return null;
    if (!options.includeDeleted && p.deleted_at) return null;
    return p;
  };

  if (typeof idParam === "string") {
    if (idParam.startsWith("local:")) {
      return filterMatch(await db.study_plans.get(idParam.slice(6)));
    }
    const directUuid = await db.study_plans.get(idParam);
    if (directUuid) return filterMatch(directUuid);
  }

  const num = Number(idParam);
  if (!Number.isFinite(num)) return null;

  if (num > 0) {
    const byServer = await db.study_plans.where("server_id").equals(num).first();
    if (byServer) return filterMatch(byServer);
  }
  const all = await db.study_plans.toArray();
  const byLocalId = all.find((p) => p.local_id === num);
  return filterMatch(byLocalId);
}

export async function resolveTaskById(
  db: CampusLocalDB,
  idOrUuid: string | number,
  options: { includeDeleted?: boolean } = {},
): Promise<LocalStudyTask | null> {
  const filterMatch = (t: LocalStudyTask | undefined | null): LocalStudyTask | null => {
    if (!t) return null;
    if (!options.includeDeleted && t.deleted_at) return null;
    return t;
  };

  if (typeof idOrUuid === "string") {
    const clean = idOrUuid.startsWith("local:") ? idOrUuid.slice(6) : idOrUuid;
    const direct = await db.study_tasks.get(clean);
    if (direct) return filterMatch(direct);
  }

  const num = Number(idOrUuid);
  if (!Number.isFinite(num)) return null;
  if (num > 0) {
    const byServer = await db.study_tasks.where("server_id").equals(num).first();
    if (byServer) return filterMatch(byServer);
  }
  const all = await db.study_tasks.toArray();
  return filterMatch(all.find((t) => t.local_id === num));
}

export async function resolveFocusById(
  db: CampusLocalDB,
  idOrUuid: string | number,
): Promise<LocalFocusSession | null> {
  if (typeof idOrUuid === "string") {
    const clean = idOrUuid.startsWith("local:") ? idOrUuid.slice(6) : idOrUuid;
    const direct = await db.focus_sessions.get(clean);
    if (direct) return direct;
  }
  const num = Number(idOrUuid);
  if (!Number.isFinite(num)) return null;
  if (num > 0) {
    const byServer = await db.focus_sessions.where("server_id").equals(num).first();
    if (byServer) return byServer;
  }
  const all = await db.focus_sessions.toArray();
  return all.find((s) => s.local_id === num) ?? null;
}

export async function createPlanLocal(
  db: CampusLocalDB,
  input: {
    title: string;
    goal?: string;
    start_date?: string;
    end_date?: string;
    daily_minutes?: number;
    tasks?: Array<{
      title: string;
      scheduled_date?: string;
      estimated_minutes?: number;
      priority?: "low" | "normal" | "high";
    }>;
  },
): Promise<{ plan: PlanViewModel; tasks: TaskViewModel[] }> {
  const today = localDateISO();
  const startDate = input.start_date || today;
  const endDate = input.end_date || startDate;
  const dailyMinutes =
    typeof input.daily_minutes === "number" ? input.daily_minutes : 60;
  const nowIso = new Date().toISOString();
  const planUuid = uuidv7();

  return db.transaction(
    "rw",
    [db.study_plans, db.study_tasks, db.sync_outbox, db.sync_meta],
    async () => {
      const localId = await allocateLocalIdInTx(db);
      const planRow: LocalStudyPlan = {
        client_uuid: planUuid,
        server_id: null,
        local_id: localId,
        title: input.title.trim(),
        goal: input.goal ?? "",
        start_date: startDate,
        end_date: endDate,
        daily_minutes: dailyMinutes,
        status: "active",
        version: null,
        sync_seq: 0,
        deleted_at: null,
        created_at: nowIso,
        updated_at: nowIso,
        local_pending: 1,
      };
      await db.study_plans.put(planRow);
      await enqueueOpInTx(db, {
        entity: "study_plan",
        client_uuid: planUuid,
        action: "upsert",
        client_updated_at: nowIso,
        entity_title: planRow.title,
        is_synced_entity: false,
        payload: {
          title: planRow.title,
          goal: planRow.goal,
          start_date: planRow.start_date,
          end_date: planRow.end_date,
          daily_minutes: planRow.daily_minutes,
          status: planRow.status,
        },
      });

      const createdTasks: LocalStudyTask[] = [];
      for (const item of input.tasks ?? []) {
        const taskUuid = uuidv7();
        const taskLocalId = await allocateLocalIdInTx(db);
        const taskRow: LocalStudyTask = {
          client_uuid: taskUuid,
          server_id: null,
          local_id: taskLocalId,
          plan_client_uuid: planUuid,
          plan_server_id: null,
          title: item.title.trim(),
          scheduled_date: item.scheduled_date || startDate,
          planned_start_time: null,
          estimated_minutes: item.estimated_minutes ?? 25,
          priority: item.priority ?? "normal",
          status: "todo",
          kind: "task",
          due_at: null,
          completed_at: null,
          version: null,
          sync_seq: 0,
          deleted_at: null,
          created_at: nowIso,
          updated_at: nowIso,
          local_pending: 1,
        };
        await db.study_tasks.put(taskRow);
        await enqueueOpInTx(db, {
          entity: "study_task",
          client_uuid: taskUuid,
          action: "upsert",
          client_updated_at: nowIso,
          entity_title: taskRow.title,
          is_synced_entity: false,
          payload: {
            title: taskRow.title,
            scheduled_date: taskRow.scheduled_date,
            estimated_minutes: taskRow.estimated_minutes,
            priority: taskRow.priority,
            status: taskRow.status,
            kind: taskRow.kind,
            plan_client_uuid: planUuid,
          },
        });
        createdTasks.push(taskRow);
      }

      const planByUuid = new Map([[planRow.client_uuid, planRow]]);
      const planByServerId = new Map<number, LocalStudyPlan>();
      return {
        plan: toPlanViewModel(planRow, createdTasks.length, 0),
        tasks: createdTasks.map((t) => toTaskViewModel(t, planByUuid, planByServerId, today)),
      };
    },
  );
}

export async function updatePlanLocal(
  db: CampusLocalDB,
  idParam: string | number,
  patch: Partial<
    Pick<
      LocalStudyPlan,
      "title" | "goal" | "start_date" | "end_date" | "daily_minutes" | "status"
    >
  >,
): Promise<PlanViewModel> {
  const nowIso = new Date().toISOString();
  return db.transaction(
    "rw",
    [db.study_plans, db.study_tasks, db.sync_outbox, db.sync_meta],
    async () => {
      const existing = await resolvePlanByParam(db, idParam);
      if (!existing) {
        throw new Error("学习计划不存在或已删除");
      }
      const next: LocalStudyPlan = {
        ...existing,
        ...(patch.title !== undefined ? { title: patch.title.trim() } : {}),
        ...(patch.goal !== undefined ? { goal: patch.goal } : {}),
        ...(patch.start_date !== undefined ? { start_date: patch.start_date } : {}),
        ...(patch.end_date !== undefined ? { end_date: patch.end_date } : {}),
        ...(patch.daily_minutes !== undefined
          ? { daily_minutes: patch.daily_minutes }
          : {}),
        ...(patch.status !== undefined ? { status: patch.status } : {}),
        updated_at: nowIso,
        local_pending: 1,
      };
      await db.study_plans.put(next);
      const wirePatch: Record<string, unknown> = {};
      if (patch.title !== undefined) wirePatch.title = next.title;
      if (patch.goal !== undefined) wirePatch.goal = next.goal;
      if (patch.start_date !== undefined) wirePatch.start_date = next.start_date;
      if (patch.end_date !== undefined) wirePatch.end_date = next.end_date;
      if (patch.daily_minutes !== undefined)
        wirePatch.daily_minutes = next.daily_minutes;
      if (patch.status !== undefined) wirePatch.status = next.status;

      await enqueueOpInTx(db, {
        entity: "study_plan",
        client_uuid: existing.client_uuid,
        action: "upsert",
        base_version: existing.version ?? undefined,
        client_updated_at: nowIso,
        entity_title: next.title,
        is_synced_entity: existing.server_id != null,
        payload: wirePatch,
      });

      const tasks = await db.study_tasks
        .where("plan_client_uuid")
        .equals(existing.client_uuid)
        .toArray();
      const activeTasks = tasks.filter((t) => !t.deleted_at);
      return toPlanViewModel(
        next,
        activeTasks.length,
        activeTasks.filter((t) => t.status === "done").length,
      );
    },
  );
}

export async function deletePlanLocal(
  db: CampusLocalDB,
  idParam: string | number,
): Promise<{ plan_id: number; deleted: true; unbound_tasks: number }> {
  const nowIso = new Date().toISOString();
  return db.transaction(
    "rw",
    [db.study_plans, db.study_tasks, db.sync_outbox, db.sync_meta],
    async () => {
      const existing = await resolvePlanByParam(db, idParam);
      if (!existing) {
        return { plan_id: Number(idParam) || 0, deleted: true, unbound_tasks: 0 };
      }

      const planOutbox = await db.sync_outbox
        .where("client_uuid")
        .equals(existing.client_uuid)
        .toArray();
      const hasAttempted = planOutbox.some(
        (o) => o.entity === "study_plan" && o.attempt_count > 0,
      );
      const isSynced = existing.server_id != null || hasAttempted;

      const allChildTasks = await db.study_tasks.toArray();
      const childTasks = allChildTasks.filter(
        (t) =>
          t.plan_client_uuid === existing.client_uuid ||
          (existing.server_id != null && t.plan_server_id === existing.server_id),
      );

      let unbound = 0;
      if (!isSynced) {
        await db.study_plans.delete(existing.client_uuid);
        await enqueueOpInTx(db, {
          entity: "study_plan",
          client_uuid: existing.client_uuid,
          action: "delete",
          client_updated_at: nowIso,
          entity_title: existing.title,
          is_synced_entity: false,
          payload: {},
        });
        for (const t of childTasks) {
          if (t.server_id != null) {
            await db.study_tasks.update(t.client_uuid, {
              plan_client_uuid: null,
              plan_server_id: null,
            });
            unbound += 1;
          }
        }
      } else {
        await db.study_plans.update(existing.client_uuid, {
          deleted_at: nowIso,
          updated_at: nowIso,
          local_pending: 1,
        });
        const pendingTaskOps = await db.sync_outbox
          .where("entity")
          .equals("study_task")
          .toArray();
        const pendingUpsertTaskUuids = new Set(
          pendingTaskOps
            .filter(
              (o) =>
                (o.status === "pending" || o.status === "reconciling") &&
                o.action === "upsert",
            )
            .map((o) => o.client_uuid),
        );
        for (const t of childTasks) {
          if (!pendingUpsertTaskUuids.has(t.client_uuid)) {
            await db.study_tasks.update(t.client_uuid, {
              plan_client_uuid: null,
              plan_server_id: null,
            });
            unbound += 1;
          }
        }
        await enqueueOpInTx(db, {
          entity: "study_plan",
          client_uuid: existing.client_uuid,
          action: "delete",
          base_version: existing.version ?? undefined,
          client_updated_at: nowIso,
          entity_title: existing.title,
          is_synced_entity: true,
          payload: {},
        });
      }

      return {
        plan_id: existing.server_id ?? existing.local_id,
        deleted: true,
        unbound_tasks: unbound,
      };
    },
  );
}

export async function createTaskLocal(
  db: CampusLocalDB,
  input: {
    title: string;
    plan_id?: string | number | null;
    plan_client_uuid?: string | null;
    scheduled_date?: string;
    planned_start_time?: string | null;
    estimated_minutes?: number;
    priority?: "low" | "normal" | "high";
    kind?: "task" | "deadline";
    due_at?: string | null;
  },
): Promise<TaskViewModel> {
  const today = localDateISO();
  const nowIso = new Date().toISOString();
  const taskUuid = uuidv7();

  return db.transaction(
    "rw",
    [db.study_plans, db.study_tasks, db.sync_outbox, db.sync_meta],
    async () => {
      let resolvedPlan: LocalStudyPlan | null = null;
      if (input.plan_client_uuid) {
        resolvedPlan = await resolvePlanByParam(db, input.plan_client_uuid);
      } else if (input.plan_id != null) {
        resolvedPlan = await resolvePlanByParam(db, input.plan_id);
      }

      const localId = await allocateLocalIdInTx(db);
      const row: LocalStudyTask = {
        client_uuid: taskUuid,
        server_id: null,
        local_id: localId,
        plan_client_uuid: resolvedPlan?.client_uuid ?? null,
        plan_server_id: resolvedPlan?.server_id ?? null,
        title: input.title.trim(),
        scheduled_date: input.scheduled_date || today,
        planned_start_time: input.planned_start_time || null,
        estimated_minutes: input.estimated_minutes ?? 25,
        priority: input.priority ?? "normal",
        status: "todo",
        kind: input.kind ?? "task",
        due_at: input.due_at ? toUtcIso(input.due_at) : null,
        completed_at: null,
        version: null,
        sync_seq: 0,
        deleted_at: null,
        created_at: nowIso,
        updated_at: nowIso,
        local_pending: 1,
      };
      await db.study_tasks.put(row);

      const wirePayload: Record<string, unknown> = {
        title: row.title,
        scheduled_date: row.scheduled_date,
        estimated_minutes: row.estimated_minutes,
        priority: row.priority,
        status: row.status,
        kind: row.kind,
      };
      if (row.planned_start_time !== null) {
        wirePayload.planned_start_time = row.planned_start_time;
      }
      if (row.due_at !== null) wirePayload.due_at = row.due_at;
      if (row.plan_client_uuid !== null) {
        wirePayload.plan_client_uuid = row.plan_client_uuid;
      }

      await enqueueOpInTx(db, {
        entity: "study_task",
        client_uuid: taskUuid,
        action: "upsert",
        client_updated_at: nowIso,
        entity_title: row.title,
        is_synced_entity: false,
        payload: wirePayload,
      });

      const planByUuid = new Map<string, LocalStudyPlan>();
      const planByServerId = new Map<number, LocalStudyPlan>();
      if (resolvedPlan) {
        planByUuid.set(resolvedPlan.client_uuid, resolvedPlan);
        if (resolvedPlan.server_id != null) {
          planByServerId.set(resolvedPlan.server_id, resolvedPlan);
        }
      }
      return toTaskViewModel(row, planByUuid, planByServerId, today);
    },
  );
}

export async function updateTaskLocal(
  db: CampusLocalDB,
  idOrUuid: string | number,
  patch: Partial<{
    title: string;
    scheduled_date: string;
    planned_start_time: string | null;
    estimated_minutes: number;
    priority: "low" | "normal" | "high";
    status: "todo" | "done" | "archived";
    kind: "task" | "deadline";
    due_at: string | null;
    plan_client_uuid: string | null;
  }>,
): Promise<TaskViewModel> {
  const today = localDateISO();
  const nowIso = new Date().toISOString();

  return db.transaction(
    "rw",
    [db.study_plans, db.study_tasks, db.sync_outbox, db.sync_meta],
    async () => {
      const existing = await resolveTaskById(db, idOrUuid);
      if (!existing) {
        throw new Error("学习任务不存在或已删除");
      }

      const wirePatch: Record<string, unknown> = {};
      const next: LocalStudyTask = { ...existing, updated_at: nowIso, local_pending: 1 };

      if (patch.title !== undefined) {
        next.title = patch.title.trim();
        wirePatch.title = next.title;
      }
      if (patch.scheduled_date !== undefined) {
        next.scheduled_date = patch.scheduled_date;
        wirePatch.scheduled_date = next.scheduled_date;
      }
      if (patch.planned_start_time !== undefined) {
        next.planned_start_time = patch.planned_start_time || null;
        wirePatch.planned_start_time = next.planned_start_time;
      }
      if (patch.estimated_minutes !== undefined) {
        next.estimated_minutes = patch.estimated_minutes;
        wirePatch.estimated_minutes = next.estimated_minutes;
      }
      if (patch.priority !== undefined) {
        next.priority = patch.priority;
        wirePatch.priority = next.priority;
      }
      if (patch.kind !== undefined) {
        next.kind = patch.kind;
        wirePatch.kind = next.kind;
      }
      if (patch.due_at !== undefined) {
        next.due_at = patch.due_at ? toUtcIso(patch.due_at) : null;
        wirePatch.due_at = next.due_at;
      }
      if (patch.plan_client_uuid !== undefined) {
        next.plan_client_uuid = patch.plan_client_uuid;
        if (patch.plan_client_uuid === null) {
          next.plan_server_id = null;
        }
        wirePatch.plan_client_uuid = next.plan_client_uuid;
      }
      if (patch.status !== undefined) {
        next.status = patch.status;
        wirePatch.status = patch.status;
        if (patch.status === "done" && existing.status !== "done") {
          next.completed_at = nowIso;
          wirePatch.completed_local_date = today;
        } else if (patch.status === "todo") {
          next.completed_at = null;
        }
      }

      await db.study_tasks.put(next);
      await enqueueOpInTx(db, {
        entity: "study_task",
        client_uuid: existing.client_uuid,
        action: "upsert",
        base_version: existing.version ?? undefined,
        client_updated_at: nowIso,
        entity_title: next.title,
        is_synced_entity: existing.server_id != null,
        payload: wirePatch,
      });

      const plans = await db.study_plans.toArray();
      const planByUuid = new Map(plans.map((p) => [p.client_uuid, p]));
      const planByServerId = new Map(
        plans.filter((p) => p.server_id != null).map((p) => [p.server_id!, p]),
      );
      return toTaskViewModel(next, planByUuid, planByServerId, today);
    },
  );
}

export async function toggleTaskLocal(
  db: CampusLocalDB,
  idOrUuid: string | number,
): Promise<TaskViewModel> {
  const existing = await resolveTaskById(db, idOrUuid);
  if (!existing) throw new Error("学习任务不存在或已删除");
  const nextStatus = existing.status === "done" ? "todo" : "done";
  return updateTaskLocal(db, existing.client_uuid, { status: nextStatus });
}

export async function archiveTaskLocal(
  db: CampusLocalDB,
  idOrUuid: string | number,
): Promise<TaskViewModel> {
  return updateTaskLocal(db, idOrUuid, { status: "archived" });
}

export async function deleteTaskLocal(
  db: CampusLocalDB,
  idOrUuid: string | number,
): Promise<void> {
  const nowIso = new Date().toISOString();
  await db.transaction(
    "rw",
    [db.study_tasks, db.sync_outbox, db.sync_meta],
    async () => {
      const existing = await resolveTaskById(db, idOrUuid);
      if (!existing) return;
      const outbox = await db.sync_outbox
        .where("client_uuid")
        .equals(existing.client_uuid)
        .toArray();
      const hasAttempted = outbox.some(
        (o) => o.entity === "study_task" && o.attempt_count > 0,
      );
      const isSynced = existing.server_id != null || hasAttempted;
      if (!isSynced) {
        await db.study_tasks.delete(existing.client_uuid);
      } else {
        await db.study_tasks.update(existing.client_uuid, {
          deleted_at: nowIso,
          updated_at: nowIso,
          local_pending: 1,
        });
      }
      await enqueueOpInTx(db, {
        entity: "study_task",
        client_uuid: existing.client_uuid,
        action: "delete",
        base_version: existing.version ?? undefined,
        client_updated_at: nowIso,
        entity_title: existing.title,
        is_synced_entity: isSynced,
        payload: {},
      });
    },
  );
}

export async function checkinTodayLocal(
  db: CampusLocalDB,
  input: { note?: string; share_note?: boolean; local_date?: string },
): Promise<CheckinViewModel> {
  const localDate = input.local_date || localDateISO();
  const nowIso = new Date().toISOString();

  return db.transaction("rw", [db.daily_checkins, db.sync_outbox], async () => {
    const existing = await db.daily_checkins.get(localDate);
    const clientUuid = existing?.client_uuid || uuidv7();
    const note = input.note ?? existing?.note ?? "";
    const shareNote =
      input.share_note !== undefined ? Boolean(input.share_note) : (existing?.share_note ?? false);

    const row: LocalDailyCheckin = {
      local_date: localDate,
      client_uuid: clientUuid,
      server_id: existing?.server_id ?? null,
      note,
      share_note: shareNote,
      sync_seq: existing?.sync_seq ?? 0,
      created_at: existing?.created_at ?? nowIso,
      local_pending: 1,
    };
    await db.daily_checkins.put(row);
    await enqueueOpInTx(db, {
      entity: "daily_checkin",
      client_uuid: clientUuid,
      action: "upsert",
      client_updated_at: nowIso,
      entity_title: `打卡 ${localDate}`,
      is_synced_entity: existing?.server_id != null,
      payload: {
        local_date: localDate,
        note,
        share_note: shareNote,
      },
    });
    return toCheckinViewModel(row);
  });
}

export async function startFocusLocal(
  db: CampusLocalDB,
  input: {
    duration_minutes?: number;
    task_id?: number | string | null;
    task_client_uuid?: string | null;
    nowMs?: number;
  },
): Promise<FocusViewModel> {
  const target = normalizeFocusTargetMinutes(input.duration_minutes, 25);
  const nowMs = input.nowMs ?? Date.now();
  const nowIso = new Date(nowMs).toISOString();
  const sessionUuid = uuidv7();

  return db.transaction(
    "rw",
    [db.focus_sessions, db.study_tasks, db.sync_outbox, db.sync_meta],
    async () => {
      let resolvedTask: LocalStudyTask | null = null;
      if (input.task_client_uuid) {
        resolvedTask = await resolveTaskById(db, input.task_client_uuid);
      } else if (input.task_id != null) {
        resolvedTask = await resolveTaskById(db, input.task_id);
      }

      const localId = await allocateLocalIdInTx(db);
      const row: LocalFocusSession = {
        client_uuid: sessionUuid,
        server_id: null,
        local_id: localId,
        task_client_uuid: resolvedTask?.client_uuid ?? null,
        task_server_id: resolvedTask?.server_id ?? null,
        task_title: resolvedTask?.title ?? null,
        status: "running",
        target_minutes: target,
        started_at: nowIso,
        ended_at: null,
        last_resumed_at: nowIso,
        accumulated_seconds: 0,
        intervals: [],
        version: null,
        sync_seq: 0,
        created_at: nowIso,
        local_pending: 1,
      };
      await db.focus_sessions.put(row);

      await enqueueOpInTx(db, {
        entity: "focus_session",
        client_uuid: sessionUuid,
        action: "upsert",
        client_updated_at: nowIso,
        entity_title: row.task_title ? `专注：${row.task_title}` : `${target}分钟专注`,
        is_synced_entity: false,
        payload: {
          task_client_uuid: row.task_client_uuid,
          status: row.status,
          target_minutes: row.target_minutes,
          started_at: row.started_at,
          last_resumed_at: row.last_resumed_at,
          accumulated_seconds: 0,
          intervals: [],
        },
      });

      const taskMap = new Map<string, LocalStudyTask>();
      const taskByServerId = new Map<number, LocalStudyTask>();
      if (resolvedTask) {
        taskMap.set(resolvedTask.client_uuid, resolvedTask);
        if (resolvedTask.server_id != null) {
          taskByServerId.set(resolvedTask.server_id, resolvedTask);
        }
      }
      return toFocusViewModel(row, taskMap, taskByServerId);
    },
  );
}

function isOpenPlaceholder(iv: LocalFocusInterval): boolean {
  const s = Date.parse(toUtcIso(iv.start_at));
  const e = Date.parse(toUtcIso(iv.end_at));
  return !Number.isNaN(s) && !Number.isNaN(e) && e <= s;
}

function floorIntervalSeconds(iv: LocalFocusInterval): number {
  const s = Date.parse(toUtcIso(iv.start_at));
  const e = Date.parse(toUtcIso(iv.end_at));
  if (Number.isNaN(s) || Number.isNaN(e) || e <= s) return 0;
  return Math.floor((e - s) / 1000);
}

export interface TransitionFocusOptions {
  natural?: boolean;
  nowMs?: number;
}

export async function transitionFocusLocal(
  db: CampusLocalDB,
  idOrUuid: string | number,
  action: "pause" | "resume" | "finish" | "cancel",
  options: TransitionFocusOptions = {},
): Promise<FocusViewModel & { clock_skew_detected?: boolean }> {
  const nowMs = options.nowMs ?? Date.now();
  const nowIso = new Date(nowMs).toISOString();

  return db.transaction(
    "rw",
    [db.focus_sessions, db.study_tasks, db.sync_outbox, db.sync_meta],
    async () => {
      const existing = await resolveFocusById(db, idOrUuid);
      if (!existing) {
        throw new Error("专注会话不存在");
      }

      const cap = Math.max(60, normalizeFocusTargetMinutes(existing.target_minutes, 25) * 60);
      const staleLimitSec = computeFocusStaleLimitSeconds(existing.target_minutes);

      let nextAccumulated = Math.min(cap, Math.max(0, existing.accumulated_seconds));
      const nextIntervals: LocalFocusInterval[] = [...existing.intervals];
      let nextStatus = existing.status;
      let nextEndedAt = existing.ended_at;
      let nextResumedAt = existing.last_resumed_at;
      let staleTruncated = false;
      let clockSkewDetected = false;
      let staleEndedIso: string | null = null;

      const appendActiveSlice = () => {
        if (existing.status !== "running" || !existing.last_resumed_at) return;
        const startMs = Date.parse(toUtcIso(existing.last_resumed_at));
        if (Number.isNaN(startMs)) return;

        // 检查尾部是否存在匹配 last_resumed_at 的开放占位 [T0, T0]
        let placeholderIdx = -1;
        if (nextIntervals.length > 0) {
          const last = nextIntervals[nextIntervals.length - 1];
          const lastStartMs = Date.parse(toUtcIso(last.start_at));
          if (isOpenPlaceholder(last) && Math.abs(lastStartMs - startMs) <= 1000) {
            placeholderIdx = nextIntervals.length - 1;
          }
        }

        // 本地时钟回拨：不写负区间，增加 0 秒，温和提示
        if (nowMs < startMs) {
          clockSkewDetected = true;
          if (placeholderIdx >= 0) {
            nextIntervals.splice(placeholderIdx, 1);
          }
          return;
        }

        let effectiveEndMs = nowMs;
        if (nowMs - startMs > staleLimitSec * 1000) {
          effectiveEndMs = startMs + staleLimitSec * 1000;
          staleTruncated = true;
          staleEndedIso = new Date(effectiveEndMs).toISOString();
        }

        const remCap = Math.max(0, cap - nextAccumulated);
        const rawFloorSec = Math.max(0, Math.floor((effectiveEndMs - startMs) / 1000));
        const deltaSec = Math.min(remCap, rawFloorSec);
        nextAccumulated = Math.min(cap, nextAccumulated + deltaSec);

        if (remCap === 0) {
          if (placeholderIdx >= 0) {
            nextIntervals.splice(placeholderIdx, 1);
          }
          return;
        }

        const cappedEndMs =
          rawFloorSec > remCap
            ? startMs + remCap * 1000
            : Math.max(startMs + 1, effectiveEndMs);
        const slice: LocalFocusInterval = {
          start_at: new Date(startMs).toISOString(),
          end_at: new Date(cappedEndMs).toISOString(),
        };
        if (placeholderIdx >= 0) {
          nextIntervals[placeholderIdx] = slice;
        } else if (nextIntervals.length < 64) {
          nextIntervals.push(slice);
        }
      };

      const stripTrailingPlaceholders = () => {
        for (let i = nextIntervals.length - 1; i >= 0; i -= 1) {
          if (isOpenPlaceholder(nextIntervals[i])) {
            nextIntervals.splice(i, 1);
          }
        }
      };

      if (action === "pause" && existing.status === "running") {
        appendActiveSlice();
        stripTrailingPlaceholders();
        if (staleTruncated) {
          nextStatus = nextAccumulated >= cap ? "completed" : "cancelled";
          nextEndedAt = staleEndedIso ?? nowIso;
          nextResumedAt = null;
        } else {
          nextStatus = "paused";
          nextResumedAt = null;
        }
      } else if (action === "resume" && existing.status === "paused") {
        stripTrailingPlaceholders();
        nextStatus = "running";
        nextResumedAt = nowIso;
      } else if (
        action === "finish" &&
        (existing.status === "running" || existing.status === "paused")
      ) {
        appendActiveSlice();
        stripTrailingPlaceholders();
        // 仅满 cap 或自然倒计时归零结算为 completed；主动提前结束未满 cap 严格为 cancelled
        nextStatus = nextAccumulated >= cap || options.natural === true ? "completed" : "cancelled";
        nextEndedAt = staleEndedIso ?? nowIso;
        nextResumedAt = null;
      } else if (
        action === "cancel" &&
        (existing.status === "running" || existing.status === "paused")
      ) {
        appendActiveSlice();
        stripTrailingPlaceholders();
        nextStatus = "cancelled";
        nextEndedAt = staleEndedIso ?? nowIso;
        nextResumedAt = null;
      }

      const next: LocalFocusSession = {
        ...existing,
        status: nextStatus,
        accumulated_seconds: nextAccumulated,
        intervals: nextIntervals,
        ended_at: nextEndedAt,
        last_resumed_at: nextResumedAt,
        local_pending: 1,
      };
      await db.focus_sessions.put(next);

      const wirePayload: Record<string, unknown> = {
        task_client_uuid: next.task_client_uuid,
        status: next.status,
        target_minutes: next.target_minutes,
        started_at: next.started_at,
        last_resumed_at: next.status === "running" ? next.last_resumed_at : null,
        accumulated_seconds: next.accumulated_seconds,
        intervals: next.intervals,
      };
      if (next.ended_at !== null) wirePayload.ended_at = next.ended_at;

      await enqueueOpInTx(db, {
        entity: "focus_session",
        client_uuid: existing.client_uuid,
        action: "upsert",
        base_version: existing.version ?? undefined,
        client_updated_at: nowIso,
        entity_title: existing.task_title
          ? `专注：${existing.task_title}`
          : `${existing.target_minutes}分钟专注`,
        is_synced_entity: existing.server_id != null,
        payload: wirePayload,
      });

      const tasks = await db.study_tasks.toArray();
      const taskMap = new Map(tasks.map((t) => [t.client_uuid, t]));
      const taskByServerId = new Map(
        tasks.filter((t) => t.server_id != null).map((t) => [t.server_id!, t]),
      );
      const vm = toFocusViewModel(next, taskMap, taskByServerId);
      if (staleTruncated) {
        vm.stale_truncated = true;
        vm.stale_minutes = Math.round(staleLimitSec / 60);
      }
      return {
        ...vm,
        ...(clockSkewDetected ? { clock_skew_detected: true } : {}),
      };
    },
  );
}

export async function logManualFocusLocal(
  db: CampusLocalDB,
  input: {
    ended_at: string;
    duration_minutes: number;
    task_id?: number | string | null;
    task_client_uuid?: string | null;
    nowMs?: number;
  },
): Promise<FocusViewModel> {
  const dur = input.duration_minutes;
  if (typeof dur !== "number" || !Number.isInteger(dur) || dur < 1 || dur > 180) {
    throw new Error("专注时长需为 1–180 分钟的整数");
  }
  const nowMs = input.nowMs ?? Date.now();
  const endedIso = toUtcIso(input.ended_at);
  const endedMs = Date.parse(endedIso);
  if (Number.isNaN(endedMs)) {
    throw new Error("结束时间格式无效");
  }
  if (endedMs > nowMs + 60_000) {
    throw new Error("不能补记未来时间段的专注记录");
  }
  const startedMs = endedMs - dur * 60_000;
  const startedIso = new Date(startedMs).toISOString();
  const nowIso = new Date(nowMs).toISOString();
  const sessionUuid = uuidv7();

  return db.transaction(
    "rw",
    [db.focus_sessions, db.study_tasks, db.sync_outbox, db.sync_meta],
    async () => {
      // 检查是否与本地既有已闭合专注区间重叠
      const allSessions = await db.focus_sessions.toArray();
      for (const s of allSessions) {
        for (const iv of s.intervals) {
          const oldStart = Date.parse(toUtcIso(iv.start_at));
          const oldEnd = Date.parse(toUtcIso(iv.end_at));
          if (!Number.isNaN(oldStart) && !Number.isNaN(oldEnd) && oldEnd > oldStart) {
            if (startedMs < oldEnd && oldStart < endedMs) {
              const err = new Error("补记时段与已有专注记录重叠") as Error & { code?: string };
              err.code = "FOCUS_INTERVAL_OVERLAP";
              throw err;
            }
          }
        }
      }

      let resolvedTask: LocalStudyTask | null = null;
      if (input.task_client_uuid) {
        resolvedTask = await resolveTaskById(db, input.task_client_uuid);
      } else if (input.task_id != null) {
        resolvedTask = await resolveTaskById(db, input.task_id);
      }

      const localId = await allocateLocalIdInTx(db);
      const accumulated = dur * 60;
      const intervals: LocalFocusInterval[] = [{ start_at: startedIso, end_at: endedIso }];
      const row: LocalFocusSession = {
        client_uuid: sessionUuid,
        server_id: null,
        local_id: localId,
        task_client_uuid: resolvedTask?.client_uuid ?? null,
        task_server_id: resolvedTask?.server_id ?? null,
        task_title: resolvedTask?.title ?? null,
        status: "completed",
        target_minutes: dur,
        started_at: startedIso,
        ended_at: endedIso,
        last_resumed_at: null,
        accumulated_seconds: accumulated,
        intervals,
        version: null,
        sync_seq: 0,
        created_at: nowIso,
        local_pending: 1,
      };
      await db.focus_sessions.put(row);

      await enqueueOpInTx(db, {
        entity: "focus_session",
        client_uuid: sessionUuid,
        action: "upsert",
        client_updated_at: nowIso,
        entity_title: row.task_title ? `补记专注：${row.task_title}` : `补记 ${dur} 分钟专注`,
        is_synced_entity: false,
        payload: {
          task_client_uuid: row.task_client_uuid,
          status: "completed",
          target_minutes: dur,
          started_at: startedIso,
          ended_at: endedIso,
          last_resumed_at: null,
          accumulated_seconds: accumulated,
          intervals,
        },
      });

      const taskMap = new Map<string, LocalStudyTask>();
      const taskByServerId = new Map<number, LocalStudyTask>();
      if (resolvedTask) {
        taskMap.set(resolvedTask.client_uuid, resolvedTask);
        if (resolvedTask.server_id != null) {
          taskByServerId.set(resolvedTask.server_id, resolvedTask);
        }
      }
      return toFocusViewModel(row, taskMap, taskByServerId);
    },
  );
}

export const DEFAULT_USER_PREFERENCE_VALUES: Omit<
  LocalUserPreference,
  "key" | "server_id" | "version" | "sync_seq" | "updated_at" | "local_pending"
> = {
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
};

function toPlainClone<T>(value: T): T {
  if (value === undefined || value === null || typeof value !== "object") {
    return value;
  }
  return JSON.parse(JSON.stringify(value)) as T;
}

export async function updatePreferencesLocal(
  db: CampusLocalDB,
  patch: Partial<Omit<LocalUserPreference, "key" | "server_id" | "version" | "sync_seq" | "updated_at" | "local_pending">>,
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<LocalUserPreference> {
  const uid = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, uid, epoch);
  const nowIso = new Date().toISOString();
  const plainPatch = toPlainClone(patch);
  return db.transaction(
    "rw",
    [db.user_preferences, db.sync_outbox, db.sync_meta],
    async () => {
      await assertWriteGate(db, uid, epoch);
      const prefUuid = await getMetaValue<string>(db, "pref_client_uuid", uuidv7());
      await db.sync_meta.put({ key: "pref_client_uuid", value: prefUuid });
      const existing = await db.user_preferences.get("singleton");
      const base: LocalUserPreference = existing ?? {
        key: "singleton",
        server_id: null,
        ...DEFAULT_USER_PREFERENCE_VALUES,
        custom_period_times_json: [...DEFAULT_USER_PREFERENCE_VALUES.custom_period_times_json],
        version: null,
        sync_seq: 0,
        updated_at: nowIso,
        local_pending: 1,
      };
      const next: LocalUserPreference = {
        ...base,
        ...plainPatch,
        custom_period_times_json: toPlainClone(
          plainPatch.custom_period_times_json ?? base.custom_period_times_json,
        ),
        key: "singleton",
        updated_at: nowIso,
        local_pending: 1,
      };
      await db.user_preferences.put(next);
      await enqueueOpInTx(db, {
        entity: "user_preference",
        client_uuid: prefUuid,
        action: "upsert",
        base_version: existing?.version ?? undefined,
        client_updated_at: nowIso,
        entity_title: "个人偏好设置",
        is_synced_entity: existing?.server_id != null,
        payload: toPlainClone({ ...plainPatch }),
      });
      return next;
    },
  );
}

export async function getPreferencesLocal(
  db: CampusLocalDB,
): Promise<LocalUserPreference | null> {
  const row = await db.user_preferences.get("singleton");
  return row ?? null;
}

export async function cachePreferencesFromRest(
  db: CampusLocalDB,
  prefs: UserPreferences,
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<void> {
  const uid = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, uid, epoch);
  const nowIso = new Date().toISOString();
  const plainPrefs = toPlainClone(prefs);
  await db.transaction("rw", [db.user_preferences, db.sync_meta], async () => {
    await assertWriteGate(db, uid, epoch);
    const existing = await db.user_preferences.get("singleton");
    if (existing && existing.local_pending > 0) return;
    const row: LocalUserPreference = {
      key: "singleton",
      server_id: existing?.server_id ?? null,
      current_term: plainPrefs.current_term,
      term_start_monday: plainPrefs.term_start_monday,
      gpa_scale: plainPrefs.gpa_scale,
      custom_period_times_json: toPlainClone(plainPrefs.custom_period_times_json ?? []),
      weekly_focus_target_minutes: plainPrefs.weekly_focus_target_minutes,
      pomodoro_minutes: plainPrefs.pomodoro_minutes,
      short_break_minutes: plainPrefs.short_break_minutes,
      long_break_minutes: plainPrefs.long_break_minutes,
      auto_start_break: plainPrefs.auto_start_break,
      sound_enabled: plainPrefs.sound_enabled,
      default_task_minutes: plainPrefs.default_task_minutes,
      conflict_alert_enabled: plainPrefs.conflict_alert_enabled,
      theme_mode: plainPrefs.theme_mode,
      ui_density: plainPrefs.ui_density,
      notify_before_class_minutes: plainPrefs.notify_before_class_minutes,
      notify_ddl_enabled: plainPrefs.notify_ddl_enabled,
      default_rag_scope: plainPrefs.default_rag_scope,
      web_search_policy: plainPrefs.web_search_policy,
      answer_style: plainPrefs.answer_style,
      version: plainPrefs.version,
      sync_seq: existing?.sync_seq ?? 0,
      updated_at: nowIso,
      local_pending: 0,
    };
    await db.user_preferences.put(row);
  });
}

export const MAX_OFFLINE_PDF_BYTES = 50 * 1024 * 1024;

export async function getReadOnlyCacheStats(
  db: CampusLocalDB,
): Promise<{
  docs: number;
  docChars: number;
  chunks: number;
  snapshots: number;
  pdfBlobs: number;
  pdfBlobBytes: number;
}> {
  const [docs, chunks, snapshots, docRows, pdfRows] = await Promise.all([
    db.cached_documents.count(),
    db.cached_search_chunks.count(),
    db.cached_snapshots.count(),
    db.cached_documents.toArray(),
    db.offline_pdf_blobs ? db.offline_pdf_blobs.toArray() : Promise.resolve([] as OfflinePdfBlob[]),
  ]);
  const docChars = docRows.reduce((sum, d) => sum + (Number(d.char_count) || 0), 0);
  const pdfBlobBytes = pdfRows.reduce((sum, b) => sum + (Number(b.byte_length) || 0), 0);
  return {
    docs,
    docChars,
    chunks,
    snapshots,
    pdfBlobs: pdfRows.length,
    pdfBlobBytes,
  };
}

export async function clearReadOnlyCachesLocal(
  db: CampusLocalDB,
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<void> {
  const uid = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, uid, epoch);
  // 严禁清理可写表 personal_wiki_pages 与 sync_outbox，仅清 4 张只读缓存表
  await db.transaction(
    "rw",
    [
      db.cached_documents,
      db.cached_search_chunks,
      db.cached_snapshots,
      db.offline_pdf_blobs,
      db.sync_meta,
    ],
    async () => {
      await assertWriteGate(db, uid, epoch);
      await db.cached_documents.clear();
      await db.cached_search_chunks.clear();
      await db.cached_snapshots.clear();
      await db.offline_pdf_blobs.clear();
    },
  );
  invalidateBm25Cache();
}

/* ---------- M3-D Offline PDF Blob Cache (50 MiB LRU) & Personal Catalog Reconciliation ---------- */

export function makePdfBlobKey(docId: number, versionId: number): string {
  return `${docId}:${versionId}`;
}

export async function saveOfflinePdfBlob(
  db: CampusLocalDB,
  input: {
    doc_id: number;
    version_id: number;
    scope: "personal" | "campus";
    title: string;
    etag?: string | null;
    data: ArrayBuffer | Uint8Array | Blob;
    cached_at?: string;
  },
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<OfflinePdfBlob> {
  const uid = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, uid, epoch);

  let buffer: ArrayBuffer;
  if (input.data instanceof ArrayBuffer) {
    buffer = input.data.slice(0);
  } else if (input.data instanceof Uint8Array) {
    const copy = new Uint8Array(input.data.byteLength);
    copy.set(input.data);
    buffer = copy.buffer;
  } else {
    buffer = await input.data.arrayBuffer();
  }

  if (buffer.byteLength > MAX_OFFLINE_PDF_BYTES) {
    throw new Error("单个 PDF 超过 50 MiB 离线缓存上限");
  }

  const blobKey = makePdfBlobKey(input.doc_id, input.version_id);
  const record: OfflinePdfBlob = {
    blob_key: blobKey,
    doc_id: input.doc_id,
    version_id: input.version_id,
    scope: input.scope,
    title: input.title,
    etag: input.etag ?? null,
    byte_length: buffer.byteLength,
    cached_at: input.cached_at ?? new Date().toISOString(),
    data: buffer,
  };

  await db.transaction("rw", [db.offline_pdf_blobs, db.sync_meta], async () => {
    await assertWriteGate(db, uid, epoch);
    await db.offline_pdf_blobs.put(record);
    const all = await db.offline_pdf_blobs.orderBy("cached_at").toArray();
    let totalBytes = all.reduce((sum, item) => sum + (Number(item.byte_length) || 0), 0);
    for (const item of all) {
      if (totalBytes <= MAX_OFFLINE_PDF_BYTES) break;
      if (item.blob_key === blobKey) continue;
      await db.offline_pdf_blobs.delete(item.blob_key);
      totalBytes -= Number(item.byte_length) || 0;
    }
  });

  return record;
}

export async function getOfflinePdfBlob(
  db: CampusLocalDB,
  docId: number,
  versionId?: number | null,
  options: { touchLru?: boolean } = {},
): Promise<OfflinePdfBlob | null> {
  if (!db.offline_pdf_blobs) return null;

  let hit: OfflinePdfBlob | null = null;
  if (versionId != null && Number.isFinite(versionId) && versionId > 0) {
    // P1-1：显式指定 versionId 时严格按 (docId, versionId) 精确命中，未命中必须返回 null，严禁回退其他版本
    const exact = await db.offline_pdf_blobs.get(makePdfBlobKey(docId, versionId));
    hit = exact ?? null;
  } else {
    const rows = await db.offline_pdf_blobs.where("doc_id").equals(docId).toArray();
    if (rows.length > 0) {
      rows.sort((a, b) => b.cached_at.localeCompare(a.cached_at));
      hit = rows[0];
    }
  }

  if (!hit) return null;

  // P2-2：真正 LRU — 读取命中时推进 cached_at（单调递增确保同毫秒读操作也晚于旧条目）
  if (options.touchLru !== false) {
    const prevMs = Date.parse(hit.cached_at);
    const nextMs = Math.max(Date.now(), Number.isFinite(prevMs) ? prevMs + 1 : Date.now());
    const touchedAt = new Date(nextMs).toISOString();
    try {
      await db.offline_pdf_blobs.update(hit.blob_key, { cached_at: touchedAt });
      hit = { ...hit, cached_at: touchedAt };
    } catch {
      /* ignore best-effort LRU touch errors during close/switch */
    }
  }

  return hit;
}

export async function removeOfflinePdfBlob(
  db: CampusLocalDB,
  docId: number,
  versionId?: number | null,
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<void> {
  const uid = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, uid, epoch);
  await db.transaction("rw", [db.offline_pdf_blobs, db.sync_meta], async () => {
    await assertWriteGate(db, uid, epoch);
    if (versionId != null && Number.isFinite(versionId) && versionId > 0) {
      await db.offline_pdf_blobs.delete(makePdfBlobKey(docId, versionId));
    } else {
      await db.offline_pdf_blobs.where("doc_id").equals(docId).delete();
    }
  });
}

export async function listOfflinePdfBlobDocIds(db: CampusLocalDB): Promise<Set<number>> {
  if (!db.offline_pdf_blobs) return new Set();
  const rows = await db.offline_pdf_blobs.toArray();
  return new Set(rows.map((r) => r.doc_id));
}

/**
 * 联网目录差集对账：将本地已缓存但服务端活跃 personal 目录中已消失的文档、切片、PDF Blob 全部清除并失效 BM25。
 */
export async function reconcilePersonalDocCachesLocal(
  db: CampusLocalDB,
  activeServerDocIds: Iterable<number>,
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<number[]> {
  const uid = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, uid, epoch);

  const activeSet = new Set<number>(activeServerDocIds);
  const removedIds = new Set<number>();

  await db.transaction(
    "rw",
    [db.cached_documents, db.cached_search_chunks, db.offline_pdf_blobs, db.sync_meta],
    async () => {
      await assertWriteGate(db, uid, epoch);
      const personalDocs = await db.cached_documents.where("scope").equals("personal").toArray();
      for (const doc of personalDocs) {
        if (!activeSet.has(doc.doc_id)) {
          removedIds.add(doc.doc_id);
          await db.cached_documents.delete(doc.doc_id);
          await db.cached_search_chunks.where("doc_id").equals(doc.doc_id).delete();
        }
      }
      const personalChunks = await db.cached_search_chunks.where("scope").equals("personal").toArray();
      for (const chunk of personalChunks) {
        if (!activeSet.has(chunk.doc_id)) {
          removedIds.add(chunk.doc_id);
          await db.cached_search_chunks.delete(chunk.chunk_key);
        }
      }
      const personalBlobs = await db.offline_pdf_blobs.where("scope").equals("personal").toArray();
      for (const blob of personalBlobs) {
        if (!activeSet.has(blob.doc_id)) {
          removedIds.add(blob.doc_id);
          await db.offline_pdf_blobs.delete(blob.blob_key);
        }
      }
    },
  );

  if (removedIds.size > 0) {
    invalidateBm25Cache();
  }
  return Array.from(removedIds);
}

/** 单文档删除或打开遇 404 时立即清除该文档关联的只读文档/切片/离线 PDF 缓存并失效 BM25。 */
export async function removeDocumentLocalCaches(
  db: CampusLocalDB,
  docId: number,
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<void> {
  const uid = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, uid, epoch);
  await db.transaction(
    "rw",
    [db.cached_documents, db.cached_search_chunks, db.offline_pdf_blobs, db.sync_meta],
    async () => {
      await assertWriteGate(db, uid, epoch);
      await db.cached_documents.delete(docId);
      await db.cached_search_chunks.where("doc_id").equals(docId).delete();
      await db.offline_pdf_blobs.where("doc_id").equals(docId).delete();
    },
  );
  invalidateBm25Cache();
}

/* ---------- M3-D Personal Wiki Local CRUD & Server Hydration ---------- */

export function slugifyWikiTitle(raw: string): string {
  const normalized = raw
    .trim()
    .toLowerCase()
    .replace(/[\s/\\]+/g, "-")
    .replace(/[^\p{L}\p{N}_-]+/gu, "-")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "");
  return (normalized || `wiki-${Date.now().toString(36)}`).slice(0, 120);
}

function normalizeBacklinksArray(raw: unknown): string[] {
  if (Array.isArray(raw)) {
    return raw
      .map((item) => String(item).trim())
      .filter((item) => item.length > 0)
      .slice(0, 64);
  }
  if (typeof raw === "string") {
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        return parsed
          .map((item) => String(item).trim())
          .filter((item) => item.length > 0)
          .slice(0, 64);
      }
    } catch {
      return [];
    }
  }
  return [];
}

export async function listWikiPagesLocal(db: CampusLocalDB): Promise<LocalPersonalWikiPage[]> {
  if (!db.personal_wiki_pages) return [];
  const rows = await db.personal_wiki_pages.toArray();
  return rows
    .filter((row) => !row.deleted_at)
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at) || a.local_id - b.local_id);
}

export async function getWikiPageLocal(
  db: CampusLocalDB,
  key: string | number,
): Promise<LocalPersonalWikiPage | null> {
  if (!db.personal_wiki_pages) return null;
  if (typeof key === "number") {
    const byServer = await db.personal_wiki_pages.where("server_id").equals(key).first();
    if (byServer && !byServer.deleted_at) return byServer;
    const all = await db.personal_wiki_pages.toArray();
    const byLocal = all.find((p) => !p.deleted_at && p.local_id === key);
    return byLocal ?? null;
  }
  const trimmed = key.trim();
  if (!trimmed) return null;
  const byUuid = await db.personal_wiki_pages.get(trimmed);
  if (byUuid && !byUuid.deleted_at) return byUuid;
  const bySlug = await db.personal_wiki_pages.where("slug").equals(trimmed).first();
  if (bySlug && !bySlug.deleted_at) return bySlug;
  if (/^-?\d+$/.test(trimmed)) {
    return getWikiPageLocal(db, Number(trimmed));
  }
  return null;
}

export async function hydrateWikiPagesFromServerLocal(
  db: CampusLocalDB,
  pages: PersonalWikiPage[],
  options: { pruneMissing?: boolean } = {},
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<void> {
  const uid = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, uid, epoch);

  const incomingIds = new Set<number>(pages.map((p) => p.id));
  await db.transaction("rw", [db.personal_wiki_pages, db.sync_meta], async () => {
    await assertWriteGate(db, uid, epoch);
    const existingAll = await db.personal_wiki_pages.toArray();
    if (options.pruneMissing) {
      for (const row of existingAll) {
        if (row.local_pending > 0) continue;
        if (row.server_id != null && !incomingIds.has(row.server_id)) {
          await db.personal_wiki_pages.delete(row.client_uuid);
        }
      }
    }
    for (const page of pages) {
      let existing = await db.personal_wiki_pages.get(page.client_uuid);
      if (!existing) {
        existing = await db.personal_wiki_pages.where("server_id").equals(page.id).first();
      }
      if (existing && existing.local_pending > 0) {
        // P2-5：保留本地未同步正文的同时合并服务端 server_id / 候选标记 / 活跃源列表，避免旧候选状态残留
        await db.personal_wiki_pages.update(existing.client_uuid, {
          server_id: existing.server_id ?? page.id,
          has_pending_candidate: Boolean(page.has_pending_candidate),
          source_document_ids: Array.isArray(page.source_document_ids)
            ? page.source_document_ids
            : existing.source_document_ids,
        });
        continue;
      }
      const targetUuid = page.client_uuid || existing?.client_uuid || `legacy:personal_wiki_page:${page.id}`;
      if (existing && existing.client_uuid !== targetUuid) {
        await db.personal_wiki_pages.delete(existing.client_uuid);
      }
      const status: WikiPageStatus =
        page.status === "edited" || page.status === "stale" ? page.status : "fresh";
      await db.personal_wiki_pages.put({
        client_uuid: targetUuid,
        server_id: page.id,
        local_id: existing?.local_id ?? page.id,
        slug: page.slug,
        title: page.title,
        category: page.category ?? "",
        body_md: page.body_md ?? "",
        backlinks_json: normalizeBacklinksArray(page.backlinks_json),
        status,
        has_user_edits: Boolean(page.has_user_edits),
        has_pending_candidate: Boolean(page.has_pending_candidate),
        source_document_ids: Array.isArray(page.source_document_ids)
          ? page.source_document_ids
          : existing?.source_document_ids ?? [],
        version: page.version,
        sync_seq: page.sync_seq ?? existing?.sync_seq ?? 0,
        deleted_at: null,
        delete_reason: null,
        created_at: page.created_at,
        updated_at: page.updated_at,
        local_pending: 0,
      });
    }
  });
  invalidateBm25Cache();
}

/**
 * P2-5：服务端候选裁决（resolve-candidate）成功后的本地状态合并。
 * - 若本地无未同步修改（local_pending === 0），直接落盘服务端最新正文与版本；
 * - 若本地存在未同步修改（local_pending > 0），保留本地正文与未同步标记不丢稿，同时合并服务端已清除的候选状态与最新 version/status，避免旧候选 UI 残留。
 */
export async function applyCandidateResolutionLocal(
  db: CampusLocalDB,
  updated: PersonalWikiPage,
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<{ page: LocalPersonalWikiPage; hadLocalPending: boolean }> {
  const uid = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, uid, epoch);

  let hadLocalPending = false;
  let resultRow!: LocalPersonalWikiPage;

  await db.transaction("rw", [db.personal_wiki_pages, db.sync_meta], async () => {
    await assertWriteGate(db, uid, epoch);
    let existing = await db.personal_wiki_pages.get(updated.client_uuid);
    if (!existing) {
      existing = await db.personal_wiki_pages.where("server_id").equals(updated.id).first();
    }
    const status: WikiPageStatus =
      updated.status === "edited" || updated.status === "stale" ? updated.status : "fresh";

    if (existing && existing.local_pending > 0) {
      hadLocalPending = true;
      resultRow = {
        ...existing,
        server_id: existing.server_id ?? updated.id,
        has_pending_candidate: Boolean(updated.has_pending_candidate),
        status: updated.status === "stale" ? "stale" : "edited",
        version: updated.version,
        sync_seq: updated.sync_seq ?? existing.sync_seq,
        source_document_ids: Array.isArray(updated.source_document_ids)
          ? updated.source_document_ids
          : existing.source_document_ids,
      };
      await db.personal_wiki_pages.put(resultRow);
      return;
    }

    const targetUuid =
      updated.client_uuid || existing?.client_uuid || `legacy:personal_wiki_page:${updated.id}`;
    if (existing && existing.client_uuid !== targetUuid) {
      await db.personal_wiki_pages.delete(existing.client_uuid);
    }
    resultRow = {
      client_uuid: targetUuid,
      server_id: updated.id,
      local_id: existing?.local_id ?? updated.id,
      slug: updated.slug,
      title: updated.title,
      category: updated.category ?? "",
      body_md: updated.body_md ?? "",
      backlinks_json: normalizeBacklinksArray(updated.backlinks_json),
      status,
      has_user_edits: Boolean(updated.has_user_edits),
      has_pending_candidate: Boolean(updated.has_pending_candidate),
      source_document_ids: Array.isArray(updated.source_document_ids)
        ? updated.source_document_ids
        : (existing?.source_document_ids ?? []),
      version: updated.version,
      sync_seq: updated.sync_seq ?? existing?.sync_seq ?? 0,
      deleted_at: null,
      delete_reason: null,
      created_at: updated.created_at,
      updated_at: updated.updated_at,
      local_pending: 0,
    };
    await db.personal_wiki_pages.put(resultRow);
  });

  invalidateBm25Cache();
  return { page: resultRow, hadLocalPending };
}

export async function upsertWikiPageLocal(
  db: CampusLocalDB,
  input: {
    client_uuid?: string;
    slug?: string;
    title: string;
    category?: string;
    body_md: string;
    backlinks_json?: string[];
  },
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<LocalPersonalWikiPage> {
  const uid = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, uid, epoch);

  const title = input.title.trim();
  if (!title || title.length > 160) {
    throw new Error("Wiki 标题需为 1–160 个字符");
  }
  if (input.body_md.length > 65_536) {
    throw new Error("Wiki 正文不能超过 65,536 个字符");
  }

  const nowIso = new Date().toISOString();
  const row = await db.transaction(
    "rw",
    [db.personal_wiki_pages, db.sync_outbox, db.sync_meta],
    async () => {
      await assertWriteGate(db, uid, epoch);
      const existing = input.client_uuid
        ? await db.personal_wiki_pages.get(input.client_uuid)
        : undefined;
      const clientUuid = existing?.client_uuid ?? input.client_uuid ?? uuidv7();
      const localId = existing?.local_id ?? (await allocateLocalIdInTx(db));
      const slug = (input.slug?.trim() || existing?.slug || slugifyWikiTitle(title)).slice(0, 120);
      const category = (input.category ?? existing?.category ?? "").trim().slice(0, 80);
      const backlinks = normalizeBacklinksArray(
        input.backlinks_json ?? existing?.backlinks_json ?? [],
      );

      const next: LocalPersonalWikiPage = {
        client_uuid: clientUuid,
        server_id: existing?.server_id ?? null,
        local_id: localId,
        slug,
        title,
        category,
        body_md: input.body_md,
        backlinks_json: backlinks,
        status: "edited",
        has_user_edits: true,
        // D8：人工保存即作废旧候选状态
        has_pending_candidate: false,
        source_document_ids: existing?.source_document_ids ?? [],
        version: existing?.version ?? null,
        sync_seq: existing?.sync_seq ?? 0,
        deleted_at: null,
        delete_reason: null,
        created_at: existing?.created_at ?? nowIso,
        updated_at: nowIso,
        local_pending: 1,
      };
      await db.personal_wiki_pages.put(next);
      await enqueueOpInTx(db, {
        entity: "personal_wiki_page",
        client_uuid: clientUuid,
        action: "upsert",
        base_version: existing?.version ?? undefined,
        client_updated_at: nowIso,
        entity_title: title,
        is_synced_entity: existing?.server_id != null,
        payload: {
          slug,
          title,
          category,
          body_md: input.body_md,
          backlinks_json: backlinks,
        },
      });
      return next;
    },
  );
  invalidateBm25Cache();
  return row;
}

export async function deleteWikiPageLocal(
  db: CampusLocalDB,
  clientUuid: string,
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<boolean> {
  const uid = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, uid, epoch);

  const nowIso = new Date().toISOString();
  const existed = await db.transaction(
    "rw",
    [db.personal_wiki_pages, db.sync_outbox, db.sync_meta],
    async () => {
      await assertWriteGate(db, uid, epoch);
      const existing = await db.personal_wiki_pages.get(clientUuid);
      if (!existing) return false;
      const isSynced = existing.server_id != null || existing.version != null;
      await db.personal_wiki_pages.delete(clientUuid);
      await enqueueOpInTx(db, {
        entity: "personal_wiki_page",
        client_uuid: clientUuid,
        action: "delete",
        base_version: existing.version ?? undefined,
        client_updated_at: nowIso,
        entity_title: existing.title || existing.slug,
        is_synced_entity: isSynced,
        payload: {},
      });
      return true;
    },
  );
  if (existed) {
    invalidateBm25Cache();
  }
  return existed;
}

/* ---------- Read Projections (Strictly exclude deleted_at != null) ---------- */

export async function getPlansLocal(db: CampusLocalDB): Promise<PlanViewModel[]> {
  const [plans, tasks] = await Promise.all([
    db.study_plans.toArray(),
    db.study_tasks.toArray(),
  ]);
  const activePlans = plans.filter((p) => !p.deleted_at);
  const activeTasks = tasks.filter((t) => !t.deleted_at);

  return activePlans
    .sort((a, b) => a.start_date.localeCompare(b.start_date) || a.local_id - b.local_id)
    .map((p) => {
      const child = activeTasks.filter(
        (t) =>
          t.plan_client_uuid === p.client_uuid ||
          (p.server_id != null && t.plan_server_id === p.server_id),
      );
      return toPlanViewModel(
        p,
        child.length,
        child.filter((t) => t.status === "done").length,
      );
    });
}

export async function getPlanDetailLocal(
  db: CampusLocalDB,
  idParam: string | number,
): Promise<{ plan: PlanViewModel; groups: { date: string; tasks: TaskViewModel[] }[] } | null> {
  const plan = await resolvePlanByParam(db, idParam);
  if (!plan) return null;
  const allPlans = await db.study_plans.toArray();
  const planByUuid = new Map(allPlans.map((p) => [p.client_uuid, p]));
  const planByServerId = new Map(
    allPlans.filter((p) => p.server_id != null).map((p) => [p.server_id!, p]),
  );
  const allTasks = await db.study_tasks.toArray();
  const child = allTasks.filter(
    (t) =>
      !t.deleted_at &&
      t.status !== "archived" &&
      (t.plan_client_uuid === plan.client_uuid ||
        (plan.server_id != null && t.plan_server_id === plan.server_id)),
  );
  const today = localDateISO();
  const grouped = new Map<string, TaskViewModel[]>();
  for (const t of child.sort((a, b) => a.scheduled_date.localeCompare(b.scheduled_date) || a.local_id - b.local_id)) {
    const arr = grouped.get(t.scheduled_date) ?? [];
    arr.push(toTaskViewModel(t, planByUuid, planByServerId, today));
    grouped.set(t.scheduled_date, arr);
  }
  const groups = Array.from(grouped.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([date, tasks]) => ({ date, tasks }));
  return {
    plan: toPlanViewModel(
      plan,
      child.length,
      child.filter((t) => t.status === "done").length,
    ),
    groups,
  };
}

export async function getTasksRangeLocal(
  db: CampusLocalDB,
  start: string,
  end: string,
): Promise<TaskViewModel[]> {
  const [plans, tasks] = await Promise.all([
    db.study_plans.toArray(),
    db.study_tasks.toArray(),
  ]);
  const planByUuid = new Map(plans.map((p) => [p.client_uuid, p]));
  const planByServerId = new Map(
    plans.filter((p) => p.server_id != null).map((p) => [p.server_id!, p]),
  );
  const today = localDateISO();
  return tasks
    .filter(
      (t) =>
        !t.deleted_at &&
        t.status !== "archived" &&
        t.scheduled_date >= start &&
        t.scheduled_date <= end,
    )
    .sort(
      (a, b) =>
        a.scheduled_date.localeCompare(b.scheduled_date) ||
        (a.planned_start_time || "99:99").localeCompare(b.planned_start_time || "99:99") ||
        a.local_id - b.local_id,
    )
    .map((t) => toTaskViewModel(t, planByUuid, planByServerId, today));
}

export async function getScheduleWeekLocal(
  db: CampusLocalDB,
  start: string,
  end: string,
): Promise<{ items: TaskViewModel[]; backlog: TaskViewModel[] }> {
  const [plans, tasks] = await Promise.all([
    db.study_plans.toArray(),
    db.study_tasks.toArray(),
  ]);
  const planByUuid = new Map(plans.map((p) => [p.client_uuid, p]));
  const planByServerId = new Map(
    plans.filter((p) => p.server_id != null).map((p) => [p.server_id!, p]),
  );
  const today = localDateISO();
  const active = tasks.filter((t) => !t.deleted_at && t.status !== "archived");

  const items = active
    .filter((t) => t.scheduled_date >= start && t.scheduled_date <= end)
    .sort(
      (a, b) =>
        a.scheduled_date.localeCompare(b.scheduled_date) ||
        (a.planned_start_time || "99:99").localeCompare(b.planned_start_time || "99:99") ||
        a.local_id - b.local_id,
    )
    .map((t) => toTaskViewModel(t, planByUuid, planByServerId, today));

  const seenUuids = new Set<string>();
  const backlogRows: LocalStudyTask[] = [];
  for (const t of active) {
    if (t.status !== "todo") continue;
    const isOverdueTodo = t.scheduled_date < start;
    const isUnscheduledWindowTodo =
      t.scheduled_date >= start &&
      t.scheduled_date <= end &&
      t.plan_client_uuid == null &&
      t.plan_server_id == null &&
      !t.planned_start_time;
    if ((isOverdueTodo || isUnscheduledWindowTodo) && !seenUuids.has(t.client_uuid)) {
      seenUuids.add(t.client_uuid);
      backlogRows.push(t);
    }
  }
  const backlog = backlogRows
    .map((t) => toTaskViewModel(t, planByUuid, planByServerId, today))
    .sort((a, b) => a.scheduled_date.localeCompare(b.scheduled_date) || a.id - b.id);

  return { items, backlog };
}

export async function getCurrentFocusLocalWithMeta(
  db: CampusLocalDB,
  nowMs: number = Date.now(),
): Promise<{ session: FocusViewModel | null; stale_truncated: boolean; stale_minutes: number | null }> {
  const [sessions, tasks] = await Promise.all([
    db.focus_sessions.toArray(),
    db.study_tasks.toArray(),
  ]);
  const active = sessions
    .filter((s) => s.status === "running" || s.status === "paused")
    .sort((a, b) => b.started_at.localeCompare(a.started_at));
  if (active.length === 0) {
    return { session: null, stale_truncated: false, stale_minutes: null };
  }
  const latest = active[0];
  if (latest.status === "running" && latest.last_resumed_at) {
    const startMs = Date.parse(toUtcIso(latest.last_resumed_at));
    const staleLimitSec = computeFocusStaleLimitSeconds(latest.target_minutes);
    if (!Number.isNaN(startMs) && nowMs - startMs > staleLimitSec * 1000) {
      await transitionFocusLocal(db, latest.client_uuid, "finish", { nowMs });
      return {
        session: null,
        stale_truncated: true,
        stale_minutes: Math.round(staleLimitSec / 60),
      };
    }
  }
  const taskMap = new Map(tasks.map((t) => [t.client_uuid, t]));
  const taskByServerId = new Map(
    tasks.filter((t) => t.server_id != null).map((t) => [t.server_id!, t]),
  );
  return {
    session: toFocusViewModel(latest, taskMap, taskByServerId),
    stale_truncated: false,
    stale_minutes: null,
  };
}

export async function getCurrentFocusLocal(
  db: CampusLocalDB,
  nowMs: number = Date.now(),
): Promise<FocusViewModel | null> {
  const res = await getCurrentFocusLocalWithMeta(db, nowMs);
  return res.session;
}

export async function getSummaryLocal(
  db: CampusLocalDB,
  start: string,
  end: string,
): Promise<Summary> {
  const [plans, tasks, sessions, checkins] = await Promise.all([
    db.study_plans.toArray(),
    db.study_tasks.toArray(),
    db.focus_sessions.toArray(),
    db.daily_checkins.toArray(),
  ]);
  const activePlans = plans.filter((p) => !p.deleted_at && p.status === "active");
  const activeTasks = tasks.filter((t) => !t.deleted_at);
  const checkinSet = new Set(checkins.map((c) => c.local_date));

  const dayMap = new Map<string, { focus_seconds: number; tasks_done: number; checked_in: boolean }>();
  let dayCursor = start;
  let guard = 0;
  while (dayCursor <= end && guard < 400) {
    dayMap.set(dayCursor, {
      focus_seconds: 0,
      tasks_done: 0,
      checked_in: checkinSet.has(dayCursor),
    });
    dayCursor = addBizDays(dayCursor, 1);
    guard += 1;
  }

  let totalFocus = 0;
  let fullPomodoros = 0;
  for (const s of sessions) {
    const dayKey = localDateISO(new Date(s.started_at));
    if (dayKey >= start && dayKey <= end) {
      const secs = computeFocusMetrics(s).accumulated_seconds;
      totalFocus += secs;
      if (s.status === "completed") fullPomodoros += 1;
      const entry = dayMap.get(dayKey);
      if (entry) entry.focus_seconds += secs;
    }
  }

  let totalDone = 0;
  for (const t of activeTasks) {
    if (t.status === "done") {
      const doneDay = t.completed_at ? localDateISO(new Date(t.completed_at)) : t.scheduled_date;
      if (doneDay >= start && doneDay <= end) {
        totalDone += 1;
        const entry = dayMap.get(doneDay);
        if (entry) entry.tasks_done += 1;
      }
    }
  }

  let streak = 0;
  const cursorDt = new Date();
  while (checkinSet.has(localDateISO(cursorDt))) {
    streak += 1;
    cursorDt.setDate(cursorDt.getDate() - 1);
  }

  const days = Array.from(dayMap.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([date, stats]) => ({ date, ...stats }));

  return {
    start,
    end,
    days,
    totals: {
      focus_seconds: totalFocus,
      tasks_done: totalDone,
      full_pomodoros: fullPomodoros,
      checkin_days: days.filter((d) => d.checked_in).length,
      todo_tasks: activeTasks.filter((t) => t.status === "todo").length,
      active_plans: activePlans.length,
    },
    streak,
  };
}

export async function getTodayLocal(
  db: CampusLocalDB,
  date: string = localDateISO(),
): Promise<TodayResponse> {
  const [plans, allTasks, focus, checkinRow, summary] = await Promise.all([
    getPlansLocal(db),
    db.study_tasks.toArray(),
    getCurrentFocusLocal(db),
    db.daily_checkins.get(date),
    getSummaryLocal(db, date, date),
  ]);
  const rawPlans = await db.study_plans.toArray();
  const planByUuid = new Map(rawPlans.map((p) => [p.client_uuid, p]));
  const planByServerId = new Map(
    rawPlans.filter((p) => p.server_id != null).map((p) => [p.server_id!, p]),
  );

  const activeTasks = allTasks.filter((t) => !t.deleted_at && t.status !== "archived");
  const todayTasks = activeTasks
    .filter((t) => t.scheduled_date === date)
    .sort(
      (a, b) =>
        (a.planned_start_time || "99:99").localeCompare(b.planned_start_time || "99:99") ||
        a.local_id - b.local_id,
    )
    .map((t) => toTaskViewModel(t, planByUuid, planByServerId, date));

  const unplanned = activeTasks
    .filter((t) => t.scheduled_date < date && t.status === "todo")
    .sort((a, b) => a.scheduled_date.localeCompare(b.scheduled_date) || a.local_id - b.local_id)
    .map((t) => toTaskViewModel(t, planByUuid, planByServerId, date));

  const { startUtcMs, endUtcMs } = deadlineWindowUtcBounds(date);
  const deadlines = activeTasks
    .filter((t) => {
      if (t.status !== "todo" || t.kind !== "deadline" || !t.due_at) return false;
      const dueMs = Date.parse(toUtcIso(t.due_at));
      return !Number.isNaN(dueMs) && dueMs >= startUtcMs && dueMs < endUtcMs;
    })
    .sort(
      (a, b) =>
        Date.parse(toUtcIso(a.due_at!)) - Date.parse(toUtcIso(b.due_at!)) ||
        a.local_id - b.local_id,
    )
    .map((t) => toTaskViewModel(t, planByUuid, planByServerId, date));

  return {
    date,
    weekday: weekdayLabel(date),
    tasks: todayTasks,
    unplanned,
    deadlines,
    plans: plans.filter((p) => p.status === "active"),
    focus,
    checkin: checkinRow ? toCheckinViewModel(checkinRow) : null,
    summary,
  };
}

export async function getInsightsLocal(
  db: CampusLocalDB,
  start: string,
  end: string,
): Promise<{
  summary: Summary;
  sessions: {
    id: number;
    status: string;
    target_minutes: number;
    accumulated_seconds: number;
    local_start: string;
    task_title: string | null;
  }[];
  notes: { id: number; local_date: string; note: string }[];
}> {
  const [summary, rawSessions, checkins] = await Promise.all([
    getSummaryLocal(db, start, end),
    db.focus_sessions.toArray(),
    db.daily_checkins.toArray(),
  ]);
  const sessions = rawSessions
    .sort((a, b) => b.started_at.localeCompare(a.started_at))
    .slice(0, 30)
    .map((s) => ({
      id: s.server_id ?? s.local_id,
      status: s.status,
      target_minutes: s.target_minutes,
      accumulated_seconds: computeFocusMetrics(s).accumulated_seconds,
      local_start: s.started_at,
      task_title: s.task_title,
    }));
  const notes = checkins
    .filter((c) => Boolean(c.note))
    .sort((a, b) => b.local_date.localeCompare(a.local_date))
    .map((c, idx) => ({
      id: c.server_id ?? -(idx + 1),
      local_date: c.local_date,
      note: c.note,
    }));
  return { summary, sessions, notes };
}

/* ---------- Read-Only Snapshots & Write-Through Caching ---------- */

export async function saveSnapshot(
  db: CampusLocalDB,
  cacheKey: string,
  data: unknown,
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<void> {
  const uid = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, uid, epoch);
  const plainData = toPlainClone(data);
  await db.transaction("rw", [db.cached_snapshots, db.sync_meta], async () => {
    await assertWriteGate(db, uid, epoch);
    await db.cached_snapshots.put({
      cache_key: cacheKey,
      updated_at: new Date().toISOString(),
      data: plainData,
    });
  });
}

export async function getSnapshot<T>(
  db: CampusLocalDB,
  cacheKey: string,
): Promise<{ data: T; updated_at: string } | null> {
  const row = await db.cached_snapshots.get(cacheKey);
  if (!row) return null;
  return { data: row.data as T, updated_at: row.updated_at };
}

export async function cachePlansFromRest(
  db: CampusLocalDB,
  plans: Plan[],
  userId: number,
  epoch: number,
): Promise<void> {
  await db.transaction("rw", [db.study_plans, db.sync_meta], async () => {
    await assertWriteGate(db, userId, epoch);
    const nowIso = new Date().toISOString();
    for (const p of plans) {
      if (!Number.isFinite(p.id) || p.id <= 0) continue;
      const existing = await db.study_plans.where("server_id").equals(p.id).first();
      if (existing && existing.local_pending > 0) continue;
      const clientUuid = existing?.client_uuid ?? `legacy:study_plan:${p.id}`;
      await db.study_plans.put({
        client_uuid: clientUuid,
        server_id: p.id,
        local_id: existing?.local_id ?? p.id,
        title: p.title,
        goal: p.goal,
        start_date: p.start_date,
        end_date: p.end_date,
        daily_minutes: p.daily_minutes,
        status: p.status === "archived" ? "archived" : "active",
        version: p.version,
        sync_seq: existing?.sync_seq ?? 0,
        deleted_at: null,
        created_at: existing?.created_at ?? nowIso,
        updated_at: nowIso,
        local_pending: 0,
      });
    }
  });
}

export async function cacheTasksFromRest(
  db: CampusLocalDB,
  tasks: Task[],
  userId: number,
  epoch: number,
): Promise<void> {
  await db.transaction(
    "rw",
    [db.study_tasks, db.study_plans, db.sync_meta],
    async () => {
      await assertWriteGate(db, userId, epoch);
      const nowIso = new Date().toISOString();
      const plans = await db.study_plans.toArray();
      const planByServerId = new Map(
        plans.filter((p) => p.server_id != null).map((p) => [p.server_id!, p]),
      );

      for (const t of tasks) {
        if (!Number.isFinite(t.id) || t.id <= 0) continue;
        const existing = await db.study_tasks.where("server_id").equals(t.id).first();
        if (existing && existing.local_pending > 0) continue;
        const linkedPlan = t.plan_id != null ? planByServerId.get(t.plan_id) : undefined;
        await db.study_tasks.put({
          client_uuid: existing?.client_uuid ?? `legacy:study_task:${t.id}`,
          server_id: t.id,
          local_id: existing?.local_id ?? t.id,
          plan_client_uuid: linkedPlan?.client_uuid ?? existing?.plan_client_uuid ?? null,
          plan_server_id: t.plan_id ?? null,
          title: t.title,
          scheduled_date: t.scheduled_date,
          planned_start_time: t.planned_start_time,
          estimated_minutes: t.estimated_minutes,
          priority: t.priority,
          status: t.status,
          kind: t.kind ?? existing?.kind ?? "task",
          due_at: t.due_at !== undefined ? t.due_at : (existing?.due_at ?? null),
          completed_at: t.completed_at,
          version: t.version,
          sync_seq: existing?.sync_seq ?? 0,
          deleted_at: null,
          created_at: existing?.created_at ?? nowIso,
          updated_at: nowIso,
          local_pending: 0,
        });
      }
    },
  );
}

export async function cacheFocusFromRest(
  db: CampusLocalDB,
  session: FocusSession | null,
  userId: number,
  epoch: number,
): Promise<void> {
  if (!session || !Number.isFinite(session.id) || session.id <= 0) return;
  await db.transaction(
    "rw",
    [db.focus_sessions, db.study_tasks, db.sync_meta],
    async () => {
      await assertWriteGate(db, userId, epoch);
      const realUuid =
        typeof session.client_uuid === "string" &&
        session.client_uuid.trim() !== "" &&
        !session.client_uuid.startsWith("legacy:")
          ? session.client_uuid.trim()
          : null;

      let existing: LocalFocusSession | undefined;
      if (realUuid) {
        existing = await db.focus_sessions.get(realUuid);
      }
      if (!existing) {
        existing = await db.focus_sessions.where("server_id").equals(session.id).first();
      }
      if (existing && existing.local_pending > 0) return;

      const targetUuid =
        realUuid ?? existing?.client_uuid ?? `legacy:focus_session:${session.id}`;
      // 若从 legacy:<id> 迁移至真实 client_uuid，原子删除旧键防孤儿重复
      if (existing && existing.client_uuid !== targetUuid) {
        await db.focus_sessions.delete(existing.client_uuid);
      }

      const linkedTask =
        session.task?.id != null
          ? await db.study_tasks.where("server_id").equals(session.task.id).first()
          : undefined;
      const target = normalizeFocusTargetMinutes(session.target_minutes, 25);
      const cap = target * 60;

      let nextIntervals: LocalFocusInterval[] = [...(existing?.intervals ?? [])];
      let nextLastResumedAt: string | null = null;

      if (session.status === "running") {
        const t0Raw = session.last_resumed_at ?? existing?.last_resumed_at ?? null;
        const t2Raw = session.server_now ?? null;
        if (t0Raw && t2Raw) {
          const t0Iso = toUtcIso(t0Raw);
          const t2Iso = toUtcIso(t2Raw);
          const t0Ms = Date.parse(t0Iso);
          const t2Ms = Date.parse(t2Iso);
          if (!Number.isNaN(t0Ms) && !Number.isNaN(t2Ms) && t2Ms >= t0Ms) {
            let matchIdx = -1;
            if (nextIntervals.length > 0) {
              const last = nextIntervals[nextIntervals.length - 1];
              const lastStartMs = Date.parse(toUtcIso(last.start_at));
              const lastEndMs = Date.parse(toUtcIso(last.end_at));
              const existingResumedMs = existing?.last_resumed_at
                ? Date.parse(toUtcIso(existing.last_resumed_at))
                : NaN;
              const isMatchingOpenPlaceholder =
                isOpenPlaceholder(last) && !Number.isNaN(lastStartMs) && lastStartMs === t0Ms;
              const isMatchingActiveUnclosedTail =
                !Number.isNaN(lastStartMs) &&
                !Number.isNaN(lastEndMs) &&
                !Number.isNaN(existingResumedMs) &&
                lastStartMs === t0Ms &&
                existingResumedMs >= t0Ms &&
                lastEndMs <= existingResumedMs;
              if (isMatchingOpenPlaceholder || isMatchingActiveUnclosedTail) {
                matchIdx = nextIntervals.length - 1;
              }
            }
            const priorClosedFloor = nextIntervals.reduce((sum, iv, idx) => {
              if (idx === matchIdx) return sum;
              return sum + floorIntervalSeconds(iv);
            }, 0);
            const remCap = Math.max(0, cap - priorClosedFloor);
            const cutoffMs = Math.min(t2Ms, t0Ms + remCap * 1000);
            const cutoffIso = new Date(cutoffMs).toISOString();
            if (matchIdx >= 0) {
              nextIntervals[matchIdx] = {
                start_at: nextIntervals[matchIdx].start_at,
                end_at: cutoffIso,
              };
            } else if (cutoffMs > t0Ms && nextIntervals.length < 64) {
              nextIntervals.push({ start_at: t0Iso, end_at: cutoffIso });
            }
          }
          nextLastResumedAt = t2Iso;
        } else {
          nextLastResumedAt = t2Raw ? toUtcIso(t2Raw) : (t0Raw ? toUtcIso(t0Raw) : null);
        }
      } else {
        // 非 running 终态/暂停态：保留既有闭合区间，清理尾部空占位
        nextIntervals = nextIntervals.filter((iv) => !isOpenPlaceholder(iv));
        nextLastResumedAt = null;
      }

      await db.focus_sessions.put({
        client_uuid: targetUuid,
        server_id: session.id,
        local_id: existing?.local_id ?? session.id,
        task_client_uuid: linkedTask?.client_uuid ?? existing?.task_client_uuid ?? null,
        task_server_id: session.task?.id ?? null,
        task_title: session.task?.title ?? existing?.task_title ?? null,
        status: session.status,
        target_minutes: target,
        started_at: session.started_at,
        ended_at: session.ended_at,
        last_resumed_at: nextLastResumedAt,
        accumulated_seconds: session.accumulated_seconds,
        intervals: nextIntervals,
        version: session.version,
        sync_seq: existing?.sync_seq ?? 0,
        created_at: existing?.created_at ?? session.started_at,
        local_pending: 0,
      });
    },
  );
}

export async function cacheTodayFromRest(
  db: CampusLocalDB,
  today: TodayResponse,
  userId: number,
  epoch: number,
): Promise<void> {
  await cachePlansFromRest(db, today.plans, userId, epoch);
  const dedupTasks = new Map<number, Task>();
  for (const t of [...today.tasks, ...today.unplanned, ...(today.deadlines ?? [])]) {
    if (Number.isFinite(t.id) && t.id > 0) {
      dedupTasks.set(t.id, t);
    }
  }
  await cacheTasksFromRest(db, Array.from(dedupTasks.values()), userId, epoch);
  await cacheFocusFromRest(db, today.focus, userId, epoch);
  if (today.checkin) {
    await db.transaction("rw", [db.daily_checkins, db.sync_meta], async () => {
      await assertWriteGate(db, userId, epoch);
      const existing = await db.daily_checkins.get(today.checkin!.local_date);
      if (existing && existing.local_pending > 0) return;
      await db.daily_checkins.put({
        local_date: today.checkin!.local_date,
        client_uuid:
          existing?.client_uuid ?? `legacy:daily_checkin:${today.checkin!.id}`,
        server_id: today.checkin!.id,
        note: today.checkin!.note,
        share_note: today.checkin!.share_note,
        sync_seq: existing?.sync_seq ?? 0,
        created_at: today.checkin!.created_at,
        local_pending: 0,
      });
    });
  }
}
