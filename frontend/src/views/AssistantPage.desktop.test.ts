import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import { createPinia, setActivePinia } from "pinia";
import { ApiError, resetDesktopClientStateForTests, reconcileDesktopRuntimeConfig, setDesktopBearerToken } from "../api/client";
import type { Message } from "../api/types";
import { isOnlineRef } from "../offline/network";
import AssistantPage from "./AssistantPage.vue";

function makeAssistantMessage(overrides: Partial<Message> = {}): Message {
  return {
    id: 501,
    role: "assistant",
    content: "奖学金标准为 8000 元 [1]。",
    answer_status: "answered",
    reason_code: "OK",
    created_at: "2026-12-01T00:00:00Z",
    citations: [],
    feedback: null,
    ...overrides,
  };
}

function installDesktopGatewayMock() {
  const listeners = new Map<string, Set<(evt: { payload: any }) => void>>();
  const invoke = vi.fn(async (cmd: string) => {
    if (cmd === "local_gateway_chat_start") return { accepted: true };
    if (cmd === "local_gateway_cancel") return { cancelled: true };
    return {};
  });
  window.__TAURI__ = {
    core: { invoke: invoke as unknown as NonNullable<Window["__TAURI__"]>["core"]["invoke"] },
    event: {
      listen: vi.fn(async (name: string, fn: any) => {
        if (!listeners.has(name)) listeners.set(name, new Set());
        listeners.get(name)!.add(fn);
        return () => listeners.get(name)?.delete(fn);
      }),
    },
    window: {
      getCurrentWindow: () => ({
        startDragging: vi.fn(),
        minimize: vi.fn(),
        toggleMaximize: vi.fn(),
        close: vi.fn(),
        isMaximized: vi.fn().mockResolvedValue(false),
      }),
    },
  };
  const emit = (name: string, payload: unknown) => {
    for (const fn of listeners.get(name) ?? []) fn({ payload });
  };
  return { invoke, emit };
}

describe("M4-A AssistantPage.desktop (V8 split protocol + P1-03/P2-08 prepare replay + V9 offline)", () => {
  const originalFetch = globalThis.fetch;
  let router: ReturnType<typeof createRouter>;

  beforeEach(async () => {
    setActivePinia(createPinia());
    isOnlineRef.value = true;
    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://api.campus.edu",
    });
    reconcileDesktopRuntimeConfig({
      api_origin: "https://api.campus.edu",
      mode: "production",
      acceptance_build: false,
      desktop_origin: "http://tauri.localhost",
      realm_changed: false,
      previous_api_origin: null,
      global_shortcut: "Alt+Space",
      shortcut_registered: true,
      app_version: "0.1.0",
    });
    setDesktopBearerToken("desk-tok");

    router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/assistant", name: "assistant", component: AssistantPage },
        { path: "/assistant/:id", name: "assistant-detail", component: AssistantPage },
      ],
    });
    await router.push("/assistant");
    await router.isReady();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    delete window.__TAURI__;
    resetDesktopClientStateForTests();
    isOnlineRef.value = true;
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("runs campus local_gateway split protocol (prepare -> Rust stream -> commit) and reconciles commit timeout via 2s/4s/8s prepare replay without regenerating during observation window", async () => {
    vi.useFakeTimers();
    const { invoke, emit } = installDesktopGatewayMock();

    let prepareCalls = 0;
    const seenClientRequestIds: string[] = [];
    let streamCount = 0;

    invoke.mockImplementation(async (cmd: string, args?: any) => {
      if (cmd === "local_gateway_chat_start") {
        streamCount += 1;
        const reqId = args.req.request_id;
        queueMicrotask(() => {
          emit("local-gateway://chunk", { request_id: reqId, delta: "草稿回答 [1]" });
          emit("local-gateway://done", { request_id: reqId, text: "草稿回答 [1]", finish_reason: "stop" });
        });
        return { accepted: true };
      }
      return { cancelled: true };
    });

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/llm")) {
        return new Response(
          JSON.stringify({
            mode: "local_gateway",
            provider_preset: "ollama",
            base_url: "http://127.0.0.1:11434/v1",
            model_name: "qwen2.5:7b",
            api_key_mask: "",
            key_version: 1,
            has_key: false,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/conversations") && (!init?.method || init.method === "GET")) {
        return new Response(JSON.stringify({ items: [] }), { status: 200 });
      }
      if (url.endsWith("/conversations") && init?.method === "POST") {
        return new Response(
          JSON.stringify({ id: 10, scope: "campus", title: "新会话", created_at: "", last_message_at: "", message_count: 0 }),
          { status: 200 },
        );
      }
      if (url.endsWith("/prepare-retrieval")) {
        prepareCalls += 1;
        const body = JSON.parse(String(init?.body || "{}"));
        seenClientRequestIds.push(body.client_request_id);
        // Calls 1..4 return replayed=false + new ticket (observation window: must discard new ticket!)
        // Call 5 (user clicks retry) returns replayed=true + authoritative assistant!
        if (prepareCalls <= 4) {
          return new Response(
            JSON.stringify({
              status: "ready",
              replayed: false,
              retrieval_ticket: `ticket-${prepareCalls}`,
              system_prompt: "SYS",
              user_prompt: "USR",
              evidence: [],
            }),
            { status: 200 },
          );
        }
        return new Response(
          JSON.stringify({
            status: "replayed",
            replayed: true,
            retrieval_ticket: null,
            assistant: makeAssistantMessage({ content: "最终权威回答 [1]" }),
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/commit-local-answer")) {
        // Simulate uncertain network disconnect during commit
        throw new TypeError("Failed to fetch");
      }
      return new Response(JSON.stringify({ items: [] }), { status: 200 });
    }) as unknown as typeof fetch;

    const wrapper = mount(AssistantPage, {
      global: { plugins: [router], stubs: { ElDialog: true } },
    });
    await flushPromises();

    await wrapper.find(".composer-input").setValue("奖学金标准是多少？");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();

    // During 2s + 4s + 8s observation window: ZERO extra local model generations!
    expect(streamCount).toBe(1);
    await vi.advanceTimersByTimeAsync(2000);
    await flushPromises();
    expect(streamCount).toBe(1);
    await vi.advanceTimersByTimeAsync(4000);
    await flushPromises();
    expect(streamCount).toBe(1);
    await vi.advanceTimersByTimeAsync(8000);
    await flushPromises();
    expect(streamCount).toBe(1);

    // After observation window ends, UI enters unknown/pending with retry button
    expect(wrapper.find('[data-testid="split-unknown-pending-banner"]').exists()).toBe(true);
    expect(prepareCalls).toBe(4);
    expect(new Set(seenClientRequestIds).size).toBe(1);

    // User clicks retry -> SAME client_request_id -> prepare returns replayed=true -> zero extra generation!
    await wrapper.find('[data-testid="split-retry-btn"]').trigger("click");
    await flushPromises();
    expect(prepareCalls).toBe(5);
    expect(new Set(seenClientRequestIds).size).toBe(1);
    expect(streamCount).toBe(1);
    expect(wrapper.text()).toContain("最终权威回答");
    wrapper.unmount();
  });

  it("P2-08: displays authoritative refuse/clarify directly when reconcile prepare returns replayed=false && retrieval_ticket==null && assistant!=null", async () => {
    vi.useFakeTimers();
    const { invoke, emit } = installDesktopGatewayMock();

    invoke.mockImplementation(async (cmd: string, args?: any) => {
      if (cmd === "local_gateway_chat_start") {
        const reqId = args.req.request_id;
        queueMicrotask(() => {
          emit("local-gateway://done", { request_id: reqId, text: "草稿", finish_reason: "stop" });
        });
        return { accepted: true };
      }
      return { cancelled: true };
    });

    let prepCount = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/llm")) {
        return new Response(
          JSON.stringify({
            mode: "local_gateway",
            provider_preset: "magpie",
            base_url: "http://127.0.0.1:3425/v1",
            model_name: "qwen",
            api_key_mask: "",
            key_version: 1,
            has_key: false,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/conversations") && init?.method === "POST") {
        return new Response(
          JSON.stringify({ id: 11, scope: "campus", title: "新会话", created_at: "", last_message_at: "", message_count: 0 }),
          { status: 200 },
        );
      }
      if (url.endsWith("/prepare-retrieval")) {
        prepCount += 1;
        if (prepCount === 1) {
          return new Response(
            JSON.stringify({
              status: "ready",
              replayed: false,
              retrieval_ticket: "ticket-1",
              system_prompt: "SYS",
              user_prompt: "USR",
              evidence: [],
            }),
            { status: 200 },
          );
        }
        // P2-08 terminal refuse/clarify branch
        return new Response(
          JSON.stringify({
            status: "refused",
            replayed: false,
            retrieval_ticket: null,
            assistant: makeAssistantMessage({
              id: 601,
              content: "当前可用资料中没有找到能支持回答的片段。",
              answer_status: "refused",
              reason_code: "NO_EVIDENCE",
            }),
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/commit-local-answer")) {
        return new Response(JSON.stringify({ code: "TICKET_REPLAYED", message: "票据已使用" }), { status: 409 });
      }
      return new Response(JSON.stringify({ items: [] }), { status: 200 });
    }) as unknown as typeof fetch;

    const wrapper = mount(AssistantPage, {
      global: { plugins: [router], stubs: { ElDialog: true } },
    });
    await flushPromises();

    await wrapper.find(".composer-input").setValue("无依据问题");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();

    expect(wrapper.find('[data-testid="split-unknown-pending-banner"]').exists()).toBe(false);
    expect(wrapper.text()).toContain("当前可用资料中没有找到能支持回答的片段。");
    expect(prepCount).toBe(2);
    wrapper.unmount();
  });

  it("V9: displays memory-only offline local answer with mandatory honesty badge and zero cloud calls", async () => {
    Object.defineProperty(navigator, "onLine", { value: false, configurable: true });
    isOnlineRef.value = false;
    try {
      const { invoke, emit } = installDesktopGatewayMock();
      const fetchSpy = vi.fn();
      globalThis.fetch = fetchSpy as unknown as typeof fetch;

      invoke.mockImplementation(async (cmd: string, args?: any) => {
        if (cmd === "local_gateway_chat_start") {
          const reqId = args.req.request_id;
          queueMicrotask(() => {
            emit("local-gateway://done", { request_id: reqId, text: "离线本机生成结果", finish_reason: "stop" });
          });
          return { accepted: true };
        }
        return { cancelled: true };
      });

      const wrapper = mount(AssistantPage, {
        global: { plugins: [router], stubs: { ElDialog: true } },
      });
      await flushPromises();

      await wrapper.find(".composer-input").setValue("离线怎么查课表？");
      await wrapper.find("form.composer").trigger("submit");
      await flushPromises();

      expect(fetchSpy).not.toHaveBeenCalled();
      expect(wrapper.find('[data-testid="offline-answer-badge"]').text()).toContain(
        "离线本机回答 · 未同步 · 无云端检索票据",
      );
      expect(wrapper.text()).toContain("离线本机生成结果");
      expect(ApiError).toBeDefined();
      wrapper.unmount();
    } finally {
      Object.defineProperty(navigator, "onLine", { value: true, configurable: true });
    }
  });

  it("P2-4: reuses original client_request_id on same-text resend in unknown_pending, blocks new question until explicit abandon, then allocates new ID", async () => {
    vi.useFakeTimers();
    const { invoke, emit } = installDesktopGatewayMock();

    invoke.mockImplementation(async (cmd: string, args?: any) => {
      if (cmd === "local_gateway_chat_start") {
        const reqId = args.req.request_id;
        queueMicrotask(() => {
          emit("local-gateway://done", { request_id: reqId, text: "草稿回答", finish_reason: "stop" });
        });
        return { accepted: true };
      }
      return { cancelled: true };
    });

    const seenPrepRequests: Array<{ content: string; client_request_id: string }> = [];
    let prepCount = 0;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/llm")) {
        return new Response(
          JSON.stringify({
            mode: "local_gateway",
            provider_preset: "ollama",
            base_url: "http://127.0.0.1:11434/v1",
            model_name: "qwen2.5:7b",
            api_key_mask: "",
            key_version: 1,
            has_key: false,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/conversations") && init?.method === "POST") {
        return new Response(
          JSON.stringify({ id: 12, scope: "campus", title: "新会话", created_at: "", last_message_at: "", message_count: 0 }),
          { status: 200 },
        );
      }
      if (url.endsWith("/prepare-retrieval")) {
        prepCount += 1;
        const body = JSON.parse(String(init?.body || "{}"));
        seenPrepRequests.push({ content: body.content, client_request_id: body.client_request_id });
        // Calls 1..4 -> unknown_pending; Call 5 (same-text resend) -> stays unknown_pending via commit fail (5..8);
        // After explicit abandon, Call 9 (new question) -> returns terminal answered/replayed cleanly.
        if (prepCount <= 8) {
          return new Response(
            JSON.stringify({
              status: "ready",
              replayed: false,
              retrieval_ticket: `ticket-${prepCount}`,
              system_prompt: "SYS",
              user_prompt: "USR",
              evidence: [],
            }),
            { status: 200 },
          );
        }
        return new Response(
          JSON.stringify({
            status: "answered",
            replayed: false,
            retrieval_ticket: null,
            assistant: makeAssistantMessage({ id: 702, content: "全新问题回答" }),
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/commit-local-answer")) {
        throw new TypeError("Failed to fetch");
      }
      return new Response(JSON.stringify({ items: [] }), { status: 200 });
    }) as unknown as typeof fetch;

    const wrapper = mount(AssistantPage, {
      global: { plugins: [router], stubs: { ElDialog: true } },
    });
    await flushPromises();

    // 1. Trigger unknown_pending for question A
    await wrapper.find(".composer-input").setValue("奖学金标准是多少？");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();
    await vi.advanceTimersByTimeAsync(2000);
    await flushPromises();
    await vi.advanceTimersByTimeAsync(4000);
    await flushPromises();
    await vi.advanceTimersByTimeAsync(8000);
    await flushPromises();

    expect(wrapper.find('[data-testid="split-unknown-pending-banner"]').exists()).toBe(true);
    expect(prepCount).toBe(4);
    const originalRequestId = seenPrepRequests[0].client_request_id;

    // 2. Submitting a DIFFERENT new question is blocked with explicit notice (zero prepare calls!)
    await wrapper.find(".composer-input").setValue("图书馆可以续借多久？");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();
    expect(prepCount).toBe(4);
    expect(wrapper.text()).toContain("上一轮尚未确认同步");

    // 3. Re-submitting the SAME text routes to retryUnknownPending() and preserves original client_request_id
    await wrapper.find(".composer-input").setValue("奖学金标准是多少？");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();
    await vi.advanceTimersByTimeAsync(2000);
    await flushPromises();
    await vi.advanceTimersByTimeAsync(4000);
    await flushPromises();
    await vi.advanceTimersByTimeAsync(8000);
    await flushPromises();
    expect(prepCount).toBe(8);
    expect(seenPrepRequests.slice(0, 8).every((r) => r.client_request_id === originalRequestId)).toBe(true);

    // 4. Explicitly click "放弃草稿" then submit new question -> allocates a brand new client_request_id
    await wrapper.find('[data-testid="split-abandon-btn"]').trigger("click");
    await flushPromises();
    await wrapper.find(".composer-input").setValue("图书馆可以续借多久？");
    await wrapper.find("form.composer").trigger("submit");
    await flushPromises();
    expect(prepCount).toBe(9);
    expect(seenPrepRequests[8].content).toBe("图书馆可以续借多久？");
    expect(seenPrepRequests[8].client_request_id).not.toBe(originalRequestId);
    expect(wrapper.text()).toContain("全新问题回答");

    wrapper.unmount();
  });
});
