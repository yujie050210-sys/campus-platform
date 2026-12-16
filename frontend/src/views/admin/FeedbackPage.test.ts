import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import type { FeedbackRow } from "../../api/types";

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

import { api } from "../../api/client";
import FeedbackPage from "./FeedbackPage.vue";

const mockedApi = vi.mocked(api);

const FEEDBACK_ITEMS: FeedbackRow[] = [
  {
    id: 101,
    message_id: 501,
    question: "我的学号 2023123456 怎么查选课？",
    answer_preview: "请登录教务系统查询。",
    rating: "down",
    issue_type: "incorrect",
    comment: "手机号 13800138000 联系不到教务处",
    status: "pending",
    resolution: "",
    owner: "student_a",
    created_at: "2026-12-01T09:00:00Z",
  },
  {
    id: 102,
    message_id: 502,
    question: "图书馆周末几点开门？",
    answer_preview: "早 8 点至晚 10 点。",
    rating: "up",
    issue_type: "",
    comment: "很有帮助",
    status: "pending",
    resolution: "",
    owner: "student_b",
    created_at: "2026-12-01T09:10:00Z",
  },
  {
    id: 103,
    message_id: 503,
    question: "辅修报名截止时间？",
    answer_preview: "暂无相关资料。",
    rating: "down",
    issue_type: "outdated",
    comment: "",
    status: "resolved",
    resolution: "已更新文档",
    owner: "student_c",
    created_at: "2026-12-01T09:20:00Z",
    eval_candidate_id: 77,
  },
];

async function mountFeedbackPage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/admin/feedback", component: FeedbackPage },
      { path: "/admin/messages/:id", component: { template: "<div />" } },
      { path: "/admin/knowledge-gaps", component: { template: "<div />" } },
      { path: "/assistant/:id", component: { template: "<div />" } },
    ],
  });
  await router.push("/admin/feedback");
  await router.isReady();
  return mount(FeedbackPage, { global: { plugins: [router] } });
}

beforeEach(() => {
  mockedApi.mockReset();
});

describe("M4-B2 FeedbackPage eval candidate action", () => {
  it("shows add-to-eval button only on rating=down, posts only feedback_id/message_id, and prevents duplicate submission", async () => {
    const postBodies: unknown[] = [];

    mockedApi.mockImplementation(async (path: string, options?: { method?: string; body?: unknown }) => {
      if (path.startsWith("/admin/feedback?")) {
        return { items: FEEDBACK_ITEMS, total: 3 };
      }
      if (path === "/admin/eval-candidates" && options?.method === "POST") {
        postBodies.push(options.body);
        return { id: 90, status: "needs_review", version: 1 };
      }
      throw new Error(`unexpected api call: ${options?.method || "GET"} ${path}`);
    });

    const wrapper = await mountFeedbackPage();
    await flushPromises();

    // rating=down (#101) 显示“加入评测候选”，rating=up (#102) 绝不显示
    expect(wrapper.find('[data-testid="feedback-add-eval-101"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="feedback-add-eval-102"]').exists()).toBe(false);
    // 已有 eval_candidate_id (#103) 直接显示禁用态“已入候选 #77”
    const existingBtn = wrapper.find('[data-testid="feedback-eval-added-103"]');
    expect(existingBtn.exists()).toBe(true);
    expect(existingBtn.text()).toContain("已入候选 #77");
    expect((existingBtn.element as HTMLButtonElement).disabled).toBe(true);

    // 点击“加入评测候选”：严格仅传 feedback_id 与 message_id（服务端脱敏，绝不传原问题或评论）
    await wrapper.find('[data-testid="feedback-add-eval-101"]').trigger("click");
    await flushPromises();

    expect(postBodies).toEqual([{ feedback_id: 101, message_id: 501 }]);

    // 成功后切换为“已入候选 #90”禁用态，重复点击不再发请求
    const addedBtn = wrapper.find('[data-testid="feedback-eval-added-101"]');
    expect(addedBtn.exists()).toBe(true);
    expect(addedBtn.text()).toContain("已入候选 #90");
    expect((addedBtn.element as HTMLButtonElement).disabled).toBe(true);

    await addedBtn.trigger("click");
    await flushPromises();
    expect(postBodies).toHaveLength(1);

    // 顶部提供跳转评测候选库深链
    expect(wrapper.find('[data-testid="goto-eval-tab"]').attributes("href")).toBe("/admin/knowledge-gaps?tab=eval");
  });

  it("feedback_links_by_conversation_id: links context and assistant reask by conversation_id, echoes eval_candidate_id after refresh, and shows placeholder for empty question", async () => {
    let candidateCreated = false;
    const postBodies: unknown[] = [];

    mockedApi.mockImplementation(async (path: string, options?: { method?: string; body?: unknown }) => {
      if (path.startsWith("/admin/feedback?")) {
        return {
          items: [
            {
              id: 201,
              message_id: 9001,
              conversation_id: 42,
              question: "第二课堂学分如何认定？",
              answer_preview: "暂无依据。",
              rating: "down",
              issue_type: "outdated",
              comment: "已有新版文件",
              status: "pending",
              resolution: "",
              owner: "student_a",
              created_at: "2026-12-15T10:00:00Z",
              eval_candidate_id: candidateCreated ? 301 : null,
            },
            {
              id: 202,
              message_id: 9002,
              conversation_id: null,
              question: "",
              answer_preview: "",
              rating: "down",
              issue_type: "other",
              comment: "",
              status: "pending",
              resolution: "",
              owner: "student_a",
              created_at: "2026-12-15T10:05:00Z",
              eval_candidate_id: 88,
            },
          ],
          total: 2,
        };
      }
      if (path === "/admin/eval-candidates" && options?.method === "POST") {
        postBodies.push(options.body);
        candidateCreated = true;
        return { id: 301, status: "needs_review", version: 2, occurrence_count: 2 };
      }
      throw new Error(`unexpected api call: ${options?.method || "GET"} ${path}`);
    });

    const wrapper = await mountFeedbackPage();
    await flushPromises();

    // 1. 严格使用 conversation_id=42，而非 message_id=9001
    const ctxLink = wrapper.find('[data-testid="feedback-context-link-201"]');
    const reaskLink = wrapper.find('[data-testid="feedback-reask-link-201"]');
    expect(ctxLink.exists()).toBe(true);
    expect(ctxLink.attributes("href")).toBe("/admin/messages/42");
    expect(reaskLink.exists()).toBe(true);
    expect(reaskLink.attributes("href")).toBe("/assistant/42");

    // 2. conversation_id 缺失时不回落到 message_id；空原问题显示占位
    expect(wrapper.find('[data-testid="feedback-context-link-202"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="feedback-reask-link-202"]').exists()).toBe(false);
    expect(wrapper.text()).not.toContain("/admin/messages/9002");
    expect(wrapper.text()).toContain("（未能配对原问题）");

    // 3. 加入候选保留重复计次反馈，并在点击刷新后由后端 eval_candidate_id 持续回显禁用态
    await wrapper.find('[data-testid="feedback-add-eval-201"]').trigger("click");
    await flushPromises();
    expect(postBodies).toEqual([{ feedback_id: 201, message_id: 9001 }]);
    expect(wrapper.text()).toContain("同题累计 2 次");
    expect(wrapper.find('[data-testid="feedback-eval-added-201"]').exists()).toBe(true);

    const refreshBtn = wrapper.findAll("button").find((b) => b.text().trim() === "刷新");
    expect(refreshBtn).toBeDefined();
    await refreshBtn!.trigger("click");
    await flushPromises();

    const echoedBtn = wrapper.find('[data-testid="feedback-eval-added-201"]');
    expect(echoedBtn.exists()).toBe(true);
    expect(echoedBtn.text()).toContain("已入候选 #301");
    expect((echoedBtn.element as HTMLButtonElement).disabled).toBe(true);
    expect(wrapper.find('[data-testid="feedback-add-eval-201"]').exists()).toBe(false);
  });
});
