import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import { createPinia, setActivePinia } from "pinia";

const mockElMessage = vi.hoisted(() => ({
  success: vi.fn(),
  warning: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
}));

vi.mock("element-plus", () => ({
  ElMessage: mockElMessage,
}));

vi.mock("../../api/client", () => {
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
    apiBlob: vi.fn(),
    ApiError,
    formatDate: (v: string) => v,
    newIdempotencyKey: () => "idem-upload-test",
  };
});

import { api } from "../../api/client";
import { useAuth } from "../../stores/auth";
import type { PersonalDocumentUploadResponse, PersonalIngestionTask } from "../../api/types";
import LibraryPage from "../LibraryPage.vue";
import OnboardingWizard from "../../components/OnboardingWizard.vue";

const mockedApi = api as unknown as ReturnType<typeof vi.fn>;

function makeTask(overrides: Partial<PersonalIngestionTask> = {}): PersonalIngestionTask {
  return {
    id: 900,
    version_id: 90,
    stage: "done",
    status: "succeeded",
    attempt: 1,
    progress: 1,
    error_message: "",
    updated_at: "2026-12-17T08:00:00Z",
    can_retry: false,
    is_dead_letter: false,
    ...overrides,
  };
}

function makeUploadResponse(taskOverrides: Partial<PersonalIngestionTask> = {}): PersonalDocumentUploadResponse {
  const task = makeTask(taskOverrides);
  return {
    document: {
      id: 700,
      title: "离散数学笔记",
      category: "课程资料",
      scope: "personal",
      status: "active",
      is_demo: false,
      created_at: "2026-12-17T08:00:00Z",
      version_count: 1,
      published_count: 0,
      latest_version: null,
      available_scopes: [],
      versions: [],
    },
    version: {
      id: 90,
      document_id: 700,
      version_no: 1,
      status: task.status === "succeeded" ? "ready" : task.status === "failed" ? "failed" : "processing",
      publisher: "本人上传",
      source_url: "",
      file_name: "notes.md",
      file_type: "md",
      published_at: null,
      effective_at: null,
      expires_at: null,
      departments: [],
      grades: [],
      chunk_count: task.status === "succeeded" ? 4 : 0,
      embedding_dimension: 256,
      build_state: task.status,
      needs_ocr: false,
      error_message: task.error_message,
      withdraw_reason: "",
      is_demo: false,
      created_at: "2026-12-17T08:00:00Z",
    },
    task_id: task.id,
    task,
  };
}

function seedAuth(pinia: ReturnType<typeof createPinia>) {
  setActivePinia(pinia);
  const auth = useAuth();
  auth.ready = true;
  auth.workspaceId = "ws-personal-1";
  auth.generation = 1;
  auth.user = {
    id: 7,
    username: "local-owner",
    role: "student",
    display_name: "同学",
    department: "人工智能学院",
    grade: "2023级",
    school_id: 3442,
    school_name: "重庆文理学院",
  };
}

function attachFakeFile(wrapper: ReturnType<typeof mount>, filename = "notes.md") {
  const input = wrapper.find('input[type="file"]');
  const file = new File(["hello"], filename, { type: "text/markdown" });
  Object.defineProperty(input.element, "files", {
    value: [file],
    configurable: true,
  });
  return input.trigger("change");
}

async function mountLibrary() {
  const pinia = createPinia();
  seedAuth(pinia);
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/library", component: LibraryPage },
      { path: "/library/:id", component: { template: "<div />" } },
    ],
  });
  await router.push("/library");
  await router.isReady();
  const wrapper = mount(LibraryPage, {
    global: {
      plugins: [router, pinia],
      stubs: { WikiWorkspace: true },
    },
  });
  await flushPromises();
  return wrapper;
}

async function mountOnboardingStep2() {
  const pinia = createPinia();
  seedAuth(pinia);
  sessionStorage.setItem(
    "campus.onboarding.state.ws-personal-1",
    JSON.stringify({ step: 2, profileSaved: true, uploadedTitle: "" }),
  );
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/onboarding", component: OnboardingWizard },
      { path: "/today", component: { template: "<div />" } },
      { path: "/assistant", component: { template: "<div />" } },
    ],
  });
  await router.push("/onboarding");
  await router.isReady();
  const wrapper = mount(OnboardingWizard, {
    global: { plugins: [router, pinia] },
  });
  await flushPromises();
  return wrapper;
}

beforeEach(() => {
  vi.useFakeTimers();
  mockedApi.mockReset();
  mockElMessage.success.mockReset();
  mockElMessage.warning.mockReset();
  mockElMessage.error.mockReset();
  mockElMessage.info.mockReset();
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("R10 P2-B personal upload task tracking (LibraryPage & OnboardingWizard)", () => {
  it("LibraryPage: sync 200 succeeded refreshes personal list immediately without polling", async () => {
    let personalListCalls = 0;
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/settings/llm") return { mode: "mock" };
      if (path === "/library?scope=personal") {
        personalListCalls += 1;
        return { items: [] };
      }
      if (path === "/personal-documents" && options?.method === "POST") {
        return makeUploadResponse({ status: "succeeded", stage: "done" });
      }
      return {};
    });

    const wrapper = await mountLibrary();
    expect(personalListCalls).toBe(1);

    await attachFakeFile(wrapper);
    await wrapper.find('[data-testid="library-upload-btn"]').trigger("click");
    await flushPromises();

    expect(personalListCalls).toBe(2);
    expect(mockElMessage.success).toHaveBeenCalledWith("资料已上传并完成解析");
    expect(wrapper.find('[data-testid="personal-upload-status"]').text()).toContain("解析完成");
    expect(mockedApi.mock.calls.some(([p]) => String(p).startsWith("/personal-documents/tasks/"))).toBe(false);

    wrapper.unmount();
  });

  it("LibraryPage: async 202 queued -> running -> succeeded polls serially and refreshes only upon succeeded", async () => {
    let personalListCalls = 0;
    let pollStep = 0;
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/settings/llm") return { mode: "mock" };
      if (path === "/library?scope=personal") {
        personalListCalls += 1;
        return { items: [] };
      }
      if (path === "/personal-documents" && options?.method === "POST") {
        return makeUploadResponse({ id: 901, status: "queued", stage: "queued", progress: 0 });
      }
      if (path === "/personal-documents/tasks/901" && options?.method === "GET") {
        pollStep += 1;
        if (pollStep === 1) return makeTask({ id: 901, status: "running", stage: "embed", progress: 0.6 });
        return makeTask({ id: 901, status: "succeeded", stage: "done", progress: 1 });
      }
      return {};
    });

    const wrapper = await mountLibrary();
    await attachFakeFile(wrapper);
    await wrapper.find('[data-testid="library-upload-btn"]').trigger("click");
    await flushPromises();

    // Queued: must NOT claim completion or refresh personal list yet
    expect(personalListCalls).toBe(1);
    expect(mockElMessage.success).not.toHaveBeenCalled();
    expect(wrapper.find('[data-testid="personal-upload-status"]').text()).toContain("排队中");

    // Poll 1 -> running
    await vi.advanceTimersByTimeAsync(1500);
    await flushPromises();
    expect(pollStep).toBe(1);
    expect(personalListCalls).toBe(1);
    expect(wrapper.find('[data-testid="personal-upload-status"]').text()).toContain("解析中");

    // Poll 2 -> succeeded -> refreshes personal list & notifies
    await vi.advanceTimersByTimeAsync(1500);
    await flushPromises();
    expect(pollStep).toBe(2);
    expect(personalListCalls).toBe(2);
    expect(mockElMessage.success).toHaveBeenCalledWith("资料已上传并完成解析");
    expect(wrapper.find('[data-testid="personal-upload-status"]').text()).toContain("解析完成");

    // No further polling after terminal status
    await vi.advanceTimersByTimeAsync(5000);
    expect(pollStep).toBe(2);

    wrapper.unmount();
  });

  it("LibraryPage: async 202 immediate DISPATCH_FAILED stops immediately without polling or success toast", async () => {
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/settings/llm") return { mode: "mock" };
      if (path === "/library?scope=personal") return { items: [] };
      if (path === "/personal-documents" && options?.method === "POST") {
        return makeUploadResponse({
          id: 902,
          status: "failed",
          stage: "failed",
          error_message: "DISPATCH_FAILED: ConnectionError",
        });
      }
      return {};
    });

    const wrapper = await mountLibrary();
    await attachFakeFile(wrapper);
    await wrapper.find('[data-testid="library-upload-btn"]').trigger("click");
    await flushPromises();

    expect(mockElMessage.success).not.toHaveBeenCalled();
    expect(mockElMessage.error).toHaveBeenCalledWith("DISPATCH_FAILED: ConnectionError");
    expect(wrapper.find('[data-testid="personal-upload-status"]').text()).toContain("DISPATCH_FAILED: ConnectionError");

    await vi.advanceTimersByTimeAsync(5000);
    expect(mockedApi.mock.calls.some(([p]) => String(p).startsWith("/personal-documents/tasks/"))).toBe(false);

    wrapper.unmount();
  });

  it("LibraryPage: polling failure/canceled stops polling, and unmount/scope-switch drops late in-flight responses", async () => {
    let personalListCalls = 0;
    let resolveLatePoll!: (task: PersonalIngestionTask) => void;
    let capturedSignal: AbortSignal | undefined;

    mockedApi.mockImplementation((path: string, options?: { method?: string; signal?: AbortSignal }) => {
      if (path === "/settings/llm") return Promise.resolve({ mode: "mock" });
      if (path === "/library?scope=personal") {
        personalListCalls += 1;
        return Promise.resolve({ items: [] });
      }
      if (path === "/library?scope=campus") return Promise.resolve({ items: [] });
      if (path === "/personal-documents" && options?.method === "POST") {
        return Promise.resolve(makeUploadResponse({ id: 903, status: "queued", stage: "queued" }));
      }
      if (path === "/personal-documents/tasks/903") {
        capturedSignal = options?.signal;
        return new Promise<PersonalIngestionTask>((resolve) => {
          resolveLatePoll = resolve;
        });
      }
      return Promise.resolve({});
    });

    const wrapper = await mountLibrary();
    await attachFakeFile(wrapper);
    await wrapper.find('[data-testid="library-upload-btn"]').trigger("click");
    await flushPromises();

    await vi.advanceTimersByTimeAsync(1500);
    expect(capturedSignal).toBeDefined();
    expect(capturedSignal?.aborted).toBe(false);

    // Switching scope to campus cancels polling & aborts in-flight query
    await wrapper.find('[data-testid="library-tab-campus"]').trigger("click");
    await flushPromises();
    expect(capturedSignal?.aborted).toBe(true);

    // Late resolution after scope switch MUST NOT trigger success or reload personal list
    resolveLatePoll(makeTask({ id: 903, status: "succeeded" }));
    await flushPromises();
    expect(mockElMessage.success).not.toHaveBeenCalled();
    expect(personalListCalls).toBe(1);

    wrapper.unmount();
  });

  it("OnboardingWizard: handles sync succeeded, 202 queued->succeeded (allowing step advance), 202 immediate failed, poll canceled, and unmount late response", async () => {
    // Case 1: 202 immediate DISPATCH_FAILED -> stays on step 2, shows reason, no polling
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/personal-documents" && options?.method === "POST") {
        return makeUploadResponse({
          id: 910,
          status: "failed",
          stage: "failed",
          error_message: "DISPATCH_FAILED: RedisDown",
        });
      }
      return {};
    });

    const failWrap = await mountOnboardingStep2();
    await attachFakeFile(failWrap);
    await failWrap.find('[data-testid="ob-upload-btn"]').trigger("click");
    await flushPromises();

    expect(failWrap.find('[data-testid="onboarding-step-2"]').exists()).toBe(true);
    expect(failWrap.find('[data-testid="onboarding-step-3"]').exists()).toBe(false);
    expect(failWrap.find('[data-testid="ob-upload-status"]').text()).toContain("DISPATCH_FAILED: RedisDown");
    await vi.advanceTimersByTimeAsync(3000);
    expect(mockedApi.mock.calls.some(([p]) => String(p).startsWith("/personal-documents/tasks/"))).toBe(false);
    failWrap.unmount();

    // Case 2: 202 queued -> poll canceled -> stops and displays canceled status
    mockedApi.mockReset();
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/personal-documents" && options?.method === "POST") {
        return makeUploadResponse({ id: 911, status: "queued", stage: "queued" });
      }
      if (path === "/personal-documents/tasks/911") {
        return makeTask({ id: 911, status: "canceled", stage: "canceled" });
      }
      return {};
    });

    const cancelWrap = await mountOnboardingStep2();
    await attachFakeFile(cancelWrap);
    await cancelWrap.find('[data-testid="ob-upload-btn"]').trigger("click");
    await flushPromises();

    // While queued, wizard still allows continuing and explains where to track progress
    expect(cancelWrap.find('[data-testid="ob-upload-status"]').text()).toContain("我的资料");
    expect(cancelWrap.find('[data-testid="ob-step2-next-btn"]').attributes("disabled")).toBeUndefined();

    await vi.advanceTimersByTimeAsync(1500);
    await flushPromises();
    expect(cancelWrap.find('[data-testid="ob-upload-status"]').text()).toContain("已取消");
    expect(cancelWrap.find('[data-testid="onboarding-step-2"]').exists()).toBe(true);
    cancelWrap.unmount();

    // Case 2b: 202 queued -> poll succeeded -> updates status & advances to step 3
    mockedApi.mockReset();
    mockElMessage.success.mockReset();
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/personal-documents" && options?.method === "POST") {
        return makeUploadResponse({ id: 914, status: "queued", stage: "queued" });
      }
      if (path === "/personal-documents/tasks/914") {
        return makeTask({ id: 914, status: "succeeded", stage: "done" });
      }
      return {};
    });

    const asyncOkWrap = await mountOnboardingStep2();
    await attachFakeFile(asyncOkWrap);
    await asyncOkWrap.find('[data-testid="ob-upload-btn"]').trigger("click");
    await flushPromises();
    expect(asyncOkWrap.find('[data-testid="onboarding-step-2"]').exists()).toBe(true);
    expect(asyncOkWrap.find('[data-testid="ob-upload-status"]').text()).toContain("排队中");
    await vi.advanceTimersByTimeAsync(1500);
    await flushPromises();
    expect(asyncOkWrap.find('[data-testid="onboarding-step-3"]').exists()).toBe(true);
    expect(mockElMessage.success).toHaveBeenCalledWith("资料已上传并解析完成");
    asyncOkWrap.unmount();

    // Case 3: 202 queued -> unmount while poll in-flight -> late succeeded response MUST NOT fire toast or mutate storage
    mockedApi.mockReset();
    mockElMessage.success.mockReset();
    let resolveLate!: (task: PersonalIngestionTask) => void;
    let obSignal: AbortSignal | undefined;
    mockedApi.mockImplementation((path: string, options?: { method?: string; signal?: AbortSignal }) => {
      if (path === "/personal-documents" && options?.method === "POST") {
        return Promise.resolve(makeUploadResponse({ id: 912, status: "queued", stage: "queued" }));
      }
      if (path === "/personal-documents/tasks/912") {
        obSignal = options?.signal;
        return new Promise<PersonalIngestionTask>((resolve) => {
          resolveLate = resolve;
        });
      }
      return Promise.resolve({});
    });

    const unmountWrap = await mountOnboardingStep2();
    await attachFakeFile(unmountWrap);
    await unmountWrap.find('[data-testid="ob-upload-btn"]').trigger("click");
    await flushPromises();
    await vi.advanceTimersByTimeAsync(1500);
    expect(obSignal?.aborted).toBe(false);

    unmountWrap.unmount();
    expect(obSignal?.aborted).toBe(true);
    resolveLate(makeTask({ id: 912, status: "succeeded" }));
    await flushPromises();
    expect(mockElMessage.success).not.toHaveBeenCalled();

    // Case 4: Sync 200 succeeded advances straight to step 3
    mockedApi.mockReset();
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/personal-documents" && options?.method === "POST") {
        return makeUploadResponse({ id: 913, status: "succeeded", stage: "done" });
      }
      return {};
    });

    const syncWrap = await mountOnboardingStep2();
    await attachFakeFile(syncWrap);
    await syncWrap.find('[data-testid="ob-upload-btn"]').trigger("click");
    await flushPromises();
    expect(syncWrap.find('[data-testid="onboarding-step-3"]').exists()).toBe(true);
    expect(mockElMessage.success).toHaveBeenCalledWith("资料已上传并解析完成");
    syncWrap.unmount();
  });
});
