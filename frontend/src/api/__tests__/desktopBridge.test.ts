import { afterEach, describe, expect, it, vi } from "vitest";
import {
  cancelLocalGatewayChat,
  clearDesktopToken,
  closeWindow,
  getDesktopRuntimeConfig,
  getDesktopUpdateStatus,
  isTauriRuntime,
  isWindowMaximized,
  listenDesktopEvent,
  listLocalGatewayModels,
  loadDesktopToken,
  minimizeWindow,
  saveDesktopToken,
  startLocalGatewayChat,
  startWindowDrag,
  syncDesktopReminders,
  syncDesktopTrayFocus,
  toggleMaximizeWindow,
} from "../desktop";
import { fetchLocalGatewayModels, streamLocalGatewayChat } from "../localGateway";

function installMockTauri() {
  const invoke = vi.fn();
  const listeners = new Map<string, Set<(evt: { event: string; id: number; payload: unknown }) => void>>();
  const listen = vi.fn(async (eventName: string, handler: (evt: any) => void) => {
    if (!listeners.has(eventName)) listeners.set(eventName, new Set());
    listeners.get(eventName)!.add(handler);
    return () => {
      listeners.get(eventName)?.delete(handler);
    };
  });
  const win = {
    startDragging: vi.fn().mockResolvedValue(undefined),
    minimize: vi.fn().mockResolvedValue(undefined),
    toggleMaximize: vi.fn().mockResolvedValue(undefined),
    close: vi.fn().mockResolvedValue(undefined),
    isMaximized: vi.fn().mockResolvedValue(true),
  };
  window.__TAURI__ = {
    core: { invoke },
    event: { listen },
    window: { getCurrentWindow: () => win },
  };
  const emit = (eventName: string, payload: unknown) => {
    for (const fn of listeners.get(eventName) ?? []) {
      fn({ event: eventName, id: 1, payload });
    }
  };
  return { invoke, listen, win, emit, listeners };
}

describe("M4-A desktopBridge (desktop.ts + localGateway.ts Rust IPC)", () => {
  afterEach(() => {
    delete window.__TAURI__;
    delete window.__TAURI_INTERNALS__;
    vi.restoreAllMocks();
  });

  it("returns false and degrades cleanly on Web without window.__TAURI__", async () => {
    expect(isTauriRuntime()).toBe(false);
    expect(await isWindowMaximized()).toBe(false);
    const unlisten = await listenDesktopEvent("desktop://focus-assistant", () => {});
    expect(typeof unlisten).toBe("function");
    unlisten();
  });

  it("invokes all 10 custom commands and 5 window controls with exact Rust IPC signatures", async () => {
    const { invoke, win } = installMockTauri();
    expect(isTauriRuntime()).toBe(true);

    invoke.mockResolvedValue({ ok: true });
    await getDesktopRuntimeConfig();
    expect(invoke).toHaveBeenLastCalledWith("desktop_get_runtime_config", undefined);

    await saveDesktopToken({ origin: "https://api.campus.edu", token: "tok1", expectedGen: 0 });
    expect(invoke).toHaveBeenLastCalledWith("desktop_auth_save_token", {
      origin: "https://api.campus.edu",
      token: "tok1",
      expectedGen: 0,
    });

    await loadDesktopToken("https://api.campus.edu");
    expect(invoke).toHaveBeenLastCalledWith("desktop_auth_load_token", {
      origin: "https://api.campus.edu",
    });

    await clearDesktopToken({
      origin: "https://api.campus.edu",
      expectedTokenSha256: "a".repeat(64),
      expectedGen: 1,
    });
    expect(invoke).toHaveBeenLastCalledWith("desktop_auth_clear_token", {
      origin: "https://api.campus.edu",
      expectedTokenSha256: "a".repeat(64),
      expectedGen: 1,
    });
    // Ensure force:true is never sent
    const clearArgs = invoke.mock.calls.at(-1)?.[1] as Record<string, unknown>;
    expect("force" in clearArgs).toBe(false);

    await listLocalGatewayModels({ preset: "ollama", loopback_host: "ipv4" });
    expect(invoke).toHaveBeenLastCalledWith("local_gateway_list_models", {
      req: { preset: "ollama", loopback_host: "ipv4" },
    });

    await startLocalGatewayChat({
      request_id: "lgw_test_1234",
      preset: "magpie",
      model: "qwen",
      messages: [{ role: "user", content: "hi" }],
    });
    expect(invoke).toHaveBeenLastCalledWith("local_gateway_chat_start", {
      req: {
        request_id: "lgw_test_1234",
        preset: "magpie",
        model: "qwen",
        messages: [{ role: "user", content: "hi" }],
      },
    });

    await cancelLocalGatewayChat("lgw_test_1234");
    expect(invoke).toHaveBeenLastCalledWith("local_gateway_cancel", {
      req: { request_id: "lgw_test_1234" },
    });

    await syncDesktopTrayFocus({ phase: "running", remaining_seconds: 600, ends_at_ms: 1700000000000 });
    expect(invoke).toHaveBeenLastCalledWith("desktop_tray_set_focus", {
      req: { phase: "running", remaining_seconds: 600, ends_at_ms: 1700000000000 },
    });

    await syncDesktopReminders([]);
    expect(invoke).toHaveBeenLastCalledWith("desktop_reminders_sync", { req: { items: [] } });

    await getDesktopUpdateStatus();
    expect(invoke).toHaveBeenLastCalledWith("desktop_get_update_status", undefined);

    await startWindowDrag();
    await minimizeWindow();
    await toggleMaximizeWindow();
    await closeWindow();
    expect(await isWindowMaximized()).toBe(true);
    expect(win.startDragging).toHaveBeenCalledTimes(1);
    expect(win.minimize).toHaveBeenCalledTimes(1);
    expect(win.toggleMaximize).toHaveBeenCalledTimes(1);
    expect(win.close).toHaveBeenCalledTimes(1);
  });

  it("serializes per-origin credential operations in FIFO order", async () => {
    const { invoke } = installMockTauri();
    const order: string[] = [];
    let releaseFirst!: () => void;
    invoke.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          order.push("start:save");
          releaseFirst = () => {
            order.push("end:save");
            resolve({ saved: true, token_sha256: "a".repeat(64), gen: 1 });
          };
        }),
    );
    invoke.mockImplementationOnce(async () => {
      order.push("start:clear");
      return { cleared: true, gen: 2 };
    });

    const p1 = saveDesktopToken({ origin: "https://api.campus.edu", token: "t1", expectedGen: 0 });
    const p2 = clearDesktopToken({
      origin: "https://api.campus.edu",
      expectedTokenSha256: "a".repeat(64),
      expectedGen: 1,
    });
    await new Promise((r) => setTimeout(r, 0));
    expect(order).toEqual(["start:save"]);
    releaseFirst();
    await Promise.all([p1, p2]);
    expect(order).toEqual(["start:save", "end:save", "start:clear"]);
  });

  it("routes localGateway models & streaming chat through Rust IPC and rejects non-preset ports", async () => {
    const { invoke, emit } = installMockTauri();

    invoke.mockResolvedValueOnce({ models: ["qwen2.5:7b"], endpoint_used: "http://127.0.0.1:11434/v1/models" });
    const res = await fetchLocalGatewayModels("http://127.0.0.1:11434/v1", { preset: "ollama" });
    expect(res.models).toEqual(["qwen2.5:7b"]);
    expect(invoke).toHaveBeenCalledWith("local_gateway_list_models", {
      req: { preset: "ollama", loopback_host: "ipv4" },
    });

    await expect(fetchLocalGatewayModels("http://127.0.0.1:9999/v1")).rejects.toMatchObject({
      code: "LOCAL_GATEWAY_INVALID_TARGET",
    });

    // Streaming chat via events
    invoke.mockResolvedValueOnce({ accepted: true });
    const chunks: string[] = [];
    const streamPromise = streamLocalGatewayChat({
      requestId: "lgw_stream_01",
      preset: "magpie",
      model: "qwen",
      messages: [{ role: "user", content: "hello" }],
      onChunk: (d) => chunks.push(d),
    });
    await new Promise((r) => setTimeout(r, 0));
    emit("local-gateway://chunk", { request_id: "lgw_stream_01", delta: "你" });
    emit("local-gateway://chunk", { request_id: "lgw_stream_01", delta: "好" });
    emit("local-gateway://done", { request_id: "lgw_stream_01", text: "你好", finish_reason: "stop" });
    const out = await streamPromise;
    expect(chunks).toEqual(["你", "好"]);
    expect(out.text).toBe("你好");
  });
});
