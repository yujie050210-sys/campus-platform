import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import ElementPlus, { ElMessage } from "element-plus";
import { router } from "../../router";
import { useAuth } from "../../stores/auth";
import AppShell from "../../components/AppShell.vue";
import { cleanupOfflineTestEnv, freshTestPinia, setNavigatorOnline, trackTestUserId } from "./testHelpers";

function routeRecordId(r: { path: string; name?: unknown; redirect?: unknown }): string {
  if (r.name) return `${r.path}#${String(r.name)}`;
  if (r.redirect) return `${r.path}#redirect:${String(r.redirect)}`;
  return `${r.path}#shell`;
}

function flattenRoutes() {
  return router.getRoutes();
}

describe("h4: 41-route offline guard audit, cold start & AppShell offline badges", () => {
  afterEach(async () => {
    vi.restoreAllMocks();
    await cleanupOfflineTestEnv([1, 9]);
  });

  it("verifies router has 41 distinct route records (14 admin) and parent '/' never sets meta.offline", () => {
    const records = flattenRoutes();
    const adminRecords = records.filter((r) => r.path.startsWith("/admin/"));
    const ids = records.map(routeRecordId);
    expect(records.length).toBe(41);
    expect(new Set(ids).size).toBe(41);
    expect(adminRecords.length).toBe(14);

    const rootShell = router.options.routes.find((r) => r.path === "/");
    expect(rootShell).toBeDefined();
    expect(rootShell!.meta?.offline).toBeUndefined();
    const childRedirect = records.find((r) => r.path === "/" && r.redirect === "/today");
    expect(childRedirect?.meta?.offline).toBe(true);
  });

  it("audits all 41 router.getRoutes() records with 41 real router.push calls (including /login, / redirect & / shell)", async () => {
    freshTestPinia();
    trackTestUserId(1);
    const auth = useAuth();
    const stuUser = {
      id: 1,
      username: "stu1",
      role: "student" as const,
      display_name: "Stu 1",
      department: "CS",
      grade: "2023",
    };
    auth.user = stuUser;
    auth.ready = true;
    setNavigatorOnline(false);

    const warnSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);

    await router.push("/today");
    expect(router.currentRoute.value.path).toBe("/today");

    type AuditSpec = {
      samplePath: string;
      expectPath: string;
      expectAllowed: boolean;
      unauthenticated?: boolean;
      checkShellNoInherit?: boolean;
    };

    const specByRecordId: Record<string, AuditSpec> = {
      "/login#login": { samplePath: "/login", expectPath: "/login", expectAllowed: true, unauthenticated: true },
      "/motion#motion": { samplePath: "/motion", expectPath: "/motion", expectAllowed: true },
      "/#shell": {
        samplePath: "/community",
        expectPath: "/today",
        expectAllowed: false,
        checkShellNoInherit: true,
      },
      "/#redirect:/today": { samplePath: "/", expectPath: "/today", expectAllowed: true },
      "/today#today": { samplePath: "/today", expectPath: "/today", expectAllowed: true },
      "/schedule#schedule": { samplePath: "/schedule", expectPath: "/schedule", expectAllowed: true },
      "/timetable#timetable": { samplePath: "/timetable", expectPath: "/timetable", expectAllowed: true },
      "/plans#plans": { samplePath: "/plans", expectPath: "/plans", expectAllowed: true },
      "/plans/:id#plan-detail": { samplePath: "/plans/local:abc-uuid", expectPath: "/plans/local:abc-uuid", expectAllowed: true },
      "/focus#focus": { samplePath: "/focus", expectPath: "/focus", expectAllowed: true },
      "/library#library": { samplePath: "/library", expectPath: "/library", expectAllowed: true },
      "/library/:docId#library-doc": { samplePath: "/library/1", expectPath: "/library/1", expectAllowed: true },
      "/insights#insights": { samplePath: "/insights", expectPath: "/insights", expectAllowed: true },
      "/graduation#graduation": { samplePath: "/graduation", expectPath: "/graduation", expectAllowed: true },
      "/design#design": { samplePath: "/design", expectPath: "/design", expectAllowed: true },
      "/settings#settings-root": { samplePath: "/settings", expectPath: "/settings/profile", expectAllowed: true },
      "/settings/:tab#settings": { samplePath: "/settings/term", expectPath: "/settings/term", expectAllowed: true },
      "/403#forbidden": { samplePath: "/403", expectPath: "/403", expectAllowed: true },
      "/:pathMatch(.*)*#not-found": { samplePath: "/unknown-page-404", expectPath: "/unknown-page-404", expectAllowed: true },
      // M4-A：/assistant 与 /assistant/:id 开放 meta.offline: true（支持本地 BM25 与仅内存本机临时回答）
      "/assistant#assistant": { samplePath: "/assistant", expectPath: "/assistant", expectAllowed: true },
      "/assistant/:id#assistant-detail": { samplePath: "/assistant/1", expectPath: "/assistant/1", expectAllowed: true },
      "/services#redirect:/assistant": { samplePath: "/services", expectPath: "/assistant", expectAllowed: true },
      // Blocked 5 online-only student routes
      "/community#community": { samplePath: "/community", expectPath: "/today", expectAllowed: false },
      "/track#track": { samplePath: "/track", expectPath: "/today", expectAllowed: false },
      "/track/compare#track-compare": { samplePath: "/track/compare", expectPath: "/today", expectAllowed: false },
      "/account/password#password": { samplePath: "/account/password", expectPath: "/today", expectAllowed: false },
      "/account/privacy#privacy": { samplePath: "/account/privacy", expectPath: "/today", expectAllowed: false },
      // Blocked 14 admin routes
      "/admin/overview#admin-overview": { samplePath: "/admin/overview", expectPath: "/today", expectAllowed: false },
      "/admin/knowledge-gaps#admin-knowledge-gaps": { samplePath: "/admin/knowledge-gaps", expectPath: "/today", expectAllowed: false },
      "/admin/academic-rules#admin-academic-rules": { samplePath: "/admin/academic-rules", expectPath: "/today", expectAllowed: false },
      "/admin/documents#admin-documents": { samplePath: "/admin/documents", expectPath: "/today", expectAllowed: false },
      "/admin/documents/new#admin-document-new": { samplePath: "/admin/documents/new", expectPath: "/today", expectAllowed: false },
      "/admin/documents/:id#admin-document-detail": { samplePath: "/admin/documents/1", expectPath: "/today", expectAllowed: false },
      "/admin/documents/:id/versions/new#admin-version-new": { samplePath: "/admin/documents/1/versions/new", expectPath: "/today", expectAllowed: false },
      "/admin/versions/:id#admin-version-review": { samplePath: "/admin/versions/1", expectPath: "/today", expectAllowed: false },
      "/admin/tasks#admin-tasks": { samplePath: "/admin/tasks", expectPath: "/today", expectAllowed: false },
      "/admin/messages#admin-messages": { samplePath: "/admin/messages", expectPath: "/today", expectAllowed: false },
      "/admin/messages/:id#admin-message-detail": { samplePath: "/admin/messages/1", expectPath: "/today", expectAllowed: false },
      "/admin/feedback#admin-feedback": { samplePath: "/admin/feedback", expectPath: "/today", expectAllowed: false },
      "/admin/chat-reports#admin-chat-reports": { samplePath: "/admin/chat-reports", expectPath: "/today", expectAllowed: false },
      "/admin/chat-restrictions#admin-chat-restrictions": { samplePath: "/admin/chat-restrictions", expectPath: "/today", expectAllowed: false },
    };

    const records = flattenRoutes();
    expect(records.length).toBe(41);
    expect(Object.keys(specByRecordId).length).toBe(41);

    const auditedIds = new Set<string>();
    let realPushCount = 0;

    for (const record of records) {
      const id = routeRecordId(record);
      const spec = specByRecordId[id];
      expect(spec, `Missing audit spec for route record: ${id}`).toBeDefined();
      auditedIds.add(id);

      await router.push(id === "/#redirect:/today" ? "/plans" : "/today");
      warnSpy.mockClear();

      if (spec.unauthenticated) {
        auth.user = null;
      } else {
        auth.user = stuUser;
      }
      if (spec.checkShellNoInherit) {
        expect(record.meta?.offline).toBeUndefined();
      }

      await router.push(spec.samplePath);
      realPushCount += 1;

      expect(router.currentRoute.value.path).toBe(spec.expectPath);
      if (spec.expectAllowed) {
        expect(warnSpy).not.toHaveBeenCalled();
      } else {
        expect(warnSpy).toHaveBeenCalled();
      }

      auth.user = stuUser;
    }

    expect(realPushCount).toBe(41);
    expect(auditedIds.size).toBe(41);
    console.info(
      `[h4-41-audit] total_records=${records.length} real_pushes=${realPushCount} unique_record_ids=${auditedIds.size}`,
    );

    // Authenticated student visiting /login offline is redirected cleanly to /today
    await router.push("/login");
    expect(router.currentRoute.value.path).toBe("/today");
  });

  it("allows offline admin on /403, unknown 404 & /login without redirect loop (offlineSession true & false), while still redirecting online admin from /login", async () => {
    freshTestPinia();
    trackTestUserId(9);
    const auth = useAuth();
    const adminUser = {
      id: 9,
      username: "admin",
      role: "admin" as const,
      display_name: "Admin",
      department: "",
      grade: "",
    };

    const warnSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);

    for (const offlineSessionFlag of [false, true]) {
      auth.user = adminUser;
      auth.ready = true;
      auth.offlineSession = offlineSessionFlag;
      setNavigatorOnline(false);

      // Item ①: public/system pages remain accessible offline even for admin
      for (const sysPath of ["/403", "/unknown-admin-404", "/motion", "/design"]) {
        warnSpy.mockClear();
        await router.push(sysPath);
        expect(router.currentRoute.value.path).toBe(sysPath);
        expect(warnSpy).not.toHaveBeenCalled();
      }

      // Item ②: offline admin visiting /login stays on /login with NO redirect loop even when offlineSession=false
      const navLog: string[] = [];
      const removeHook = router.afterEach((to) => {
        navLog.push(to.fullPath);
      });
      await router.push("/login");
      expect(router.currentRoute.value.path).toBe("/login");
      expect(navLog.some((p) => p.startsWith("/admin/"))).toBe(false);

      // Offline admin hitting /admin/overview redirects cleanly to /login?reason=admin_offline without bouncing
      navLog.length = 0;
      warnSpy.mockClear();
      await router.push("/admin/overview");
      expect(router.currentRoute.value.path).toBe("/login");
      expect(router.currentRoute.value.query.reason).toBe("admin_offline");
      expect(warnSpy).toHaveBeenCalledTimes(1);
      expect(navLog).toEqual(["/login?reason=admin_offline"]);

      // Offline admin hitting /settings or /settings/profile also redirects cleanly to /login?reason=admin_offline without looping
      for (const blockedAdminSettings of ["/settings", "/settings/profile"]) {
        navLog.length = 0;
        warnSpy.mockClear();
        await router.push(blockedAdminSettings);
        expect(router.currentRoute.value.path).toBe("/login");
        expect(router.currentRoute.value.query.reason).toBe("admin_offline");
        expect(warnSpy).toHaveBeenCalledTimes(1);
        expect(navLog).toEqual(["/login?reason=admin_offline"]);
      }

      // Offline admin hitting student route /today routes cleanly to /login?reason=admin_offline without looping
      navLog.length = 0;
      await router.push("/today");
      expect(router.currentRoute.value.path).toBe("/login");
      expect(router.currentRoute.value.query.reason).toBe("admin_offline");
      removeHook();
    }

    // Online admin visiting /login still redirects to /admin/overview
    setNavigatorOnline(true);
    auth.offlineSession = false;
    await router.push("/login");
    expect(router.currentRoute.value.path).toBe("/admin/overview");
  });

  it("handles offline cold start deep link, fake-online network fallback & offline admin login isolation", async () => {
    // 1. True cold start (from.matched.length === 0) via vi.resetModules() + fresh router
    vi.resetModules();
    await import("./testHelpers");
    const { setNavigatorOnline: setFreshOnline, freshTestPinia: freshP } = await import("./testHelpers");
    const { saveLastUser: saveLast } = await import("../network");
    const { ElMessage: FreshMsg } = await import("element-plus");
    const { router: coldRouter } = await import("../../router");

    freshP();
    trackTestUserId(1);
    saveLast({
      id: 1,
      username: "stu1",
      role: "student",
      display_name: "Stu 1",
      department: "CS",
      grade: "2023",
    });
    setFreshOnline(false);
    const coldWarnSpy = vi.spyOn(FreshMsg, "warning").mockImplementation((() => {}) as never);

    await coldRouter.push("/community");
    expect(coldRouter.currentRoute.value.path).toBe("/today");
    expect(coldWarnSpy).toHaveBeenCalled();
    await (await import("../db")).closeActiveUserDb();

    // 2. Fake-online network error (navigator.onLine === true, fetchMe rejects TypeError) -> offlineSession
    vi.resetModules();
    const helpers2 = await import("./testHelpers");
    const { useAuth: useAuth2 } = await import("../../stores/auth");
    helpers2.freshTestPinia();
    const { saveLastUser: save2 } = await import("../network");
    save2({
      id: 1,
      username: "stu1",
      role: "student",
      display_name: "Stu 1",
      department: "CS",
      grade: "2023",
    });
    const auth2 = useAuth2();
    auth2.ready = false;
    helpers2.setNavigatorOnline(true);
    globalThis.fetch = vi.fn().mockRejectedValue(new TypeError("Failed to fetch")) as never;
    await auth2.fetchMe();
    expect(auth2.offlineSession).toBe(true);
    expect(auth2.user?.id).toBe(1);
    await (await import("../db")).closeActiveUserDb();

    // 3. Offline admin cold start stays on /login?reason=admin_offline without bouncing back to /admin/overview
    vi.resetModules();
    const helpers3 = await import("./testHelpers");
    const { saveLastUser: save3 } = await import("../network");
    const { router: adminRouter } = await import("../../router");
    helpers3.freshTestPinia();
    save3({
      id: 9,
      username: "admin",
      role: "admin",
      display_name: "Admin",
      department: "",
      grade: "",
    });
    helpers3.setNavigatorOnline(false);
    await adminRouter.push("/admin/overview");
    expect(adminRouter.currentRoute.value.path).toBe("/login");
    expect(adminRouter.currentRoute.value.query.reason).toBe("admin_offline");
  });

  it("renders AppShell online-only nav items with .is-offline and 离线 badge while remaining clickable", async () => {
    freshTestPinia();
    trackTestUserId(1);
    const auth = useAuth();
    auth.user = {
      id: 1,
      username: "stu1",
      role: "student",
      display_name: "Stu 1",
      department: "CS",
      grade: "2023",
    };
    auth.ready = true;
    setNavigatorOnline(false, true);
    await router.push("/today");
    await router.isReady();

    const wrapper = mount(AppShell, {
      global: {
        plugins: [router, ElementPlus],
      },
    });
    await flushPromises();
    const offlineLinks = wrapper.findAll("a.nav-item.is-offline");
    expect(offlineLinks.length).toBeGreaterThanOrEqual(2);
    expect(wrapper.text()).toContain("离线");
    wrapper.unmount();
  });
});
