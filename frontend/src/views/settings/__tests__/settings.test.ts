import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import ElementPlus, { ElMessageBox } from "element-plus";
import { router } from "../../../router";
import { useAuth } from "../../../stores/auth";
import { bumpAuthSessionGen } from "../../../offline/network";
import { CampusLocalDB, openUserDb } from "../../../offline/db";
import { cacheReaderDocument, searchOfflineBm25 } from "../../../offline/bm25";
import { createTaskLocal, saveSnapshot } from "../../../offline/repository";
import SettingsLayout from "../SettingsLayout.vue";
import SettingsAiTab from "../SettingsAiTab.vue";
import SettingsSecurityTab from "../SettingsSecurityTab.vue";
import SettingsStudyTab from "../SettingsStudyTab.vue";
import SettingsSyncTab from "../SettingsSyncTab.vue";
import SettingsTermTab from "../SettingsTermTab.vue";
import SettingsProfileTab from "../SettingsProfileTab.vue";
import SettingsAboutTab from "../SettingsAboutTab.vue";
import { usePreferences } from "../../../stores/preferences";
import {
  cleanupOfflineTestEnv,
  freshTestPinia,
  setNavigatorOnline,
  trackTestUserId,
} from "../../../offline/__tests__/testHelpers";

describe("M3-B 8-tab Settings Center, role boundary, legacy redirects & BYOK security", () => {
  const originalFetch = globalThis.fetch;

  afterEach(async () => {
    vi.useRealTimers();
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
    await cleanupOfflineTestEnv([1, 2, 9]);
  });

  it.each([
    [new Date(2031, 7, 31), "2028-2029-1", "2032-2033-2"],
    [new Date(2031, 8, 1), "2029-2030-1", "2033-2034-2"],
  ])("offers ten dynamic academic terms and still saves a custom term at %s", async (today, first, last) => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(today);
    freshTestPinia();
    trackTestUserId(1);
    const auth = useAuth();
    auth.user = { id: 1, username: "stu1", role: "student", display_name: "Stu", department: "", grade: "" };
    auth.ready = true;
    const db = (await openUserDb(1))!;
    setNavigatorOnline(false);
    const wrapper = mount(SettingsTermTab, { global: { plugins: [router, ElementPlus] } });
    try {
      const input = wrapper.find("input[list]");
      expect(input.exists()).toBe(true);
      const options = wrapper.findAll(`datalist[id="${input.attributes("list")}"] option`)
        .map((option) => option.attributes("value"));
      expect(options).toHaveLength(10);
      expect(options[0]).toBe(first);
      expect(options[9]).toBe(last);
      expect(new Set(options).size).toBe(10);
      await input.setValue("我的自定义学期");
      await wrapper.find("form").trigger("submit.prevent");
      await vi.waitFor(() => expect(usePreferences().prefs.current_term).toBe("我的自定义学期"));
      expect((await db.user_preferences.get("singleton"))?.current_term).toBe("我的自定义学期");
      const count = await db.sync_outbox.count();
      await input.setValue("x".repeat(33));
      await wrapper.find("form").trigger("submit.prevent");
      await flushPromises();
      expect((await db.user_preferences.get("singleton"))?.current_term).toBe("我的自定义学期");
      expect(await db.sync_outbox.count()).toBe(count);
    } finally { wrapper.unmount(); }
  });

  it.each([
    ["student", "self_selected", "自主选择（self_selected）"],
    ["admin", "official", "官方认证（official）"],
    ["student", "", "未提供认证信息"],
  ] as const)("shows readonly school verification for %s / %s", async (role, verified, label) => {
    freshTestPinia();
    const auth = useAuth();
    auth.user = { id: 9, username: "u", role, display_name: "U", department: "", grade: "" };
    auth.ready = true;
    setNavigatorOnline(true);
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => new Response(JSON.stringify(String(input).includes("/schools") ? { items: [] } : { username: "u", role,
      display_name: "U", department: "", grade: "", school_id: null, school_name: null,
      school_verified_type: verified, major: "", graduation_year: null, target_track: "" }))) as typeof fetch;
    const wrapper = mount(SettingsProfileTab, { global: { plugins: [router, ElementPlus] } });
    try {
      await flushPromises();
      const field = wrapper.findAll("label").find((item) => item.text().includes("学校认证类型"));
      expect(field).toBeDefined();
      expect(field!.find("input").attributes("readonly")).toBeDefined();
      expect((field!.find("input").element as HTMLInputElement).value).toBe(label);
    } finally { wrapper.unmount(); }
  });

  it.each([false, true])("renders offline About guidance and runtime without requests (desktop=%s)", async (desktop) => {
    freshTestPinia();
    setNavigatorOnline(false);
    globalThis.fetch = vi.fn().mockRejectedValue(new Error("About must work offline"));
    if (desktop) Object.defineProperty(window, "__TAURI_INTERNALS__", { value: {}, configurable: true });
    const wrapper = mount(SettingsAboutTab, { global: { plugins: [router, ElementPlus] } });
    try {
      for (const text of ["课表导入", "成绩导入", "Mock", "BYOK", "local_gateway", "隐私", desktop ? "桌面" : "Web"]) {
        expect(wrapper.text()).toContain(text);
      }
      expect(globalThis.fetch).not.toHaveBeenCalled();
    } finally {
      wrapper.unmount();
      Reflect.deleteProperty(window, "__TAURI_INTERNALS__");
    }
  });

  it.each(["parameters", "mode"])("uses the clicked AI test snapshot when %s change before the server returns", async (change) => {
    freshTestPinia();
    const auth = useAuth();
    auth.user = { id: 9, username: "admin", role: "admin", display_name: "Admin", department: "", grade: "" };
    auth.ready = true;
    auth.sessionGen = bumpAuthSessionGen();
    setNavigatorOnline(true);
    let resolveTest!: (response: Response) => void;
    const localUrls: string[] = [];
    const payloads: unknown[] = [];
    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/llm/test")) {
        payloads.push(JSON.parse(init?.body as string));
        return new Promise<Response>((resolve) => { resolveTest = resolve; });
      }
      if (url.startsWith("http://127.0.0.1")) {
        localUrls.push(url);
        return Promise.resolve(new Response(JSON.stringify({ data: [{ id: "clicked-model" }] })));
      }
      return Promise.resolve(new Response(JSON.stringify({ mode: "local_gateway", provider_preset: "magpie",
        base_url: "http://127.0.0.1:3425/v1", model_name: "clicked-model", has_key: false, api_key_mask: "", key_version: 1 })));
    }) as typeof fetch;
    const wrapper = mount(SettingsAiTab, { global: { plugins: [router, ElementPlus] } });
    try {
      await flushPromises();
      await wrapper.findAll("button").find((button) => button.text() === "测试连接")!.trigger("click");
      expect(payloads).toEqual([{ mode: "local_gateway", base_url: "http://127.0.0.1:3425/v1", model_name: "clicked-model" }]);
      if (change === "mode") {
        await wrapper.findAll("button.theme-card").find((button) => button.text().includes("内置演示模型"))!.trigger("click");
      } else {
        await wrapper.findAll("button.notif-tab").find((button) => button.text() === "Ollama")!.trigger("click");
        await wrapper.find('input[type="url"]').setValue("http://127.0.0.1:11434/v1");
        await wrapper.find('input[placeholder="例如 qwen2.5:7b"]').setValue("changed-model");
      }
      resolveTest(new Response(JSON.stringify({ ok: true, client_check_required: true })));
      await flushPromises();
      expect(localUrls).toEqual(["http://127.0.0.1:3425/v1/models"]);
      expect(wrapper.text()).toContain("clicked-model");
      expect(wrapper.text()).toContain("当前配置尚未测试");
    } finally { wrapper.unmount(); }
  });

  it("shows 8 tabs for student, restricts admin to 5 tabs with zero Privacy/Dexie access, and preserves legacy redirects", async () => {
    freshTestPinia();
    trackTestUserId(1);
    trackTestUserId(9);
    const auth = useAuth();
    setNavigatorOnline(true);

    const requestedUrls: string[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      requestedUrls.push(url);
      if (url.endsWith("/api/v1/settings/profile")) {
        return new Response(
          JSON.stringify({
            username: auth.user?.username ?? "u",
            display_name: auth.user?.display_name ?? "U",
            department: "CS",
            grade: "2023",
            role: auth.user?.role ?? "student",
            school_id: 3442,
            school_name: "重庆文理学院",
            major: "软件工程",
            graduation_year: 2027,
            school_verified_type: "self_selected",
            target_track: "kaoyan",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/schools")) {
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/auth/sessions")) {
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 200 });
    }) as never;

    // 1. Student sees all 8 tabs + legacy URL redirects
    auth.user = {
      id: 1,
      username: "stu1",
      role: "student",
      display_name: "Student 1",
      department: "CS",
      grade: "2023",
    };
    auth.ready = true;

    await router.push("/settings?tab=ai&extra=1");
    expect(router.currentRoute.value.path).toBe("/settings/ai");
    expect(router.currentRoute.value.query.extra).toBe("1");
    expect(router.currentRoute.value.query.tab).toBeUndefined();

    await router.push("/settings?tab=nonexistent");
    expect(router.currentRoute.value.path).toBe("/settings/profile");

    await router.push("/account/password");
    expect(router.currentRoute.value.path).toBe("/settings/security");
    expect(router.currentRoute.value.query.section).toBe("password");

    await router.push("/account/privacy");
    expect(router.currentRoute.value.path).toBe("/settings/security");
    expect(router.currentRoute.value.query.section).toBe("privacy");

    await router.push("/settings/profile");
    const studentWrap = mount(SettingsLayout, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    const stuTabLinks = studentWrap.findAll("a.settings-nav__item");
    expect(stuTabLinks).toHaveLength(8);
    expect(stuTabLinks.map((a) => a.text().trim())).toEqual([
      "个人与学籍档案",
      "学期与课表设置",
      "学习与专注偏好",
      "AI 模型与知识库",
      "外观与提醒",
      "离线存储与同步",
      "账号安全与隐私",
      "帮助与关于",
    ]);
    studentWrap.unmount();

    // 2. Admin sees ONLY 5 tabs, disabled tabs redirect -> /settings/profile, /account/privacy -> /admin/overview, ZERO Privacy & ZERO Dexie
    const openSpy = vi.spyOn(CampusLocalDB.prototype, "open");
    requestedUrls.length = 0;
    auth.user = {
      id: 9,
      username: "admin1",
      role: "admin",
      display_name: "Admin 1",
      department: "",
      grade: "",
    };
    auth.ready = true;

    await router.push("/account/privacy");
    expect(router.currentRoute.value.path).toBe("/admin/overview");

    await router.push("/settings/term");
    await router.isReady();
    const adminWrap = mount(SettingsLayout, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    expect(router.currentRoute.value.path).toBe("/settings/profile");
    expect(adminWrap.findAll("a.settings-nav__item")).toHaveLength(5);

    await router.push("/settings/security?section=privacy");
    await flushPromises();
    expect(adminWrap.find("#privacy").exists()).toBe(false);
    expect(requestedUrls.some((u) => u.includes("/privacy/"))).toBe(false);
    expect(openSpy).not.toHaveBeenCalled();
    adminWrap.unmount();
  });

  it("enforces BYOK key hygiene: password input attrs, whitespace block, omit blank api_key when has_key=true, memory wipe & confirmation on leave", async () => {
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
    setNavigatorOnline(true);

    const putBodies: Array<Record<string, unknown>> = [];
    const testBodies: Array<Record<string, unknown>> = [];
    let serverHasKey = true;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/settings/llm") && (!init?.method || init.method === "GET")) {
        return new Response(
          JSON.stringify({
            mode: "byok",
            provider_preset: "deepseek",
            base_url: "https://api.deepseek.com/v1",
            model_name: "deepseek-chat",
            api_key_mask: "sk-****abcd",
            key_version: 1,
            has_key: serverHasKey,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/settings/llm") && init?.method === "PUT") {
        const body = JSON.parse(String(init.body || "{}")) as Record<string, unknown>;
        putBodies.push(body);
        serverHasKey = body.mode === "byok";
        return new Response(
          JSON.stringify({
            mode: body.mode,
            provider_preset: body.provider_preset ?? "deepseek",
            base_url: body.base_url ?? "",
            model_name: body.model_name ?? "",
            api_key_mask: body.mode === "byok" ? "sk-****efgh" : "",
            key_version: 1,
            has_key: serverHasKey,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/settings/llm/test") && init?.method === "POST") {
        const body = JSON.parse(String(init.body || "{}")) as Record<string, unknown>;
        testBodies.push(body);
        return new Response(JSON.stringify({ ok: true, model: "deepseek-chat" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 200 });
    }) as never;

    const wrap = mount(SettingsAiTab, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();

    const keyInput = wrap.find('input[type="password"]');
    expect(keyInput.exists()).toBe(true);
    expect(keyInput.attributes("autocomplete")).toBe("new-password");
    expect(keyInput.attributes("spellcheck")).toBe("false");
    expect((keyInput.element as HTMLInputElement).value).toBe("");

    // 1. Blank input when has_key=true MUST completely omit `api_key` in test and PUT
    const testBtn = wrap.findAll("button").find((b) => b.text().includes("测试连接"))!;
    await testBtn.trigger("click");
    await flushPromises();
    expect(testBodies).toHaveLength(1);
    expect("api_key" in testBodies[0]).toBe(false);

    const saveBtn = wrap.findAll("button").find((b) => b.text().includes("保存模型配置"))!;
    await saveBtn.trigger("click");
    await flushPromises();
    expect(putBodies).toHaveLength(1);
    expect("api_key" in putBodies[0]).toBe(false);

    // 2. Whitespace-only input blocked before request
    await keyInput.setValue("   ");
    await saveBtn.trigger("click");
    await flushPromises();
    expect(putBodies).toHaveLength(1);

    // 3. New valid key sent on PUT, wiped from memory & never leaked to storage
    await keyInput.setValue("sk-secret-synthetic-9999");
    await saveBtn.trigger("click");
    await flushPromises();
    expect(putBodies).toHaveLength(2);
    expect(putBodies[1].api_key).toBe("sk-secret-synthetic-9999");
    expect((keyInput.element as HTMLInputElement).value).toBe("");
    expect(JSON.stringify(localStorage)).not.toContain("sk-secret-synthetic");
    expect(JSON.stringify(sessionStorage)).not.toContain("sk-secret-synthetic");

    // 4. Switching from saved BYOK to mock requires confirmation
    const confirmSpy = vi.spyOn(ElMessageBox, "confirm").mockResolvedValue("confirm" as never);
    const mockModeBtn = wrap.findAll("button.theme-card").find((b) => b.text().includes("内置演示模型"))!;
    await mockModeBtn.trigger("click");
    await saveBtn.trigger("click");
    await flushPromises();
    expect(confirmSpy).toHaveBeenCalledTimes(1);
    expect(putBodies).toHaveLength(3);
    expect(putBodies[2].mode).toBe("mock");

    wrap.unmount();
  });

  it("clears only readonly caches and invalidates BM25 on SyncTab while preserving outbox/study data, and caches student profile snapshot", async () => {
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
    const db = (await openUserDb(1))!;
    const gen = bumpAuthSessionGen();

    await createTaskLocal(db, { title: "保留未同步任务", scheduled_date: "2026-11-29" });
    await saveSnapshot(db, "settings:profile", {
      username: "stu1",
      display_name: "OfflineCachedName",
      department: "CS",
      grade: "2023",
      role: "student",
      school_id: 3442,
      school_name: "重庆文理学院",
      major: "计算机",
      graduation_year: 2027,
      school_verified_type: "self_selected",
      target_track: "kaoyan",
    });
    const readerBody = "这是只读检索缓存测试关键词全文内容";
    await cacheReaderDocument(db, {
      id: 101,
      title: "离线缓存测试文档",
      category: "guide",
      scope: "campus",
      is_demo: false,
      applies: true,
      applies_reason: "",
      version: {
        id: 1,
        document_id: 101,
        version_no: 1,
        status: "published",
        publisher: "教务处",
        source_url: "",
        file_name: "doc.md",
        file_type: "text/markdown",
        published_at: "2026-11-29T00:00:00Z",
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
        created_at: "2026-11-29T00:00:00Z",
      },
      versions: [],
      previous_version_no: null,
      version_changes: [],
      sections: [
        {
          id: "s1",
          heading: "章节",
          paragraphs: [
            {
              id: 0,
              page: 1,
              locator_text: "p.1",
              text: readerBody,
              cited: 0,
              hit: false,
            },
          ],
        },
      ],
      paragraph_count: 1,
      notice: "",
    });
    // Populate BM25 module cache first
    const hitsBefore = await searchOfflineBm25(db, "测试关键词");
    expect(hitsBefore.length).toBe(1);

    vi.spyOn(ElMessageBox, "confirm").mockResolvedValue("confirm" as never);
    const syncWrap = mount(SettingsSyncTab, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    expect(syncWrap.text()).toContain(`${readerBody.length} 字符`);
    const clearBtn = syncWrap.findAll("button").find((b) => b.text().includes("清理只读缓存"))!;
    await clearBtn.trigger("click");
    await vi.waitFor(() => {
      expect(syncWrap.text()).toContain("0 字符");
    });

    expect(await db.cached_documents.count()).toBe(0);
    expect(await db.cached_search_chunks.count()).toBe(0);
    expect(await db.cached_snapshots.count()).toBe(0);
    // BM25 module cache invalidated -> 0 hits!
    expect(await searchOfflineBm25(db, "测试关键词")).toHaveLength(0);
    // Business tables and outbox are intact!
    expect(await db.study_tasks.count()).toBe(1);
    expect(await db.sync_outbox.count()).toBe(1);
    syncWrap.unmount();

    // Student online GET /settings/profile caches settings:profile snapshot; offline renders readonly from snapshot
    setNavigatorOnline(true);
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/settings/profile")) {
        return new Response(
          JSON.stringify({
            username: "stu1",
            display_name: "OnlineSyncedProfile",
            department: "CS",
            grade: "2023",
            role: "student",
            school_id: 3442,
            school_name: "重庆文理学院",
            major: "软件工程",
            graduation_year: 2027,
            school_verified_type: "self_selected",
            target_track: "kaoyan",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ items: [] }), { status: 200 });
    }) as never;

    const profOnlineWrap = mount(SettingsProfileTab, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    const snapAfterOnline = await db.cached_snapshots.get("settings:profile");
    expect((snapAfterOnline?.data as { display_name?: string })?.display_name).toBe(
      "OnlineSyncedProfile",
    );
    profOnlineWrap.unmount();

    // Now go offline -> renders cached readonly snapshot
    setNavigatorOnline(false);
    const profOfflineWrap = mount(SettingsProfileTab, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    expect(profOfflineWrap.text()).toContain("离线模式");
    const inputs = profOfflineWrap.findAll("input");
    expect(inputs.some((i) => (i.element as HTMLInputElement).value === "OnlineSyncedProfile")).toBe(true);
    profOfflineWrap.unmount();
    expect(gen).toBeGreaterThan(0);
  });

  it("renders admin compact profile, requires confirmation to revoke current session, and handles SettingsAiTab same-user relogin", async () => {
    freshTestPinia();
    trackTestUserId(1);
    trackTestUserId(9);
    const auth = useAuth();
    setNavigatorOnline(true);

    const profilePatches: Array<Record<string, unknown>> = [];
    const llmPutBodies: Array<Record<string, unknown>> = [];
    const fetchedUrls: string[] = [];
    let llmGetCount = 0;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      fetchedUrls.push(url);
      if (url.endsWith("/api/v1/settings/profile") && (!init?.method || init.method === "GET")) {
        return new Response(
          JSON.stringify({
            username: "admin1",
            display_name: "Admin Display",
            department: "教务处",
            grade: "",
            role: "admin",
            school_id: 3442,
            school_name: "重庆文理学院",
            major: "",
            graduation_year: null,
            school_verified_type: "official",
            target_track: "",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/settings/profile") && init?.method === "PATCH") {
        const body = JSON.parse(String(init.body || "{}")) as Record<string, unknown>;
        profilePatches.push(body);
        return new Response(
          JSON.stringify({
            username: "admin1",
            display_name: body.display_name,
            department: body.department,
            grade: "",
            role: "admin",
            school_id: 3442,
            school_name: "重庆文理学院",
            major: "",
            graduation_year: null,
            school_verified_type: "official",
            target_track: "",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/auth/login") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            user: {
              id: 1,
              username: "stu1",
              role: "student",
              display_name: "Stu 1",
              department: "CS",
              grade: "2023",
            },
            csrf_token: "csrf-relogin",
            demo_mode: false,
            model_provider: "mock",
            app_name: "app",
            school: "cqu",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/settings/llm") && (!init?.method || init.method === "GET")) {
        llmGetCount += 1;
        return new Response(
          JSON.stringify({
            mode: "byok",
            provider_preset: "deepseek",
            base_url: "https://api.deepseek.com/v1",
            model_name: "deepseek-chat",
            api_key_mask: "sk-****1111",
            key_version: 1,
            has_key: true,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/settings/llm") && init?.method === "PUT") {
        const body = JSON.parse(String(init.body || "{}")) as Record<string, unknown>;
        llmPutBodies.push(body);
        return new Response(
          JSON.stringify({
            mode: body.mode,
            provider_preset: body.provider_preset ?? "deepseek",
            base_url: body.base_url ?? "",
            model_name: body.model_name ?? "",
            api_key_mask: "sk-****2222",
            key_version: 2,
            has_key: true,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 200 });
    }) as never;

    // 1. Admin compact profile hides student fields & patches only display_name/department
    auth.user = {
      id: 9,
      username: "admin1",
      role: "admin",
      display_name: "Admin Display",
      department: "教务处",
      grade: "",
    };
    auth.ready = true;
    const adminProfWrap = mount(SettingsProfileTab, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    expect(adminProfWrap.text()).not.toContain("毕业年份");
    expect(adminProfWrap.text()).not.toContain("目标成长赛道");
    expect(adminProfWrap.text()).not.toContain("搜索学校");
    await adminProfWrap.find("form").trigger("submit.prevent");
    await flushPromises();
    expect(profilePatches).toEqual([{ display_name: "Admin Display", department: "教务处" }]);
    expect(fetchedUrls.some((u) => u.includes("/api/v1/schools"))).toBe(false);
    adminProfWrap.unmount();

    // 2. SettingsAiTab same-user re-login clears typed key, reloads LLM, and still allows saving under new sessionGen
    auth.user = {
      id: 1,
      username: "stu1",
      role: "student",
      display_name: "Stu 1",
      department: "CS",
      grade: "2023",
    };
    auth.sessionGen = bumpAuthSessionGen();
    const aiWrap = mount(SettingsAiTab, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    const keyInput = aiWrap.find('input[type="password"]');
    await keyInput.setValue("sk-old-unsaved");
    expect(llmGetCount).toBe(1);

    await auth.login("stu1", "pw2");
    await flushPromises();
    // Same user ID (1 -> 1) with new sessionGen wiped ephemeral key & reloaded LLM settings
    expect((keyInput.element as HTMLInputElement).value).toBe("");
    expect(llmGetCount).toBe(2);

    // Submitting PUT under the new sessionGen succeeds cleanly (not stuck stale!)
    await keyInput.setValue("sk-new-after-relogin");
    const saveBtn = aiWrap.findAll("button").find((b) => b.text().includes("保存模型配置"))!;
    await saveBtn.trigger("click");
    await flushPromises();
    expect(llmPutBodies).toHaveLength(1);
    expect(llmPutBodies[0].api_key).toBe("sk-new-after-relogin");
    aiWrap.unmount();
  });

  it("aborts confirm-gated AI/session actions on cross-account switch and rejects invalid Term/Study inputs", async () => {
    freshTestPinia();
    trackTestUserId(1);
    trackTestUserId(2);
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
    auth.sessionGen = bumpAuthSessionGen();
    setNavigatorOnline(true);

    let llmPutCalls = 0;
    let llmDeleteCalls = 0;
    let sessionDeleteCalls = 0;
    let prefPatchCalls = 0;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/api/v1/settings/llm") && method === "GET") {
        return new Response(
          JSON.stringify({
            mode: "byok",
            provider_preset: "deepseek",
            base_url: "https://api.deepseek.com/v1",
            model_name: "deepseek-chat",
            api_key_mask: "sk-****1111",
            key_version: 1,
            has_key: true,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/settings/llm") && method === "PUT") {
        llmPutCalls += 1;
        return new Response("{}", { status: 200 });
      }
      if (url.endsWith("/api/v1/settings/llm") && method === "DELETE") {
        llmDeleteCalls += 1;
        return new Response("{}", { status: 204 });
      }
      if (url.endsWith("/api/v1/auth/sessions") && method === "GET") {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: 77,
                user_agent: "Vitest Browser",
                ip_hint: "127.0.0.1",
                created_at: "2026-11-29T10:00:00Z",
                expires_at: "2026-12-06T10:00:00Z",
                is_current: true,
              },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/auth/sessions/") && method === "DELETE") {
        sessionDeleteCalls += 1;
        return new Response("{}", { status: 204 });
      }
      if (url.endsWith("/api/v1/settings/preferences") && method === "PATCH") {
        prefPatchCalls += 1;
        const body = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
        return new Response(
          JSON.stringify({
            weekly_focus_target_minutes: 150,
            pomodoro_minutes: 25,
            short_break_minutes: 5,
            long_break_minutes: 15,
            auto_start_break: false,
            sound_enabled: true,
            default_task_minutes: 30,
            conflict_alert_enabled: true,
            notify_before_class_minutes: 15,
            notify_ddl_enabled: true,
            theme_mode: "system",
            ui_density: "comfortable",
            current_term: "",
            term_start_monday: null,
            gpa_scale: "4.0",
            custom_period_times_json: [],
            default_rag_scope: "campus",
            web_search_policy: "auto",
            ...body,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 200 });
    }) as never;

    // 1. Cross-account confirm race in SettingsAiTab (saveLlm BYOK->mock & resetToDefaultMock)
    let resolveConfirm!: (value: string) => void;
    vi.spyOn(ElMessageBox, "confirm").mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveConfirm = resolve as (value: string) => void;
        }) as never,
    );

    const aiWrap = mount(SettingsAiTab, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    const keyInput = aiWrap.find('input[type="password"]');
    await keyInput.setValue("sk-pending-secret");
    const mockModeBtn = aiWrap.findAll("button.theme-card").find((b) => b.text().includes("内置演示模型"))!;
    await mockModeBtn.trigger("click");
    const saveAiBtn = aiWrap.findAll("button").find((b) => b.text().includes("保存模型配置"))!;
    await saveAiBtn.trigger("click");

    // Switch account while confirm dialog is open
    auth.user = {
      id: 2,
      username: "stu2",
      role: "student",
      display_name: "Stu 2",
      department: "EE",
      grade: "2024",
    };
    auth.sessionGen = bumpAuthSessionGen();
    resolveConfirm("confirm");
    await flushPromises();
    expect(llmPutCalls).toBe(0);
    const byokModeBtn = aiWrap.findAll("button.theme-card").find((b) => b.text().includes("BYOK"))!;
    await byokModeBtn.trigger("click");
    expect((aiWrap.find('input[type="password"]').element as HTMLInputElement).value).toBe("");

    // Repeat for resetToDefaultMock while dialog is pending
    const resetBtn = aiWrap.findAll("button").find((b) => b.text().includes("重置为默认模型"))!;
    await resetBtn.trigger("click");
    auth.user = {
      id: 1,
      username: "stu1",
      role: "student",
      display_name: "Stu 1",
      department: "CS",
      grade: "2023",
    };
    auth.sessionGen = bumpAuthSessionGen();
    resolveConfirm("confirm");
    await flushPromises();
    expect(llmDeleteCalls).toBe(0);
    aiWrap.unmount();

    // 2. Cross-account confirm race in SettingsSecurityTab current-session revoke
    const secWrap = mount(SettingsSecurityTab, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    const revokeCurBtn = secWrap.findAll("button").find((b) => b.text().includes("退出当前"))!;
    await revokeCurBtn.trigger("click");
    auth.user = {
      id: 2,
      username: "stu2",
      role: "student",
      display_name: "Stu 2",
      department: "EE",
      grade: "2024",
    };
    auth.sessionGen = bumpAuthSessionGen();
    resolveConfirm("confirm");
    await flushPromises();
    expect(sessionDeleteCalls).toBe(0);
    expect(auth.user?.id).toBe(2);
    secWrap.unmount();

    // 3. SettingsTermTab rejects duplicate section_no before submitting
    await openUserDb(auth.user!.id);
    const termWrap = mount(SettingsTermTab, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    const addPeriodBtn = termWrap.findAll("button").find((b) => b.text().includes("添加节次"))!;
    await addPeriodBtn.trigger("click");
    await addPeriodBtn.trigger("click");
    const secInputs = termWrap.findAll('input[aria-label="节次"]');
    expect(secInputs).toHaveLength(2);
    await secInputs[1].setValue("1");
    await termWrap.find("form").trigger("submit.prevent");
    await flushPromises();
    expect(prefPatchCalls).toBe(0);
    termWrap.unmount();

    // 4. SettingsStudyTab validates pomodoro/short/long/defaultTask (1..1440) and notifyBeforeClass (0..120) strictly
    const studyWrap = mount(SettingsStudyTab, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    const numInputs = studyWrap.findAll('input[type="number"]');
    // Order: [0]=weeklyTarget, [1]=pomodoro, [2]=defaultTask, [3]=shortBreak, [4]=longBreak, [5]=notifyBeforeClass
    expect(numInputs).toHaveLength(6);

    await numInputs[1].setValue("0");
    await studyWrap.find("form").trigger("submit.prevent");
    await flushPromises();
    expect(prefPatchCalls).toBe(0);

    await numInputs[1].setValue("25");
    await numInputs[3].setValue("1441");
    await studyWrap.find("form").trigger("submit.prevent");
    await flushPromises();
    expect(prefPatchCalls).toBe(0);

    await numInputs[3].setValue("5");
    await numInputs[5].setValue("121");
    await studyWrap.find("form").trigger("submit.prevent");
    await flushPromises();
    expect(prefPatchCalls).toBe(0);

    await numInputs[5].setValue("15");
    await numInputs[2].setValue("12.5");
    await studyWrap.find("form").trigger("submit.prevent");
    await flushPromises();
    expect(prefPatchCalls).toBe(0);

    await numInputs[2].setValue("30");
    await studyWrap.find("form").trigger("submit.prevent");
    await flushPromises();
    expect(prefPatchCalls).toBe(1);
    studyWrap.unmount();
  });
});
