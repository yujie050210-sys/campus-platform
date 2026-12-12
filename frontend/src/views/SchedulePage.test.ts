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
  let seq = 0;
  return { api: vi.fn(), ApiError, newIdempotencyKey: () => `key-${++seq}` };
});

import { ElMessage } from "element-plus";
import { api, ApiError } from "../api/client";
import type { Task } from "../api/types";
import { demoState } from "../mock/store";
import SchedulePage from "./SchedulePage.vue";

const mockedApi = api as unknown as ReturnType<typeof vi.fn>;
const warning = ElMessage.warning as unknown as ReturnType<typeof vi.fn>;
const errorTip = ElMessage.error as unknown as ReturnType<typeof vi.fn>;

function iso(date: Date): string {
  const offset = date.getTimezoneOffset() * 60000;
  return new Date(date.getTime() - offset).toISOString().slice(0, 10);
}

function weekDates(): string[] {
  const now = new Date();
  const shift = (now.getDay() + 6) % 7;
  const monday = new Date(now);
  monday.setDate(now.getDate() - shift);
  monday.setHours(0, 0, 0, 0);
  return Array.from({ length: 7 }, (_, index) => {
    const date = new Date(monday);
    date.setDate(monday.getDate() + index);
    return iso(date);
  });
}

function makeTask(overrides: Partial<Task> = {}): Task {
  return {
    id: 1,
    plan_id: null,
    plan_title: null,
    title: "周视图任务",
    scheduled_date: weekDates()[0],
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

async function mountPage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/schedule", component: SchedulePage },
      { path: "/plans/:id", component: { template: "<div />" } },
    ],
  });
  await router.push("/schedule");
  const wrapper = mount(SchedulePage, { global: { plugins: [router] } });
  await flushPromises();
  return wrapper;
}

function buttonByText(wrapper: Awaited<ReturnType<typeof mountPage>>, text: string) {
  const button = wrapper.findAll("button").find((item) => item.text().includes(text));
  if (!button) throw new Error(`button not found: ${text}`);
  return button;
}

beforeEach(() => {
  mockedApi.mockReset();
  warning.mockReset();
  errorTip.mockReset();
  localStorage.clear();
  demoState.captures = [];
});

describe("SchedulePage week data", () => {
  it("loads the week with exactly one ranged request and no per-date requests", async () => {
    mockedApi.mockResolvedValue({ items: [] });
    const wrapper = await mountPage();

    expect(mockedApi).toHaveBeenCalledTimes(1);
    const path = String(mockedApi.mock.calls[0][0]);
    expect(path).toMatch(/^\/tasks\?start=\d{4}-\d{2}-\d{2}&end=\d{4}-\d{2}-\d{2}$/);
    expect(mockedApi.mock.calls.some(([value]) => String(value).includes("date="))).toBe(false);

    await buttonByText(wrapper, "下一周").trigger("click");
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledTimes(2);
    expect(String(mockedApi.mock.calls[1][0])).toMatch(/^\/tasks\?start=\d{4}-\d{2}-\d{2}&end=\d{4}-\d{2}-\d{2}$/);
  });

  it("shows an explicit load error with a retry that really re-requests", async () => {
    mockedApi
      .mockRejectedValueOnce(new ApiError("SERVER_ERROR", "请求失败（500）", 500))
      .mockResolvedValueOnce({ items: [makeTask({ title: "重试后任务" })] });

    const wrapper = await mountPage();

    expect(wrapper.text()).toContain("加载失败");
    expect(wrapper.text()).toContain("请求失败（500）");
    // 不能把失败伪装成空周：错误态不渲染 7 列空网格。
    expect(wrapper.find(".week").exists()).toBe(false);

    await buttonByText(wrapper, "重试").trigger("click");
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledTimes(2);
    expect(wrapper.text()).toContain("重试后任务");
    expect(wrapper.findAll("section.col")).toHaveLength(7);
  });

  it("does not reload when 回到本周 targets the week already shown", async () => {
    mockedApi.mockResolvedValue({ items: [] });
    const wrapper = await mountPage();
    expect(mockedApi).toHaveBeenCalledTimes(1);
    const currentRange = wrapper.find(".strip .mono").text();

    await buttonByText(wrapper, "回到本周").trigger("click");
    await flushPromises();
    // 同周导航：不发请求、不改状态。
    expect(mockedApi).toHaveBeenCalledTimes(1);
    expect(wrapper.find(".strip .mono").text()).toBe(currentRange);

    await buttonByText(wrapper, "下一周").trigger("click");
    await flushPromises();
    // 跨周：增量恰 1。
    expect(mockedApi).toHaveBeenCalledTimes(2);

    await buttonByText(wrapper, "回到本周").trigger("click");
    await flushPromises();
    // 周确实变了：增量恰 1，并回到原区间。
    expect(mockedApi).toHaveBeenCalledTimes(3);
    expect(wrapper.find(".strip .mono").text()).toBe(currentRange);
  });
});

describe("SchedulePage drag reschedule", () => {
  it("PATCHes with expected_version and updates the local version from the response", async () => {
    const dates = weekDates();
    const original = makeTask({ id: 7, title: "拖拽任务", scheduled_date: dates[1], version: 3 });
    mockedApi
      .mockResolvedValueOnce({ items: [original] })
      .mockResolvedValueOnce({ ...original, scheduled_date: dates[3], version: 4 });

    const wrapper = await mountPage();
    await wrapper.find("article.task").trigger("dragstart");
    await wrapper.findAll("section.col")[3].trigger("drop");
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledTimes(2);
    const [path, options] = mockedApi.mock.calls[1];
    expect(path).toBe("/tasks/7");
    expect(options).toMatchObject({
      method: "PATCH",
      body: { scheduled_date: dates[3], expected_version: 3 },
    });
    expect(options.headers?.["X-Idempotency-Key"]).toBeTruthy();
    expect(wrapper.findAll("section.col")[3].text()).toContain("拖拽任务");
    expect(wrapper.findAll("section.col")[1].text()).not.toContain("拖拽任务");

    // 第二次拖拽使用响应里的新 version（4），证明本地已被响应替换。
    const columns = wrapper.findAll("section.col");
    await columns[3].find("article.task").trigger("dragstart");
    mockedApi.mockResolvedValueOnce({ ...original, scheduled_date: dates[4], version: 5 });
    await columns[4].trigger("drop");
    await flushPromises();

    expect(mockedApi.mock.calls[2][1].body).toEqual({ scheduled_date: dates[4], expected_version: 4 });
  });

  it("on 409 warns, refetches the week and restores the original position", async () => {
    const dates = weekDates();
    const original = makeTask({ id: 9, title: "冲突任务", scheduled_date: dates[1], version: 2 });
    mockedApi
      .mockResolvedValueOnce({ items: [original] })
      .mockRejectedValueOnce(new ApiError("VERSION_CONFLICT", "版本冲突", 409))
      .mockResolvedValueOnce({ items: [original] });

    const wrapper = await mountPage();
    await wrapper.find("article.task").trigger("dragstart");
    await wrapper.findAll("section.col")[3].trigger("drop");
    await flushPromises();

    expect(warning).toHaveBeenCalledWith("已被修改，已刷新");
    expect(mockedApi).toHaveBeenCalledTimes(3);
    expect(wrapper.findAll("section.col")[1].text()).toContain("冲突任务");
    expect(wrapper.findAll("section.col")[3].text()).not.toContain("冲突任务");
  });

  it("rolls the task position back on non-conflict errors", async () => {
    const dates = weekDates();
    const original = makeTask({ id: 11, title: "回滚任务", scheduled_date: dates[1], version: 6 });
    mockedApi
      .mockResolvedValueOnce({ items: [original] })
      .mockRejectedValueOnce(new ApiError("SERVER_ERROR", "服务器错误", 500));

    const wrapper = await mountPage();
    await wrapper.find("article.task").trigger("dragstart");
    await wrapper.findAll("section.col")[3].trigger("drop");
    await flushPromises();

    expect(errorTip).toHaveBeenCalledWith("服务器错误");
    expect(mockedApi).toHaveBeenCalledTimes(2);
    expect(wrapper.findAll("section.col")[1].text()).toContain("回滚任务");
    expect(wrapper.findAll("section.col")[3].text()).not.toContain("回滚任务");
  });
});
