import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import AssistantPage from "./AssistantPage.vue";

vi.mock("../api/client", () => {
  class ApiError extends Error {
    code = "";
    status = 0;
  }
  return {
    api: vi.fn(),
    ApiError,
    formatDateTime: (value: string) => value,
    newRequestId: () => "req-test",
  };
});

import { api } from "../api/client";

const mockedApi = vi.mocked(api);

const router = createRouter({
  history: createMemoryHistory(),
  routes: [
    { path: "/assistant", name: "assistant", component: AssistantPage },
    { path: "/assistant/:id", name: "assistant-detail", component: AssistantPage },
  ],
});

beforeEach(async () => {
  mockedApi.mockReset();
  mockedApi.mockResolvedValue({ items: [] });
  await router.push("/assistant");
});

describe("AssistantPage", () => {
  it("shows the eight campus-service shortcuts on the campus welcome", async () => {
    const wrapper = mount(AssistantPage, { global: { plugins: [router] } });
    await flushPromises();

    const chips = wrapper.findAll(".service-chip");
    expect(chips).toHaveLength(8);
    expect(wrapper.text()).toContain("校园办事");
    expect(wrapper.text()).toContain("在读证明");
    expect(wrapper.text()).toContain("奖学金申请");
  });
});

import { afterEach } from "vitest";
import type { LegacyConversation, Message, SourceRef } from "../api/types";
import { ApiError } from "../api/client";

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makeSourceRef(overrides: Partial<SourceRef> = {}): SourceRef {
  return {
    source_kind: "knowledge_version",
    source_id: 1,
    label: "教务规定 v1",
    scope: "campus",
    publisher: "教务处",
    source_url: null,
    file_name: "rules.pdf",
    file_sha256: "abc12345",
    captured_at: "2026-11-20T00:00:00Z",
    effective_at: "2026-09-01",
    expires_at: null,
    usable: true,
    availability_status: "usable",
    block_reason: null,
    ...overrides,
  };
}

function makeMessage(overrides: Partial<Message> = {}): Message {
  return {
    id: 100,
    role: "assistant",
    content: "正常回答正文",
    answer_status: "answered",
    reason_code: "OK",
    created_at: "2026-11-20T10:00:00Z",
    citations: [],
    feedback: null,
    ...overrides,
  };
}

function makeConversation(overrides: Partial<LegacyConversation> = {}): LegacyConversation {
  return {
    id: 10,
    scope: "campus",
    title: "测试会话",
    created_at: "2026-11-20T10:00:00Z",
    last_message_at: "2026-11-20T10:00:00Z",
    message_count: 2,
    ...overrides,
  };
}

const b12Wrappers: ReturnType<typeof mount>[] = [];

async function mountAssistant(initialPath = "/assistant") {
  const localRouter = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/assistant", name: "assistant", component: AssistantPage },
      { path: "/assistant/:id", name: "assistant-detail", component: AssistantPage },
    ],
  });
  await localRouter.push(initialPath);
  await localRouter.isReady();
  const wrapper = mount(AssistantPage, {
    global: {
      plugins: [localRouter],
      stubs: {
        SourceDrawer: true,
        AgentPreview: true,
      },
    },
  });
  b12Wrappers.push(wrapper);
  return wrapper;
}

afterEach(() => {
  while (b12Wrappers.length > 0) {
    b12Wrappers.pop()?.unmount();
  }
});

describe("AssistantPage B12-F cancel, dedupe, labels, citations", () => {
  it("t1: renders 已取消 with tag-warning and omits empty body when cancelled with empty content", async () => {
    mockedApi.mockImplementation(async (path: string) => {
      if (path === "/conversations") return { items: [makeConversation({ id: 1 })] };
      if (path === "/conversations/1/messages") {
        return {
          items: [
            makeMessage({ id: 10, role: "user", content: "提问", answer_status: null, reason_code: "" }),
            makeMessage({
              id: 11,
              role: "assistant",
              content: "",
              answer_status: "cancelled",
              reason_code: "USER_CANCELLED",
            }),
          ],
        };
      }
      return { items: [] };
    });

    const wrapper = await mountAssistant("/assistant/1");
    await flushPromises();

    const assistantMsg = wrapper.findAll(".message.assistant")[0];
    const statusTag = assistantMsg.find(".answer-head .tag");
    expect(statusTag.text()).toBe("已取消");
    expect(statusTag.classes()).toContain("tag-warning");
    expect(assistantMsg.find(".answer-body").exists()).toBe(false);
    expect(assistantMsg.find(".ans-p").exists()).toBe(false);
  });

  it("t2: renders SOURCE_UNAVAILABLE label and invalid badge only on citations with usable=false", async () => {
    mockedApi.mockImplementation(async (path: string) => {
      if (path === "/conversations") return { items: [makeConversation({ id: 2 })] };
      if (path === "/conversations/2/messages") {
        return {
          items: [
            makeMessage({
              id: 21,
              answer_status: "refused",
              content: "来源失效降级",
              reason_code: "SOURCE_UNAVAILABLE",
              citations: [
                {
                  citation_id: 1,
                  citation_no: 1,
                  title: "已下架规定",
                  publisher: "教务处",
                  version_no: 1,
                  locator_text: "第 1 页",
                  scope: "campus",
                  source_ref: makeSourceRef({ usable: false, availability_status: "blocked_by_source", block_reason: "source_withdrawn" }),
                },
                {
                  citation_id: 2,
                  citation_no: 2,
                  title: "未带来源对象",
                  publisher: "教务处",
                  version_no: 2,
                  locator_text: "第 2 页",
                  scope: "campus",
                },
              ],
            }),
          ],
        };
      }
      return { items: [] };
    });

    const wrapper = await mountAssistant("/assistant/2");
    await flushPromises();

    expect(wrapper.find('[data-testid="reason-tag"]').text()).toBe("引用来源已失效");
    const chips = wrapper.findAll(".citation-chip");
    expect(chips).toHaveLength(2);
    expect(chips[0].find('[data-testid="citation-invalid-badge"]').text()).toBe("失效");
    expect(chips[1].find('[data-testid="citation-invalid-badge"]').exists()).toBe(false);
  });

  it("t3: renders USER_CANCELLED closed label", async () => {
    mockedApi.mockImplementation(async (path: string) => {
      if (path === "/conversations") return { items: [makeConversation({ id: 3 })] };
      if (path === "/conversations/3/messages") {
        return {
          items: [
            makeMessage({ id: 31, answer_status: "cancelled", content: "", reason_code: "USER_CANCELLED" }),
          ],
        };
      }
      return { items: [] };
    });

    const wrapper = await mountAssistant("/assistant/3");
    await flushPromises();

    expect(wrapper.find('[data-testid="reason-tag"]').text()).toBe("已由你取消");
  });

  it("t4: renders STUDY_SUMMARY and hides unknown reason_code", async () => {
    mockedApi.mockImplementation(async (path: string) => {
      if (path === "/conversations") return { items: [makeConversation({ id: 4 })] };
      if (path === "/conversations/4/messages") {
        return {
          items: [
            makeMessage({ id: 32, answer_status: "answered", content: "学习汇总", reason_code: "STUDY_SUMMARY" }),
            makeMessage({ id: 33, answer_status: "error", content: "异常", reason_code: "SOME_UNKNOWN_CODE" }),
          ],
        };
      }
      return { items: [] };
    });

    const wrapper = await mountAssistant("/assistant/4");
    await flushPromises();

    const cards = wrapper.findAll(".message.assistant");
    expect(cards[0].find('[data-testid="reason-tag"]').text()).toBe("数据来自学习记录");
    expect(cards[1].find('[data-testid="reason-tag"]').exists()).toBe(false);
  });

  it("t5: shows cancel button in campus scope when pending, and never in study scope", async () => {
    const campusMsgDeferred = createDeferred<{ user: Message; assistant: Message }>();
    const studyRunDeferred = createDeferred<{
      run: { id: number | null; reply: string; tools: string[]; rounds: number };
      action: null;
    }>();

    mockedApi.mockImplementation(async (path: string, opts?: { method?: string }) => {
      if (path === "/conversations" && !opts?.method) return { items: [] };
      if (path === "/conversations" && opts?.method === "POST") return makeConversation({ id: 10 });
      if (path === "/conversations/10/messages") return campusMsgDeferred.promise;
      if (path === "/agent/runs") return studyRunDeferred.promise;
      return { items: [] };
    });

    const wrapper = await mountAssistant();
    await flushPromises();

    await wrapper.find("textarea.composer-input").setValue("校园问题");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();

    expect(wrapper.find(".pending").exists()).toBe(true);
    expect(wrapper.find('[data-testid="cancel-send-btn"]').exists()).toBe(true);

    campusMsgDeferred.resolve({
      user: makeMessage({ id: 101, role: "user", content: "校园问题", answer_status: null, reason_code: "" }),
      assistant: makeMessage({ id: 102, content: "回答" }),
    });
    await flushPromises();

    const studyBtn = wrapper.findAll("button").find((b) => b.text().includes("学习操作"));
    expect(studyBtn).toBeDefined();
    await studyBtn!.trigger("click");
    await flushPromises();

    await wrapper.find("textarea.composer-input").setValue("制定复习计划");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();

    expect(wrapper.find("textarea.composer-input").exists()).toBe(true);
    expect(wrapper.find('[data-testid="cancel-send-btn"]').exists()).toBe(false);

    studyRunDeferred.resolve({ run: { id: 1, reply: "已规划", tools: [], rounds: 1 }, action: null });
    await flushPromises();
  });

  it("t6: clicking cancel sends POST .../messages/cancel with { request_id } and prevents duplicate clicks", async () => {
    const sendDeferred = createDeferred<{ user: Message | null; assistant: Message }>();
    const cancelDeferred = createDeferred<{ user: Message | null; assistant: Message }>();

    mockedApi.mockImplementation(async (path: string, opts?: { method?: string }) => {
      if (path === "/conversations" && !opts?.method) return { items: [] };
      if (path === "/conversations" && opts?.method === "POST") return makeConversation({ id: 10 });
      if (path === "/conversations/10/messages") return sendDeferred.promise;
      if (path === "/conversations/10/messages/cancel") return cancelDeferred.promise;
      return { items: [] };
    });

    const wrapper = await mountAssistant();
    await flushPromises();

    await wrapper.find("textarea.composer-input").setValue("查询学籍规则");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();

    const cancelBtn = wrapper.find('[data-testid="cancel-send-btn"]');
    await cancelBtn.trigger("click");
    await cancelBtn.trigger("click");

    const cancelCalls = mockedApi.mock.calls.filter(([p]) => p === "/conversations/10/messages/cancel");
    expect(cancelCalls).toHaveLength(1);
    expect(cancelCalls[0][1]).toEqual({
      method: "POST",
      body: { request_id: "req-test" },
    });
    expect((cancelBtn.element as HTMLButtonElement).disabled).toBe(true);
    expect(cancelBtn.text()).toBe("取消中…");

    cancelDeferred.resolve({
      user: null,
      assistant: makeMessage({ id: 201, answer_status: "cancelled", content: "", reason_code: "USER_CANCELLED" }),
    });
    await flushPromises();
    expect(wrapper.find(".pending").exists()).toBe(false);

    sendDeferred.resolve({
      user: null,
      assistant: makeMessage({ id: 201, answer_status: "cancelled", content: "", reason_code: "USER_CANCELLED" }),
    });
    await flushPromises();
  });

  it("t7: deduplicates assistant and user rows in both arrival orders (including user === null)", async () => {
    // 顺序 A：先收 send()（带 server user），再收 cancel()（user=null）
    const sendA = createDeferred<{ user: Message | null; assistant: Message }>();
    const cancelA = createDeferred<{ user: Message | null; assistant: Message }>();

    mockedApi.mockImplementation(async (path: string, opts?: { method?: string }) => {
      if (path === "/conversations" && !opts?.method) return { items: [] };
      if (path === "/conversations" && opts?.method === "POST") return makeConversation({ id: 10 });
      if (path === "/conversations/10/messages") return sendA.promise;
      if (path === "/conversations/10/messages/cancel") return cancelA.promise;
      return { items: [] };
    });

    const wA = await mountAssistant();
    await flushPromises();
    await wA.find("textarea.composer-input").setValue("问题A");
    await wA.find("form.composer").trigger("submit");
    await flushPromises();

    await wA.find('[data-testid="cancel-send-btn"]').trigger("click");

    const sharedAssistant = makeMessage({ id: 301, answer_status: "answered", content: "先完成的结果", reason_code: "OK" });
    sendA.resolve({
      user: makeMessage({ id: 300, role: "user", content: "问题A", answer_status: null, reason_code: "" }),
      assistant: sharedAssistant,
    });
    await flushPromises();

    cancelA.resolve({ user: null, assistant: sharedAssistant });
    await flushPromises();

    expect(wA.findAll(".message.user")).toHaveLength(1);
    expect(wA.findAll(".message.assistant")).toHaveLength(1);
    expect(wA.find(".message.user").text()).toContain("问题A");

    // 顺序 B：先收 cancel()（user=null），再收 send()（带同 id 或 user=null）
    mockedApi.mockReset();
    const sendB = createDeferred<{ user: Message | null; assistant: Message }>();
    const cancelB = createDeferred<{ user: Message | null; assistant: Message }>();
    mockedApi.mockImplementation(async (path: string, opts?: { method?: string }) => {
      if (path === "/conversations" && !opts?.method) return { items: [] };
      if (path === "/conversations" && opts?.method === "POST") return makeConversation({ id: 11 });
      if (path === "/conversations/11/messages") return sendB.promise;
      if (path === "/conversations/11/messages/cancel") return cancelB.promise;
      return { items: [] };
    });

    const wB = await mountAssistant();
    await flushPromises();
    await wB.find("textarea.composer-input").setValue("问题B");
    await wB.find("form.composer").trigger("submit");
    await flushPromises();

    await wB.find('[data-testid="cancel-send-btn"]').trigger("click");
    const cancelledAssistant = makeMessage({
      id: 401,
      answer_status: "cancelled",
      content: "",
      reason_code: "USER_CANCELLED",
    });
    cancelB.resolve({ user: null, assistant: cancelledAssistant });
    await flushPromises();

    sendB.resolve({ user: null, assistant: cancelledAssistant });
    await flushPromises();

    expect(wB.findAll(".message.user")).toHaveLength(1);
    expect(wB.findAll(".message.assistant")).toHaveLength(1);
    expect(wB.find(".message.user").text()).toContain("问题B");
  });

  it("t8: resets cancelling on cancel failure without losing the original send response", async () => {
    const sendDeferred = createDeferred<{ user: Message | null; assistant: Message }>();
    const cancelDeferred = createDeferred<{ user: Message | null; assistant: Message }>();

    mockedApi.mockImplementation(async (path: string, opts?: { method?: string }) => {
      if (path === "/conversations" && !opts?.method) return { items: [] };
      if (path === "/conversations" && opts?.method === "POST") return makeConversation({ id: 10 });
      if (path === "/conversations/10/messages") return sendDeferred.promise;
      if (path === "/conversations/10/messages/cancel") return cancelDeferred.promise;
      return { items: [] };
    });

    const wrapper = await mountAssistant();
    await flushPromises();

    await wrapper.find("textarea.composer-input").setValue("原提问");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();

    await wrapper.find('[data-testid="cancel-send-btn"]').trigger("click");
    const cancelErr = new ApiError("NETWORK_ERROR", "取消请求失败", 500);
    cancelErr.code = "NETWORK_ERROR";
    cancelErr.status = 500;
    cancelErr.message = "取消请求失败";
    cancelDeferred.reject(cancelErr);
    await flushPromises();

    const cancelBtn = wrapper.find('[data-testid="cancel-send-btn"]');
    expect(cancelBtn.exists()).toBe(true);
    expect((cancelBtn.element as HTMLButtonElement).disabled).toBe(false);
    expect(wrapper.find(".composer-error").text()).toContain("取消请求失败");

    sendDeferred.resolve({
      user: makeMessage({ id: 500, role: "user", content: "原提问", answer_status: null, reason_code: "" }),
      assistant: makeMessage({ id: 501, answer_status: "answered", content: "正常返回" }),
    });
    await flushPromises();

    expect(wrapper.findAll(".message.user")).toHaveLength(1);
    expect(wrapper.findAll(".message.assistant")).toHaveLength(1);
    expect(wrapper.find(".message.assistant").text()).toContain("正常返回");
  });

  it("t9: late send failure after cancel success does not delete optimistic user, restore draft, or show error", async () => {
    const sendDeferred = createDeferred<{ user: Message | null; assistant: Message }>();
    const cancelDeferred = createDeferred<{ user: Message | null; assistant: Message }>();

    mockedApi.mockImplementation(async (path: string, opts?: { method?: string }) => {
      if (path === "/conversations" && !opts?.method) return { items: [] };
      if (path === "/conversations" && opts?.method === "POST") return makeConversation({ id: 10 });
      if (path === "/conversations/10/messages") return sendDeferred.promise;
      if (path === "/conversations/10/messages/cancel") return cancelDeferred.promise;
      return { items: [] };
    });

    const wrapper = await mountAssistant();
    await flushPromises();

    await wrapper.find("textarea.composer-input").setValue("被取消的问题");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();

    await wrapper.find('[data-testid="cancel-send-btn"]').trigger("click");
    cancelDeferred.resolve({
      user: null,
      assistant: makeMessage({ id: 601, answer_status: "cancelled", content: "", reason_code: "USER_CANCELLED" }),
    });
    await flushPromises();

    expect(wrapper.find(".pending").exists()).toBe(false);
    expect(wrapper.find(".message.assistant .tag").text()).toBe("已取消");

    const lateErr = new ApiError("TIMEOUT", "原请求超时", 504);
    lateErr.code = "TIMEOUT";
    lateErr.status = 504;
    lateErr.message = "原请求超时";
    sendDeferred.reject(lateErr);
    await flushPromises();

    expect(wrapper.findAll(".message.user")).toHaveLength(1);
    expect(wrapper.find(".message.user").text()).toContain("被取消的问题");
    expect((wrapper.find("textarea.composer-input").element as HTMLTextAreaElement).value).toBe("");
    expect(wrapper.find(".composer-error").exists()).toBe(false);
    expect(wrapper.find(".message.assistant .tag").text()).toBe("已取消");
  });

  it("t10: late cancel response from A after B started does not clear B pending state or drop B response", async () => {
    const sendA = createDeferred<{ user: Message | null; assistant: Message }>();
    const cancelA = createDeferred<{ user: Message | null; assistant: Message }>();
    const sendB = createDeferred<{ user: Message | null; assistant: Message }>();
    let postMsgCount = 0;

    mockedApi.mockImplementation(async (path: string, opts?: { method?: string }) => {
      if (path === "/conversations" && !opts?.method) return { items: [] };
      if (path === "/conversations" && opts?.method === "POST") return makeConversation({ id: 10 });
      if (path === "/conversations/10/messages") {
        postMsgCount += 1;
        return postMsgCount === 1 ? sendA.promise : sendB.promise;
      }
      if (path === "/conversations/10/messages/cancel") return cancelA.promise;
      return { items: [] };
    });

    const wrapper = await mountAssistant();
    await flushPromises();

    // 1) A 在途
    await wrapper.find("textarea.composer-input").setValue("消息A");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();

    // 2) 点击取消（在途）
    await wrapper.find('[data-testid="cancel-send-btn"]').trigger("click");

    // 3) A 原请求先成功，sending 复位为 false
    const assistantA = makeMessage({ id: 701, answer_status: "answered", content: "回答A", reason_code: "OK" });
    sendA.resolve({
      user: makeMessage({ id: 700, role: "user", content: "消息A", answer_status: null, reason_code: "" }),
      assistant: assistantA,
    });
    await flushPromises();
    expect(wrapper.find(".pending").exists()).toBe(false);

    // 4) 发起 B（此时 A 的 cancel 仍在途）
    await wrapper.find("textarea.composer-input").setValue("消息B");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();
    expect(wrapper.find(".pending").exists()).toBe(true);
    expect(wrapper.find('[data-testid="cancel-send-btn"]').exists()).toBe(true);

    // 5) A 的取消响应迟到返回：只 upsert A，不得清 B 的 sending/pending 或推进 token
    cancelA.resolve({ user: null, assistant: assistantA });
    await flushPromises();
    expect(wrapper.find(".pending").exists()).toBe(true);
    expect(wrapper.find('[data-testid="cancel-send-btn"]').exists()).toBe(true);

    // 6) B 的请求正常落地，A/B 各 1 条 user、各 1 条 assistant
    sendB.resolve({
      user: makeMessage({ id: 702, role: "user", content: "消息B", answer_status: null, reason_code: "" }),
      assistant: makeMessage({ id: 703, answer_status: "answered", content: "回答B", reason_code: "OK" }),
    });
    await flushPromises();

    expect(wrapper.find(".pending").exists()).toBe(false);
    expect(wrapper.findAll(".message.user")).toHaveLength(2);
    expect(wrapper.findAll(".message.assistant")).toHaveLength(2);
    expect(wrapper.text()).toContain("回答A");
    expect(wrapper.text()).toContain("回答B");
  });

  it("t10-study: late cancel response from campus A after study send B started does not clear B sending state", async () => {
    const sendA = createDeferred<{ user: Message | null; assistant: Message }>();
    const cancelA = createDeferred<{ user: Message | null; assistant: Message }>();
    const runB = createDeferred<{
      run: { id: number | null; reply: string; tools: string[]; rounds: number };
      action: null;
    }>();

    mockedApi.mockImplementation(async (path: string, opts?: { method?: string }) => {
      if (path === "/conversations" && !opts?.method) return { items: [] };
      if (path === "/conversations" && opts?.method === "POST") return makeConversation({ id: 10 });
      if (path === "/conversations/10/messages") return sendA.promise;
      if (path === "/conversations/10/messages/cancel") return cancelA.promise;
      if (path === "/agent/runs") return runB.promise;
      return { items: [] };
    });

    const wrapper = await mountAssistant();
    await flushPromises();

    // 1) 校园发送 A 在途
    await wrapper.find("textarea.composer-input").setValue("校园问题A");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();

    // 2) 点击取消 C（cancelToken = 1，C 在途）
    await wrapper.find('[data-testid="cancel-send-btn"]').trigger("click");

    // 3) A 成功返回，sending=false，pending 清空
    const assistantA = makeMessage({ id: 801, answer_status: "answered", content: "回答A", reason_code: "OK" });
    sendA.resolve({
      user: makeMessage({ id: 800, role: "user", content: "校园问题A", answer_status: null, reason_code: "" }),
      assistant: assistantA,
    });
    await flushPromises();
    expect(wrapper.find(".pending").exists()).toBe(false);

    // 4) 切到学习 scope，发送学习 B（runAgent 在途）
    const studyBtn = wrapper.findAll("button").find((b) => b.text().includes("学习操作"));
    expect(studyBtn).toBeDefined();
    await studyBtn!.trigger("click");
    await flushPromises();

    await wrapper.find("textarea.composer-input").setValue("学习计划B");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();

    // 5) 在途期间输入框有草稿但发送按钮必须仍禁用（sending=true）
    await wrapper.find("textarea.composer-input").setValue("并发学习追问");
    const sendBtn = wrapper.find("button.send-btn");
    expect((sendBtn.element as HTMLButtonElement).disabled).toBe(true);

    // 6) 迟到的取消响应 C 返回：不得清掉 B 的 sending，不得放行第二次 /agent/runs
    cancelA.resolve({ user: null, assistant: assistantA });
    await flushPromises();
    expect((sendBtn.element as HTMLButtonElement).disabled).toBe(true);
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();
    expect(mockedApi.mock.calls.filter(([p]) => p === "/agent/runs")).toHaveLength(1);

    // 7) 学习 B 正常落地，发送按钮恢复可用
    runB.resolve({
      run: { id: 901, reply: "两周学习计划已生成", tools: ["plan"], rounds: 1 },
      action: null,
    });
    await flushPromises();

    expect(wrapper.find(".agent-reply").text()).toContain("两周学习计划已生成");
    expect((sendBtn.element as HTMLButtonElement).disabled).toBe(false);
  });
});

describe("AssistantPage P1 reask_uses_new_request_and_refreshes_both_answers", () => {
  it("reask_uses_new_request_and_refreshes_both_answers: sends new request_id, renders refreshed projections with withdrawn masking & no links on invalid citations", async () => {
    const postPayloads: Array<{ content: string; client_request_id: string }> = [];
    let getCount = 0;

    const initialMessages: Message[] = [
      makeMessage({
        id: 200,
        role: "user",
        request_id: "req-old-1",
        content: "毕业学分要求是多少？",
        answer_status: null,
        reason_code: "",
      }),
      makeMessage({
        id: 201,
        role: "assistant",
        request_id: "req-old-1",
        content: "旧缓存正文（30学分，即将被撤回遮蔽）",
        answer_status: "answered",
        reason_code: "OK",
        citations: [
          {
            citation_id: 11,
            citation_no: 1,
            title: "学分修读规定",
            publisher: "教务处",
            version_no: 1,
            locator_text: "第 1 页",
            scope: "campus",
            published_at: "2024-09-01",
            effective_at: "2024-09-01",
            accessible: true,
            usable: true,
            state: "available",
            reason: null,
          },
        ],
      }),
    ];

    let freshMessages: Message[] = initialMessages;

    mockedApi.mockImplementation(async (path: string, opts?: { method?: string; body?: unknown }) => {
      if (path === "/conversations") return { items: [makeConversation({ id: 20, scope: "campus" })] };
      if (path === "/conversations/20/messages" && !opts?.method) {
        getCount += 1;
        return { items: freshMessages };
      }
      if (path === "/conversations/20/messages" && opts?.method === "POST") {
        const body = opts.body as { content: string; client_request_id: string };
        postPayloads.push(body);
        const newUser = makeMessage({
          id: 202,
          role: "user",
          request_id: body.client_request_id,
          content: body.content,
          answer_status: null,
          reason_code: "",
        });
        const newAssistant = makeMessage({
          id: 203,
          role: "assistant",
          request_id: body.client_request_id,
          content: "最新规定需修满 32 学分[1]。",
          answer_status: "answered",
          reason_code: "OK",
          citations: [
            {
              citation_id: 12,
              citation_no: 1,
              title: "学分修读规定",
              publisher: "教务处",
              version_no: 2,
              locator_text: "第 2 页",
              scope: "campus",
              published_at: "2026-09-01",
              effective_at: "2026-09-01",
              accessible: true,
              usable: true,
              state: "available",
              reason: null,
            },
          ],
        });
        // 刷新后，旧回答因 v1 已被替代下架，服务端将其正文遮蔽为空、citation.accessible=false
        freshMessages = [
          initialMessages[0],
          makeMessage({
            id: 201,
            role: "assistant",
            request_id: "req-old-1",
            content: "",
            answer_status: "answered",
            reason_code: "OK",
            citations: [
              {
                citation_id: 11,
                citation_no: 1,
                title: "学分修读规定",
                publisher: "教务处",
                version_no: 1,
                locator_text: "",
                scope: "campus",
                published_at: "2024-09-01",
                effective_at: "2024-09-01",
                accessible: false,
                usable: false,
                state: "withdrawn",
                reason: "source_withdrawn",
              },
            ],
          }),
          newUser,
          newAssistant,
        ];
        return { user: newUser, assistant: newAssistant };
      }
      return { items: [] };
    });

    const wrapper = await mountAssistant("/assistant/20");
    await flushPromises();

    // 1. 有未发送草稿时禁用「复问并对比」，清空草稿后恢复可用
    const reaskBtn = wrapper.find('[data-testid="reask-compare-btn-201"]');
    expect(reaskBtn.exists()).toBe(true);
    expect((reaskBtn.element as HTMLButtonElement).disabled).toBe(false);

    await wrapper.find("textarea.composer-input").setValue("未发送草稿");
    expect((reaskBtn.element as HTMLButtonElement).disabled).toBe(true);
    await wrapper.find("textarea.composer-input").setValue("");
    expect((reaskBtn.element as HTMLButtonElement).disabled).toBe(false);

    // 2. 点击「复问并对比」：必须生成不同于旧键的新 client_request_id，且不把原文放入 URL
    await reaskBtn.trigger("click");
    await flushPromises();

    expect(postPayloads).toHaveLength(1);
    expect(postPayloads[0].content).toBe("毕业学分要求是多少？");
    expect(postPayloads[0].client_request_id).not.toBe("req-old-1");
    expect(postPayloads[0].client_request_id.length).toBeGreaterThanOrEqual(4);
    expect(getCount).toBe(2); // 初始加载 + 持久化后刷新

    // 3. 对照面板严格以刷新后的投影渲染：旧列遮蔽不漏旧正文、失效引用无跳转按钮；新列展示完整元数据
    const panel = wrapper.find('[data-testid="reask-compare-panel"]');
    expect(panel.exists()).toBe(true);

    const oldCol = panel.find('[data-testid="compare-col-old"]');
    expect(oldCol.find('[data-testid="compare-masked-old"]').text()).toContain("原回答依据已失效");
    expect(oldCol.text()).not.toContain("旧缓存正文（30学分，即将被撤回遮蔽）");
    const invalidCite = oldCol.find('[data-testid="compare-cite-invalid-old-11"]');
    expect(invalidCite.exists()).toBe(true);
    expect(invalidCite.text()).toContain("v1");
    expect(invalidCite.text()).toContain("source_withdrawn");
    expect(invalidCite.findAll("button")).toHaveLength(0);
    expect(invalidCite.findAll("a")).toHaveLength(0);

    const newCol = panel.find('[data-testid="compare-col-new"]');
    expect(newCol.find('[data-testid="compare-body-new"]').text()).toContain("最新规定需修满 32 学分");
    expect(newCol.text()).toContain("v2");
    expect(newCol.text()).toContain("教务处");
    expect(newCol.text()).toContain("2026-09-01");
    expect(newCol.text()).toContain("第 2 页");
    expect(newCol.find('[data-testid="compare-cite-open-new-12"]').exists()).toBe(true);
  });

  it("discards late reask/refresh results when switching conversations and supports re-read only on refresh failure", async () => {
    const postDeferred = createDeferred<{ user: Message; assistant: Message }>();

    mockedApi.mockImplementation(async (path: string, opts?: { method?: string }) => {
      if (path === "/conversations") {
        return {
          items: [
            makeConversation({ id: 20, scope: "campus", title: "会话A" }),
            makeConversation({ id: 21, scope: "campus", title: "会话B" }),
          ],
        };
      }
      if (path === "/conversations/20/messages" && !opts?.method) {
        return {
          items: [
            makeMessage({ id: 200, role: "user", request_id: "req-a1", content: "问题A", answer_status: null, reason_code: "" }),
            makeMessage({ id: 201, role: "assistant", request_id: "req-a1", content: "旧回答A", answer_status: "refused", reason_code: "NO_PUBLISHED_SOURCE" }),
          ],
        };
      }
      if (path === "/conversations/21/messages" && !opts?.method) {
        return {
          items: [
            makeMessage({ id: 300, role: "user", request_id: "req-b1", content: "问题B", answer_status: null, reason_code: "" }),
            makeMessage({ id: 301, role: "assistant", request_id: "req-b1", content: "回答B", answer_status: "answered", reason_code: "OK" }),
          ],
        };
      }
      if (path === "/conversations/20/messages" && opts?.method === "POST") {
        return postDeferred.promise;
      }
      return { items: [] };
    });

    const wrapper = await mountAssistant("/assistant/20");
    await flushPromises();

    // 在会话 20 发起复问（在途）
    await wrapper.find('[data-testid="reask-compare-btn-201"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-testid="reask-compare-panel"]').exists()).toBe(true);

    // 切换到会话 21
    const convButtons = wrapper.findAll(".conv-main");
    const convBBtn = convButtons.find((b) => b.text().includes("会话B"));
    expect(convBBtn).toBeDefined();
    await convBBtn!.trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-testid="reask-compare-panel"]').exists()).toBe(false);

    // 会话 20 的迟到响应到达：必须丢弃，不得污染会话 21 或重新弹出对比面板
    postDeferred.resolve({
      user: makeMessage({ id: 202, role: "user", request_id: "req-test", content: "问题A", answer_status: null, reason_code: "" }),
      assistant: makeMessage({ id: 203, role: "assistant", request_id: "req-test", content: "迟到回答A", answer_status: "answered", reason_code: "OK" }),
    });
    await flushPromises();

    expect(wrapper.find('[data-testid="reask-compare-panel"]').exists()).toBe(false);
    expect(wrapper.text()).toContain("回答B");
    expect(wrapper.text()).not.toContain("迟到回答A");
  });

  it("shows only re-read button on refresh failure without re-posting, and shows 无引用 when citations are empty", async () => {
    let postCount = 0;
    let getCount = 0;
    let newReqId = "";

    mockedApi.mockImplementation(async (path: string, opts?: { method?: string; body?: unknown }) => {
      if (path === "/conversations") return { items: [makeConversation({ id: 30, scope: "campus" })] };
      if (path === "/conversations/30/messages" && opts?.method === "POST") {
        postCount += 1;
        const body = opts.body as { content: string; client_request_id: string };
        newReqId = body.client_request_id;
        return {
          user: makeMessage({ id: 302, role: "user", request_id: newReqId, content: body.content, answer_status: null, reason_code: "" }),
          assistant: makeMessage({ id: 303, role: "assistant", request_id: newReqId, content: "仍无依据", answer_status: "refused", reason_code: "NO_PUBLISHED_SOURCE", citations: [] }),
        };
      }
      if (path === "/conversations/30/messages" && !opts?.method) {
        getCount += 1;
        if (getCount === 1) {
          return {
            items: [
              makeMessage({ id: 300, role: "user", request_id: "req-init", content: "新政策问题", answer_status: null, reason_code: "" }),
              makeMessage({ id: 301, role: "assistant", request_id: "req-init", content: "未找到依据", answer_status: "refused", reason_code: "NO_PUBLISHED_SOURCE", citations: [] }),
            ],
          };
        }
        if (getCount === 2) {
          throw new ApiError("NETWORK_ERROR", "读取失败", 503);
        }
        return {
          items: [
            makeMessage({ id: 300, role: "user", request_id: "req-init", content: "新政策问题", answer_status: null, reason_code: "" }),
            makeMessage({ id: 301, role: "assistant", request_id: "req-init", content: "未找到依据", answer_status: "refused", reason_code: "NO_PUBLISHED_SOURCE", citations: [] }),
            makeMessage({ id: 302, role: "user", request_id: newReqId, content: "新政策问题", answer_status: null, reason_code: "" }),
            makeMessage({ id: 303, role: "assistant", request_id: newReqId, content: "仍无依据", answer_status: "refused", reason_code: "NO_PUBLISHED_SOURCE", citations: [] }),
          ],
        };
      }
      return { items: [] };
    });

    const wrapper = await mountAssistant("/assistant/30");
    await flushPromises();

    await wrapper.find('[data-testid="reask-compare-btn-301"]').trigger("click");
    await flushPromises();

    // 刷新失败：只允许重读，不渲染缓存正文
    expect(wrapper.find('[data-testid="compare-refresh-failed"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="compare-grid"]').exists()).toBe(false);
    expect(postCount).toBe(1);

    await wrapper.find('[data-testid="compare-reread-btn"]').trigger("click");
    await flushPromises();

    expect(postCount).toBe(1); // 严格只重读 GET，未再次 POST
    expect(wrapper.find('[data-testid="compare-no-citations-old"]').text()).toContain("无引用");
    expect(wrapper.find('[data-testid="compare-no-citations-new"]').text()).toContain("无引用");
  });
});

