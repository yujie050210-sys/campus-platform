import "fake-indexeddb/auto";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import {
  CampusLocalDB,
  closeActiveUserDb,
  getRuntimeAuthEpoch,
  openUserDb,
} from "../../offline/db";
import { isOnlineRef } from "../../offline/network";

function setNavigatorOnline(online: boolean): void {
  Object.defineProperty(navigator, "onLine", {
    value: online,
    configurable: true,
    writable: true,
  });
  isOnlineRef.value = online;
}
import {
  cacheFocusFromRest,
  getCurrentFocusLocalWithMeta,
  logManualFocusLocal,
  startFocusLocal,
  transitionFocusLocal,
} from "../../offline/repository";
import {
  flushOutbox,
  normalizePendingFocusOpForWire,
  pullSince,
  setSyncCsrf,
  startSyncForUser,
  stopSync,
} from "../../offline/syncEngine";
import { MockSyncServer } from "../../offline/__tests__/mockSyncServer";
import { uuidv7 } from "../../offline/uuidv7";
import { useAuth } from "../../stores/auth";
import { useFocus } from "../../stores/focus";

const createdUserIds: number[] = [];

function trackUid(uid: number): number {
  createdUserIds.push(uid);
  return uid;
}

beforeEach(() => {
  setActivePinia(createPinia());
  setNavigatorOnline(true);
});

afterEach(async () => {
  await stopSync();
  await closeActiveUserDb();
  while (createdUserIds.length > 0) {
    const uid = createdUserIds.pop()!;
    const db = new CampusLocalDB(uid);
    await db.delete();
  }
});

describe("M3-C Focus canonical contract & offline sync", () => {
  it("supports 1..180 target_minutes, offline start->push(running)->pull->REST live growth, and pause->resume->push->pull->pause without double-counting", async () => {
    const uid = trackUid(910);
    const server = new MockSyncServer();
    server.activeUserId = uid;
    const restore = server.installOnGlobalFetch();
    setSyncCsrf(server.currentCsrf);

    try {
      await startSyncForUser({
        id: uid,
        username: "u910",
        role: "student",
        display_name: "U910",
        department: "CS",
        grade: "2023",
      });
      const db = (await openUserDb(uid))!;

      // 1) Offline start (90m) -> push running -> pull -> REST /current
      setNavigatorOnline(false);
      const t0 = Date.now() - 15_000;
      const started = await startFocusLocal(db, { duration_minutes: 90, nowMs: t0 });
      expect(started.target_minutes).toBe(90);
      expect(started.last_resumed_at).toBe(new Date(t0).toISOString());

      setNavigatorOnline(true);
      await flushOutbox(db, uid);
      const srvRow = server.focuses.get(uid)![0];
      expect(srvRow.status).toBe("running");
      expect(srvRow.last_resumed_at).toBe(new Date(t0).toISOString());
      expect(srvRow.intervals).toEqual([
        { start_at: new Date(t0).toISOString(), end_at: new Date(t0).toISOString() },
      ]);

      await pullSince(db, uid);
      const curRes = await fetch("/api/v1/focus/sessions/current");
      const curJson = await curRes.json();
      expect(curJson.session.client_uuid).toBe(started.client_uuid);
      expect(curJson.session.accumulated_seconds).toBeGreaterThanOrEqual(14);

      // 2) Offline pause -> resume -> push running -> pull -> pause (break gap never counted)
      setNavigatorOnline(false);
      const t1 = t0 + 10_000; // +10s active
      const paused = await transitionFocusLocal(db, started.client_uuid!, "pause", { nowMs: t1 });
      expect(paused.status).toBe("paused");
      expect(paused.accumulated_seconds).toBe(10);

      const t2 = t1 + 30_000; // 30s break (must NOT be counted)
      const resumed = await transitionFocusLocal(db, started.client_uuid!, "resume", { nowMs: t2 });
      expect(resumed.status).toBe("running");
      expect(resumed.last_resumed_at).toBe(new Date(t2).toISOString());

      setNavigatorOnline(true);
      await flushOutbox(db, uid);
      await pullSince(db, uid);
      expect(server.focuses.get(uid)![0].last_resumed_at).toBe(new Date(t2).toISOString());
      expect(server.focuses.get(uid)![0].accumulated_seconds).toBe(10);

      setNavigatorOnline(false);
      const t3 = t2 + 5_000; // +5s active -> total 15s
      const paused2 = await transitionFocusLocal(db, started.client_uuid!, "pause", { nowMs: t3 });
      expect(paused2.accumulated_seconds).toBe(15);

      setNavigatorOnline(true);
      await flushOutbox(db, uid);
      expect(server.focuses.get(uid)![0].accumulated_seconds).toBe(15);
      expect(server.focuses.get(uid)![0].last_resumed_at).toBeNull();
    } finally {
      restore();
    }
  });

  it("converges REST running refresh T0->T2 placeholder and continues seamlessly offline T2->T3->push", async () => {
    const uid = trackUid(911);
    const server = new MockSyncServer();
    server.activeUserId = uid;
    const restore = server.installOnGlobalFetch();
    setSyncCsrf(server.currentCsrf);

    try {
      await startSyncForUser({
        id: uid,
        username: "u911",
        role: "student",
        display_name: "U911",
        department: "CS",
        grade: "2023",
      });
      const db = (await openUserDb(uid))!;

      const t0 = Date.now() - 40_000;
      const t2 = t0 + 20_000;
      const t3 = t2 + 10_000;
      const sessionUuid = uuidv7();

      // Seed server row as online-started running with open placeholder [T0, T0]
      server.focuses.set(uid, [
        {
          entity: "focus_session",
          id: 77,
          user_id: uid,
          client_uuid: sessionUuid,
          task_id: null,
          status: "running",
          target_minutes: 25,
          started_at: new Date(t0).toISOString(),
          ended_at: null,
          last_resumed_at: new Date(t0).toISOString(),
          accumulated_seconds: 0,
          intervals: [{ start_at: new Date(t0).toISOString(), end_at: new Date(t0).toISOString() }],
          version: 1,
          sync_seq: 1,
          created_at: new Date(t0).toISOString(),
        },
      ]);

      await pullSince(db, uid);
      // REST refresh at T2
      await cacheFocusFromRest(
        db,
        {
          id: 77,
          client_uuid: sessionUuid,
          status: "running",
          target_minutes: 25,
          accumulated_seconds: 20,
          remaining_seconds: 1480,
          progress: 20 / 1500,
          server_now: new Date(t2).toISOString(),
          started_at: new Date(t0).toISOString(),
          ended_at: null,
          last_resumed_at: new Date(t0).toISOString(),
          version: 1,
          task: null,
        },
        uid,
        getRuntimeAuthEpoch(),
      );

      const cached = await db.focus_sessions.get(sessionUuid);
      expect(cached?.last_resumed_at).toBe(new Date(t2).toISOString());
      expect(cached?.intervals).toEqual([
        { start_at: new Date(t0).toISOString(), end_at: new Date(t2).toISOString() },
      ]);

      // Offline pause at T3 -> push
      setNavigatorOnline(false);
      const paused = await transitionFocusLocal(db, sessionUuid, "pause", { nowMs: t3 });
      expect(paused.accumulated_seconds).toBe(30);

      setNavigatorOnline(true);
      await flushOutbox(db, uid);
      const srv = server.focuses.get(uid)![0];
      expect(srv.status).toBe("paused");
      expect(srv.accumulated_seconds).toBe(30);
      expect(srv.intervals).toHaveLength(2);
    } finally {
      restore();
    }
  });

  it("enforces prefix/suffix merge, <1ms microsecond restoration, historical stale double-freeze, 1ms positive, 1.001s ceil reject, and hard security negatives", () => {
    const server = new MockSyncServer();
    const uid = 912;
    const baseMs = Date.now() - 3_600_000;
    const iso = (offsetSec: number) => new Date(baseMs + offsetSec * 1000).toISOString();

    // 1) Prefix + suffix non-destructive merge
    const mergeUuid = uuidv7();
    server.focuses.set(uid, [
      {
        entity: "focus_session",
        id: 1,
        user_id: uid,
        client_uuid: mergeUuid,
        task_id: null,
        status: "paused",
        target_minutes: 25,
        started_at: iso(0),
        ended_at: null,
        last_resumed_at: null,
        accumulated_seconds: 20,
        intervals: [
          { start_at: iso(0), end_at: iso(10) },
          { start_at: iso(30), end_at: iso(40) },
        ],
        version: 1,
        sync_seq: 1,
        created_at: iso(0),
      },
    ]);
    // Push middle segment [15, 25] with total accumulated 30 -> keeps prefix [0,10] + middle [15,25] + suffix [30,40]
    const mergeRes = server.processPush(uid, {
      ops: [
        {
          op_id: uuidv7(),
          entity: "focus_session",
          client_uuid: mergeUuid,
          action: "upsert",
          base_version: 1,
          client_updated_at: new Date().toISOString(),
          payload: {
            status: "paused",
            accumulated_seconds: 30,
            last_resumed_at: null,
            intervals: [{ start_at: iso(15), end_at: iso(25) }],
          },
        },
      ],
    });
    expect((mergeRes.body as { results: Array<{ status: string }> }).results[0].status).toBe("applied");
    expect(server.focuses.get(uid)![0].intervals).toHaveLength(3);

    // 2) Microsecond <1ms restoration: [x.000900Z, x+10.000000Z] (9.9991s => floor 9) roundtripped as JS ms [x.000Z, x+10.000Z]
    const microUuid = uuidv7();
    const origStart = "2026-11-29T01:00:00.000900Z";
    const origEnd = "2026-11-29T01:00:10.000000Z";
    server.focuses.get(uid)!.push({
      entity: "focus_session",
      id: 2,
      user_id: uid,
      client_uuid: microUuid,
      task_id: null,
      status: "paused",
      target_minutes: 25,
      started_at: origStart,
      ended_at: null,
      last_resumed_at: null,
      accumulated_seconds: 9,
      intervals: [{ start_at: origStart, end_at: origEnd }],
      version: 1,
      sync_seq: 2,
      created_at: origStart,
    });
    const microRes = server.processPush(uid, {
      ops: [
        {
          op_id: uuidv7(),
          entity: "focus_session",
          client_uuid: microUuid,
          action: "upsert",
          base_version: 1,
          client_updated_at: new Date().toISOString(),
          payload: {
            status: "cancelled",
            ended_at: "2026-11-29T01:00:10.000Z",
            last_resumed_at: null,
            accumulated_seconds: 9,
            intervals: [
              { start_at: "2026-11-29T01:00:00.000Z", end_at: "2026-11-29T01:00:10.000Z" },
            ],
          },
        },
      ],
    });
    expect((microRes.body as { results: Array<{ status: string }> }).results[0].status).toBe("applied");
    expect(server.focuses.get(uid)![1].intervals[0]).toEqual({
      start_at: origStart,
      end_at: origEnd,
    });

    // 3) Historical stale 25m / 3600s double-freeze narrow exemption
    const staleUuid = uuidv7();
    server.focuses.get(uid)!.push({
      entity: "focus_session",
      id: 3,
      user_id: uid,
      client_uuid: staleUuid,
      task_id: null,
      status: "completed",
      target_minutes: 25,
      started_at: "2026-11-28T01:00:00.000Z",
      ended_at: "2026-11-28T02:00:00.000Z",
      last_resumed_at: null,
      accumulated_seconds: 1500,
      intervals: [{ start_at: "2026-11-28T01:00:00.000Z", end_at: "2026-11-28T02:00:00.000Z" }],
      version: 1,
      sync_seq: 3,
      created_at: "2026-11-28T01:00:00.000Z",
    });
    // Tampering accumulated to 0 must be rejected
    const staleTamper = server.processPush(uid, {
      ops: [
        {
          op_id: uuidv7(),
          entity: "focus_session",
          client_uuid: staleUuid,
          action: "upsert",
          base_version: 1,
          client_updated_at: new Date().toISOString(),
          payload: {
            status: "completed",
            accumulated_seconds: 0,
            last_resumed_at: null,
            intervals: [
              { start_at: "2026-11-28T01:00:00.000Z", end_at: "2026-11-28T02:00:00.000Z" },
            ],
          },
        },
      ],
    });
    expect((staleTamper.body as { results: Array<{ status: string }> }).results[0].status).toBe("rejected");
    // Unchanged accumulated=1500 passes narrow exemption
    const staleValid = server.processPush(uid, {
      ops: [
        {
          op_id: uuidv7(),
          entity: "focus_session",
          client_uuid: staleUuid,
          action: "upsert",
          base_version: 1,
          client_updated_at: new Date().toISOString(),
          payload: {
            status: "completed",
            accumulated_seconds: 1500,
            last_resumed_at: null,
            intervals: [
              { start_at: "2026-11-28T01:00:00.000Z", end_at: "2026-11-28T02:00:00.000Z" },
            ],
          },
        },
      ],
    });
    expect((staleValid.body as { results: Array<{ status: string }> }).results[0].status).toBe("applied");

    // 4) Sub-second 1ms positive (floor=0) & 1.001s ceil_sum reject & hard security negatives
    const msUuid = uuidv7();
    const msRes = server.processPush(uid, {
      ops: [
        {
          op_id: uuidv7(),
          entity: "focus_session",
          client_uuid: msUuid,
          action: "upsert",
          client_updated_at: new Date().toISOString(),
          payload: {
            status: "cancelled",
            target_minutes: 25,
            started_at: "2026-11-28T05:00:00.000Z",
            ended_at: "2026-11-28T05:00:00.001Z",
            last_resumed_at: null,
            accumulated_seconds: 0,
            intervals: [
              { start_at: "2026-11-28T05:00:00.000Z", end_at: "2026-11-28T05:00:00.001Z" },
            ],
          },
        },
      ],
    });
    expect((msRes.body as { results: Array<{ status: string }> }).results[0].status).toBe("created");

    const futureIso = new Date(Date.now() + 120_000).toISOString();
    const negRes = server.processPush(uid, {
      ops: [
        // 1.001s * 2 with ceil_sum=4 (must be 2) -> rejected
        {
          op_id: uuidv7(),
          entity: "focus_session",
          client_uuid: uuidv7(),
          action: "upsert",
          client_updated_at: new Date().toISOString(),
          payload: {
            status: "cancelled",
            target_minutes: 25,
            started_at: "2026-11-28T06:00:00.000Z",
            ended_at: "2026-11-28T06:00:05.000Z",
            last_resumed_at: null,
            accumulated_seconds: 4,
            intervals: [
              { start_at: "2026-11-28T06:00:00.000Z", end_at: "2026-11-28T06:00:01.001Z" },
              { start_at: "2026-11-28T06:00:02.000Z", end_at: "2026-11-28T06:00:03.001Z" },
            ],
          },
        },
        // Future >60s -> rejected
        {
          op_id: uuidv7(),
          entity: "focus_session",
          client_uuid: uuidv7(),
          action: "upsert",
          client_updated_at: new Date().toISOString(),
          payload: {
            status: "running",
            target_minutes: 25,
            started_at: futureIso,
            last_resumed_at: futureIso,
            accumulated_seconds: 0,
          },
        },
        // Cross-session overlap with staleUuid [01:00, 02:00] -> FOCUS_INTERVAL_OVERLAP
        {
          op_id: uuidv7(),
          entity: "focus_session",
          client_uuid: uuidv7(),
          action: "upsert",
          client_updated_at: new Date().toISOString(),
          payload: {
            status: "completed",
            target_minutes: 10,
            started_at: "2026-11-28T01:30:00.000Z",
            ended_at: "2026-11-28T01:40:00.000Z",
            last_resumed_at: null,
            accumulated_seconds: 600,
            intervals: [
              { start_at: "2026-11-28T01:30:00.000Z", end_at: "2026-11-28T01:40:00.000Z" },
            ],
          },
        },
        // paused -> running missing last_resumed_at -> rejected
        {
          op_id: uuidv7(),
          entity: "focus_session",
          client_uuid: mergeUuid,
          action: "upsert",
          base_version: 2,
          client_updated_at: new Date().toISOString(),
          payload: {
            status: "running",
            accumulated_seconds: 30,
          },
        },
      ],
    });
    const negResults = (negRes.body as { results: Array<{ status: string; code?: string }> }).results;
    expect(negResults[0].status).toBe("rejected");
    expect(negResults[1].status).toBe("rejected");
    expect(negResults[2]).toMatchObject({ status: "rejected", code: "FOCUS_INTERVAL_OVERLAP" });
    expect(negResults[3].status).toBe("rejected");
  });

  it("caps pending outbox only for base_version=null, settles natural/full-cap as completed, handles clock skew/dynamic 90m stale, and keeps break timer memory-only", async () => {
    const uid = trackUid(913);
    const db = (await openUserDb(uid))!;

    // 1) normalizePendingFocusOpForWire: caps base_version=null, preserves base_version!=null
    const localOldOp = normalizePendingFocusOpForWire({
      op_id: uuidv7(),
      entity: "focus_session",
      client_uuid: uuidv7(),
      action: "upsert",
      client_updated_at: new Date().toISOString(),
      payload: {
        target_minutes: 25,
        accumulated_seconds: 3600,
        intervals: [{ start_at: "2026-11-28T01:00:00.000Z", end_at: "2026-11-28T02:00:00.000Z" }],
      },
      status: "pending",
      attempt_count: 0,
      retry_count: 0,
      next_retry_at: 0,
      last_error: null,
      created_at: new Date().toISOString(),
      entity_title: "old",
      reconcile_sync_seq: null,
    });
    expect(localOldOp.payload.accumulated_seconds).toBe(1500);

    const serverStaleOp = normalizePendingFocusOpForWire({
      op_id: uuidv7(),
      entity: "focus_session",
      client_uuid: uuidv7(),
      action: "upsert",
      base_version: 2,
      client_updated_at: new Date().toISOString(),
      payload: {
        target_minutes: 25,
        accumulated_seconds: 1500,
        intervals: [{ start_at: "2026-11-28T01:00:00.000Z", end_at: "2026-11-28T02:00:00.000Z" }],
      },
      status: "pending",
      attempt_count: 0,
      retry_count: 0,
      next_retry_at: 0,
      last_error: null,
      created_at: new Date().toISOString(),
      entity_title: "stale",
      reconcile_sync_seq: null,
    });
    expect((serverStaleOp.payload.intervals as Array<{ end_at: string }>)[0].end_at).toBe(
      "2026-11-28T02:00:00.000Z",
    );

    // 2) Natural finish -> completed; clock skew -> 0s & no negative interval
    const t0 = Date.now() - 2000;
    const s1 = await startFocusLocal(db, { duration_minutes: 1, nowMs: t0 });
    const skew = await transitionFocusLocal(db, s1.client_uuid!, "pause", { nowMs: t0 - 5000 });
    expect(skew.clock_skew_detected).toBe(true);
    expect(skew.accumulated_seconds).toBe(0);
    const done = await transitionFocusLocal(db, s1.client_uuid!, "finish", {
      natural: true,
      nowMs: t0 + 1000,
    });
    expect(done.status).toBe("completed");

    // 3) 90m dynamic stale threshold: 90m not stale, 90m+1s stale truncated with stale_minutes=90
    await startFocusLocal(db, { duration_minutes: 90, nowMs: t0 });
    const at90m = await getCurrentFocusLocalWithMeta(db, t0 + 90 * 60 * 1000);
    expect(at90m.stale_truncated).toBe(false);
    expect(at90m.session?.status).toBe("running");

    const after90m = await getCurrentFocusLocalWithMeta(db, t0 + 90 * 60 * 1000 + 1000);
    expect(after90m.stale_truncated).toBe(true);
    expect(after90m.stale_minutes).toBe(90);
    expect(after90m.session).toBeNull();

    // 4) Manual log local + overlap reject
    const manualEnd = new Date(Date.now() - 10 * 60 * 1000).toISOString();
    await logManualFocusLocal(db, { ended_at: manualEnd, duration_minutes: 15 });
    await expect(
      logManualFocusLocal(db, { ended_at: manualEnd, duration_minutes: 15 }),
    ).rejects.toThrow("重叠");

    // 5) Break timer is pure memory (never writes Dexie/outbox) & auth.reset() clears focus
    const sessionsBefore = await db.focus_sessions.count();
    const outboxBefore = await db.sync_outbox.count();
    const focusStore = useFocus();
    focusStore.startBreak("short", 5);
    expect(focusStore.breakActive).toBe(true);
    expect(await db.focus_sessions.count()).toBe(sessionsBefore);
    expect(await db.sync_outbox.count()).toBe(outboxBefore);

    useAuth().reset();
    expect(focusStore.breakActive).toBe(false);
    expect(focusStore.session).toBeNull();
  });

  it("F-01 & F-08: enforces edge-erasure protection matrix, started_at writeback, and existing.target_minutes stale cap", () => {
    const uid = trackUid(914);
    const server = new MockSyncServer();
    server.activeUserId = uid;

    const baseMs = Date.now() - 3_600_000;
    const isoAt = (sec: number) => new Date(baseMs + sec * 1000).toISOString();

    const seedSession = (
      id: number,
      uuid: string,
      intervals: Array<{ start_at: string; end_at: string }>,
      targetMinutes = 25,
      accumulatedSeconds?: number,
    ) => {
      const acc =
        accumulatedSeconds ??
        intervals.reduce(
          (sum, iv) => sum + Math.floor((Date.parse(iv.end_at) - Date.parse(iv.start_at)) / 1000),
          0,
        );
      server.focuses.set(uid, [
        {
          entity: "focus_session",
          id,
          user_id: uid,
          client_uuid: uuid,
          task_id: null,
          status: "paused",
          target_minutes: targetMinutes,
          started_at: intervals[0].start_at,
          ended_at: null,
          last_resumed_at: null,
          accumulated_seconds: acc,
          intervals,
          version: 1,
          sync_seq: 1,
          created_at: intervals[0].start_at,
        },
      ]);
    };

    const pushFocus = (uuid: string, payload: Record<string, unknown>, baseVersion = 1) => {
      const res = server.processPush(uid, {
        ops: [
          {
            op_id: uuidv7(),
            entity: "focus_session",
            client_uuid: uuid,
            action: "upsert",
            base_version: baseVersion,
            client_updated_at: new Date().toISOString(),
            payload,
          },
        ],
      });
      return (res.body as { results: Array<{ status: string; code?: string }> }).results[0];
    };

    // 1) Single-interval partial cover (no prefix, no suffix, shrinks edge) -> REJECTED
    const u1 = uuidv7();
    seedSession(1, u1, [{ start_at: isoAt(0), end_at: isoAt(120) }]);
    expect(
      pushFocus(u1, {
        status: "paused",
        accumulated_seconds: 60,
        intervals: [{ start_at: isoAt(30), end_at: isoAt(90) }],
      }).status,
    ).toBe("rejected");

    // 2) Multi-interval partial overlap (no prefix, no suffix, erases outer edges) -> REJECTED
    const u2 = uuidv7();
    seedSession(2, u2, [
      { start_at: isoAt(0), end_at: isoAt(60) },
      { start_at: isoAt(120), end_at: isoAt(180) },
    ]);
    expect(
      pushFocus(u2, {
        status: "paused",
        accumulated_seconds: 120,
        intervals: [{ start_at: isoAt(30), end_at: isoAt(150) }],
      }).status,
    ).toBe("rejected");

    // 3) Prefix-only preservation -> ACCEPTED (existing [0,60] preserved + incoming [120,180])
    const u3 = uuidv7();
    seedSession(3, u3, [{ start_at: isoAt(0), end_at: isoAt(60) }]);
    expect(
      pushFocus(u3, {
        status: "paused",
        accumulated_seconds: 120,
        intervals: [{ start_at: isoAt(120), end_at: isoAt(180) }],
      }).status,
    ).toBe("applied");
    expect(server.focuses.get(uid)![0].intervals).toHaveLength(2);

    // 4) Suffix-only preservation -> ACCEPTED (incoming [0,60] + existing [120,180] preserved)
    const u4 = uuidv7();
    seedSession(4, u4, [{ start_at: isoAt(120), end_at: isoAt(180) }]);
    expect(
      pushFocus(u4, {
        status: "paused",
        started_at: isoAt(0),
        accumulated_seconds: 120,
        intervals: [{ start_at: isoAt(0), end_at: isoAt(60) }],
      }).status,
    ).toBe("applied");
    expect(server.focuses.get(uid)![0].intervals).toHaveLength(2);
    // F-08: started_at writeback verified!
    expect(server.focuses.get(uid)![0].started_at).toBe(isoAt(0));

    // 5) Prefix + suffix preservation -> ACCEPTED (existing [0,60] & [240,300] preserved + incoming [120,180])
    const u5 = uuidv7();
    seedSession(5, u5, [
      { start_at: isoAt(0), end_at: isoAt(60) },
      { start_at: isoAt(240), end_at: isoAt(300) },
    ]);
    expect(
      pushFocus(u5, {
        status: "paused",
        accumulated_seconds: 180,
        intervals: [{ start_at: isoAt(120), end_at: isoAt(180) }],
      }).status,
    ).toBe("applied");
    expect(server.focuses.get(uid)![0].intervals).toHaveLength(3);

    // 6) Full replacement covering [0,180] -> ACCEPTED
    const u6 = uuidv7();
    seedSession(6, u6, [
      { start_at: isoAt(0), end_at: isoAt(60) },
      { start_at: isoAt(120), end_at: isoAt(180) },
    ]);
    expect(
      pushFocus(u6, {
        status: "paused",
        accumulated_seconds: 180,
        intervals: [{ start_at: isoAt(0), end_at: isoAt(180) }],
      }).status,
    ).toBe("applied");
    expect(server.focuses.get(uid)![0].intervals).toHaveLength(1);

    // 7) F-08: Historical stale cap uses existing.target_minutes (25*60=1500), NOT incoming target_minutes (90*60=5400)
    const u7 = uuidv7();
    seedSession(7, u7, [{ start_at: isoAt(0), end_at: isoAt(2000) }], 25, 1500);
    // Changing intervals/accumulated while raising target_minutes=90 MUST still be rejected because existing is historical stale!
    expect(
      pushFocus(u7, {
        status: "completed",
        target_minutes: 90,
        ended_at: isoAt(2000),
        accumulated_seconds: 2000,
        intervals: [{ start_at: isoAt(0), end_at: isoAt(2000) }],
      }).status,
    ).toBe("rejected");
    // Unchanged stale ledger & accumulated -> ACCEPTED
    expect(
      pushFocus(u7, {
        status: "completed",
        ended_at: isoAt(2000),
        accumulated_seconds: 1500,
        intervals: [{ start_at: isoAt(0), end_at: isoAt(2000) }],
      }).status,
    ).toBe("applied");
  });

  it("F-02 & F-07: cacheFocusFromRest preserves <1s historical tail, avoids double-count on repeated REST refresh, and clamps break durations cleanly", async () => {
    const uid = trackUid(915);
    const db = (await openUserDb(uid))!;
    const epoch = getRuntimeAuthEpoch();

    const t0Ms = Date.now() - 30_000;
    const histStartIso = new Date(t0Ms - 500).toISOString(); // <1s before T0!
    const histEndIso = new Date(t0Ms - 100).toISOString();
    const t0Iso = new Date(t0Ms).toISOString();
    const t2Iso = new Date(t0Ms + 10_000).toISOString();
    const t3Iso = new Date(t0Ms + 20_000).toISOString();
    const uuid = uuidv7();

    // Seed Dexie with a closed historical tail starting 500ms before T0
    await db.focus_sessions.put({
      client_uuid: uuid,
      server_id: 99,
      local_id: 99,
      task_client_uuid: null,
      task_server_id: null,
      task_title: null,
      status: "running",
      target_minutes: 25,
      started_at: histStartIso,
      ended_at: null,
      last_resumed_at: t0Iso,
      accumulated_seconds: 0,
      intervals: [{ start_at: histStartIso, end_at: histEndIso }],
      version: 1,
      sync_seq: 1,
      created_at: histStartIso,
      local_pending: 0,
    });

    // First REST refresh at T2: historical closed interval [T0-500ms, T0-100ms] MUST be preserved, [T0, T2] appended
    await cacheFocusFromRest(
      db,
      {
        id: 99,
        client_uuid: uuid,
        status: "running",
        target_minutes: 25,
        accumulated_seconds: 10,
        remaining_seconds: 1490,
        progress: 10 / 1500,
        server_now: t2Iso,
        started_at: histStartIso,
        ended_at: null,
        last_resumed_at: t0Iso,
        version: 1,
        task: null,
      },
      uid,
      epoch,
    );
    const afterFirst = await db.focus_sessions.get(uuid);
    expect(afterFirst?.intervals).toEqual([
      { start_at: histStartIso, end_at: histEndIso },
      { start_at: t0Iso, end_at: t2Iso },
    ]);
    expect(afterFirst?.last_resumed_at).toBe(t2Iso);

    // Second REST refresh at T3: updates [T0, T2] -> [T0, T3] in place without duplicating!
    await cacheFocusFromRest(
      db,
      {
        id: 99,
        client_uuid: uuid,
        status: "running",
        target_minutes: 25,
        accumulated_seconds: 20,
        remaining_seconds: 1480,
        progress: 20 / 1500,
        server_now: t3Iso,
        started_at: histStartIso,
        ended_at: null,
        last_resumed_at: t0Iso,
        version: 1,
        task: null,
      },
      uid,
      epoch,
    );
    const afterSecond = await db.focus_sessions.get(uuid);
    expect(afterSecond?.intervals).toEqual([
      { start_at: histStartIso, end_at: histEndIso },
      { start_at: t0Iso, end_at: t3Iso },
    ]);
    expect(afterSecond?.last_resumed_at).toBe(t3Iso);

    // F-07: Break duration clamping (short / long / custom / boundary 0, -5, 1, 60, 999) + zero Dexie/outbox writes
    const sessionsBefore = await db.focus_sessions.count();
    const outboxBefore = await db.sync_outbox.count();
    const focusStore = useFocus();

    focusStore.startBreak("short");
    expect(focusStore.breakDurationSec).toBe(5 * 60);
    focusStore.startBreak("long");
    expect(focusStore.breakDurationSec).toBe(15 * 60);
    focusStore.startBreak("short", 1);
    expect(focusStore.breakDurationSec).toBe(60);
    focusStore.startBreak("short", -5);
    expect(focusStore.breakDurationSec).toBe(60);
    focusStore.startBreak("short", 0);
    expect(focusStore.breakDurationSec).toBe(5 * 60);
    focusStore.startBreak("long", 60);
    expect(focusStore.breakDurationSec).toBe(60 * 60);
    focusStore.startBreak("long", 120);
    expect(focusStore.breakDurationSec).toBe(60 * 60);
    focusStore.skipBreak();

    expect(await db.focus_sessions.count()).toBe(sessionsBefore);
    expect(await db.sync_outbox.count()).toBe(outboxBefore);
  });
});
