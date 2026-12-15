import { afterEach, describe, expect, it, vi } from "vitest";
import {
  api,
  apiBlob,
  ApiError,
  apiStream,
  apiUrl,
  beginDesktopHydration,
  clearWorkspaceContext,
  completeDesktopHydration,
  DESKTOP_NATIVE_AUTH_BRIDGE_ENABLED,
  getDesktopApiStatus,
  getDesktopBearerToken,
  libraryFileUrl,
  normalizeApiOrigin,
  onWorkspaceStale,
  reconcileDesktopRuntimeConfig,
  resetDesktopClientStateForTests,
  setCsrf,
  setDesktopBearerToken,
  setWorkspaceContext,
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

describe("M4-A desktopTransport & Web session contract (client.ts)", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    onWorkspaceStale(null);
    clearWorkspaceContext();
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
    await expect(api("/system/bootstrap")).rejects.toMatchObject({ code: "API_ORIGIN_MISMATCH" });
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

  it("disables JS plaintext Bearer injection on desktop (Golf §2) while keeping credentials:omit, redirect:error, and zero CSRF", async () => {
    expect(DESKTOP_NATIVE_AUTH_BRIDGE_ENABLED).toBe(false);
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
    expect(getDesktopBearerToken()).toBe("");

    expect(apiUrl("/today")).toBe("https://api.campus.edu/api/v1/today");
    expect(libraryFileUrl(7, 2)).toBe("https://api.campus.edu/api/v1/library/7/file?version=2");

    await api("/today", { method: "GET" });
    const [getUrl, getInit] = fetchSpy.mock.calls[0];
    expect(getUrl).toBe("https://api.campus.edu/api/v1/today");
    expect(getInit.credentials).toBe("omit");
    expect(getInit.redirect).toBe("error");
    expect(getInit.headers.Authorization).toBeUndefined();
    expect(getInit.headers["X-CSRF-Token"]).toBeUndefined();
    expect(getInit.headers["Content-Type"]).toBeUndefined();

    await api("/tasks", { method: "POST", body: { title: "t1" } });
    const [, postInit] = fetchSpy.mock.calls[1];
    expect(postInit.headers["Content-Type"]).toBe("application/json");
    expect(postInit.headers["X-CSRF-Token"]).toBeUndefined();
    expect(postInit.headers.Authorization).toBeUndefined();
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
    expect(blobInit.headers.Authorization).toBeUndefined();
  });

  it("Web mode attaches X-CSRF-Token and X-Workspace-* preconditions on writes & /sync/pull, retries once on 403 CSRF_INVALID, and notifies on 409 WORKSPACE_STALE", async () => {
    const staleSpy = vi.fn();
    onWorkspaceStale(staleSpy);
    setCsrf("csrf-v1");
    setWorkspaceContext("ws-web-001", 3);

    const calls: Array<{ url: string; method: string; headers: Record<string, string> }> = [];
    let postAttempt = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      const headers = { ...((init?.headers as Record<string, string>) || {}) };
      calls.push({ url, method, headers });

      if (url === "/api/v1/tasks" && method === "POST") {
        postAttempt += 1;
        if (postAttempt === 1) {
          return new Response(
            JSON.stringify({ code: "CSRF_INVALID", message: "csrf invalid" }),
            { status: 403 },
          );
        }
        return new Response(JSON.stringify({ id: 9, title: "ok" }), { status: 200 });
      }
      if (url === "/api/v1/system/bootstrap") {
        return new Response(
          JSON.stringify({
            auth_mode: "local",
            workspace_id: "ws-web-001",
            generation: 3,
            owner_id: 7,
            is_demo: false,
            csrf_token: "csrf-v2",
          }),
          { status: 200 },
        );
      }
      if (url.startsWith("/api/v1/sync/pull")) {
        return new Response(JSON.stringify({ items: [], has_more: false }), { status: 200 });
      }
      if (url === "/api/v1/plans" && method === "POST") {
        return new Response(
          JSON.stringify({ code: "WORKSPACE_STALE", message: "stale generation" }),
          { status: 409 },
        );
      }
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }) as unknown as typeof fetch;

    // 1) POST /tasks -> 403 CSRF_INVALID -> GET /system/bootstrap (same ws/gen) -> retry with new CSRF
    const res = await api<{ id: number }>("/tasks", { method: "POST", body: { title: "t1" } });
    expect(res.id).toBe(9);
    expect(calls[0].headers["X-CSRF-Token"]).toBe("csrf-v1");
    expect(calls[0].headers["X-Workspace-Id"]).toBe("ws-web-001");
    expect(calls[0].headers["X-Workspace-Generation"]).toBe("3");
    expect(calls[1].url).toBe("/api/v1/system/bootstrap");
    expect(calls[2].headers["X-CSRF-Token"]).toBe("csrf-v2");
    expect(calls[2].headers["X-Workspace-Id"]).toBe("ws-web-001");
    expect(calls[2].headers["X-Workspace-Generation"]).toBe("3");

    // 2) GET /sync/pull includes X-Workspace-* precondition headers (no CSRF on GET)
    await api("/sync/pull?cursor=-1");
    const pullCall = calls.find((c) => c.url.startsWith("/api/v1/sync/pull"))!;
    expect(pullCall.headers["X-Workspace-Id"]).toBe("ws-web-001");
    expect(pullCall.headers["X-Workspace-Generation"]).toBe("3");
    expect(pullCall.headers["X-CSRF-Token"]).toBeUndefined();

    // 3) 409 WORKSPACE_STALE invokes workspaceStaleHandler and throws ApiError(409)
    await expect(api("/plans", { method: "POST", body: { title: "p1" } })).rejects.toMatchObject({
      code: "WORKSPACE_STALE",
      status: 409,
    });
    expect(staleSpy).toHaveBeenCalledTimes(1);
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

  it("apiStream parses split UTF-8 SSE frames, omits plaintext Bearer on desktop, and enforces 64 KiB frame cap with reader cleanup", async () => {
    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://api.campus.edu",
    });
    reconcileDesktopRuntimeConfig(makeRuntimeConfig({ api_origin: "https://api.campus.edu" }));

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
    expect(init.headers.Authorization).toBeUndefined();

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
