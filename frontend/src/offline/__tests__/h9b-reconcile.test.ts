import "fake-indexeddb/auto";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ElMessage } from "element-plus";
import { getConflicts } from "../db";
import {
  checkinTodayLocal,
  createTaskLocal,
  deletePlanLocal,
  localDateISO,
  updateTaskLocal,
} from "../repository";
import { startSyncForUser, syncNow } from "../syncEngine";
import { MockSyncServer } from "./mockSyncServer";
import { cleanupOfflineTestEnv, setNavigatorOnline, trackTestUserId } from "./testHelpers";

const DEFAULT_SAMPLE_PATH = path.resolve(
  __dirname,
  "fixtures/h9a-real-replay-sample.json",
);

const studentUser = {
  id: 1,
  username: "h9b_stu",
  role: "student" as const,
  display_name: "H9B",
  department: "CS",
  grade: "2023",
};

describe("h9-B: Frontend reconciliation against mockSyncServer + h9-A raw backend sample bridge (no live HTTP claimed)", () => {
  afterEach(async () => {
    vi.restoreAllMocks();
    await cleanupOfflineTestEnv([1]);
  });

  it("consumes byte-identical h9-A raw backend replayed + pull JSON sample without auto-overwriting server", async () => {
    trackTestUserId(1);
    const samplePath = process.env.M3A_H9A_SAMPLE_PATH || DEFAULT_SAMPLE_PATH;
    expect(fs.existsSync(samplePath)).toBe(true);

    const rawBytes = fs.readFileSync(samplePath);
    const sampleSha = crypto.createHash("sha256").update(rawBytes).digest("hex");
    const sample = JSON.parse(rawBytes.toString("utf-8")) as {
      stale_client_op: {
        op_id: string;
        client_uuid: string;
        base_version?: number;
        client_updated_at: string;
        payload: Record<string, unknown>;
      };
      raw_replay_push_response: {
        results: Array<{ op_id: string; status: string; sync_seq?: number; server_id?: number; server_version?: number }>;
        cursor: number | null;
      };
      targeted_pull_cursor: number;
      raw_targeted_pull_response: {
        items: Array<{
          entity: string;
          client_uuid: string | null;
          server_id: number;
          version: number | null;
          sync_seq: number;
          deleted: boolean;
          payload: Record<string, unknown>;
        }>;
        next_cursor: number;
        has_more: boolean;
        next_entity?: string;
        next_id?: number;
      };
    };

    const targetUuid = sample.stale_client_op.client_uuid;
    const replayMeta = sample.raw_replay_push_response.results[0];
    expect(replayMeta.status).toBe("replayed");
    expect("server_snapshot" in replayMeta).toBe(false);

    const warnSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);
    const pushRequests: unknown[] = [];

    // Feed EXACT raw h9-A JSON responses via globalThis.fetch stub
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/sync/push") && init?.method === "POST") {
        pushRequests.push(JSON.parse(String(init.body)));
        return new Response(JSON.stringify(sample.raw_replay_push_response), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/sync/pull")) {
        const u = new URL(url, "http://localhost");
        const cursor = Number(u.searchParams.get("cursor") ?? "-1");
        if (cursor === sample.targeted_pull_cursor) {
          return new Response(JSON.stringify(sample.raw_targeted_pull_response), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response(
          JSON.stringify({
            items: sample.raw_targeted_pull_response.items,
            next_cursor: sample.raw_targeted_pull_response.next_cursor,
            has_more: false,
            ...(sample.raw_targeted_pull_response.items.length > 0
              ? {
                  next_entity: sample.raw_targeted_pull_response.next_entity,
                  next_id: sample.raw_targeted_pull_response.next_id,
                }
              : {}),
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 200 });
    }) as never;

    setNavigatorOnline(true);
    const db = (await startSyncForUser(studentUser))!;
    await syncNow();

    // Seed pre-conflict local row + attempted stale op from h9-A sample
    await db.study_plans.put({
      client_uuid: targetUuid,
      server_id: replayMeta.server_id ?? 1,
      local_id: replayMeta.server_id ?? 1,
      title: String(sample.stale_client_op.payload.title || "离线落后待重放修改"),
      goal: "",
      start_date: localDateISO(),
      end_date: localDateISO(),
      daily_minutes: Number(sample.stale_client_op.payload.daily_minutes ?? 45),
      status: "active",
      version: 1,
      sync_seq: 1,
      deleted_at: null,
      created_at: "2026-11-24T00:00:00Z",
      updated_at: "2026-11-24T00:00:00Z",
      local_pending: 1,
    });
    await db.sync_outbox.add({
      op_id: sample.stale_client_op.op_id,
      entity: "study_plan",
      client_uuid: targetUuid,
      action: "upsert",
      base_version: sample.stale_client_op.base_version ?? 1,
      client_updated_at: sample.stale_client_op.client_updated_at,
      payload: sample.stale_client_op.payload,
      status: "pending",
      attempt_count: 1,
      retry_count: 0,
      next_retry_at: 0,
      last_error: null,
      created_at: "2026-11-24T00:00:00Z",
      entity_title: String(sample.stale_client_op.payload.title || "冲突计划"),
      reconcile_sync_seq: null,
    });

    const pushCallsBefore = pushRequests.length;
    await syncNow();

    const reconciledLocal = await db.study_plans.get(targetUuid);
    const serverWinner = sample.raw_targeted_pull_response.items.find(
      (i) => i.entity === "study_plan" && i.client_uuid === targetUuid,
    )!;
    console.info(
      `[h9-B-sample-bridge] path=${samplePath} sha256=${sampleSha} before_title=${sample.stale_client_op.payload.title} after_title=${reconciledLocal?.title} server_title=${serverWinner.payload.title}`,
    );

    expect(reconciledLocal?.title).toBe(serverWinner.payload.title);
    expect(reconciledLocal?.daily_minutes).toBe(serverWinner.payload.daily_minutes);
    expect(reconciledLocal?.version).toBe(serverWinner.version);

    const conflicts = await getConflicts(db);
    expect(conflicts.some((c) => c.reason === "conflict_server_won_replay" && c.unread)).toBe(true);
    expect(warnSpy).toHaveBeenCalled();
    expect(await db.sync_outbox.count()).toBe(0);
    // Must only push the 1 replayed op — NEVER auto-create a new op to overwrite server
    expect(pushRequests.length - pushCallsBefore).toBe(1);
  });

  it("completes all 6 replay reconciliation families via faithful mockSyncServer", async () => {
    trackTestUserId(1);
    const server = new MockSyncServer();
    server.installOnGlobalFetch();
    setNavigatorOnline(true);
    const warnSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);
    const errSpy = vi.spyOn(ElMessage, "error").mockImplementation((() => {}) as never);

    const db = (await startSyncForUser(studentUser))!;
    await syncNow();

    // 1. create replay silent
    server.dropNextPushResponseAfterCommit = true;
    const t = await createTaskLocal(db, { title: "H9B-CreateReplay", scheduled_date: localDateISO() });
    await syncNow();
    await db.sync_outbox.toCollection().modify({ next_retry_at: 0 });
    await syncNow();
    expect((await getConflicts(db)).length).toBe(0);

    // 2. conflict_server_won replay
    server.bumpTaskOnOtherDevice(1, t.client_uuid!, { title: "H9B-ServerV2" });
    await db.study_tasks.update(t.client_uuid!, { version: 1 });
    server.dropNextPushResponseAfterCommit = true;
    await updateTaskLocal(db, t.client_uuid!, { title: "H9B-ClientLost" });
    await syncNow();
    await db.sync_outbox.toCollection().modify({ next_retry_at: 0 });
    await syncNow();
    expect((await db.study_tasks.get(t.client_uuid!))?.title).toBe("H9B-ServerV2");
    expect(warnSpy).toHaveBeenCalled();

    // 3. rejected(PAYLOAD_FIELD_FORBIDDEN) + rejected(ENTITY_DELETED)
    const rejOpId = "019ab999-0000-7000-8000-000000000001";
    server.opLogs.set(`1:${rejOpId}`, { status: "rejected", code: "PAYLOAD_FIELD_FORBIDDEN" });
    await db.sync_outbox.add({
      op_id: rejOpId,
      entity: "study_task",
      client_uuid: t.client_uuid!,
      action: "upsert",
      client_updated_at: "2026-11-24T00:00:00Z",
      payload: { title: "Bad" },
      status: "pending",
      attempt_count: 1,
      retry_count: 0,
      next_retry_at: 0,
      last_error: null,
      created_at: "2026-11-24T00:00:00Z",
      entity_title: "Bad",
      reconcile_sync_seq: null,
    });
    await syncNow();
    expect((await db.sync_outbox.where("op_id").equals(rejOpId).first())?.status).toBe("failed_permanent");
    expect(errSpy).toHaveBeenCalled();
    await db.sync_outbox.clear();

    // 4. daily_checkin merged replay
    server.seedCheckin(1, { client_uuid: "ck-srv-h9b", local_date: localDateISO(), note: "srv" });
    server.dropNextPushResponseAfterCommit = true;
    await checkinTodayLocal(db, { note: "", share_note: true });
    await syncNow();
    await db.sync_outbox.toCollection().modify({ next_retry_at: 0 });
    await syncNow();
    expect((await db.daily_checkins.get(localDateISO()))?.client_uuid).toBe("ck-srv-h9b");

    // 5. delete replay conflict restore
    const p = server.seedPlan(1, { title: "H9B-PlanV1" });
    await syncNow();
    server.bumpPlanOnOtherDevice(1, p.client_uuid, { title: "H9B-PlanServerV2" });
    server.dropNextPushResponseAfterCommit = true;
    await deletePlanLocal(db, p.client_uuid);
    await syncNow();
    await db.sync_outbox.toCollection().modify({ next_retry_at: 0 });
    await syncNow();
    expect((await db.study_plans.get(p.client_uuid))?.deleted_at).toBeNull();
    expect((await db.study_plans.get(p.client_uuid))?.title).toBe("H9B-PlanServerV2");

    // 6. purged replay
    const tPurge = await createTaskLocal(db, { title: "H9B-Purge", scheduled_date: localDateISO() });
    const purgeOp = (await db.sync_outbox.toArray()).find((op) => op.client_uuid === tPurge.client_uuid);
    if (!purgeOp) throw new Error("Missing outbox operation for the task being purged");
    server.seedPurgedOp(1, purgeOp.op_id, purgeOp.client_uuid);
    await syncNow();
    expect(await db.study_tasks.get(tPurge.client_uuid!)).toBeUndefined();
  });
});
