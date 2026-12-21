import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import ElementPlus, { ElMessageBox } from "element-plus";
import { router } from "../../../router";
import { useAuth } from "../../../stores/auth";
import { bumpAuthSessionGen } from "../../../offline/network";
import { openUserDb } from "../../../offline/db";
import { cacheReaderDocument, searchOfflineBm25 } from "../../../offline/bm25";
import { createTaskLocal, saveSnapshot } from "../../../offline/repository";
import SettingsLayout from "../SettingsLayout.vue";
import SettingsAiTab from "../SettingsAiTab.vue";
import SettingsStudyTab from "../SettingsStudyTab.vue";
import SettingsSyncTab from "../SettingsSyncTab.vue";
import SettingsTermTab from "../SettingsTermTab.vue";
import SettingsAcademicTab from "../SettingsAcademicTab.vue";
import SettingsAboutTab from "../SettingsAboutTab.vue";
import { usePreferences } from "../../../stores/preferences";
import {
  cleanupOfflineTestEnv,
  freshTestPinia,
  setNavigatorOnline,
  trackTestUserId,
} from "../../../offline/__tests__/testHelpers";

describe("Unified Settings Center (single-owner), privacy tab, profileGen & BYOK security", () => {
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
    auth.user = { id: 1, username: "local-owner", role: "student", display_name: "Owner", department: "", grade: "" };
    auth.ready = true;
    const db = (await openUserDb(1))!;
    setNavigatorOnline(false);
    const wrapper = mount(SettingsTermTab, { global: { plugins: [router, ElementPlus] } });
    try {
      const input = wrapper.find("input[list]");
      expect(input.exists()).toBe(true);
      const options = wrapper
        .findAll(`datalist[id="${input.attributes("list")}"] option`)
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
    } finally {
      wrapper.unmount();
    }
  });

  it("omits identity fields, submits only optional applicability filters, and bumps profileGen when grade changes", async () => {
    freshTestPinia();
    const auth = useAuth();
    auth.user = {
      id: 1,
      username: "local-owner",
      role: "student",
      display_name: "同学",
      department: "人工智能学院",
      grade: "2023级",
    };
    auth.profile = {
      display_name: "同学",
      department: "人工智能学院",
      grade: "2023级",
      major: "软件工程",
      graduation_year: 2027,
      school_id: 3442,
      school_name: "重庆文理学院",
    };
    auth.ready = true;
    setNavigatorOnline(true);

    const patches: Array<Record<string, unknown>> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/profile") && init?.method === "PATCH") {
        const body = JSON.parse(String(init.body || "{}")) as Record<string, unknown>;
        patches.push(body);
        return new Response(
          JSON.stringify({
            username: "local-owner",
            display_name: "同学",
            department: body.department,
            grade: body.grade,
            major: "软件工程",
            graduation_year: 2027,
            school_id: 3442,
            school_name: "重庆文理学院",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          username: "local-owner",
          display_name: "同学",
          department: "人工智能学院",
          grade: "2023级",
          major: "软件工程",
          graduation_year: 2027,
          school_id: 3442,
          school_name: "重庆文理学院",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }) as typeof fetch;

    const initialProfileGen = auth.profileGen;
    const wrapper = mount(SettingsAcademicTab, { global: { plugins: [router, ElementPlus] } });
    try {
      await flushPromises();
      expect(wrapper.findAll("input")).toHaveLength(2);
      expect(wrapper.text()).not.toContain("显示名称");
      expect(wrapper.text()).not.toContain("学籍档案");
      const gradeField = wrapper.findAll("label").find((item) => item.text().includes("年级"))!;
      await gradeField.find("input").setValue("2024级");
      await wrapper.find("form").trigger("submit.prevent");
      await flushPromises();

      expect(patches).toEqual([{ department: "人工智能学院", grade: "2024级" }]);
      expect("school_id" in patches[0]).toBe(false);
      expect("target_track" in patches[0]).toBe(false);
      expect(auth.user?.grade).toBe("2024级");
      expect(auth.profileGen).toBe(initialProfileGen + 1);
    } finally {
      wrapper.unmount();
    }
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
    auth.user = { id: 1, username: "local-owner", role: "student", display_name: "Owner", department: "", grade: "" };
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
        return new Promise<Response>((resolve) => {
          resolveTest = resolve;
        });
      }
      if (url.startsWith("http://127.0.0.1")) {
        localUrls.push(url);
        return Promise.resolve(new Response(JSON.stringify({ data: [{ id: "clicked-model" }] })));
      }
      return Promise.resolve(
        new Response(
          JSON.stringify({
            mode: "local_gateway",
            provider_preset: "magpie",
            base_url: "http://127.0.0.1:3425/v1",
            model_name: "clicked-model",
            has_key: false,
            api_key_mask: "",
            key_version: 1,
          }),
        ),
      );
    }) as typeof fetch;
    const wrapper = mount(SettingsAiTab, { global: { plugins: [router, ElementPlus] } });
    try {
      await flushPromises();
      await wrapper.findAll("button").find((button) => button.text() === "测试连接")!.trigger("click");
      expect(payloads).toEqual([
        { mode: "local_gateway", base_url: "http://127.0.0.1:3425/v1", model_name: "clicked-model" },
      ]);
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
    } finally {
      wrapper.unmount();
    }
  });

  it("shows all 11 groups with privacy (no security/password/sessions) and redirects /account/privacy -> /settings/privacy", async () => {
    freshTestPinia();
    trackTestUserId(1);
    const auth = useAuth();
    setNavigatorOnline(true);

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/settings/profile")) {
        return new Response(
          JSON.stringify({
            username: "local-owner",
            display_name: "本地所有者",
            department: "CS",
            grade: "2023级",
            school_id: 3442,
            school_name: "重庆文理学院",
            major: "软件工程",
            graduation_year: 2027,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 200 });
    }) as never;

    auth.user = {
      id: 1,
      username: "local-owner",
      role: "student",
      display_name: "本地所有者",
      department: "CS",
      grade: "2023级",
    };
    auth.ready = true;

    await router.push("/settings?tab=ai&extra=1");
    expect(router.currentRoute.value.path).toBe("/settings/ai");
    expect(router.currentRoute.value.query.extra).toBe("1");
    expect(router.currentRoute.value.query.tab).toBeUndefined();

    await router.push("/settings?tab=nonexistent");
    expect(router.currentRoute.value.path).toBe("/settings/general");

    await router.push("/account/privacy");
    expect(router.currentRoute.value.path).toBe("/settings/privacy");

    expect(router.resolve("/account/password").name).toBe("not-found");

    await router.push("/settings/profile");
    expect(router.currentRoute.value.path).toBe("/settings/academic");
    const layoutWrap = mount(SettingsLayout, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    const tabLinks = layoutWrap.findAll("a.settings-nav__item");
    expect(tabLinks).toHaveLength(11);
    expect(tabLinks.map((a) => a.text().trim())).toEqual([
      "通用", "学期与课表", "适用条件", "校园地图", "外观与交互", "学习与专注",
      "知识库", "AI 模型", "数据与隐私", "离线与同步", "关于",
    ]);
    await layoutWrap.find("input[type=search]").setValue("隐私");
    expect(layoutWrap.findAll("a.settings-nav__item")).toHaveLength(1);
    await layoutWrap.find("input[type=search]").setValue("");

    await router.push("/settings/privacy");
    await flushPromises();
    expect(layoutWrap.text()).toContain("按范围清理数据");
    expect(layoutWrap.find('input[type="password"]').exists()).toBe(false);
    await router.push("/settings/general");
    await flushPromises();
    await layoutWrap.get('a[href="/timetable?import=schedule"]').trigger("click");
    await flushPromises();
    await vi.waitFor(() => expect(router.currentRoute.value.fullPath).toBe("/timetable?import=schedule"));
    layoutWrap.unmount();
  });

  it("enforces BYOK key hygiene: password input attrs, whitespace block, omit blank api_key when has_key=true, memory wipe & confirmation on leave", async () => {
    freshTestPinia();
    trackTestUserId(1);
    const auth = useAuth();
    auth.user = {
      id: 1,
      username: "local-owner",
      role: "student",
      display_name: "Owner",
      department: "CS",
      grade: "2023级",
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

    // Switching providers may never send a saved or newly typed key to another URL.
    await keyInput.setValue("synthetic-secret");
    await wrap.find('input[type=url]').setValue("https://different.example/v1");
    expect((keyInput.element as HTMLInputElement).value).toBe("");
    await testBtn.trigger("click");
    await saveBtn.trigger("click");
    expect(testBodies).toHaveLength(1);
    expect(putBodies).toHaveLength(2);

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

  it("clears only readonly caches and invalidates BM25 on SyncTab while preserving outbox/study data, and caches profile snapshot", async () => {
    freshTestPinia();
    trackTestUserId(1);
    const auth = useAuth();
    auth.user = {
      id: 1,
      username: "local-owner",
      role: "student",
      display_name: "Owner 1",
      department: "CS",
      grade: "2023级",
    };
    auth.ready = true;
    const db = (await openUserDb(1))!;
    const gen = bumpAuthSessionGen();

    await createTaskLocal(db, { title: "保留未同步任务", scheduled_date: "2026-11-29" });
    await saveSnapshot(db, "settings:profile", {
      username: "local-owner",
      display_name: "OfflineCachedName",
      department: "CS",
      grade: "2023级",
      school_id: 3442,
      school_name: "重庆文理学院",
      major: "计算机",
      graduation_year: 2027,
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
    expect(await searchOfflineBm25(db, "测试关键词")).toHaveLength(0);
    expect(await db.study_tasks.count()).toBe(1);
    expect(await db.sync_outbox.count()).toBe(1);
    syncWrap.unmount();

    // Online GET /settings/profile caches settings:profile snapshot; offline renders readonly from snapshot
    setNavigatorOnline(true);
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/settings/profile")) {
        return new Response(
          JSON.stringify({
            username: "local-owner",
            display_name: "OnlineSyncedProfile",
            department: "CS",
            grade: "2023级",
            school_id: 3442,
            school_name: "重庆文理学院",
            major: "软件工程",
            graduation_year: 2027,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ items: [] }), { status: 200 });
    }) as never;

    const profOnlineWrap = mount(SettingsAcademicTab, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    const snapAfterOnline = await db.cached_snapshots.get("settings:profile");
    expect(snapAfterOnline?.data).toEqual({ department: "CS", grade: "2023级" });
    profOnlineWrap.unmount();

    setNavigatorOnline(false);
    const profOfflineWrap = mount(SettingsAcademicTab, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    expect(profOfflineWrap.text()).toContain("离线模式");
    const inputs = profOfflineWrap.findAll("input");
    expect(inputs.map(i => (i.element as HTMLInputElement).value)).toEqual(["CS", "2023级"]);
    expect(inputs.every(i => (i.element as HTMLInputElement).disabled)).toBe(true);
    profOfflineWrap.unmount();
    expect(gen).toBeGreaterThan(0);
  });

  it("handles SettingsAiTab generation switch, aborts confirm-gated AI actions on session switch, and validates Term/Study inputs", async () => {
    freshTestPinia();
    trackTestUserId(1);
    trackTestUserId(2);
    const auth = useAuth();
    auth.user = {
      id: 1,
      username: "local-owner",
      role: "student",
      display_name: "Owner 1",
      department: "CS",
      grade: "2023级",
    };
    auth.ready = true;
    auth.sessionGen = bumpAuthSessionGen();
    setNavigatorOnline(true);

    let llmGetCount = 0;
    let llmPutCalls = 0;
    let llmDeleteCalls = 0;
    let prefPatchCalls = 0;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/api/v1/settings/llm") && method === "GET") {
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
      if (url.endsWith("/api/v1/settings/llm") && method === "PUT") {
        llmPutCalls += 1;
        return new Response(
          JSON.stringify({
            mode: "byok",
            provider_preset: "deepseek",
            base_url: "https://api.deepseek.com/v1",
            model_name: "deepseek-chat",
            api_key_mask: "sk-****2222",
            key_version: 2,
            has_key: true,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/settings/llm") && method === "DELETE") {
        llmDeleteCalls += 1;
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
            web_search_policy: "ask",
            answer_style: "concise",
            ...body,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 200 });
    }) as never;

    // 1. SessionGen bump clears unsaved key & reloads LLM config
    const aiWrap = mount(SettingsAiTab, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    const keyInput = aiWrap.find('input[type="password"]');
    await keyInput.setValue("sk-old-unsaved");
    expect(llmGetCount).toBe(1);

    auth.sessionGen = bumpAuthSessionGen();
    await flushPromises();
    expect((keyInput.element as HTMLInputElement).value).toBe("");
    expect(llmGetCount).toBe(2);

    // 2. Cross-session confirm race aborts saveLlm & resetToDefaultMock
    let resolveConfirm!: (value: string) => void;
    vi.spyOn(ElMessageBox, "confirm").mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveConfirm = resolve as (value: string) => void;
        }) as never,
    );

    await keyInput.setValue("sk-pending-secret");
    const mockModeBtn = aiWrap.findAll("button.theme-card").find((b) => b.text().includes("内置演示模型"))!;
    await mockModeBtn.trigger("click");
    const saveAiBtn = aiWrap.findAll("button").find((b) => b.text().includes("保存模型配置"))!;
    await saveAiBtn.trigger("click");

    auth.sessionGen = bumpAuthSessionGen();
    resolveConfirm("confirm");
    await flushPromises();
    expect(llmPutCalls).toBe(0);

    const resetBtn = aiWrap.findAll("button").find((b) => b.text().includes("重置为默认模型"))!;
    await resetBtn.trigger("click");
    auth.sessionGen = bumpAuthSessionGen();
    resolveConfirm("confirm");
    await flushPromises();
    expect(llmDeleteCalls).toBe(0);
    aiWrap.unmount();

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
