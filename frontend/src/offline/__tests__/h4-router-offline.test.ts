import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import ElementPlus, { ElMessage } from "element-plus";
import { router } from "../../router";
import { useAuth } from "../../stores/auth";
import AppShell from "../../components/AppShell.vue";
import { CampusLocalDB } from "../db";
import { cleanupOfflineTestEnv, freshTestPinia, setNavigatorOnline, trackTestUserId } from "./testHelpers";

function routeRecordId(r: { path: string; name?: unknown; redirect?: unknown }): string {
  if (r.name) return `${r.path}#${String(r.name)}`;
  if (r.redirect) return `${r.path}#redirect:${String(r.redirect)}`;
  return `${r.path}#shell`;
}

function flattenRoutes() {
  return router.getRoutes();
}

describe("h4: 39-route offline guard audit, cold start & session-expired banner", () => {
  afterEach(async () => {
    vi.restoreAllMocks();
    await cleanupOfflineTestEnv([1, 9]);
    await CampusLocalDB.delete("campus_local_w_ws-cold-1_g1_u1").catch(() => {});
  });

  it("verifies router has 39 distinct route records (0 retired login/community/track/chat/password) and parent '/' never sets meta.offline", () => {
    const records = flattenRoutes();
    const adminRecords = records.filter((r) => r.path.startsWith("/admin/"));
    const ids = records.map(routeRecordId);
    expect(records.length).toBe(39);
    expect(new Set(ids).size).toBe(39);
    expect(adminRecords.length).toBe(12);

    // Retired routes must not exist
    for (const retired of [
      "/login",
      "/community",
      "/track",
      "/track/compare",
      "/account/password",
      "/admin/chat-reports",
      "/admin/chat-restrictions",
    ]) {
      expect(router.resolve(retired).name).toBe("not-found");
    }

    const rootShell = router.options.routes.find((r) => r.path === "/");
    expect(rootShell).toBeDefined();
    expect(rootShell!.meta?.offline).toBeUndefined();
    const childRedirect = records.find((r) => r.path === "/" && r.redirect === "/today");
    expect(childRedirect?.meta?.offline).toBe(true);
  });

  it("audits all 39 router.getRoutes() records with 39 real router.push calls offline", async () => {
    freshTestPinia();
    trackTestUserId(1);
    const auth = useAuth();
    const ownerUser = {
      id: 1,
      username: "local-owner",
      role: "student" as const,
      display_name: "本地所有者",
      department: "人工智能学院",
      grade: "2023级",
    };
    auth.user = ownerUser;
    auth.ready = true;
    setNavigatorOnline(false);

    const warnSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);

    await router.push("/today");
    expect(router.currentRoute.value.path).toBe("/today");

    type AuditSpec = {
      samplePath: string;
      expectPath: string;
      expectAllowed: boolean;
      checkShellNoInherit?: boolean;
    };

    const specByRecordId: Record<string, AuditSpec> = {
      "/motion#motion": { samplePath: "/motion", expectPath: "/motion", expectAllowed: true },
      "/#shell": {
        samplePath: "/library/quality",
        expectPath: "/today",
        expectAllowed: false,
        checkShellNoInherit: true,
      },
      "/#redirect:/today": { samplePath: "/", expectPath: "/today", expectAllowed: true },
      "/campus#campus": { samplePath: "/campus", expectPath: "/campus", expectAllowed: true },
      "/today#today": { samplePath: "/today", expectPath: "/today", expectAllowed: true },
      "/onboarding#onboarding": { samplePath: "/onboarding", expectPath: "/onboarding", expectAllowed: true },
      "/schedule#schedule": { samplePath: "/schedule", expectPath: "/schedule", expectAllowed: true },
      "/timetable#timetable": { samplePath: "/timetable", expectPath: "/timetable", expectAllowed: true },
      "/plans#plans": { samplePath: "/plans", expectPath: "/plans", expectAllowed: true },
      "/plans/:id#plan-detail": { samplePath: "/plans/local:abc-uuid", expectPath: "/plans/local:abc-uuid", expectAllowed: true },
      "/focus#focus": { samplePath: "/focus", expectPath: "/focus", expectAllowed: true },
      "/library#library": { samplePath: "/library", expectPath: "/library", expectAllowed: true },
      "/library/govern#library-govern": { samplePath: "/library/govern", expectPath: "/today", expectAllowed: false },
      "/library/quality#library-quality": { samplePath: "/library/quality", expectPath: "/today", expectAllowed: false },
      "/library/quality/eval-report#library-eval-report": {
        samplePath: "/library/quality/eval-report",
        expectPath: "/library/quality/eval-report",
        expectAllowed: true,
      },
      "/library/:docId#library-doc": { samplePath: "/library/1", expectPath: "/library/1", expectAllowed: true },
      "/assistant#assistant": { samplePath: "/assistant", expectPath: "/assistant", expectAllowed: true },
      "/assistant/:id#assistant-detail": { samplePath: "/assistant/1", expectPath: "/assistant/1", expectAllowed: true },
      "/insights#insights": { samplePath: "/insights", expectPath: "/insights", expectAllowed: true },
      "/graduation#graduation": { samplePath: "/graduation", expectPath: "/graduation", expectAllowed: true },
      "/services#redirect:/assistant": { samplePath: "/services", expectPath: "/assistant", expectAllowed: true },
      "/design#design": { samplePath: "/design", expectPath: "/design", expectAllowed: true },
      "/settings#settings-root": { samplePath: "/settings", expectPath: "/settings/general", expectAllowed: true },
      "/settings/:tab#settings": { samplePath: "/settings/privacy", expectPath: "/settings/privacy", expectAllowed: true },
      "/account/privacy#privacy": { samplePath: "/account/privacy", expectPath: "/today", expectAllowed: false },
      "/403#forbidden": { samplePath: "/403", expectPath: "/403", expectAllowed: true },
      "/:pathMatch(.*)*#not-found": { samplePath: "/unknown-page-404", expectPath: "/unknown-page-404", expectAllowed: true },
      // 12 online-only governance/quality legacy routes (redirect or direct)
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
    };

    const records = flattenRoutes();
    expect(records.length).toBe(39);
    expect(Object.keys(specByRecordId).length).toBe(39);

    const auditedIds = new Set<string>();
    let realPushCount = 0;

    for (const record of records) {
      const id = routeRecordId(record);
      const spec = specByRecordId[id];
      expect(spec, `Missing audit spec for route record: ${id}`).toBeDefined();
      auditedIds.add(id);

      await router.push(id === "/#redirect:/today" ? "/plans" : "/today");
      warnSpy.mockClear();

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
    }

    expect(realPushCount).toBe(39);
    expect(auditedIds.size).toBe(39);
  });

  it("allows single workspace owner to reach study, governance, quality & legacy admin redirects online", async () => {
    freshTestPinia();
    const auth = useAuth();
    auth.ready = true;
    auth.user = {
      id: 1,
      username: "local-owner",
      role: "student",
      display_name: "本地所有者",
      department: "人工智能学院",
      grade: "2023级",
    };
    setNavigatorOnline(true);

    await router.push("/admin/overview");
    expect(router.currentRoute.value.path).toBe("/library/quality");
    expect(document.title).toContain("知识库 · 质量");

    await router.push("/admin/documents");
    expect(router.currentRoute.value.path).toBe("/library/govern");
    expect(router.currentRoute.value.query.section).toBe("documents");

    await router.push("/admin/knowledge-gaps");
    expect(router.currentRoute.value.path).toBe("/library/quality");
    expect(router.currentRoute.value.query.section).toBe("gaps");

    await router.push("/admin/messages");
    expect(router.currentRoute.value.path).toBe("/admin/messages");

    await router.push("/account/privacy");
    expect(router.currentRoute.value.path).toBe("/settings/privacy");

    await router.push("/today");
    expect(router.currentRoute.value.path).toBe("/today");
    expect(document.title).toContain("今日");
  });

  it("handles offline cold start with workspace binding, refuses legacy last_user without workspace_id, and supports fake-online network fallback", async () => {
    vi.resetModules();
    await import("./testHelpers");
    const { setNavigatorOnline: setFreshOnline, freshTestPinia: freshP } = await import("./testHelpers");
    const { saveLastUser: saveLast } = await import("../network");
    const { ElMessage: FreshMsg } = await import("element-plus");
    const { router: coldRouter } = await import("../../router");

    freshP();
    saveLast(
      {
        id: 1,
        username: "local-owner",
        role: "student",
        display_name: "Owner",
        department: "CS",
        grade: "2023级",
      },
      false,
      { workspace_id: "ws-cold-1", generation: 1, is_demo: false },
    );
    setFreshOnline(false);
    const coldWarnSpy = vi.spyOn(FreshMsg, "warning").mockImplementation((() => {}) as never);

    await coldRouter.push("/admin/overview");
    expect(coldRouter.currentRoute.value.path).toBe("/today");
    expect(coldWarnSpy).toHaveBeenCalled();
    await (await import("../db")).closeActiveUserDb();

    vi.resetModules();
    const helpers2 = await import("./testHelpers");
    const { useAuth: useAuth2 } = await import("../../stores/auth");
    helpers2.freshTestPinia();
    const { saveLastUser: save2 } = await import("../network");
    save2(
      {
        id: 1,
        username: "local-owner",
        role: "student",
        display_name: "Owner",
        department: "CS",
        grade: "2023级",
      },
      false,
      { workspace_id: "ws-cold-1", generation: 1, is_demo: false },
    );
    const auth2 = useAuth2();
    auth2.ready = false;
    helpers2.setNavigatorOnline(true);
    globalThis.fetch = vi.fn().mockRejectedValue(new TypeError("Failed to fetch")) as never;
    const restored = await auth2.bootstrap();
    expect(restored).toBe(true);
    expect(auth2.offlineSession).toBe(true);
    expect(auth2.workspaceId).toBe("ws-cold-1");
    expect(auth2.generation).toBe(1);
    await (await import("../db")).closeActiveUserDb();

    vi.resetModules();
    const helpers3 = await import("./testHelpers");
    const { useAuth: useAuth3 } = await import("../../stores/auth");
    const { saveLastUser: save3 } = await import("../network");
    const db3 = await import("../db");
    helpers3.freshTestPinia();
    save3({
      id: 1,
      username: "legacy-u1",
      role: "student",
      display_name: "Legacy",
      department: "CS",
      grade: "2023",
    });
    helpers3.setNavigatorOnline(false);
    const auth3 = useAuth3();
    expect(await auth3.bootstrap()).toBe(false);
    expect(auth3.user).toBeNull();
    expect(db3.getActiveLocalDb()).toBeNull();
  });

  it("shows session-expired launcher reopen banner in AppShell when sessionExpired is true", async () => {
    freshTestPinia();
    const auth = useAuth();
    auth.ready = true;
    auth.user = null;
    auth.sessionExpired = true;
    auth.error = "本机会话已失效，同步已暂停并保留待传数据，请从启动器重新打开";
    setNavigatorOnline(true);

    await router.push("/today");
    await router.isReady();

    const wrapper = mount(AppShell, {
      global: {
        plugins: [router, ElementPlus],
        stubs: { CommandPalette: true, FocusBar: true, RouterView: true },
      },
    });
    await flushPromises();
    const banner = wrapper.find('[data-testid="workspace-session-banner"]');
    expect(banner.exists()).toBe(true);
    expect(banner.text()).toContain("从启动器重新打开");
    expect(wrapper.find('[data-testid="workspace-session-empty"]').exists()).toBe(true);
    expect(wrapper.find("router-view-stub").exists()).toBe(false);
    expect(wrapper.find("button.account__out").exists()).toBe(false);
    wrapper.unmount();
  });
});
