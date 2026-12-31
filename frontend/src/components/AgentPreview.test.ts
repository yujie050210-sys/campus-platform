import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import type { AgentAction } from "../api/types";

vi.mock("element-plus", () => ({
  ElMessage: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  },
}));

vi.mock("../api/client", () => {
  class ApiError extends Error {
    code: string;
    status: number;
    constructor(code = "", message = "", status = 0) {
      super(message);
      this.code = code;
      this.status = status;
    }
  }
  return {
    api: vi.fn(),
    ApiError,
    newIdempotencyKey: () => "test-idempotency-key",
  };
});

import { ElMessage } from "element-plus";
import { api, ApiError } from "../api/client";
import AgentPreview from "./AgentPreview.vue";

const mockedApi = vi.mocked(api);
const mockedElMessage = vi.mocked(ElMessage);

beforeEach(() => {
  mockedApi.mockReset();
  mockedElMessage.success.mockReset();
  mockedElMessage.error.mockReset();
});

function makePendingPlanAction(overrides: Partial<AgentAction> = {}): AgentAction {
  return {
    id: 42,
    run_id: 9,
    action_type: "plan.create",
    status: "pending",
    summary: "已生成计划草案",
    preview_hash: "hash-abc",
    expires_at: new Date(Date.now() + 600_000).toISOString(),
    preview: {
      plan: {
        title: "数据结构复习计划",
        goal: "数据结构复习",
        start_date: "2026-12-17",
        end_date: "2026-12-23",
        daily_minutes: 90,
        tasks: [
          {
            title: "树与图复习",
            scheduled_date: "2026-12-17",
            estimated_minutes: 45,
            priority: "high",
          },
        ],
      },
      affected_dates: ["2026-12-17"],
      task_count: 1,
    },
    result: {},
    ...overrides,
  };
}

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", component: { template: "<div />" } },
      { path: "/plans/:id", component: { template: "<div />" } },
    ],
  });
}

const clarify = {
  reason: "匹配到多个可调整的待办任务，请指定要调整的任务标题",
  candidates: [
    { id: 1, title: "线性代数作业", scheduled_date: "2026-11-17" },
    { id: 2, title: "概率论作业", scheduled_date: "2026-11-18" },
  ],
};

describe("AgentPreview O-002 project parameter", () => {
  it("adds project_id to confirm and cancel only when the run has a verified project", async () => {
    const action = makePendingPlanAction();
    const router = makeRouter();
    await router.push("/");
    await router.isReady();

    mockedApi.mockResolvedValueOnce({ action: { ...action, status: "cancelled", result: {} } });
    const withProject = mount(AgentPreview, {
      props: { action, projectId: 12 },
      global: { plugins: [router], stubs: { PlanDayBuilder: true } },
    });
    await withProject.find('[data-testid="agent-cancel-btn"]').trigger("click");
    await flushPromises();
    expect(mockedApi).toHaveBeenLastCalledWith("/agent/actions/42/cancel?project_id=12", { method: "POST" });

    mockedApi.mockResolvedValueOnce({ action: { ...action, status: "succeeded", result: {} } });
    const withProjectConfirm = mount(AgentPreview, {
      props: { action, projectId: 12 },
      global: { plugins: [router], stubs: { PlanDayBuilder: true } },
    });
    await withProjectConfirm.find('[data-testid="agent-confirm-btn"]').trigger("click");
    await flushPromises();
    expect(mockedApi).toHaveBeenLastCalledWith(
      "/agent/actions/42/confirm?project_id=12",
      expect.objectContaining({ method: "POST", body: { preview_hash: "hash-abc" } }),
    );

    mockedApi.mockResolvedValueOnce({ action: { ...action, status: "succeeded", result: {} } });
    const legacy = mount(AgentPreview, {
      props: { action },
      global: { plugins: [router], stubs: { PlanDayBuilder: true } },
    });
    await legacy.find('[data-testid="agent-confirm-btn"]').trigger("click");
    await flushPromises();
    expect(mockedApi).toHaveBeenLastCalledWith(
      "/agent/actions/42/confirm",
      expect.objectContaining({ method: "POST", body: { preview_hash: "hash-abc" } }),
    );
    // 未绑定项目的旧 run 不带项目参数
    expect(String(mockedApi.mock.calls[mockedApi.mock.calls.length - 1][0])).not.toContain("project_id");
  });
});

describe("AgentPreview clarify", () => {
  it("lists every candidate without preselecting or offering a write action", () => {
    const wrapper = mount(AgentPreview, { props: { action: null, clarify } });

    expect(wrapper.findAll(".clarify-item")).toHaveLength(2);
    expect(wrapper.text()).toContain("线性代数作业");
    expect(wrapper.text()).toContain("概率论作业");
    expect(wrapper.text()).toContain(clarify.reason);
    // 候选只能点选：没有确认写入按钮，也没有任何默认选中态。
    expect(wrapper.find(".btn-primary").exists()).toBe(false);
    expect(wrapper.findAll("button")).toHaveLength(2);
    expect(wrapper.emitted("choose")).toBeUndefined();
    expect(wrapper.emitted("resolved")).toBeUndefined();
  });

  it("emits choose only for the candidate the user clicks", async () => {
    const wrapper = mount(AgentPreview, { props: { action: null, clarify } });

    await wrapper.findAll(".clarify-item button")[1].trigger("click");

    const emitted = wrapper.emitted("choose");
    expect(emitted).toHaveLength(1);
    expect(emitted?.[0][0]).toEqual(clarify.candidates[1]);
  });
});

describe("AgentPreview cancel_uses_server_terminal_state", () => {
  it("reads server cancelled terminal state, hides controls, updates hint copy, and emits cancel with action for Wiki/Assistant", async () => {
    const action = makePendingPlanAction();
    const cancelledAction: AgentAction = { ...action, status: "cancelled", result: {} };
    let resolveCancel!: (v: { action: AgentAction }) => void;
    mockedApi.mockImplementation(
      () =>
        new Promise((res) => {
          resolveCancel = res;
        }),
    );

    const router = makeRouter();
    await router.push("/");
    await router.isReady();
    let wikiClosed = false;
    const wrapper = mount(AgentPreview, {
      props: {
        action,
        onCancel: () => {
          wikiClosed = true;
        },
      },
      global: { plugins: [router], stubs: { PlanDayBuilder: true } },
    });

    expect(wrapper.text()).toContain("确认后才创建计划和任务");
    expect(wrapper.find('[data-testid="agent-action-controls"]').exists()).toBe(true);

    // 连续点击取消：busy 防重只发一次 POST
    const cancelBtn = wrapper.find('[data-testid="agent-cancel-btn"]');
    await cancelBtn.trigger("click");
    await cancelBtn.trigger("click");
    expect(mockedApi).toHaveBeenCalledTimes(1);
    expect(mockedApi).toHaveBeenCalledWith("/agent/actions/42/cancel", { method: "POST" });

    resolveCancel({ action: cancelledAction });
    await flushPromises();

    // 终态为已取消：隐藏全部可操作按钮，发出带 action 的 cancel 事件（兼容 Wiki 关闭浮层）
    expect(wrapper.find('[data-testid="agent-action-status"]').text()).toBe("已取消");
    expect(wrapper.find('[data-testid="agent-action-controls"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="agent-confirm-btn"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="agent-cancel-btn"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="agent-action-cancelled"]').exists()).toBe(true);
    expect(wikiClosed).toBe(true);
    expect(wrapper.emitted("cancel")).toEqual([[cancelledAction]]);
    expect(wrapper.emitted("resolved")).toBeUndefined();
  });

  it("reuses resolved and shows plan link when confirm wins before cancel returns", async () => {
    const action = makePendingPlanAction();
    const succeededAction: AgentAction = {
      ...action,
      status: "succeeded",
      result: { plan_id: 9, href: "/plans/9" },
    };
    mockedApi.mockResolvedValueOnce({ action: succeededAction });

    const router = makeRouter();
    await router.push("/");
    await router.isReady();
    const wrapper = mount(AgentPreview, {
      props: { action },
      global: { plugins: [router], stubs: { PlanDayBuilder: true } },
    });

    await wrapper.find('[data-testid="agent-cancel-btn"]').trigger("click");
    await flushPromises();

    expect(wrapper.find('[data-testid="agent-action-status"]').text()).toBe("已写入");
    expect(wrapper.find('[data-testid="agent-action-controls"]').exists()).toBe(false);
    const link = wrapper.find('[data-testid="agent-action-result-link"]');
    expect(link.exists()).toBe(true);
    expect(link.attributes("href")).toBe("/plans/9");
    expect(wrapper.emitted("resolved")).toEqual([[succeededAction]]);
    expect(wrapper.emitted("cancel")).toBeUndefined();
  });

  it("syncs terminal cancelled state on confirm ACTION_CANCELLED and keeps pending on cancel network error", async () => {
    const action = makePendingPlanAction();
    const router = makeRouter();
    await router.push("/");
    await router.isReady();

    // 1. 取消遇网络失败：不硬设 cancelled，提示重试，仍保留可操作区
    mockedApi.mockRejectedValueOnce(new Error("网络异常"));
    const wNet = mount(AgentPreview, {
      props: { action },
      global: { plugins: [router], stubs: { PlanDayBuilder: true } },
    });
    await wNet.find('[data-testid="agent-cancel-btn"]').trigger("click");
    await flushPromises();

    expect(wNet.find('[data-testid="agent-action-status"]').text()).toBe("等待确认");
    expect(wNet.find('[data-testid="agent-action-controls"]').exists()).toBe(true);
    expect(wNet.emitted("cancel")).toBeUndefined();
    expect(mockedElMessage.error).toHaveBeenCalled();

    // 2. 确认遇到 409 ACTION_CANCELLED：同步 cancelled 终态并移除操作按钮
    mockedApi.mockRejectedValueOnce(new ApiError("ACTION_CANCELLED", "该操作已取消", 409));
    await wNet.find('[data-testid="agent-confirm-btn"]').trigger("click");
    await flushPromises();

    expect(wNet.find('[data-testid="agent-action-status"]').text()).toBe("已取消");
    expect(wNet.find('[data-testid="agent-action-controls"]').exists()).toBe(false);
    expect(wNet.emitted("cancel")).toEqual([[{ ...action, status: "cancelled" }]]);
  });
});
