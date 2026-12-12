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
  return {
    api: vi.fn(),
    ApiError,
    newIdempotencyKey: () => "key-test",
    todayISO: () => "2026-11-17",
  };
});

import { ElMessage } from "element-plus";
import { api, ApiError } from "../api/client";
import type { Plan } from "../api/types";
import PlansPage from "./PlansPage.vue";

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

function listResponse() {
  return { items: [{ ...PLAN }] };
}

function callsFor(path: string, method: string) {
  return mockedApi.mock.calls.filter(([value, options]) => value === path && (options?.method || "GET") === method);
}

async function mountPage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/plans", component: PlansPage },
      { path: "/plans/:id", component: { template: "<div />" } },
    ],
  });
  await router.push("/plans");
  await router.isReady();
  const wrapper = mount(PlansPage, {
    global: { plugins: [router], stubs: { Teleport: true, "el-dialog": true } },
  });
  await flushPromises();
  return { wrapper, router };
}

function deleteButton(wrapper: Awaited<ReturnType<typeof mountPage>>["wrapper"]) {
  const button = wrapper.find(".plan-actions button.confirm-btn");
  if (!button.exists()) throw new Error("delete button not found");
  return button;
}

beforeEach(() => {
  mockedApi.mockReset();
  success.mockReset();
  warning.mockReset();
  localStorage.clear();
});

describe("PlansPage delete", () => {
  it("requires a second click before deleting, then removes the card", async () => {
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/plans" && (options?.method || "GET") === "GET") return listResponse();
      if (path === "/tasks" && (options?.method || "GET") === "GET") return { items: [] };
      return {};
    });
    const { wrapper } = await mountPage();
    expect(wrapper.find(".plan-card").exists()).toBe(true);

    const button = deleteButton(wrapper);
    await button.trigger("click");
    await flushPromises();
    // 第一下只进入确认态，不发请求。
    expect(callsFor("/plans/1", "DELETE")).toHaveLength(0);
    expect(button.text()).toContain("确认删除");

    await button.trigger("click");
    await flushPromises();

    const deletes = callsFor("/plans/1", "DELETE");
    expect(deletes).toHaveLength(1);
    expect(deletes[0][1].body).toEqual({ expected_version: 7 });
    expect(success).toHaveBeenCalledWith("计划已删除，任务已保留");
    expect(wrapper.find(".plan-card").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("数据结构复习");
  });

  it("on 409 warns and reloads the list", async () => {
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/plans" && (options?.method || "GET") === "GET") return listResponse();
      if (path === "/tasks" && (options?.method || "GET") === "GET") return { items: [] };
      if (path === "/plans/1" && options?.method === "DELETE") {
        throw new ApiError("VERSION_CONFLICT", "版本冲突", 409);
      }
      return {};
    });
    const { wrapper } = await mountPage();

    const button = deleteButton(wrapper);
    await button.trigger("click");
    await button.trigger("click");
    await flushPromises();

    expect(warning).toHaveBeenCalledWith("已被修改，已刷新");
    expect(callsFor("/plans", "GET")).toHaveLength(2);
    expect(success).not.toHaveBeenCalled();
    expect(wrapper.find(".plan-card").exists()).toBe(true);
  });
});
