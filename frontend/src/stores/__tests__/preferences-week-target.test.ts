import "fake-indexeddb/auto";
import { defineComponent, h } from "vue";
import { RouterView } from "vue-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import ElementPlus from "element-plus";
import { computeWeekInfo, usePreferences } from "../preferences";
import { useAuth } from "../auth";
import TodayPage from "../../views/TodayPage.vue";
import { router } from "../../router";
import { CampusLocalDB, getActiveLocalDb, getRuntimeAuthEpoch, openUserDb } from "../../offline/db";
import { bumpAuthSessionGen, getAuthSessionGen } from "../../offline/network";
import { DEFAULT_USER_PREFERENCE_VALUES, saveSnapshot } from "../../offline/repository";
import { MockSyncServer } from "../../offline/__tests__/mockSyncServer";
import { startSyncForUser } from "../../offline/syncEngine";
import {
  cleanupOfflineTestEnv,
  freshTestPinia,
  setNavigatorOnline,
  trackTestUserId,
} from "../../offline/__tests__/testHelpers";

describe("preferences store, dynamic week calculation & 150-min weekly target", () => {
  const originalFetch = globalThis.fetch;

  afterEach(async () => {
    vi.useRealTimers();
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
    await cleanupOfflineTestEnv([1, 2, 9]);
  });

  it("flushes offline preference A before online PATCH B and preserves both everywhere", async () => {
    freshTestPinia();
    trackTestUserId(1);
    setNavigatorOnline(false);
    const db = (await startSyncForUser({ id: 1, username: "stu1", role: "student", display_name: "Stu 1", department: "CS", grade: "2023" }))!;
    const prefs = usePreferences();
    const ctx = { userId: 1, role: "student" as const, authGen: getAuthSessionGen() };
    setNavigatorOnline(false);
    await prefs.updatePreferences({ weekly_focus_target_minutes: 300 }, ctx);
    const server = new MockSyncServer();
    server.installOnGlobalFetch();
    const syncFetch = globalThis.fetch;
    const order: string[] = [];
    let patchedServer: Record<string, unknown> = {};
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith("/sync/push")) order.push("push A");
      if (init?.method === "PATCH") {
        order.push("PATCH B");
        const synced = server.prefs.get(1);
        patchedServer = { ...DEFAULT_USER_PREFERENCE_VALUES, ...synced?.values,
          ...JSON.parse(init.body as string), version: (synced?.version ?? 0) + 1 };
        return new Response(JSON.stringify(patchedServer), { status: 200 });
      }
      return syncFetch(input, init);
    }) as typeof fetch;
    setNavigatorOnline(true);

    expect(await prefs.updatePreferences({ theme_mode: "dark" }, ctx)).toEqual({ saved: "online" });
    expect(order).toEqual(["push A", "PATCH B"]);
    for (const value of [prefs.prefs, await db.user_preferences.get("singleton"), patchedServer]) {
      expect(value).toMatchObject({ weekly_focus_target_minutes: 300, theme_mode: "dark" });
    }
    expect((await db.user_preferences.get("singleton"))?.local_pending).toBe(0);
    expect(await db.sync_outbox.count()).toBe(0);
  });

  it.each(["network", "failed_permanent", "reconciling"] as const)(
    "queues B with existing A and never PATCHes when pending cannot flush: %s", async (blocked) => {
      freshTestPinia();
      trackTestUserId(1);
      setNavigatorOnline(false);
      const db = (await startSyncForUser({ id: 1, username: "stu1", role: "student", display_name: "Stu 1", department: "CS", grade: "2023" }))!;
      const prefs = usePreferences();
      const ctx = { userId: 1, role: "student" as const, authGen: getAuthSessionGen() };
      setNavigatorOnline(false);
      await prefs.updatePreferences({ weekly_focus_target_minutes: 300 }, ctx);
      if (blocked !== "network") {
        await db.sync_outbox.toCollection().modify({ status: blocked, attempt_count: 1 });
      }
      const requests: string[] = [];
      globalThis.fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        requests.push(init?.method ?? "GET");
        if (init?.method === "PATCH") {
          return new Response(JSON.stringify({ ...DEFAULT_USER_PREFERENCE_VALUES, theme_mode: "dark", version: 2 }));
        }
        throw new TypeError("Failed to fetch");
      }) as typeof fetch;
      setNavigatorOnline(true);

      expect(await prefs.updatePreferences({ theme_mode: "dark" }, ctx)).toEqual({ saved: "offline" });
      expect(requests).not.toContain("PATCH");
      expect(prefs.prefs).toMatchObject({ weekly_focus_target_minutes: 300, theme_mode: "dark" });
      expect(await db.user_preferences.get("singleton")).toMatchObject({
        weekly_focus_target_minutes: 300, theme_mode: "dark", local_pending: 1,
      });
      const queue = await db.sync_outbox.orderBy("seq").toArray();
      expect(queue[queue.length - 1].payload).toMatchObject({ weekly_focus_target_minutes: 300, theme_mode: "dark" });
    },
  );

  it("stops an online save if auth changes while the pending push is in flight", async () => {
    freshTestPinia();
    trackTestUserId(1);
    setNavigatorOnline(false);
    const db = (await startSyncForUser({ id: 1, username: "stu1", role: "student", display_name: "Stu 1", department: "CS", grade: "2023" }))!;
    const prefs = usePreferences();
    const ctx = { userId: 1, role: "student" as const, authGen: getAuthSessionGen() };
    setNavigatorOnline(false);
    await prefs.updatePreferences({ weekly_focus_target_minutes: 300 }, ctx);
    let resolvePush!: (response: Response) => void;
    const methods: string[] = [];
    globalThis.fetch = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
      methods.push(init?.method ?? "GET");
      if (init?.method === "PATCH") return Promise.resolve(new Response(JSON.stringify({ ...DEFAULT_USER_PREFERENCE_VALUES, version: 2 })));
      return new Promise<Response>((resolve) => { resolvePush = resolve; });
    }) as typeof fetch;
    setNavigatorOnline(true);
    const saving = prefs.updatePreferences({ theme_mode: "dark" }, ctx);
    await vi.waitFor(() => expect(resolvePush).toBeTypeOf("function"));
    bumpAuthSessionGen();
    prefs.reset();
    resolvePush(new Response(JSON.stringify({ results: [] }), { status: 200 }));
    expect(await saving).toEqual({ saved: "stale" });
    expect(methods).not.toContain("PATCH");
    expect(prefs.prefs.theme_mode).toBe("system");
    expect((await db.user_preferences.get("singleton"))?.theme_mode).toBe("system");
  });

  it("computes teaching week priority correctly without ever falling back to timetable:<term>", () => {
    const today = new Date(2026, 10, 29); // 2026-11-29
    const cal = {
      term: "2026-2027-1",
      today: "2026-11-29",
      weekday: 7,
      term_start_date: "2026-09-07",
      total_weeks: 20,
      current_week: 12,
      status: "in_term" as const,
      source: "academic_calendar" as const,
    };

    // Priority 1: term_start_monday wins over calendar
    expect(computeWeekInfo("2026-11-23", cal, today)).toEqual({
      label: "第 1 周",
      status: "in_term",
      weekNumber: 1,
      source: "term_start_monday",
    });
    expect(computeWeekInfo("2026-12-01", cal, today)).toMatchObject({
      label: "未开学",
      status: "before_term",
    });
    // >= 30 weeks => unconfigured
    expect(computeWeekInfo("2026-01-01", cal, today)).toMatchObject({
      label: "未设周次",
      status: "unconfigured",
    });

    // Priority 2: academic calendar dynamically recomputed offline across days
    expect(computeWeekInfo(null, cal, today)).toEqual({
      label: "第 12 周",
      status: "in_term",
      weekNumber: 12,
      source: "academic_calendar",
    });
    expect(computeWeekInfo(null, cal, new Date(2027, 2, 1))).toMatchObject({
      label: "非教学周",
      status: "after_term",
    });

    // Priority 3: none configured
    expect(computeWeekInfo(null, null, today)).toEqual({
      label: "未设周次",
      status: "unconfigured",
      weekNumber: null,
      source: "none",
    });
  });

  it("ignores timetable:<term> snapshot offline and dynamically updates TodayPage/AppShell default 150-min target", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2026, 10, 29, 12, 0, 0));
    try {
    freshTestPinia();
    trackTestUserId(1);
    const auth = useAuth();
    const prefs = usePreferences();
    auth.user = {
      id: 1,
      username: "stu1",
      role: "student",
      display_name: "Stu 1",
      department: "CS",
      grade: "2023",
    };
    auth.ready = true;
    const db = (await openUserDb(1))!;
    // Poison timetable snapshot: must NEVER be used as week fallback
    await saveSnapshot(db, "timetable:2026-2027-1", {
      term_start_date: "2026-09-07",
      total_weeks: 20,
      current_week: 12,
    });
    setNavigatorOnline(false);

    await prefs.hydrate({
      userId: 1,
      role: "student",
      authGen: getAuthSessionGen(),
      offlineOnly: true,
    });
    expect(prefs.weekInfo.status).toBe("unconfigured");
    expect(prefs.weeklyTargetMinutes).toBe(150);

    if (!document.getElementById("app-rail")) {
      const rail = document.createElement("div");
      rail.id = "app-rail";
      document.body.appendChild(rail);
    }

    await router.push("/today");
    await router.isReady();

    const RouterHost = defineComponent({
      name: "TestRouterHost",
      render: () => h(RouterView),
    });
    const hostWrap = mount(RouterHost, {
      attachTo: document.body,
      global: { plugins: [router, ElementPlus] },
    });

    await vi.waitFor(() => {
      const todayComp = hostWrap.findComponent(TodayPage);
      expect(todayComp.exists()).toBe(true);
      expect(todayComp.text()).toContain("目标 2.5 小时");
    });

    // Empty workspaces must not invent a teaching week or prompt for a profile.
    expect(hostWrap.find(".topbar-week").exists()).toBe(false);
    expect(hostWrap.text()).not.toContain("未设周次");
    expect(hostWrap.text()).toContain("本周专注目标");
    expect(hostWrap.text()).toContain("/ 150 分钟");
    expect(hostWrap.findComponent(TodayPage).text()).not.toContain("目标 9 小时");

    // Offline student writes preferences via outbox (local_pending = 1)
    const updateRes = await prefs.updatePreferences(
      { weekly_focus_target_minutes: 300, term_start_monday: "2026-11-23" },
      { userId: 1, role: "student", authGen: getAuthSessionGen() },
    );
    expect(updateRes.saved).toBe("offline");
    await flushPromises();
    expect(hostWrap.text()).toContain("/ 300 分钟");
    expect(hostWrap.findComponent(TodayPage).text()).toContain("目标 5 小时");
    expect(hostWrap.text()).toContain("第 1 教学周");
    expect(await db.sync_outbox.count()).toBe(1);
    hostWrap.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("discards stale authGen responses, writes online student pref without outbox, and keeps admin Dexie-free", async () => {
    freshTestPinia();
    trackTestUserId(1);
    trackTestUserId(9);
    const prefs = usePreferences();
    await openUserDb(1);
    setNavigatorOnline(true);

    let prefGetCount = 0;
    let resolveSlowPref: ((res: Response) => void) | null = null;
    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/settings/preferences") && (!init?.method || init.method === "GET")) {
        prefGetCount += 1;
        if (prefGetCount === 1) {
          return new Promise<Response>((resolve) => {
            resolveSlowPref = resolve;
          });
        }
        return Promise.resolve(
          new Response(
            JSON.stringify({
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
              theme_mode: "light",
              ui_density: "comfortable",
              notify_before_class_minutes: 15,
              notify_ddl_enabled: true,
              default_rag_scope: "all",
              web_search_policy: "ask",
              answer_style: "concise",
              version: 1,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/v1/settings/preferences") && init?.method === "PATCH") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              current_term: "2026-2027-1",
              term_start_monday: null,
              gpa_scale: "4.0",
              custom_period_times_json: [],
              weekly_focus_target_minutes: 240,
              pomodoro_minutes: 25,
              short_break_minutes: 5,
              long_break_minutes: 15,
              auto_start_break: false,
              sound_enabled: true,
              default_task_minutes: 30,
              conflict_alert_enabled: true,
              theme_mode: "light",
              ui_density: "compact",
              notify_before_class_minutes: 15,
              notify_ddl_enabled: true,
              default_rag_scope: "all",
              web_search_policy: "ask",
              answer_style: "concise",
              version: 2,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return Promise.resolve(
        new Response(
          JSON.stringify({
            term: null,
            today: "2026-11-29",
            weekday: 7,
            term_start_date: null,
            total_weeks: null,
            current_week: null,
            status: "unconfigured",
            source: "none",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    }) as never;

    const genA = bumpAuthSessionGen();
    const pHydrateA = prefs.hydrate({ userId: 1, role: "student", authGen: genA });
    // Wait until fetchPreferences() is actually dispatched after local Dexie read
    await vi.waitFor(() => expect(resolveSlowPref).not.toBeNull());

    // Session switches before A's GET /settings/preferences resolves
    bumpAuthSessionGen();
    prefs.reset();
    resolveSlowPref!(
      new Response(
        JSON.stringify({
          current_term: "2025-2026-2",
          term_start_monday: null,
          gpa_scale: "5.0",
          custom_period_times_json: [],
          weekly_focus_target_minutes: 999,
          pomodoro_minutes: 25,
          short_break_minutes: 5,
          long_break_minutes: 15,
          auto_start_break: false,
          sound_enabled: true,
          default_task_minutes: 30,
          conflict_alert_enabled: true,
          theme_mode: "dark",
          ui_density: "compact",
          notify_before_class_minutes: 15,
          notify_ddl_enabled: true,
          default_rag_scope: "all",
          web_search_policy: "ask",
          answer_style: "concise",
          version: 1,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    await pHydrateA;
    expect(prefs.prefs.weekly_focus_target_minutes).toBe(150);

    // Online student PATCH writes Dexie with local_pending=0 and ZERO outbox
    const genStu = bumpAuthSessionGen();
    const db = getActiveLocalDb()!;
    const onlineSave = await prefs.updatePreferences(
      { weekly_focus_target_minutes: 240, ui_density: "compact" },
      { userId: 1, role: "student", authGen: genStu },
    );
    expect(onlineSave.saved).toBe("online");
    expect(await db.sync_outbox.count()).toBe(0);
    const cachedRow = await db.user_preferences.get("singleton");
    expect(cachedRow?.local_pending).toBe(0);
    expect(cachedRow?.weekly_focus_target_minutes).toBe(240);

    // Admin touches ZERO Dexie
    const openSpy = vi.spyOn(CampusLocalDB.prototype, "open");
    const genAdmin = bumpAuthSessionGen();
    await prefs.hydrate({ userId: 9, role: "admin", authGen: genAdmin });
    const adminSave = await prefs.updatePreferences(
      { ui_density: "compact" },
      { userId: 9, role: "admin", authGen: genAdmin },
    );
    expect(adminSave.saved).toBe("online");
    expect(openSpy).not.toHaveBeenCalled();
    expect(getRuntimeAuthEpoch()).toBeGreaterThanOrEqual(1);
  });
});
