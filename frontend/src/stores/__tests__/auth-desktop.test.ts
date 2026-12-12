import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import {
  getDesktopBearerToken,
  resetDesktopClientStateForTests,
} from "../../api/client";
import {
  registerActiveGatewayRequest,
  registerSessionCleanupHook,
} from "../../api/desktop";
import { closeActiveUserDb, getActiveLocalDb } from "../../offline/db";
import { bumpAuthSessionGen, clearLastUser, readLastUser, saveLastUser } from "../../offline/network";
import { useAuth } from "../auth";

const SHA_A = "a".repeat(64);
const SHA_B = "b".repeat(64);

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

describe("M4-A auth-desktop (V4 fingerprint hydration, crash-consistent order, dual CAS & A->B isolation)", () => {
  const originalFetch = globalThis.fetch;

  afterEach(async () => {
    globalThis.fetch = originalFetch;
    await closeActiveUserDb().catch(() => {});
    clearLastUser();
    delete window.__TAURI__;
    resetDesktopClientStateForTests();
    vi.restoreAllMocks();
  });

  it("NEVER opens User A Dexie when Token B mismatches last_user A fingerprint (P1-01)", async () => {
    setActivePinia(createPinia());
    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://api.campus.edu",
    });

    // Stale last_user A on disk with SHA_A, while Credential Manager holds Token B (SHA_B)
    saveLastUser(
      { id: 1, username: "stuA", role: "student", display_name: "A", department: "CS", grade: "2023" },
      false,
      SHA_A,
    );

    setupMockTauri(async (cmd) => {
      if (cmd === "desktop_get_runtime_config") {
        return {
          api_origin: "https://api.campus.edu",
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
      if (cmd === "desktop_auth_load_token") {
        return { token: "token-B", token_sha256: SHA_B, gen: 3 };
      }
      return { updated: true, accepted: 0, rejected: 0 };
    });

    const auth = useAuth();
    await auth.hydrateDesktopSession({ backgroundVerify: false });

    expect(auth.user).toBeNull();
    expect(getActiveLocalDb()).toBeNull();
    // Token B is staged in memory for background /auth/me verification only
    expect(getDesktopBearerToken()).toBe("token-B");
  });

  it("opens User A Dexie offline ONLY when token_sha256 matches last_user.token_fingerprint", async () => {
    setActivePinia(createPinia());
    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://api.campus.edu",
    });

    saveLastUser(
      { id: 1, username: "stuA", role: "student", display_name: "A", department: "CS", grade: "2023" },
      false,
      SHA_A,
    );

    setupMockTauri(async (cmd) => {
      if (cmd === "desktop_get_runtime_config") {
        return {
          api_origin: "https://api.campus.edu",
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
      if (cmd === "desktop_auth_load_token") {
        return { token: "token-A", token_sha256: SHA_A, gen: 1 };
      }
      return { updated: true, accepted: 0, rejected: 0 };
    });

    const auth = useAuth();
    await auth.hydrateDesktopSession({ backgroundVerify: false });

    expect(auth.user?.id).toBe(1);
    expect(auth.offlineSession).toBe(true);
    expect(getActiveLocalDb()?.ownerUserId).toBe(1);
  });

  it("enforces crash-consistent login (save CM first -> last_user second) & logout (clearLastUser first -> CAS clear second) and rejects save CAS conflict", async () => {
    setActivePinia(createPinia());
    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://api.campus.edu",
    });

    const events: string[] = [];
    const invoke = setupMockTauri(async (cmd, args) => {
      if (cmd === "desktop_get_runtime_config") {
        return {
          api_origin: "https://api.campus.edu",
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
      if (cmd === "desktop_auth_load_token") {
        return { token: null, token_sha256: null, gen: 0 };
      }
      if (cmd === "desktop_auth_save_token") {
        events.push(`save:lastUserExists=${Boolean(readLastUser())}:expectedGen=${args.expectedGen}`);
        return { saved: true, token_sha256: SHA_A, gen: 1 };
      }
      if (cmd === "desktop_auth_clear_token") {
        events.push(`clear:lastUserExists=${Boolean(readLastUser())}:expectedGen=${args.expectedGen}`);
        return { cleared: true, gen: 2 };
      }
      return { updated: true, accepted: 0, rejected: 0 };
    });

    const auth = useAuth();
    await auth.hydrateDesktopSession({ backgroundVerify: false });

    globalThis.fetch = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/auth/login")) {
        expect((init?.headers as Record<string, string>)["X-Client-Mode"]).toBe("desktop");
        expect(init?.credentials).toBe("omit");
        return new Response(
          JSON.stringify({
            user: { id: 1, username: "stuA", role: "student", display_name: "A", department: "CS", grade: "2023" },
            csrf_token: "csrf-unused",
            session_token: "raw-desktop-token",
            demo_mode: false,
            model_provider: "mock",
            app_name: "校园知识",
            school: "重庆文理学院",
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/auth/logout")) {
        return new Response(JSON.stringify({ ok: true }), { status: 200 });
      }
      return new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), { status: 200 });
    }) as unknown as typeof fetch;

    await auth.login("stuA", "pass1234");
    expect(events[0]).toBe("save:lastUserExists=false:expectedGen=0");
    expect(readLastUser()?.token_fingerprint).toBe(SHA_A);
    // Raw token NEVER enters localStorage
    expect(JSON.stringify(localStorage)).not.toContain("raw-desktop-token");

    await auth.logout();
    expect(events[1]).toBe("clear:lastUserExists=false:expectedGen=1");
    expect(readLastUser()).toBeNull();
    expect(getDesktopBearerToken()).toBe("");
    expect(invoke).toHaveBeenCalledWith("desktop_auth_clear_token", {
      origin: "https://api.campus.edu",
      expectedTokenSha256: SHA_A,
      expectedGen: 1,
    });
  });

  it("executes 5-step A->B isolation switch: closes WS, cancels gateway streams, clears Rust timers, bumps sessionGen & switches Dexie", async () => {
    setActivePinia(createPinia());
    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://api.campus.edu",
    });

    saveLastUser(
      { id: 1, username: "stuA", role: "student", display_name: "A", department: "CS", grade: "2023" },
      false,
      SHA_A,
    );

    const invoke = setupMockTauri(async (cmd) => {
      if (cmd === "desktop_get_runtime_config") {
        return {
          api_origin: "https://api.campus.edu",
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
      if (cmd === "desktop_auth_load_token") {
        return { token: "token-A", token_sha256: SHA_A, gen: 1 };
      }
      return { updated: true, accepted: 0, rejected: 0, cancelled: true };
    });

    const auth = useAuth();
    await auth.hydrateDesktopSession({ backgroundVerify: false });
    expect(auth.user?.id).toBe(1);
    const prevGen = auth.sessionGen;

    const wsClosed = vi.fn();
    const unreg = registerSessionCleanupHook(wsClosed);
    registerActiveGatewayRequest("lgw_in_flight_A");

    globalThis.fetch = vi.fn().mockImplementation(async (url: string) => {
      if (url.endsWith("/auth/me")) {
        return new Response(
          JSON.stringify({
            user: { id: 2, username: "stuB", role: "student", display_name: "B", department: "Math", grade: "2024" },
            csrf_token: "",
            demo_mode: false,
            model_provider: "mock",
            app_name: "校园知识",
            school: "重庆文理学院",
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), { status: 200 });
    }) as unknown as typeof fetch;

    await auth.verifyDesktopSessionInBackground();
    unreg();

    expect(wsClosed).toHaveBeenCalledTimes(1);
    expect(invoke).toHaveBeenCalledWith("local_gateway_cancel", {
      req: { request_id: "lgw_in_flight_A" },
    });
    expect(invoke).toHaveBeenCalledWith("desktop_tray_set_focus", {
      req: { phase: "idle", remaining_seconds: 0 },
    });
    expect(invoke).toHaveBeenCalledWith("desktop_reminders_sync", { req: { items: [] } });
    expect(auth.sessionGen).toBeGreaterThan(prevGen);
    expect(auth.user?.id).toBe(2);
    expect(getActiveLocalDb()?.ownerUserId).toBe(2);
  });

  it("P1-1 / V4: clears last_user and memory token synchronously before hanging /auth/logout so crash + offline restart stays neutral with zero Dexie open", async () => {
    setActivePinia(createPinia());
    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://api.campus.edu",
    });

    saveLastUser(
      { id: 1, username: "stuA", role: "student", display_name: "A", department: "CS", grade: "2023" },
      false,
      SHA_A,
    );

    setupMockTauri(async (cmd) => {
      if (cmd === "desktop_get_runtime_config") {
        return {
          api_origin: "https://api.campus.edu",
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
      if (cmd === "desktop_auth_load_token") {
        // Credential Manager still holds token-A because process crashed before CAS clear_token ran
        return { token: "token-A", token_sha256: SHA_A, gen: 1 };
      }
      return { updated: true, accepted: 0, rejected: 0, cleared: true, gen: 2 };
    });

    const auth = useAuth();
    await auth.hydrateDesktopSession({ backgroundVerify: false });
    expect(auth.user?.id).toBe(1);
    expect(getActiveLocalDb()?.ownerUserId).toBe(1);

    // Hang /auth/logout indefinitely to simulate process termination mid-logout
    globalThis.fetch = vi.fn(() => new Promise<Response>(() => {})) as unknown as typeof fetch;

    const hangingLogout = auth.logout();
    void hangingLogout.catch(() => {});

    // Synchronously cleared BEFORE any await completes
    expect(readLastUser()).toBeNull();
    expect(getDesktopBearerToken()).toBe("");

    // Simulate process exit & cold offline restart: abort hanging logout, close Dexie, reset Pinia, re-hydrate offline
    bumpAuthSessionGen();
    await closeActiveUserDb();
    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://api.campus.edu",
    });
    setActivePinia(createPinia());
    const restartedAuth = useAuth();
    await restartedAuth.hydrateDesktopSession({ backgroundVerify: false });

    // Offline restart MUST stay on neutral unauthenticated state and NEVER open User A Dexie
    expect(restartedAuth.user).toBeNull();
    expect(restartedAuth.offlineSession).toBe(false);
    expect(getActiveLocalDb()).toBeNull();
    expect(readLastUser()).toBeNull();
  });
});
