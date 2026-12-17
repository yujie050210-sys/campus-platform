import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import { createPinia } from "pinia";

vi.mock("../../api/client", () => {
  let keySeq = 0;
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
    formatDate: (v: string) => v,
    formatDateTime: (v: string) => v,
    newIdempotencyKey: () => `idem-key-${++keySeq}`,
  };
});

import { api, ApiError } from "../../api/client";
import type { DocumentVersion, IngestionTaskRow } from "../../api/types";
import TasksPage from "./TasksPage.vue";
import VersionReviewPage from "./VersionReviewPage.vue";

const mockedApi = api as unknown as ReturnType<typeof vi.fn>;

function makeTaskRow(overrides: Partial<IngestionTaskRow> = {}): IngestionTaskRow {
  return {
    id: 101,
    version_id: 50,
    document_title: "本科生学籍管理办法",
    version_no: 2,
    stage: "failed",
    status: "failed",
    attempt: 2,
    progress: 0.4,
    error_message: "PARSE_TIMEOUT",
    updated_at: "2026-12-17T08:00:00Z",
    can_retry: true,
    is_dead_letter: false,
    ...overrides,
  };
}

function makeVersionResult(overrides: Partial<DocumentVersion> = {}): DocumentVersion {
  return {
    id: 50,
    document_id: 10,
    version_no: 2,
    status: "ready",
    publisher: "教务处",
    source_url: "",
    file_name: "rules.pdf",
    file_type: "pdf",
    published_at: null,
    effective_at: null,
    expires_at: null,
    departments: [],
    grades: [],
    chunk_count: 12,
    embedding_dimension: 256,
    build_state: "succeeded",
    needs_ocr: false,
    error_message: "",
    withdraw_reason: "",
    is_demo: false,
    created_at: "2026-12-17T08:00:00Z",
    ...overrides,
  };
}

async function mountTasksPage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/admin/tasks", component: TasksPage },
      { path: "/admin/versions/:id", component: { template: "<div />" } },
      { path: "/admin/documents/new", component: { template: "<div />" } },
    ],
  });
  await router.push("/admin/tasks");
  await router.isReady();
  const wrapper = mount(TasksPage, {
    global: { plugins: [router, createPinia()] },
  });
  await flushPromises();
  return wrapper;
}

beforeEach(() => {
  mockedApi.mockReset();
});

describe("TasksPage R10 P2-A task-level retry semantics", () => {
  it("retries the clicked older task by task.id (never version_id) when same version has multiple tasks, and renders business status labels", async () => {
    const newerTask = makeTaskRow({
      id: 202,
      version_id: 50,
      status: "running",
      stage: "embed",
      progress: 0.7,
      can_retry: false,
      error_message: "",
    });
    const olderTask = makeTaskRow({
      id: 101,
      version_id: 50,
      status: "failed",
      stage: "parse",
      attempt: 1,
      can_retry: true,
    });

    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path.startsWith("/admin/tasks?")) {
        return { items: [newerTask, olderTask], total: 2 };
      }
      if (path === "/admin/tasks/101/retry" && options?.method === "POST") {
        return makeVersionResult({ build_state: "queued", status: "processing" });
      }
      return {};
    });

    const wrapper = await mountTasksPage();

    // StatusTag for running shows business label 「构建中」 rather than 「专注中」, and counts current page explicitly
    expect(wrapper.text()).toContain("构建中");
    expect(wrapper.text()).not.toContain("专注中");
    expect(wrapper.find('[data-testid="tasks-page-running-count"]').text()).toContain("本页构建中 1 个");

    // Older row (#101) has retry button; newer running row (#202) does not
    expect(wrapper.find('[data-testid="task-retry-btn-202"]').exists()).toBe(false);
    await wrapper.find('[data-testid="task-retry-btn-101"]').trigger("click");
    await flushPromises();

    const retryCalls = mockedApi.mock.calls.filter(([p, opts]) => opts?.method === "POST" && String(p).includes("/retry"));
    expect(retryCalls).toHaveLength(1);
    expect(retryCalls[0][0]).toBe("/admin/tasks/101/retry");
    expect(retryCalls[0][1]?.headers?.["X-Idempotency-Key"]).toMatch(/^idem-key-\d+$/);
    expect(wrapper.find('[data-testid="tasks-flash"]').text()).toContain("#101");

    wrapper.unmount();
  });

  it("reuses exact X-Idempotency-Key after network error, blocks duplicate in-flight clicks, and generates a fresh key for a new action", async () => {
    const task = makeTaskRow({ id: 301, version_id: 88, status: "failed", can_retry: true });
    let retryAttempt = 0;
    let resolveInFlight!: (value: DocumentVersion) => void;

    mockedApi.mockImplementation((path: string, options?: { method?: string }) => {
      if (path.startsWith("/admin/tasks?")) {
        return Promise.resolve({ items: [task], total: 1 });
      }
      if (path === "/admin/tasks/301/retry" && options?.method === "POST") {
        retryAttempt += 1;
        if (retryAttempt === 1) {
          return Promise.reject(new TypeError("Failed to fetch"));
        }
        if (retryAttempt === 2) {
          return new Promise<DocumentVersion>((resolve) => {
            resolveInFlight = resolve;
          });
        }
        return Promise.resolve(makeVersionResult({ id: 88, build_state: "succeeded", status: "ready" }));
      }
      return Promise.resolve({});
    });

    const wrapper = await mountTasksPage();
    const btn = wrapper.find('[data-testid="task-retry-btn-301"]');

    // 1. First click hits network error -> retains idempotency key
    await btn.trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-testid="tasks-error"]').text()).toContain("同一幂等键");

    // 2. Second click reuses exact same key; third click while in-flight is ignored
    await btn.trigger("click");
    await btn.trigger("click");
    const retryCallsAfterSecond = mockedApi.mock.calls.filter(([p]) => p === "/admin/tasks/301/retry");
    expect(retryCallsAfterSecond).toHaveLength(2);
    expect(retryCallsAfterSecond[1][1]?.headers?.["X-Idempotency-Key"]).toBe(
      retryCallsAfterSecond[0][1]?.headers?.["X-Idempotency-Key"],
    );

    resolveInFlight(makeVersionResult({ id: 88, build_state: "succeeded", status: "ready" }));
    await flushPromises();

    // 3. New retry action after completion (re-query button after table reload) uses a brand-new idempotency key
    await wrapper.find('[data-testid="task-retry-btn-301"]').trigger("click");
    await flushPromises();
    const retryCallsAll = mockedApi.mock.calls.filter(([p]) => p === "/admin/tasks/301/retry");
    expect(retryCallsAll).toHaveLength(3);
    expect(retryCallsAll[2][1]?.headers?.["X-Idempotency-Key"]).not.toBe(
      retryCallsAll[1][1]?.headers?.["X-Idempotency-Key"],
    );

    wrapper.unmount();
  });

  it("handles 409 TASK_RUNNING and INVALID_STATE by showing reason and refreshing list", async () => {
    const task = makeTaskRow({ id: 401, version_id: 90, status: "failed", can_retry: true });
    let conflictMode: "TASK_RUNNING" | "INVALID_STATE" = "TASK_RUNNING";
    let listCalls = 0;

    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path.startsWith("/admin/tasks?")) {
        listCalls += 1;
        return { items: [task], total: 1 };
      }
      if (path === "/admin/tasks/401/retry" && options?.method === "POST") {
        if (conflictMode === "TASK_RUNNING") {
          throw new ApiError("TASK_RUNNING", "该版本已有正在构建的任务", 409);
        }
        throw new ApiError("INVALID_STATE", "版本已发布不可重试", 409);
      }
      return {};
    });

    const wrapper = await mountTasksPage();
    expect(listCalls).toBe(1);

    await wrapper.find('[data-testid="task-retry-btn-401"]').trigger("click");
    await flushPromises();
    expect(listCalls).toBe(2);
    expect(wrapper.find('[data-testid="tasks-error"]').text()).toContain("该版本已有正在构建的任务");

    conflictMode = "INVALID_STATE";
    await wrapper.find('[data-testid="task-retry-btn-401"]').trigger("click");
    await flushPromises();
    expect(listCalls).toBe(3);
    expect(wrapper.find('[data-testid="tasks-error"]').text()).toContain("版本已发布不可重试");

    wrapper.unmount();
  });

  it("supports dead_letter filter and gates manual retry strictly on can_retry (ignoring attempt >= 3)", async () => {
    const retryableDeadLetter = makeTaskRow({
      id: 501,
      version_id: 91,
      status: "dead_letter",
      stage: "dead_letter",
      attempt: 3,
      can_retry: true,
      is_dead_letter: true,
      error_message: "OCR_REQUIRED",
    });
    const nonRetryableDeadLetter = makeTaskRow({
      id: 502,
      version_id: 92,
      status: "dead_letter",
      stage: "dead_letter",
      attempt: 3,
      can_retry: false,
      is_dead_letter: true,
    });

    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path.startsWith("/admin/tasks?")) {
        if (path.includes("status=dead_letter")) {
          return { items: [retryableDeadLetter, nonRetryableDeadLetter], total: 2 };
        }
        return { items: [retryableDeadLetter], total: 1 };
      }
      if (path === "/admin/tasks/501/retry" && options?.method === "POST") {
        return makeVersionResult({ id: 91, build_state: "queued", status: "processing" });
      }
      return {};
    });

    const wrapper = await mountTasksPage();
    const deadFilter = wrapper.find('[data-testid="tasks-filter-dead_letter"]');
    expect(deadFilter.exists()).toBe(true);

    await deadFilter.trigger("click");
    await flushPromises();

    expect(mockedApi.mock.calls.some(([p]) => String(p).includes("status=dead_letter"))).toBe(true);
    // attempt === 3 with can_retry: true MUST still show retry button (no 「已达上限」 inference)
    expect(wrapper.text()).not.toContain("已达上限");
    expect(wrapper.find('[data-testid="task-retry-btn-501"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="task-retry-btn-502"]').exists()).toBe(false);

    await wrapper.find('[data-testid="task-retry-btn-501"]').trigger("click");
    await flushPromises();
    expect(mockedApi.mock.calls.some(([p, opts]) => p === "/admin/tasks/501/retry" && opts?.method === "POST")).toBe(
      true,
    );

    wrapper.unmount();
  });

  it("VersionReviewPage retains /admin/versions/{id}/retry without X-Idempotency-Key and labels button explicitly", async () => {
    const failedVer = makeVersionResult({ id: 77, status: "failed", build_state: "failed", error_message: "解析失败" });
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/admin/meta") return { departments: [], grades: [] };
      if (path === "/admin/versions/77/preview") return { version: failedVer, chunks: [] };
      if (path === "/admin/documents/10") return { id: 10, title: "规则", versions: [failedVer] };
      if (path === "/admin/versions/77/retry" && options?.method === "POST") return makeVersionResult({ id: 77 });
      return {};
    });

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/admin/versions/:id", component: VersionReviewPage },
        { path: "/admin/documents/:id", component: { template: "<div />" } },
      ],
    });
    await router.push("/admin/versions/77");
    await router.isReady();

    const wrapper = mount(VersionReviewPage, {
      global: { plugins: [router, createPinia()] },
    });
    await flushPromises();

    const retryBtn = wrapper.findAll("button").find((b) => b.text().includes("重试该版本最新构建"));
    expect(retryBtn).toBeDefined();
    await retryBtn!.trigger("click");
    await flushPromises();

    const verRetryCalls = mockedApi.mock.calls.filter(([p, o]) => p === "/admin/versions/77/retry" && o?.method === "POST");
    expect(verRetryCalls).toHaveLength(1);
    expect(verRetryCalls[0][1]?.headers?.["X-Idempotency-Key"]).toBeUndefined();

    wrapper.unmount();
  });
});
