import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";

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

const STORAGE_KEY = "campus.frontend-demo.v1";

type Harness = Awaited<ReturnType<typeof setup>>;

async function setup(stored?: unknown): Promise<{
  mockedApi: ReturnType<typeof vi.fn>;
  wrapper: Awaited<ReturnType<typeof mount>>;
  store: typeof import("../mock/store");
  ApiError: typeof import("../api/client").ApiError;
}> {
  localStorage.clear();
  if (stored !== undefined) localStorage.setItem(STORAGE_KEY, JSON.stringify(stored));

  vi.resetModules();
  const client = await import("../api/client");
  const mockedApi = client.api as unknown as ReturnType<typeof vi.fn>;
  mockedApi.mockReset();
  const store = await import("../mock/store");
  const { default: CommandPalette } = await import("./CommandPalette.vue");

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: "/", component: { template: "<div />" } }],
  });
  await router.push("/");
  const wrapper = mount(CommandPalette, {
    global: { plugins: [router], stubs: { Teleport: true } },
  });
  (wrapper.vm as unknown as { openPalette: () => void }).openPalette();
  await flushPromises();

  return {
    mockedApi: client.api as unknown as ReturnType<typeof vi.fn>,
    wrapper,
    store,
    ApiError: client.ApiError,
  };
}

function taskJson(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 1,
    plan_id: null,
    plan_title: null,
    title: "复习线代",
    scheduled_date: "2026-11-18",
    planned_start_time: "19:00",
    estimated_minutes: 45,
    priority: "normal",
    status: "todo",
    version: 1,
    completed_at: null,
    is_overdue: false,
    ...overrides,
  };
}

async function typeQuery(wrapper: Harness["wrapper"], text: string) {
  await wrapper.find(".palette__input input").setValue(text);
  await flushPromises();
}

async function runFirstItem(wrapper: Harness["wrapper"]) {
  await wrapper.findAll(".row")[0].trigger("click");
  await flushPromises();
}

function posts(mockedApi: ReturnType<typeof vi.fn>) {
  return mockedApi.mock.calls
    .filter(([, options]) => options?.method === "POST")
    .map(([path, options]) => ({ path, options }));
}

function readStored(): { captures: unknown[] } | null {
  const raw = localStorage.getItem(STORAGE_KEY);
  return raw ? (JSON.parse(raw) as { captures: unknown[] }) : null;
}

beforeEach(() => {
  localStorage.clear();
});

describe("CommandPalette capture", () => {
  it("POSTs the parsed task with an idempotency key and planned_start_time", async () => {
    const { mockedApi, wrapper, store } = await setup();
    mockedApi.mockResolvedValue(taskJson());
    const expected = store.parseCapture("明天 19:00 复习线代 45 分钟");

    await typeQuery(wrapper, "明天 19:00 复习线代 45 分钟");
    await runFirstItem(wrapper);

    const [call] = posts(mockedApi);
    expect(call).toBeTruthy();
    expect(call.path).toBe("/tasks");
    expect(call.options.headers?.["X-Idempotency-Key"]).toMatch(/^key-/);
    expect(call.options.body).toMatchObject({
      title: "复习线代",
      scheduled_date: expected.date,
      estimated_minutes: 45,
      planned_start_time: "19:00",
    });
    expect(wrapper.text()).toContain("已加入待办");
    // 成功后不在本地留副本：旧草稿列表仍为空。
    expect(readStored()?.captures ?? []).toHaveLength(0);
  });

  it("omits planned_start_time entirely when no time is parsed", async () => {
    const { mockedApi, wrapper } = await setup();
    mockedApi.mockResolvedValue(taskJson());

    await typeQuery(wrapper, "后天 写实验报告 60 分钟");
    await runFirstItem(wrapper);

    const [call] = posts(mockedApi);
    expect(call.options.body.estimated_minutes).toBe(60);
    expect(Object.prototype.hasOwnProperty.call(call.options.body, "planned_start_time")).toBe(false);
  });

  it("reuses the same idempotency key when retrying the same capture", async () => {
    const { mockedApi, wrapper, ApiError } = await setup();
    mockedApi
      .mockRejectedValueOnce(new ApiError("SERVER_ERROR", "服务器错误", 500))
      .mockResolvedValueOnce(taskJson());

    await typeQuery(wrapper, "明天 19:00 复习线代 45 分钟");
    await runFirstItem(wrapper);
    expect(wrapper.text()).toContain("速记提交失败");
    expect(posts(mockedApi)).toHaveLength(1);

    await runFirstItem(wrapper);

    const calls = posts(mockedApi);
    expect(calls).toHaveLength(2);
    expect(calls[1].options.headers?.["X-Idempotency-Key"]).toBe(calls[0].options.headers?.["X-Idempotency-Key"]);
    expect(wrapper.text()).toContain("已加入待办");
  });
});

describe("CommandPalette legacy drafts", () => {
  const draft = {
    id: "cap-old",
    title: "旧草稿",
    date: "2026-06-10",
    minutes: 20,
    clock: "08:00",
    createdAt: "2026-06-09T00:00:00Z",
    synced: false,
  };

  it("does not auto-import stored drafts, and imports them only on explicit click", async () => {
    const { mockedApi, wrapper } = await setup({ captures: [draft], moves: { "1": "2026-06-02" } });

    // 打开面板本身绝不应触发写入。
    expect(mockedApi).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain("1 条本地草稿待导入");

    mockedApi.mockResolvedValue(taskJson());
    await runFirstItem(wrapper);

    const [call] = posts(mockedApi);
    expect(call.options.body).toMatchObject({
      title: "旧草稿",
      scheduled_date: "2026-06-10",
      estimated_minutes: 20,
      planned_start_time: "08:00",
    });
    expect(call.options.headers?.["X-Idempotency-Key"]).toMatch(/^key-/);

    expect(readStored()?.captures ?? []).toHaveLength(0);
    expect(wrapper.text()).not.toContain("条本地草稿待导入");
  });

  it("keeps the drafts in local storage when an import fails", async () => {
    const { mockedApi, wrapper, ApiError } = await setup({ captures: [draft] });
    mockedApi.mockRejectedValue(new ApiError("SERVER_ERROR", "服务器错误", 500));

    await runFirstItem(wrapper);

    expect(posts(mockedApi)).toHaveLength(1);
    expect(wrapper.text()).toContain("导入中断");
    expect(readStored()?.captures ?? []).toHaveLength(1);
  });

  it("shows no drafts after an imported batch is reloaded from storage", async () => {
    const { mockedApi, wrapper } = await setup({ captures: [draft] });
    mockedApi.mockResolvedValue(taskJson());
    await runFirstItem(wrapper);
    await flushPromises();

    const snapshot = readStored();
    wrapper.unmount();
    const second = await setup(snapshot ?? {});
    expect(second.mockedApi).not.toHaveBeenCalled();
    expect(second.wrapper.text()).not.toContain("条本地草稿待导入");
  });
});
