import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import ElementPlus, { ElMessageBox } from "element-plus";
import { router } from "../../../router";
import { useAuth } from "../../../stores/auth";
import { useFocus } from "../../../stores/focus";
import { setTheme } from "../../../stores/theme";
import App from "../../../App.vue";
import AppShell from "../../../components/AppShell.vue";
import CommandPalette from "../../../components/CommandPalette.vue";
import EmptyState from "../../../components/EmptyState.vue";
import OnboardingWizard from "../../../components/OnboardingWizard.vue";
import EvalReportPanel from "../EvalReportPanel.vue";
import LibraryGovernPage from "../LibraryGovernPage.vue";
import LibraryQualityPage from "../LibraryQualityPage.vue";
import type { EvalReportDocument } from "../../../api/evalReport";
import {
  cleanupOfflineTestEnv,
  freshTestPinia,
  setNavigatorOnline,
  trackTestUserId,
} from "../../../offline/__tests__/testHelpers";

function seedOwner(options: { isDemo?: boolean; demoReset?: boolean } = {}) {
  freshTestPinia();
  trackTestUserId(7);
  const auth = useAuth();
  auth.ready = true;
  auth.workspaceId = options.isDemo ? "ws-demo-1" : "ws-personal-1";
  auth.generation = 1;
  auth.ownerId = 7;
  auth.isDemo = Boolean(options.isDemo);
  auth.demoMode = auth.isDemo;
  auth.capabilities = {
    study: true,
    govern: true,
    sync: true,
    demo_reset: Boolean(options.demoReset ?? options.isDemo),
    desktop_gateway: false,
  };
  auth.profile = {
    display_name: "林同学",
    department: "人工智能学院",
    grade: "2023级",
    major: "软件工程",
    graduation_year: 2027,
    school_id: 3442,
    school_name: "重庆文理学院",
  };
  auth.user = {
    id: 7,
    username: "local-owner",
    role: "student",
    display_name: "林同学",
    department: "人工智能学院",
    grade: "2023级",
    major: "软件工程",
    graduation_year: 2027,
    school_id: 3442,
    school_name: "重庆文理学院",
  };
  return auth;
}

const SAMPLE_EVAL_REPORT: EvalReportDocument = {
  schema_version: "a2-v1",
  generated_at: "2026-12-15T20:00:00Z",
  corpus_sha256: "abc123def4567890",
  split_date: "2026-12-15",
  profile: {
    school_name: "重庆文理学院",
    department: "人工智能学院",
    grade: "2023级",
  },
  candidates: [
    {
      name: "sparse",
      metrics: {
        hit_at_1: 0.611,
        mrr: 0.702,
        recall_at_5: 0.833,
        wrong_version: 2,
        negative_false_answer_rate: 0.167,
        positive_false_refusal_rate: 0.067,
        total_items: 36,
      },
      items: [
        {
          id: "Q01",
          question: "每学期原则上最多修多少学分？",
          group: "conflict_grade",
          expected_version: "v1-2023",
          retrieved_version: "v2-2024",
          rank: 1,
          hit: false,
          status: "wrong_version",
          failure_reason: "版本错配：命中 2024 级 32 学分条款",
        },
      ],
    },
    {
      name: "hash256",
      metrics: {
        hit_at_1: 0.444,
        mrr: 0.551,
        recall_at_5: 0.722,
        wrong_version: 4,
        negative_false_answer_rate: 0.333,
        positive_false_refusal_rate: 0.1,
        total_items: 36,
      },
      items: [],
    },
    {
      name: "rrf",
      metrics: {
        hit_at_1: 0.806,
        mrr: 0.874,
        recall_at_5: 0.944,
        wrong_version: 0,
        negative_false_answer_rate: 0.0,
        positive_false_refusal_rate: 0.033,
        total_items: 36,
      },
      items: [
        {
          id: "Q01",
          question: "每学期原则上最多修多少学分？",
          group: "conflict_grade",
          expected_version: "v1-2023",
          retrieved_version: "v1-2023",
          rank: 1,
          hit: true,
          status: "hit",
          failure_reason: null,
        },
        {
          id: "Q31",
          question: "校园无人机航拍审批流程是什么？",
          group: "negative",
          expected_version: null,
          retrieved_version: null,
          rank: null,
          hit: false,
          status: "false_refusal",
          failure_reason: "阈值偏高导致正例误拒",
        },
      ],
    },
  ],
  gate_ablation: {
    summary: "开启适用性门控后负例误答率由 33.3% 降至 0.0%",
    rows: [
      {
        variant: "no_gate",
        label: "关闭门控",
        hit_at_1: 0.75,
        mrr: 0.82,
        wrong_version: 3,
        negative_false_answer_rate: 0.333,
        positive_false_refusal_rate: 0.0,
        note: "未过滤低分负例",
      },
      {
        variant: "with_gate",
        label: "开启门控",
        hit_at_1: 0.806,
        mrr: 0.874,
        wrong_version: 0,
        negative_false_answer_rate: 0.0,
        positive_false_refusal_rate: 0.033,
        note: "独立开发样本标定阈值",
      },
    ],
  },
  generation: {
    mock: {
      mode: "mock",
      provider: "mock",
      model_name: "mock-extractive-v1",
      note: "仅用于检索与门控链路复现",
      token_usage: { prompt_tokens: null, completion_tokens: null, total_tokens: null },
      arms: [
        {
          arm: "enhanced_retrieval",
          label: "增强检索",
          correctness_avg: null,
          citation_support_rate: 0.917,
          total_tokens: null,
        },
      ],
    },
    real: null,
  },
};

describe("Delta R3: A-shell IA, ProfileDrawer, Demo badge/reset, Onboarding & Readonly Eval Report", () => {
  const originalFetch = globalThis.fetch;

  afterEach(async () => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
    setTheme("light");
    localStorage.clear();
    sessionStorage.clear();
    document.body.innerHTML = "";
    await cleanupOfflineTestEnv([7]);
  });

  it("renders A-shell left icon rail, right rail, dark theme toggle, profile editing drawer, and hides demo controls in personal workspace", async () => {
    const auth = seedOwner({ isDemo: false, demoReset: false });
    setNavigatorOnline(true);

    const patchPayloads: Array<Record<string, unknown>> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/settings/profile") && init?.method === "PATCH") {
        const body = JSON.parse(String(init.body || "{}")) as Record<string, unknown>;
        patchPayloads.push(body);
        return new Response(
          JSON.stringify({
            username: "local-owner",
            display_name: body.display_name,
            department: body.department,
            grade: body.grade,
            major: body.major,
            graduation_year: body.graduation_year,
            school_id: 3442,
            school_name: "重庆文理学院",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/today")) {
        return new Response(
          JSON.stringify({
            date: "2026-12-17",
            weekday: "周四",
            tasks: [],
            unplanned: [],
            plans: [],
            deadlines: [],
            focus: null,
            checkin: null,
            summary: {
              start: "2026-12-14",
              end: "2026-12-20",
              days: [],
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
      if (url.includes("/api/v1/library")) {
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ days: [], items: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    await router.push("/today");
    await router.isReady();

    const wrapper = mount(AppShell, {
      attachTo: document.body,
      global: {
        plugins: [router, ElementPlus],
        stubs: { CommandPalette: true, FocusBar: true, NotificationBell: true, NotificationDrawer: true },
      },
    });
    await flushPromises();

    // Left grouped sidebar has 5 primary items + Settings
    const rail = wrapper.find('[data-testid="primary-icon-rail"]');
    expect(rail.exists()).toBe(true);
    expect(rail.text()).toContain("今日");
    expect(rail.text()).toContain("知识库");
    expect(rail.text()).toContain("助手");
    expect(rail.text()).toContain("课表");
    expect(rail.text()).toContain("记录");
    expect(rail.text()).toContain("设置");

    // Personal workspace MUST NOT show demo badge or demo reset button
    expect(wrapper.find('[data-testid="topbar-demo-badge"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="rail-demo-badge"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="demo-reset-btn"]').exists()).toBe(false);

    // Empty library shows upload CTA in TodayPage overview hairline grid (folded from right rail)
    expect(wrapper.find('[data-testid="rail-empty-upload-btn"]').exists()).toBe(true);

    // Theme toggle switches to dark
    expect(document.documentElement.dataset.theme).toBe("light");
    await wrapper.find('[data-testid="theme-toggle-btn"]').trigger("click");
    expect(document.documentElement.dataset.theme).toBe("dark");

    // Clicking right-rail avatar opens ProfileDrawer, school is readonly, grade change bumps profileGen
    const beforeProfileGen = auth.profileGen;
    await wrapper.find('[data-testid="rail-profile-trigger"]').trigger("click");
    await flushPromises();

    const drawer = document.body.querySelector('[data-testid="profile-drawer"]');
    expect(drawer).not.toBeNull();
    const schoolInput = drawer!.querySelector('[data-testid="profile-school-readonly"]') as HTMLInputElement;
    expect(schoolInput.readOnly).toBe(true);
    expect(schoolInput.value).toBe("重庆文理学院");

    const gradeInput = drawer!.querySelector('[data-testid="profile-grade"]') as HTMLInputElement;
    gradeInput.value = "2024级";
    gradeInput.dispatchEvent(new Event("input"));
    const form = drawer!.querySelector("form")!;
    form.dispatchEvent(new Event("submit", { cancelable: true }));
    await flushPromises();

    expect(patchPayloads).toEqual([
      {
        display_name: "林同学",
        department: "人工智能学院",
        grade: "2024级",
        major: "软件工程",
        graduation_year: 2027,
      },
    ]);
    expect("school_id" in patchPayloads[0]).toBe(false);
    expect(auth.user?.grade).toBe("2024级");
    expect(auth.profileGen).toBe(beforeProfileGen + 1);

    wrapper.unmount();
  });

  it("shows demo badge and performs idempotent demo reset (retaining key on 409 WORKSPACE_BUSY) only when is_demo=true", async () => {
    seedOwner({ isDemo: true, demoReset: true });
    setNavigatorOnline(true);
    vi.spyOn(ElMessageBox, "confirm").mockResolvedValue("confirm" as never);

    const resetKeys: string[] = [];
    let resetAttempt = 0;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/system/demo/reset") && init?.method === "POST") {
        resetAttempt += 1;
        const headers = new Headers(init.headers);
        resetKeys.push(headers.get("X-Idempotency-Key") || "");
        const body = JSON.parse(String(init.body || "{}"));
        expect(body).toEqual({ confirm: true });
        if (resetAttempt === 1) {
          return new Response(
            JSON.stringify({ code: "WORKSPACE_BUSY", message: "维护中，请稍后重试" }),
            { status: 409, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(
          JSON.stringify({
            ok: true,
            workspace_id: "ws-demo-1",
            generation: 2,
            is_demo: true,
            replayed: false,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/system/bootstrap")) {
        return new Response(
          JSON.stringify({
            auth_mode: "local",
            workspace_id: "ws-demo-1",
            generation: 2,
            owner_id: 7,
            is_demo: true,
            profile: {
              display_name: "同学",
              department: "人工智能学院",
              grade: "2023级",
              major: "",
              graduation_year: null,
              school_id: 3442,
              school_name: "重庆文理学院",
            },
            capabilities: { study: true, govern: true, sync: true, demo_reset: true, desktop_gateway: false },
            generation_model: { provider: "mock", model: "mock-extractive-v1" },
            embedding_model: { provider: "hash", model: "mock-hash-bigram-v1", dimension: 256 },
            csrf_token: "csrf-v2",
            expires_at: "2026-12-16T04:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ days: [], items: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    await router.push("/today");
    await router.isReady();

    const wrapper = mount(AppShell, {
      global: {
        plugins: [router, ElementPlus],
        stubs: { CommandPalette: true, FocusBar: true, NotificationBell: true, NotificationDrawer: true, RouterView: true },
      },
    });
    await flushPromises();

    expect(wrapper.find('[data-testid="topbar-demo-badge"]').text()).toContain("示例库");
    const resetBtn = wrapper.find('[data-testid="demo-reset-btn"]');
    expect(resetBtn.exists()).toBe(true);

    // Attempt 1 -> 409 WORKSPACE_BUSY (keeps key)
    await resetBtn.trigger("click");
    await flushPromises();
    expect(resetKeys).toHaveLength(1);
    expect(resetKeys[0].length).toBeGreaterThan(0);

    // Attempt 2 -> succeeds reusing exact same idempotency key & advances generation to 2
    await resetBtn.trigger("click");
    await flushPromises();
    expect(resetKeys).toHaveLength(2);
    expect(resetKeys[1]).toBe(resetKeys[0]);
    expect(useAuth().generation).toBe(2);

    wrapper.unmount();
  });

  it("supports skippable 3-step OnboardingWizard (profile -> upload/demo guide -> ask/today)", async () => {
    seedOwner({ isDemo: false });
    setNavigatorOnline(true);

    const patches: unknown[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/settings/profile") && init?.method === "PATCH") {
        const body = JSON.parse(String(init.body || "{}"));
        patches.push(body);
        return new Response(
          JSON.stringify({
            username: "local-owner",
            ...body,
            school_id: 3442,
            school_name: "重庆文理学院",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 200 });
    }) as typeof fetch;

    await router.push("/onboarding");
    await router.isReady();

    const wrapper = mount(OnboardingWizard, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();

    // Step 1: update department & grade
    await wrapper.find('[data-testid="ob-department"]').setValue("计算机学院");
    await wrapper.find('[data-testid="ob-grade"]').setValue("2024级");
    await wrapper.find('[data-testid="ob-save-profile-btn"]').trigger("click");
    await flushPromises();

    expect(patches).toHaveLength(1);
    expect(wrapper.find('[data-testid="onboarding-step-2"]').exists()).toBe(true);

    // Step 2: expand load demo guide
    await wrapper.find('[data-testid="ob-load-demo-btn"]').trigger("click");
    expect(wrapper.find('[data-testid="ob-demo-guide"]').text()).toContain("python -m app.cli serve --demo");

    // Step 3: finish into /today
    await wrapper.find('[data-testid="ob-step2-next-btn"]').trigger("click");
    expect(wrapper.find('[data-testid="onboarding-step-3"]').exists()).toBe(true);
    await wrapper.find('[data-testid="onboarding-finish-btn"]').trigger("click");
    await flushPromises();

    expect(router.currentRoute.value.path).toBe("/today");
    expect(localStorage.getItem("campus.onboarding.done.ws-personal-1")).toBe("1");
    wrapper.unmount();

    // Skip button also works immediately on step 1
    localStorage.clear();
    await router.push("/onboarding");
    const skipWrap = mount(OnboardingWizard, {
      global: { plugins: [router, ElementPlus] },
    });
    await skipWrap.find('[data-testid="onboarding-skip-btn"]').trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.path).toBe("/today");
    expect(localStorage.getItem("campus.onboarding.done.ws-personal-1")).toBe("1");
    skipWrap.unmount();
  });

  it("renders EvalReportPanel empty state when /eval-report.json is missing (404) and full A2 report when present", async () => {
    seedOwner();

    // 1. Missing report (404) -> unified EmptyState「尚未生成评测报告」
    globalThis.fetch = vi.fn(async () => new Response("Not Found", { status: 404 })) as typeof fetch;
    const emptyWrap = mount(EvalReportPanel, { global: { plugins: [router] } });
    await flushPromises();
    expect(emptyWrap.find('[data-testid="eval-report-empty"]').exists()).toBe(true);
    expect(emptyWrap.text()).toContain("尚未生成评测报告");
    emptyWrap.unmount();

    // 2. Populated report -> 3 candidate groups, metrics, gate ablation, mock/real split with 未知 for missing fields
    globalThis.fetch = vi.fn(async () =>
      new Response(JSON.stringify(SAMPLE_EVAL_REPORT), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    ) as typeof fetch;

    const fullWrap = mount(EvalReportPanel, { global: { plugins: [router] } });
    await flushPromises();

    expect(fullWrap.find('[data-testid="eval-report-meta"]').text()).toContain("abc123def4567890");
    const summaryText = fullWrap.find('[data-testid="eval-candidates-summary"]').text();
    expect(summaryText).toContain("sparse");
    expect(summaryText).toContain("hash256");
    expect(summaryText).toContain("rrf");
    expect(summaryText).toContain("80.6%");
    expect(summaryText).toContain("0.874");

    // Gate ablation rendered
    expect(fullWrap.find('[data-testid="eval-gate-ablation"]').text()).toContain("关闭门控");
    expect(fullWrap.find('[data-testid="eval-gate-ablation"]').text()).toContain("开启门控");

    // Mock vs Real split: real is null -> displays 未知, never mixes mock into real
    expect(fullWrap.find('[data-testid="eval-gen-mock"]').text()).toContain("mock-extractive-v1");
    expect(fullWrap.find('[data-testid="eval-gen-mock"]').text()).toContain("未知");
    expect(fullWrap.find('[data-testid="eval-gen-real"]').text()).toContain("真实生成：未知");

    // Switching candidate method updates per-question table & shows failure_reason
    await fullWrap.find('[data-testid="eval-method-sparse"]').trigger("click");
    expect(fullWrap.find('[data-testid="eval-items-section"]').text()).toContain("版本错配");
    fullWrap.unmount();
  });

  it("renders unified LibraryGovernPage (with gap-to-doc upload prefill), LibraryQualityPage tabs, and unified EmptyState", async () => {
    seedOwner();
    setNavigatorOnline(true);

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/admin/documents")) {
        return new Response(JSON.stringify({ items: [], total: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/admin/overview")) {
        return new Response(
          JSON.stringify({
            date: "2026-12-15",
            documents: 4,
            published_versions: 6,
            pending_versions: 1,
            failed_tasks: 0,
            pending_feedback: 2,
            campus_conversations: 9,
            metric_note: "真实业务统计",
            pending_list: [],
            failed_list: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/admin/meta")) {
        return new Response(
          JSON.stringify({
            departments: ["人工智能学院"],
            grades: ["2023级", "2024级"],
            categories: ["教务制度", "综合"],
            accept: [".pdf", ".docx", ".md", ".txt"],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/admin/rag-metrics")) {
        return new Response(
          JSON.stringify({
            window: { start: "2026-12-01", end: "2026-12-15", days: 14 },
            summary: {
              qa_total: 0,
              answered: 0,
              clarify: 0,
              refused: 0,
              error: 0,
              cancelled: 0,
              citation_rate: null,
              refusal_rate: null,
              downvote_rate: null,
              p50_latency_ms: null,
              p95_latency_ms: null,
            },
            downvote_buckets: { incorrect: 0, outdated: 0, irrelevant: 0, other: 0, unknown: 0 },
            series: [],
            daily: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/eval-report.json")) {
        return new Response("Not found", { status: 404 });
      }
      return new Response(JSON.stringify({ items: [], total: 0, series: [], daily: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    // 1. Govern page with ?action=upload&title=第二课堂学分认定 pre-fills inline upload form
    await router.push("/library/govern?section=documents&action=upload&title=第二课堂学分认定");
    await router.isReady();
    const govWrap = mount(LibraryGovernPage, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    expect(govWrap.find('[data-testid="govern-upload-form"]').exists()).toBe(true);
    expect((govWrap.find('[data-testid="govern-upload-title"]').element as HTMLInputElement).value).toBe(
      "第二课堂学分认定",
    );
    // P2-2: inline upload form exposes full metadata fields (source_url / effective_at / expires_at / departments / grades)
    expect(govWrap.find('[data-testid="govern-upload-source-url"]').exists()).toBe(true);
    expect(govWrap.find('[data-testid="govern-upload-effective-at"]').exists()).toBe(true);
    expect(govWrap.find('[data-testid="govern-upload-expires-at"]').exists()).toBe(true);
    expect(govWrap.find('[data-testid="govern-upload-departments"]').exists()).toBe(true);
    expect(govWrap.find('[data-testid="govern-upload-grades"]').exists()).toBe(true);
    govWrap.unmount();

    // P2-4: legacy /admin/* redirects preserve query params
    await router.push("/admin/tasks?task=42");
    expect(router.currentRoute.value.path).toBe("/library/govern");
    expect(router.currentRoute.value.query).toEqual({ task: "42", section: "tasks" });

    await router.push("/admin/knowledge-gaps?tab=eval&from=fb");
    expect(router.currentRoute.value.path).toBe("/library/quality");
    expect(router.currentRoute.value.query).toEqual({ from: "fb", section: "candidates" });

    // 2. Quality page switches directly to readonly Eval Report tab
    await router.push("/library/quality");
    await router.isReady();
    const qualWrap = mount(LibraryQualityPage, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();
    expect(qualWrap.find('[data-testid="quality-overview-section"]').text()).toContain("校园文档");
    await qualWrap.find('[data-testid="quality-tab-report"]').trigger("click");
    await flushPromises();
    expect(qualWrap.find('[data-testid="eval-report-empty"]').exists()).toBe(true);
    qualWrap.unmount();

    // 3. Unified EmptyState renders without external images
    const esWrap = mount(EmptyState, {
      props: { title: "空态标题", description: "空态说明" },
    });
    expect(esWrap.find('[data-testid="empty-state"]').text()).toContain("空态标题");
    expect(esWrap.find("img").exists()).toBe(false);
    esWrap.unmount();
  });

  it("P1-1 regression: survives App.vue keyed RouterView remount when Onboarding step 1 updates department/grade on /onboarding and embedded /today", async () => {
    const auth = seedOwner({ isDemo: false });
    setNavigatorOnline(true);

    const emptyTodayPayload = {
      date: "2026-12-15",
      weekday: "周二",
      tasks: [],
      unplanned: [],
      plans: [],
      focus: null,
      checkin: null,
      deadlines: [],
      summary: {
        start: "2026-12-14",
        end: "2026-12-20",
        days: [],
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
    };

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/settings/profile") && init?.method === "PATCH") {
        const body = JSON.parse(String(init.body || "{}"));
        return new Response(
          JSON.stringify({
            username: "local-owner",
            ...body,
            school_id: 3442,
            school_name: "重庆文理学院",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/today")) {
        return new Response(JSON.stringify(emptyTodayPayload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ items: [], days: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    // Case A: Standalone /onboarding mounted through real App.vue (<RouterView :key="viewKey" />)
    await router.push("/onboarding");
    await router.isReady();

    const appWrap = mount(App, {
      attachTo: document.body,
      global: {
        plugins: [router, ElementPlus],
        stubs: { DesktopTitleBar: true, NotificationBell: true, NotificationDrawer: true, SyncConflictDrawer: true },
      },
    });
    await flushPromises();

    const genBefore = auth.profileGen;
    expect(appWrap.find('[data-testid="onboarding-step-1"]').exists()).toBe(true);
    await appWrap.find('[data-testid="ob-department"]').setValue("数学与大数据学院");
    await appWrap.find('[data-testid="ob-grade"]').setValue("2024级");
    await appWrap.find('[data-testid="ob-save-profile-btn"]').trigger("click");
    await flushPromises();

    // profileGen incremented -> App.vue remounted RouterView -> wizard MUST stay on step 2
    expect(auth.profileGen).toBe(genBefore + 1);
    expect(appWrap.find('[data-testid="onboarding-step-2"]').exists()).toBe(true);
    expect(appWrap.find('[data-testid="onboarding-step-1"]').exists()).toBe(false);
    appWrap.unmount();

    // Case B: Embedded empty-workspace /today mounted through real App.vue
    sessionStorage.clear();
    localStorage.clear();
    await router.push("/today");
    await router.isReady();

    const todayAppWrap = mount(App, {
      attachTo: document.body,
      global: {
        plugins: [router, ElementPlus],
        stubs: { DesktopTitleBar: true, NotificationBell: true, NotificationDrawer: true, SyncConflictDrawer: true },
      },
    });
    await flushPromises();

    const genBeforeToday = auth.profileGen;
    expect(todayAppWrap.find('[data-testid="onboarding-step-1"]').exists()).toBe(true);
    await todayAppWrap.find('[data-testid="ob-grade"]').setValue("2025级");
    await todayAppWrap.find('[data-testid="ob-save-profile-btn"]').trigger("click");
    await flushPromises();

    expect(auth.profileGen).toBe(genBeforeToday + 1);
    expect(todayAppWrap.find('[data-testid="onboarding-step-2"]').exists()).toBe(true);
    // Completing onboarding clears transient step storage and sets done flag
    await todayAppWrap.find('[data-testid="onboarding-skip-btn"]').trigger("click");
    await flushPromises();
    expect(sessionStorage.getItem("campus.onboarding.state.ws-personal-1")).toBeNull();
    expect(localStorage.getItem("campus.onboarding.done.ws-personal-1")).toBe("1");
    todayAppWrap.unmount();
  });

  it("P2-3 regression: CommandPalette demo reset requires ElMessageBox confirmation before executing", async () => {
    seedOwner({ isDemo: true, demoReset: true });
    await router.push("/today");
    await router.isReady();

    const resetMock = vi.fn().mockResolvedValue({ generation: 2 });
    const paletteWrap = mount(CommandPalette, {
      props: { canDemoReset: true, onResetDemo: resetMock },
      global: { plugins: [router, ElementPlus], stubs: { Teleport: true } },
    });
    (paletteWrap.vm as unknown as { openPalette: () => void }).openPalette();
    await flushPromises();

    // 1. User cancels confirmation -> onResetDemo MUST NOT be called
    const confirmSpy = vi.spyOn(ElMessageBox, "confirm").mockRejectedValueOnce("cancel" as never);
    const resetRow = paletteWrap.findAll("button.row").find((b) => b.text().includes("重置示例工作区"))!;
    expect(resetRow).toBeDefined();
    await resetRow.trigger("click");
    await flushPromises();
    expect(confirmSpy).toHaveBeenCalledTimes(1);
    expect(resetMock).not.toHaveBeenCalled();

    // 2. User confirms -> onResetDemo executes once
    confirmSpy.mockResolvedValueOnce("confirm" as never);
    await resetRow.trigger("click");
    await flushPromises();
    expect(confirmSpy).toHaveBeenCalledTimes(2);
    expect(resetMock).toHaveBeenCalledTimes(1);
    expect(paletteWrap.text()).toContain("示例库已重置（代次 v2）");
    paletteWrap.unmount();
  });

  it("P1 regression: LibraryGovernPage publish sends replaces_version_ids and expected_version without preselecting published siblings", async () => {
    seedOwner();
    setNavigatorOnline(true);

    const publishPayloads: unknown[] = [];
    const baseDoc = {
      id: 50,
      title: "第二课堂学分认定办法",
      category: "教务制度",
      scope: "campus",
      status: "active",
      is_demo: false,
      created_at: "2026-12-01T00:00:00Z",
      version_count: 2,
      published_count: 1,
      latest_version: null,
      available_scopes: [],
      versions: [
        {
          id: 502,
          document_id: 50,
          version_no: 2,
          status: "ready",
          publisher: "教务处",
          source_url: "",
          file_name: "v2.txt",
          file_type: "txt",
          published_at: null,
          effective_at: null,
          expires_at: null,
          departments: [],
          grades: ["2023级"],
          chunk_count: 3,
          embedding_dimension: 256,
          build_state: "succeeded",
          needs_ocr: false,
          error_message: "",
          withdraw_reason: "",
          is_demo: false,
          created_at: "2026-12-15T00:00:00Z",
        },
        {
          id: 501,
          document_id: 50,
          version_no: 1,
          status: "published",
          publisher: "教务处",
          source_url: "",
          file_name: "v1.txt",
          file_type: "txt",
          published_at: "2026-09-01",
          effective_at: "2026-09-01",
          expires_at: null,
          departments: [],
          grades: ["2023级"],
          chunk_count: 3,
          embedding_dimension: 256,
          build_state: "succeeded",
          needs_ocr: false,
          error_message: "",
          withdraw_reason: "",
          is_demo: false,
          created_at: "2026-09-01T00:00:00Z",
        },
      ],
    };
    let docState = baseDoc;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/v1/admin/meta")) {
        return new Response(
          JSON.stringify({
            departments: ["人工智能学院"],
            grades: ["2023级", "2024级"],
            categories: ["教务制度"],
            accept: [".pdf", ".docx", ".md", ".txt"],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/admin/documents?")) {
        return new Response(JSON.stringify({ items: [docState], total: 1 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/admin/documents/50")) {
        return new Response(JSON.stringify(docState), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/admin/versions/") && url.endsWith("/preview")) {
        return new Response(JSON.stringify({ version: docState.versions[0], chunks: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/admin/versions/502/publish") && init?.method === "POST") {
        const parsed = JSON.parse(String(init.body || "{}"));
        publishPayloads.push(parsed);
        docState = {
          ...baseDoc,
          versions: [
            { ...baseDoc.versions[0], status: "published" },
            { ...baseDoc.versions[1], status: "withdrawn" },
          ],
        };
        return new Response(
          JSON.stringify({ version: docState.versions[0], replaced_ids: parsed.replaces_version_ids }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ items: [], total: 0 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    await router.push("/library/govern?section=documents");
    await router.isReady();
    const wrap = mount(LibraryGovernPage, { global: { plugins: [router, ElementPlus] } });
    await flushPromises();

    const cb = wrap.find('[data-testid="govern-replace-checkbox-501"]');
    expect((cb.element as HTMLInputElement).checked).toBe(false);
    await cb.setValue(true);
    await wrap.find('[data-testid="govern-publish-btn"]').trigger("click");
    await flushPromises();

    expect(publishPayloads).toEqual([{ replaces_version_ids: [501], expected_version: 2 }]);
    expect(wrap.find('[data-testid="govern-flash"]').text()).toContain("同时下架 1 个旧版本");
    wrap.unmount();
  });

  it("R9 regression: mounts un-stubbed FocusBar inside .app-stage (never as a sibling column in .shell) and renders breadcrumb + 6 KPI cells", async () => {
    seedOwner({ isDemo: false, demoReset: false });
    setNavigatorOnline(true);

    const activeFocus = {
      id: 99,
      task_id: 1,
      task: { id: 1, title: "线性代数习题", status: "todo" },
      target_minutes: 25,
      status: "running",
      accumulated_seconds: 300,
      remaining_seconds: 1200,
      server_now: "2026-12-17T02:00:00Z",
      started_at: "2026-12-17T01:55:00Z",
    };

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/focus/sessions/current")) {
        return new Response(JSON.stringify({ session: activeFocus }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/today")) {
        return new Response(
          JSON.stringify({
            date: "2026-12-17",
            weekday: "周四",
            tasks: [],
            unplanned: [],
            plans: [],
            deadlines: [],
            focus: activeFocus,
            checkin: null,
            summary: {
              start: "2026-12-14",
              end: "2026-12-20",
              days: [{ date: "2026-12-17", focus_seconds: 1800, tasks_done: 0, checked_in: true }],
              totals: {
                focus_seconds: 1800,
                tasks_done: 0,
                full_pomodoros: 1,
                checkin_days: 1,
                todo_tasks: 0,
                active_plans: 0,
              },
              streak: 2,
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/library")) {
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ days: [], items: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    await router.push("/today");
    await router.isReady();

    const focus = useFocus();
    focus.apply(activeFocus as never);

    const appWrap = mount(App, {
      attachTo: document.body,
      global: {
        plugins: [router, ElementPlus],
        stubs: { CommandPalette: true, NotificationBell: true, NotificationDrawer: true },
      },
    });
    await flushPromises();

    // P1-1: FocusBar MUST be inside .app-stage (vertical column), never a direct child of row .shell
    const stage = appWrap.find(".app-stage");
    expect(stage.exists()).toBe(true);
    expect(stage.find(".focus-bar").exists()).toBe(true);
    expect(appWrap.find(".shell > .focus-bar").exists()).toBe(false);

    // Semantic breadcrumb & active sidebar item
    const crumb = appWrap.find('nav.breadcrumb[aria-label="面包屑"]');
    expect(crumb.exists()).toBe(true);
    expect(crumb.text()).toContain("学习");
    expect(crumb.text()).toContain("今日");
    expect(appWrap.find('[data-testid="rail-nav-today"]').attributes("aria-current")).toBe("page");

    // 3x2 KPI grid renders 6 real cells
    const kpiGrid = appWrap.find('[data-testid="today-kpi-grid"]');
    expect(kpiGrid.exists()).toBe(true);
    expect(kpiGrid.findAll(".kpi-cell")).toHaveLength(6);
    expect(kpiGrid.text()).toContain("30");
    expect(kpiGrid.text()).toContain("连续打卡");

    // R10 shell & TodayPage visual foundation contracts
    expect(appWrap.find(".shell-mesh").exists()).toBe(true);
    expect(appWrap.find(".topbar-inner").exists()).toBe(true);
    expect(appWrap.find(".app-main__inner").exists()).toBe(true);
    expect(appWrap.find(".topbar-search-pill").exists()).toBe(true);
    expect(appWrap.find('[data-testid="today-hero-tile"]').exists()).toBe(true);
    expect(stage.classes()).not.toContain("app-stage--wide");

    // Navigating to wide route (/timetable) enables full-width stage
    await router.push("/timetable");
    await flushPromises();
    expect(appWrap.find(".app-stage").classes()).toContain("app-stage--wide");

    appWrap.unmount();
  });

  it("R10 regression: uses same-week same-workspace cache with badge on summary failure and distinguishes timetable error", async () => {
    const auth = seedOwner({ isDemo: false, demoReset: false });
    setNavigatorOnline(true);

    const { openUserDb } = await import("../../../offline/db");
    const { saveSnapshot } = await import("../../../offline/repository");
    const { usePreferences } = await import("../../../stores/preferences");
    const { addBizDays, bizWeekday1to7, toBizDateISO } = await import("../../../utils/timeline");

    const db = (await openUserDb(7))!;
    const todayIso = toBizDateISO();
    const dow = bizWeekday1to7(todayIso);
    const weekStart = addBizDays(todayIso, -(dow - 1));
    const weekEnd = addBizDays(weekStart, 6);

    await saveSnapshot(db, `summary:${auth.workspaceId}:g${auth.generation}:${weekStart}:${weekEnd}`, {
      start: weekStart,
      end: weekEnd,
      days: Array.from({ length: 7 }, (_, i) => ({
        date: addBizDays(weekStart, i),
        focus_seconds: i === 0 ? 3600 : 0,
        tasks_done: 1,
        checked_in: i === 0,
      })),
      totals: {
        focus_seconds: 3600,
        tasks_done: 1,
        full_pomodoros: 2,
        checkin_days: 1,
        todo_tasks: 0,
        active_plans: 0,
      },
      streak: 1,
    });

    const prefs = usePreferences();
    prefs.prefs.current_term = "2026-2027-1";

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/today")) {
        return new Response(
          JSON.stringify({
            date: todayIso,
            weekday: "周四",
            tasks: [],
            unplanned: [],
            plans: [],
            deadlines: [],
            focus: null,
            checkin: null,
            summary: {
              start: todayIso,
              end: todayIso,
              days: [{ date: todayIso, focus_seconds: 600, tasks_done: 0, checked_in: false }],
              totals: {
                focus_seconds: 600,
                tasks_done: 0,
                full_pomodoros: 0,
                checkin_days: 0,
                todo_tasks: 0,
                active_plans: 0,
              },
              streak: 1,
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/study/summary")) {
        return new Response(JSON.stringify({ message: "server error" }), { status: 500 });
      }
      if (url.includes("/api/v1/academics/timetable")) {
        return new Response(JSON.stringify({ message: "timetable error" }), { status: 500 });
      }
      if (url.includes("/api/v1/library")) {
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ items: [], days: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    await router.push("/today");
    await router.isReady();

    const { default: TodayPage } = await import("../../TodayPage.vue");
    const wrap = mount(TodayPage, {
      global: { plugins: [router, ElementPlus] },
    });
    await flushPromises();

    // Uses same-week same-workspace cache (60 min), NOT 1-day summary (10 min), and labels source
    await vi.waitFor(() => {
      expect(wrap.find('[data-testid="week-summary-source-badge"]').exists()).toBe(true);
      expect(wrap.find('[data-testid="timetable-error-notice"]').exists()).toBe(true);
    });
    expect(wrap.find('[data-testid="week-summary-source-badge"]').text()).toContain("本地缓存");
    expect(wrap.find('[data-testid="week-summary-source-badge"]').classes()).toContain("tag-info");
    expect(wrap.find('[data-testid="rail-focus-card"]').text()).toContain("60");
    expect(wrap.find('[data-testid="today-week-chart"]').exists()).toBe(true);

    // Timetable failure is clearly distinguished from "今日无排课"
    const courseKpi = wrap.find('[data-testid="today-courses-kpi"]');
    expect(courseKpi.text()).toContain("课表加载失败");
    expect(courseKpi.text()).not.toContain("今日无排课");

    wrap.unmount();
  });
});
