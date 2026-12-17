import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import { createPinia } from "pinia";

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

import { api } from "../api/client";
import type { Summary, Task, TodayResponse } from "../api/types";
import TodayPage from "./TodayPage.vue";

const mockedApi = api as unknown as ReturnType<typeof vi.fn>;

function iso(date: Date): string {
  const offset = date.getTimezoneOffset() * 60000;
  return new Date(date.getTime() - offset).toISOString().slice(0, 10);
}

function todayISO(): string {
  return iso(new Date());
}

function weekDays() {
  const now = new Date();
  const shift = (now.getDay() + 6) % 7;
  const monday = new Date(now);
  monday.setDate(now.getDate() - shift);
  return Array.from({ length: 7 }, (_, index) => {
    const date = new Date(monday);
    date.setDate(monday.getDate() + index);
    return {
      date: iso(date),
      focus_seconds: index === 0 ? 1500 : 0,
      tasks_done: 0,
      checked_in: false,
    };
  });
}

function makeTask(overrides: Partial<Task> = {}): Task {
  return {
    id: 1,
    plan_id: null,
    plan_title: null,
    title: "今日任务",
    scheduled_date: todayISO(),
    planned_start_time: null,
    estimated_minutes: 25,
    priority: "normal",
    status: "todo",
    version: 1,
    completed_at: null,
    is_overdue: false,
    ...overrides,
  };
}

function summary(): Summary {
  return {
    start: weekDays()[0].date,
    end: weekDays()[6].date,
    days: weekDays(),
    totals: {
      focus_seconds: 1500,
      tasks_done: 1,
      full_pomodoros: 1,
      checkin_days: 0,
      todo_tasks: 1,
      active_plans: 0,
    },
    streak: 0,
  };
}

function todayResponse(): TodayResponse {
  return {
    date: todayISO(),
    weekday: "周二",
    tasks: [
      makeTask({ id: 1, title: "待办任务", status: "todo", version: 3 }),
      makeTask({
        id: 2,
        title: "已完成任务",
        status: "done",
        version: 5,
        completed_at: `${todayISO()}T09:00:00`,
      }),
    ],
    unplanned: [],
    plans: [],
    focus: null,
    checkin: null,
    summary: summary(),
  };
}

function callsFor(path: string, method: string) {
  return mockedApi.mock.calls.filter(([value, options]) => value === path && (options?.method || "GET") === method);
}

async function mountPage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/today", component: TodayPage },
      { path: "/schedule", component: { template: "<div />" } },
      { path: "/plans", component: { template: "<div />" } },
      { path: "/plans/:id", component: { template: "<div />" } },
      { path: "/library", component: { template: "<div />" } },
    ],
  });
  await router.push("/today");
  await router.isReady();
  const wrapper = mount(TodayPage, {
    global: {
      plugins: [router, createPinia()],
      stubs: { Teleport: true, "el-dialog": true },
    },
  });
  await flushPromises();
  return { wrapper, router };
}

async function settleToggle() {
  // TodayPage 的 Check Draw 乐观态固定等 140ms 再拉真实数据。
  await new Promise((resolve) => window.setTimeout(resolve, 180));
  await flushPromises();
}

beforeEach(() => {
  mockedApi.mockReset();
  localStorage.clear();
});

describe("TodayPage quick status", () => {
  it("complete / reopen requests still carry expected_version", async () => {
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/today" && (options?.method || "GET") === "GET") return todayResponse();
      if (String(path).startsWith("/study/summary")) return summary();
      if (path === "/library?scope=campus") return { items: [] };
      return {};
    });
    const { wrapper } = await mountPage();

    await wrapper.find('[data-task-id="1"]').trigger("click");
    await settleToggle();
    expect(callsFor("/tasks/1/complete", "POST")).toHaveLength(1);
    expect(callsFor("/tasks/1/complete", "POST")[0][1].body).toEqual({ expected_version: 3 });

    await wrapper.find('[data-task-id="2"]').trigger("click");
    await settleToggle();
    expect(callsFor("/tasks/2/reopen", "POST")).toHaveLength(1);
    expect(callsFor("/tasks/2/reopen", "POST")[0][1].body).toEqual({ expected_version: 5 });

    wrapper.unmount();
  });

  it("R10 regression: never falls back to 1-day /today summary when /study/summary fails and supports retry", async () => {
    let summaryShouldFail = true;
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/today" && (options?.method || "GET") === "GET") return todayResponse();
      if (String(path).startsWith("/study/summary")) {
        if (summaryShouldFail) throw new Error("summary unavailable");
        return summary();
      }
      if (String(path).startsWith("/library")) return { items: [] };
      return {};
    });

    const { wrapper } = await mountPage();

    // /today summary has 1500s (25m), but weekly KPI MUST NOT show 25 as weekly minutes
    const focusCard = wrapper.find('[data-testid="rail-focus-card"]');
    expect(focusCard.exists()).toBe(true);
    expect(focusCard.text()).toContain("—");
    expect(focusCard.text()).toContain("周统计暂不可用");
    expect(focusCard.text()).not.toContain("25/ 150");
    expect(wrapper.find('[data-testid="week-summary-source-badge"]').classes()).toContain("tag-warning");
    expect(wrapper.find('[data-testid="week-summary-unavailable"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="today-week-chart"]').exists()).toBe(false);

    // Retry recovers weekly summary and renders the seven-column chart
    summaryShouldFail = false;
    await wrapper.find('[data-testid="week-summary-retry-btn"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-testid="today-week-chart"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="week-summary-unavailable"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="rail-focus-card"]').text()).toContain("25");

    wrapper.unmount();
  });
});
