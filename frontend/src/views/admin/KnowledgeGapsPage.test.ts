import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import KnowledgeGapsPage from "./KnowledgeGapsPage.vue";
import type { KnowledgeGapResult } from "../../api/types";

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
    apiBlob: vi.fn(),
    ApiError,
    formatDate: (value: string | null | undefined) => (value ? value.slice(0, 10) : "—"),
    formatDateTime: (value: string | null | undefined) => (value ? value.slice(0, 16) : "—"),
  };
});

import { api, ApiError } from "../../api/client";

const mockedApi = vi.mocked(api);

const RESULT: KnowledgeGapResult = {
  items: [
    {
      question: "第二课堂学分怎么认定？",
      asked: 2,
      refused: 2,
      clarify: 0,
      last_asked: "2026-11-09T09:43:26Z",
      reason_code: "NO_EVIDENCE",
      suggestion: "建议补充「培养方案」类资料",
    },
    {
      question: "宿舍水电费在哪里缴纳？",
      asked: 1,
      refused: 1,
      clarify: 0,
      last_asked: "2026-11-09T09:43:26Z",
      reason_code: "NO_EVIDENCE",
      suggestion: "建议补充「综合」类资料",
    },
    {
      question: "校医院周末可以看病吗？",
      asked: 1,
      refused: 1,
      clarify: 0,
      last_asked: "2026-11-08T09:00:00Z",
      reason_code: "NO_PUBLISHED_SOURCE",
      suggestion: "该主题尚无已发布资料，建议上传并发布",
    },
  ],
  summary: {
    gap_count: 3,
    refused_total: 4,
    scope: "campus",
    note: "统计口径：校园问答范围内被拒答或需澄清的问题，按问题文本归一化后聚合。",
  },
};

beforeEach(() => {
  mockedApi.mockReset();
});

describe("KnowledgeGapsPage", () => {
  it("renders real aggregated gaps with counts and suggestions", async () => {
    mockedApi.mockResolvedValue(RESULT);
    const wrapper = mount(KnowledgeGapsPage);
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledWith("/admin/knowledge-gaps");
    expect(wrapper.text()).toContain("第二课堂学分怎么认定");
    expect(wrapper.text()).toContain("建议补充「培养方案」类资料");
    expect(wrapper.text()).toContain("4");
    expect(wrapper.findAll(".gap-row")).toHaveLength(3);
  });

  it("shows an empty state when there is no gap", async () => {
    mockedApi.mockResolvedValue({ ...RESULT, items: [], summary: { ...RESULT.summary, gap_count: 0, refused_total: 0 } });
    const wrapper = mount(KnowledgeGapsPage);
    await flushPromises();
    expect(wrapper.text()).toContain("暂无知识缺口");
    expect(wrapper.findAll(".gap-row")).toHaveLength(0);
  });

  it("shows an error banner and retries", async () => {
    mockedApi.mockRejectedValueOnce(new ApiError("FORBIDDEN", "该操作仅限管理员", 403));
    const wrapper = mount(KnowledgeGapsPage);
    await flushPromises();
    expect(wrapper.text()).toContain("该操作仅限管理员");

    mockedApi.mockResolvedValueOnce(RESULT);
    const refresh = wrapper.findAll("button").find((button) => button.text().includes("刷新"));
    await refresh!.trigger("click");
    await flushPromises();
    expect(wrapper.findAll(".gap-row")).toHaveLength(3);
  });

  it("renders 5 exclusive gap categories, filters by category, and adds a gap to eval candidates", async () => {
    const categorized: KnowledgeGapResult = {
      items: [
        {
          question: "转专业需要什么条件？",
          asked: 5,
          refused: 4,
          clarify: 0,
          last_asked: "2026-12-01T08:00:00Z",
          reason_code: "NO_PUBLISHED_SOURCE",
          suggestion: "补充或发布覆盖此问题的校园资料。",
          category: "missing_document",
          gap_key: "gap-1",
          sample_message_id: 301,
          eval_candidate_id: null,
        },
        {
          question: "奖学金绩点门槛是多少？",
          asked: 3,
          refused: 2,
          clarify: 0,
          last_asked: "2026-12-01T09:00:00Z",
          reason_code: "NO_EVIDENCE",
          suggestion: "核查切块、检索、重排门控与回答生成。",
          category: "candidate_but_refused",
          gap_key: "gap-2",
          sample_message_id: 302,
          eval_candidate_id: 55,
        },
      ],
      summary: {
        gap_count: 2,
        refused_total: 6,
        scope: "campus",
        note: "五桶之和等于 gap_count",
        buckets: {
          config_or_system: 0,
          needs_profile: 0,
          missing_document: 1,
          candidate_but_refused: 1,
          legacy_unknown: 0,
        },
      },
    };

    mockedApi.mockImplementation(async (path: string, options?: { method?: string; body?: unknown }) => {
      if (path === "/admin/knowledge-gaps") return categorized;
      if (path === "/admin/eval-candidates" && options?.method === "POST") {
        return { id: 88, status: "needs_review", version: 1 };
      }
      throw new Error(`unexpected api call: ${path}`);
    });

    const wrapper = mount(KnowledgeGapsPage);
    await flushPromises();

    expect(wrapper.find('[data-testid="gap-category-filter"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="gap-category-missing_document"]').text()).toContain("真缺文档");
    expect(wrapper.find('[data-testid="gap-category-candidate_but_refused"]').text()).toContain("有候选却拒答");
    expect(wrapper.findAll(".gap-row")).toHaveLength(2);

    // 筛选“有候选却拒答”
    await wrapper.find('[data-testid="cat-candidate_but_refused"]').trigger("click");
    expect(wrapper.findAll(".gap-row")).toHaveLength(1);
    expect(wrapper.find('[data-testid="gap-added-badge"]').text()).toContain("已入候选 #55");

    // 切回全部，点击加入评测候选
    await wrapper.find('[data-testid="cat-all"]').trigger("click");
    await wrapper.find('[data-testid="gap-add-eval-btn"]').trigger("click");
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledWith("/admin/eval-candidates", {
      method: "POST",
      body: { source_type: "knowledge_gap", message_id: 301 },
    });
    expect(wrapper.text()).toContain("已入候选 #88");
  });

  it("lazy-loads EvalCandidatesPanel only when ?tab=eval is active or clicked", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/admin/knowledge-gaps", component: KnowledgeGapsPage }],
    });
    await router.push("/admin/knowledge-gaps?tab=eval");
    await router.isReady();

    mockedApi.mockImplementation(async (path: string) => {
      if (path.startsWith("/admin/eval-candidates")) {
        return { items: [], total: 0, page: 1, page_size: 20 };
      }
      if (path === "/admin/knowledge-gaps") {
        return RESULT;
      }
      throw new Error(`unexpected api call: ${path}`);
    });

    const wrapper = mount(KnowledgeGapsPage, {
      global: { plugins: [pinia, router] },
    });
    await flushPromises();

    // ?tab=eval 时直接懒加载评测候选库，不请求 /admin/knowledge-gaps
    expect(wrapper.find('[data-testid="eval-candidates-panel"]').exists()).toBe(true);
    expect(mockedApi).toHaveBeenCalledWith("/admin/eval-candidates?page=1&page_size=20");
    expect(mockedApi).not.toHaveBeenCalledWith("/admin/knowledge-gaps");

    // 切回“知识缺口”Tab 时才加载 /admin/knowledge-gaps
    await wrapper.find('[data-testid="tab-gaps"]').trigger("click");
    await flushPromises();
    expect(mockedApi).toHaveBeenCalledWith("/admin/knowledge-gaps");
    expect(wrapper.findAll(".gap-row")).toHaveLength(3);
  });
});
