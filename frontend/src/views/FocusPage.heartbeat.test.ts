import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia, type Pinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("../api/client", () => ({
  api: vi.fn(),
  ApiError: class ApiError extends Error {
    code: string;
    status: number;
    constructor(code = "", message = "", status = 0) {
      super(message);
      this.code = code;
      this.status = status;
    }
  },
  newIdempotencyKey: () => "hb-idempotency-key",
}));

vi.mock("element-plus", () => ({
  ElMessage: { info: vi.fn(), error: vi.fn(), success: vi.fn(), warning: vi.fn() },
}));

import { api } from "../api/client";
import { runSessionCleanupHooks } from "../api/desktop";
import type { FocusSession } from "../api/types";
import { useAuth } from "../stores/auth";
import { FOCUS_HEARTBEAT_INTERVAL_MS, useFocus } from "../stores/focus";
import FocusPage from "./FocusPage.vue";

const mockedApi = vi.mocked(api);
const wrappers: VueWrapper[] = [];

function makeSession(overrides: Partial<FocusSession> = {}): FocusSession {
  return {
    id: 42,
    status: "running",
    target_minutes: 25,
    accumulated_seconds: 120,
    remaining_seconds: 1380,
    progress: 0.08,
    server_now: "2026-12-01T10:00:00Z",
    started_at: "2026-12-01T09:58:00Z",
    ended_at: null,
    version: 1,
    task: null,
    ...overrides,
  };
}

async function mountFocusPage(pinia: Pinia) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/focus", component: FocusPage },
      { path: "/today", component: { template: "<div />" } },
    ],
  });
  await router.push("/focus");
  await router.isReady();
  const wrapper = mount(FocusPage, { global: { plugins: [pinia, router] } });
  wrappers.push(wrapper);
  return wrapper;
}

describe("M4-B1 FocusPage explicit focus presence heartbeat", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.clearAllMocks();
    mockedApi.mockReset();
  });

  afterEach(() => {
    while (wrappers.length > 0) {
      wrappers.pop()?.unmount();
    }
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  it("defaults explicit switch to false and sends zero heartbeat calls on mount even with a running session", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const heartbeatCalls: unknown[] = [];

    mockedApi.mockImplementation(async (path: string, options?: { method?: string; body?: unknown }) => {
      if (path === "/focus/sessions/current") {
        return { session: makeSession({ id: 42, status: "running" }) };
      }
      if (path === "/today") {
        return { tasks: [] };
      }
      if (path === "/study/focus/heartbeat") {
        heartbeatCalls.push(options?.body);
        return { ok: true, focus_online: 3 };
      }
      throw new Error(`unexpected api call: ${path}`);
    });

    const wrapper = await mountFocusPage(pinia);
    await flushPromises();
    await flushPromises();

    const toggle = wrapper.find('[data-testid="focus-presence-switch"]');
    expect(toggle.exists()).toBe(true);
    expect((toggle.element as HTMLInputElement).checked).toBe(false);
    expect(useFocus().shareFocusPresence).toBe(false);

    await vi.advanceTimersByTimeAsync(FOCUS_HEARTBEAT_INTERVAL_MS * 3);
    expect(heartbeatCalls).toHaveLength(0);
  });

  it("sends POST /study/focus/heartbeat every 60s when enabled, and stops immediately on pause or finish", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    let current = makeSession({ id: 77, status: "running", version: 1 });
    const heartbeatCalls: unknown[] = [];

    mockedApi.mockImplementation(async (path: string, options?: { method?: string; body?: unknown }) => {
      if (path === "/focus/sessions/current") {
        return { session: current };
      }
      if (path === "/today") {
        return { tasks: [] };
      }
      if (path === "/study/focus/heartbeat" && options?.method === "POST") {
        heartbeatCalls.push(options.body);
        return { ok: true, focus_online: 5 };
      }
      if (path === "/focus/sessions/77/transition" && options?.method === "POST") {
        const action = (options.body as { action: string }).action;
        if (action === "pause") {
          current = makeSession({ id: 77, status: "paused", version: 2 });
        } else if (action === "resume") {
          current = makeSession({ id: 77, status: "running", version: 3 });
        } else if (action === "finish") {
          current = makeSession({ id: 77, status: "completed", version: 4, ended_at: "2026-12-01T10:25:00Z" });
        }
        return current;
      }
      throw new Error(`unexpected api call: ${path}`);
    });

    const wrapper = await mountFocusPage(pinia);
    await flushPromises();
    await flushPromises();

    // 显式开启开关 -> 立刻上报首拍 + 每 60s 上报
    const toggle = wrapper.find('[data-testid="focus-presence-switch"]');
    await toggle.setValue(true);
    await flushPromises();
    expect(heartbeatCalls).toEqual([{ session_id: 77 }]);

    await vi.advanceTimersByTimeAsync(FOCUS_HEARTBEAT_INTERVAL_MS);
    await flushPromises();
    expect(heartbeatCalls).toHaveLength(2);

    // 暂停 -> 立即停止心跳，推进 3 分钟零请求
    const pauseBtn = wrapper.findAll("button").find((b) => b.text().includes("暂停"));
    expect(pauseBtn).toBeDefined();
    await pauseBtn!.trigger("click");
    await flushPromises();

    await vi.advanceTimersByTimeAsync(FOCUS_HEARTBEAT_INTERVAL_MS * 3);
    await flushPromises();
    expect(heartbeatCalls).toHaveLength(2);

    // 继续 -> 恢复心跳
    const resumeBtn = wrapper.findAll("button").find((b) => b.text().includes("继续"));
    expect(resumeBtn).toBeDefined();
    await resumeBtn!.trigger("click");
    await flushPromises();
    expect(heartbeatCalls).toHaveLength(3);

    // 完成 -> 立即停止心跳
    await useFocus().transition("finish");
    await flushPromises();
    await vi.advanceTimersByTimeAsync(FOCUS_HEARTBEAT_INTERVAL_MS * 3);
    await flushPromises();
    expect(heartbeatCalls).toHaveLength(3);
  });

  it("clears heartbeat timer and resets switch on school change, logout/session cleanup, and unmount", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuth();
    auth.school = "学校A";
    const focus = useFocus();
    const heartbeatCalls: unknown[] = [];

    mockedApi.mockImplementation(async (path: string, options?: { method?: string; body?: unknown }) => {
      if (path === "/focus/sessions/current") {
        return { session: makeSession({ id: 91, status: "running" }) };
      }
      if (path === "/today") {
        return { tasks: [] };
      }
      if (path === "/study/focus/heartbeat" && options?.method === "POST") {
        heartbeatCalls.push(options.body);
        return { ok: true, focus_online: 2 };
      }
      throw new Error(`unexpected api call: ${path}`);
    });

    const wrapper = await mountFocusPage(pinia);
    await flushPromises();
    await flushPromises();

    await wrapper.find('[data-testid="focus-presence-switch"]').setValue(true);
    await flushPromises();
    expect(heartbeatCalls).toHaveLength(1);

    // 1) 换校 -> 清理心跳并关闭开关
    auth.school = "学校B";
    await flushPromises();
    expect(focus.shareFocusPresence).toBe(false);
    await vi.advanceTimersByTimeAsync(FOCUS_HEARTBEAT_INTERVAL_MS * 2);
    expect(heartbeatCalls).toHaveLength(1);

    // 2) 重新开启后触发登出/会话清理钩子 -> 停止心跳并关闭开关
    await wrapper.find('[data-testid="focus-presence-switch"]').setValue(true);
    await flushPromises();
    expect(heartbeatCalls).toHaveLength(2);

    runSessionCleanupHooks();
    await flushPromises();
    expect(focus.shareFocusPresence).toBe(false);
    await vi.advanceTimersByTimeAsync(FOCUS_HEARTBEAT_INTERVAL_MS * 2);
    expect(heartbeatCalls).toHaveLength(2);

    // 3) 再次开启后卸载组件 -> 清理定时器零泄漏
    await wrapper.find('[data-testid="focus-presence-switch"]').setValue(true);
    await flushPromises();
    expect(heartbeatCalls).toHaveLength(3);

    wrapper.unmount();
    await vi.advanceTimersByTimeAsync(FOCUS_HEARTBEAT_INTERVAL_MS * 2);
    expect(heartbeatCalls).toHaveLength(3);
  });
});
