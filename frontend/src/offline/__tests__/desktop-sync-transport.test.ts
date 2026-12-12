import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  reconcileDesktopRuntimeConfig,
  resetDesktopClientStateForTests,
  setDesktopBearerToken,
} from "../../api/client";
import { closeActiveUserDb, openUserDb } from "../db";
import {
  bumpAuthSessionGen,
  installAuthFetchGuard,
  uninstallAuthFetchGuard,
} from "../network";
import { createTaskLocal } from "../repository";
import { setSyncCsrf, startSyncForUser, stopSync, syncNow } from "../syncEngine";

describe("M4-A desktop-sync-transport (syncEngine + network guard)", () => {
  const originalFetch = globalThis.fetch;

  afterEach(async () => {
    await stopSync({ bumpEpoch: true }).catch(() => {});
    await closeActiveUserDb().catch(() => {});
    uninstallAuthFetchGuard();
    globalThis.fetch = originalFetch;
    resetDesktopClientStateForTests();
    vi.restoreAllMocks();
  });

  it("sends sync push/pull via apiOrigin with Bearer + credentials:omit + redirect:error + zero CSRF, and skips 403 CSRF /auth/me retry", async () => {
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
    setDesktopBearerToken("sync-bearer-token");
    setSyncCsrf("legacy-csrf-should-not-be-sent");

    const calls: Array<{ url: string; init?: RequestInit }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, init });
      if (url.includes("/sync/push")) {
        return new Response(JSON.stringify({ code: "FORBIDDEN", message: "forbidden" }), { status: 403 });
      }
      return new Response(JSON.stringify({ items: [], next_cursor: 0, has_more: false }), { status: 200 });
    }) as unknown as typeof fetch;

    const user = {
      id: 77,
      username: "sync_stu",
      role: "student" as const,
      display_name: "Sync Stu",
      department: "CS",
      grade: "2023",
    };
    const db = await openUserDb(77);
    await createTaskLocal(db!, {
      title: "desktop sync task",
      scheduled_date: "2026-12-01",
      estimated_minutes: 30,
    });

    await startSyncForUser(user, { bumpPersistedEpoch: true });
    await syncNow();

    const pushCall = calls.find((c) => c.url.includes("/sync/push"));
    expect(pushCall).toBeDefined();
    expect(pushCall!.url).toBe("https://api.campus.edu/api/v1/sync/push");
    expect(pushCall!.init?.credentials).toBe("omit");
    expect(pushCall!.init?.redirect).toBe("error");
    const headers = (pushCall!.init?.headers || {}) as Record<string, string>;
    expect(headers.Authorization).toBe("Bearer sync-bearer-token");
    expect(headers["X-CSRF-Token"]).toBeUndefined();

    // Desktop Bearer 403 MUST NOT call /auth/me for CSRF refresh
    expect(calls.some((c) => c.url.includes("/auth/me"))).toBe(false);
  });

  it("installAuthFetchGuard only intercepts active apiOrigin /api/v1/ and never aborts local gateway loopback requests", async () => {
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

    let resolveLocal!: (r: Response) => void;
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("http://127.0.0.1:3425")) {
        return new Promise<Response>((r) => {
          resolveLocal = r;
        });
      }
      return new Promise<Response>(() => {});
    }) as unknown as typeof fetch;

    installAuthFetchGuard();
    const localReq = globalThis.fetch("http://127.0.0.1:3425/v1/models");
    const cloudReq = globalThis.fetch("https://api.campus.edu/api/v1/today").catch((e) => e);

    // Switching auth session aborts cloud API request but MUST NOT abort non-campus local gateway fetch
    bumpAuthSessionGen();
    const cloudErr = await cloudReq;
    expect(cloudErr?.code).toBe("SESSION_STALE");

    resolveLocal(new Response(JSON.stringify({ data: [] }), { status: 200 }));
    const localRes = await localReq;
    expect(localRes.status).toBe(200);
  });
});
