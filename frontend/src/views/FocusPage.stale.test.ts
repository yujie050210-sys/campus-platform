import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia, type Pinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("../api/client", () => ({
  api: vi.fn(),
  ApiError: class ApiError extends Error {
    code = "";
    status = 0;
  },
  newIdempotencyKey: () => "test-idempotency-key",
}));

vi.mock("element-plus", () => ({
  ElMessage: { info: vi.fn(), error: vi.fn(), success: vi.fn() },
}));

import { ElMessage } from "element-plus";
import { api } from "../api/client";
import { useFocus } from "../stores/focus";
import FocusPage from "./FocusPage.vue";

const mockedApi = vi.mocked(api);
const info = vi.mocked(ElMessage.info);
let currentResponses: Array<Record<string, unknown>> = [];

function queueCurrent(...responses: Array<Record<string, unknown>>) {
  currentResponses = responses.slice();
  mockedApi.mockImplementation(async (path: string) => {
    if (path === "/focus/sessions/current") {
      return currentResponses.shift() ?? { session: null };
    }
    if (path === "/today") {
      return { tasks: [] };
    }
    throw new Error(`unexpected api call: ${path}`);
  });
}

async function mountFocus(pinia: Pinia) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/focus", component: FocusPage },
      { path: "/today", component: { template: "<div />" } },
    ],
  });
  await router.push("/focus");
  await router.isReady();
  return mount(FocusPage, { global: { plugins: [pinia, router] } });
}

beforeEach(() => {
  vi.clearAllMocks();
  currentResponses = [];
  mockedApi.mockReset();
});

describe("FocusPage stale notice", () => {
  it("keeps AppShell's stale flag until FocusPage consumes it once", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const focus = useFocus();
    queueCurrent({ session: null, stale_truncated: true }, { session: null });

    expect(await focus.refresh()).toBe(true);
    expect(focus.staleTruncated).toBe(true);
    expect(info).not.toHaveBeenCalled();

    const wrapper = await mountFocus(pinia);
    await flushPromises();
    await flushPromises();

    expect(info).toHaveBeenCalledTimes(1);
    expect(String(info.mock.calls[0][0])).toContain("60");
    expect(String(info.mock.calls[0][0])).toContain("分钟");
    expect(focus.staleTruncated).toBe(false);
    wrapper.unmount();
  });

  it("shows exactly one stale notice when FocusPage mounts directly", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    queueCurrent({ session: null, stale_truncated: true });

    const wrapper = await mountFocus(pinia);
    await flushPromises();
    await flushPromises();

    expect(info).toHaveBeenCalledTimes(1);
    expect(String(info.mock.calls[0][0])).toContain("60");
    expect(String(info.mock.calls[0][0])).toContain("分钟");
    wrapper.unmount();
  });

  it("does not repeat after the notice is consumed, even after refresh/remount", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const focus = useFocus();
    queueCurrent(
      { session: null, stale_truncated: true },
      { session: null },
      { session: null },
    );

    const wrapper = await mountFocus(pinia);
    await flushPromises();
    await flushPromises();
    expect(info).toHaveBeenCalledTimes(1);
    expect(focus.staleTruncated).toBe(false);

    await focus.refresh();
    expect(info).toHaveBeenCalledTimes(1);

    wrapper.unmount();
    const second = await mountFocus(pinia);
    await flushPromises();
    await flushPromises();
    expect(info).toHaveBeenCalledTimes(1);
    second.unmount();
  });
});
