import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("element-plus", () => ({
  ElMessage: { success: vi.fn(), warning: vi.fn(), error: vi.fn() },
}));

vi.mock("../api/client", () => {
  class ApiError extends Error {
    code: string;
    status: number;
    constructor(code: string, message: string, status = 400) {
      super(message);
      this.code = code;
      this.status = status;
    }
  }
  return { api: vi.fn(), ApiError, newIdempotencyKey: () => "key-test" };
});

import { ElMessage } from "element-plus";
import { api, ApiError } from "../api/client";
import type { Plan, Task } from "../api/types";
import PlanDetailPage from "./PlanDetailPage.vue";

const mockedApi = api as unknown as ReturnType<typeof vi.fn>;
const success = ElMessage.success as unknown as ReturnType<typeof vi.fn>;
const warning = ElMessage.warning as unknown as ReturnType<typeof vi.fn>;

const PLAN: Plan = {
  id: 1,
  title: "数据结构复习",
  goal: "覆盖四章",
  start_date: "2026-06-01",
  end_date: "2026-06-30",
  daily_minutes: 60,
  status: "active",
  version: 7,
  task_total: 2,
  task_done: 1,
};

const TODO: Task = {
  id: 1,
  plan_id: 1,
  plan_title: "数据结构复习",
  title: "任务一",
  scheduled_date: "2026-06-01",
  planned_start_time: "09:30:00",
  estimated_minutes: 30,
  priority: "normal",
  status: "todo",
  version: 3,
  completed_at: null,
  is_overdue: false,
};

const DONE: Task = {
  id: 2,
  plan_id: 1,
  plan_title: "数据结构复习",
  title: "任务二",
  scheduled_date: "2026-06-02",
  planned_start_time: null,
  estimated_minutes: 45,
  priority: "normal",
  status: "done",
  version: 5,
  completed_at: "2026-06-02T10:00:00",
  is_overdue: false,
};

function snapshot() {
  return {
    plan: { ...PLAN },
    groups: [
      { date: "2026-06-01", tasks: [{ ...TODO }] },
      { date: "2026-06-02", tasks: [{ ...DONE }] },
    ],
  };
}

function callsFor(path: string, method: string) {
  return mockedApi.mock.calls.filter(([value, options]) => value === path && (options?.method || "GET") === method);
}

async function mountPage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/plans", component: { template: "<div>plans</div>" } },
      { path: "/plans/:id", component: PlanDetailPage },
    ],
  });
  await router.push("/plans/1");
  await router.isReady();
  const wrapper = mount(PlanDetailPage, { global: { plugins: [router] } });
  await flushPromises();
  return { wrapper, router };
}

function rowButton(wrapper: Awaited<ReturnType<typeof mountPage>>["wrapper"], index: number, text: string) {
  const row = wrapper.findAll(".task-row")[index];
  const button = row.findAll("button").find((item) => item.text().includes(text));
  if (!button) throw new Error(`button not found in row ${index}: ${text}`);
  return button;
}

function deleteButton(wrapper: Awaited<ReturnType<typeof mountPage>>["wrapper"]) {
  const button = wrapper
    .findAll(".head-actions button.confirm-btn")
    .find((item) => item.text().includes("删除计划"));
  if (!button) throw new Error("delete button not found");
  return button;
}

async function confirmTwice(button: ReturnType<typeof deleteButton>) {
  await button.trigger("click");
  await button.trigger("click");
  await flushPromises();
}

beforeEach(() => {
  mockedApi.mockReset();
  success.mockReset();
  warning.mockReset();
  localStorage.clear();
});

describe("PlanDetailPage quick status", () => {
  it("complete / reopen / archive requests still carry expected_version", async () => {
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/plans/1" && (options?.method || "GET") === "GET") return snapshot();
      return {};
    });
    const { wrapper } = await mountPage();

    await wrapper.find('[data-task-id="1"]').trigger("click");
    await flushPromises();
    expect(callsFor("/tasks/1/complete", "POST")[0][1].body).toEqual({ expected_version: 3 });

    await wrapper.find('[data-task-id="2"]').trigger("click");
    await flushPromises();
    expect(callsFor("/tasks/2/reopen", "POST")[0][1].body).toEqual({ expected_version: 5 });

    await rowButton(wrapper, 1, "归档").trigger("click");
    await rowButton(wrapper, 1, "归档").trigger("click");
    await flushPromises();
    expect(callsFor("/tasks/2/archive", "POST")[0][1].body).toEqual({ expected_version: 5 });
  });
});

describe("PlanDetailPage planned_start_time", () => {
  it("renders the time when present and nothing when null", async () => {
    mockedApi.mockImplementation(async () => snapshot());
    const { wrapper } = await mountPage();

    const rows = wrapper.findAll(".task-row");
    expect(rows[0].find(".task-meta").text()).toContain("09:30");
    expect(rows[1].find(".task-meta").text()).not.toMatch(/\d{2}:\d{2}/);
  });

  it("sends planned_start_time when edited and null when cleared", async () => {
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/plans/1" && (options?.method || "GET") === "GET") return snapshot();
      return {};
    });
    const { wrapper } = await mountPage();

    await rowButton(wrapper, 0, "改期").trigger("click");
    let row = wrapper.findAll(".task-row")[0];
    await row.find('input[type="time"]').setValue("10:15");
    await rowButton(wrapper, 0, "保存").trigger("click");
    await flushPromises();

    const first = callsFor("/tasks/1", "PATCH");
    expect(first).toHaveLength(1);
    expect(first[0][1].body).toEqual({
      scheduled_date: "2026-06-01",
      planned_start_time: "10:15",
      expected_version: 3,
    });

    await rowButton(wrapper, 0, "改期").trigger("click");
    row = wrapper.findAll(".task-row")[0];
    const clock = row.find('input[type="time"]');
    expect((clock.element as HTMLInputElement).value).toBe("09:30");
    await clock.setValue("");
    await rowButton(wrapper, 0, "保存").trigger("click");
    await flushPromises();

    const second = callsFor("/tasks/1", "PATCH");
    expect(second).toHaveLength(2);
    expect(second[1][1].body).toEqual({
      scheduled_date: "2026-06-01",
      planned_start_time: null,
      expected_version: 3,
    });
  });
});

describe("PlanDetailPage delete", () => {
  it("deletes with expected_version after a two-step confirm and keeps tasks", async () => {
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/plans/1" && (options?.method || "GET") === "GET") return snapshot();
      return {};
    });
    const { wrapper, router } = await mountPage();

    const button = deleteButton(wrapper);
    await button.trigger("click");
    await flushPromises();
    expect(callsFor("/plans/1", "DELETE")).toHaveLength(0);

    await button.trigger("click");
    await flushPromises();

    const deletes = callsFor("/plans/1", "DELETE");
    expect(deletes).toHaveLength(1);
    expect(deletes[0][1].body).toEqual({ expected_version: 7 });
    expect(success).toHaveBeenCalledWith("计划已删除，任务已保留");
    expect(router.currentRoute.value.path).toBe("/plans");
  });

  it("on 409 warns and reloads instead of deleting", async () => {
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/plans/1" && (options?.method || "GET") === "GET") return snapshot();
      if (path === "/plans/1" && options?.method === "DELETE") {
        throw new ApiError("VERSION_CONFLICT", "版本冲突", 409);
      }
      return {};
    });
    const { wrapper } = await mountPage();

    await confirmTwice(deleteButton(wrapper));

    expect(warning).toHaveBeenCalledWith("已被修改，已刷新");
    expect(callsFor("/plans/1", "GET")).toHaveLength(2);
    expect(success).not.toHaveBeenCalled();
  });
});
