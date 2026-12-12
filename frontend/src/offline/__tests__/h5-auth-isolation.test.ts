import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import { ElMessage } from "element-plus";
import Dexie from "dexie";
import { api, onUnauthorized } from "../../api/client";
import { useAuth } from "../../stores/auth";
import { useFocus } from "../../stores/focus";
import PrivacyPage from "../../views/PrivacyPage.vue";
import LibraryPage from "../../views/LibraryPage.vue";
import type { FocusSession, LibraryDocument, ReaderDocument } from "../../api/types";
import {
  assertWriteGate,
  CampusLocalDB,
  clearPrivacyScopesLocal,
  closeActiveUserDb,
  getActiveLocalDb,
  getActiveOfflineUserId,
  getConflicts,
  getRuntimeAuthEpoch,
  openUserDb,
  WriteGateError,
} from "../db";
import {
  AuthFormUnauthorizedError,
  getAuthSessionGen,
  installAuthFetchGuard,
  isSessionStaleError,
  LAST_USER_STORAGE_KEY,
  readLastUser,
  saveLastUser,
  uninstallAuthFetchGuard,
} from "../network";
import { createTaskLocal, saveSnapshot } from "../repository";
import {
  cacheDocumentCatalog,
  cacheReaderDocument,
  removeCachedDoc,
  searchOfflineBm25,
} from "../bm25";
import {
  createAppUnauthorizedHandler,
  flushOutbox,
  getSyncSnapshot,
  pullSince,
  setSyncHooks,
  startSyncForUser,
  syncNow,
} from "../syncEngine";
import { MockSyncServer } from "./mockSyncServer";
import {
  cleanupOfflineTestEnv,
  freshTestPinia,
  setNavigatorOnline,
  trackTestUserId,
} from "./testHelpers";

const userA = {
  id: 1,
  username: "alice",
  role: "student" as const,
  display_name: "Alice",
  department: "CS",
  grade: "2023",
};

const userB = {
  id: 2,
  username: "bob",
  role: "student" as const,
  display_name: "Bob",
  department: "Math",
  grade: "2023",
};

describe("h5: Auth expiry, runtime epoch, multi-user isolation & privacy cleanup", () => {
  const wrappers: Array<ReturnType<typeof mount>> = [];

  afterEach(async () => {
    for (const w of wrappers.splice(0)) {
      w.unmount();
    }
    onUnauthorized(() => {});
    setSyncHooks({
      onAuthExpired: undefined,
      onCsrfRefreshed: undefined,
      onDataChanged: undefined,
    });
    uninstallAuthFetchGuard();
    vi.restoreAllMocks();
    await cleanupOfflineTestEnv([1, 2]);
  });

  it("fetchMe 401 touches ZERO Dexie, does not fabricate last_user, bumps runtimeAuthEpoch, and re-login aligns persisted epoch", async () => {
    freshTestPinia();
    trackTestUserId(1);
    const auth = useAuth();
    const openSpy = vi.spyOn(CampusLocalDB.prototype, "open");

    // 1. Anonymous 401 when last_user absent: must stay absent and touch zero Dexie
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ code: "UNAUTHORIZED", message: "401" }), { status: 401 }),
    ) as never;
    const epochBefore = getRuntimeAuthEpoch();
    await auth.fetchMe();
    expect(auth.user).toBeNull();
    expect(openSpy).not.toHaveBeenCalled();
    expect(localStorage.getItem(LAST_USER_STORAGE_KEY)).toBeNull();
    expect(getRuntimeAuthEpoch()).toBe(epochBefore + 1);

    // 2. When last_user exists, fetchMe 401 marks expired=true with zero Dexie access
    saveLastUser(userA, false);
    const epochMid = getRuntimeAuthEpoch();
    await auth.fetchMe();
    expect(openSpy).not.toHaveBeenCalled();
    expect(readLastUser()?.expired).toBe(true);
    expect(getRuntimeAuthEpoch()).toBe(epochMid + 1);

    // 3. Same user re-logs in -> opens DB with persisted auth_epoch aligned & resumes sync cleanly
    openSpy.mockRestore();
    const server = new MockSyncServer();
    server.installOnGlobalFetch();
    setNavigatorOnline(true);

    // Seed offline op beforehand via direct open first
    const dbInitial = (await openUserDb(1))!;
    const initialPersistedEpoch = ((await dbInitial.sync_meta.get("auth_epoch"))?.value as number) || 1;
    await createTaskLocal(dbInitial, { title: "Before Expiry", scheduled_date: "2026-11-24" });
    await closeActiveUserDb();

    // Simulate expired login flag & login flow
    saveLastUser(userA, true);
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/login")) {
        return new Response(
          JSON.stringify({
            user: userA,
            csrf_token: "csrf-new",
            demo_mode: false,
            model_provider: "mock",
            app_name: "app",
            school: "cqu",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return server["handleFetch"](input, init);
    }) as never;

    await auth.login("alice", "password123");
    await syncNow();

    expect(readLastUser()?.expired).toBe(false);
    // External Dexie verification of persisted auth_epoch bump
    const ext = new Dexie("campus_local_u1");
    ext.version(1).stores({ sync_meta: "key", sync_outbox: "++seq, &op_id, status" });
    await ext.open();
    const metaEpoch = (await ext.table("sync_meta").get("auth_epoch")) as { value: number };
    expect(metaEpoch.value).toBeGreaterThan(initialPersistedEpoch);
    expect(await ext.table("sync_outbox").count()).toBe(0);
    ext.close();

    expect(server.tasks.get(1)?.some((t) => t.title === "Before Expiry")).toBe(true);
  });

  it("aligns runtimeAuthEpoch identically to persisted sync_meta.auth_epoch when same user re-logins while DB stays open after fetchMe 401", async () => {
    freshTestPinia();
    trackTestUserId(1);
    const auth = useAuth();
    const server = new MockSyncServer();
    server.installOnGlobalFetch();
    setNavigatorOnline(true);

    // Open DB and keep it OPEN across fetchMe 401 -> login
    const db = (await openUserDb(1))!;
    const before = ((await db.sync_meta.get("auth_epoch"))?.value as number) ?? 1;
    const staleEpoch = getRuntimeAuthEpoch();

    saveLastUser(userA, false);
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(JSON.stringify({ code: "UNAUTHORIZED", message: "401" }), { status: 401 });
      }
      if (url.endsWith("/api/v1/auth/login")) {
        return new Response(
          JSON.stringify({
            user: userA,
            csrf_token: "csrf-aligned",
            demo_mode: false,
            model_provider: "mock",
            app_name: "app",
            school: "cqu",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return server["handleFetch"](input, init);
    }) as never;

    await auth.fetchMe();
    expect(readLastUser()?.expired).toBe(true);
    // fetchMe 401 bumped memory runtimeAuthEpoch without touching Dexie
    expect(getRuntimeAuthEpoch()).toBe(staleEpoch + 1);
    expect((await db.sync_meta.get("auth_epoch"))?.value).toBe(before);

    // Same user re-logins while DB is still open -> persisted epoch bumped & runtimeAuthEpoch aligned (NO extra +1)
    await auth.login("alice", "password123");
    const afterRow = await db.sync_meta.get("auth_epoch");
    const after = afterRow?.value as number;
    expect(after).toBeGreaterThan(before);
    expect(getRuntimeAuthEpoch()).toBe(after);
    await expect(assertWriteGate(db, 1, staleEpoch)).rejects.toThrow(WriteGateError);
  });

  it("isolates User A vs User B completely and rejects delayed callbacks with triple write-gate assertions", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    freshTestPinia();
    const server = new MockSyncServer();
    server.installOnGlobalFetch();

    // User A creates task offline and captures in-flight context
    const dbA = (await startSyncForUser(userA))!;
    const capturedEpochA = getRuntimeAuthEpoch();
    await createTaskLocal(dbA, { title: "Alice Private Task", scheduled_date: "2026-11-24" });

    // Switch to User B (online for B)
    server.activeUserId = 2;
    const dbB = (await startSyncForUser(userB))!;
    await createTaskLocal(dbB, { title: "Bob Private Task", scheduled_date: "2026-11-24" });
    await syncNow();

    // Triple write-gate assertion: delayed callback from User A targeting dbA must throw WriteGateError
    await expect(assertWriteGate(dbA, 1, capturedEpochA)).rejects.toThrow(WriteGateError);
    // Delayed callback from User A attempting to write with user A ID onto dbB must also throw WriteGateError
    await expect(assertWriteGate(dbB, 1, capturedEpochA)).rejects.toThrow(WriteGateError);
    // Stale epoch on current active DB dbB must also throw WriteGateError
    await expect(assertWriteGate(dbB, 2, capturedEpochA)).rejects.toThrow(WriteGateError);

    // Server user 2 must ONLY see Bob's task, never Alice's
    expect(server.tasks.get(2)?.map((t) => t.title)).toEqual(["Bob Private Task"]);
    expect(server.tasks.get(1) ?? []).toHaveLength(0);

    // Verify A's outbox remained intact on logout/switch while empty outbox logout clears readonly caches
    const extA = new Dexie("campus_local_u1");
    extA.version(1).stores({ sync_outbox: "++seq, &op_id, status" });
    await extA.open();
    expect(await extA.table("sync_outbox").count()).toBe(1);
    extA.close();

    const auth = useAuth();
    auth.user = userB;
    await cacheReaderDocument(dbB, {
      id: 77,
      title: "Temp Doc",
      category: "校园",
      scope: "campus",
      is_demo: false,
      applies: true,
      applies_reason: "",
      version: {
        id: 77,
        document_id: 77,
        version_no: 1,
        status: "published",
        publisher: "教务处",
        source_url: "",
        file_name: "a.txt",
        file_type: "txt",
        published_at: null,
        effective_at: null,
        expires_at: null,
        departments: [],
        grades: [],
        chunk_count: 1,
        embedding_dimension: 0,
        build_state: "done",
        needs_ocr: false,
        error_message: "",
        withdraw_reason: "",
        is_demo: false,
        created_at: "2026-11-24T00:00:00Z",
      },
      versions: [],
      previous_version_no: null,
      version_changes: [],
      sections: [{ id: "s1", heading: "h1", paragraphs: [{ id: 1, text: "hello", page: 1, locator_text: "p1", cited: 0, hit: false }] }],
      paragraph_count: 1,
      notice: "",
    });
    expect(await dbB.cached_documents.count()).toBe(1);

    globalThis.fetch = vi.fn().mockResolvedValue(new Response("{}", { status: 200 })) as never;
    await auth.logout();
    // Outbox of B was empty -> readonly caches wiped cleanly
    const extB = new Dexie("campus_local_u2");
    extB.version(1).stores({ cached_documents: "doc_id", cached_search_chunks: "chunk_key" });
    await extB.open();
    expect(await extB.table("cached_documents").count()).toBe(0);
    expect(await extB.table("cached_search_chunks").count()).toBe(0);
    extB.close();
  });

  it("clears only requested privacy scopes and preserves unrelated local scopes", async () => {
    trackTestUserId(1);
    const db = (await openUserDb(1))!;
    await createTaskLocal(db, { title: "Keep Study Task", scheduled_date: "2026-11-24" });
    await saveSnapshot(db, "timetable:2026-1", { ok: true });
    await saveSnapshot(db, "graduation", { ok: true });

    const makeReader = (id: number, scope: "personal" | "campus") => ({
      id,
      title: `Doc-${scope}`,
      category: "资料",
      scope,
      is_demo: false,
      applies: true,
      applies_reason: "",
      version: {
        id,
        document_id: id,
        version_no: 1,
        status: "published" as const,
        publisher: "",
        source_url: "",
        file_name: "a.txt",
        file_type: "txt",
        published_at: null,
        effective_at: null,
        expires_at: null,
        departments: [],
        grades: [],
        chunk_count: 1,
        embedding_dimension: 0,
        build_state: "done",
        needs_ocr: false,
        error_message: "",
        withdraw_reason: "",
        is_demo: false,
        created_at: "2026-11-24T00:00:00Z",
      },
      versions: [],
      previous_version_no: null,
      version_changes: [],
      sections: [
        {
          id: "s1",
          heading: "正文",
          paragraphs: [{ id: id * 10, text: `${scope} secret content`, page: 1, locator_text: "P1", cited: 0, hit: false }],
        },
      ],
      paragraph_count: 1,
      notice: "",
    });
    await cacheReaderDocument(db, makeReader(11, "personal"));
    await cacheReaderDocument(db, makeReader(12, "campus"));

    // Clear personal_documents ONLY -> study & campus doc & academics untouched
    await clearPrivacyScopesLocal(db, ["personal_documents"], 1, getRuntimeAuthEpoch());
    expect(await db.cached_documents.get(11)).toBeUndefined();
    expect(await db.cached_documents.get(12)).toBeDefined();
    expect(await db.study_tasks.count()).toBe(1);
    expect(await db.cached_snapshots.get("timetable:2026-1")).toBeDefined();

    // Clear study ONLY -> study tables wiped, cursor reset, campus doc & timetable untouched
    await clearPrivacyScopesLocal(db, ["study"], 1, getRuntimeAuthEpoch());
    expect(await db.study_tasks.count()).toBe(0);
    expect((await db.sync_meta.get("cursor"))?.value).toBe(-1);
    expect(await db.cached_snapshots.get("timetable:2026-1")).toBeDefined();

    // Clear academics ONLY -> timetable & graduation cleared, campus doc untouched
    await clearPrivacyScopesLocal(db, ["academics"], 1, getRuntimeAuthEpoch());
    expect(await db.cached_snapshots.get("timetable:2026-1")).toBeUndefined();
    expect(await db.cached_snapshots.get("graduation")).toBeUndefined();
    expect(await db.cached_documents.get(12)).toBeDefined();
  });

  it("persists and aligns sync_meta.auth_epoch with runtimeAuthEpoch on user switches and fresh logins", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    freshTestPinia();
    const server = new MockSyncServer();
    setNavigatorOnline(true);

    // Direct switch via startSyncForUser A -> B
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      return server["handleFetch"](input, init);
    }) as never;

    await startSyncForUser(userA);
    const dbB = (await startSyncForUser(userB))!;
    const persistedB1 = (await dbB.sync_meta.get("auth_epoch"))?.value as number;
    expect(persistedB1).toBeGreaterThan(1);
    expect(getRuntimeAuthEpoch()).toBe(persistedB1);

    // Switch back B -> A via direct openUserDb
    const dbA2 = (await openUserDb(1))!;
    const persistedA2 = (await dbA2.sync_meta.get("auth_epoch"))?.value as number;
    expect(persistedA2).toBeGreaterThan(persistedB1);
    expect(getRuntimeAuthEpoch()).toBe(persistedA2);
    await expect(assertWriteGate(dbB, 2, persistedB1)).rejects.toThrow(WriteGateError);

    // Full login A -> logout -> login B flow
    const auth = useAuth();
    let activeMockUser = userA;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/login")) {
        const body = JSON.parse(String(init?.body || "{}")) as { username?: string };
        activeMockUser = body.username === "bob" ? userB : userA;
        server.activeUserId = activeMockUser.id;
        return new Response(
          JSON.stringify({
            user: activeMockUser,
            csrf_token: `csrf-${activeMockUser.id}`,
            demo_mode: false,
            model_provider: "mock",
            app_name: "app",
            school: "cqu",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/auth/logout")) {
        return new Response("{}", { status: 200 });
      }
      return server["handleFetch"](input, init);
    }) as never;

    await auth.login("alice", "pw");
    const epochAfterLoginA = getRuntimeAuthEpoch();
    await auth.logout();
    await auth.login("bob", "pw");

    const extB = new Dexie("campus_local_u2");
    extB.version(1).stores({ sync_meta: "key" });
    await extB.open();
    const persistedAfterLoginB = ((await extB.table("sync_meta").get("auth_epoch")) as { value: number })?.value;
    extB.close();

    expect(persistedAfterLoginB).toBeGreaterThan(epochAfterLoginA);
    expect(getRuntimeAuthEpoch()).toBe(persistedAfterLoginB);
  });

  it("P1-1: ignores delayed sync push/pull 401 from User A after switching to User B (zero effect on B auth/last_user/epoch/sync status)", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    freshTestPinia();
    const auth = useAuth();
    setNavigatorOnline(true);

    let resolvePush401!: (r: Response) => void;
    let pushStartedResolve!: () => void;
    const pushStarted = new Promise<void>((r) => {
      pushStartedResolve = r;
    });

    const expiredHookSpy = vi.fn(() => {
      auth.reset();
    });
    setSyncHooks({ onAuthExpired: expiredHookSpy });

    globalThis.fetch = vi.fn(() =>
      Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    ) as never;

    // 1. User A starts sync cleanly, then queues a task and fires an in-flight /sync/push
    auth.user = userA;
    saveLastUser(userA, false);
    const dbA = (await startSyncForUser(userA))!;
    await flushPromises();
    await new Promise((r) => setTimeout(r, 20));
    await createTaskLocal(dbA, { title: "Alice Inflight Push", scheduled_date: "2026-11-24" });

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/sync/push") && init?.method === "POST") {
        pushStartedResolve();
        return new Promise<Response>((resolve) => {
          resolvePush401 = resolve;
        });
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;

    const delayedPushPromise = syncNow();
    await pushStarted;

    // 2. Switch to User B while A's push is still in-flight
    auth.user = userB;
    saveLastUser(userB, false);
    globalThis.fetch = vi.fn(() => {
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 10, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;

    const dbB = (await startSyncForUser(userB))!;
    await flushPromises();
    await new Promise((r) => setTimeout(r, 20));
    const epochB = getRuntimeAuthEpoch();
    const persistedB = (await dbB.sync_meta.get("auth_epoch"))?.value as number;
    expect((await getSyncSnapshot()).status).toBe("idle");

    // 3. User A's delayed push resolves 401 now that B is active -> ZERO impact on B
    resolvePush401(
      new Response(JSON.stringify({ code: "UNAUTHORIZED" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await delayedPushPromise;
    await flushPromises();

    expect(expiredHookSpy).not.toHaveBeenCalled();
    expect(auth.user?.id).toBe(2);
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });
    expect(getRuntimeAuthEpoch()).toBe(epochB);
    expect((await dbB.sync_meta.get("auth_epoch"))?.value).toBe(persistedB);
    expect((await getSyncSnapshot()).status).toBe("idle");

    // 4. Also verify delayed /sync/pull 401 starting while User A is active, switching to User B, then resolving 401
    let resolvePull401!: (r: Response) => void;
    let pullStartedResolve!: () => void;
    const pullStarted = new Promise<void>((r) => {
      pullStartedResolve = r;
    });
    auth.user = userA;
    saveLastUser(userA, false);
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      if (String(input).includes("/api/v1/sync/pull")) {
        pullStartedResolve();
        return new Promise<Response>((resolve) => {
          resolvePull401 = resolve;
        });
      }
      return Promise.resolve(new Response("{}", { status: 200 }));
    }) as never;
    const dbA2 = (await openUserDb(1, { bumpPersistedEpoch: true }))!;
    const epochA2 = getRuntimeAuthEpoch();
    const delayedPullPromise = pullSince(dbA2, 1, epochA2);
    await pullStarted;

    // Switch back to User B while A's /sync/pull is in-flight
    auth.user = userB;
    saveLastUser(userB, false);
    globalThis.fetch = vi.fn(() => {
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 10, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;
    const dbB2 = (await startSyncForUser(userB))!;
    await flushPromises();
    await new Promise((r) => setTimeout(r, 20));
    const epochB2 = getRuntimeAuthEpoch();
    const persistedB2 = (await dbB2.sync_meta.get("auth_epoch"))?.value as number;
    expect((await getSyncSnapshot()).status).toBe("idle");

    resolvePull401(
      new Response(JSON.stringify({ code: "UNAUTHORIZED" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await delayedPullPromise;
    await flushPromises();

    expect(expiredHookSpy).not.toHaveBeenCalled();
    expect(auth.user?.id).toBe(2);
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });
    expect(getRuntimeAuthEpoch()).toBe(epochB2);
    expect((await dbB2.sync_meta.get("auth_epoch"))?.value).toBe(persistedB2);
    expect((await getSyncSnapshot()).status).toBe("idle");
  });

  it("P1-2: skips delayed PrivacyPage 200 local deletion from User A when session switched to User B and enforces WriteGate on clearPrivacyScopesLocal", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    setNavigatorOnline(true);

    let resolveDelete!: (r: Response) => void;
    let deleteStartedResolve!: () => void;
    const deleteStarted = new Promise<void>((r) => {
      deleteStartedResolve = r;
    });

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/privacy/delete-request") && init?.method === "POST") {
        deleteStartedResolve();
        return new Promise<Response>((resolve) => {
          resolveDelete = resolve;
        });
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;

    const warnSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);

    // Log in User A and open User A's DB + mount PrivacyPage
    auth.user = userA;
    saveLastUser(userA, false);
    const dbA = (await openUserDb(1, { bumpPersistedEpoch: true }))!;
    const capturedEpochA = getRuntimeAuthEpoch();

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", component: PrivacyPage },
        { path: "/account/password", component: { template: "<div/>" } },
      ],
    });
    await router.push("/");
    await router.isReady();
    const wrapper = mount(PrivacyPage, { global: { plugins: [pinia, router] } });
    wrappers.push(wrapper);

    await wrapper.find('input[type="password"]').setValue("alice-pw");
    const confirmCheckbox = wrapper.findAll('input[type="checkbox"]').at(-1)!;
    await confirmCheckbox.setValue(true);
    await wrapper.find("button.btn-danger").trigger("click");
    await deleteStarted;

    // While User A's privacy delete request is still in-flight, switch to User B and seed ALL scopes in B
    auth.user = userB;
    saveLastUser(userB, false);
    const dbB = (await startSyncForUser(userB))!;
    const epochB = getRuntimeAuthEpoch();
    await createTaskLocal(dbB, { title: "Bob Kept Task", scheduled_date: "2026-11-24" });
    await dbB.sync_meta.put({ key: "cursor", value: 42 });
    await dbB.sync_meta.put({
      key: "conflicts",
      value: [
        {
          id: "c-bob-1",
          entity: "study_task",
          client_uuid: "u-bob",
          entity_title: "Bob Kept Task",
          reason: "conflict_server_won",
          local_summary: "local",
          server_summary: "server",
          local_payload: {},
          server_payload: {},
          created_at: "2026-11-24T00:00:00Z",
          unread: true,
        },
      ],
    });
    await cacheReaderDocument(
      dbB,
      {
        id: 88,
        title: "Bob Personal Doc",
        category: "笔记",
        scope: "personal",
        is_demo: false,
        applies: true,
        applies_reason: "",
        version: {
          id: 88,
          document_id: 88,
          version_no: 1,
          status: "published",
          publisher: "",
          source_url: "",
          file_name: "b.txt",
          file_type: "txt",
          published_at: null,
          effective_at: null,
          expires_at: null,
          departments: [],
          grades: [],
          chunk_count: 1,
          embedding_dimension: 0,
          build_state: "done",
          needs_ocr: false,
          error_message: "",
          withdraw_reason: "",
          is_demo: false,
          created_at: "2026-11-24T00:00:00Z",
        },
        versions: [],
        previous_version_no: null,
        version_changes: [],
        sections: [
          {
            id: "s1",
            heading: "Sec",
            paragraphs: [{ id: 1, text: "鲍勃保留隐私文档独有词汇ZXC77", page: 1, locator_text: "P1", cited: 0, hit: false }],
          },
        ],
        paragraph_count: 1,
        notice: "",
      },
      null,
      undefined,
      2,
      epochB,
    );
    await saveSnapshot(dbB, "timetable:2026-1", { courses: ["CS101"] }, 2, epochB);
    await saveSnapshot(dbB, "graduation", { ok: true }, 2, epochB);
    await saveSnapshot(dbB, "grades", { gpa: 3.9 }, 2, epochB);
    expect(await searchOfflineBm25(dbB, "ZXC77")).toHaveLength(1);

    // Delayed User A 200 response arrives now!
    resolveDelete(
      new Response(
        JSON.stringify({
          ok: true,
          scopes: ["personal_documents", "conversations", "study", "academics"],
          removed: { personal_documents: 1, conversations: 0, study: 2, course_meetings: 1 },
          failed_files: 0,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    await flushPromises();

    // Explicit warning emitted and ZERO loss to B across every scope/meta/BM25 cache
    expect(warnSpy).toHaveBeenCalled();
    expect((await dbB.study_tasks.toArray()).map((t) => t.title)).toEqual(["Bob Kept Task"]);
    expect(await dbB.sync_outbox.count()).toBe(1);
    expect((await dbB.sync_meta.get("cursor"))?.value).toBe(42);
    expect((await getConflicts(dbB)).map((c) => c.id)).toEqual(["c-bob-1"]);
    expect(await dbB.cached_documents.count()).toBe(1);
    expect(await dbB.cached_search_chunks.count()).toBe(1);
    expect(await searchOfflineBm25(dbB, "ZXC77")).toHaveLength(1);
    expect(await dbB.cached_snapshots.get("timetable:2026-1")).toBeDefined();
    expect(await dbB.cached_snapshots.get("graduation")).toBeDefined();
    expect(await dbB.cached_snapshots.get("grades")).toBeDefined();

    // Direct WriteGate assertions on clearPrivacyScopesLocal with stale credentials
    await expect(
      clearPrivacyScopesLocal(dbA, ["study", "personal_documents"], 1, capturedEpochA),
    ).rejects.toThrow(WriteGateError);
    await expect(
      clearPrivacyScopesLocal(dbB, ["study", "personal_documents", "academics"], 1, capturedEpochA),
    ).rejects.toThrow(WriteGateError);
  });

  it("P2-1: bumps and aligns persisted auth_epoch on fetchMe 200 even when same user already has non-expired last_user and open DB", async () => {
    trackTestUserId(1);
    freshTestPinia();
    const auth = useAuth();
    setNavigatorOnline(true);

    const db = (await openUserDb(1))!;
    saveLastUser(userA, false);
    const before = ((await db.sync_meta.get("auth_epoch"))?.value as number) ?? 1;

    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/me")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              user: userA,
              csrf_token: "csrf-me-200",
              demo_mode: false,
              model_provider: "mock",
              app_name: "app",
              school: "cqu",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;

    await auth.fetchMe();
    const after = (await db.sync_meta.get("auth_epoch"))?.value as number;
    expect(after).toBeGreaterThan(before);
    expect(getRuntimeAuthEpoch()).toBe(after);
  });

  it("P2-2: enforces assertWriteGate on BM25 catalog/reader/remove writes and drops delayed LibraryPage responses from User A after switching to User B", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    setNavigatorOnline(true);

    let resolveLibA!: (r: Response) => void;
    let libAStartedResolve!: () => void;
    const libAStarted = new Promise<void>((r) => {
      libAStartedResolve = r;
    });

    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/library")) {
        libAStartedResolve();
        return new Promise<Response>((resolve) => {
          resolveLibA = resolve;
        });
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;

    auth.user = userA;
    saveLastUser(userA, false);
    const dbA = (await openUserDb(1, { bumpPersistedEpoch: true }))!;
    const epochA = getRuntimeAuthEpoch();

    // Seed one pre-existing doc in A so we can also assert stale removeCachedDoc does not delete it
    const existingDocA: ReaderDocument = {
      id: 301,
      title: "Alice Existing Doc",
      category: "笔记",
      scope: "personal",
      is_demo: false,
      applies: true,
      applies_reason: "",
      version: {
        id: 3011,
        document_id: 301,
        version_no: 1,
        status: "published",
        publisher: "",
        source_url: "",
        file_name: "a.txt",
        file_type: "txt",
        published_at: null,
        effective_at: null,
        expires_at: null,
        departments: [],
        grades: [],
        chunk_count: 1,
        embedding_dimension: 0,
        build_state: "done",
        needs_ocr: false,
        error_message: "",
        withdraw_reason: "",
        is_demo: false,
        created_at: "2026-11-24T00:00:00Z",
      },
      versions: [],
      previous_version_no: null,
      version_changes: [],
      sections: [
        {
          id: "sa",
          heading: "H1",
          paragraphs: [{ id: 1, text: "Alice existing body", page: 1, locator_text: "P1", cited: 0, hit: false }],
        },
      ],
      paragraph_count: 1,
      notice: "",
    };
    await cacheReaderDocument(dbA, existingDocA, null, undefined, 1, epochA);

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", component: LibraryPage },
        { path: "/library/:docId", component: { template: "<div/>" } },
      ],
    });
    await router.push("/");
    await router.isReady();
    const wrapper = mount(LibraryPage, { global: { plugins: [router] } });
    wrappers.push(wrapper);
    await libAStarted;

    // Switch to User B while User A's /library fetch is still pending
    auth.user = userB;
    saveLastUser(userB, false);
    const dbB = (await startSyncForUser(userB))!;

    const delayedCatalogDoc: LibraryDocument = {
      id: 401,
      title: "Alice Late Catalog Doc",
      category: "教务",
      scope: "personal",
      status: "published",
      is_demo: false,
      created_at: "2026-11-24T00:00:00Z",
      version_count: 1,
      published_count: 1,
      latest_version: null,
      versions: [],
      available_scopes: [],
    };
    resolveLibA(
      new Response(JSON.stringify({ items: [delayedCatalogDoc] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await flushPromises();

    // Neither B nor A received incremental catalog write from delayed response
    expect(await dbB.cached_documents.count()).toBe(0);

    // Direct stale BM25 writes targeting either dbA or dbB with User A's stale epoch must reject with WriteGateError
    await expect(cacheDocumentCatalog(dbA, [delayedCatalogDoc], 1, epochA)).rejects.toThrow(WriteGateError);
    await expect(cacheReaderDocument(dbA, existingDocA, delayedCatalogDoc, undefined, 1, epochA)).rejects.toThrow(WriteGateError);
    await expect(removeCachedDoc(dbA, 301, 1, epochA)).rejects.toThrow(WriteGateError);
    await expect(cacheDocumentCatalog(dbB, [delayedCatalogDoc], 1, epochA)).rejects.toThrow(WriteGateError);
    await expect(cacheReaderDocument(dbB, existingDocA, delayedCatalogDoc, undefined, 1, epochA)).rejects.toThrow(WriteGateError);
    await expect(removeCachedDoc(dbB, 301, 1, epochA)).rejects.toThrow(WriteGateError);

    expect(await dbB.cached_documents.count()).toBe(0);
    expect(await dbB.cached_search_chunks.count()).toBe(0);

    // External Dexie verification that User A's DB kept exact 1 doc / 1 chunk (no incremental write, no delete)
    const extA = new Dexie("campus_local_u1");
    extA.version(1).stores({ cached_documents: "doc_id", cached_search_chunks: "chunk_key" });
    await extA.open();
    const docsA = await extA.table("cached_documents").toArray();
    const chunksA = await extA.table("cached_search_chunks").toArray();
    extA.close();
    expect(docsA).toHaveLength(1);
    expect(docsA[0].doc_id).toBe(301);
    expect(chunksA).toHaveLength(1);
  });

  it("R-P1-1: late REST 401 from User A (/today, /library) never fires User B unauthorizedHandler/reset/expired, while active B 401 still works", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    setNavigatorOnline(true);

    const resetSpy = vi.fn(() => {
      auth.reset();
    });
    const redirectSpy = vi.fn();
    onUnauthorized(
      createAppUnauthorizedHandler({
        onReset: resetSpy,
        onRedirect: redirectSpy,
      }),
    );

    let mode: "delayA" | "failLogin" | "b401" = "delayA";
    let resolveTodayA!: (r: Response) => void;
    let todayAStartedResolve!: () => void;
    const todayAStarted = new Promise<void>((r) => {
      todayAStartedResolve = r;
    });
    let resolveLibA!: (r: Response) => void;
    let libAStartedResolve!: () => void;
    const libAStarted = new Promise<void>((r) => {
      libAStartedResolve = r;
    });

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/login")) {
        if (mode === "failLogin") {
          return Promise.resolve(
            new Response(JSON.stringify({ code: "UNAUTHORIZED", message: "密码错误" }), {
              status: 401,
              headers: { "Content-Type": "application/json" },
            }),
          );
        }
        const body = JSON.parse(String(init?.body || "{}")) as { username?: string };
        const activeUser = body.username === "bob" ? userB : userA;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              user: activeUser,
              csrf_token: `csrf-${activeUser.id}`,
              demo_mode: false,
              model_provider: "mock",
              app_name: "app",
              school: "cqu",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/v1/auth/logout")) {
        return Promise.resolve(new Response("{}", { status: 200 }));
      }
      if (url.endsWith("/api/v1/today")) {
        if (mode === "b401") {
          return Promise.resolve(
            new Response(JSON.stringify({ code: "UNAUTHORIZED" }), {
              status: 401,
              headers: { "Content-Type": "application/json" },
            }),
          );
        }
        todayAStartedResolve();
        return new Promise<Response>((resolve) => {
          resolveTodayA = resolve;
        });
      }
      if (url.startsWith("/api/v1/library")) {
        libAStartedResolve();
        return new Promise<Response>((resolve) => {
          resolveLibA = resolve;
        });
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;
    installAuthFetchGuard();

    // Case A: logout A -> login B while A's /today request is pending, then resolve A with 401
    await auth.login("alice", "pw");
    const todayPromiseA = api("/today").catch((e) => e);
    await todayAStarted;

    await auth.logout();
    await auth.login("bob", "pw");
    await syncNow();
    await flushPromises();
    const dbB = getActiveLocalDb()!;
    const epochB = getRuntimeAuthEpoch();
    const persistedB = (await dbB.sync_meta.get("auth_epoch"))?.value as number;
    expect((await getSyncSnapshot()).status).toBe("idle");

    resolveTodayA(
      new Response(JSON.stringify({ code: "UNAUTHORIZED" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    );
    const errA = await todayPromiseA;
    await flushPromises();

    expect(isSessionStaleError(errA)).toBe(true);
    expect(resetSpy).not.toHaveBeenCalled();
    expect(redirectSpy).not.toHaveBeenCalled();
    expect(auth.user?.id).toBe(2);
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });
    expect(getRuntimeAuthEpoch()).toBe(epochB);
    expect((await dbB.sync_meta.get("auth_epoch"))?.value).toBe(persistedB);
    expect((await getSyncSnapshot()).status).toBe("idle");

    // Case B: direct switch A -> B without logout while A's /library is pending, then resolve 401
    await auth.login("alice", "pw");
    const libPromiseA = api("/library?scope=personal").catch((e) => e);
    await libAStarted;

    await auth.login("bob", "pw");
    await syncNow();
    await flushPromises();
    const epochBDirect = getRuntimeAuthEpoch();
    resolveLibA(
      new Response(JSON.stringify({ code: "UNAUTHORIZED" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    );
    const errLibA = await libPromiseA;
    await flushPromises();

    expect(isSessionStaleError(errLibA)).toBe(true);
    expect(resetSpy).not.toHaveBeenCalled();
    expect(auth.user?.id).toBe(2);
    expect(getRuntimeAuthEpoch()).toBe(epochBDirect);

    // Case C: wrong password 401 on /auth/login does NOT mark existing B last_user expired or trigger reset
    mode = "failLogin";
    await expect(auth.login("bob", "wrong-pw")).rejects.toThrow();
    expect(resetSpy).not.toHaveBeenCalled();
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });

    // Case D (Positive control): current-session 401 for User B DOES trigger unauthorizedHandler & pauses B
    mode = "b401";
    await expect(api("/today")).rejects.toThrow();
    await flushPromises();
    await new Promise((r) => setTimeout(r, 15));

    expect(resetSpy).toHaveBeenCalledTimes(1);
    expect(redirectSpy).toHaveBeenCalledTimes(1);
    expect(auth.user).toBeNull();
    expect(readLastUser()).toMatchObject({ id: 2, expired: true });
    expect((await getSyncSnapshot()).status).toBe("paused_auth");
    expect(getRuntimeAuthEpoch()).toBeGreaterThan(epochBDirect);
  });

  it("R-P1-2: late fetchMe 200 / TypeError / 401 from User A cannot overwrite or clear User B user, CSRF, last_user, or active DB", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    setNavigatorOnline(true);

    let resolveMeA1!: (r: Response) => void;
    let rejectMeNet!: (e: unknown) => void;
    let resolveMeA401!: (r: Response) => void;
    let resolveMeTextA!: (t: string) => void;
    let meTextStartedResolve!: () => void;
    const meTextStarted = new Promise<void>((r) => {
      meTextStartedResolve = r;
    });
    let meCallCount = 0;
    let seenCsrfOnTasks = "";

    const deferredMe = () => {
      meCallCount += 1;
      const idx = meCallCount;
      if (idx === 1) {
        return new Promise<Response>((resolve) => {
          resolveMeA1 = resolve;
        });
      }
      if (idx === 2) {
        return new Promise<Response>((_resolve, reject) => {
          rejectMeNet = reject;
        });
      }
      if (idx === 3) {
        return new Promise<Response>((resolve) => {
          resolveMeA401 = resolve;
        });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        headers: new Headers(),
        text: () => {
          meTextStartedResolve();
          return new Promise<string>((resolve) => {
            resolveMeTextA = resolve;
          });
        },
      } as unknown as Response);
    };

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/me")) {
        return deferredMe();
      }
      if (url.endsWith("/api/v1/auth/login")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              user: userB,
              csrf_token: "csrf-bob-strict",
              demo_mode: false,
              model_provider: "mock",
              app_name: "app",
              school: "cqu",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/v1/tasks") && init?.method === "POST") {
        const headers = (init.headers || {}) as Record<string, string>;
        seenCsrfOnTasks = headers["X-CSRF-Token"] || "";
        return Promise.resolve(
          new Response(JSON.stringify({ ok: true }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;

    // 1. User A initiates fetchMe() while active; before /auth/me resolves 200, User B logs in
    auth.user = userA;
    saveLastUser(userA, false);
    await startSyncForUser(userA);
    const mePromise1 = auth.fetchMe();

    await auth.login("bob", "pw");
    const dbB = getActiveLocalDb()!;
    const epochB = getRuntimeAuthEpoch();

    resolveMeA1(
      new Response(
        JSON.stringify({
          user: userA,
          csrf_token: "csrf-alice-stale",
          demo_mode: false,
          model_provider: "mock",
          app_name: "app",
          school: "cqu",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    await mePromise1;
    await flushPromises();

    expect(auth.user?.id).toBe(2);
    expect(auth.offlineSession).toBe(false);
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });
    expect(getActiveLocalDb()).toBe(dbB);
    expect(getActiveOfflineUserId()).toBe(2);
    expect(getRuntimeAuthEpoch()).toBe(epochB);
    await api("/tasks", { method: "POST", body: { title: "check csrf" } });
    expect(seenCsrfOnTasks).toBe("csrf-bob-strict");

    // 2. User A initiates fetchMe() that rejects with TypeError after switching to User B (must not degrade B to offline user A)
    saveLastUser(userA, false);
    const mePromiseNet = auth.fetchMe();
    await auth.login("bob", "pw");
    const epochB2 = getRuntimeAuthEpoch();

    rejectMeNet(new TypeError("Failed to fetch"));
    await mePromiseNet;
    await flushPromises();

    expect(auth.user?.id).toBe(2);
    expect(auth.offlineSession).toBe(false);
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });
    expect(getRuntimeAuthEpoch()).toBe(epochB2);

    // 3. Delayed fetchMe 401 after User B logged in must NOT mark User B expired or clear B's auth.user
    const mePromise401 = auth.fetchMe();
    await auth.login("bob", "pw");
    const epochB3 = getRuntimeAuthEpoch();

    resolveMeA401(
      new Response(JSON.stringify({ code: "UNAUTHORIZED" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await mePromise401;
    await syncNow();
    await flushPromises();

    expect(auth.user?.id).toBe(2);
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });
    expect(getRuntimeAuthEpoch()).toBe(epochB3);
    expect((await getSyncSnapshot()).status).toBe("idle");

    // 4. Headers resolve 200 for Alice before switch, but response.text() resolves AFTER User B logged in
    auth.user = userA;
    saveLastUser(userA, false);
    await startSyncForUser(userA);
    const mePromiseText = auth.fetchMe();
    await meTextStarted;

    await auth.login("bob", "pw");
    const dbB4 = getActiveLocalDb()!;
    const epochB4 = getRuntimeAuthEpoch();

    resolveMeTextA(
      JSON.stringify({
        user: userA,
        csrf_token: "csrf-alice-late-body",
        demo_mode: false,
        model_provider: "mock",
        app_name: "app",
        school: "cqu",
      }),
    );
    await mePromiseText;
    await flushPromises();

    expect(auth.user?.id).toBe(2);
    expect(auth.offlineSession).toBe(false);
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });
    expect(getActiveLocalDb()).toBe(dbB4);
    expect(getRuntimeAuthEpoch()).toBe(epochB4);
    seenCsrfOnTasks = "";
    await api("/tasks", { method: "POST", body: { title: "check csrf body" } });
    expect(seenCsrfOnTasks).toBe("csrf-bob-strict");
  });

  it("R-P1-3: PrivacyPage delayed exportData discards Alice blob across session switch (headers & blob phases) and ignores unmounted export", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    setNavigatorOnline(true);

    let blobDelayMode: "blob" | "fetch" | "unmount" = "blob";
    let resolveBlobA!: (b: Blob) => void;
    let blobStartedResolve!: () => void;
    let blobStarted = new Promise<void>((r) => {
      blobStartedResolve = r;
    });
    let resolveExportFetch!: (r: Response) => void;
    let exportFetchStartedResolve!: () => void;
    let exportFetchStarted = new Promise<void>((r) => {
      exportFetchStartedResolve = r;
    });

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/login")) {
        const body = JSON.parse(String(init?.body || "{}")) as { username?: string };
        const activeUser = body.username === "bob" ? userB : userA;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              user: activeUser,
              csrf_token: `csrf-${activeUser.id}`,
              demo_mode: false,
              model_provider: "mock",
              app_name: "app",
              school: "cqu",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/v1/privacy/export")) {
        if (blobDelayMode === "blob") {
          return Promise.resolve({
            ok: true,
            status: 200,
            blob: () => {
              blobStartedResolve();
              return new Promise<Blob>((resolve) => {
                resolveBlobA = resolve;
              });
            },
          } as unknown as Response);
        }
        exportFetchStartedResolve();
        return new Promise<Response>((resolve) => {
          resolveExportFetch = resolve;
        });
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;

    const createUrlSpy = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:alice");
    const revokeUrlSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const warnSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);
    const successSpy = vi.spyOn(ElMessage, "success").mockImplementation((() => {}) as never);

    const mountPage = async () => {
      const router = createRouter({
        history: createMemoryHistory(),
        routes: [
          { path: "/", component: PrivacyPage },
          { path: "/account/password", component: { template: "<div />" } },
        ],
      });
      await router.push("/");
      await router.isReady();
      const wrapper = mount(PrivacyPage, { global: { plugins: [pinia, router] } });
      wrappers.push(wrapper);
      return wrapper;
    };

    // Subcase (a): 200 headers arrived for Alice, session switches to Bob while response.blob() is pending
    await auth.login("alice", "pw");
    const w1 = await mountPage();
    await w1.find("button.btn-secondary").trigger("click");
    await blobStarted;

    await auth.login("bob", "pw");
    resolveBlobA(
      new Blob([JSON.stringify({ profile: { username: "alice" }, study: ["secret"] })], {
        type: "application/json",
      }),
    );
    await flushPromises();

    expect(createUrlSpy).not.toHaveBeenCalled();
    expect(revokeUrlSpy).not.toHaveBeenCalled();
    expect(clickSpy).not.toHaveBeenCalled();
    expect(successSpy).not.toHaveBeenCalled();
    expect(warnSpy).toHaveBeenCalledTimes(1);

    // Subcase (b): fetch('/privacy/export') itself is pending while switching Alice -> Bob
    blobDelayMode = "fetch";
    exportFetchStarted = new Promise<void>((r) => {
      exportFetchStartedResolve = r;
    });
    await auth.login("alice", "pw");
    await w1.find("button.btn-secondary").trigger("click");
    await exportFetchStarted;

    await auth.login("bob", "pw");
    resolveExportFetch(
      new Response(JSON.stringify({ profile: { username: "alice" } }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await flushPromises();

    expect(createUrlSpy).not.toHaveBeenCalled();
    expect(clickSpy).not.toHaveBeenCalled();
    expect(successSpy).not.toHaveBeenCalled();
    expect(warnSpy).toHaveBeenCalledTimes(2);

    // Subcase (c): PrivacyPage unmounts while export request is in flight -> silently ignored
    blobDelayMode = "unmount";
    exportFetchStarted = new Promise<void>((r) => {
      exportFetchStartedResolve = r;
    });
    const w2 = await mountPage();
    await w2.find("button.btn-secondary").trigger("click");
    await exportFetchStarted;

    w2.unmount();
    resolveExportFetch(
      new Response(JSON.stringify({ profile: { username: "alice" } }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await flushPromises();

    expect(createUrlSpy).not.toHaveBeenCalled();
    expect(clickSpy).not.toHaveBeenCalled();
    expect(successSpy).not.toHaveBeenCalled();
    expect(warnSpy).toHaveBeenCalledTimes(2);
  });

  it("R-P2-1: flushOutbox checks context after await res.text() so User A delayed 500 or permanent 4xx never pollutes B syncStatus/lastError/ElMessage", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    freshTestPinia();
    setNavigatorOnline(true);

    let pushMode: "500" | "422" = "500";
    let armDeferredPush = false;
    let resolveText500!: (t: string) => void;
    let text500StartedResolve!: () => void;
    const text500Started = new Promise<void>((r) => {
      text500StartedResolve = r;
    });
    let resolveText422!: (t: string) => void;
    let text422StartedResolve!: () => void;
    const text422Started = new Promise<void>((r) => {
      text422StartedResolve = r;
    });

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/sync/push") && init?.method === "POST") {
        if (!armDeferredPush) {
          const parsed = JSON.parse(String(init?.body || "{}")) as {
            ops?: Array<{ op_id: string }>;
          };
          const results = (parsed.ops ?? []).map((o, idx) => ({
            op_id: o.op_id,
            status: "created",
            server_id: 700 + idx,
            server_version: 1,
            sync_seq: idx + 1,
          }));
          return Promise.resolve(
            new Response(JSON.stringify({ results }), {
              status: 200,
              headers: { "Content-Type": "application/json" },
            }),
          );
        }
        if (pushMode === "500") {
          return Promise.resolve({
            ok: false,
            status: 500,
            headers: new Headers(),
            text: () => {
              text500StartedResolve();
              return new Promise<string>((resolve) => {
                resolveText500 = resolve;
              });
            },
          } as unknown as Response);
        }
        return Promise.resolve({
          ok: false,
          status: 422,
          headers: new Headers(),
          text: () => {
            text422StartedResolve();
            return new Promise<string>((resolve) => {
              resolveText422 = resolve;
            });
          },
        } as unknown as Response);
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;

    const errSpy = vi.spyOn(ElMessage, "error").mockImplementation((() => {}) as never);

    // 1. User A gets HTTP 500 headers while reading res.text(); switch to B before text resolves
    const dbA = (await startSyncForUser(userA))!;
    await syncNow();
    await flushPromises();
    const epochA = getRuntimeAuthEpoch();
    const genA = getAuthSessionGen();
    await createTaskLocal(dbA, { title: "Alice Push 500", scheduled_date: "2026-11-24" });

    armDeferredPush = true;
    const outbox500Promise = flushOutbox(dbA, 1, epochA, genA);
    await text500Started;
    armDeferredPush = false;

    const dbB = (await startSyncForUser(userB))!;
    await syncNow();
    await flushPromises();
    expect((await getSyncSnapshot()).status).toBe("idle");
    expect((await getSyncSnapshot()).lastError).toBeNull();

    resolveText500("Alice Server Error 500");
    await outbox500Promise;
    await flushPromises();

    expect((await getSyncSnapshot()).status).toBe("idle");
    expect((await getSyncSnapshot()).lastError).toBeNull();
    expect(errSpy).not.toHaveBeenCalled();
    expect(await dbB.sync_outbox.count()).toBe(0);

    // 2. User A gets HTTP 422 permanent rejection while reading res.text(); switch to B before text resolves
    const dbA2 = (await startSyncForUser(userA))!;
    await syncNow();
    await flushPromises();
    await dbA2.sync_outbox.clear();
    pushMode = "422";
    const epochA2 = getRuntimeAuthEpoch();
    const genA2 = getAuthSessionGen();
    await createTaskLocal(dbA2, { title: "Alice Push 422", scheduled_date: "2026-11-24" });

    armDeferredPush = true;
    const outbox422Promise = flushOutbox(dbA2, 1, epochA2, genA2);
    await text422Started;
    armDeferredPush = false;

    await startSyncForUser(userB);
    await syncNow();
    await flushPromises();
    expect((await getSyncSnapshot()).status).toBe("idle");
    expect((await getSyncSnapshot()).lastError).toBeNull();

    resolveText422(JSON.stringify({ code: "VALIDATION_ERROR", message: "Alice Secret 422" }));
    await outbox422Promise;
    await flushPromises();

    expect((await getSyncSnapshot()).status).toBe("idle");
    expect((await getSyncSnapshot()).lastError).toBeNull();
    expect(errSpy).not.toHaveBeenCalled();
  });

  it("R-P2-2: focus store (refresh/start/transition) discards delayed 200/stale/offline fallback across user switch and activeDb=null", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    const focus = useFocus(pinia);
    setNavigatorOnline(true);

    let resolveRefreshA!: (r: Response) => void;
    let refreshStartedResolve!: () => void;
    let refreshStarted = new Promise<void>((r) => {
      refreshStartedResolve = r;
    });
    let resolveStartA!: (r: Response) => void;
    let startStartedResolve!: () => void;
    const startStarted = new Promise<void>((r) => {
      startStartedResolve = r;
    });
    let rejectTransitionA!: (e: unknown) => void;
    let transitionStartedResolve!: () => void;
    const transitionStarted = new Promise<void>((r) => {
      transitionStartedResolve = r;
    });

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/login")) {
        const body = JSON.parse(String(init?.body || "{}")) as { username?: string };
        const activeUser = body.username === "bob" ? userB : userA;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              user: activeUser,
              csrf_token: `csrf-${activeUser.id}`,
              demo_mode: false,
              model_provider: "mock",
              app_name: "app",
              school: "cqu",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/v1/focus/sessions/current")) {
        refreshStartedResolve();
        return new Promise<Response>((resolve) => {
          resolveRefreshA = resolve;
        });
      }
      if (url.endsWith("/api/v1/focus/sessions") && init?.method === "POST") {
        startStartedResolve();
        return new Promise<Response>((resolve) => {
          resolveStartA = resolve;
        });
      }
      if (url.includes("/transition") && init?.method === "POST") {
        transitionStartedResolve();
        return new Promise<Response>((_resolve, reject) => {
          rejectTransitionA = reject;
        });
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;

    const bobSession: FocusSession = {
      id: 999,
      task: { id: 9, title: "Bob Focus Work" },
      status: "running",
      target_minutes: 25,
      started_at: "2026-11-24T12:00:00Z",
      ended_at: null,
      remaining_seconds: 1200,
      accumulated_seconds: 300,
      progress: 0.2,
      server_now: "2026-11-24T12:05:00Z",
      version: 1,
    };

    const aliceSession: FocusSession = {
      id: 111,
      task: { id: 1, title: "Alice Secret Focus" },
      status: "running",
      target_minutes: 45,
      started_at: "2026-11-24T11:00:00Z",
      ended_at: null,
      remaining_seconds: 2000,
      accumulated_seconds: 700,
      progress: 0.25,
      server_now: "2026-11-24T11:10:00Z",
      version: 2,
    };

    // 1. User A triggers refresh() and start(), switch to User B, seed Bob's Pinia focus session
    await auth.login("alice", "pw");
    const refreshPromiseA = focus.refresh();
    await refreshStarted;
    const startPromiseA = focus.start(45, null, "alice-focus-key");
    await startStarted;

    await auth.login("bob", "pw");
    const dbB = getActiveLocalDb()!;
    focus.apply(bobSession);
    expect(focus.staleTruncated).toBe(false);
    expect(focus.offline).toBe(false);

    resolveRefreshA(
      new Response(JSON.stringify({ session: aliceSession, stale_truncated: true, stale_minutes: 60 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    resolveStartA(
      new Response(JSON.stringify({ ...aliceSession, stale_truncated: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    expect(await refreshPromiseA).toBe(false);
    expect(await startPromiseA).toBeNull();
    await flushPromises();

    expect(focus.session?.id).toBe(999);
    expect(focus.session?.task?.title).toBe("Bob Focus Work");
    expect(focus.staleTruncated).toBe(false);
    expect(focus.offline).toBe(false);
    expect(await dbB.focus_sessions.toArray()).toHaveLength(0);

    // 2. Network-error offline fallback branch on transition(): switch to Bob before TypeError arrives
    await auth.login("alice", "pw");
    focus.apply(aliceSession);
    const transPromiseA = focus.transition("pause");
    await transitionStarted;

    await auth.login("bob", "pw");
    focus.apply(bobSession);
    focus.offline = false;

    rejectTransitionA(new TypeError("Failed to fetch"));
    expect(await transPromiseA).toBeNull();
    await flushPromises();

    expect(focus.session?.id).toBe(999);
    expect(focus.offline).toBe(false);

    // 3. No-DB case (activeDb === null): guarded solely by authSessionGen
    await closeActiveUserDb();
    focus.apply(null);
    refreshStarted = new Promise<void>((r) => {
      refreshStartedResolve = r;
    });
    const noDbRefreshA = focus.refresh();
    await refreshStarted;

    await auth.login("bob", "pw");
    focus.apply(bobSession);
    resolveRefreshA(
      new Response(JSON.stringify({ session: aliceSession, stale_truncated: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    expect(await noDbRefreshA).toBe(false);
    expect(focus.session?.id).toBe(999);
    expect(focus.staleTruncated).toBe(false);
  });

  it("R-P2-3: stale handleSync401 persistence await loses to same-user A re-login and never fires onAuthExpired", async () => {
    trackTestUserId(1);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    setNavigatorOnline(true);

    const expiredHookSpy = vi.fn(() => {
      auth.reset();
    });
    setSyncHooks({ onAuthExpired: expiredHookSpy });

    let pushCalls = 0;
    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/login")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              user: userA,
              csrf_token: "csrf-alice-relogin",
              demo_mode: false,
              model_provider: "mock",
              app_name: "app",
              school: "cqu",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/v1/sync/push") && init?.method === "POST") {
        pushCalls += 1;
        if (pushCalls === 1) {
          return Promise.resolve(
            new Response(JSON.stringify({ code: "UNAUTHORIZED" }), {
              status: 401,
              headers: { "Content-Type": "application/json" },
            }),
          );
        }
        const parsed = JSON.parse(String(init?.body || "{}")) as {
          ops?: Array<{ op_id: string }>;
        };
        const results = (parsed.ops ?? []).map((o, idx) => ({
          op_id: o.op_id,
          status: "created",
          server_id: 900 + idx,
          server_version: 1,
          sync_seq: idx + 1,
        }));
        return Promise.resolve(
          new Response(JSON.stringify({ results }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;

    await auth.login("alice", "pw");
    await syncNow();
    await flushPromises();
    const dbA = getActiveLocalDb()!;

    // Pause ONLY the next sync_meta transaction called inside handleSync401 -> bumpPersistedAuthEpochIfOpen
    let releasePauseTx!: () => void;
    const pauseTxHold = new Promise<void>((resolve) => {
      releasePauseTx = resolve;
    });
    let pauseTxEnteredResolve!: () => void;
    const pauseTxEntered = new Promise<void>((resolve) => {
      pauseTxEnteredResolve = resolve;
    });

    const origTx = dbA.transaction.bind(dbA);
    const txSpy = vi.spyOn(dbA, "transaction").mockImplementation(((...args: unknown[]) => {
      const tables = args[1] as unknown;
      if (tables === dbA.sync_meta) {
        txSpy.mockRestore();
        pauseTxEnteredResolve();
        return pauseTxHold.then(() =>
          (origTx as (...txArgs: unknown[]) => unknown)(...args),
        );
      }
      return (origTx as (...txArgs: unknown[]) => unknown)(...args);
    }) as never);

    await createTaskLocal(dbA, { title: "Alice Outbox Before Reauth", scheduled_date: "2026-11-24" });
    const epochBefore401 = getRuntimeAuthEpoch();
    const genBefore401 = getAuthSessionGen();
    const flushPromise = flushOutbox(dbA, 1, epochBefore401, genBefore401);

    await pauseTxEntered;
    expect(pushCalls).toBe(1);

    // Same user Alice re-logs in while the old 401 handler's persistence await is still pending
    await auth.login("alice", "pw");
    await syncNow();
    await flushPromises();
    const epochAfterRelogin = getRuntimeAuthEpoch();

    // Now release the old 401 persistence tx -> must NOT invoke onAuthExpired or bump epoch on the new session
    releasePauseTx();
    await flushPromise;
    await syncNow();
    await flushPromises();

    expect(expiredHookSpy).not.toHaveBeenCalled();
    expect(auth.user?.id).toBe(1);
    expect(readLastUser()).toMatchObject({ id: 1, expired: false });
    expect((await getSyncSnapshot()).status).toBe("idle");
    const persistedAfter = (await dbA.sync_meta.get("auth_epoch"))?.value as number;
    expect(getRuntimeAuthEpoch()).toBe(epochAfterRelogin);
    expect(persistedAfter).toBe(epochAfterRelogin);
    expect(persistedAfter).toBeGreaterThan(epochBefore401);
  });

  it("R-P2-2b: focus.refresh network-degrade sets focus.offline ONLY after local read + context re-check", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    const focus = useFocus(pinia);
    setNavigatorOnline(true);

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/login")) {
        const body = JSON.parse(String(init?.body || "{}")) as { username?: string };
        const activeUser = body.username === "bob" ? userB : userA;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              user: activeUser,
              csrf_token: `csrf-${activeUser.id}`,
              demo_mode: false,
              model_provider: "mock",
              app_name: "app",
              school: "cqu",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/v1/focus/sessions/current")) {
        return Promise.reject(new TypeError("Failed to fetch"));
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;

    await auth.login("alice", "pw");
    await syncNow();
    await flushPromises();
    const dbA = getActiveLocalDb()!;

    let releaseLocalRead!: () => void;
    const localReadHold = new Promise<void>((resolve) => {
      releaseLocalRead = resolve;
    });
    let localReadEnteredResolve!: () => void;
    const localReadEntered = new Promise<void>((resolve) => {
      localReadEnteredResolve = resolve;
    });
    const origToArray = dbA.focus_sessions.toArray.bind(dbA.focus_sessions);
    const toArraySpy = vi.spyOn(dbA.focus_sessions, "toArray").mockImplementation((() => {
      toArraySpy.mockRestore();
      localReadEnteredResolve();
      return localReadHold.then(() => origToArray());
    }) as never);

    focus.offline = false;
    const refreshPromiseA = focus.refresh();
    await localReadEntered;
    // CRITICAL: focus.offline must NOT be prematurely flipped before local read & context check finish
    expect(focus.offline).toBe(false);

    const bobSession: FocusSession = {
      id: 888,
      task: { id: 8, title: "Bob Online Focus" },
      status: "running",
      target_minutes: 25,
      started_at: "2026-11-24T12:00:00Z",
      ended_at: null,
      remaining_seconds: 1400,
      accumulated_seconds: 100,
      progress: 0.1,
      server_now: "2026-11-24T12:02:00Z",
      version: 1,
    };
    await auth.login("bob", "pw");
    focus.apply(bobSession);
    focus.offline = false;

    releaseLocalRead();
    expect(await refreshPromiseA).toBe(false);
    await flushPromises();

    expect(focus.offline).toBe(false);
    expect(focus.session?.id).toBe(888);
    expect(focus.session?.task?.title).toBe("Bob Online Focus");
  });

  it("R-P1-4: delayed auth.login / auth.register 200 and delayed auth.logout (200 or TypeError) from User A cannot affect User B", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    setNavigatorOnline(true);

    let delayLoginAlice = false;
    let resolveLoginA!: (r: Response) => void;
    let loginAStartedResolve!: () => void;
    const loginAStarted = new Promise<void>((r) => {
      loginAStartedResolve = r;
    });

    let resolveRegA!: (r: Response) => void;
    let regAStartedResolve!: () => void;
    const regAStarted = new Promise<void>((r) => {
      regAStartedResolve = r;
    });

    let logoutMode: "immediate" | "delay200" | "delayErr" = "immediate";
    let resolveLogoutA!: (r: Response) => void;
    let rejectLogoutA!: (e: unknown) => void;
    let logoutStartedResolve!: () => void;
    let logoutStarted = new Promise<void>((r) => {
      logoutStartedResolve = r;
    });
    let seenCsrf = "";

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/login")) {
        const body = JSON.parse(String(init?.body || "{}")) as { username?: string };
        if (delayLoginAlice && body.username === "alice") {
          loginAStartedResolve();
          return new Promise<Response>((resolve) => {
            resolveLoginA = resolve;
          });
        }
        const activeUser = body.username === "bob" ? userB : userA;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              user: activeUser,
              csrf_token: activeUser.id === 2 ? "csrf-bob-r4" : "csrf-alice-r4",
              demo_mode: false,
              model_provider: "mock",
              app_name: "app",
              school: "cqu",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/v1/auth/register")) {
        regAStartedResolve();
        return new Promise<Response>((resolve) => {
          resolveRegA = resolve;
        });
      }
      if (url.endsWith("/api/v1/auth/logout")) {
        if (logoutMode === "delay200") {
          logoutStartedResolve();
          return new Promise<Response>((resolve) => {
            resolveLogoutA = resolve;
          });
        }
        if (logoutMode === "delayErr") {
          logoutStartedResolve();
          return new Promise<Response>((_resolve, reject) => {
            rejectLogoutA = reject;
          });
        }
        return Promise.resolve(new Response("{}", { status: 200 }));
      }
      if (url.endsWith("/api/v1/tasks") && init?.method === "POST") {
        seenCsrf = ((init.headers || {}) as Record<string, string>)["X-CSRF-Token"] || "";
        return Promise.resolve(new Response("{}", { status: 200 }));
      }
      if (url.endsWith("/api/v1/sync/push") && init?.method === "POST") {
        const parsed = JSON.parse(String(init?.body || "{}")) as {
          ops?: Array<{ op_id: string }>;
        };
        const results = (parsed.ops ?? []).map((o, idx) => ({
          op_id: o.op_id,
          status: "created",
          server_id: 800 + idx,
          server_version: 1,
          sync_seq: idx + 1,
        }));
        return Promise.resolve(
          new Response(JSON.stringify({ results }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;

    // 1. Delayed auth.login('alice') 200 resolves AFTER Bob already logged in -> zero overwrite of B
    delayLoginAlice = true;
    const pLoginA = auth.login("alice", "pw");
    await loginAStarted;
    delayLoginAlice = false;

    await auth.login("bob", "pw");
    const dbB1 = getActiveLocalDb()!;
    const epochB1 = getRuntimeAuthEpoch();

    resolveLoginA(
      new Response(
        JSON.stringify({
          user: userA,
          csrf_token: "csrf-alice-stale-login",
          demo_mode: false,
          model_provider: "mock",
          app_name: "app",
          school: "cqu",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    await pLoginA;
    await flushPromises();

    expect(auth.user?.id).toBe(2);
    expect(auth.loading).toBe(false);
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });
    expect(getActiveLocalDb()).toBe(dbB1);
    expect(getActiveOfflineUserId()).toBe(2);
    expect(getRuntimeAuthEpoch()).toBe(epochB1);
    await api("/tasks", { method: "POST", body: { title: "csrf-1" } });
    expect(seenCsrf).toBe("csrf-bob-r4");

    // 2. Delayed auth.register('alice_new') 200 resolves AFTER Bob logged in -> zero overwrite of B
    const pRegA = auth.register("alice_new", "pw", "Alice New");
    await regAStarted;

    await auth.login("bob", "pw");
    const epochB2 = getRuntimeAuthEpoch();

    resolveRegA(
      new Response(
        JSON.stringify({
          user: userA,
          csrf_token: "csrf-alice-stale-reg",
          demo_mode: false,
          model_provider: "mock",
          app_name: "app",
          school: "cqu",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    await pRegA;
    await flushPromises();

    expect(auth.user?.id).toBe(2);
    expect(auth.loading).toBe(false);
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });
    expect(getRuntimeAuthEpoch()).toBe(epochB2);
    seenCsrf = "";
    await api("/tasks", { method: "POST", body: { title: "csrf-2" } });
    expect(seenCsrf).toBe("csrf-bob-r4");

    // 3a. Delayed auth.logout() 200 from Alice resolves AFTER Bob logged in & seeded data -> B intact
    await auth.login("alice", "pw");
    logoutMode = "delay200";
    logoutStarted = new Promise<void>((r) => {
      logoutStartedResolve = r;
    });
    const pLogoutA200 = auth.logout();
    await logoutStarted;

    await auth.login("bob", "pw");
    await syncNow();
    await flushPromises();
    const dbB3 = getActiveLocalDb()!;
    const epochB3 = getRuntimeAuthEpoch();
    await createTaskLocal(dbB3, { title: "Bob Task Survives Late Logout 200", scheduled_date: "2026-11-24" });
    await cacheReaderDocument(
      dbB3,
      {
        id: 501,
        title: "Bob Doc Survives",
        category: "笔记",
        scope: "personal",
        is_demo: false,
        applies: true,
        applies_reason: "",
        version: {
          id: 501,
          document_id: 501,
          version_no: 1,
          status: "published",
          publisher: "",
          source_url: "",
          file_name: "b.txt",
          file_type: "txt",
          published_at: null,
          effective_at: null,
          expires_at: null,
          departments: [],
          grades: [],
          chunk_count: 1,
          embedding_dimension: 0,
          build_state: "done",
          needs_ocr: false,
          error_message: "",
          withdraw_reason: "",
          is_demo: false,
          created_at: "2026-11-24T00:00:00Z",
        },
        versions: [],
        previous_version_no: null,
        version_changes: [],
        sections: [
          {
            id: "sb",
            heading: "Sec",
            paragraphs: [{ id: 1, text: "Bob kept content", page: 1, locator_text: "P1", cited: 0, hit: false }],
          },
        ],
        paragraph_count: 1,
        notice: "",
      },
      null,
      undefined,
      2,
      epochB3,
    );

    resolveLogoutA(new Response("{}", { status: 200 }));
    await pLogoutA200;
    await flushPromises();

    expect(auth.user?.id).toBe(2);
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });
    expect(getActiveLocalDb()).toBe(dbB3);
    expect(getRuntimeAuthEpoch()).toBe(epochB3);
    expect((await getSyncSnapshot()).status).toBe("idle");
    expect(await dbB3.study_tasks.count()).toBe(1);
    expect(await dbB3.cached_documents.count()).toBe(1);

    // 3b. Delayed auth.logout() TypeError from Alice resolves AFTER Bob logged in -> B intact
    await auth.login("alice", "pw");
    logoutMode = "delayErr";
    logoutStarted = new Promise<void>((r) => {
      logoutStartedResolve = r;
    });
    const pLogoutAErr = auth.logout();
    await logoutStarted;

    await auth.login("bob", "pw");
    await syncNow();
    await flushPromises();
    const dbB4 = getActiveLocalDb()!;
    const epochB4 = getRuntimeAuthEpoch();

    rejectLogoutA(new TypeError("Failed to fetch"));
    await pLogoutAErr;
    await flushPromises();

    expect(auth.user?.id).toBe(2);
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });
    expect(getActiveLocalDb()).toBe(dbB4);
    expect(getRuntimeAuthEpoch()).toBe(epochB4);
    expect((await getSyncSnapshot()).status).toBe("idle");
    seenCsrf = "";
    await api("/tasks", { method: "POST", body: { title: "csrf-3" } });
    expect(seenCsrf).toBe("csrf-bob-r4");
  });

  it("F-P1-1: concurrent auth-form 401s (stale A login + current B wrong-password on same tick, plus concurrent login/register/config 401s) never reset B", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    setNavigatorOnline(true);

    const resetSpy = vi.fn(() => {
      auth.reset();
    });
    const redirectSpy = vi.fn();
    onUnauthorized(
      createAppUnauthorizedHandler({
        onReset: resetSpy,
        onRedirect: redirectSpy,
      }),
    );

    const deferredLoginA: Array<(r: Response) => void> = [];
    const deferredLoginB: Array<(r: Response) => void> = [];
    const deferredRegB: Array<(r: Response) => void> = [];
    const deferredToday: Array<(r: Response) => void> = [];
    const deferredLib: Array<(r: Response) => void> = [];
    let authMode: "normal" | "hold_wrong" | "config_401" = "normal";

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/login")) {
        const body = JSON.parse(String(init?.body || "{}")) as { username?: string; password?: string };
        if (authMode === "hold_wrong") {
          return new Promise<Response>((resolve) => {
            if (body.username === "alice") {
              deferredLoginA.push(resolve);
            } else {
              deferredLoginB.push(resolve);
            }
          });
        }
        const activeUser = body.username === "bob" ? userB : userA;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              user: activeUser,
              csrf_token: `csrf-${activeUser.id}`,
              demo_mode: false,
              model_provider: "mock",
              app_name: "app",
              school: "cqu",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/v1/auth/register")) {
        return new Promise<Response>((resolve) => {
          deferredRegB.push(resolve);
        });
      }
      if (url.endsWith("/api/v1/auth/config")) {
        if (authMode === "config_401") {
          return Promise.resolve(
            new Response(JSON.stringify({ code: "UNAUTHORIZED", message: "未登录" }), {
              status: 401,
              headers: { "Content-Type": "application/json" },
            }),
          );
        }
        return Promise.resolve(
          new Response(JSON.stringify({ demo_mode: false, model_provider: "mock" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.endsWith("/api/v1/today")) {
        return new Promise<Response>((resolve) => {
          deferredToday.push(resolve);
        });
      }
      if (url.startsWith("/api/v1/library")) {
        return new Promise<Response>((resolve) => {
          deferredLib.push(resolve);
        });
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;
    installAuthFetchGuard();

    // Sub-case 1: Pending stale A /auth/login requests started BEFORE Bob session becomes active
    authMode = "hold_wrong";
    const pStaleLoginStoreA = auth.login("alice", "bad-a");
    const pStaleLoginApiA = api("/auth/login", {
      method: "POST",
      body: { username: "alice", password: "bad-a" },
    }).catch((e) => e);
    await flushPromises();
    expect(deferredLoginA).toHaveLength(2);

    // Log in real student Bob (id=2) with active DB and sync
    authMode = "normal";
    await auth.login("bob", "good-b");
    await syncNow();
    await flushPromises();
    const dbB = getActiveLocalDb()!;
    const genB = getAuthSessionGen();
    const epochB = getRuntimeAuthEpoch();
    const persistedB = (await dbB.sync_meta.get("auth_epoch"))?.value as number;
    expect(auth.user?.id).toBe(2);
    expect((await getSyncSnapshot()).status).toBe("idle");

    // Start current Bob wrong-password /auth/login while A's /auth/login requests are still in flight
    authMode = "hold_wrong";
    const pCurLoginStoreB = auth.login("bob", "wrong-pw").catch((e) => e);
    const pCurLoginApiB = api("/auth/login", {
      method: "POST",
      body: { username: "bob", password: "wrong-pw" },
    }).catch((e) => e);
    await flushPromises();
    expect(deferredLoginB).toHaveLength(2);

    // Resolve stale A 401s and current B wrong-password 401s on the exact same tick
    const make401 = (code: string, message: string) =>
      new Response(JSON.stringify({ code, message, request_id: "req-401" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      });
    deferredLoginA[0](make401("INVALID_CREDENTIALS", "A密码错误"));
    deferredLoginA[1](make401("INVALID_CREDENTIALS", "A密码错误"));
    deferredLoginB[0](make401("INVALID_CREDENTIALS", "B密码错误"));
    deferredLoginB[1](make401("INVALID_CREDENTIALS", "B密码错误"));

    await pStaleLoginStoreA;
    const errApiA = await pStaleLoginApiA;
    const errStoreB = await pCurLoginStoreB;
    const errApiB = await pCurLoginApiB;
    await flushPromises();
    await new Promise((r) => setTimeout(r, 15));

    expect(resetSpy).not.toHaveBeenCalled();
    expect(redirectSpy).not.toHaveBeenCalled();
    expect(errApiA).toBeInstanceOf(AuthFormUnauthorizedError);
    expect(errStoreB).toBeInstanceOf(AuthFormUnauthorizedError);
    expect(errApiB).toBeInstanceOf(AuthFormUnauthorizedError);
    expect((errStoreB as AuthFormUnauthorizedError).status).toBe(401);
    expect((errStoreB as AuthFormUnauthorizedError).code).toBe("INVALID_CREDENTIALS");
    expect((errStoreB as AuthFormUnauthorizedError).message).toBe("B密码错误");
    expect(auth.error).toBe("B密码错误");
    expect(auth.user?.id).toBe(2);
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });
    expect(getAuthSessionGen()).toBe(genB);
    expect(getActiveLocalDb()).toBe(dbB);
    expect(getActiveOfflineUserId()).toBe(2);
    expect(getRuntimeAuthEpoch()).toBe(epochB);
    expect((await dbB.sync_meta.get("auth_epoch"))?.value).toBe(persistedB);
    expect((await getSyncSnapshot()).status).toBe("idle");

    // Sub-case 2: Two concurrent current-session /auth/login & /auth/register 401s + /auth/config 401 never reset
    deferredLoginB.length = 0;
    deferredRegB.length = 0;
    const pConcurrentLoginB = auth.login("bob", "wrong-1").catch((e) => e);
    const pConcurrentRegB = auth.register("bob_reg", "wrong-2").catch((e) => e);
    await flushPromises();
    expect(deferredLoginB).toHaveLength(1);
    expect(deferredRegB).toHaveLength(1);

    deferredLoginB[0](make401("INVALID_CREDENTIALS", "并发登录错误"));
    deferredRegB[0](make401("INVALID_CREDENTIALS", "并发注册错误"));

    const [errConcLogin, errConcReg] = await Promise.all([pConcurrentLoginB, pConcurrentRegB]);
    await flushPromises();
    await new Promise((r) => setTimeout(r, 15));

    expect((errConcLogin as { status?: number }).status).toBe(401);
    expect((errConcReg as { status?: number }).status).toBe(401);
    expect(auth.error.length).toBeGreaterThan(0);
    expect(resetSpy).not.toHaveBeenCalled();
    expect(redirectSpy).not.toHaveBeenCalled();
    expect(auth.user?.id).toBe(2);
    expect(readLastUser()).toMatchObject({ id: 2, expired: false });
    expect(getAuthSessionGen()).toBe(genB);
    expect(getActiveLocalDb()).toBe(dbB);
    expect((await getSyncSnapshot()).status).toBe("idle");

    authMode = "config_401";
    auth.demoMode = true;
    await auth.fetchConfig();
    expect(auth.demoMode).toBe(false);
    expect(resetSpy).not.toHaveBeenCalled();

    // Sub-case 3 (Positive control): two concurrent current non-auth 401s invoke reset exactly ONCE
    const pTodayB = api("/today").catch((e) => e);
    const pLibB = api("/library").catch((e) => e);
    await flushPromises();
    expect(deferredToday).toHaveLength(1);
    expect(deferredLib).toHaveLength(1);
    deferredToday[0](make401("UNAUTHORIZED", "会话已过期"));
    deferredLib[0](make401("UNAUTHORIZED", "会话已过期"));
    await Promise.all([pTodayB, pLibB]);
    await flushPromises();
    await new Promise((r) => setTimeout(r, 15));

    expect(resetSpy).toHaveBeenCalledTimes(1);
    expect(redirectSpy).toHaveBeenCalledTimes(1);
    expect(auth.user).toBeNull();
    expect(readLastUser()).toMatchObject({ id: 2, expired: true });
    expect((await getSyncSnapshot()).status).toBe("paused_auth");
  });

  it("F-P2-1: same-user re-login while first openUserDb() is in flight does not inherit stale null and yields an open active DB", async () => {
    trackTestUserId(1);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    setNavigatorOnline(true);

    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/login")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              user: userA,
              csrf_token: "csrf-alice-open",
              demo_mode: false,
              model_provider: "mock",
              app_name: "app",
              school: "cqu",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as never;

    const origOpen = CampusLocalDB.prototype.open;
    let openCalls = 0;
    let releaseFirstOpen!: () => void;
    const firstOpenGate = new Promise<void>((r) => {
      releaseFirstOpen = r;
    });
    let firstOpenEnteredResolve!: () => void;
    const firstOpenEntered = new Promise<void>((r) => {
      firstOpenEnteredResolve = r;
    });

    const openSpy = vi.spyOn(CampusLocalDB.prototype, "open").mockImplementation(function (
      this: CampusLocalDB,
    ) {
      openCalls += 1;
      if (openCalls === 1) {
        firstOpenEnteredResolve();
        return firstOpenGate.then(() => origOpen.call(this));
      }
      return origOpen.call(this);
    } as never);

    try {
      const p1 = auth.login("alice", "pw1");
      await firstOpenEntered;

      // Second login for the same user while first open() is still pending
      await auth.login("alice", "pw2");
      const db2 = getActiveLocalDb();
      expect(db2).not.toBeNull();
      expect(db2!.isOpen()).toBe(true);
      expect(getActiveOfflineUserId()).toBe(1);
      expect(openCalls).toBe(2);

      const epoch2 = getRuntimeAuthEpoch();
      const persisted2 = (await db2!.sync_meta.get("auth_epoch"))?.value;
      expect(persisted2).toBe(epoch2);
      expect(auth.user?.id).toBe(1);
      expect(readLastUser()).toMatchObject({ id: 1, expired: false });

      // Release stale first open and confirm it writes nothing to current session
      releaseFirstOpen();
      await p1;
      await flushPromises();
      await new Promise((r) => setTimeout(r, 15));

      expect(getActiveLocalDb()).toBe(db2);
      expect(db2!.isOpen()).toBe(true);
      expect(getActiveOfflineUserId()).toBe(1);
      expect(getRuntimeAuthEpoch()).toBe(epoch2);
      expect((await db2!.sync_meta.get("auth_epoch"))?.value).toBe(persisted2);
      expect((await getSyncSnapshot()).status).toBe("idle");

      await createTaskLocal(db2!, { title: "Post-relogin task", scheduled_date: "2026-11-25" });
      expect(await db2!.study_tasks.count()).toBe(1);
    } finally {
      releaseFirstOpen?.();
      openSpy.mockRestore();
    }
  });

  it("F-P2-2: module reset (vi.resetModules) preserves monotonic authSessionGen, unwraps stale fetch guard, and aborts/rejects prior pending fetch with SESSION_STALE", async () => {
    const savedFetch = globalThis.fetch;
    const savedAbortController = globalThis.AbortController;
    try {
      let rawCalls = 0;
      const pendingResolvers: Array<(r: Response) => void> = [];
      const rawFetch = vi.fn((input: RequestInfo | URL) => {
        rawCalls += 1;
        const url = String(input);
        if (url.endsWith("/api/v1/today")) {
          return new Promise<Response>((resolve) => {
            pendingResolvers.push(resolve);
          });
        }
        return Promise.resolve(
          new Response(JSON.stringify({ ok: true }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      });
      globalThis.fetch = rawFetch as never;

      // 1. Dynamic import net1, install guard, start pending /api/v1/today
      const net1 = await import("../network");
      net1.installAuthFetchGuard();
      const gen1 = net1.bumpAuthSessionGen();
      const sig1 = net1.getActiveSessionAbortSignal();
      const p1 = globalThis.fetch("/api/v1/today").catch((e) => e);
      await flushPromises();
      expect(rawCalls).toBe(1);

      // 2. Simulate HMR / module reset -> import net2
      vi.resetModules();
      const net2 = await import("../network");
      expect(net2).not.toBe(net1);
      expect(net2.getAuthSessionGen()).toBe(gen1);
      expect(net2.getActiveSessionAbortSignal()).toBe(sig1);

      net2.installAuthFetchGuard();
      const gen2 = net2.bumpAuthSessionGen();
      expect(gen2).toBe(gen1 + 1);
      expect(sig1?.aborted).toBe(true);

      pendingResolvers[0](
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
      const outcome1 = await p1;
      expect(net2.isSessionStaleError(outcome1)).toBe(true);
      expect((outcome1 as { code?: string }).code).toBe("SESSION_STALE");

      // Confirm no double-wrap: one normal request hits rawFetch exactly once
      const resOk = await globalThis.fetch("/api/v1/ping");
      expect(resOk.status).toBe(200);
      expect(rawCalls).toBe(2);

      // 3. Repeat without AbortController to prove shared-gen post-await check also rejects across resetModules
      Reflect.deleteProperty(globalThis, "AbortController");
      const p2 = globalThis.fetch("/api/v1/today").catch((e) => e);
      await flushPromises();
      expect(rawCalls).toBe(3);

      vi.resetModules();
      const net3 = await import("../network");
      expect(net3.getAuthSessionGen()).toBe(gen2);
      net3.installAuthFetchGuard();
      const gen3 = net3.bumpAuthSessionGen();
      expect(gen3).toBe(gen2 + 1);

      pendingResolvers[1](
        new Response(JSON.stringify({ late: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
      const outcome2 = await p2;
      expect(net3.isSessionStaleError(outcome2)).toBe(true);
      expect((outcome2 as { code?: string }).code).toBe("SESSION_STALE");
    } finally {
      try {
        (await import("../network")).uninstallAuthFetchGuard();
      } catch {
        /* ignore */
      }
      globalThis.AbortController = savedAbortController;
      globalThis.fetch = savedFetch;
    }
  });
});
