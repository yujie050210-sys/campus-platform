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
import type { Conversation, Message, SourceRef } from "../api/types";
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

function makeConversation(overrides: Partial<Conversation> = {}): Conversation {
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

