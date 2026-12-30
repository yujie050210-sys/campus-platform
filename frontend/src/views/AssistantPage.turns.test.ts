/**
 * F02-03（0017）§8 T14 前端用例：
 * 工作区 / 项目切换、同项目不同会话、离线桌面、迟到响应、草稿与请求 ID 对账。
 * 全部使用合成数据，接口按契约 §2 的形状打桩。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter, type Router } from "vue-router";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import AssistantPage from "./AssistantPage.vue";

/** 工作区身份可改：代次变化后旧状态必须清空。 */
const authState = vi.hoisted(() => ({
  workspaceId: "ws-1",
  generation: 1,
  profileGen: 1,
  provider: "mock",
  generationModel: { provider: "mock", model: "mock-extractive-v1" },
}));

let requestSeq = 0;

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
    formatDateTime: (value: string) => value,
    newRequestId: (prefix = "req") => {
      requestSeq += 1;
      return `${prefix}-${requestSeq}`;
    },
    newIdempotencyKey: () => "idem-test",
  };
});
vi.mock("../stores/auth", async () => {
  const { reactive } = await import("vue");
  const state = reactive(authState);
  return { useAuth: () => state };
});

import { api, ApiError } from "../api/client";
import { useAuth } from "../stores/auth";
import { isOnlineRef } from "../offline/network";
import { useProjects } from "../stores/projects";
import type { ContextOption, ProjectSource } from "../api/projects";
import type { Citation, Message, ProjectConversation } from "../api/types";

const mockedApi = vi.mocked(api);

type ApiOptions = { method?: string; body?: unknown; headers?: Record<string, string> };
type ApiHandler = (options: ApiOptions) => unknown;
interface ApiCall {
  path: string;
  method: string;
  body: Record<string, unknown>;
  headers: Record<string, string>;
}

const PROJECT_SOURCE: ProjectSource = {
  kind: "file",
  source_id: "28",
  version: "73",
  mode: "default",
  title: "申请规定",
};

function projectConversation(overrides: Partial<ProjectConversation> = {}): ProjectConversation {
  return {
    id: 36,
    scope: "project",
    context_mode: "per_turn",
    project_id: 1,
    title: "项目会话",
    created_at: "2026-12-30T08:00:00Z",
    last_message_at: "2026-12-30T08:00:00Z",
    message_count: 0,
    ...overrides,
  };
}

function option(overrides: Partial<ContextOption> = {}): ContextOption {
  return {
    kind: "file",
    source_id: "28",
    version: "73",
    title: "申请规定",
    owner: "当前项目",
    preview: "",
    ...overrides,
  };
}

function message(overrides: Partial<Message> = {}): Message {
  return {
    id: 802,
    role: "assistant",
    request_id: "turn-1",
    content: "申请条件见规定第一条。[1] 你此前记录了申请时间。[2]",
    answer_status: "answered",
    reason_code: "OK",
    created_at: "2026-12-30T08:00:00Z",
    citations: [],
    feedback: null,
    ...overrides,
  };
}

const DOCUMENT_CITATION: Citation = {
  kind: "document",
  citation_id: 91,
  citation_no: 1,
  title: "申请规定",
  publisher: "教务处",
  version_no: 2,
  scope: "campus",
  locator_text: "第一条",
  accessible: true,
};
const SESSION_CITATION: Citation = {
  kind: "session",
  citation_id: "s-501-2",
  citation_no: 2,
  scope: "project",
  title: "会话资料",
  source_conversation_id: 31,
  source_message_id: 706,
  role: "user",
  locator_text: "会话消息",
  accessible: true,
};

function turnOk(input: { requestId: string; conversationId?: number; replayed?: boolean; masked?: boolean }): unknown {
  const assistant = input.masked
    ? message({ id: 802, request_id: input.requestId, content: "", citations: [], masked: true, mask_reason: "SOURCE_UNAVAILABLE" })
    : message({ id: 802, request_id: input.requestId, citations: [DOCUMENT_CITATION, SESSION_CITATION] });
  return {
    turn: {
      id: 501,
      conversation_id: input.conversationId ?? 36,
      project_id: 1,
      client_request_id: input.requestId,
      project_revision: 4,
      created_at: "2026-12-30T08:00:00Z",
    },
    user: message({
      id: 801,
      role: "user",
      request_id: input.requestId,
      content: "结合这两份资料说明申请条件。",
      answer_status: null,
      reason_code: "",
      citations: [],
    }),
    assistant,
    context: input.masked
      ? null
      : {
          sources: [
            { kind: "file", source_id: "28", version: "73", mode: "default", used: true },
            { kind: "pack", source_id: "p1", version: "d1", mode: "fixed", used: true },
          ],
        },
    replayed: input.replayed === true,
  };
}

/** 按 `METHOD path`（或仅 path）分派；未命中时返回项目 1 的默认数据。 */
function backend(overrides: Record<string, ApiHandler> = {}): ApiCall[] {
  const calls: ApiCall[] = [];
  mockedApi.mockImplementation((async (path: string, options: ApiOptions = {}) => {
    const method = (options.method || "GET").toUpperCase();
    calls.push({
      path,
      method,
      body: (options.body ?? {}) as Record<string, unknown>,
      headers: options.headers ?? {},
    });
    const handler = overrides[`${method} ${path}`] ?? overrides[path];
    if (handler) return handler(options);
    if (path === "/conversations?project_id=1") return { items: [projectConversation()] };
    if (path === "/projects/1/sources") return { project_id: 1, revision: 4, items: [PROJECT_SOURCE] };
    if (/\/conversations\/\d+\/messages\?project_id=1$/.test(path)) return { items: [] };
    return { items: [] };
  }) as never);
  return calls;
}

function callsTo(calls: ApiCall[], path: string): ApiCall[] {
  return calls.filter((call) => call.path === path);
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function settle(): Promise<void> {
  for (let i = 0; i < 6; i += 1) await flushPromises();
}

const wrappers: ReturnType<typeof mount>[] = [];
let pinia = createPinia();

async function mountProject(initialPath: string): Promise<{ wrapper: ReturnType<typeof mount>; router: Router }> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/assistant", name: "assistant", component: AssistantPage },
      { path: "/assistant/:id", name: "assistant-detail", component: AssistantPage },
      { path: "/p/:projectId", name: "project-home", component: AssistantPage },
      { path: "/p/:projectId/c/:id", name: "project-conversation", component: AssistantPage },
      { path: "/settings/:tab", name: "settings", component: { template: "<div />" } },
      { path: "/library", name: "library", component: { template: "<div />" } },
    ],
  });
  await router.push(initialPath);
  await router.isReady();
  const wrapper = mount(AssistantPage, {
    global: {
      plugins: [router, pinia],
      stubs: { SourceDrawer: true, AgentPreview: true, "el-dialog": true },
    },
  });
  wrappers.push(wrapper);
  await settle();
  return { wrapper, router };
}

async function submit(wrapper: ReturnType<typeof mount>, text: string): Promise<void> {
  await wrapper.find("textarea.composer-input").setValue(text);
  await wrapper.find("form.composer").trigger("submit");
  await settle();
}

beforeEach(() => {
  pinia = createPinia();
  setActivePinia(pinia);
  mockedApi.mockReset();
  requestSeq = 0;
  localStorage.clear();
  const auth = useAuth();
  auth.workspaceId = "ws-1";
  auth.generation = 1;
  auth.profileGen = 1;
  isOnlineRef.value = true;
});

afterEach(() => {
  while (wrappers.length > 0) wrappers.pop()?.unmount();
  delete (window as { __TAURI__?: unknown }).__TAURI__;
  Object.defineProperty(navigator, "onLine", { value: true, configurable: true });
  isOnlineRef.value = true;
});

const TURN_PATH = "/conversations/36/turns?project_id=1";
const QUESTION = "结合这两份资料说明申请条件。";

describe("F02-03 T14 · per_turn 在线发送与对账", () => {
  it("submits the final list to /turns, reconciles by message ID, clears only this-turn selections, and keeps string citations", async () => {
    const calls = backend({
      [`POST ${TURN_PATH}`]: (options) => {
        const body = options.body as { client_request_id: string };
        return turnOk({ requestId: body.client_request_id });
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ kind: "session", source_id: "31", version: "2026-12-29T08:00:00Z", title: "上次会话" }), "turn");
    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1", title: "奖学金知识包" }), "session");

    const { wrapper, router } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);

    const turnCalls = callsTo(calls, TURN_PATH);
    expect(turnCalls).toHaveLength(1);
    expect(turnCalls[0].body).toEqual({
      client_request_id: "turn-1",
      content: QUESTION,
      expected_revision: 4,
      sources: [
        { kind: "session", source_id: "31", version: "2026-12-29T08:00:00Z", mode: "default" },
        { kind: "pack", source_id: "p1", version: "d1", mode: "fixed" },
        { kind: "file", source_id: "28", version: "73", mode: "default" },
      ],
    });
    expect(turnCalls[0].body).not.toHaveProperty("only_selected");
    // 旧五入口与 Agent 不得被逐轮发送调用
    expect(calls.some((call) => call.method === "POST" && /\/messages(\?|$)/.test(call.path))).toBe(false);
    expect(calls.some((call) => call.path.startsWith("/agent/"))).toBe(false);

    expect(wrapper.findAll(".message.user")).toHaveLength(1);
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
    expect(wrapper.text()).toContain("申请条件见规定第一条");
    expect((wrapper.find("textarea.composer-input").element as HTMLTextAreaElement).value).toBe("");

    // 成功后只清除本轮选择；会话固定与项目默认保留
    expect(store.itemsFor(1, 36).map((item) => `${item.source_id}:${item.state}`)).toEqual([
      "p1:session",
      "28:project",
    ]);

    // 会话引用：固定标题、无版本号；点击后以字符串编号打开来源面板
    const chips = wrapper.findAll(".citation-chip");
    expect(chips).toHaveLength(2);
    expect(chips[1].text()).toContain("会话资料");
    expect(chips[1].text()).not.toContain("v");
    await chips[1].trigger("click");
    await settle();
    expect(router.currentRoute.value.query.citation).toBe("s-501-2");
    const drawer = wrapper.find("source-drawer-stub");
    expect(Object.values(drawer.attributes())).toEqual(expect.arrayContaining(["s-501-2", "1"]));
  });

  it("creates an online scope=project conversation for a new project chat, migrates the temp slot, then sends", async () => {
    const calls = backend({
      "POST /conversations": () => projectConversation({ id: 40, title: QUESTION }),
      "POST /conversations/40/turns?project_id=1": (options) => {
        const body = options.body as { client_request_id: string };
        return turnOk({ requestId: body.client_request_id, conversationId: 40 });
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, null, option({ kind: "pack", source_id: "p1", version: "d1", title: "奖学金知识包" }), "session");

    const { wrapper, router } = await mountProject("/p/1");
    await submit(wrapper, QUESTION);

    const create = callsTo(calls, "/conversations").filter((call) => call.method === "POST");
    expect(create).toHaveLength(1);
    expect(create[0].body).toEqual({
      project_id: 1,
      context_mode: "per_turn",
      scope: "project",
      title: QUESTION,
    });
    const turnCalls = callsTo(calls, "/conversations/40/turns?project_id=1");
    expect(turnCalls).toHaveLength(1);
    expect(turnCalls[0].body.sources).toEqual([
      { kind: "pack", source_id: "p1", version: "d1", mode: "fixed" },
      { kind: "file", source_id: "28", version: "73", mode: "default" },
    ]);
    expect(router.currentRoute.value.path).toBe("/p/1/c/40");
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
  });

  it("accepts a masked 200 as success: shows the mask notice and no citations", async () => {
    backend({
      [`POST ${TURN_PATH}`]: (options) => {
        const body = options.body as { client_request_id: string };
        return turnOk({ requestId: body.client_request_id, masked: true });
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);

    expect(wrapper.findAll(".message.user")).toHaveLength(1);
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
    expect(wrapper.find('[data-testid="message-masked-notice"]').text()).toContain("原回答依据已失效");
    expect(wrapper.findAll(".citation-chip")).toHaveLength(0);
  });

  it("network-unknown keeps the original request ID; the same-text retry replays without duplicating messages", async () => {
    let turnCount = 0;
    const calls = backend({
      [`POST ${TURN_PATH}`]: (options) => {
        turnCount += 1;
        const body = options.body as { client_request_id: string };
        if (turnCount === 1) throw new ApiError("NETWORK_ERROR", "网络已断开", 0);
        return turnOk({ requestId: body.client_request_id, replayed: true });
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);

    expect(wrapper.find('[data-testid="turn-unknown-banner"]').exists()).toBe(true);
    expect(wrapper.findAll(".message.user")).toHaveLength(0);
    expect((wrapper.find("textarea.composer-input").element as HTMLTextAreaElement).value).toBe(QUESTION);
    expect(store.itemsFor(1, 36).map((item) => item.state)).toEqual(["project"]);

    // 普通重试：必须复用原请求号与原业务输入
    await wrapper.find("form.composer").trigger("submit");
    await settle();

    const turnCalls = callsTo(calls, TURN_PATH);
    expect(turnCalls).toHaveLength(2);
    expect(turnCalls[1].body).toEqual(turnCalls[0].body);
    expect(wrapper.find('[data-testid="turn-unknown-banner"]').exists()).toBe(false);
    expect(wrapper.findAll(".message.user")).toHaveLength(1);
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
    expect(wrapper.find('[data-testid="project-turn-notice"]').text()).toContain("已按原请求号对账");
  });

  it("MUTATION_IN_PROGRESS keeps the original ID; explicit abandon then allows an independent new turn", async () => {
    const bodies: Record<string, unknown>[] = [];
    const calls = backend({
      [`POST ${TURN_PATH}`]: (options) => {
        bodies.push(options.body as Record<string, unknown>);
        if (bodies.length === 1) throw new ApiError("MUTATION_IN_PROGRESS", "仍在处理", 409);
        return turnOk({ requestId: String(bodies[bodies.length - 1].client_request_id) });
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    expect(wrapper.find('[data-testid="turn-unknown-banner"]').exists()).toBe(true);

    await wrapper.find('[data-testid="turn-abandon-btn"]').trigger("click");
    await settle();
    expect(wrapper.find('[data-testid="turn-unknown-banner"]').exists()).toBe(false);

    await submit(wrapper, "另一个问题");
    const turnCalls = callsTo(calls, TURN_PATH);
    expect(turnCalls).toHaveLength(2);
    expect(turnCalls[1].body.client_request_id).not.toBe(turnCalls[0].body.client_request_id);
    expect(wrapper.findAll(".message.user")).toHaveLength(1);
  });

  it("deterministic rejection keeps the draft and selections; the corrected resend uses a new request ID", async () => {
    let turnCount = 0;
    const calls = backend({
      [`POST ${TURN_PATH}`]: (options) => {
        turnCount += 1;
        if (turnCount === 1) throw new ApiError("CONTEXT_REQUIRED", "需要资料", 422);
        return turnOk({ requestId: String((options.body as { client_request_id: string }).client_request_id) });
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1" }), "turn");

    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);

    expect(wrapper.find(".composer-error").text()).toContain("本轮没有可用资料");
    expect((wrapper.find("textarea.composer-input").element as HTMLTextAreaElement).value).toBe(QUESTION);
    expect(wrapper.find('[data-testid="turn-unknown-banner"]').exists()).toBe(false);
    expect(store.itemsFor(1, 36).map((item) => `${item.source_id}:${item.state}`)).toEqual(["p1:turn", "28:project"]);
    expect(wrapper.findAll(".message")).toHaveLength(0);

    await submit(wrapper, QUESTION);
    const turnCalls = callsTo(calls, TURN_PATH);
    expect(turnCalls).toHaveLength(2);
    expect(turnCalls[1].body.client_request_id).not.toBe(turnCalls[0].body.client_request_id);
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
  });

  it("forbids sending while the source list is degraded or no valid revision is available", async () => {
    const calls = backend({
      "GET /projects/1/sources": () => {
        throw new ApiError("INTERNAL_ERROR", "来源读取失败", 500);
      },
    });
    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);

    expect(callsTo(calls, TURN_PATH)).toHaveLength(0);
    expect(wrapper.find(".composer-error").text()).toContain("草稿");
    expect((wrapper.find("textarea.composer-input").element as HTMLTextAreaElement).value).toBe(QUESTION);
    expect(wrapper.findAll(".message")).toHaveLength(0);
  });
});

describe("F02-03 T14 · 切换、迟到响应与草稿", () => {
  it("a late turn response after switching conversations never writes into the current view", async () => {
    const late = deferred<unknown>();
    const calls = backend({
      [`POST ${TURN_PATH}`]: () => late.promise,
      "GET /conversations/37/messages?project_id=1": () => ({
        items: [message({ id: 900, content: "会话37的回答", citations: [] })],
      }),
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1" }), "turn");
    await store.toggleOption(1, 36, option({ kind: "session", source_id: "31", version: "t1" }), "session");

    const { wrapper, router } = await mountProject("/p/1/c/36");
    await wrapper.find("textarea.composer-input").setValue(QUESTION);
    await wrapper.find("form.composer").trigger("submit");
    await settle();
    expect(callsTo(calls, TURN_PATH)).toHaveLength(1);

    await router.push("/p/1/c/37");
    await settle();
    expect(wrapper.text()).toContain("会话37的回答");

    late.resolve(turnOk({ requestId: "turn-1" }));
    await settle();

    expect(wrapper.text()).not.toContain("申请条件见规定第一条");
    expect(wrapper.findAll(".message.user")).toHaveLength(0);
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
    // 该会话槽的已提交本轮选择被清掉；会话固定与项目默认保留；另一会话只有项目默认
    expect(store.itemsFor(1, 36).map((item) => `${item.source_id}:${item.state}`)).toEqual([
      "31:session",
      "28:project",
    ]);
    expect(store.itemsFor(1, 37).map((item) => `${item.source_id}:${item.state}`)).toEqual(["28:project"]);
  });

  it("keeps drafts and selections per conversation in the same project", async () => {
    backend();
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1" }), "turn");
    await store.toggleOption(1, 37, option({ kind: "session", source_id: "31", version: "t1" }), "turn");

    const { wrapper, router } = await mountProject("/p/1/c/36");
    const textarea = wrapper.find("textarea.composer-input");
    await textarea.setValue("会话36草稿");

    await router.push("/p/1/c/37");
    await settle();
    expect((textarea.element as HTMLTextAreaElement).value).toBe("");
    expect(store.itemsFor(1, 37).map((item) => `${item.source_id}:${item.state}`)).toEqual([
      "31:turn",
      "28:project",
    ]);
    await textarea.setValue("会话37草稿");

    await router.push("/p/1/c/36");
    await settle();
    expect((textarea.element as HTMLTextAreaElement).value).toBe("会话36草稿");
    expect(store.itemsFor(1, 36).map((item) => `${item.source_id}:${item.state}`)).toEqual([
      "p1:turn",
      "28:project",
    ]);
  });

  it("clears turn selections, pins, pending reconciliation and drafts when the workspace generation changes", async () => {
    backend({
      [`POST ${TURN_PATH}`]: () => {
        throw new ApiError("NETWORK_ERROR", "网络已断开", 0);
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1" }), "turn");
    await store.toggleOption(1, 36, option({ kind: "session", source_id: "31", version: "t1" }), "session");

    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    expect(wrapper.find('[data-testid="turn-unknown-banner"]').exists()).toBe(true);

    useAuth().generation = 2;
    await nextTick();
    await settle();

    expect(wrapper.find('[data-testid="turn-unknown-banner"]').exists()).toBe(false);
    expect(store.turnItems).toEqual({});
    expect(store.sessionPins).toEqual({});
    expect(store.onlySelectedBySlot).toEqual({});
    expect(store.optionCache).toEqual({});
    expect((wrapper.find("textarea.composer-input").element as HTMLTextAreaElement).value).toBe("");
  });
});

describe("F02-03 T14 · 离线与模式未知", () => {
  it("refuses per_turn while offline in the browser: no BM25, no old entries, no offline queue, draft kept", async () => {
    const calls = backend();
    Object.defineProperty(navigator, "onLine", { value: false, configurable: true });
    isOnlineRef.value = false;
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper } = await mountProject("/p/1");
    await submit(wrapper, QUESTION);

    expect(calls.filter((call) => call.method !== "GET")).toHaveLength(0);
    expect(wrapper.find(".composer-error").text()).toContain("按轮发送需要联网");
    expect((wrapper.find("textarea.composer-input").element as HTMLTextAreaElement).value).toBe(QUESTION);
    expect(wrapper.find('[data-testid="offline-memory-answer"]').exists()).toBe(false);
    expect(wrapper.findAll(".message")).toHaveLength(0);
    expect(store.itemsFor(1, null).map((item) => item.state)).toEqual(["project"]);
  });

  it("refuses per_turn while offline on desktop: the local gateway and BM25 paths are not entered", async () => {
    const invoke = vi.fn(async () => ({}));
    (window as { __TAURI__?: unknown }).__TAURI__ = { core: { invoke } };
    const calls = backend();
    Object.defineProperty(navigator, "onLine", { value: false, configurable: true });
    isOnlineRef.value = false;
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper } = await mountProject("/p/1");
    await submit(wrapper, QUESTION);

    expect(calls.filter((call) => call.method !== "GET")).toHaveLength(0);
    expect(invoke).not.toHaveBeenCalled();
    expect(wrapper.find('[data-testid="assistant-offline-banner"]').text()).toContain("不会进入本地检索或离线队列");
    expect(wrapper.find(".composer-error").text()).toContain("按轮发送需要联网");
    expect(wrapper.find('[data-testid="offline-memory-answer"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="local-gateway-streaming-draft"]').exists()).toBe(false);
  });

  it("refuses when the conversation mode cannot be confirmed (scope=project without context_mode)", async () => {
    const calls = backend({
      "/conversations?project_id=1": () => ({
        items: [{ ...projectConversation(), context_mode: undefined }],
      }),
    });
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);

    expect(wrapper.find(".composer-error").text()).toContain("无法确认会话模式");
    expect((wrapper.find("textarea.composer-input").element as HTMLTextAreaElement).value).toBe(QUESTION);
    expect(calls.some((call) => call.method === "POST")).toBe(false);
    expect(wrapper.findAll(".message")).toHaveLength(0);
  });
});

describe("F02-03 T14 · REVISION_CONFLICT 刷新与确认", () => {
  it("refreshes sources and candidates, requires an explicit choice, PUTs the confirmed list with the latest revision, then sends a new turn", async () => {
    let sourcesReads = 0;
    let turnCount = 0;
    const calls = backend({
      "GET /projects/1/sources": () => {
        sourcesReads += 1;
        // 刷新时过期 default 已被后端隐藏
        return sourcesReads === 1
          ? { project_id: 1, revision: 4, items: [PROJECT_SOURCE] }
          : { project_id: 1, revision: 5, items: [] };
      },
      "GET /projects/1/context-options?limit=100": () => ({
        items: [option({ version: "74", title: "申请规定 v2" })],
        next_cursor: null,
      }),
      "PUT /projects/1/sources": () => ({
        project_id: 1,
        revision: 6,
        items: [{ ...PROJECT_SOURCE, version: "74", title: "申请规定 v2" }],
      }),
      [`POST ${TURN_PATH}`]: (options) => {
        turnCount += 1;
        if (turnCount === 1) throw new ApiError("REVISION_CONFLICT", "项目版本已变化", 409);
        return turnOk({ requestId: String((options.body as { client_request_id: string }).client_request_id) });
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);

    // 刷新结果逐项展示；未确认前不自动换版本、不自动发第二轮
    expect(callsTo(calls, TURN_PATH)).toHaveLength(1);
    expect(wrapper.find('[data-testid="turn-refresh-item-file:28"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="turn-refresh-item-file:28"]').attributes("data-state")).toBe("updated");
    const confirmSend = wrapper.find('[data-testid="turn-refresh-confirm-send"]');
    expect((confirmSend.element as HTMLButtonElement).disabled).toBe(true);
    // 过期 default 意向在 GET 时被后端隐藏；前端不自动替换版本，也没有任何 PUT
    expect(store.sources).toEqual([]);
    expect(callsTo(calls, "/projects/1/sources").filter((call) => call.method === "PUT")).toHaveLength(0);
    expect(wrapper.find('[data-testid="turn-refresh-item-file:28"]').text()).toContain("v73 → v74");

    // 发送仍被禁止
    await submit(wrapper, QUESTION);
    expect(callsTo(calls, TURN_PATH)).toHaveLength(1);
    expect(wrapper.find(".composer-error").text()).toContain("确认处理方式");

    await wrapper.find('[data-testid="turn-refresh-choice-file:28-update"]').trigger("click");
    await nextTick();
    expect((confirmSend.element as HTMLButtonElement).disabled).toBe(false);
    await confirmSend.trigger("click");
    await settle();

    const puts = callsTo(calls, "/projects/1/sources").filter((call) => call.method === "PUT");
    expect(puts).toHaveLength(1);
    expect(puts[0].body).toEqual({
      expected_revision: 5,
      sources: [{ kind: "file", source_id: "28", version: "74", mode: "default" }],
    });
    const turnCalls = callsTo(calls, TURN_PATH);
    expect(turnCalls).toHaveLength(2);
    expect(turnCalls[1].body.expected_revision).toBe(6);
    expect(turnCalls[1].body.sources).toEqual([
      { kind: "file", source_id: "28", version: "74", mode: "default" },
    ]);
    expect(turnCalls[1].body.client_request_id).not.toBe(turnCalls[0].body.client_request_id);
    expect(wrapper.find('[data-testid="turn-refresh-panel"]').exists()).toBe(false);
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
  });

  it("keeps sending forbidden when the refresh itself fails and never falls back to full-library retrieval", async () => {
    const calls = backend({
      "GET /projects/1/context-options?limit=100": () => {
        throw new ApiError("INTERNAL_ERROR", "候选不可用", 500);
      },
      [`POST ${TURN_PATH}`]: () => {
        throw new ApiError("SOURCE_UNAVAILABLE", "来源版本已变化", 409);
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1" }), "turn");

    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);

    expect(wrapper.find('[data-testid="turn-refresh-error"]').text()).toContain("资料刷新失败");
    expect(callsTo(calls, TURN_PATH)).toHaveLength(1);
    expect(store.itemsFor(1, 36).map((item) => `${item.source_id}:${item.state}`)).toEqual(["p1:turn"]);
    expect((wrapper.find("textarea.composer-input").element as HTMLTextAreaElement).value).toBe(QUESTION);
  });
});

describe("F02-03 O-001 / O-002 · 项目参数", () => {
  it("feedback on a per_turn answer carries the verified project_id", async () => {
    const calls = backend({
      "GET /conversations/36/messages?project_id=1": () => ({ items: [message({ id: 802, citations: [] })] }),
      "POST /messages/802/feedback?project_id=1": () => ({
        ok: true,
        feedback: { id: 1, rating: "up", status: "pending" },
      }),
    });
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper } = await mountProject("/p/1/c/36");
    await wrapper.find('[aria-label="回答有帮助"]').trigger("click");
    await settle();

    const feedback = callsTo(calls, "/messages/802/feedback?project_id=1");
    expect(feedback).toHaveLength(1);
    expect(feedback[0].body).toEqual({ rating: "up" });
  });

  it("legacy conversations keep the original paths without project_id", async () => {
    const calls = backend({
      "/conversations": () => ({ items: [{ id: 10, scope: "campus", title: "旧会话", created_at: "", last_message_at: "", message_count: 1 }] }),
      "POST /conversations": () => ({ id: 10, scope: "campus", title: "新会话", created_at: "", last_message_at: "", message_count: 0 }),
      "/conversations/10/messages": (options) =>
        options.method === "POST"
          ? {
              user: message({ id: 300, role: "user", content: "问题", answer_status: null, reason_code: "", citations: [] }),
              assistant: message({ id: 301, content: "回答", citations: [] }),
            }
          : { items: [] },
    });
    const { wrapper } = await mountProject("/assistant");
    await submit(wrapper, "问题");

    expect(callsTo(calls, "/conversations/10/messages").some((call) => call.method === "POST")).toBe(true);
    expect(calls.some((call) => call.path.includes("project_id"))).toBe(false);
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
  });
});
