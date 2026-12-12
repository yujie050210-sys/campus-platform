import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import Dexie from "dexie";
import { uuidv7, _resetUuidv7ClockForTest } from "../uuidv7";
import {
  CampusLocalDB,
  closeActiveUserDb,
  getActiveLocalDb,
  hasIndexedDB,
  openUserDb,
} from "../db";
import { cleanupOfflineTestEnv, trackTestUserId } from "./testHelpers";

const UUIDV7_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

describe("h1: UUIDv7 & Dexie schema persistence", () => {
  afterEach(async () => {
    vi.restoreAllMocks();
    _resetUuidv7ClockForTest();
    await cleanupOfflineTestEnv([101, 102, 103]);
  });

  it("generates RFC 9562 v7 UUIDs, handles 1000 same-ms monotonic IDs and clock rollback", () => {
    _resetUuidv7ClockForTest();
    const fixedNow = 1_764_000_000_000;
    const nowSpy = vi.spyOn(Date, "now").mockReturnValue(fixedNow);

    const sameMsIds: string[] = [];
    const seen = new Set<string>();
    for (let i = 0; i < 1000; i += 1) {
      const id = uuidv7();
      expect(id).toMatch(UUIDV7_RE);
      expect(seen.has(id)).toBe(false);
      seen.add(id);
      if (i > 0) {
        expect(id > sameMsIds[i - 1]).toBe(true);
      }
      sameMsIds.push(id);
    }

    // Clock rollback by 500ms must remain strictly monotonic and collision-free
    nowSpy.mockReturnValue(fixedNow - 500);
    const rolled1 = uuidv7();
    const rolled2 = uuidv7();
    expect(rolled1).toMatch(UUIDV7_RE);
    expect(rolled2).toMatch(UUIDV7_RE);
    expect(rolled1 > sameMsIds[sameMsIds.length - 1]).toBe(true);
    expect(rolled2 > rolled1).toBe(true);
  });

  it("initializes lazily per-user DB with exact 12 stores (Dexie v2), indexes, 9 sync_meta keys, and survives close/reopen", async () => {
    trackTestUserId(101);
    trackTestUserId(102);

    expect(hasIndexedDB()).toBe(true);
    expect(getActiveLocalDb()).toBeNull();

    const db101 = await openUserDb(101);
    expect(db101).not.toBeNull();
    expect(db101!.name).toBe("campus_local_u101");
    expect(getActiveLocalDb()).toBe(db101);

    // All 12 declared tables exist (v1 10 tables + M3-D v2 2 tables)
    const storeNames = db101!.tables.map((t) => t.name).sort();
    expect(storeNames).toEqual([
      "cached_documents",
      "cached_search_chunks",
      "cached_snapshots",
      "daily_checkins",
      "focus_sessions",
      "offline_pdf_blobs",
      "personal_wiki_pages",
      "study_plans",
      "study_tasks",
      "sync_meta",
      "sync_outbox",
      "user_preferences",
    ]);

    // Verify all 9 sync_meta fixed keys initialized
    const metaRows = await db101!.sync_meta.toArray();
    const metaKeys = metaRows.map((r) => r.key).sort();
    expect(metaKeys).toEqual([
      "auth_epoch",
      "conflicts",
      "cursor",
      "cursor_entity",
      "cursor_id",
      "last_synced_at",
      "next_local_id",
      "owner_user_id",
      "pref_client_uuid",
    ]);
    expect(await db101!.sync_meta.get("owner_user_id")).toEqual({ key: "owner_user_id", value: 101 });
    expect(await db101!.sync_meta.get("auth_epoch")).toEqual({ key: "auth_epoch", value: 1 });
    expect(await db101!.sync_meta.get("cursor")).toEqual({ key: "cursor", value: -1 });

    // Verify compound indexes and write durability across db.close() + reopen
    const taskUuid = uuidv7();
    await db101!.study_tasks.put({
      client_uuid: taskUuid,
      server_id: null,
      local_id: -1,
      plan_client_uuid: null,
      plan_server_id: null,
      title: "Persist Check",
      scheduled_date: "2026-11-24",
      planned_start_time: "09:00",
      estimated_minutes: 30,
      priority: "high",
      status: "todo",
      kind: "task",
      due_at: null,
      completed_at: null,
      version: null,
      sync_seq: 0,
      deleted_at: null,
      created_at: "2026-11-24T01:00:00.000Z",
      updated_at: "2026-11-24T01:00:00.000Z",
      local_pending: 1,
    });
    await db101!.sync_outbox.add({
      op_id: uuidv7(),
      entity: "study_task",
      client_uuid: taskUuid,
      action: "upsert",
      client_updated_at: "2026-11-24T01:00:00.000Z",
      payload: { title: "Persist Check", scheduled_date: "2026-11-24" },
      status: "pending",
      attempt_count: 0,
      retry_count: 0,
      next_retry_at: 100,
      last_error: null,
      created_at: "2026-11-24T01:00:00.000Z",
      entity_title: "Persist Check",
      reconcile_sync_seq: null,
    });

    await closeActiveUserDb();
    expect(getActiveLocalDb()).toBeNull();

    // External Dexie instance verification
    const reopened = new CampusLocalDB(101);
    await reopened.open();
    const byCompoundTask = await reopened.study_tasks
      .where("[scheduled_date+status]")
      .equals(["2026-11-24", "todo"])
      .toArray();
    expect(byCompoundTask).toHaveLength(1);
    expect(byCompoundTask[0].title).toBe("Persist Check");

    const byCompoundOutbox = await reopened.sync_outbox
      .where("[status+next_retry_at]")
      .between(["pending", Dexie.minKey], ["pending", 200])
      .toArray();
    expect(byCompoundOutbox).toHaveLength(1);

    // Ensure cached_search_chunks does not index text/content
    const chunkSchema = reopened.table("cached_search_chunks").schema;
    expect(chunkSchema.indexes.map((idx) => idx.name)).not.toContain("text");
    expect(chunkSchema.indexes.map((idx) => idx.name)).not.toContain("content");

    // M3-D: Ensure personal_wiki_pages does not index body_md or compiled_candidate_md
    const wikiSchema = reopened.table("personal_wiki_pages").schema;
    expect(wikiSchema.indexes.map((idx) => idx.name)).not.toContain("body_md");
    expect(wikiSchema.indexes.map((idx) => idx.name)).not.toContain("compiled_candidate_md");
    reopened.close();

    // Separate user uses separate DB
    const db102 = await openUserDb(102);
    expect(db102!.name).toBe("campus_local_u102");
    expect(await db102!.study_tasks.count()).toBe(0);
  });

  it("upgrades existing Dexie v1 database losslessly to v2 while preserving v1 rows and 9 sync_meta keys", async () => {
    trackTestUserId(103);
    // Simulate a legacy v1 DB created prior to M3-D
    const legacy = new Dexie("campus_local_u103");
    legacy.version(1).stores({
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
    });
    await legacy.open();
    const preservedUuid = uuidv7();
    await legacy.table("study_tasks").put({
      client_uuid: preservedUuid,
      server_id: 99,
      local_id: 99,
      plan_client_uuid: null,
      plan_server_id: null,
      title: "v1 Legacy Task",
      scheduled_date: "2026-11-28",
      planned_start_time: null,
      estimated_minutes: 25,
      priority: "normal",
      status: "todo",
      kind: "task",
      due_at: null,
      completed_at: null,
      version: 1,
      sync_seq: 5,
      deleted_at: null,
      created_at: "2026-11-28T00:00:00.000Z",
      updated_at: "2026-11-28T00:00:00.000Z",
      local_pending: 0,
    });
    legacy.close();

    // Open with v2 CampusLocalDB
    const upgraded = await openUserDb(103);
    expect(upgraded).not.toBeNull();
    expect(upgraded!.verno).toBe(2);
    const task = await upgraded!.study_tasks.get(preservedUuid);
    expect(task?.title).toBe("v1 Legacy Task");

    // Verify new v2 stores are operational and sync_meta still has exact 9 keys
    const wikiUuid = uuidv7();
    await upgraded!.personal_wiki_pages.put({
      client_uuid: wikiUuid,
      server_id: null,
      local_id: -1,
      slug: "algo-dp",
      title: "动态规划笔记",
      category: "算法",
      body_md: "# 动态规划\n状态转移方程",
      backlinks_json: [],
      status: "edited",
      has_user_edits: true,
      has_pending_candidate: false,
      source_document_ids: [],
      version: null,
      sync_seq: 0,
      deleted_at: null,
      delete_reason: null,
      created_at: "2026-11-30T00:00:00.000Z",
      updated_at: "2026-11-30T00:00:00.000Z",
      local_pending: 1,
    });
    expect((await upgraded!.personal_wiki_pages.get(wikiUuid))?.slug).toBe("algo-dp");

    const metaKeys = (await upgraded!.sync_meta.toArray()).map((r) => r.key).sort();
    expect(metaKeys).toHaveLength(9);
  });
});
