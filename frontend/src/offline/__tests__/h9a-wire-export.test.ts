import "fake-indexeddb/auto";
import fs from "node:fs";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { openUserDb } from "../db";
import { projectWireOp, selectPushBatch } from "../outbox";
import {
  checkinTodayLocal,
  createPlanLocal,
  createTaskLocal,
  deletePlanLocal,
  localDateISO,
  startFocusLocal,
  transitionFocusLocal,
  updatePreferencesLocal,
  updateTaskLocal,
} from "../repository";
import { uuidv7 } from "../uuidv7";
import { cleanupOfflineTestEnv, trackTestUserId } from "./testHelpers";

describe("h9-A wire export from real outbox", () => {
  afterEach(async () => {
    await cleanupOfflineTestEnv([901, 902]);
  });

  it("produces real projectWireOp batches covering all 5 entities, mutations & conflict replay scenario", async () => {
    trackTestUserId(901);
    trackTestUserId(902);
    const db = (await openUserDb(901))!;
    const todayStr = localDateISO();

    // Order preference FIRST in batch 1 so user_preference initializes without false conflict
    await updatePreferencesLocal(db, {
      pomodoro_minutes: 45,
      theme_mode: "light",
    });

    const { plan } = await createPlanLocal(db, {
      title: "H9A真后端契约计划",
      goal: "验证前后端线形协议对齐",
      start_date: todayStr,
      end_date: todayStr,
      daily_minutes: 90,
    });
    const task = await createTaskLocal(db, {
      title: "H9A联调任务",
      plan_client_uuid: plan.client_uuid!,
      scheduled_date: todayStr,
      planned_start_time: "09:30",
      estimated_minutes: 45,
      priority: "high",
    });
    const focus = await startFocusLocal(db, {
      duration_minutes: 45,
      task_client_uuid: task.client_uuid!,
    });
    await new Promise((r) => setTimeout(r, 15));
    await transitionFocusLocal(db, focus.client_uuid!, "finish");
    await checkinTodayLocal(db, { note: "H9A首次打卡", share_note: false });

    const batch1Outbox = await selectPushBatch(db, Date.now(), 50);
    const batch1 = batch1Outbox.map(projectWireOp);
    expect(batch1.map((o) => o.entity)).toEqual([
      "user_preference",
      "study_plan",
      "study_task",
      "focus_session",
      "daily_checkin",
    ]);
    for (const op of batch1) {
      expect("base_version" in op).toBe(false);
    }

    // Build Batch 2 from outbox projections with confirmed base_version=1
    await db.sync_outbox.clear();
    await db.study_plans.update(plan.client_uuid!, { server_id: 1, version: 1 });
    await db.study_tasks.update(task.client_uuid!, { server_id: 1, version: 1 });
    await updateTaskLocal(db, task.client_uuid!, { title: "H9A任务已更新" });
    await deletePlanLocal(db, plan.client_uuid!);
    await checkinTodayLocal(db, { note: "H9A二次合并打卡", share_note: true });

    const batch2Outbox = await selectPushBatch(db, Date.now(), 50);
    const batch2 = batch2Outbox.map(projectWireOp);
    // Give checkin merge a distinct client_uuid so backend tests merge by local_date
    const ckBatch2 = batch2.find((o) => o.entity === "daily_checkin")!;
    ckBatch2.client_uuid = uuidv7();

    // Build dedicated conflict replay fixture using real outbox projection
    const db2 = (await openUserDb(902))!;
    const { plan: conflictPlan } = await createPlanLocal(db2, {
      title: "H9A初始计划V1",
      start_date: todayStr,
      end_date: todayStr,
      daily_minutes: 60,
    });
    const conflictCreateOutbox = await selectPushBatch(db2, Date.now(), 10);
    const conflictCreateWire = projectWireOp(conflictCreateOutbox[0]);

    await db2.sync_outbox.clear();
    await db2.study_plans.update(conflictPlan.client_uuid!, { server_id: 99, version: 1 });
    await db2.transaction("rw", [db2.sync_outbox], async () => {
      const { enqueueOpInTx } = await import("../outbox");
      await enqueueOpInTx(db2, {
        entity: "study_plan",
        client_uuid: conflictPlan.client_uuid!,
        action: "upsert",
        base_version: 1,
        client_updated_at: "2099-01-01T00:00:00.000Z",
        entity_title: "其他设备胜出V2",
        is_synced_entity: true,
        payload: { title: "其他设备胜出V2", daily_minutes: 120 },
      });
    });
    const otherDeviceWire = projectWireOp((await selectPushBatch(db2, Date.now(), 10))[0]);

    await db2.sync_outbox.clear();
    await db2.transaction("rw", [db2.sync_outbox], async () => {
      const { enqueueOpInTx } = await import("../outbox");
      await enqueueOpInTx(db2, {
        entity: "study_plan",
        client_uuid: conflictPlan.client_uuid!,
        action: "upsert",
        base_version: 1,
        // Old timestamp ensures LWW does not override other device's newer server update
        client_updated_at: "2020-01-01T00:00:00.000Z",
        entity_title: "离线落后待重放修改",
        is_synced_entity: true,
        payload: { title: "离线落后待重放修改", daily_minutes: 45 },
      });
    });
    const staleClientWire = projectWireOp((await selectPushBatch(db2, Date.now(), 10))[0]);

    const exportBundle = {
      batch1,
      batch2,
      conflict_scenario: {
        create_plan: conflictCreateWire,
        other_device_v2: otherDeviceWire,
        stale_client_op: staleClientWire,
      },
    };

    const outPath = process.env.M3A_WIRE_OUT;
    if (outPath) {
      fs.mkdirSync(path.dirname(outPath), { recursive: true });
      fs.writeFileSync(outPath, JSON.stringify(exportBundle, null, 2), "utf-8");
    }

    expect(batch1).toHaveLength(5);
    expect(batch2).toHaveLength(3);
  });
});
