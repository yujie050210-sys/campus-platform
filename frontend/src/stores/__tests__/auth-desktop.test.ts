import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import {
  clearWorkspaceContext,
  DESKTOP_NATIVE_AUTH_BRIDGE_ENABLED,
  getCsrf,
  getDesktopBearerToken,
  getWorkspaceContext,
  resetDesktopClientStateForTests,
} from "../../api/client";
import {
  registerActiveGatewayRequest,
  registerSessionCleanupHook,
} from "../../api/desktop";
import { CampusLocalDB, closeActiveUserDb, getActiveLocalDb } from "../../offline/db";
import { clearLastUser, readLastUser, saveLastUser, uninstallAuthFetchGuard } from "../../offline/network";
import { createTaskLocal } from "../../offline/repository";
import { getSyncSnapshot, stopSync } from "../../offline/syncEngine";
import { extractAndClearTicketFromHash, useAuth } from "../auth";

function makeBootstrapPayload(overrides: Record<string, unknown> = {}) {
  return {
    auth_mode: "local",
    workspace_id: "81fd84f4-9863-49b1-9378-c3ef782fd735",
    generation: 1,
    owner_id: 7,
    is_demo: true,
    profile: {
      display_name: "同学",
      department: "人工智能学院",
      grade: "2023级",
      major: "软件工程",
      graduation_year: 2027,
      school_id: 3442,
      school_name: "重庆文理学院",
    },
    capabilities: {
      study: true,
      govern: true,
      sync: true,
      demo_reset: true,
      desktop_gateway: false,
    },
    generation_model: { provider: "mock", model: "mock-extractive-v1" },
    embedding_model: { provider: "hash", model: "mock-hash-bigram-v1", dimension: 256 },
    csrf_token: "csrf-boot-1",
    expires_at: "2026-12-16T04:00:00Z",
    ...overrides,
  };
}

function setupMockTauri(invokeImpl: (cmd: string, args?: any) => Promise<any>) {
  const invoke = vi.fn(invokeImpl);
  window.__TAURI__ = {
    core: { invoke },
    event: { listen: vi.fn().mockResolvedValue(() => {}) },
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
  return invoke;
}

describe("System session contract, launcher ticket exchange, demo reset idempotency & desktop native-bridge-closed policy", () => {
  const originalFetch = globalThis.fetch;

  afterEach(async () => {
    await stopSync({ bumpEpoch: true }).catch(() => {});
    await closeActiveUserDb().catch(() => {});
    uninstallAuthFetchGuard();
    globalThis.fetch = originalFetch;
    clearLastUser();
    clearWorkspaceContext();
    delete window.__TAURI__;
    resetDesktopClientStateForTests();
    window.history.replaceState(null, "", "/");
    for (const name of [
      "campus_local_w_81fd84f4-9863-49b1-9378-c3ef782fd735_g1_u7",
      "campus_local_w_81fd84f4-9863-49b1-9378-c3ef782fd735_g2_u7",
    ]) {
      await CampusLocalDB.delete(name).catch(() => {});
    }
    vi.restoreAllMocks();
  });

  it("extracts #ticket from URL hash, immediately clears URL hash via replaceState, exchanges POST /system/session, and bootstraps workspace", async () => {
    setActivePinia(createPinia());
    window.history.replaceState(null, "", "/today?view=1#ticket=one-time-secret-ticket&keep=yes");

    const replaceSpy = vi.spyOn(window.history, "replaceState");
    const calls: Array<{ url: string; method: string; headers: Record<string, string>; body?: string }> = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      calls.push({
        url,
        method,
        headers: { ...((init?.headers as Record<string, string>) || {}) },
        body: typeof init?.body === "string" ? init.body : undefined,
      });
      if (url.endsWith("/api/v1/system/session") && method === "POST") {
        // Ticket must ALREADY be cleared from window.location.hash before network request runs
        expect(window.location.hash).not.toContain("one-time-secret-ticket");
        return new Response(
          JSON.stringify({
            workspace_id: "81fd84f4-9863-49b1-9378-c3ef782fd735",
            generation: 1,
            csrf_token: "csrf-from-session",
            expires_at: "2026-12-16T04:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/system/bootstrap")) {
        return new Response(JSON.stringify(makeBootstrapPayload()), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/sync/pull")) {
        return new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
        });
      }
      return new Response("{}", { status: 200 });
    }) as unknown as typeof fetch;

    const auth = useAuth();
    const ok = await auth.bootstrap();
    expect(ok).toBe(true);
    expect(replaceSpy).toHaveBeenCalled();
    expect(window.location.hash).toBe("#keep=yes");
    expect(extractAndClearTicketFromHash()).toBeNull();

    const sessionCall = calls.find((c) => c.url.endsWith("/api/v1/system/session"));
    expect(sessionCall).toBeDefined();
    expect(sessionCall!.body).toBe(JSON.stringify({ ticket: "one-time-secret-ticket" }));
    expect(sessionCall!.headers["X-CSRF-Token"]).toBeUndefined();
    expect(sessionCall!.headers["X-Workspace-Id"]).toBeUndefined();

    expect(auth.workspaceId).toBe("81fd84f4-9863-49b1-9378-c3ef782fd735");
    expect(auth.generation).toBe(1);
    expect(auth.ownerId).toBe(7);
    expect(auth.isDemo).toBe(true);
    expect(auth.capabilities.govern).toBe(true);
    expect(auth.capabilities.study).toBe(true);
    expect(getCsrf()).toBe("csrf-boot-1");
    expect(getWorkspaceContext()).toEqual({
      workspaceId: "81fd84f4-9863-49b1-9378-c3ef782fd735",
      generation: 1,
    });
    expect(getActiveLocalDb()?.name).toBe(
      "campus_local_w_81fd84f4-9863-49b1-9378-c3ef782fd735_g1_u7",
    );
    expect(readLastUser()?.workspace_id).toBe("81fd84f4-9863-49b1-9378-c3ef782fd735");
    expect(readLastUser()?.generation).toBe(1);
  });

  it("clears empty #ticket= from URL hash via replaceState and returns null", () => {
    window.history.replaceState(null, "", "/today#ticket=&tab=plans");
    const replaceSpy = vi.spyOn(window.history, "replaceState");
    expect(extractAndClearTicketFromHash()).toBeNull();
    expect(replaceSpy).toHaveBeenCalled();
    expect(window.location.hash).toBe("#tab=plans");

    window.history.replaceState(null, "", "/today#ticket=");
    expect(extractAndClearTicketFromHash()).toBeNull();
    expect(window.location.hash).toBe("");
  });

  it("falls back to restoreOfflineWorkspace when #ticket exchange encounters a network error", async () => {
    setActivePinia(createPinia());
    const wsId = "81fd84f4-9863-49b1-9378-c3ef782fd735";
    saveLastUser(
      {
        id: 7,
        username: "local-owner",
        role: "student",
        display_name: "离线同学",
        department: "人工智能学院",
        grade: "2023级",
      },
      false,
      { workspace_id: wsId, generation: 1, is_demo: true },
    );

    window.history.replaceState(null, "", "/today#ticket=offline-launcher-ticket");
    globalThis.fetch = vi.fn().mockRejectedValue(new TypeError("Failed to fetch")) as unknown as typeof fetch;

    const auth = useAuth();
    const ok = await auth.bootstrap();
    expect(ok).toBe(true);
    expect(window.location.hash).toBe("");
    expect(auth.offlineSession).toBe(true);
    expect(auth.sessionExpired).toBe(false);
    expect(auth.workspaceId).toBe(wsId);
    expect(auth.generation).toBe(1);
    expect(auth.user?.id).toBe(7);
    expect(getActiveLocalDb()?.name).toBe(`campus_local_w_${wsId}_g1_u7`);
  });

  it("handles 401 on refresh GET /system/bootstrap by pausing sync, keeping pending outbox intact, and showing launcher reopen state", async () => {
    setActivePinia(createPinia());

    let bootStatus = 200;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/system/bootstrap")) {
        if (bootStatus === 401) {
          return new Response(
            JSON.stringify({ code: "UNAUTHORIZED", message: "会话已过期" }),
            { status: 401 },
          );
        }
        return new Response(JSON.stringify(makeBootstrapPayload()), { status: 200 });
      }
      if (url.includes("/api/v1/sync/pull")) {
        return new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
        });
      }
      return new Response("{}", { status: 200 });
    }) as unknown as typeof fetch;

    const auth = useAuth();
    expect(await auth.bootstrap()).toBe(true);

    const db = getActiveLocalDb()!;
    await createTaskLocal(db, {
      title: "Pending before 401",
      scheduled_date: "2026-12-15",
      estimated_minutes: 30,
    });
    expect(await db.sync_outbox.count()).toBe(1);

    // Refresh returns 401 -> sync paused, pending outbox preserved, launcher reopen prompt set
    bootStatus = 401;
    expect(await auth.bootstrap()).toBe(false);
    expect(auth.sessionExpired).toBe(true);
    expect(auth.error).toContain("启动器");
    expect(auth.user).toBeNull();
    expect(getCsrf()).toBe("");
    expect((await getSyncSnapshot()).status).toBe("paused_auth");
    // Outbox is preserved in Dexie
    expect(await db.sync_outbox.count()).toBe(1);
  });

  it("supports idempotent POST /system/demo/reset with X-Idempotency-Key + workspace preconditions and switches Dexie generation on success", async () => {
    setActivePinia(createPinia());
    const invoke = setupMockTauri(async () => ({ updated: true, accepted: 0, rejected: 0, cancelled: true }));
    // Keep Web transport mode while mocking Tauri teardown hooks
    resetDesktopClientStateForTests({ desktopMode: false });

    let currentGen = 1;
    let resetAttempt = 0;
    const resetHeaders: Array<Record<string, string>> = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/api/v1/system/bootstrap")) {
        return new Response(
          JSON.stringify(makeBootstrapPayload({ generation: currentGen, csrf_token: `csrf-g${currentGen}` })),
          { status: 200 },
        );
      }
      if (url.endsWith("/api/v1/system/demo/reset") && method === "POST") {
        resetAttempt += 1;
        resetHeaders.push({ ...((init?.headers as Record<string, string>) || {}) });
        if (resetAttempt === 1) {
          return new Response(
            JSON.stringify({ code: "WORKSPACE_BUSY", message: "维护进行中，请重试" }),
            { status: 409 },
          );
        }
        currentGen = 2;
        return new Response(
          JSON.stringify({
            ok: true,
            workspace_id: "81fd84f4-9863-49b1-9378-c3ef782fd735",
            generation: 2,
            is_demo: true,
            replayed: false,
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/sync/pull")) {
        return new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), {
          status: 200,
        });
      }
      return new Response("{}", { status: 200 });
    }) as unknown as typeof fetch;

    const auth = useAuth();
    await auth.bootstrap();
    expect(auth.generation).toBe(1);
    const prevSessionGen = auth.sessionGen;

    const cleanupHook = vi.fn();
    const unreg = registerSessionCleanupHook(cleanupHook);
    registerActiveGatewayRequest("lgw_demo_g1");

    // 1st attempt encounters 409 WORKSPACE_BUSY -> retains idempotency key for retry
    await expect(auth.resetDemoWorkspace()).rejects.toMatchObject({ code: "WORKSPACE_BUSY", status: 409 });
    expect(auth.pendingDemoResetKey).not.toBe("");

    // 2nd attempt reuses exact same X-Idempotency-Key & original workspace/generation preconditions
    const res = await auth.resetDemoWorkspace();
    unreg();

    expect(res.ok).toBe(true);
    expect(res.generation).toBe(2);
    expect(resetHeaders).toHaveLength(2);
    expect(resetHeaders[1]["X-Idempotency-Key"]).toBe(resetHeaders[0]["X-Idempotency-Key"]);
    expect(resetHeaders[0]["X-Workspace-Id"]).toBe("81fd84f4-9863-49b1-9378-c3ef782fd735");
    expect(resetHeaders[0]["X-Workspace-Generation"]).toBe("1");
    expect(resetHeaders[1]["X-Workspace-Generation"]).toBe("1");
    expect(resetHeaders[0]["X-CSRF-Token"]).toBe("csrf-g1");

    // Isolation switch ran: sessionGen bumped, cleanup hooks fired, Dexie switched to g2 DB
    expect(cleanupHook).toHaveBeenCalledTimes(1);
    expect(invoke).toHaveBeenCalledWith("local_gateway_cancel", { req: { request_id: "lgw_demo_g1" } });
    expect(auth.sessionGen).toBeGreaterThan(prevSessionGen);
    expect(auth.generation).toBe(2);
    expect(getActiveLocalDb()?.name).toBe(
      "campus_local_w_81fd84f4-9863-49b1-9378-c3ef782fd735_g2_u7",
    );
  });

  it("desktop hydration validates compile-time origin fail-closed and NEVER reads plaintext Bearer tokens into JS (Golf §2)", async () => {
    expect(DESKTOP_NATIVE_AUTH_BRIDGE_ENABLED).toBe(false);
    setActivePinia(createPinia());
    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://a.campus.edu",
    });

    const invoke = setupMockTauri(async (cmd) => {
      if (cmd === "desktop_get_runtime_config") {
        return {
          api_origin: "https://b.campus.edu",
          mode: "production",
          acceptance_build: false,
          desktop_origin: "http://tauri.localhost",
          realm_changed: false,
          previous_api_origin: null,
          global_shortcut: "Alt+Space",
          shortcut_registered: true,
          app_version: "0.1.0",
        };
      }
      return {};
    });

    const auth = useAuth();
    await auth.hydrateDesktopSession();

    expect(auth.desktopApiStatus).toBe("origin_mismatch");
    expect(auth.desktopNativeAuthDisabled).toBe(true);
    expect(auth.capabilities.desktop_gateway).toBe(false);
    expect(auth.user).toBeNull();
    expect(getDesktopBearerToken()).toBe("");
    expect(getActiveLocalDb()).toBeNull();
    // Plaintext token IPC must NOT be invoked during desktop hydration in v1
    expect(invoke).not.toHaveBeenCalledWith("desktop_auth_load_token", expect.anything());
  });
});
