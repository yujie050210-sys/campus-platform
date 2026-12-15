import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import ElementPlus from "element-plus";
import { isSafeInternalPath, useNotifications } from "../notifications";
import { useAuth } from "../auth";
import { useSync } from "../sync";
import NotificationBell from "../../components/NotificationBell.vue";
import NotificationDrawer from "../../components/NotificationDrawer.vue";
import AppShell from "../../components/AppShell.vue";
import { router } from "../../router";
import { CampusLocalDB, openUserDb } from "../../offline/db";
import { bumpAuthSessionGen } from "../../offline/network";
import * as repository from "../../offline/repository";
import {
  cleanupOfflineTestEnv,
  freshTestPinia,
  setNavigatorOnline,
  trackTestUserId,
} from "../../offline/__tests__/testHelpers";

describe("notifications store, offline snapshot cache, same-user relogin & deep-link safety", () => {
  const originalFetch = globalThis.fetch;

  afterEach(async () => {
    useNotifications().reset();
    vi.useRealTimers();
    globalThis.fetch = originalFetch;
    Object.defineProperty(document, "visibilityState", {
      value: "visible",
      configurable: true,
    });
    vi.restoreAllMocks();
    await cleanupOfflineTestEnv([1, 2, 9]);
  });

  it.each(["old-first", "new-first"])("ignores superseded filter responses and preserves loading/cache: %s", async (order) => {
    freshTestPinia();
    trackTestUserId(1);
    const db = (await openUserDb(1))!;
    const notif = useNotifications();
    setNavigatorOnline(true);
    const pending: Array<(response: Response) => void> = [];
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      if (String(input).endsWith("unread-count")) return Promise.resolve(new Response("{}"));
      return new Promise<Response>((resolve) => { pending.push(resolve); });
    }) as typeof fetch;
    notif.startPolling({ userId: 1, role: "student", authGen: bumpAuthSessionGen() });
    const response = (id: number, kind: "campus_doc" | "system") => new Response(JSON.stringify({
      items: [{ id, kind, title: `${kind} ${id}`, body: "", link_path: "/today", meta: {},
        is_read: false, read_at: null, created_at: "2026-11-29T00:00:00Z" }],
      unread_count: id, next_cursor: id, has_more: true,
    }));
    const old = notif.fetchList({ reset: true, kind: "campus_doc", unreadOnly: true });
    const latest = notif.fetchList({ reset: true, kind: "all", unreadOnly: false });
    if (order === "old-first") {
      pending[0](response(1, "campus_doc"));
      await old;
      expect(notif.items).toEqual([]);
      expect(notif.loading).toBe(true);
      expect(await db.cached_snapshots.get("notifications:recent")).toBeUndefined();
    }
    pending[1](response(2, "system"));
    await latest;
    if (order === "new-first") {
      pending[0](response(1, "campus_doc"));
      await old;
    }
    expect(notif.items.map((item) => item.id)).toEqual([2]);
    expect(notif.nextCursor).toBe(2);
    expect(notif.hasMore).toBe(true);
    expect(notif.loading).toBe(false);
    expect(notif.loadingMore).toBe(false);
    const cached = (await db.cached_snapshots.get("notifications:recent"))?.data as { items: Array<{ id: number }> };
    expect(cached.items.map((item) => item.id)).toEqual([2]);
  });

  it("discards an old load-more when reset starts and ignores direct filter changes", async () => {
    freshTestPinia();
    const notif = useNotifications();
    setNavigatorOnline(true);
    const pending: Array<(response: Response) => void> = [];
    const urls: string[] = [];
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      if (String(input).endsWith("unread-count")) return Promise.resolve(new Response("{}"));
      urls.push(String(input));
      return new Promise<Response>((resolve) => { pending.push(resolve); });
    }) as typeof fetch;
    notif.startPolling({ userId: 9, role: "admin", authGen: bumpAuthSessionGen() });
    const response = (id: number) => new Response(JSON.stringify({ items: [{ id, kind: "system" }],
      unread_count: 0, next_cursor: id, has_more: true }));
    notif.nextCursor = 20;
    const more = notif.fetchList({ reset: false });
    const reset = notif.fetchList({ reset: true });
    expect(urls[0]).toContain("cursor=20");
    pending[0](response(19));
    await more;
    expect(notif.items).toEqual([]);
    expect(notif.loading).toBe(true);
    pending[1](response(40));
    await reset;
    expect(notif.items.map((item) => item.id)).toEqual([40]);
    expect(notif.loadingMore).toBe(false);
    const filtered = notif.fetchList({ reset: true, kind: "system" });
    notif.unreadOnly = true;
    pending[2](response(60));
    await filtered;
    expect(notif.items.map((item) => item.id)).toEqual([40]);
    expect(notif.nextCursor).toBe(40);
  });

  it.each(["startPolling", "openDrawer", "fetchList", "directHydrate"] as const)(
    "keeps the newer online list when a delayed offline snapshot arrives from %s",
    async (entry) => {
      freshTestPinia();
      trackTestUserId(1);
      const db = (await openUserDb(1))!;
      const notif = useNotifications();
      const ctx = { userId: 1, role: "student" as const, authGen: bumpAuthSessionGen() };
      const onlineItem = {
        id: 200, kind: "system" as const, title: "Online notification", body: "",
        link_path: "/today", meta: {}, is_read: false, read_at: null,
        created_at: "2026-11-29T10:00:00Z",
      };
      await db.cached_snapshots.put({
        cache_key: "notifications:recent",
        updated_at: "2026-11-29T09:00:00Z",
        data: { items: [{ ...onlineItem, id: 1, title: "Old offline notification" }], unread_count: 99 },
      });
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => new Response(JSON.stringify(
        String(input).endsWith("unread-count") ? {} : {
          items: [onlineItem], unread_count: 7, next_cursor: 180, has_more: true,
        },
      ))) as typeof fetch;

      if (entry !== "startPolling") {
        setNavigatorOnline(true);
        notif.startPolling(ctx);
        await flushPromises();
      }
      setNavigatorOnline(false);

      let releaseSnapshot!: () => void;
      const snapshotGate = new Promise<void>((resolve) => { releaseSnapshot = resolve; });
      let snapshotReadStarted!: () => void;
      const snapshotStarted = new Promise<void>((resolve) => { snapshotReadStarted = resolve; });
      const getSnapshot = repository.getSnapshot;
      vi.spyOn(repository, "getSnapshot").mockImplementationOnce(async (snapshotDb, key) => {
        const snapshot = await getSnapshot(snapshotDb, key);
        snapshotReadStarted();
        await snapshotGate;
        return snapshot;
      });

      let offlineFetch: Promise<void> | undefined;
      if (entry === "startPolling") notif.startPolling(ctx);
      else if (entry === "openDrawer") notif.openDrawer();
      else if (entry === "directHydrate") offlineFetch = notif.hydrateOfflineCache(ctx);
      else offlineFetch = notif.fetchList({ reset: true });
      await snapshotStarted;

      const expectOnlineList = () => expect({
        items: notif.items, unreadCount: notif.remoteUnreadCount,
        cursor: notif.nextCursor, hasMore: notif.hasMore, offlineCached: notif.offlineCached,
        loading: notif.loading, loadingMore: notif.loadingMore,
      }).toEqual({
        items: [onlineItem], unreadCount: 7, cursor: 180,
        hasMore: true, offlineCached: false, loading: false, loadingMore: false,
      });
      setNavigatorOnline(true);
      await notif.fetchList({ reset: true });
      expectOnlineList();
      releaseSnapshot();
      await offlineFetch;
      await flushPromises();
      expectOnlineList();
      expect((await db.cached_snapshots.get("notifications:recent"))?.data).toEqual({
        items: [onlineItem], unread_count: 7,
      });
    },
  );

  it("validates internal link paths strictly to prevent open redirects / XSS schemes", () => {
    expect(isSafeInternalPath("/today")).toBe(true);
    expect(isSafeInternalPath("/settings/term")).toBe(true);
    expect(isSafeInternalPath("/plans/12")).toBe(true);

    expect(isSafeInternalPath("//evil.com")).toBe(false);
    expect(isSafeInternalPath("https://evil.com/phish")).toBe(false);
    expect(isSafeInternalPath("/\\evil.com")).toBe(false);
    expect(isSafeInternalPath("\\\\evil.com")).toBe(false);
    expect(isSafeInternalPath("/javascript:alert(1)")).toBe(false);
    expect(isSafeInternalPath("javascript:alert(1)")).toBe(false);
    expect(isSafeInternalPath("")).toBe(false);
  });

  it("aggregates remote unread + student sync unread, respects visibility/offline/authGen, and guards loading in finally", async () => {
    vi.useFakeTimers();
    freshTestPinia();
    trackTestUserId(1);
    const notif = useNotifications();
    const sync = useSync();
    setNavigatorOnline(true);
    Object.defineProperty(document, "visibilityState", {
      value: "visible",
      configurable: true,
    });

    const deferredUnread: Array<(res: Response) => void> = [];
    let resolveDelayedList: ((res: Response) => void) | null = null;
    let pollHits = 0;

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/notifications/unread-count")) {
        pollHits += 1;
        if (pollHits === 1) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                unread_count: 3,
                by_kind: {
                  ddl_due: 2,
                  class_soon: 1,
                  campus_doc: 0,
                  system: 0,
                },
              }),
              { status: 200, headers: { "Content-Type": "application/json" } },
            ),
          );
        }
        return new Promise<Response>((resolve) => {
          deferredUnread.push(resolve);
        });
      }
      if (url.includes("/api/v1/notifications?") || url.endsWith("/api/v1/notifications")) {
        return new Promise<Response>((resolve) => {
          resolveDelayedList = resolve;
        });
      }
      if (url.endsWith("/api/v1/notifications/read-all") && init?.method === "POST") {
        return Promise.resolve(
          new Response(JSON.stringify({ ok: true, updated: 3, unread_count: 0 }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      return Promise.resolve(new Response("{}", { status: 200 }));
    }) as never;

    sync.conflicts = [
      {
        id: "c1",
        entity: "study_task",
        client_uuid: "uuid-1",
        entity_title: "Conflict 1",
        reason: "conflict_server_won",
        local_summary: "a",
        server_summary: "b",
        local_payload: {},
        server_payload: {},
        created_at: "2026-11-29T00:00:00Z",
        unread: true,
      },
    ];
    sync.failedCount = 1;
    sync.failedOps = [
      {
        seq: 1,
        op_id: "op1",
        entity: "study_task",
        client_uuid: "uuid-2",
        action: "upsert",
        client_updated_at: "2026-11-29T00:00:00Z",
        payload: {},
        status: "failed_permanent",
        attempt_count: 1,
        retry_count: 0,
        next_retry_at: 0,
        last_error: "ERR",
        created_at: "2026-11-29T00:00:00Z",
        entity_title: "Failed 1",
        reconcile_sync_seq: null,
      },
    ];

    const genA = bumpAuthSessionGen();
    notif.startPolling({ userId: 1, role: "student", authGen: genA });
    await vi.advanceTimersByTimeAsync(0);
    expect(notif.remoteUnreadCount).toBe(3);
    // 3 remote + 1 unread conflict + 1 failedCount = 5
    expect(notif.totalUnreadCount).toBe(5);
    expect(notif.pollingActive).toBe(true);

    // Hidden tab pauses polling
    Object.defineProperty(document, "visibilityState", {
      value: "hidden",
      configurable: true,
    });
    document.dispatchEvent(new Event("visibilitychange"));
    expect(notif.pollingActive).toBe(false);
    const hitsBeforeHidden = pollHits;
    await vi.advanceTimersByTimeAsync(65_000);
    expect(pollHits).toBe(hitsBeforeHidden);

    // Returning visible triggers 2nd poll + slow fetchList for A
    Object.defineProperty(document, "visibilityState", {
      value: "visible",
      configurable: true,
    });
    document.dispatchEvent(new Event("visibilitychange"));
    expect(pollHits).toBe(hitsBeforeHidden + 1);
    const pSlowListA = notif.fetchList({ reset: true });
    expect(notif.loading).toBe(true);

    // Switch to User B before A settles -> B starts loading=true; A finally MUST NOT clear B's loading!
    const genB = bumpAuthSessionGen();
    notif.reset();
    notif.startPolling({ userId: 2, role: "student", authGen: genB });
    notif.loading = true;

    deferredUnread[0]!(
      new Response(
        JSON.stringify({
          unread_count: 99,
          by_kind: {
            ddl_due: 99,
            class_soon: 0,
            campus_doc: 0,
            system: 0,
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    resolveDelayedList!(
      new Response(
        JSON.stringify({ items: [], unread_count: 99, next_cursor: null, has_more: false }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    await pSlowListA;
    await vi.advanceTimersByTimeAsync(0);
    expect(notif.remoteUnreadCount).toBe(0);
    expect(notif.loading).toBe(true); // A's finally did not overwrite B's loading!
    notif.reset();
  });

  it("caches recent 50 notifications + unread_count offline, keeps drawer readonly offline, and restarts polling on generation switch", async () => {
    freshTestPinia();
    trackTestUserId(1);
    const auth = useAuth();
    const notif = useNotifications();
    setNavigatorOnline(true);

    let unreadSeq = 0;
    let bootGeneration = 1;
    const fiftyFiveItems = Array.from({ length: 55 }, (_, i) => ({
      id: 100 - i,
      kind: "ddl_due" as const,
      title: `通知 ${i + 1}`,
      body: "内容",
      link_path: "/today",
      meta: {},
      is_read: i > 5,
      read_at: i > 5 ? "2026-11-29T00:00:00Z" : null,
      created_at: "2026-11-29T10:00:00Z",
    }));

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/system/bootstrap")) {
        return new Response(
          JSON.stringify({
            auth_mode: "local",
            workspace_id: "ws-notif-1",
            generation: bootGeneration,
            owner_id: 1,
            is_demo: false,
            profile: {
              display_name: "Stu 1",
              department: "CS",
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
            csrf_token: `csrf-${unreadSeq}`,
            expires_at: "2026-12-16T04:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/notifications/unread-count")) {
        unreadSeq += 1;
        return new Response(
          JSON.stringify({
            unread_count: unreadSeq === 1 ? 6 : 9,
            by_kind: {
              ddl_due: unreadSeq === 1 ? 6 : 9,
              class_soon: 0,
              campus_doc: 0,
              system: 0,
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/notifications?") || url.endsWith("/api/v1/notifications")) {
        return new Response(
          JSON.stringify({
            items: fiftyFiveItems,
            unread_count: 6,
            next_cursor: null,
            has_more: false,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/plans")) {
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/study/summary")) {
        return new Response(JSON.stringify({ start: "", end: "", days: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/focus/current") || url.endsWith("/api/v1/focus/sessions/current")) {
        return new Response(JSON.stringify({ session: null }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/sync/pull")) {
        return new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 200 });
    }) as never;

    await router.push("/design");
    await router.isReady();

    // First bootstrap for workspace gen 1
    await auth.bootstrap();
    const shellWrap = mount(AppShell, {
      global: { plugins: [router, ElementPlus] },
    });
    await vi.waitFor(() => expect(notif.remoteUnreadCount).toBe(6));

    await notif.fetchList({ reset: true });
    const db = (await openUserDb(1, { workspaceId: "ws-notif-1", generation: 1 }))!;
    const snap = await db.cached_snapshots.get("notifications:recent");
    expect(snap).toBeDefined();
    const cachedData = snap!.data as { items: unknown[]; unread_count: number };
    expect(cachedData.items).toHaveLength(50);
    expect(cachedData.unread_count).toBe(6);

    // Switching workspace generation (1 -> 2) with same owner_id MUST restart polling with new authGen & refresh count!
    bootGeneration = 2;
    await auth.bootstrap();
    await vi.waitFor(() => expect(notif.remoteUnreadCount).toBe(9));

    // Offline hydrate from notifications:recent and render readonly cards in drawer
    await notif.fetchList({ reset: true });
    setNavigatorOnline(false);
    notif.items = [];
    notif.remoteUnreadCount = 0;
    await notif.hydrateOfflineCache({
      userId: 1,
      role: "student",
      authGen: auth.sessionGen,
    });
    expect(notif.items).toHaveLength(50);
    expect(notif.remoteUnreadCount).toBe(6);

    const drawerWrap = mount(NotificationDrawer, {
      attachTo: document.body,
      global: { plugins: [router, ElementPlus] },
    });
    notif.drawerOpen = true;
    await flushPromises();
    const readonlyBtns = document.body.querySelectorAll("button.notif-card.is-readonly");
    expect(readonlyBtns.length).toBeGreaterThan(0);
    expect((readonlyBtns[0] as HTMLButtonElement).disabled).toBe(true);
    // Ensure retired community_reply tab is not rendered
    expect(document.body.textContent).not.toContain("社区回复");

    shellWrap.unmount();
    drawerWrap.unmount();
    notif.reset();
    await CampusLocalDB.delete("campus_local_w_ws-notif-1_g1_u1").catch(() => {});
    await CampusLocalDB.delete("campus_local_w_ws-notif-1_g2_u1").catch(() => {});
  });

  it("renders bell badge, drawer sync shortcut, remote markRead + safe route navigation", async () => {
    freshTestPinia();
    trackTestUserId(1);
    const auth = useAuth();
    const sync = useSync();
    const notif = useNotifications();
    auth.user = {
      id: 1,
      username: "stu1",
      role: "student",
      display_name: "Stu 1",
      department: "CS",
      grade: "2023",
    };
    auth.ready = true;
    setNavigatorOnline(true);

    const readCalls: number[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/v1/notifications?") || url.endsWith("/api/v1/notifications")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: 42,
                kind: "ddl_due",
                title: "DDL 提醒",
                body: "高数作业今晚截止",
                link_path: "/today",
                meta: {},
                is_read: false,
                read_at: null,
                created_at: "2026-11-29T10:00:00Z",
              },
              {
                id: 43,
                kind: "system",
                title: "恶意跳转拦截测试",
                body: "非站内路径不导航",
                link_path: "https://evil.example.com",
                meta: {},
                is_read: false,
                read_at: null,
                created_at: "2026-11-29T09:00:00Z",
              },
            ],
            unread_count: 2,
            next_cursor: null,
            has_more: false,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/notifications/42/read") && init?.method === "POST") {
        readCalls.push(42);
        return new Response(JSON.stringify({ ok: true, id: 42, unread_count: 1 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/notifications/unread-count")) {
        return new Response(
          JSON.stringify({
            unread_count: 2,
            by_kind: {
              ddl_due: 1,
              class_soon: 0,
              campus_doc: 0,
              system: 1,
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/today")) {
        return new Response(
          JSON.stringify({
            date: "2026-11-29",
            weekday: "周日",
            tasks: [],
            unplanned: [],
            plans: [],
            focus: null,
            checkin: null,
            summary: {
              start: "2026-11-29",
              end: "2026-11-29",
              days: [{ date: "2026-11-29", focus_seconds: 0, tasks_done: 0, checked_in: false }],
              totals: {
                focus_seconds: 0,
                tasks_done: 0,
                full_pomodoros: 0,
                checkin_days: 0,
                todo_tasks: 0,
                active_plans: 0,
              },
              streak: 0,
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/study/summary")) {
        return new Response(
          JSON.stringify({ start: "2026-11-23", end: "2026-11-29", days: [] }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/library")) {
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 200 });
    }) as never;

    if (!document.getElementById("app-rail")) {
      const rail = document.createElement("div");
      rail.id = "app-rail";
      document.body.appendChild(rail);
    }

    sync.conflicts = [
      {
        id: "sync-c1",
        entity: "study_task",
        client_uuid: "u-sync-1",
        entity_title: "冲突任务",
        reason: "conflict_server_won",
        local_summary: "local",
        server_summary: "server",
        local_payload: {},
        server_payload: {},
        created_at: "2026-11-29T08:00:00Z",
        unread: true,
      },
    ];

    const gen = bumpAuthSessionGen();
    auth.sessionGen = gen;
    notif.startPolling({ userId: 1, role: "student", authGen: gen });
    await flushPromises();

    await router.push("/design");
    await router.isReady();

    const bellWrap = mount(NotificationBell, {
      global: { plugins: [router, ElementPlus] },
    });
    const drawerWrap = mount(NotificationDrawer, {
      attachTo: document.body,
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    expect(bellWrap.text()).toContain("3"); // 2 remote + 1 conflict

    await bellWrap.find("button").trigger("click");
    await flushPromises();
    expect(notif.drawerOpen).toBe(true);
    expect(document.body.textContent).toContain("DDL 提醒");
    expect(document.body.textContent).toContain("本地同步冲突 / 失败");

    // Click remote notification -> marks read and pushes safe internal route /today
    const ddlBtn = Array.from(document.body.querySelectorAll("button.notif-card")).find((el) =>
      el.textContent?.includes("DDL 提醒"),
    ) as HTMLButtonElement | undefined;
    expect(ddlBtn).toBeDefined();
    ddlBtn!.click();
    await vi.waitFor(() => {
      expect(readCalls).toEqual([42]);
      expect(router.currentRoute.value.path).toBe("/today");
    });

    // Open again and click local sync card -> opens SyncConflictDrawer
    notif.openDrawer();
    await flushPromises();
    const syncBtn = document.body.querySelector("button.notif-card--sync") as HTMLButtonElement | null;
    expect(syncBtn).not.toBeNull();
    syncBtn!.click();
    await flushPromises();
    expect(sync.drawerOpen).toBe(true);

    bellWrap.unmount();
    drawerWrap.unmount();
  });
});
