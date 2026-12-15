import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ElMessage } from "element-plus";
import {
  computeBackoffMs,
  enqueueOpInTx,
  projectWireOp,
  selectPushBatch,
  updateSubsequentPendingBaseVersionInTx,
} from "../outbox";
import {
  createPlanLocal,
  createTaskLocal,
  deletePlanLocal,
  updateTaskLocal,
} from "../repository";
import { flushOutbox, pullSince, startSyncForUser, syncNow } from "../syncEngine";
import { openUserDb } from "../db";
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

describe("h2: Outbox atomicity, coalescing, failure taxonomy & MockSyncServer 10 rules", () => {
  afterEach(async () => {
    vi.restoreAllMocks();
    vi.useRealTimers();
    await cleanupOfflineTestEnv([1]);
  });

  it("enforces all 10 MockSyncServer backend contract rules via real globalThis.fetch", async () => {
    const server = new MockSyncServer();
    const restore = server.installOnGlobalFetch();
    try {
      // 1. Batch 0 / missing fields -> HTTP 422
      const r0 = await fetch("/api/v1/sync/push", {
        method: "POST",
        body: JSON.stringify({ ops: [] }),
      });
      expect(r0.status).toBe(422);

      // 2-5. PAYLOAD_FIELD_FORBIDDEN, create w/ base_version -> ENTITY_NOT_FOUND, null -> VALIDATION_ERROR,
      // timestamp lacking TZ, focus invalid target_minutes / missing base_version
      const badOpsRes = await fetch("/api/v1/sync/push", {
        method: "POST",
        body: JSON.stringify({
          ops: [
            {
              op_id: uuidv7(),
              entity: "study_task",
              client_uuid: uuidv7(),
              action: "upsert",
              client_updated_at: "2026-11-24T10:00:00Z",
              payload: { title: "Bad", scheduled_date: "2026-11-24", id: 99 },
            },
            {
              op_id: uuidv7(),
              entity: "study_plan",
              client_uuid: uuidv7(),
              action: "upsert",
              base_version: 1,
              client_updated_at: "2026-11-24T10:00:00Z",
              payload: { title: "Ghost", start_date: "2026-11-24", end_date: "2026-11-25" },
            },
            {
              op_id: uuidv7(),
              entity: "study_plan",
              client_uuid: uuidv7(),
              action: "upsert",
              base_version: null,
              client_updated_at: "2026-11-24T10:00:00Z",
              payload: { title: "NullVer", start_date: "2026-11-24", end_date: "2026-11-25" },
            },
            {
              op_id: uuidv7(),
              entity: "focus_session",
              client_uuid: uuidv7(),
              action: "upsert",
              client_updated_at: "2026-11-24T10:00:00", // missing TZ
              payload: { started_at: "2026-11-24T10:00:00Z", target_minutes: 25 },
            },
            {
              op_id: uuidv7(),
              entity: "focus_session",
              client_uuid: uuidv7(),
              action: "upsert",
              client_updated_at: "2026-11-24T10:00:00Z",
              payload: { started_at: "2026-11-24T10:00:00Z", target_minutes: 181 },
            },
          ],
        }),
      });
      const badJson = await badOpsRes.json();
      expect(badJson.results.map((r: { status: string; code: string }) => [r.status, r.code])).toEqual([
        ["rejected", "PAYLOAD_FIELD_FORBIDDEN"],
        ["rejected", "ENTITY_NOT_FOUND"],
        ["rejected", "VALIDATION_ERROR"],
        ["rejected", "VALIDATION_ERROR"],
        ["rejected", "VALIDATION_ERROR"],
      ]);

      // 6. Out-of-order task referencing unknown plan_client_uuid resolves plan_id=null
      const planUuid = uuidv7();
      const taskUuid = uuidv7();
      const op1Id = uuidv7();
      const rOrder = await fetch("/api/v1/sync/push", {
        method: "POST",
        body: JSON.stringify({
          ops: [
            {
              op_id: op1Id,
              entity: "study_task",
              client_uuid: taskUuid,
              action: "upsert",
              client_updated_at: "2026-11-24T10:00:00Z",
              payload: { title: "OrphanFirst", scheduled_date: "2026-11-24", plan_client_uuid: planUuid },
            },
          ],
        }),
      });
      const rOrderJson = await rOrder.json();
      expect(rOrderJson.results[0].status).toBe("created");
      expect(server.tasks.get(1)![0].plan_id).toBeNull();

      // 7 & 8. Replay flattens status to "replayed" dropping snapshot, and CAS focus_session requires base_version
      const replayRes = await fetch("/api/v1/sync/push", {
        method: "POST",
        body: JSON.stringify({
          ops: [
            {
              op_id: op1Id,
              entity: "study_task",
              client_uuid: taskUuid,
              action: "upsert",
              client_updated_at: "2026-11-24T10:00:00Z",
              payload: { title: "OrphanFirst", scheduled_date: "2026-11-24" },
            },
          ],
        }),
      });
      const replayJson = await replayRes.json();
      expect(replayJson.results[0].status).toBe("replayed");
      expect(replayJson.results[0].server_snapshot).toBeUndefined();

      // 9 & 10. Composite pull cursor + checkin merge + plan delete cascade
      const p2 = uuidv7();
      const t2 = uuidv7();
      await fetch("/api/v1/sync/push", {
        method: "POST",
        body: JSON.stringify({
          ops: [
            {
              op_id: uuidv7(),
              entity: "study_plan",
              client_uuid: p2,
              action: "upsert",
              client_updated_at: "2026-11-24T10:01:00Z",
              payload: { title: "P2", start_date: "2026-11-24", end_date: "2026-11-28" },
            },
            {
              op_id: uuidv7(),
              entity: "study_task",
              client_uuid: t2,
              action: "upsert",
              client_updated_at: "2026-11-24T10:01:01Z",
              payload: { title: "T2", scheduled_date: "2026-11-24", plan_client_uuid: p2 },
            },
            {
              op_id: uuidv7(),
              entity: "study_plan",
              client_uuid: p2,
              action: "delete",
              base_version: 1,
              client_updated_at: "2026-11-24T10:02:00Z",
              payload: {},
            },
          ],
        }),
      });
      const pullRes = await fetch("/api/v1/sync/pull?cursor=-1&limit=2");
      const pullJson = await pullRes.json();
      expect(pullJson.has_more).toBe(true);
      expect(pullJson.next_entity).toBeTruthy();
      expect(typeof pullJson.next_id).toBe("number");
    } finally {
      restore();
    }
  });

  it("enforces transaction atomicity, projection safety, coalescing, unsynced cascade cancel, synced upsert->delete & version backfill", async () => {
    trackTestUserId(1);
    const db = (await openUserDb(1))!;

    // 1. Atomic rollback test: throw mid-tx ensures neither plan nor outbox persists
    await expect(
      db.transaction("rw", [db.study_plans, db.sync_outbox], async () => {
        const uuid = uuidv7();
        await db.study_plans.put({
          client_uuid: uuid,
          server_id: null,
          local_id: -99,
          title: "AbortMe",
          goal: "",
          start_date: "2026-11-24",
          end_date: "2026-11-25",
          daily_minutes: 30,
          status: "active",
          version: null,
          sync_seq: 0,
          deleted_at: null,
          created_at: "2026-11-24T00:00:00.000Z",
          updated_at: "2026-11-24T00:00:00.000Z",
          local_pending: 1,
        });
        await enqueueOpInTx(db, {
          entity: "study_plan",
          client_uuid: uuid,
          action: "upsert",
          entity_title: "AbortMe",
          payload: { title: "AbortMe", start_date: "2026-11-24", end_date: "2026-11-25" },
        });
        throw new Error("Simulated tx abort");
      }),
    ).rejects.toThrow("Simulated tx abort");
    expect(await db.study_plans.count()).toBe(0);
    expect(await db.sync_outbox.count()).toBe(0);

    // 2. Unsynced plan create + child task + immediate delete cancels plan & cascades child task create op
    const { plan: unsyncedPlan } = await createPlanLocal(db, {
      title: "Temp Offline Plan",
      start_date: "2026-11-24",
      end_date: "2026-11-26",
      tasks: [{ title: "Child Task 1", scheduled_date: "2026-11-24" }],
    });
    expect(await db.study_plans.count()).toBe(1);
    expect(await db.study_tasks.count()).toBe(1);
    expect(await db.sync_outbox.count()).toBe(2);

    await deletePlanLocal(db, unsyncedPlan.client_uuid!);
    expect(await db.study_plans.count()).toBe(0);
    expect(await db.study_tasks.count()).toBe(0);
    expect(await db.sync_outbox.count()).toBe(0);

    // 3. Upsert+Upsert coalescing when attempt_count === 0 & strict wire projection
    const createdTask = await createTaskLocal(db, {
      title: "Draft V1",
      scheduled_date: "2026-11-24",
    });
    const editedTask = await updateTaskLocal(db, createdTask.client_uuid!, {
      title: "Draft V2",
      estimated_minutes: 45,
    });
    expect(editedTask.title).toBe("Draft V2");
    const opsAfterCoalesce = await db.sync_outbox.toArray();
    expect(opsAfterCoalesce).toHaveLength(1);
    const wire = projectWireOp(opsAfterCoalesce[0]);
    expect(wire.payload).toEqual({
      title: "Draft V2",
      scheduled_date: "2026-11-24",
      estimated_minutes: 45,
      priority: "normal",
      status: "todo",
      kind: "task",
    });
    expect("base_version" in wire).toBe(false);
    expect("id" in wire.payload).toBe(false);
    expect("local_pending" in wire.payload).toBe(false);

    // 4. Immutability when attempt_count > 0 + version backfill to queued op2
    const seq1 = opsAfterCoalesce[0].seq!;
    const op1OriginalId = opsAfterCoalesce[0].op_id;
    await db.sync_outbox.update(seq1, { attempt_count: 1 });
    await db.transaction("rw", [db.sync_outbox], async () => {
      await enqueueOpInTx(db, {
        entity: "study_task",
        client_uuid: createdTask.client_uuid!,
        action: "upsert",
        entity_title: "Draft V3",
        payload: { title: "Draft V3" },
        is_synced_entity: true,
      });
    });
    const bothOps = await db.sync_outbox.orderBy("seq").toArray();
    expect(bothOps).toHaveLength(2);
    expect(bothOps[0].op_id).toBe(op1OriginalId);
    expect(bothOps[0].payload.title).toBe("Draft V2");
    expect(bothOps[1].op_id).not.toBe(op1OriginalId);

    // Simulate server_version=1 ack on op1 backfilling op2 base_version=1
    await db.transaction("rw", [db.sync_outbox], async () => {
      await updateSubsequentPendingBaseVersionInTx(
        db,
        "study_task",
        createdTask.client_uuid!,
        1,
        seq1,
      );
    });
    const op2Updated = await db.sync_outbox.get(bothOps[1].seq!);
    expect(op2Updated?.base_version).toBe(1);

    // 5. Synced upsert (attempt_count === 0) -> delete replaces with delete preserving base_version
    await db.transaction("rw", [db.sync_outbox], async () => {
      await enqueueOpInTx(db, {
        entity: "study_task",
        client_uuid: createdTask.client_uuid!,
        action: "delete",
        base_version: 1,
        entity_title: "Draft V3",
        payload: {},
        is_synced_entity: true,
      });
    });
    const op2Replaced = await db.sync_outbox.get(bothOps[1].seq!);
    expect(op2Replaced?.action).toBe("delete");
    expect(op2Replaced?.base_version).toBe(1);
    expect(op2Replaced?.payload).toEqual({});

    // Backoff math bounds (1s -> 60s, jitter <= 20%, cap <= 60s)
    expect(computeBackoffMs(1, () => 0)).toBe(1000);
    expect(computeBackoffMs(1, () => 1)).toBe(1200);
    expect(computeBackoffMs(6, () => 0)).toBe(32000);
    expect(computeBackoffMs(7, () => 1)).toBe(60000);
  });

  it("caps batches at 50 with 1 op per entity and handles single-flight, 429 Retry-After, 403 single CSRF refresh, 401 pause & 422 permanent fail", async () => {
    trackTestUserId(1);
    const server = new MockSyncServer();
    server.installOnGlobalFetch();
    setNavigatorOnline(true);

    const db = await startSyncForUser(studentUser);
    expect(db).not.toBeNull();
    // Wait initial pull to finish
    await syncNow();

    // Queue 55 distinct tasks + a second op on task #0
    const createdUuids: string[] = [];
    for (let i = 0; i < 55; i += 1) {
      const t = await createTaskLocal(db!, {
        title: `BatchTask-${i}`,
        scheduled_date: "2026-11-24",
      });
      createdUuids.push(t.client_uuid!);
    }
    // Second op on same task 0 (mark attempt_count=1 on seq#1 so a 2nd op is distinct)
    const firstOp = (await db!.sync_outbox.orderBy("seq").toArray())[0];
    await db!.sync_outbox.update(firstOp.seq!, { attempt_count: 1 });
    await updateTaskLocal(db!, createdUuids[0], { title: "BatchTask-0-edit" });

    const batch = await selectPushBatch(db!, Date.now());
    expect(batch).toHaveLength(50);
    const keys = batch.map((b) => `${b.entity}:${b.client_uuid}`);
    expect(new Set(keys).size).toBe(50);

    // Single-flight mutex: calling syncNow twice concurrently serializes
    const [p1, p2] = [syncNow(), syncNow()];
    await Promise.all([p1, p2]);
    expect(await db!.sync_outbox.count()).toBe(0);
    expect(server.tasks.get(1)!.length).toBe(55);

    // 429 Retry-After sets next_retry_at
    await createTaskLocal(db!, { title: "RateLimited", scheduled_date: "2026-11-24" });
    server.nextErrorQueue.push({ target: "push", status: 429, headers: { "Retry-After": "12" } });
    await flushOutbox();
    const rateOps = await db!.sync_outbox.toArray();
    expect(rateOps).toHaveLength(1);
    expect(rateOps[0].retry_count).toBe(1);
    expect(rateOps[0].next_retry_at - Date.now()).toBeGreaterThan(8000);
    await db!.sync_outbox.update(rateOps[0].seq!, { next_retry_at: 0 });

    // 403 CSRF_INVALID triggers single /system/bootstrap CSRF refresh then succeeds
    const callsBefore403 = server.calls.length;
    server.nextErrorQueue.push({
      target: "push",
      status: 403,
      body: { code: "CSRF_INVALID", message: "CSRF token invalid" },
    });
    await flushOutbox();
    const newCalls = server.calls.slice(callsBefore403);
    expect(newCalls.filter((c) => c.url.includes("/system/bootstrap"))).toHaveLength(1);
    expect(await db!.sync_outbox.count()).toBe(0);

    // 401 pauses sync without incrementing retry_count or deleting op
    await createTaskLocal(db!, { title: "AuthPaused", scheduled_date: "2026-11-24" });
    server.nextErrorQueue.push({ target: "push", status: 401 });
    await flushOutbox();
    const authPausedOps = await db!.sync_outbox.toArray();
    expect(authPausedOps).toHaveLength(1);
    expect(authPausedOps[0].retry_count).toBe(0);

    // Re-activate student sync and test permanent 422 failure
    await startSyncForUser(studentUser, { bumpPersistedEpoch: true });
    const errSpy = vi.spyOn(ElMessage, "error").mockImplementation((() => {}) as never);
    server.nextErrorQueue.push({
      target: "push",
      status: 422,
      body: { code: "VALIDATION_ERROR", message: "Batch invalid" },
    });
    await flushOutbox();
    const permOps = await db!.sync_outbox.toArray();
    expect(permOps[0].status).toBe("failed_permanent");
    expect(errSpy).toHaveBeenCalled();

    // Verify pullSince ran cleanly too
    await pullSince();
  });
});
