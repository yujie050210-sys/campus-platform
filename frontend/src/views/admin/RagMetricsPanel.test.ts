import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import type { AdminOverview, RagMetricsResponse, RagMetricsSeriesPoint } from "../../api/types";

vi.mock("../../api/client", () => {
  class ApiError extends Error {
    code: string;
    status: number;
    constructor(code: string, message: string, status: number) {
      super(message);
      this.code = code;
      this.status = status;
    }
  }
  return {
    api: vi.fn(),
    ApiError,
    formatDateTime: (value: string | null | undefined) => (value ? value.slice(0, 16) : "—"),
  };
});

import { api, ApiError } from "../../api/client";
import LibraryQualityPage from "../library/LibraryQualityPage.vue";
import RagMetricsPanel from "./RagMetricsPanel.vue";

const mockedApi = vi.mocked(api);

function makePoint(
  date: string,
  overrides: Partial<RagMetricsSeriesPoint> = {},
): RagMetricsSeriesPoint {
  return {
    date,
    qa_total: 10,
    rag_attempts: 9,
    answered_count: 7,
    refused_count: 2,
    clarify_count: 0,
    error_count: 1,
    cancelled_count: 0,
    refusal_rate: 2 / 9,
    retrieval_empty_rate: 1 / 9,
    retrieval_executed_count: 9,
    retrieval_empty_count: 1,
    retrieval_unknown_count: 0,
    downvote_rate: 0.25,
    downvote_count: 1,
    feedback_count: 4,
    downvote_buckets: {
      incorrect: { count: 1, rate: 1 },
      outdated: { count: 0, rate: 0 },
      irrelevant: { count: 0, rate: 0 },
      other: { count: 0, rate: 0 },
      unknown: { count: 0, rate: 0 },
    },
    citation_open_rate: 0.5,
    citation_count: 4,
    citation_open_count: 2,
    p95_latency_ms: 820,
    p95_sample_count: 8,
    p95_split_excluded_count: 1,
    p95_missing_count: 1,
    ...overrides,
  };
}

function makeMetrics(days = 14): RagMetricsResponse {
  // 构造中间存在 2 个空日（refusal_rate=null, retrieval_empty_rate=null），验证 SVG 断点不伪造 0%
  const series: RagMetricsSeriesPoint[] = [
    makePoint("2026-11-26", { refusal_rate: 0.2, retrieval_empty_rate: 0.1 }),
    makePoint("2026-11-27", { refusal_rate: 0.3, retrieval_empty_rate: 0.15 }),
    makePoint("2026-11-28", {
      qa_total: 0,
      rag_attempts: 0,
      answered_count: 0,
      refused_count: 0,
      error_count: 0,
      refusal_rate: null,
      retrieval_empty_rate: null,
    }),
    makePoint("2026-11-29", {
      qa_total: 0,
      rag_attempts: 0,
      answered_count: 0,
      refused_count: 0,
      error_count: 0,
      refusal_rate: null,
      retrieval_empty_rate: null,
    }),
    makePoint("2026-11-30", { refusal_rate: 0.4, retrieval_empty_rate: 0.2 }),
    makePoint("2026-12-01", { refusal_rate: 0.25, retrieval_empty_rate: 0.1 }),
  ];
  return {
    window: { days, timezone: "Asia/Shanghai", start: "2026-11-26", end: "2026-12-01" },
    school_id: null,
    school_attribution: "current_user_school",
    summary: {
      ...makePoint("summary"),
      qa_total: 40,
      rag_attempts: 36,
      answered_count: 28,
      refused_count: 8,
      clarify_count: 0,
      error_count: 4,
      cancelled_count: 2,
      refusal_rate: 8 / 36,
      retrieval_empty_rate: 0.125,
      downvote_rate: 0.3,
      downvote_count: 3,
      feedback_count: 10,
      downvote_buckets: {
        incorrect: { count: 2, rate: 2 / 3 },
        outdated: { count: 1, rate: 1 / 3 },
        irrelevant: { count: 0, rate: 0 },
        other: { count: 0, rate: 0 },
        unknown: { count: 0, rate: 0 },
      },
      citation_open_rate: 0.45,
      citation_count: 20,
      citation_open_count: 9,
      p95_latency_ms: 912,
      p95_sample_count: 32,
      p95_split_excluded_count: 4,
      p95_missing_count: 4,
    },
    series,
    daily: series,
    definitions: {
      citation_open_rate: "来源核验打开率（点击引用打开来源抽屉代理，无曝光分母）",
    },
    degraded: false,
  };
}

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/library/quality", component: LibraryQualityPage },
      { path: "/library/quality/eval-report", component: { template: "<div />" } },
      { path: "/library/govern", component: { template: "<div />" } },
      { path: "/admin/knowledge-gaps", component: { template: "<div />" } },
      { path: "/admin/feedback", component: { template: "<div />" } },
      { path: "/admin/documents", component: { template: "<div />" } },
      { path: "/admin/documents/new", component: { template: "<div />" } },
      { path: "/admin/tasks", component: { template: "<div />" } },
      { path: "/admin/messages", component: { template: "<div />" } },
      { path: "/admin/versions/:id", component: { template: "<div />" } },
    ],
  });
}

beforeEach(() => {
  mockedApi.mockReset();
});

describe("M4-B2 RagMetricsPanel & LibraryQualityPage error isolation", () => {
  it("renders KPIs with proxy CTR label, breaks SVG lines across null days without faking 0%, and switches 7/14/30d", async () => {
    mockedApi.mockImplementation(async (path: string) => {
      if (path === "/admin/rag-metrics?days=14") return makeMetrics(14);
      if (path === "/admin/rag-metrics?days=7") return makeMetrics(7);
      if (path === "/admin/rag-metrics?days=30") return makeMetrics(30);
      throw new Error(`unexpected api call: ${path}`);
    });

    const router = makeRouter();
    await router.push("/library/quality");
    await router.isReady();

    const wrapper = mount(RagMetricsPanel, { global: { plugins: [router] } });
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledWith("/admin/rag-metrics?days=14");
    expect(wrapper.find('[data-testid="kpi-qa-total"]').text()).toBe("40");
    expect(wrapper.find('[data-testid="kpi-refusal-rate"]').text()).toBe("22.2%");
    expect(wrapper.find('[data-testid="kpi-citation-open-rate"]').text()).toBe("45.0%");
    expect(wrapper.text()).toContain("来源核验打开率（代理）");
    expect(wrapper.find('[data-testid="kpi-p95-latency"]').text()).toBe("912 ms");

    // 2 个非空区间被中间 2 个空日断开 -> 精确 2 条折线段、4 个数据点（空日不画点也不补 0%）
    expect(wrapper.findAll('[data-testid="refusal-segment"]')).toHaveLength(2);
    expect(wrapper.findAll('[data-testid="refusal-point"]')).toHaveLength(4);
    expect(wrapper.findAll('[data-testid="empty-segment"]')).toHaveLength(2);
    expect(wrapper.findAll('[data-testid="empty-point"]')).toHaveLength(4);

    // 点踩原因分桶
    expect(wrapper.find('[data-testid="bucket-incorrect"]').text()).toContain("2 (66.7%)");
    expect(wrapper.find('[data-testid="bucket-outdated"]').text()).toContain("1 (33.3%)");

    // 切换 7 天 / 30 天窗口
    await wrapper.find('[data-testid="days-7"]').trigger("click");
    await flushPromises();
    expect(mockedApi).toHaveBeenCalledWith("/admin/rag-metrics?days=7");

    await wrapper.find('[data-testid="days-30"]').trigger("click");
    await flushPromises();
    expect(mockedApi).toHaveBeenCalledWith("/admin/rag-metrics?days=30");
  });

  it("shows error banner instead of fake 0 when /admin/rag-metrics fails, while LibraryQualityPage keeps core metrics", async () => {
    const overview: AdminOverview = {
      date: "2026-12-01",
      documents: 12,
      published_versions: 10,
      pending_versions: 1,
      failed_tasks: 0,
      pending_feedback: 3,
      campus_conversations: 88,
      metric_note: "真实业务统计",
      pending_list: [],
      failed_list: [],
    };

    mockedApi.mockImplementation(async (path: string) => {
      if (path === "/admin/overview") return overview;
      if (path === "/admin/rag-metrics?days=14") {
        throw new ApiError("METRICS_UNAVAILABLE", "RAG 指标聚合暂时不可用", 503);
      }
      throw new Error(`unexpected api call: ${path}`);
    });

    const router = makeRouter();
    await router.push("/library/quality");
    await router.isReady();

    const wrapper = mount(LibraryQualityPage, { global: { plugins: [router] } });
    await flushPromises();

    // Quality 概览核心 6 指标正常显示，不受 RAG 指标失败拖累
    expect(wrapper.find(".qual-kpi-grid").exists()).toBe(true);
    expect(wrapper.find(".qual-kpi-grid").text()).toContain("88");
    // RAG 面板独立展示错误横幅且绝不伪造 0 KPI
    expect(wrapper.find('[data-testid="rag-metrics-error"]').text()).toContain("RAG 指标聚合暂时不可用");
    expect(wrapper.find('[data-testid="rag-kpi-grid"]').exists()).toBe(false);
  });
});
