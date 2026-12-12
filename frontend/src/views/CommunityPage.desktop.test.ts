import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import { createPinia, setActivePinia } from "pinia";
import {
  reconcileDesktopRuntimeConfig,
  resetDesktopClientStateForTests,
  setDesktopAuthCredential,
} from "../api/client";
import { runSessionCleanupHooks } from "../api/desktop";
import CommunityPage from "./CommunityPage.vue";

class MockDesktopWebSocket {
  static OPEN = 1;
  static CLOSED = 3;
  static instances: MockDesktopWebSocket[] = [];
  readyState = 0;
  sent: string[] = [];
  closed = false;
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: ((e: { code?: number }) => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(public url: string) {
    MockDesktopWebSocket.instances.push(this);
  }
  send(data: string) {
    this.sent.push(data);
  }
  close() {
    this.closed = true;
    this.readyState = 3;
  }
}

describe("M4-A CommunityPage.desktop (V6 WSS auth first-frame, 4001/4003/4004 & A->B close)", () => {
  const originalFetch = globalThis.fetch;
  const originalWs = globalThis.WebSocket;
  let router: ReturnType<typeof createRouter>;

  beforeEach(async () => {
    setActivePinia(createPinia());
    MockDesktopWebSocket.instances = [];
    globalThis.WebSocket = MockDesktopWebSocket as unknown as typeof WebSocket;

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
    setDesktopAuthCredential({
      token: "ws-secret-bearer",
      tokenSha256: "a".repeat(64),
      gen: 2,
    });

    router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/community", name: "community", component: CommunityPage },
        { path: "/login", name: "login", component: { template: "<div>login</div>" } },
      ],
    });
    await router.push("/community");
    await router.isReady();

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/rooms")) {
        return new Response(
          JSON.stringify({ items: [{ id: 1, name: "校园讨论室", description: "", online: 3 }], restriction: null }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({ items: [] }), { status: 200 });
    }) as unknown as typeof fetch;
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    globalThis.WebSocket = originalWs;
    delete window.__TAURI__;
    resetDesktopClientStateForTests();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("connects via wss:// without token in URL, sends first-frame auth on open, and handles 4001 CAS clear + redirect", async () => {
    const invoke = vi.fn().mockResolvedValue({ cleared: true, gen: 3 });
    window.__TAURI__ = {
      core: { invoke },
      event: { listen: vi.fn().mockResolvedValue(() => {}) },
      window: {
        getCurrentWindow: () => ({
          startDragging: vi.fn(),
          minimize: vi.fn(),
          toggleMaximize: vi.fn(),
          close: vi.fn(),
          isMaximized: vi.fn(),
        }),
      },
    };

    const wrapper = mount(CommunityPage, { global: { plugins: [router] } });
    await flushPromises();

    expect(MockDesktopWebSocket.instances).toHaveLength(1);
    const ws = MockDesktopWebSocket.instances[0];
    expect(ws.url).toBe("wss://api.campus.edu/ws?room_id=1&last_event_seq=0");
    expect(ws.url).not.toContain("ws-secret-bearer");

    ws.readyState = 1;
    ws.onopen?.();
    expect(ws.sent).toEqual([JSON.stringify({ type: "auth", token: "ws-secret-bearer" })]);

    // 4001 close -> stops reconnect, CAS clears token, redirects to /login?reason=expired
    ws.onclose?.({ code: 4001 });
    await flushPromises();
    expect(invoke).toHaveBeenCalledWith("desktop_auth_clear_token", {
      origin: "https://api.campus.edu",
      expectedTokenSha256: "a".repeat(64),
      expectedGen: 2,
    });
    expect(router.currentRoute.value.path).toBe("/login");
    expect(router.currentRoute.value.query.reason).toBe("expired");
    expect(MockDesktopWebSocket.instances).toHaveLength(1);
    wrapper.unmount();
  });

  it("stops reconnecting on 4003/4004 and closes immediately when A->B session cleanup runs", async () => {
    vi.useFakeTimers();
    const wrapper = mount(CommunityPage, { global: { plugins: [router] } });
    await flushPromises();

    const ws = MockDesktopWebSocket.instances[0];
    ws.onclose?.({ code: 4003 });
    await vi.advanceTimersByTimeAsync(20_000);
    expect(MockDesktopWebSocket.instances).toHaveLength(1);
    wrapper.unmount();

    // Fresh mount to verify A->B session cleanup closes active socket immediately
    MockDesktopWebSocket.instances = [];
    const wrapper2 = mount(CommunityPage, { global: { plugins: [router] } });
    await flushPromises();
    const ws2 = MockDesktopWebSocket.instances[0];
    expect(ws2.closed).toBe(false);
    runSessionCleanupHooks();
    expect(ws2.closed).toBe(true);
    wrapper2.unmount();
  });

  it("M4-B1: switches rooms cleanly in desktop mode with first-frame auth, zero URL token, and stale socket isolation", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/rooms")) {
        return new Response(
          JSON.stringify({
            items: [
              { id: 1, name: "本校讨论室", description: "", online: 3, last_seq: 0, room_kind: "campus", school_id: 3442 },
              { id: 2, name: "全国讨论室", description: "", online: 8, last_seq: 0, room_kind: "national", school_id: null },
            ],
            restriction: null,
          }),
          { status: 200 },
        );
      }
      if (url.includes("/rooms/2/messages")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: 201,
                room_id: 2,
                room_seq: 1,
                sender: { id: 9, name: "全国同学", department: "" },
                content: "全国区消息",
                hidden: false,
                hidden_reason: "",
                reply_to: null,
                created_at: "2026-12-01T10:00:00Z",
                client_message_id: "nat-1",
              },
            ],
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({ items: [] }), { status: 200 });
    }) as unknown as typeof fetch;

    const wrapper = mount(CommunityPage, { global: { plugins: [router] } });
    await flushPromises();

    expect(MockDesktopWebSocket.instances).toHaveLength(1);
    const ws1 = MockDesktopWebSocket.instances[0];
    expect(ws1.url).toBe("wss://api.campus.edu/ws?room_id=1&last_event_seq=0");
    ws1.readyState = 1;
    ws1.onopen?.();
    expect(ws1.sent).toEqual([JSON.stringify({ type: "auth", token: "ws-secret-bearer" })]);

    // 切到全国区：旧 WS 关闭，新 WS 零 URL Token 且首帧发 auth
    await wrapper.find('[data-testid="zone-national"]').trigger("click");
    await flushPromises();

    expect(ws1.closed).toBe(true);
    expect(MockDesktopWebSocket.instances).toHaveLength(2);
    const ws2 = MockDesktopWebSocket.instances[1];
    expect(ws2.url).toBe("wss://api.campus.edu/ws?room_id=2&last_event_seq=1");
    expect(ws2.url).not.toContain("ws-secret-bearer");

    ws2.readyState = 1;
    ws2.onopen?.();
    expect(ws2.sent).toEqual([JSON.stringify({ type: "auth", token: "ws-secret-bearer" })]);

    // 旧房迟到帧严禁写入全国区
    ws1.onmessage?.({
      data: JSON.stringify({
        type: "event",
        seq: 1,
        event: {
          seq: 1,
          type: "message.created",
          message: {
            id: 101,
            room_id: 1,
            room_seq: 1,
            sender: { id: 5, name: "本校同学", department: "计算机学院" },
            content: "旧房串流内容",
            hidden: false,
            hidden_reason: "",
            reply_to: null,
            created_at: "2026-12-01T10:01:00Z",
            client_message_id: "old-1",
          },
        },
      }),
    });
    await flushPromises();
    expect(wrapper.text()).toContain("全国区消息");
    expect(wrapper.text()).not.toContain("旧房串流内容");

    // 4004 停止重连
    ws2.onclose?.({ code: 4004 });
    await flushPromises();
    expect(MockDesktopWebSocket.instances).toHaveLength(2);
    wrapper.unmount();
  });
});
