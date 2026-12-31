/**
 * F02-03（0017）§8 T14 前端用例：
 * 工作区 / 项目切换、同项目不同会话、离线桌面、迟到响应、草稿与请求 ID 对账。
 * 另含 Foxtrot 复核修订（P0-1、P1-1~4、P2-1~4）的回归用例。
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
let idemSeq = 0;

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
    newIdempotencyKey: () => `idem-${++idemSeq}`,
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
    // 键可以 `METHOD path`、仅 path，或以 `*` 结尾的前缀
    const key = `${method} ${path}`;
    const prefix = Object.keys(overrides).find((candidate) => candidate.endsWith("*") && key.startsWith(candidate.slice(0, -1)));
    const handler = overrides[key] ?? overrides[path] ?? (prefix ? overrides[prefix] : undefined);
    if (handler) return handler(options);
    if (path === "/conversations?project_id=1") return { items: [projectConversation()] };
    if (path === "/conversations?project_id=2") return { items: [projectConversation({ id: 50, project_id: 2 })] };
    if (path === "/projects/2/sources") return { project_id: 2, revision: 2, items: [PROJECT_2_SOURCE] };
    if (path.startsWith("/projects/2/context-options")) return { items: [], next_cursor: null };
    if (path === "/projects/1/sources") return { project_id: 1, revision: 4, items: [PROJECT_SOURCE] };
    if (path.startsWith("/projects/1/context-options")) return { items: [], next_cursor: null };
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

/** 提交后只等微任务：请求仍在途时返回，便于测试在响应到达前切换视图。 */
async function submitInFlight(wrapper: ReturnType<typeof mount>, text: string): Promise<void> {
  await wrapper.find("textarea.composer-input").setValue(text);
  await wrapper.find("form.composer").trigger("submit");
  await flushPromises();
  await flushPromises();
}

async function submit(wrapper: ReturnType<typeof mount>, text: string): Promise<void> {
  await submitInFlight(wrapper, text);
  await settle();
}

function textareaValue(wrapper: ReturnType<typeof mount>): string {
  return (wrapper.find("textarea.composer-input").element as HTMLTextAreaElement).value;
}

function idemKeys(calls: ApiCall[]): string[] {
  return calls.filter((call) => call.method === "POST" && call.path === "/conversations").map((call) => call.headers["X-Idempotency-Key"]);
}

const PROJECT_2_SOURCE: ProjectSource = { kind: "file", source_id: "55", version: "9", mode: "default", title: "项目2资料" };

beforeEach(() => {
  pinia = createPinia();
  setActivePinia(pinia);
  mockedApi.mockReset();
  requestSeq = 0;
  idemSeq = 0;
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
/** 刷新时按 kinds + 分页取全量候选的首页路径。 */
const OPTIONS_ALL = "/projects/1/context-options?kinds=file%2Cpack%2Csession&limit=100";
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
      [`GET ${OPTIONS_ALL}`]: () => ({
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
      [`GET ${OPTIONS_ALL}`]: () => {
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

describe("F02-03 复核修订 · P0-1 发送前置切换不丢正文", () => {
  it("keeps a new draft starting with the submitted text while creating a conversation", async () => {
    const creating = deferred<unknown>();
    backend({
      "POST /conversations": () => creating.promise,
      "POST /conversations/40/turns?project_id=1": () => turnOk({ requestId: "turn-1", conversationId: 40 }),
    });
    await useProjects().loadProjectData(1);
    const { wrapper } = await mountProject("/p/1");
    await submitInFlight(wrapper, QUESTION);
    await wrapper.find("textarea.composer-input").setValue(QUESTION + "请给出例子。");
    creating.resolve(projectConversation({ id: 40 }));
    await settle();
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
    expect(textareaValue(wrapper)).toBe(QUESTION + "请给出例子。");
  });

  it("keeps new input with the creating conversation and restores the destination's own draft immediately", async () => {
    const creating = deferred<unknown>();
    const calls = backend({ "POST /conversations": () => creating.promise });
    const store = useProjects();
    await store.loadProjectData(1);
    store.setDraftFor(store.slotKey(1, 37), "会话37的草稿");
    const { wrapper, router } = await mountProject("/p/1");
    await submitInFlight(wrapper, QUESTION);
    await wrapper.find("textarea.composer-input").setValue("下一问");

    await router.push("/p/1/c/37");
    await settle();
    expect(textareaValue(wrapper)).toBe("会话37的草稿");
    creating.resolve(projectConversation({ id: 40 }));
    await settle();

    expect(textareaValue(wrapper)).toBe("会话37的草稿");
    expect(store.draftFor(store.slotKey(1, 40))).toBe(QUESTION + "\n下一问");
    expect(calls.some((call) => call.path.includes("/turns"))).toBe(false);
  });

  it("keeps the submitted text in the created conversation slot when the user switches away while the conversation is being created", async () => {
    const creating = deferred<unknown>();
    const calls = backend({
      "POST /conversations": () => creating.promise,
      "POST /conversations/40/turns?project_id=1": (options) =>
        turnOk({
          requestId: String((options.body as { client_request_id: string }).client_request_id),
          conversationId: 40,
        }),
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, null, option({ kind: "pack", source_id: "p1", version: "d1" }), "turn");

    const { wrapper, router } = await mountProject("/p/1");
    await submitInFlight(wrapper, QUESTION);
    expect(idemKeys(calls)).toHaveLength(1);

    // 创建在途时切到另一个会话
    await router.push("/p/1/c/37");
    await settle();
    creating.resolve(projectConversation({ id: 40, title: QUESTION }));
    await settle();

    // 没有发出 /turns；当前视图没有乐观消息，也没有被写入正文
    expect(calls.filter((call) => call.path.includes("/turns"))).toHaveLength(0);
    expect(wrapper.findAll(".message")).toHaveLength(0);
    expect(textareaValue(wrapper)).toBe("");
    expect(router.currentRoute.value.path).toBe("/p/1/c/37");
    // 正文与临时槽选择都留在新建的会话槽里
    expect(store.draftFor(store.slotKey(1, 40))).toBe(QUESTION);
    expect(store.itemsFor(1, 40).map((item) => `${item.source_id}:${item.state}`)).toEqual(["p1:turn", "28:project"]);
    expect(store.sessions.some((c) => c.id === 40)).toBe(true);

    await router.push("/p/1/c/40");
    await settle();
    expect(textareaValue(wrapper)).toBe(QUESTION);
  });

  it("returns the text to the origin conversation when a pending project-default write delays the send and the user switches away", async () => {
    const writing = deferred<unknown>();
    const calls = backend({ "PUT /projects/1/sources": () => writing.promise });
    const store = useProjects();
    await store.loadProjectData(1);
    void store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1" }), "project");
    await settle();
    expect(callsTo(calls, "/projects/1/sources").filter((call) => call.method === "PUT")).toHaveLength(1);

    const { wrapper, router } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    expect(calls.filter((call) => call.path.includes("/turns"))).toHaveLength(0);

    await router.push("/p/1/c/37");
    await settle();
    writing.resolve({
      project_id: 1,
      revision: 5,
      items: [{ kind: "pack", source_id: "p1", version: "d1", mode: "default", title: "奖学金知识包" }],
    });
    await settle();

    expect(calls.filter((call) => call.path.includes("/turns"))).toHaveLength(0);
    expect(textareaValue(wrapper)).toBe("");
    expect(store.draftFor(store.slotKey(1, 36))).toBe(QUESTION);

    await router.push("/p/1/c/36");
    await settle();
    expect(textareaValue(wrapper)).toBe(QUESTION);
  });
});

describe("F02-03 复核修订 · P1-1 刷新面板离开期间完成", () => {
  function refreshBackend(refreshing: { promise: Promise<unknown> }) {
    let sourcesReads = 0;
    return backend({
      "GET /projects/1/sources": () => {
        sourcesReads += 1;
        return sourcesReads === 1
          ? { project_id: 1, revision: 4, items: [PROJECT_SOURCE] }
          : { project_id: 1, revision: 5, items: [] };
      },
      [`GET ${OPTIONS_ALL}`]: () => refreshing.promise,
      [`POST ${TURN_PATH}`]: () => {
        throw new ApiError("REVISION_CONFLICT", "项目版本已变化", 409);
      },
    });
  }

  it("updates a busy panel when the user returns before the candidates arrive", async () => {
    const refreshing = deferred<unknown>();
    refreshBackend(refreshing);
    await useProjects().loadProjectData(1);
    const { wrapper, router } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    await router.push("/p/1/c/37");
    await settle();
    await router.push("/p/1/c/36");
    await settle();
    expect(wrapper.find('[data-testid="turn-refresh-loading"]').exists()).toBe(true);

    refreshing.resolve({ items: [], next_cursor: null });
    await settle();
    expect(wrapper.find('[data-testid="turn-refresh-loading"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="turn-refresh-item-file:28"]').attributes("data-state")).toBe("missing");
    expect(wrapper.get('[data-testid="turn-refresh-confirm"]').attributes("disabled")).toBeUndefined();
  });

  it("lands the refresh result on the origin conversation when it completes while the user is away", async () => {
    const refreshing = deferred<unknown>();
    const calls = refreshBackend(refreshing);
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper, router } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    expect(wrapper.find('[data-testid="turn-refresh-loading"]').exists()).toBe(true);

    await router.push("/p/1/c/37");
    await settle();
    refreshing.resolve({ items: [option({ version: "74", title: "申请规定 v2" })], next_cursor: null });
    await settle();

    await router.push("/p/1/c/36");
    await settle();
    // 不停在 busy：结果按槽落盘，回到原会话即可继续确认
    expect(wrapper.find('[data-testid="turn-refresh-loading"]').exists()).toBe(false);
    const item = wrapper.find('[data-testid="turn-refresh-item-file:28"]');
    expect(item.exists()).toBe(true);
    expect(item.attributes("data-state")).toBe("updated");
    const confirm = wrapper.find('[data-testid="turn-refresh-confirm"]');
    expect((confirm.element as HTMLButtonElement).disabled).toBe(true);
    await wrapper.find('[data-testid="turn-refresh-choice-file:28-update"]').trigger("click");
    await nextTick();
    expect((confirm.element as HTMLButtonElement).disabled).toBe(false);

    // 别的会话不受影响
    await router.push("/p/1/c/37");
    await settle();
    expect(wrapper.find('[data-testid="turn-refresh-panel"]').exists()).toBe(false);
    expect(callsTo(calls, TURN_PATH)).toHaveLength(1);
  });

  it("shows a retryable error instead of staying busy when the refresh fails while the user is away", async () => {
    const refreshing = deferred<unknown>();
    const calls = refreshBackend(refreshing);
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper, router } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    expect(wrapper.find('[data-testid="turn-refresh-loading"]').exists()).toBe(true);

    await router.push("/p/1/c/37");
    await settle();
    refreshing.reject(new ApiError("INTERNAL_ERROR", "候选不可用", 500));
    await settle();

    await router.push("/p/1/c/36");
    await settle();
    expect(wrapper.find('[data-testid="turn-refresh-loading"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="turn-refresh-error"]').text()).toContain("资料刷新失败");
    expect(wrapper.find('[data-testid="turn-refresh-retry"]').exists()).toBe(true);
    expect((wrapper.find('[data-testid="turn-refresh-confirm"]').element as HTMLButtonElement).disabled).toBe(true);

    // 发送仍然禁止，且不回退全库检索
    await submit(wrapper, QUESTION);
    expect(callsTo(calls, TURN_PATH)).toHaveLength(1);
    expect(wrapper.find(".composer-error").text()).toContain("确认处理方式");
  });
});

describe("F02-03 复核修订 · P1-2 代次变化作废在途逐轮", () => {
  it("does not add an old workspace's late creation or input to the new workspace", async () => {
    const creating = deferred<unknown>();
    const calls = backend({ "POST /conversations": () => creating.promise });
    const store = useProjects();
    await store.loadProjectData(1);
    const { wrapper } = await mountProject("/p/1");
    await submitInFlight(wrapper, QUESTION);
    await wrapper.find("textarea.composer-input").setValue("旧工作区新输入");
    useAuth().workspaceId = "ws-2";
    store.resetLocal();
    await store.loadProjectData(1);
    await settle();
    expect(textareaValue(wrapper)).toBe("");

    creating.resolve(projectConversation({ id: 40 }));
    await settle();
    expect(store.sessions.map((item) => item.id)).toEqual([36]);
    expect(store.draftFor(store.slotKey(1, 40))).toBe("");
    expect(calls.some((call) => call.path.includes("/turns"))).toBe(false);
  });

  it("discards an in-flight turn response that resolves after the workspace generation changed", async () => {
    const late = deferred<unknown>();
    const calls = backend({ [`POST ${TURN_PATH}`]: () => late.promise });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1" }), "turn");

    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    expect(callsTo(calls, TURN_PATH)).toHaveLength(1);

    useAuth().generation = 2;
    await nextTick();
    await settle();
    expect(wrapper.find(".pending").exists()).toBe(false);

    late.resolve(turnOk({ requestId: "turn-1" }));
    await settle();

    // 旧代次的回答不得重新展示，也不得留下待对账或草稿
    expect(wrapper.text()).not.toContain("申请条件见规定第一条");
    expect(wrapper.findAll(".message")).toHaveLength(0);
    expect(wrapper.find('[data-testid="turn-unknown-banner"]').exists()).toBe(false);
    expect(textareaValue(wrapper)).toBe("");
    expect(callsTo(calls, TURN_PATH)).toHaveLength(1);
  });
});

describe("F02-03 复核修订 · P1-3 详情迟到不发错会话", () => {
  it("ignores a mode lookup from an earlier generation even on the same route", async () => {
    const late = deferred<unknown>();
    const calls = backend({
      "/conversations?project_id=1": () => ({ items: [] }),
      "/conversations/36?project_id=1": () => late.promise,
    });
    const store = useProjects();
    await store.loadProjectData(1);
    const { wrapper } = await mountProject("/p/1/c/36");
    await submitInFlight(wrapper, QUESTION);
    expect(callsTo(calls, "/conversations/36?project_id=1")).toHaveLength(1);
    useAuth().generation = 2;
    await settle();
    await wrapper.find("textarea.composer-input").setValue("新代次草稿");
    late.resolve({ conversation: projectConversation() });
    await settle();
    expect(calls.filter((call) => call.method === "POST")).toHaveLength(0);
    expect(textareaValue(wrapper)).toBe("新代次草稿");
    expect(wrapper.find(".composer-error").exists()).toBe(false);
  });

  it("drops a late conversation detail after switching conversations: nothing is sent", async () => {
    const late = deferred<unknown>();
    const calls = backend({
      "/conversations?project_id=1": () => ({ items: [projectConversation({ id: 37 })] }),
      "/conversations/36?project_id=1": () => late.promise,
      "/conversations/37/messages?project_id=1": () => { throw new ApiError("NOT_FOUND", "会话37不可用", 404); },
    });
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper, router } = await mountProject("/p/1/c/36");
    await submitInFlight(wrapper, QUESTION);
    expect(callsTo(calls, "/conversations/36?project_id=1")).toHaveLength(1);

    await router.push("/p/1/c/37");
    await settle();
    expect(wrapper.get(".composer-error").text()).toBe("会话37不可用");
    late.resolve({ conversation: projectConversation() });
    await settle();

    expect(calls.filter((call) => call.method === "POST")).toHaveLength(0);
    expect(wrapper.get(".composer-error").text()).toBe("会话37不可用");
    expect(textareaValue(wrapper)).toBe("");
    expect(store.draftFor(store.slotKey(1, 36))).toBe(QUESTION);
  });

  it("keeps the latest route and draft when a project list arrives after a second navigation", async () => {
    const late = deferred<unknown>();
    const calls = backend({
      "/conversations?project_id=2": () => late.promise,
      "/conversations/51?project_id=2": () => ({ conversation: projectConversation({ id: 51, project_id: 2 }) }),
    });
    const store = useProjects();
    await store.loadProjectData(1);
    const { wrapper, router } = await mountProject("/p/1/c/36");
    await router.push("/p/2/c/50");
    await settle();
    await router.push("/p/2/c/51");
    await settle();
    await wrapper.find("textarea.composer-input").setValue("会话51的草稿");
    late.resolve({ items: [projectConversation({ id: 50, project_id: 2 })] });
    await settle();
    expect(router.currentRoute.value.path).toBe("/p/2/c/51");
    expect(textareaValue(wrapper)).toBe("会话51的草稿");
    expect(callsTo(calls, "/conversations/50/messages?project_id=2")).toHaveLength(0);
  });

  it("drops a late conversation detail after switching projects: nothing is created or sent in the new project", async () => {
    const late = deferred<unknown>();
    const calls = backend({
      "/conversations?project_id=1": () => ({ items: [] }),
      "/conversations/36?project_id=1": () => late.promise,
    });
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper, router } = await mountProject("/p/1/c/36");
    await submitInFlight(wrapper, QUESTION);
    expect(callsTo(calls, "/conversations/36?project_id=1")).toHaveLength(1);

    await router.push("/p/2/c/50");
    await settle();
    late.resolve({ conversation: projectConversation() });
    await settle();

    expect(calls.filter((call) => call.method === "POST")).toHaveLength(0);
    expect(router.currentRoute.value.path).toBe("/p/2/c/50");
    expect(store.draftFor(store.slotKey(1, 36))).toBe(QUESTION);
  });
});

describe("F02-03 复核修订 · P1-4 同源多版本不静默合并", () => {
  it("refuses to send while two versions of one source are selected and submits the version the user picks", async () => {
    let reads = 0;
    const calls = backend({
      "GET /projects/1/sources": () => {
        reads += 1;
        return reads === 1
          ? { project_id: 1, revision: 3, items: [] }
          : { project_id: 1, revision: 4, items: [PROJECT_SOURCE] };
      },
      [`POST ${TURN_PATH}`]: (options) =>
        turnOk({ requestId: String((options.body as { client_request_id: string }).client_request_id) }),
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ version: "72", title: "申请规定 旧版" }), "session");
    // 另一个窗口把项目默认更新成 v73
    await store.reloadSources(1);

    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);

    expect(callsTo(calls, TURN_PATH)).toHaveLength(0);
    expect(wrapper.find(".composer-error").text()).toContain("多个版本");
    expect(textareaValue(wrapper)).toBe(QUESTION);
    expect(wrapper.find('[data-testid="context-version-conflicts"]').exists()).toBe(true);
    // fixed v72 不被项目默认 v73 静默覆盖
    expect(store.turnSources(1, 36)).toEqual([{ kind: "file", source_id: "28", version: "72", mode: "fixed" }]);

    await wrapper.find('[data-testid="context-version-file:28-73"]').trigger("click");
    await nextTick();
    expect(wrapper.find('[data-testid="context-version-conflicts"]').exists()).toBe(false);

    await submit(wrapper, QUESTION);
    const turnCalls = callsTo(calls, TURN_PATH);
    expect(turnCalls).toHaveLength(1);
    expect(turnCalls[0].body.sources).toEqual([{ kind: "file", source_id: "28", version: "73", mode: "default" }]);
  });
});

describe("F02-03 复核修订 · P2-1 / P2-2 / P2-3 / P2-4", () => {
  it("P2-1: drops the one-shot 加入本轮 mark of a submitted project default after a successful turn", async () => {
    const calls = backend({
      [`POST ${TURN_PATH}`]: (options) =>
        turnOk({ requestId: String((options.body as { client_request_id: string }).client_request_id) }),
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1" }), "session");
    store.setOnlySelected(1, true, 36);
    store.setDefaultIncluded(1, 36, "file:28", true);

    const { wrapper } = await mountProject("/p/1/c/36");
    expect(wrapper.find('[data-testid="context-final-count"]').text()).toContain("本轮将使用 2 项");
    await submit(wrapper, QUESTION);

    const turnCalls = callsTo(calls, TURN_PATH);
    expect(turnCalls).toHaveLength(1);
    expect(turnCalls[0].body.sources).toEqual([
      { kind: "pack", source_id: "p1", version: "d1", mode: "fixed" },
      { kind: "file", source_id: "28", version: "73", mode: "default" },
    ]);
    expect(store.isDefaultIncluded(1, 36, "file:28")).toBe(false);
    expect(wrapper.find('[data-testid="context-final-count"]').text()).toContain("本轮将使用 1 项");

    await submit(wrapper, "第二个问题");
    const again = callsTo(calls, TURN_PATH);
    expect(again).toHaveLength(2);
    expect(again[1].body.sources).toEqual([{ kind: "pack", source_id: "p1", version: "d1", mode: "fixed" }]);
  });

  it("P2-1: preserves a default explicitly added for the next turn while the first POST is pending", async () => {
    const pending = deferred<unknown>();
    const calls = backend({ [`POST ${TURN_PATH}`]: () => pending.promise });
    const store = useProjects();
    await store.loadProjectData(1);
    const { wrapper } = await mountProject("/p/1/c/36");
    await submitInFlight(wrapper, QUESTION);
    expect(callsTo(calls, TURN_PATH)).toHaveLength(1);
    store.setOnlySelected(1, true, 36);
    store.setDefaultIncluded(1, 36, "file:28", true);
    pending.resolve(turnOk({ requestId: "turn-1" }));
    await settle();
    expect(store.isDefaultIncluded(1, 36, "file:28")).toBe(true);
  });

  it("P2-2: finds a source beyond the first pages by title search before deciding it is withdrawn", async () => {
    let sourcesReads = 0;
    let fullPages = 0;
    let searches = 0;
    backend({
      "GET /projects/1/sources": () => {
        sourcesReads += 1;
        return sourcesReads === 1
          ? { project_id: 1, revision: 4, items: [PROJECT_SOURCE] }
          : { project_id: 1, revision: 5, items: [] };
      },
      "GET /projects/1/context-options?kinds=*": () => {
        fullPages += 1;
        return {
          items: [option({ source_id: `f${fullPages}`, version: "1", title: `其他资料 ${fullPages}` })],
          next_cursor: `c${fullPages}`,
        };
      },
      "GET /projects/1/context-options?q=*": () => {
        searches += 1;
        return { items: [option({ version: "74", title: "申请规定 v2" })], next_cursor: null };
      },
      [`POST ${TURN_PATH}`]: () => {
        throw new ApiError("REVISION_CONFLICT", "项目版本已变化", 409);
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);

    expect(fullPages).toBe(20);
    expect(searches).toBe(1);
    // 不是「只能移除」：按标题搜到新版，交给用户确认
    expect(wrapper.find('[data-testid="turn-refresh-item-file:28"]').attributes("data-state")).toBe("updated");
    expect(wrapper.find('[data-testid="turn-refresh-choice-file:28-update"]').exists()).toBe(true);
  });

  it("P2-3: keeps an uncertain creation key within its own workspace generation", async () => {
    const calls = backend({
      "POST /conversations": () => { throw new ApiError("INTERNAL_ERROR", "结果未知", 500); },
    });
    await useProjects().loadProjectData(1);
    const { wrapper } = await mountProject("/p/1");
    await submit(wrapper, QUESTION);
    await submit(wrapper, QUESTION);
    useAuth().generation = 2;
    await settle();
    await submit(wrapper, QUESTION);
    const keys = idemKeys(calls);
    expect(keys).toHaveLength(3);
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).not.toBe(keys[1]);
  });

  it("P2-3: reuses the same creation key after a network TypeError and uses a new one only after a deterministic rejection", async () => {
    let creates = 0;
    const calls = backend({
      "POST /conversations": () => {
        creates += 1;
        if (creates === 1) throw new TypeError("Failed to fetch");
        if (creates === 2) throw new ApiError("VALIDATION_ERROR", "标题无效", 422);
        return projectConversation({ id: 40, title: QUESTION });
      },
      "POST /conversations/40/turns?project_id=1": (options) =>
        turnOk({
          requestId: String((options.body as { client_request_id: string }).client_request_id),
          conversationId: 40,
        }),
    });
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper } = await mountProject("/p/1");
    await submit(wrapper, QUESTION);
    expect(wrapper.find(".composer-error").text()).toContain("网络已断开");
    expect(textareaValue(wrapper)).toBe(QUESTION);

    await submit(wrapper, QUESTION);
    expect(wrapper.find(".composer-error").text()).toContain("标题无效");

    await submit(wrapper, QUESTION);
    const keys = idemKeys(calls);
    expect(keys).toHaveLength(3);
    expect(keys[1]).toBe(keys[0]); // 网络结果未知：同键重试，不重复建会话
    expect(keys[2]).not.toBe(keys[1]); // 确定性拒绝：换新键
    expect(callsTo(calls, "/conversations/40/turns?project_id=1")).toHaveLength(1);
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
  });

  it("P2-4: never offers a historical fixed pack after its membership changes", async () => {
    backend({
      "GET /projects/1/sources": () => ({ project_id: 1, revision: 4, items: [] }),
      [`GET ${OPTIONS_ALL}`]: () => ({
        items: [option({ kind: "pack", source_id: "p1", version: "d2" })], next_cursor: null,
      }),
      [`POST ${TURN_PATH}`]: () => { throw new ApiError("SOURCE_UNAVAILABLE", "来源版本已变化", 409); },
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1" }), "session");
    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    expect(wrapper.get('[data-testid="turn-refresh-item-pack:p1"]').attributes("data-state")).toBe("updated");
    expect(wrapper.find('[data-testid="turn-refresh-choice-pack:p1-keep"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="turn-refresh-choice-pack:p1-update"]').attributes("aria-checked")).toBe("false");
  });

  it("P2-4: never preselects keep on an updated fixed source and stops offering keep after the server rejects it again", async () => {
    let turnCount = 0;
    let sourcesReads = 0;
    const calls = backend({
      "GET /projects/1/sources": () => {
        sourcesReads += 1;
        return { project_id: 1, revision: sourcesReads === 1 ? 4 : 5, items: [] };
      },
      [`GET ${OPTIONS_ALL}`]: () => ({ items: [option({ version: "74", title: "申请规定 v2" })], next_cursor: null }),
      [`POST ${TURN_PATH}`]: (options) => {
        turnCount += 1;
        if (turnCount <= 2) throw new ApiError("SOURCE_UNAVAILABLE", "来源版本已变化", 409);
        return turnOk({ requestId: String((options.body as { client_request_id: string }).client_request_id) });
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ version: "72", title: "申请规定 旧版" }), "session");

    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);

    // 不预选：必须由用户明确选择
    const keep = wrapper.find('[data-testid="turn-refresh-choice-file:28-keep"]');
    expect(keep.exists()).toBe(true);
    expect(keep.attributes("aria-checked")).toBe("false");
    expect((wrapper.find('[data-testid="turn-refresh-confirm-send"]').element as HTMLButtonElement).disabled).toBe(true);

    await keep.trigger("click");
    await nextTick();
    await wrapper.find('[data-testid="turn-refresh-confirm-send"]').trigger("click");
    await settle();

    // 保留旧版再次被服务端拒绝：不再提供「保留原版本」，避免来回循环
    expect(callsTo(calls, TURN_PATH)).toHaveLength(2);
    expect(wrapper.find('[data-testid="turn-refresh-choice-file:28-keep"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="turn-refresh-choice-file:28-update"]').exists()).toBe(true);

    await wrapper.find('[data-testid="turn-refresh-choice-file:28-update"]').trigger("click");
    await nextTick();
    await wrapper.find('[data-testid="turn-refresh-confirm-send"]').trigger("click");
    await settle();

    const turnCalls = callsTo(calls, TURN_PATH);
    expect(turnCalls).toHaveLength(3);
    expect(turnCalls[2].body.sources).toEqual([{ kind: "file", source_id: "28", version: "74", mode: "fixed" }]);
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
  });
});

describe("F02-03 待决点 · INTERNAL_ERROR 按结果未知处理", () => {
  it("treats a 500 INTERNAL_ERROR as result-unknown: keeps the draft and reuses the original request ID to reconcile", async () => {
    let turnCount = 0;
    const calls = backend({
      [`POST ${TURN_PATH}`]: (options) => {
        turnCount += 1;
        const body = options.body as { client_request_id: string };
        if (turnCount === 1) throw new ApiError("INTERNAL_ERROR", "内部错误", 500);
        return turnOk({ requestId: body.client_request_id, replayed: true });
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);

    expect(wrapper.find('[data-testid="turn-unknown-banner"]').exists()).toBe(true);
    expect(wrapper.findAll(".message")).toHaveLength(0);
    expect(textareaValue(wrapper)).toBe(QUESTION);
    const first = callsTo(calls, TURN_PATH)[0].body;

    // 同文重试：沿用原请求号与原业务输入，不自动换键
    await wrapper.find("form.composer").trigger("submit");
    await settle();

    const turnCalls = callsTo(calls, TURN_PATH);
    expect(turnCalls).toHaveLength(2);
    expect(turnCalls[1].body).toEqual(first);
    expect(wrapper.find('[data-testid="turn-unknown-banner"]').exists()).toBe(false);
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
  });
});

describe("F02-03 T14 · 项目切换", () => {
  it("a late turn response after switching projects never writes into the new project view", async () => {
    const late = deferred<unknown>();
    const calls = backend({ [`POST ${TURN_PATH}`]: () => late.promise });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1" }), "turn");
    await store.toggleOption(1, 36, option({ kind: "session", source_id: "31", version: "t1" }), "session");

    const { wrapper, router } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    expect(callsTo(calls, TURN_PATH)).toHaveLength(1);

    await router.push("/p/2/c/50");
    await settle();
    await store.loadProjectData(2);
    late.resolve(turnOk({ requestId: "turn-1" }));
    await settle();

    expect(wrapper.text()).not.toContain("申请条件见规定第一条");
    expect(wrapper.findAll(".message")).toHaveLength(0);
    expect(textareaValue(wrapper)).toBe("");
    // 旧项目：已提交的本轮选择清掉，会话固定保留；新项目只看到自己的资料
    expect(store.itemsFor(1, 36).map((item) => `${item.source_id}:${item.state}`)).toEqual(["31:session"]);
    expect(store.itemsFor(2, 50).map((item) => `${item.source_id}:${item.state}`)).toEqual(["55:project"]);
  });

  it("keeps drafts per project and drops a stale refresh panel on project switch", async () => {
    let sourcesReads = 0;
    const calls = backend({
      "GET /projects/1/sources": () => {
        sourcesReads += 1;
        return sourcesReads === 1
          ? { project_id: 1, revision: 4, items: [PROJECT_SOURCE] }
          : { project_id: 1, revision: 5, items: [] };
      },
      [`GET ${OPTIONS_ALL}`]: () => ({ items: [option({ version: "74", title: "申请规定 v2" })], next_cursor: null }),
      [`POST ${TURN_PATH}`]: () => {
        throw new ApiError("REVISION_CONFLICT", "项目版本已变化", 409);
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);

    const { wrapper, router } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    expect(wrapper.find('[data-testid="turn-refresh-panel"]').exists()).toBe(true);

    await router.push("/p/2/c/50");
    await settle();
    await store.loadProjectData(2);
    expect(wrapper.find('[data-testid="turn-refresh-panel"]').exists()).toBe(false);
    expect(textareaValue(wrapper)).toBe("");
    await wrapper.find("textarea.composer-input").setValue("项目2草稿");

    // 回到项目 1：旧面板已作废（由服务端重新裁决），两个项目的草稿各自保留
    await router.push("/p/1/c/36");
    await settle();
    expect(wrapper.find('[data-testid="turn-refresh-panel"]').exists()).toBe(false);
    expect(textareaValue(wrapper)).toBe(QUESTION);
    expect(store.draftFor(store.slotKey(2, 50))).toBe("项目2草稿");

    // 换项目即作废旧项目的「待确认刷新」：标记与面板都不带回；过期默认已被后端隐藏，最终清单为空时拒绝发送
    expect(store.refreshRequired).toBe(false);
    await submit(wrapper, QUESTION);
    expect(callsTo(calls, TURN_PATH)).toHaveLength(1);
    expect(wrapper.find('[data-testid="turn-refresh-panel"]').exists()).toBe(false);
    expect(wrapper.find(".composer-error").text()).toContain("本轮还没有可用资料");
    expect(textareaValue(wrapper)).toBe(QUESTION);
    expect(store.refreshRequired).toBe(false);
  });
});

describe("F02-03 复核修订 · ContextPicker 三态与最终清单", () => {
  it("shows the final list count, marks project defaults as not final under 仅用所选资料, and toggles 加入本轮", async () => {
    const calls = backend({
      [`POST ${TURN_PATH}`]: (options) =>
        turnOk({ requestId: String((options.body as { client_request_id: string }).client_request_id) }),
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1", title: "奖学金知识包" }), "session");

    const { wrapper } = await mountProject("/p/1/c/36");
    const count = () => wrapper.find('[data-testid="context-final-count"]').text();
    const projectChip = () => wrapper.findAll(".fo-ctx__chip").find((chip) => chip.attributes("data-kind") === "file")!;

    // 关闭「仅用所选资料」：项目默认 + 会话固定都进最终清单
    expect(count()).toContain("本轮将使用 2 项");
    expect(projectChip().classes()).not.toContain("is-not-final");
    expect(wrapper.find('[data-testid="context-include-file:28"]').exists()).toBe(false);

    await wrapper.find('[data-testid="context-only-selected"]').trigger("click");
    await nextTick();
    expect(store.onlySelected(1, 36)).toBe(true);
    expect(count()).toContain("本轮将使用 1 项");
    expect(projectChip().classes()).toContain("is-not-final");

    // 项目默认项须显式加入本轮
    const include = wrapper.find('[data-testid="context-include-file:28"]');
    expect(include.text()).toBe("加入本轮");
    expect(include.attributes("aria-pressed")).toBe("false");
    await include.trigger("click");
    await nextTick();
    expect(count()).toContain("本轮将使用 2 项");
    expect(projectChip().classes()).not.toContain("is-not-final");
    expect(wrapper.find('[data-testid="context-include-file:28"]').text()).toBe("已加入本轮");

    // 取消加入：回到弱化显示，不静默提交
    await wrapper.find('[data-testid="context-include-file:28"]').trigger("click");
    await nextTick();
    expect(count()).toContain("本轮将使用 1 项");
    expect(projectChip().classes()).toContain("is-not-final");

    await submit(wrapper, QUESTION);
    expect(callsTo(calls, TURN_PATH)[0].body.sources).toEqual([
      { kind: "pack", source_id: "p1", version: "d1", mode: "fixed" },
    ]);
  });
});

describe("F02-03 复评 · 请求归属与编辑时序", () => {
  it.each(["workspace", "generation", "roundtrip"])("discards a late failure after unmount and %s change", async (change) => {
    const posting = deferred<unknown>();
    backend({ [`POST ${TURN_PATH}`]: () => posting.promise });
    const store = useProjects();
    await store.loadProjectData(1);
    const { wrapper } = await mountProject("/p/1/c/36");
    await submitInFlight(wrapper, QUESTION);
    wrapper.unmount();
    const auth = useAuth();
    if (change === "generation") auth.generation += 1;
    else auth.workspaceId = "ws-2";
    if (change === "roundtrip") auth.workspaceId = "ws-1";
    await store.loadProjectData(1);
    const slot = store.slotKey(1, 36);
    store.setDraftFor(slot, "新工作区草稿");
    posting.reject(new TypeError("网络中断"));
    await settle();
    const next = await mountProject("/p/1/c/36");
    expect(textareaValue(next.wrapper)).toBe("新工作区草稿");
    expect(next.wrapper.find('[data-testid="turn-unknown-banner"]').exists()).toBe(false);
  });

  it.each([true, false])("preserves both drafts across home → chat → home while creating (success=%s)", async (success) => {
    const creating = deferred<unknown>();
    const calls = backend({ "POST /conversations": () => creating.promise });
    const store = useProjects();
    await store.loadProjectData(1);
    const { wrapper, router } = await mountProject("/p/1");
    await submitInFlight(wrapper, QUESTION);
    await wrapper.get("textarea.composer-input").setValue("下一问");
    await router.push("/p/1/c/36");
    await settle();
    await router.push("/p/1");
    await settle();
    expect(textareaValue(wrapper)).toBe("下一问");
    if (success) creating.resolve(projectConversation({ id: 40 }));
    else creating.reject(new TypeError("网络中断"));
    await settle();
    expect(store.draftFor(store.slotKey(1, success ? 40 : null))).toBe(QUESTION + "\n下一问");
    expect(textareaValue(wrapper)).toBe(success ? "" : QUESTION + "\n下一问");
    expect(calls.some((call) => call.path.includes("/turns"))).toBe(false);
  });

  it("never truncates a retyped draft sharing the original prefix during reconciliation", async () => {
    const retry = deferred<unknown>();
    let count = 0;
    backend({ [`POST ${TURN_PATH}`]: () => {
      if (++count === 1) throw new TypeError("网络中断");
      return retry.promise;
    } });
    await useProjects().loadProjectData(1);
    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, "申请");
    await wrapper.get('[data-testid="turn-retry-btn"]').trigger("click");
    await wrapper.get("textarea.composer-input").setValue("");
    await wrapper.get("textarea.composer-input").setValue("申请书怎么写");
    retry.resolve(turnOk({ requestId: "turn-1", replayed: true }));
    await settle();
    expect(count).toBe(2);
    expect(textareaValue(wrapper)).toBe("申请书怎么写");
    expect(wrapper.find('[data-testid="turn-unknown-banner"]').exists()).toBe(false);
  });

  it("cancels auto-resend if the user edits while confirmation PUT is pending", async () => {
    const saving = deferred<unknown>();
    let reads = 0;
    const calls = backend({
      "GET /projects/1/sources": () => ++reads === 1
        ? { project_id: 1, revision: 4, items: [PROJECT_SOURCE] }
        : { project_id: 1, revision: 5, items: [] },
      [`GET ${OPTIONS_ALL}`]: () => ({ items: [option({ version: "74" })], next_cursor: null }),
      "PUT /projects/1/sources": () => saving.promise,
      [`POST ${TURN_PATH}`]: () => { throw new ApiError("REVISION_CONFLICT", "冲突", 409); },
    });
    await useProjects().loadProjectData(1);
    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    await wrapper.get('[data-testid="turn-refresh-choice-file:28-update"]').trigger("click");
    await wrapper.get('[data-testid="turn-refresh-confirm-send"]').trigger("click");
    await settle();
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(1);
    await wrapper.get("textarea.composer-input").setValue("未确认的新正文");
    saving.resolve({ project_id: 1, revision: 6, items: [{ ...PROJECT_SOURCE, version: "74" }] });
    await settle();
    expect(callsTo(calls, TURN_PATH)).toHaveLength(1);
    expect(textareaValue(wrapper)).toBe("未确认的新正文");
  });

  it("keeps a newer uncertain request after an older success in the same chat", async () => {
    let count = 0;
    const first = deferred<unknown>();
    const calls = backend({ [`POST ${TURN_PATH}`]: () => {
      if (++count === 1) return first.promise;
      if (count === 2) throw new TypeError("网络中断");
      return turnOk({ requestId: "turn-2", replayed: true });
    } });
    await useProjects().loadProjectData(1);
    const { wrapper, router } = await mountProject("/p/1/c/36");
    await submitInFlight(wrapper, QUESTION);
    await router.push("/p/1");
    await settle();
    await router.push("/p/1/c/36");
    await settle();
    await submit(wrapper, "第二问");
    first.resolve(turnOk({ requestId: "turn-1" }));
    await settle();
    await wrapper.get('[data-testid="turn-retry-btn"]').trigger("click");
    await settle();
    const posts = callsTo(calls, TURN_PATH);
    expect(posts).toHaveLength(3);
    expect(posts[2].body).toEqual(posts[1].body);
    expect(posts[1].body.client_request_id).not.toBe(posts[0].body.client_request_id);
  });

  it.each([true, false])("reuses the original input and key on normal retry after remount (create=%s)", async (create) => {
    const path = create ? "/p/1" : "/p/1/c/36";
    const endpoint = create ? "/conversations" : TURN_PATH;
    const calls = backend({ [`POST ${endpoint}`]: () => { throw new TypeError("网络中断"); } });
    const store = useProjects();
    await store.loadProjectData(1);
    const { wrapper } = await mountProject(path);
    await submit(wrapper, QUESTION);
    wrapper.unmount();
    if (!create) await store.toggleOption(1, 36, option({ source_id: "42" }), "turn");
    const next = await mountProject(path);
    expect(textareaValue(next.wrapper)).toBe(QUESTION);
    await next.wrapper.get("form.composer").trigger("submit");
    await settle();
    const posts = callsTo(calls, endpoint).filter((call) => call.method === "POST");
    expect(posts).toHaveLength(2);
    expect(posts[1].body).toEqual(posts[0].body);
    if (create) expect(idemKeys(calls)).toEqual(["idem-1", "idem-1"]);
  });

  it.each([undefined, null, 0, -1, 2.5, "4", 2147483648])("rejects an invalid sources revision %s and keeps the draft", async (revision) => {
    const calls = backend({ "GET /projects/1/sources": () => ({ project_id: 1, revision, items: [PROJECT_SOURCE] }) });
    await useProjects().loadProjectData(1);
    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    expect(callsTo(calls, TURN_PATH)).toHaveLength(0);
    expect(textareaValue(wrapper)).toBe(QUESTION);
  });
});

describe("F02-03 复评 · 刷新与选择交互", () => {
  it.each(["SOURCE_UNAVAILABLE", "NOT_FOUND"])("does not blame a kept file for a multi-source %s", async (code) => {
    let count = 0;
    backend({
      "GET /projects/1/sources": () => ({ project_id: 1, revision: 4, items: [] }),
      [`GET ${OPTIONS_ALL}`]: () => ({
        items: [option({ version: "74" }), option({ source_id: "42", version: count === 1 ? "1" : "2" })],
        next_cursor: null,
      }),
      [`POST ${TURN_PATH}`]: () => {
        if (++count === 1) throw new ApiError("SOURCE_UNAVAILABLE", "冲突", 409);
        throw new ApiError(code, "其他来源变化", code === "NOT_FOUND" ? 404 : 409);
      },
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ version: "72" }), "session");
    await store.toggleOption(1, 36, option({ source_id: "42", version: "1" }), "turn");
    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    const keep = '[data-testid="turn-refresh-choice-file:28-keep"]';
    await wrapper.get(keep).trigger("click");
    await wrapper.get('[data-testid="turn-refresh-confirm-send"]').trigger("click");
    await settle();
    expect(count).toBe(2);
    expect(wrapper.get('[data-testid="turn-refresh-item-file:42"]').attributes("data-state")).toBe("updated");
    expect(wrapper.get(keep).attributes("aria-checked")).toBe("false");
  });

  it("preserves a rejoined one-shot default when the previous turn finishes", async () => {
    const posting = deferred<unknown>();
    backend({ [`POST ${TURN_PATH}`]: () => posting.promise });
    const store = useProjects();
    await store.loadProjectData(1);
    store.setOnlySelected(1, true, 36);
    store.setDefaultIncluded(1, 36, "file:28", true);
    const { wrapper } = await mountProject("/p/1/c/36");
    await submitInFlight(wrapper, QUESTION);
    store.setDefaultIncluded(1, 36, "file:28", false);
    store.setDefaultIncluded(1, 36, "file:28", true);
    posting.resolve(turnOk({ requestId: "turn-1" }));
    await settle();
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
    expect(store.isDefaultIncluded(1, 36, "file:28")).toBe(true);
  });

  it("uses the original title for overflow lookup on retry even after the default disappears", async () => {
    let reads = 0;
    let pages = 0;
    const calls = backend({
      "GET /projects/1/sources": () => ++reads === 1
        ? { project_id: 1, revision: 4, items: [PROJECT_SOURCE] }
        : { project_id: 1, revision: 5, items: [] },
      "GET /projects/1/context-options?kinds=*": () => {
        if (++pages === 1) throw new TypeError("网络中断");
        return { items: [option({ source_id: String(pages + 100) })], next_cursor: `c${pages}` };
      },
      "GET /projects/1/context-options?q=*": () => ({ items: [option({ version: "74" })], next_cursor: null }),
      [`POST ${TURN_PATH}`]: () => { throw new ApiError("REVISION_CONFLICT", "版本变化", 409); },
    });
    await useProjects().loadProjectData(1);
    const { wrapper } = await mountProject("/p/1/c/36");
    await submit(wrapper, QUESTION);
    await wrapper.get('[data-testid="turn-refresh-retry"]').trigger("click");
    await settle();
    expect(pages).toBe(21);
    expect(calls.some(({ path }) => path.includes("q=" + encodeURIComponent("申请规定")))).toBe(true);
    expect(wrapper.get('[data-testid="turn-refresh-item-file:28"]').attributes("data-state")).toBe("updated");
  });

  it("ends the previous conversation's loading state immediately upon returning home", async () => {
    const loading = deferred<unknown>();
    backend({ "GET /conversations/36/messages?project_id=1": () => loading.promise });
    await useProjects().loadProjectData(1);
    const { wrapper, router } = await mountProject("/p/1/c/36");
    expect(wrapper.find(".skeleton").exists()).toBe(true);
    await router.push("/p/1");
    await settle();
    expect(wrapper.find(".skeleton").exists()).toBe(false);
    loading.resolve({ items: [] });
    await settle();
    expect(wrapper.find(".skeleton").exists()).toBe(false);
  });

  it("clicks through 本轮 → 会话固定 → 项目默认 → 本轮 and verifies both PUTs", async () => {
    let revision = 4;
    const calls = backend({
      "GET /projects/1/sources": () => ({ project_id: 1, revision, items: [] }),
      "PUT /projects/1/sources": ({ body }) => ({
        project_id: 1, revision: ++revision, items: (body as { sources: ProjectSource[] }).sources,
      }),
    });
    const store = useProjects();
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option(), "turn");
    const { wrapper } = await mountProject("/p/1/c/36");
    const button = () => wrapper.get(".fo-ctx__state");
    expect(button().text()).toBe("本轮");
    for (const [label, mode] of [["会话固定", "fixed"], ["项目默认", "default"], ["本轮", "default"]]) {
      await button().trigger("click");
      await settle();
      expect(button().text()).toBe(label);
      expect(store.turnSources(1, 36)).toEqual([{ kind: "file", source_id: "28", version: "73", mode }]);
    }
    expect(calls.filter((call) => call.method === "PUT").map((call) => call.body)).toEqual([
      { expected_revision: 4, sources: [expect.objectContaining({ source_id: "28", version: "73" })] },
      { expected_revision: 5, sources: [] },
    ]);
  });
});
