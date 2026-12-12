import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";

let reqSeq = 0;

vi.mock("../api/client", () => ({
  api: vi.fn(),
  ApiError: class ApiError extends Error {
    code: string;
    status: number;
    requestId: string;
    detail: Record<string, unknown>;
    constructor(code = "", message = "", status = 0, requestId = "", detail: Record<string, unknown> = {}) {
      super(message);
      this.code = code;
      this.status = status;
      this.requestId = requestId;
      this.detail = detail;
    }
  },
  getDesktopBearerToken: () => "",
  isDesktopApiConfigured: () => true,
  isDesktopTransportActive: () => false,
  waitForSessionHydration: () => Promise.resolve(),
  wsBaseUrl: () => {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    return `${proto}://${location.host}`;
  },
  newRequestId: vi.fn((prefix = "c") => `${prefix}-mock-${++reqSeq}`),
}));

vi.mock("vue-router", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
}));

vi.mock("element-plus", () => ({
  ElMessage: {
    info: vi.fn(),
    error: vi.fn(),
    success: vi.fn(),
    warning: vi.fn(),
  },
}));

import { ElMessage } from "element-plus";
import { api, ApiError } from "../api/client";
import type { ChatMessage } from "../api/types";
import { useAuth } from "../stores/auth";
import CommunityPage from "./CommunityPage.vue";

class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readyState = FakeWebSocket.CONNECTING;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(public url: string) {
    FakeWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.();
  }

  emitOpen() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.();
  }

  emit(payload: unknown) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }

  emitClose() {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.();
  }
}

const mockedApi = vi.mocked(api);
const wrappers: VueWrapper[] = [];

async function flushMicrotasks() {
  for (let i = 0; i < 8; i += 1) {
    await Promise.resolve();
  }
  await nextTick();
}

// 合成测试数据：按 service.py:43-71 补齐 message_view 10 键
function makeMessage(overrides: Partial<ChatMessage> = {}): ChatMessage {
  return {
    id: 101,
    room_id: 1,
    room_seq: 1,
    sender: { id: 2, name: "测试同学甲", department: "计算机学院" },
    content: "合成消息内容",
    hidden: false,
    hidden_reason: "",
    reply_to: null,
    created_at: "2026-11-21T12:00:00Z",
    client_message_id: "hist-1",
    ...overrides,
  };
}

function stubRoomAndMessages(
  history: ChatMessage[] = [makeMessage()],
  restriction: { reason: string; until: string | null } | null = null,
) {
  mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
    if (path === "/rooms") {
      return {
        items: [
          {
            id: 1,
            name: "合成学习交流室",
            description: "用于社区单测的合成说明",
            is_open: true,
            online: 1,
            last_seq: history.reduce((m, item) => Math.max(m, item.room_seq), 0),
          },
        ],
        restriction,
      };
    }
    if (path.startsWith("/rooms/1/messages") && (!options?.method || options.method === "GET")) {
      return { items: history, has_more: false };
    }
    throw new Error(`unexpected api call: ${options?.method || "GET"} ${path}`);
  });
}

function mountCommunity() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuth();
  auth.user = {
    id: 10,
    username: "student_demo",
    role: "student",
    display_name: "合成学生我",
    department: "软件学院",
    grade: "2023",
  };
  const w = mount(CommunityPage, {
    global: {
      plugins: [pinia],
    },
  });
  wrappers.push(w);
  return w;
}

describe("CommunityPage", () => {
  beforeEach(() => {
    reqSeq = 0;
    FakeWebSocket.instances = [];
    vi.stubGlobal("WebSocket", FakeWebSocket);
  });

  afterEach(() => {
    while (wrappers.length > 0) {
      wrappers.pop()?.unmount();
    }
    vi.unstubAllGlobals();
    vi.clearAllMocks();
    vi.useRealTimers();
  });

  it("t01: loads initial room info and history messages", async () => {
    stubRoomAndMessages([
      makeMessage({ id: 101, room_seq: 1, content: "第一条合成历史", client_message_id: "h-1" }),
      makeMessage({ id: 102, room_seq: 2, content: "第二条合成历史", client_message_id: "h-2" }),
    ]);

    const w = mountCommunity();
    await flushMicrotasks();

    expect(w.text()).toContain("合成学习交流室");
    expect(w.text()).toContain("用于社区单测的合成说明");
    expect(w.text()).toContain("第一条合成历史");
    expect(w.text()).toContain("第二条合成历史");
    expect(w.findAll(".chat-row")).toHaveLength(2);
    expect(w.find(".skeleton").exists()).toBe(false);
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(FakeWebSocket.instances[0].url).toContain("room_id=1&last_event_seq=2");
  });

  it("t02: transitions connecting -> syncing -> online and updates presence count", async () => {
    stubRoomAndMessages([makeMessage({ id: 101, room_seq: 1 })]);

    const w = mountCommunity();
    await flushMicrotasks();

    const ws = FakeWebSocket.instances[0];
    expect(w.find(".presence").text()).toContain("连接中…");

    ws.emitOpen();
    await nextTick();
    expect(w.find(".presence").text()).toContain("正在补齐历史…");

    ws.emit({ type: "sync.begin", protocol: 1, high_water: 1, room_id: 1 });
    await nextTick();
    expect(w.find(".presence").text()).toContain("正在补齐历史…");

    ws.emit({ type: "sync.end", through_seq: 1 });
    await nextTick();
    expect(w.find(".presence").text()).toContain("0 人在线");
    expect(w.find(".skeleton").exists()).toBe(false);

    ws.emit({ type: "presence", online: 7, server_time: "2026-11-21T12:00:00Z" });
    await nextTick();
    expect(w.find(".presence").text()).toContain("7 人在线");
  });

  it("t03: enters reconnecting on close and follows backoff capped at 12800ms", async () => {
    vi.useFakeTimers();
    stubRoomAndMessages([makeMessage()]);

    const w = mountCommunity();
    await flushMicrotasks();

    const expectedDelays = [1600, 3200, 6400, 12800, 12800];
    for (let i = 0; i < expectedDelays.length; i += 1) {
      const current = FakeWebSocket.instances[i];
      current.emitClose();
      await nextTick();
      expect(w.find(".presence").text()).toContain("连接中断，正在重连…");

      const delay = expectedDelays[i];
      vi.advanceTimersByTime(delay - 1);
      expect(FakeWebSocket.instances).toHaveLength(i + 1);

      vi.advanceTimersByTime(1);
      await nextTick();
      expect(FakeWebSocket.instances).toHaveLength(i + 2);
    }
  });

  it("t04: closes socket and clears all timers on unmount", async () => {
    vi.useFakeTimers();
    stubRoomAndMessages([makeMessage()]);

    const w = mountCommunity();
    await flushMicrotasks();

    const ws = FakeWebSocket.instances[0];
    ws.emitOpen();
    await nextTick();
    expect(vi.getTimerCount()).toBeGreaterThan(0);

    w.unmount();
    expect(ws.readyState).toBe(FakeWebSocket.CLOSED);
    expect(vi.getTimerCount()).toBe(0);

    vi.advanceTimersByTime(30000);
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("t05: replaces optimistic pending message in-place on message.ack without duplication", async () => {
    stubRoomAndMessages([makeMessage({ id: 101, room_seq: 1 })]);

    const w = mountCommunity();
    await flushMicrotasks();
    const ws = FakeWebSocket.instances[0];
    ws.emitOpen();
    ws.emit({ type: "sync.begin", protocol: 1, high_water: 1, room_id: 1 });
    ws.emit({ type: "sync.end", through_seq: 1 });
    await nextTick();

    await w.find(".composer-input").setValue("一条乐观消息");
    await w.find("form.composer-row").trigger("submit");
    await nextTick();

    expect(w.findAll(".chat-row")).toHaveLength(2);
    expect(w.text()).toContain("一条乐观消息");
    expect(w.text()).toContain("发送中");
    expect(ws.sent).toHaveLength(1);
    expect(JSON.parse(ws.sent[0])).toMatchObject({
      type: "message.create",
      client_message_id: "c-mock-1",
      text: "一条乐观消息",
    });

    ws.emit({
      type: "message.ack",
      client_message_id: "c-mock-1",
      replayed: false,
      message: makeMessage({
        id: 201,
        room_seq: 2,
        sender: { id: 10, name: "合成学生我", department: "软件学院" },
        content: "一条乐观消息",
        client_message_id: "c-mock-1",
      }),
    });
    await nextTick();

    expect(w.findAll(".chat-row")).toHaveLength(2);
    expect(w.text()).not.toContain("发送中");
  });

  it("t06: marks message failed and clears pending on WebSocket error frame", async () => {
    stubRoomAndMessages([]);

    const w = mountCommunity();
    await flushMicrotasks();
    const ws = FakeWebSocket.instances[0];
    ws.emitOpen();
    ws.emit({ type: "sync.begin", protocol: 1, high_water: 0, room_id: 1 });
    ws.emit({ type: "sync.end", through_seq: 0 });
    await nextTick();

    await w.find(".composer-input").setValue("将触发错误帧的消息");
    await w.find("form.composer-row").trigger("submit");
    await nextTick();
    expect(w.text()).toContain("发送中");

    ws.emit({
      type: "error",
      code: "RATE_LIMITED",
      message: "发送过于频繁",
      client_message_id: "c-mock-1",
    });
    await nextTick();

    expect(w.find(".tag-danger").exists()).toBe(true);
    expect(w.find(".tag-danger").text()).toBe("发送失败");
    expect(w.text()).not.toContain("发送中");
    expect(w.find("button.retry").exists()).toBe(true);
    expect(ElMessage.error).toHaveBeenCalledWith("发送过于频繁");
  });

  it("t07: renders failed state in DOM when offline HTTP compensation rejects", async () => {
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/rooms") {
        return {
          items: [{ id: 1, name: "合成学习交流室", description: "说明", is_open: true, online: 0, last_seq: 0 }],
          restriction: null,
        };
      }
      if (path.startsWith("/rooms/1/messages") && (!options?.method || options.method === "GET")) {
        return { items: [], has_more: false };
      }
      if (path === "/rooms/1/messages" && options?.method === "POST") {
        throw new ApiError("HTTP_FAIL", "网络异常", 500);
      }
      throw new Error(`unexpected api call: ${path}`);
    });

    const w = mountCommunity();
    await flushMicrotasks();

    // 不调 emitOpen()，保持 CONNECTING 以走 HTTP 补偿分支
    await w.find(".composer-input").setValue("离线发送失败消息");
    await w.find("form.composer-row").trigger("submit");
    await flushMicrotasks();

    expect(mockedApi).toHaveBeenCalledWith("/rooms/1/messages", {
      method: "POST",
      body: { text: "离线发送失败消息", client_message_id: "c-mock-1", reply_to: undefined },
    });
    expect(w.find(".tag-danger").exists()).toBe(true);
    expect(w.find(".tag-danger").text()).toBe("发送失败");
    expect(w.text()).not.toContain("发送中");
    expect(w.find("button.retry").exists()).toBe(true);
    expect(ElMessage.error).toHaveBeenCalledWith("网络异常");
  });

  it("t08: warns while disconnected and resends via WebSocket after emitOpen on retry", async () => {
    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/rooms") {
        return {
          items: [{ id: 1, name: "合成学习交流室", description: "说明", is_open: true, online: 0, last_seq: 0 }],
          restriction: null,
        };
      }
      if (path.startsWith("/rooms/1/messages") && (!options?.method || options.method === "GET")) {
        return { items: [], has_more: false };
      }
      if (path === "/rooms/1/messages" && options?.method === "POST") {
        throw new ApiError("HTTP_FAIL", "补偿失败", 500);
      }
      throw new Error(`unexpected api call: ${path}`);
    });

    const w = mountCommunity();
    await flushMicrotasks();
    const ws = FakeWebSocket.instances[0];

    await w.find(".composer-input").setValue("待重试消息");
    await w.find("form.composer-row").trigger("submit");
    await flushMicrotasks();
    expect(w.find(".tag-danger").exists()).toBe(true);

    // 断线状态点击重试：仅提示 warning，不发送
    await w.find("button.retry").trigger("click");
    expect(ElMessage.warning).toHaveBeenCalledWith("连接尚未恢复，请稍后再试");
    expect(ws.sent).toHaveLength(0);

    // 恢复连接后再重试
    ws.emitOpen();
    await nextTick();
    await w.find("button.retry").trigger("click");
    await nextTick();

    expect(w.find(".tag-danger").exists()).toBe(false);
    expect(w.text()).toContain("发送中");
    expect(ws.sent).toHaveLength(1);
    expect(JSON.parse(ws.sent[0])).toMatchObject({
      type: "message.create",
      client_message_id: "c-mock-1",
      text: "待重试消息",
    });
  });

  it("t09: shows restriction banner from initial /rooms and runtime FORBIDDEN error", async () => {
    // 场景一：初始 /rooms 带 restriction
    stubRoomAndMessages([], { reason: "刷屏禁言", until: "2026-11-22T00:00:00Z" });
    const wInitial = mountCommunity();
    await flushMicrotasks();

    expect(wInitial.find(".restricted").exists()).toBe(true);
    expect(wInitial.find(".restricted").text()).toContain("刷屏禁言");
    expect(wInitial.find(".restricted").text()).toContain("2026-11-22T00:00:00Z");
    expect(wInitial.find(".composer").exists()).toBe(false);
    wInitial.unmount();

    // 场景二：运行期 WS FORBIDDEN 错误
    FakeWebSocket.instances = [];
    stubRoomAndMessages([]);
    const wRuntime = mountCommunity();
    await flushMicrotasks();
    const ws = FakeWebSocket.instances[0];
    ws.emitOpen();
    await nextTick();
    expect(wRuntime.find(".composer").exists()).toBe(true);

    ws.emit({ type: "error", code: "FORBIDDEN", message: "你已被禁言处理" });
    await nextTick();

    expect(wRuntime.find(".restricted").exists()).toBe(true);
    expect(wRuntime.find(".restricted").text()).toContain("你已被禁言处理");
    expect(wRuntime.find(".composer").exists()).toBe(false);
    expect(ElMessage.error).toHaveBeenCalledWith("你已被禁言处理");
  });

  it("t10: handles reply_to, report prompt, wrapped message.hidden event, and non-bottom unread count", async () => {
    const promptMock = vi.fn(() => "不当内容");
    vi.stubGlobal("prompt", promptMock);

    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/rooms") {
        return {
          items: [{ id: 1, name: "合成学习交流室", description: "说明", is_open: true, online: 2, last_seq: 1 }],
          restriction: null,
        };
      }
      if (path.startsWith("/rooms/1/messages") && (!options?.method || options.method === "GET")) {
        return {
          items: [makeMessage({ id: 101, room_seq: 1, content: "原始讨论内容", client_message_id: "h-101" })],
          has_more: false,
        };
      }
      if (path === "/chat/messages/101/report" && options?.method === "POST") {
        return { ok: true, report_id: 9 };
      }
      throw new Error(`unexpected api call: ${path}`);
    });

    const w = mountCommunity();
    await flushMicrotasks();
    const ws = FakeWebSocket.instances[0];
    ws.emitOpen();
    ws.emit({ type: "sync.begin", protocol: 1, high_water: 1, room_id: 1 });
    ws.emit({ type: "sync.end", through_seq: 1 });
    await nextTick();

    // 1. reply_to 引用并发送
    const firstRowButtons = w.findAll(".chat-row")[0].findAll("button.mini");
    const replyBtn = firstRowButtons.find((btn) => btn.text().includes("引用"));
    expect(replyBtn).toBeDefined();
    await replyBtn!.trigger("click");
    await nextTick();
    expect(w.find(".reply-bar").text()).toContain("引用 测试同学甲");

    await w.find(".composer-input").setValue("回复消息");
    await w.find("form.composer-row").trigger("submit");
    await nextTick();
    expect(JSON.parse(ws.sent[0])).toMatchObject({
      type: "message.create",
      text: "回复消息",
      reply_to: 101,
    });
    expect(w.findAll(".reply-quote")).toHaveLength(1);
    expect(w.find(".reply-quote").text()).toContain("原始讨论内容");

    // 2. report 举报
    const reportBtn = w.findAll(".chat-row")[0].findAll("button.mini").find((btn) => btn.text().includes("举报"));
    expect(reportBtn).toBeDefined();
    await reportBtn!.trigger("click");
    await flushMicrotasks();
    expect(promptMock).toHaveBeenCalled();
    expect(mockedApi).toHaveBeenCalledWith("/chat/messages/101/report", {
      method: "POST",
      body: { reason: "不当内容" },
    });
    expect(ElMessage.success).toHaveBeenCalledWith("举报已提交，管理员会处理");

    // 3. event 包装层 message.hidden 遮蔽原内容
    ws.emit({
      type: "event",
      seq: 2,
      event: {
        seq: 2,
        type: "message.hidden",
        created_at: "2026-11-21T12:05:00Z",
        message: makeMessage({
          id: 101,
          room_seq: 1,
          content: "",
          hidden: true,
          hidden_reason: "包含广告",
          client_message_id: "h-101",
        }),
      },
    });
    await nextTick();
    expect(w.find(".hidden-msg").exists()).toBe(true);
    expect(w.find(".hidden-msg").text()).toContain("包含广告");
    expect(w.findAll(".chat-text").map((n) => n.text())).not.toContain("原始讨论内容");

    // 4. 非底部 unread 未读计数
    const scrollEl = w.find(".chat-scroll").element as HTMLElement;
    Object.defineProperty(scrollEl, "scrollHeight", { value: 1000, configurable: true });
    Object.defineProperty(scrollEl, "clientHeight", { value: 300, configurable: true });
    Object.defineProperty(scrollEl, "scrollTop", { value: 100, writable: true, configurable: true });

    ws.emit({
      type: "event",
      seq: 3,
      event: {
        seq: 3,
        type: "message.created",
        created_at: "2026-11-21T12:06:00Z",
        message: makeMessage({
          id: 102,
          room_seq: 2,
          content: "新来的讨论消息",
          client_message_id: "other-msg-2",
        }),
      },
    });
    await nextTick();
    expect(w.find(".new-msg").exists()).toBe(true);
    expect(w.find(".new-msg").text()).toContain("1 条新消息");
  });

  it("t11: switches campus/national rooms with roomSwitchEpoch isolation blocking stale socket & REST", async () => {
    let resolveRoom10History!: (val: { items: ChatMessage[]; has_more: boolean }) => void;
    const room10HistoryPromise = new Promise<{ items: ChatMessage[]; has_more: boolean }>((resolve) => {
      resolveRoom10History = resolve;
    });
    let room10HistoryCalls = 0;

    mockedApi.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/rooms") {
        return {
          items: [
            { id: 10, name: "本校交流室", description: "本校实时聊天", is_open: true, online: 4, last_seq: 1, room_kind: "campus", school_id: 3442 },
            { id: 11, name: "本校打卡动态", description: "本校打卡流", is_open: true, online: 2, last_seq: 0, room_kind: "campus_feed", school_id: 3442 },
            { id: 20, name: "全国自习讨论室", description: "全国公共区", is_open: true, online: 9, last_seq: 3, room_kind: "national", school_id: null },
            { id: 21, name: "全国打卡动态", description: "全国打卡流", is_open: true, online: 5, last_seq: 0, room_kind: "national_feed", school_id: null },
          ],
          restriction: null,
        };
      }
      if (path.startsWith("/rooms/10/messages") && (!options?.method || options.method === "GET")) {
        room10HistoryCalls += 1;
        if (room10HistoryCalls === 1) {
          return {
            items: [makeMessage({ id: 1001, room_id: 10, room_seq: 1, content: "本校旧消息", client_message_id: "c-10-1" })],
            has_more: false,
          };
        }
        return room10HistoryPromise;
      }
      if (path.startsWith("/rooms/20/messages") && (!options?.method || options.method === "GET")) {
        return {
          items: [makeMessage({ id: 2001, room_id: 20, room_seq: 3, content: "全国新消息", client_message_id: "c-20-3" })],
          has_more: false,
        };
      }
      throw new Error(`unexpected api call: ${options?.method || "GET"} ${path}`);
    });

    const w = mountCommunity();
    await flushMicrotasks();

    expect(w.find('[data-testid="zone-switcher"]').exists()).toBe(true);
    expect(w.text()).toContain("本校交流室");
    expect(w.text()).toContain("本校旧消息");
    expect(FakeWebSocket.instances).toHaveLength(1);
    const wsCampus = FakeWebSocket.instances[0];
    expect(wsCampus.url).toContain("room_id=10&last_event_seq=1");
    wsCampus.emitOpen();
    wsCampus.emit({ type: "sync.end", through_seq: 1, has_more: false });
    await nextTick();

    // 切到全国公共区：旧 socket 立刻关闭，旧消息清空
    await w.find('[data-testid="zone-national"]').trigger("click");
    await flushMicrotasks();

    expect(wsCampus.readyState).toBe(FakeWebSocket.CLOSED);
    expect(w.text()).toContain("全国自习讨论室");
    expect(w.text()).toContain("全国新消息");
    expect(w.text()).not.toContain("本校旧消息");
    expect(FakeWebSocket.instances).toHaveLength(2);
    const wsNational = FakeWebSocket.instances[1];
    expect(wsNational.url).toContain("room_id=20&last_event_seq=3");

    // 旧 socket 迟到事件帧严禁污染新房
    wsCampus.emit({
      type: "event",
      seq: 2,
      event: {
        seq: 2,
        type: "message.created",
        message: makeMessage({ id: 1002, room_id: 10, room_seq: 2, content: "迟到的本校串流消息", client_message_id: "c-10-2" }),
      },
    });
    await nextTick();
    expect(w.text()).not.toContain("迟到的本校串流消息");

    // 快速切回本校（触发挂起 REST）再立刻切回全国，挂起旧 REST 回来不得覆盖全国消息
    await w.find('[data-testid="zone-campus"]').trigger("click");
    await w.find('[data-testid="zone-national"]').trigger("click");
    await flushMicrotasks();

    resolveRoom10History({
      items: [makeMessage({ id: 1099, room_id: 10, room_seq: 9, content: "过期本校历史", client_message_id: "c-10-9" })],
      has_more: false,
    });
    await flushMicrotasks();

    expect(w.text()).toContain("全国新消息");
    expect(w.text()).not.toContain("过期本校历史");
  });

  it("t12: does not fall back to room_id=1 when /rooms returns empty items", async () => {
    mockedApi.mockImplementation(async (path: string) => {
      if (path === "/rooms") {
        return { items: [], restriction: null };
      }
      throw new Error(`unexpected api call: ${path}`);
    });

    const w = mountCommunity();
    await flushMicrotasks();

    expect(FakeWebSocket.instances).toHaveLength(0);
    expect(mockedApi).toHaveBeenCalledTimes(1);
    expect(mockedApi).toHaveBeenCalledWith("/rooms");
    expect(w.find('[data-testid="no-room-empty"]').exists()).toBe(true);
  });

  it("t13: handles cursor_clamped, sync.end has_more REST pagination, 300ms debounced gap fill, and 500ms resync_required", async () => {
    vi.useFakeTimers();
    const eventsCalls: string[] = [];

    mockedApi.mockImplementation(async (path: string) => {
      if (path === "/rooms") {
        return {
          items: [{ id: 1, name: "合成学习交流室", description: "说明", is_open: true, online: 2, last_seq: 5, room_kind: "campus", school_id: 3442 }],
          restriction: null,
        };
      }
      if (path.startsWith("/rooms/1/messages")) {
        return {
          items: [makeMessage({ id: 901, room_id: 1, room_seq: 99, content: "陈旧超前缓存消息", client_message_id: "stale-99" })],
          has_more: false,
        };
      }
      if (path.startsWith("/rooms/1/events")) {
        eventsCalls.push(path);
        if (path === "/rooms/1/events?after_seq=2&limit=500") {
          return {
            items: [
              { seq: 3, type: "message.created", message: makeMessage({ id: 303, room_id: 1, room_seq: 3, content: "分页事件3", client_message_id: "e-3" }) },
              { seq: 4, type: "message.created", message: makeMessage({ id: 304, room_id: 1, room_seq: 4, content: "分页事件4", client_message_id: "e-4" }) },
            ],
            through_seq: 4,
            has_more: true,
          };
        }
        if (path === "/rooms/1/events?after_seq=4&limit=500") {
          return {
            items: [
              { seq: 5, type: "message.created", message: makeMessage({ id: 305, room_id: 1, room_seq: 5, content: "分页事件5", client_message_id: "e-5" }) },
            ],
            through_seq: 5,
            has_more: false,
          };
        }
        if (path === "/rooms/1/events?after_seq=5&limit=500") {
          return {
            items: [
              { seq: 6, type: "message.created", message: makeMessage({ id: 306, room_id: 1, room_seq: 6, content: "补洞事件6", client_message_id: "e-6" }) },
              { seq: 7, type: "message.created", message: makeMessage({ id: 307, room_id: 1, room_seq: 7, content: "补洞事件7", client_message_id: "e-7" }) },
            ],
            through_seq: 7,
            has_more: false,
          };
        }
      }
      throw new Error(`unexpected api call: ${path}`);
    });

    const w = mountCommunity();
    await flushMicrotasks();

    const ws1 = FakeWebSocket.instances[0];
    expect(w.text()).toContain("陈旧超前缓存消息");

    ws1.emitOpen();
    // 1) cursor_clamped 清旧缓存
    ws1.emit({ type: "sync.begin", protocol: 1, room_id: 1, high_water: 5, cursor_clamped: true, degraded: false });
    await nextTick();
    expect(w.text()).not.toContain("陈旧超前缓存消息");

    ws1.emit({
      type: "event",
      seq: 1,
      event: { seq: 1, type: "message.created", message: makeMessage({ id: 301, room_id: 1, room_seq: 1, content: "重同步事件1", client_message_id: "e-1" }) },
    });
    ws1.emit({
      type: "event",
      seq: 2,
      event: { seq: 2, type: "message.created", message: makeMessage({ id: 302, room_id: 1, room_seq: 2, content: "重同步事件2", client_message_id: "e-2" }) },
    });
    // 2) sync.end has_more=true 循环分页续拉至 false
    ws1.emit({ type: "sync.end", through_seq: 2, has_more: true });
    await flushMicrotasks();

    expect(eventsCalls).toEqual([
      "/rooms/1/events?after_seq=2&limit=500",
      "/rooms/1/events?after_seq=4&limit=500",
    ]);
    expect(w.text()).toContain("重同步事件1");
    expect(w.text()).toContain("分页事件3");
    expect(w.text()).toContain("分页事件5");

    // 3) 跳号 5 -> 8 触发 300ms 防抖补洞
    ws1.emit({
      type: "event",
      seq: 8,
      event: { seq: 8, type: "message.created", message: makeMessage({ id: 308, room_id: 1, room_seq: 8, content: "跳号事件8", client_message_id: "e-8" }) },
    });
    vi.advanceTimersByTime(299);
    await flushMicrotasks();
    expect(eventsCalls).toHaveLength(2);

    vi.advanceTimersByTime(1);
    await flushMicrotasks();
    expect(eventsCalls).toEqual([
      "/rooms/1/events?after_seq=2&limit=500",
      "/rooms/1/events?after_seq=4&limit=500",
      "/rooms/1/events?after_seq=5&limit=500",
    ]);
    expect(w.text()).toContain("补洞事件6");
    expect(w.text()).toContain("补洞事件7");

    // 4) sync.resync_required 500ms 重连
    ws1.emit({ type: "sync.resync_required", reason: "backpressure" });
    await nextTick();
    expect(ws1.readyState).toBe(FakeWebSocket.CLOSED);
    expect(FakeWebSocket.instances).toHaveLength(1);

    vi.advanceTimersByTime(499);
    await nextTick();
    expect(FakeWebSocket.instances).toHaveLength(1);

    vi.advanceTimersByTime(1);
    await nextTick();
    expect(FakeWebSocket.instances).toHaveLength(2);
  });

  it("t14: displays 暂不可用 instead of fake 0 when focus_online is missing/degraded and never shows user list", async () => {
    stubRoomAndMessages([makeMessage({ id: 101, room_seq: 1 })]);

    const w = mountCommunity();
    await flushMicrotasks();

    // 初始缺字段：显示“暂不可用”，绝不伪造 0
    expect(w.find('[data-testid="focus-online-value"]').text()).toBe("暂不可用");

    const ws = FakeWebSocket.instances[0];
    ws.emitOpen();
    ws.emit({ type: "sync.end", through_seq: 1, has_more: false });
    ws.emit({
      type: "presence",
      online: 12,
      focus_online: 6,
      focus_scope: "campus",
      degraded: false,
      server_time: "2026-12-01T12:00:00Z",
    });
    await nextTick();
    expect(w.find('[data-testid="focus-online-value"]').text()).toBe("6 人正在专注自习");
    expect(w.find('[data-testid="focus-presence-bar"]').text()).not.toContain("测试同学甲");

    // Redis 降级 focus_online=null：立即切回“暂不可用”
    ws.emit({
      type: "presence",
      online: 12,
      focus_online: null,
      focus_scope: "campus",
      degraded: true,
    });
    await nextTick();
    expect(w.find('[data-testid="focus-online-value"]').text()).toBe("暂不可用");
    expect(w.find('[data-testid="presence-degraded-tag"]').exists()).toBe(true);
  });

  it("t15: supports explicit checkin feed share (anonymous, no auto-publish of share_note), retract, and hides admin-hidden feed items", async () => {
    const feedShareCalls: Array<{ path: string; method?: string; body?: unknown }> = [];

    mockedApi.mockImplementation(async (path: string, options?: { method?: string; body?: unknown }) => {
      if (path === "/rooms") {
        return {
          items: [
            { id: 10, name: "本校交流室", description: "聊天", is_open: true, online: 2, last_seq: 0, room_kind: "campus", school_id: 3442 },
            { id: 11, name: "本校打卡动态", description: "动态流", is_open: true, online: 2, last_seq: 1, room_kind: "campus_feed", school_id: 3442 },
            { id: 21, name: "全国打卡动态", description: "全国动态流", is_open: true, online: 5, last_seq: 2, room_kind: "national_feed", school_id: null },
          ],
          restriction: null,
        };
      }
      if (path.startsWith("/rooms/10/messages")) {
        return { items: [], has_more: false };
      }
      if (path.startsWith("/rooms/11/messages")) {
        return {
          items: [
            makeMessage({
              id: 501,
              room_id: 11,
              room_seq: 1,
              sender: { id: 33, name: "其他同学", department: "数学学院" },
              content: "将被管理员隐藏的旧动态",
              client_message_id: "feed:aaa111",
            }),
          ],
          has_more: false,
        };
      }
      if (path.startsWith("/rooms/21/messages")) {
        return { items: [], has_more: false };
      }
      if (path === "/checkins/today") {
        // 历史 share_note=true 绝不得触发自动公开
        return {
          checkin: {
            id: 88,
            local_date: "2026-12-01",
            note: "个人私密记录",
            share_note: true,
            created_at: "2026-12-01T08:00:00Z",
          },
          streak: 4,
        };
      }
      if (path === "/community/feed/checkins" && options?.method === "POST") {
        feedShareCalls.push({ path, method: options.method, body: options.body });
        return {
          message: makeMessage({
            id: 502,
            room_id: 11,
            room_seq: 2,
            sender: { id: 0, name: "某位自习同学", department: "" },
            content: "今天复习完高数第三章",
            client_message_id: "feed:bbb222",
            anonymous: true,
            is_self: true,
            checkin_id: 88,
            scope: "campus",
          }),
        };
      }
      if (path.startsWith("/community/feed/checkins") && options?.method === "DELETE") {
        feedShareCalls.push({ path, method: options.method, body: options.body });
        return { ok: true, retracted: true };
      }
      throw new Error(`unexpected api call: ${options?.method || "GET"} ${path}`);
    });

    const w = mountCommunity();
    await flushMicrotasks();

    // 切到打卡动态频道：无自动发布，不显示普通聊天输入框
    await w.find('[data-testid="mode-feed"]').trigger("click");
    await flushMicrotasks();
    expect(feedShareCalls).toHaveLength(0);
    expect(w.find('[data-testid="feed-composer"]').exists()).toBe(true);
    expect(w.find("form.composer-row").exists()).toBe(false);
    expect(w.text()).toContain("将被管理员隐藏的旧动态");

    const wsFeed = FakeWebSocket.instances[1];
    wsFeed.emitOpen();
    wsFeed.emit({ type: "sync.end", through_seq: 1, has_more: false });
    await nextTick();

    // 管理员隐藏事件到达：动态流中旧动态彻底不可见
    wsFeed.emit({
      type: "event",
      seq: 2,
      event: {
        seq: 2,
        type: "message.hidden",
        message: makeMessage({
          id: 501,
          room_id: 11,
          room_seq: 1,
          sender: { id: 0, name: "某位自习同学", department: "" },
          content: "",
          hidden: true,
          hidden_reason: "管理员治理隐藏",
          client_message_id: "feed:aaa111",
        }),
      },
    });
    await nextTick();
    expect(w.text()).not.toContain("将被管理员隐藏的旧动态");
    expect(w.find(".hidden-msg").exists()).toBe(false);

    // 显式点击“分享到社区”打开面板：加载今日打卡但仍不自动发布
    await w.find('[data-testid="open-share-checkin-btn"]').trigger("click");
    await flushMicrotasks();
    expect(feedShareCalls).toHaveLength(0);
    expect(w.find('[data-testid="share-checkin-panel"]').exists()).toBe(true);

    // 勾选匿名、填写心得并确认分享（仅含 4 个显式字段，不含任务明细/成绩/课表/share_note）
    await w.find('[data-testid="share-checkin-anonymous"]').setValue(true);
    await w.find('[data-testid="share-checkin-text"]').setValue("今天复习完高数第三章");
    await w.find("form.share-form").trigger("submit");
    await flushMicrotasks();

    expect(feedShareCalls).toHaveLength(1);
    expect(feedShareCalls[0].body).toEqual({
      checkin_id: 88,
      scope: "campus",
      share_text: "今天复习完高数第三章",
      anonymous: true,
    });
    expect(w.text()).toContain("某位自习同学");
    expect(w.text()).toContain("今天复习完高数第三章");
    expect(w.find('[data-testid="anonymous-tag"]').exists()).toBe(true);

    // 本人点击撤回：调用 DELETE /community/feed/checkins 且旧动态从列表移除
    const retractBtn = w.find('[data-testid="retract-feed-btn"]');
    expect(retractBtn.exists()).toBe(true);
    await retractBtn.trigger("click");
    await flushMicrotasks();

    expect(feedShareCalls).toHaveLength(2);
    expect(feedShareCalls[1]).toEqual({
      path: "/community/feed/checkins",
      method: "DELETE",
      body: { checkin_id: 88, scope: "campus" },
    });
    expect(w.text()).not.toContain("今天复习完高数第三章");
  });
});
