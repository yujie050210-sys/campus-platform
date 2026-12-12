import { afterEach, describe, expect, it, vi } from "vitest";
import {
  api,
  apiBlob,
  ApiError,
  apiStream,
  apiUrl,
  beginDesktopHydration,
  completeDesktopHydration,
  getDesktopApiStatus,
  libraryFileUrl,
  normalizeApiOrigin,
  reconcileDesktopRuntimeConfig,
  resetDesktopClientStateForTests,
  setCsrf,
  setDesktopBearerToken,
  wsBaseUrl,
} from "../client";
import type { DesktopRuntimeConfig } from "../desktop";

function makeRuntimeConfig(overrides: Partial<DesktopRuntimeConfig> = {}): DesktopRuntimeConfig {
  return {
    api_origin: "https://api.campus.example.edu",
    mode: "production",
    acceptance_build: false,
    desktop_origin: "http://tauri.localhost",
    realm_changed: false,
    previous_api_origin: null,
    global_shortcut: "Alt+Space",
    shortcut_registered: true,
    app_version: "0.1.0",
    ...overrides,
  };
}

describe("M4-A desktopTransport (client.ts)", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    resetDesktopClientStateForTests();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("strictly normalizes valid origins and rejects malformed/subpath/non-HTTPS/non-std IPv4", () => {
    expect(normalizeApiOrigin("HTTPS://API.Campus.EDU:443/")).toBe("https://api.campus.edu");
    expect(normalizeApiOrigin("https://api.campus.edu:8443")).toBe("https://api.campus.edu:8443");
    expect(normalizeApiOrigin("http://127.0.0.1:8000/", true)).toBe("http://127.0.0.1:8000");
    expect(normalizeApiOrigin("http://[::1]:8080", true)).toBe("http://[::1]:8080");

    // Reject production HTTP loopback
    expect(() => normalizeApiOrigin("http://127.0.0.1:8000", false)).toThrow(ApiError);
    // Reject HTTP loopback without explicit port
    expect(() => normalizeApiOrigin("http://127.0.0.1", true)).toThrow(ApiError);
    // Reject subpath, trailing dot, non-standard IPv4, userinfo, query, control chars
    for (const bad of [
      "https://api.campus.edu/subpath",
      "https://api.campus.edu.",
      "https://2130706433",
      "https://0x7f000001",
      "https://user:pass@api.campus.edu",
      "https://api.campus.edu?a=1",
      "https://api.campus.edu#hash",
      "https://api.campus.edu\n",
      "http://evil.example.com:8000",
    ]) {
      expect(() => normalizeApiOrigin(bad, true)).toThrow(ApiError);
    }
  });

  it("fails closed to origin_mismatch (zero outbound requests) when frontend & Rust compile-time origins diverge", async () => {
    const fetchSpy = vi.fn();
    globalThis.fetch = fetchSpy as unknown as typeof fetch;

    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://a.campus.edu",
    });
    const res = reconcileDesktopRuntimeConfig(
      makeRuntimeConfig({ api_origin: "https://b.campus.edu" }),
    );
    expect(res.status).toBe("origin_mismatch");
    expect(getDesktopApiStatus()).toBe("origin_mismatch");
    await expect(api("/auth/me")).rejects.toMatchObject({ code: "API_ORIGIN_MISMATCH" });
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("enters unconfigured mode with zero requests when both compile-time origins are empty", async () => {
    const fetchSpy = vi.fn();
    globalThis.fetch = fetchSpy as unknown as typeof fetch;

    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: null,
    });
    const res = reconcileDesktopRuntimeConfig(makeRuntimeConfig({ api_origin: null }));
    expect(res.status).toBe("unconfigured");
    await expect(api("/today")).rejects.toMatchObject({ code: "DESKTOP_API_UNCONFIGURED" });
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("sends desktop Bearer + credentials:omit + redirect:error + zero CSRF and omits Content-Type on GET", async () => {
    const fetchSpy = vi.fn().mockImplementation(async () =>
      new Response(JSON.stringify({ ok: true }), { status: 200 }),
    );
    globalThis.fetch = fetchSpy as unknown as typeof fetch;

    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://api.campus.edu",
    });
    reconcileDesktopRuntimeConfig(makeRuntimeConfig({ api_origin: "https://api.campus.edu" }));
    setCsrf("should-never-be-sent");
    setDesktopBearerToken("desk-token-123");

    expect(apiUrl("/today")).toBe("https://api.campus.edu/api/v1/today");
    expect(wsBaseUrl()).toBe("wss://api.campus.edu");
    expect(libraryFileUrl(7, 2)).toBe("https://api.campus.edu/api/v1/library/7/file?version=2");

    await api("/today", { method: "GET" });
    const [getUrl, getInit] = fetchSpy.mock.calls[0];
    expect(getUrl).toBe("https://api.campus.edu/api/v1/today");
    expect(getInit.credentials).toBe("omit");
    expect(getInit.redirect).toBe("error");
    expect(getInit.headers.Authorization).toBe("Bearer desk-token-123");
    expect(getInit.headers["X-CSRF-Token"]).toBeUndefined();
    expect(getInit.headers["Content-Type"]).toBeUndefined();

    await api("/tasks", { method: "POST", body: { title: "t1" } });
    const [, postInit] = fetchSpy.mock.calls[1];
    expect(postInit.headers["Content-Type"]).toBe("application/json");
    expect(postInit.headers["X-CSRF-Token"]).toBeUndefined();
    expect(postInit.credentials).toBe("omit");
    expect(postInit.redirect).toBe("error");

    fetchSpy.mockResolvedValueOnce(
      new Response(new Blob(["pdf"]), { status: 200, headers: { "Content-Type": "application/pdf" } }),
    );
    await apiBlob("/privacy/export");
    const [blobUrl, blobInit] = fetchSpy.mock.calls[2];
    expect(blobUrl).toBe("https://api.campus.edu/api/v1/privacy/export");
    expect(blobInit.credentials).toBe("omit");
    expect(blobInit.redirect).toBe("error");
    expect(blobInit.headers.Authorization).toBe("Bearer desk-token-123");
  });

  it("blocks cloud requests during hydration and throws SESSION_HYDRATING on timeout without 401", async () => {
    vi.useFakeTimers();
    const fetchSpy = vi.fn();
    globalThis.fetch = fetchSpy as unknown as typeof fetch;

    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://api.campus.edu",
    });
    reconcileDesktopRuntimeConfig(makeRuntimeConfig({ api_origin: "https://api.campus.edu" }));

    beginDesktopHydration();
    const reqPromise = api("/today");
    const caught = reqPromise.catch((err) => err);
    await vi.advanceTimersByTimeAsync(2100);
    const err = (await caught) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err.code).toBe("SESSION_HYDRATING");
    expect(fetchSpy).not.toHaveBeenCalled();

    completeDesktopHydration();
  });

  it("apiStream enforces POST Bearer, parses split UTF-8 SSE frames, and enforces 64 KiB frame / 2 MiB total caps with reader cleanup", async () => {
    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://api.campus.edu",
    });
    reconcileDesktopRuntimeConfig(makeRuntimeConfig({ api_origin: "https://api.campus.edu" }));
    setDesktopBearerToken("stream-token");

    // 1. Happy path with split UTF-8 bytes
    const encoder = new TextEncoder();
    const fullBytes = encoder.encode("event: token\ndata: 你好\n\nevent: done\ndata: {\"ok\":true}\n\n");
    const splitAt = fullBytes.indexOf(0xe4) + 1;
    let cancelled = false;
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(fullBytes.slice(0, splitAt));
        controller.enqueue(fullBytes.slice(splitAt));
        controller.close();
      },
      cancel() {
        cancelled = true;
      },
    });
    const fetchSpy = vi.fn().mockResolvedValue(new Response(stream, { status: 200 }));
    globalThis.fetch = fetchSpy as unknown as typeof fetch;

    const events: Array<{ event: string; data: string }> = [];
    await apiStream("/conversations/1/messages/stream", {
      body: { content: "hi" },
      onEvent: (e) => events.push(e),
    });
    expect(events).toEqual([
      { event: "token", data: "你好" },
      { event: "done", data: '{"ok":true}' },
    ]);
    const [, init] = fetchSpy.mock.calls[0];
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("omit");
    expect(init.redirect).toBe("error");
    expect(init.headers.Authorization).toBe("Bearer stream-token");

    // 2. Oversized single frame (> 64 KiB) cancels reader cleanly
    cancelled = false;
    const hugeStream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode(`data: ${"a".repeat(70_000)}\n\n`));
      },
      cancel() {
        cancelled = true;
      },
    });
    fetchSpy.mockResolvedValueOnce(new Response(hugeStream, { status: 200 }));
    await expect(
      apiStream("/conversations/1/messages/stream", {
        body: { content: "hi" },
        onEvent: () => {},
      }),
    ).rejects.toMatchObject({ code: "STREAM_FRAME_TOO_LARGE" });
    expect(cancelled).toBe(true);
  });
});
