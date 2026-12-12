import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ElMessage } from "element-plus";
import {
  applyPullPage,
  pullSince,
  reconcileReconcilingOps,
  startSyncForUser,
  syncNow,
} from "../syncEngine";
import {
  checkinTodayLocal,
  createPlanLocal,
  createTaskLocal,
  deletePlanLocal,
  localDateISO,
  updateTaskLocal,
} from "../repository";
import { getConflicts, getRuntimeAuthEpoch } from "../db";
import { uuidv7 } from "../uuidv7";
import { MockSyncServer } from "./mockSyncServer";
import { cleanupOfflineTestEnv, setNavigatorOnline, trackTestUserId } from "./testHelpers";

const studentUser = {
  id: 1,
  username: "stu1",
  role: "student" as const,
  display_name: "Stu 1",
  department: "CS",
  grade: "2023",
};

describe("h3: Direct 200 terminal states, conflict resolution & 5-rule atomic pull", () => {
  afterEach(async () => {
    vi.restoreAllMocks();
    await cleanupOfflineTestEnv([1]);
  });

  it("handles conflict_server_won, rejected codes, checkin merged & plan delete selective child unlink", async () => {
    trackTestUserId(1);
    const server = new MockSyncServer();
    server.installOnGlobalFetch();
    setNavigatorOnline(true);

    // Seed server plan + 2 server tasks before sync
    const p = server.seedPlan(1, { title: "ServerPlan", start_date: "2026-11-24", end_date: "2026-11-28" });
    const tKeepPending = server.seedTask(1, { title: "KeepPendingTask", plan_id: p.id, scheduled_date: "2026-11-24" });
    const tUnlink = server.seedTask(1, { title: "CleanChildTask", plan_id: p.id, scheduled_date: "2026-11-24" });

    const db = (await startSyncForUser(studentUser))!;
    await syncNow();

    // Concurrent server edit creates v2 on tUnlink with newer updated_at
    server.bumpTaskOnOtherDevice(1, tUnlink.client_uuid, {
      title: "Server Won Title v2",
    });

    // Client edits tUnlink based on v1 -> conflict_server_won
    const warnSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);
    await db.study_tasks.update(tUnlink.client_uuid, { version: 1 });
    await updateTaskLocal(db, tUnlink.client_uuid, { title: "Client Stale Edit" });
    await syncNow();

    const updatedLocal = await db.study_tasks.get(tUnlink.client_uuid);
    expect(updatedLocal?.title).toBe("Server Won Title v2");
    expect(updatedLocal?.version).toBe(2);
    expect(warnSpy).toHaveBeenCalled();
    const conflicts = await getConflicts(db);
    expect(conflicts.some((c) => c.reason === "conflict_server_won" && c.unread)).toBe(true);

    // Client deletes plan AND keeps pending upsert on child task tKeepPending -> selective local unlink
    await updateTaskLocal(db, tKeepPending.client_uuid, { title: "Edit Before Plan Delete" });
    await deletePlanLocal(db, p.client_uuid);
    expect((await db.study_tasks.get(tUnlink.client_uuid))?.plan_client_uuid).toBeNull();
    expect((await db.study_tasks.get(tKeepPending.client_uuid))?.plan_client_uuid).toBe(p.client_uuid);
    await syncNow();

    // Also explicitly verify PLAN_DELETED rejection when attaching/creating a task referencing a deleted server plan
    const pRemoteDel = server.seedPlan(1, { title: "RemoteDelPlan", start_date: "2026-11-24", end_date: "2026-11-28" });
    await syncNow();
    server.bumpPlanOnOtherDevice(1, pRemoteDel.client_uuid, { deleted_at: new Date().toISOString() });
    await createTaskLocal(db, {
      title: "TaskOnDeletedPlan",
      plan_client_uuid: pRemoteDel.client_uuid,
      scheduled_date: "2026-11-24",
    });
    await syncNow();

    const allConflicts = await getConflicts(db);
    expect(allConflicts.some((c) => c.reason === "PLAN_DELETED")).toBe(true);

    // Checkin merged
    server.seedCheckin(1, {
      client_uuid: "server-checkin-uuid",
      local_date: localDateISO(),
      note: "Earlier note",
      share_note: false,
    });
    await checkinTodayLocal(db, { note: "Updated note", share_note: true });
    await syncNow();
    const localCheckin = await db.daily_checkins.get(localDateISO());
    expect(localCheckin?.client_uuid).toBe("server-checkin-uuid");
    expect(localCheckin?.note).toBe("Updated note");
  });

  it("enforces Q3 5-rule pull: pending protection, remote delete tombstone, out-of-order FK backfill, atomic page rollback & empty page cursor preservation", async () => {
    trackTestUserId(1);
    const server = new MockSyncServer();
    server.installOnGlobalFetch();
    setNavigatorOnline(true);

    const db = (await startSyncForUser(studentUser))!;
    await syncNow();

    // 1. Local pending + remote update preserves local edit & original base_version
    const localTask = await createTaskLocal(db, { title: "Local Optimistic", scheduled_date: "2026-11-24" });
    await db.study_tasks.update(localTask.client_uuid!, { version: 1, server_id: 500 });
    await db.sync_outbox.clear();
    await db.sync_outbox.add({
      op_id: uuidv7(),
      entity: "study_task",
      client_uuid: localTask.client_uuid!,
      action: "upsert",
      base_version: 1,
      client_updated_at: "2026-11-24T08:00:00Z",
      payload: { title: "Local Optimistic" },
      status: "pending",
      attempt_count: 0,
      retry_count: 0,
      next_retry_at: 0,
      last_error: null,
      created_at: "2026-11-24T08:00:00Z",
      entity_title: "Local Optimistic",
      reconcile_sync_seq: null,
    });

    await applyPullPage(db, 1, getRuntimeAuthEpoch(), {
      items: [
        {
          entity: "study_task",
          client_uuid: localTask.client_uuid!,
          server_id: 500,
          version: 3,
          sync_seq: 10,
          deleted: false,
          payload: {
            title: "Remote Update Must Not Overwrite Pending",
            scheduled_date: "2026-11-24",
            planned_start_time: null,
            estimated_minutes: 25,
            priority: "normal",
            status: "todo",
            kind: "task",
            due_at: null,
            plan_id: null,
            completed_at: null,
            created_at: "2026-11-24T00:00:00Z",
            updated_at: "2026-11-24T09:00:00Z",
          },
        },
      ],
      next_cursor: 10,
      has_more: false,
      next_entity: "study_task",
      next_id: 500,
    });
    expect((await db.study_tasks.get(localTask.client_uuid!))?.title).toBe("Local Optimistic");
    const untouchedOp = (await db.sync_outbox.toArray())[0];
    expect(untouchedOp.base_version).toBe(1);

    // 2. Local pending upsert + remote deleted: true -> immediate tombstone + non-silent conflict
    const warnSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);
    await applyPullPage(db, 1, getRuntimeAuthEpoch(), {
      items: [
        {
          entity: "study_task",
          client_uuid: localTask.client_uuid!,
          server_id: 500,
          version: 4,
          sync_seq: 11,
          deleted: true,
          deleted_at: "2026-11-24T10:00:00Z",
          payload: { title: "Remote Deleted" },
        },
      ],
      next_cursor: 11,
      has_more: false,
      next_entity: "study_task",
      next_id: 500,
    });
    expect((await db.study_tasks.get(localTask.client_uuid!))?.deleted_at).toBe("2026-11-24T10:00:00Z");
    expect(await db.sync_outbox.count()).toBe(0);
    expect(warnSpy).toHaveBeenCalled();

    // 3. Cross-page out-of-order FK backfill: page 1 has child task & focus BEFORE page 2 has plan
    const outPlanUuid = uuidv7();
    const outTaskUuid = uuidv7();
    const outFocusUuid = uuidv7();
    await applyPullPage(db, 1, getRuntimeAuthEpoch(), {
      items: [
        {
          entity: "study_task",
          client_uuid: outTaskUuid,
          server_id: 602,
          version: 1,
          sync_seq: 20,
          deleted: false,
          payload: {
            title: "Child Before Parent",
            scheduled_date: "2026-11-24",
            planned_start_time: null,
            estimated_minutes: 30,
            priority: "normal",
            status: "todo",
            kind: "task",
            due_at: null,
            plan_id: 601,
            completed_at: null,
            created_at: "2026-11-24T11:00:00Z",
            updated_at: "2026-11-24T11:00:00Z",
          },
        },
        {
          entity: "focus_session",
          client_uuid: outFocusUuid,
          server_id: 603,
          version: 1,
          sync_seq: 21,
          deleted: false,
          payload: {
            task_id: 602,
            status: "completed",
            target_minutes: 25,
            started_at: "2026-11-24T11:00:00Z",
            ended_at: "2026-11-24T11:25:00Z",
            accumulated_seconds: 1500,
            last_resumed_at: null,
            created_at: "2026-11-24T11:00:00Z",
            intervals: [{ start_at: "2026-11-24T11:00:00Z", end_at: "2026-11-24T11:25:00Z" }],
          },
        },
      ],
      next_cursor: 21,
      has_more: true,
      next_entity: "focus_session",
      next_id: 603,
    });
    expect((await db.study_tasks.get(outTaskUuid))?.plan_client_uuid).toBeNull();
    expect((await db.focus_sessions.get(outFocusUuid))?.task_client_uuid).toBe(outTaskUuid);

    await applyPullPage(db, 1, getRuntimeAuthEpoch(), {
      items: [
        {
          entity: "study_plan",
          client_uuid: outPlanUuid,
          server_id: 601,
          version: 1,
          sync_seq: 22,
          deleted: false,
          payload: {
            title: "Late Parent Plan",
            goal: "",
            start_date: "2026-11-24",
            end_date: "2026-11-30",
            daily_minutes: 60,
            status: "active",
            created_at: "2026-11-24T11:00:00Z",
            updated_at: "2026-11-24T11:00:00Z",
          },
        },
      ],
      next_cursor: 22,
      has_more: false,
      next_entity: "study_plan",
      next_id: 601,
    });
    expect((await db.study_tasks.get(outTaskUuid))?.plan_client_uuid).toBe(outPlanUuid);

    // 4. Empty page must NOT overwrite stored cursor_entity / cursor_id
    await applyPullPage(db, 1, getRuntimeAuthEpoch(), {
      items: [],
      next_cursor: 22,
      has_more: false,
    });
    expect((await db.sync_meta.get("cursor"))?.value).toBe(22);
    expect((await db.sync_meta.get("cursor_entity"))?.value).toBe("study_plan");
    expect((await db.sync_meta.get("cursor_id"))?.value).toBe(601);

    // 5. Mid-page transaction throw rolls back entire page AND leaves cursor unchanged
    const badPutSpy = vi
      .spyOn(db.daily_checkins, "put")
      .mockRejectedValueOnce(new Error("Simulated disk write fail"));
    const rollTaskUuid = uuidv7();
    await expect(
      applyPullPage(db, 1, getRuntimeAuthEpoch(), {
        items: [
          {
            entity: "study_task",
            client_uuid: rollTaskUuid,
            server_id: 700,
            version: 1,
            sync_seq: 30,
            deleted: false,
            payload: {
              title: "Rollback Task",
              scheduled_date: "2026-11-24",
              planned_start_time: null,
              estimated_minutes: 25,
              priority: "normal",
              status: "todo",
              kind: "task",
              due_at: null,
              plan_id: null,
              completed_at: null,
              created_at: "2026-11-24T12:00:00Z",
              updated_at: "2026-11-24T12:00:00Z",
            },
          },
          {
            entity: "daily_checkin",
            client_uuid: uuidv7(),
            server_id: 701,
            version: null,
            sync_seq: 31,
            deleted: false,
            payload: { local_date: "2026-11-24", note: "Boom", share_note: false },
          },
        ],
        next_cursor: 31,
        has_more: false,
        next_entity: "daily_checkin",
        next_id: 701,
      }),
    ).rejects.toThrow("Simulated disk write fail");
    badPutSpy.mockRestore();
    expect(await db.study_tasks.get(rollTaskUuid)).toBeUndefined();
    expect((await db.sync_meta.get("cursor"))?.value).toBe(22);

    // Keep createPlanLocal used check clean
    const createdPlan = await createPlanLocal(db, { title: "Local Cleanup" });
    expect(createdPlan.plan.id).toBeLessThan(0);
    await pullSince();
  });

  it("does not advance main cursor past unapplied items when multi-page reconciliation fails on page 2", async () => {
    trackTestUserId(1);
    setNavigatorOnline(true);
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ items: [], next_cursor: 1, has_more: false }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    ) as never;

    const db = (await startSyncForUser(studentUser))!;
    await syncNow();
    await db.sync_meta.put({ key: "cursor", value: 1 });

    const recUuid = uuidv7();
    const unrelatedUuid = uuidv7();
    await db.study_tasks.put({
      client_uuid: recUuid,
      server_id: 7001,
      local_id: 7001,
      plan_client_uuid: null,
      plan_server_id: null,
      title: "Reconciling Task",
      scheduled_date: "2026-11-24",
      planned_start_time: null,
      estimated_minutes: 25,
      priority: "normal",
      status: "todo",
      kind: "task",
      due_at: null,
      completed_at: null,
      version: 1,
      sync_seq: 1,
      deleted_at: null,
      created_at: "2026-11-24T08:00:00Z",
      updated_at: "2026-11-24T08:00:00Z",
      local_pending: 1,
    });
    await db.sync_outbox.add({
      op_id: uuidv7(),
      entity: "study_task",
      client_uuid: recUuid,
      action: "upsert",
      base_version: 1,
      client_updated_at: "2026-11-24T08:00:00Z",
      payload: { title: "Reconciling Task" },
      status: "reconciling",
      attempt_count: 1,
      retry_count: 0,
      next_retry_at: 0,
      last_error: null,
      created_at: "2026-11-24T08:00:00Z",
      entity_title: "Reconciling Task",
      reconcile_sync_seq: 5,
    });

    let failSecondPage = true;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), "http://localhost");
      const cursor = Number(url.searchParams.get("cursor") ?? "-1");
      if (cursor < 6) {
        return new Response(
          JSON.stringify({
            items: [
              {
                entity: "study_task",
                client_uuid: recUuid,
                server_id: 7001,
                version: 2,
                sync_seq: 5,
                deleted: false,
                payload: {
                  title: "Reconciling Task",
                  scheduled_date: "2026-11-24",
                  planned_start_time: null,
                  estimated_minutes: 25,
                  priority: "normal",
                  status: "todo",
                  kind: "task",
                  due_at: null,
                  plan_id: null,
                  completed_at: null,
                  created_at: "2026-11-24T08:00:00Z",
                  updated_at: "2026-11-24T08:01:00Z",
                },
              },
            ],
            next_cursor: 6,
            has_more: true,
            next_entity: "study_task",
            next_id: 7001,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (failSecondPage) {
        throw new TypeError("Failed to fetch page 2");
      }
      return new Response(
        JSON.stringify({
          items: [
            {
              entity: "study_task",
              client_uuid: unrelatedUuid,
              server_id: 7002,
              version: 1,
              sync_seq: 8,
              deleted: false,
              payload: {
                title: "Page 2 Unrelated Task",
                scheduled_date: "2026-11-24",
                planned_start_time: null,
                estimated_minutes: 30,
                priority: "normal",
                status: "todo",
                kind: "task",
                due_at: null,
                plan_id: null,
                completed_at: null,
                created_at: "2026-11-24T08:02:00Z",
                updated_at: "2026-11-24T08:02:00Z",
              },
            },
          ],
          next_cursor: 8,
          has_more: false,
          next_entity: "study_task",
          next_id: 7002,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }) as never;

    await reconcileReconcilingOps(db, 1, getRuntimeAuthEpoch());
    expect((await db.sync_meta.get("cursor"))?.value).toBe(1);
    expect(await db.study_tasks.get(unrelatedUuid)).toBeUndefined();
    expect(await db.sync_outbox.where("status").equals("reconciling").count()).toBe(1);

    // Recovery retry pulls page 1 + page 2 atomically and advances cursor
    failSecondPage = false;
    setNavigatorOnline(true);
    await reconcileReconcilingOps(db, 1, getRuntimeAuthEpoch());
    expect((await db.study_tasks.get(unrelatedUuid))?.title).toBe("Page 2 Unrelated Task");
    expect((await db.sync_meta.get("cursor"))?.value).toBe(8);
    expect(await db.sync_outbox.where("status").equals("reconciling").count()).toBe(0);
  });

  it("preserves a newer unsent local edit and its base_version when replay comparison finds server mismatch", async () => {
    trackTestUserId(1);
    setNavigatorOnline(true);
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ items: [], next_cursor: 1, has_more: false }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    ) as never;

    const db = (await startSyncForUser(studentUser))!;
    await syncNow();

    const warnSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);
    const taskUuid = uuidv7();
    await db.study_tasks.put({
      client_uuid: taskUuid,
      server_id: 50,
      local_id: 50,
      plan_client_uuid: null,
      plan_server_id: null,
      title: "Newer Local Edit",
      scheduled_date: "2026-11-24",
      planned_start_time: null,
      estimated_minutes: 25,
      priority: "normal",
      status: "todo",
      kind: "task",
      due_at: null,
      completed_at: null,
      version: 1,
      sync_seq: 1,
      deleted_at: null,
      created_at: "2026-11-24T08:00:00Z",
      updated_at: "2026-11-24T08:05:00Z",
      local_pending: 1,
    });
    await db.sync_outbox.add({
      op_id: uuidv7(),
      entity: "study_task",
      client_uuid: taskUuid,
      action: "upsert",
      base_version: 1,
      client_updated_at: "2026-11-24T08:01:00Z",
      payload: { title: "Old Stale Edit" },
      status: "reconciling",
      attempt_count: 1,
      retry_count: 0,
      next_retry_at: 0,
      last_error: null,
      created_at: "2026-11-24T08:01:00Z",
      entity_title: "Old Stale Edit",
      reconcile_sync_seq: 4,
    });
    await db.sync_outbox.add({
      op_id: uuidv7(),
      entity: "study_task",
      client_uuid: taskUuid,
      action: "upsert",
      base_version: 1,
      client_updated_at: "2026-11-24T08:05:00Z",
      payload: { title: "Newer Local Edit" },
      status: "pending",
      attempt_count: 0,
      retry_count: 0,
      next_retry_at: 0,
      last_error: null,
      created_at: "2026-11-24T08:05:00Z",
      entity_title: "Newer Local Edit",
      reconcile_sync_seq: null,
    });

    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          items: [
            {
              entity: "study_task",
              client_uuid: taskUuid,
              server_id: 50,
              version: 2,
              sync_seq: 6,
              deleted: false,
              payload: {
                title: "Server Won",
                scheduled_date: "2026-11-24",
                planned_start_time: null,
                estimated_minutes: 25,
                priority: "normal",
                status: "todo",
                kind: "task",
                due_at: null,
                plan_id: null,
                completed_at: null,
                created_at: "2026-11-24T08:00:00Z",
                updated_at: "2026-11-24T08:03:00Z",
              },
            },
          ],
          next_cursor: 6,
          has_more: false,
          next_entity: "study_task",
          next_id: 50,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    ) as never;

    await reconcileReconcilingOps(db, 1, getRuntimeAuthEpoch());

    const local = await db.study_tasks.get(taskUuid);
    const pending = await db.sync_outbox.where("status").equals("pending").toArray();
    const reconcilingLeft = await db.sync_outbox.where("status").equals("reconciling").count();
    const conflicts = await getConflicts(db);

    expect(local?.title).toBe("Newer Local Edit");
    expect(local?.local_pending).toBe(1);
    expect(pending).toHaveLength(1);
    expect(pending[0].payload.title).toBe("Newer Local Edit");
    expect(pending[0].base_version).toBe(1);
    expect(reconcilingLeft).toBe(0);
    expect(
      conflicts.some(
        (c) =>
          c.reason === "conflict_server_won_replay" &&
          (c.server_payload as { title?: string } | null)?.title === "Server Won",
      ),
    ).toBe(true);
    expect(warnSpy).toHaveBeenCalled();
  });
});
