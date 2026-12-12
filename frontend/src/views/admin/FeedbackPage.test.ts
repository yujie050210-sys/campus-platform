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
});
