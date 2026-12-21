import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import { ElMessage } from "element-plus";
import {
  api,
  ApiError,
  clearWorkspaceContext,
  getCsrf,
  onUnauthorized,
  setCsrf,
  setWorkspaceContext,
} from "../../api/client";
import type { FocusSession, SystemBootstrapResponse, User } from "../../api/types";
import { useAuth } from "../../stores/auth";
import { useFocus } from "../../stores/focus";
import PrivacyPage from "../../views/PrivacyPage.vue";
import { cacheDocumentCatalog, cacheReaderDocument, removeCachedDoc, searchOfflineBm25 } from "../bm25";
import {
  assertWriteGate,
  buildLocalDbName,
  CampusLocalDB,
  clearPrivacyScopesLocal,
  closeActiveUserDb,
  getActiveLocalDb,
  getActiveOfflineUserId,
  getConflicts,
  getMetaValue,
  getRuntimeAuthEpoch,
  openUserDb,
  WriteGateError,
} from "../db";
import {
  AuthFormUnauthorizedError,
  bumpAuthSessionGen,
  clearLastUser,
  getAuthSessionGen,
  installAuthFetchGuard,
  isSessionStaleError,
  readLastUser,
  saveLastUser,
  uninstallAuthFetchGuard,
} from "../network";
import { createTaskLocal, saveSnapshot } from "../repository";
import {
  createAppUnauthorizedHandler,
  flushOutbox,
  getSyncSnapshot,
  setSyncCsrf,
  setSyncHooks,
  startSyncForUser,
  stopSync,
  syncNow,
} from "../syncEngine";
import {
  cleanupOfflineTestEnv,
  freshTestPinia,
  setNavigatorOnline,
  trackTestUserId,
} from "./testHelpers";

const WS_A = "ws-alpha-0001";
const WS_B = "ws-beta-0002";

function makeBootstrap(overrides: Partial<SystemBootstrapResponse> = {}): SystemBootstrapResponse {
  return {
    auth_mode: "local",
    workspace_id: WS_A,
    generation: 1,
    owner_id: 1,
    is_demo: false,
    profile: {
      display_name: "本地所有者",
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
      demo_reset: false,
      desktop_gateway: false,
    },
    generation_model: { provider: "mock", model: "mock-extractive-v1" },
    embedding_model: { provider: "hash", model: "mock-hash-bigram-v1", dimension: 256 },
    csrf_token: "csrf-ws-a-1",
    expires_at: "2026-12-16T04:00:00Z",
    ...overrides,
  };
}

const ownerUser: User = {
  id: 1,
  username: "local-owner",
  role: "student",
  display_name: "本地所有者",
  department: "人工智能学院",
  grade: "2023级",
};

const ownerUser2: User = {
  id: 2,
  username: "local-owner",
  role: "student",
  display_name: "工作区 B 所有者",
  department: "数学与大数据学院",
  grade: "2024级",
};

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("h5: Workspace session expiry, runtime epoch, generation/workspace Dexie isolation & write-gate", () => {
  const originalFetch = globalThis.fetch;

  afterEach(async () => {
    await stopSync({ bumpEpoch: true }).catch(() => {});
    await closeActiveUserDb().catch(() => {});
    uninstallAuthFetchGuard();
    globalThis.fetch = originalFetch;
    onUnauthorized(() => {});
    setSyncHooks({
      onAuthExpired: undefined,
      onCsrfRefreshed: undefined,
      onDataChanged: undefined,
      onWorkspaceStale: undefined,
    });
    clearWorkspaceContext();
    clearLastUser();
    setCsrf("");
    setSyncCsrf("");
    vi.restoreAllMocks();
    await cleanupOfflineTestEnv([1, 2]);
    for (const dbName of [
      buildLocalDbName(1, { workspaceId: WS_A, generation: 1 }),
      buildLocalDbName(1, { workspaceId: WS_A, generation: 2 }),
      buildLocalDbName(1, { workspaceId: WS_B, generation: 1 }),
      buildLocalDbName(2, { workspaceId: WS_B, generation: 1 }),
    ]) {
      await CampusLocalDB.delete(dbName).catch(() => {});
    }
  });

  it("bootstrap 401 touches ZERO Dexie, does not fabricate last_user, bumps runtimeAuthEpoch, and subsequent bootstrap aligns persisted epoch", async () => {
    freshTestPinia();
    setNavigatorOnline(true);
    const openSpy = vi.spyOn(CampusLocalDB.prototype, "open");
    const epochBefore = getRuntimeAuthEpoch();

    let authenticated = false;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/system/bootstrap")) {
        if (!authenticated) {
          return jsonResponse(401, { code: "UNAUTHORIZED", message: "未建立本机会话" });
        }
        return jsonResponse(200, makeBootstrap());
      }
      if (url.includes("/api/v1/sync/pull")) {
        return jsonResponse(200, { items: [], next_cursor: 0, has_more: false });
      }
      return jsonResponse(200, {});
    }) as typeof fetch;

    const auth = useAuth();
    expect(await auth.bootstrap()).toBe(false);
    expect(openSpy).not.toHaveBeenCalled();
    expect(getActiveLocalDb()).toBeNull();
    expect(readLastUser()).toBeNull();
    expect(auth.sessionExpired).toBe(true);
    expect(getRuntimeAuthEpoch()).toBeGreaterThan(epochBefore);

    // After session established via launcher, bootstrap 200 opens workspace DB and aligns epoch
    authenticated = true;
    expect(await auth.bootstrap()).toBe(true);
    const db = getActiveLocalDb()!;
    expect(db.name).toBe(buildLocalDbName(1, { workspaceId: WS_A, generation: 1 }));
    const persistedEpoch = await getMetaValue<number>(db, "auth_epoch", 0);
    expect(persistedEpoch).toBe(getRuntimeAuthEpoch());
  });

  it("preserves pending outbox across bootstrap 401 while DB is open and aligns persisted auth_epoch on recovery", async () => {
    freshTestPinia();
    setNavigatorOnline(true);

    const db = (await openUserDb(1, { workspaceId: WS_A, generation: 1 }))!;
    await createTaskLocal(db, { title: "Must survive 401", scheduled_date: "2026-12-15" });
    expect(await db.sync_outbox.count()).toBe(1);

    let fail401 = true;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/system/bootstrap")) {
        if (fail401) return jsonResponse(401, { code: "UNAUTHORIZED", message: "expired" });
        return jsonResponse(200, makeBootstrap());
      }
      if (url.includes("/api/v1/sync/pull")) {
        return jsonResponse(200, { items: [], next_cursor: 0, has_more: false });
      }
      if (url.endsWith("/api/v1/sync/push")) {
        return jsonResponse(200, { results: [] });
      }
      return jsonResponse(200, {});
    }) as typeof fetch;

    const auth = useAuth();
    expect(await auth.bootstrap()).toBe(false);
    expect((await getSyncSnapshot()).status).toBe("paused_auth");
    // Outbox preserved
    expect(await db.sync_outbox.count()).toBe(1);

    fail401 = false;
    expect(await auth.bootstrap()).toBe(true);
    const active = getActiveLocalDb()!;
    const persistedEpoch = await getMetaValue<number>(active, "auth_epoch", 0);
    expect(persistedEpoch).toBe(getRuntimeAuthEpoch());
  });

  it("isolates Dexie by (workspace_id, generation, owner_id) even for same numeric owner_id and enforces triple write-gate", async () => {
    freshTestPinia();
    setNavigatorOnline(false);

    const dbG1 = (await openUserDb(1, { workspaceId: WS_A, generation: 1 }))!;
    const epochG1 = getRuntimeAuthEpoch();
    await createTaskLocal(dbG1, { title: "Gen 1 Task", scheduled_date: "2026-12-15" });
    expect(await dbG1.study_tasks.count()).toBe(1);

    // Switch to generation 2 of SAME workspace & SAME owner_id=1 -> separate DB!
    const dbG2 = (await openUserDb(1, { workspaceId: WS_A, generation: 2 }))!;
    expect(dbG2.name).toBe(buildLocalDbName(1, { workspaceId: WS_A, generation: 2 }));
    expect(dbG2.name).not.toBe(dbG1.name);
    expect(await dbG2.study_tasks.count()).toBe(0);
    expect(await getMetaValue<number>(dbG2, "cursor", 0)).toBe(-1);

    // Delayed callback holding dbG1 + epochG1 fails triple write-gate
    await expect(assertWriteGate(dbG1, 1, epochG1)).rejects.toThrow(WriteGateError);
    await expect(assertWriteGate(dbG1, 1, getRuntimeAuthEpoch())).rejects.toThrow(WriteGateError);

    // Switch to workspace B with SAME owner_id=1 -> separate DB!
    const dbWsB = (await openUserDb(1, { workspaceId: WS_B, generation: 1 }))!;
    expect(dbWsB.name).toBe(buildLocalDbName(1, { workspaceId: WS_B, generation: 1 }));
    expect(await dbWsB.study_tasks.count()).toBe(0);

    // Tampered sync_meta.owner_user_id rejected by write-gate
    await dbWsB.sync_meta.put({ key: "owner_user_id", value: 999 });
    await expect(assertWriteGate(dbWsB, 1, getRuntimeAuthEpoch())).rejects.toThrow(WriteGateError);
  });

  it("clears only requested privacy scopes locally and preserves unrelated scopes", async () => {
    freshTestPinia();
    trackTestUserId(1);
    const db = (await openUserDb(1, { workspaceId: WS_A, generation: 1 }))!;
    const epoch = getRuntimeAuthEpoch();

    await createTaskLocal(db, { title: "Study Task", scheduled_date: "2026-12-15" });
    await saveSnapshot(db, "timetable:2026-2027-1", { courses: [] }, 1, epoch);
    await saveSnapshot(db, "grades", { items: [] }, 1, epoch);
    await db.cached_documents.put({
      doc_id: 50,
      scope: "personal",
      title: "Personal Doc",
      category: "note",
      updated_at: "2026-12-15T00:00:00Z",
      cached_at: "2026-12-15T00:00:00Z",
      char_count: 10,
      version_id: 1,
      version_no: 1,
      meta: null,
      reader: null,
    });
    await db.cached_documents.put({
      doc_id: 51,
      scope: "campus",
      title: "Campus Doc",
      category: "policy",
      updated_at: "2026-12-15T00:00:00Z",
      cached_at: "2026-12-15T00:00:00Z",
      char_count: 10,
      version_id: 2,
      version_no: 1,
      meta: null,
      reader: null,
    });

    // Clear ONLY study -> study tables & study outbox cleared, academics & personal_documents intact
    await clearPrivacyScopesLocal(db, ["study"], 1, epoch);
    expect(await db.study_tasks.count()).toBe(0);
    expect(await db.sync_outbox.count()).toBe(0);
    expect(await db.cached_snapshots.get("timetable:2026-2027-1")).toBeDefined();
    expect(await db.cached_documents.get(50)).toBeDefined();
    expect(await db.cached_documents.get(51)).toBeDefined();

    // Clear personal_documents -> personal doc gone, campus doc & academics snapshots preserved
    await clearPrivacyScopesLocal(db, ["personal_documents"], 1, epoch);
    expect(await db.cached_documents.get(50)).toBeUndefined();
    expect(await db.cached_documents.get(51)).toBeDefined();
    expect(await db.cached_snapshots.get("grades")).toBeDefined();

    // Clear academics -> timetable & grades snapshots cleared
    await clearPrivacyScopesLocal(db, ["academics"], 1, epoch);
    expect(await db.cached_snapshots.get("timetable:2026-2027-1")).toBeUndefined();
    expect(await db.cached_snapshots.get("grades")).toBeUndefined();
  });

  it("P1-1: ignores delayed sync push 401 from workspace A after switching to workspace B", async () => {
    freshTestPinia();
    setNavigatorOnline(true);

    let resolvePushA!: (r: Response) => void;
    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/sync/push") && init?.method === "POST") {
        const headers = (init.headers || {}) as Record<string, string>;
        if (headers["X-Workspace-Id"] === WS_A) {
          return new Promise<Response>((resolve) => {
            resolvePushA = resolve;
          });
        }
        return Promise.resolve(jsonResponse(200, { results: [] }));
      }
      if (url.includes("/api/v1/sync/pull")) {
        return Promise.resolve(jsonResponse(200, { items: [], next_cursor: 0, has_more: false }));
      }
      return Promise.resolve(jsonResponse(200, {}));
    }) as typeof fetch;

    const expiredCalls: Array<number | null> = [];
    setSyncHooks({ onAuthExpired: (uid) => expiredCalls.push(uid) });

    const dbA = (await startSyncForUser(ownerUser, { workspaceId: WS_A, generation: 1 }))!;
    await createTaskLocal(dbA, { title: "Task A", scheduled_date: "2026-12-15" });
    const pushPromiseA = flushOutbox(dbA, 1, getRuntimeAuthEpoch(), getAuthSessionGen());
    await vi.waitFor(() => expect(resolvePushA).toBeDefined());

    // Switch to workspace B before A's 401 returns
    const dbB = (await startSyncForUser(ownerUser2, { workspaceId: WS_B, generation: 1 }))!;
    expect(getActiveLocalDb()).toBe(dbB);
    expect(getActiveOfflineUserId()).toBe(2);

    resolvePushA(jsonResponse(401, { code: "UNAUTHORIZED", message: "stale A 401" }));
    await pushPromiseA.catch(() => {});
    await flushPromises();

    expect(expiredCalls).toHaveLength(0);
    expect(getActiveLocalDb()).toBe(dbB);
    expect((await getSyncSnapshot()).status).not.toBe("paused_auth");
  });

  it("handles 409 WORKSPACE_STALE on sync push by pausing sync, preserving outbox ops, and firing onWorkspaceStale", async () => {
    freshTestPinia();
    setNavigatorOnline(true);

    const staleSpy = vi.fn();
    setSyncHooks({ onWorkspaceStale: staleSpy });
    vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/sync/push") && init?.method === "POST") {
        return jsonResponse(409, { code: "WORKSPACE_STALE", message: "代次已过期" });
      }
      if (url.includes("/api/v1/sync/pull")) {
        return jsonResponse(200, { items: [], next_cursor: 0, has_more: false });
      }
      return jsonResponse(200, {});
    }) as typeof fetch;

    const db = (await startSyncForUser(ownerUser, { workspaceId: WS_A, generation: 1 }))!;
    await syncNow();
    await createTaskLocal(db, { title: "Keep on stale", scheduled_date: "2026-12-15" });
    await flushOutbox();

    expect(staleSpy).toHaveBeenCalledTimes(1);
    const snap = await getSyncSnapshot();
    expect(snap.status).toBe("paused_auth");
    // Pending op MUST remain pending (NOT failed_permanent and NOT deleted)
    const ops = await db.sync_outbox.toArray();
    expect(ops).toHaveLength(1);
    expect(ops[0].status).toBe("pending");
  });

  it("P2-2: enforces assertWriteGate on BM25 catalog/reader/remove writes after switching workspace generation", async () => {
    freshTestPinia();
    const dbG1 = (await openUserDb(1, { workspaceId: WS_A, generation: 1 }))!;
    const epochG1 = getRuntimeAuthEpoch();

    // Switch to generation 2
    const dbG2 = (await openUserDb(1, { workspaceId: WS_A, generation: 2 }))!;
    expect(getActiveLocalDb()).toBe(dbG2);

    await expect(
      cacheDocumentCatalog(
        dbG1,
        [
          {
            id: 1,
            title: "Stale Doc",
            category: "policy",
            scope: "campus",
            status: "active",
            is_demo: false,
            created_at: "2026-12-15T00:00:00Z",
            version_count: 1,
            published_count: 1,
            latest_version: null,
            versions: [],
            available_scopes: [],
          },
        ],
        1,
        epochG1,
      ),
    ).rejects.toThrow(WriteGateError);

    await expect(
      cacheReaderDocument(
        dbG1,
        {
          id: 1,
          title: "Stale Doc",
          category: "policy",
          scope: "campus",
          is_demo: false,
          applies: true,
          applies_reason: "",
          version: {
            id: 1,
            document_id: 1,
            version_no: 1,
            status: "published",
            publisher: "教务处",
            source_url: "",
            file_name: "stale.md",
            file_type: "text/markdown",
            published_at: "2026-12-15T00:00:00Z",
            effective_at: null,
            expires_at: null,
            departments: [],
            grades: [],
            chunk_count: 1,
            embedding_dimension: 256,
            build_state: "ready",
            needs_ocr: false,
            error_message: "",
            withdraw_reason: "",
            is_demo: false,
            created_at: "2026-12-15T00:00:00Z",
          },
          versions: [],
          previous_version_no: null,
          version_changes: [],
          sections: [],
          paragraph_count: 0,
          notice: "",
        },
        null,
        undefined,
        1,
        epochG1,
      ),
    ).rejects.toThrow(WriteGateError);

    await expect(removeCachedDoc(dbG1, 1, 1, epochG1)).rejects.toThrow(WriteGateError);
  });

  it("R-P1-1: late REST 401 from old generation never resets new workspace, while active 401 pauses sync; /system/session 401 throws AuthFormUnauthorizedError (instanceof ApiError) without resetting", async () => {
    freshTestPinia();
    setNavigatorOnline(true);
    installAuthFetchGuard();

    const resets: number[] = [];
    onUnauthorized(
      createAppUnauthorizedHandler({
        onReset: () => {
          resets.push(getAuthSessionGen());
          useAuth().handleSessionExpired();
        },
      }),
    );

    let resolveLateToday!: (r: Response) => void;
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/today")) {
        return new Promise<Response>((resolve) => {
          resolveLateToday = resolve;
        });
      }
      if (url.endsWith("/api/v1/system/session")) {
        return Promise.resolve(
          jsonResponse(401, { code: "TICKET_INVALID", message: "启动票据无效" }),
        );
      }
      if (url.endsWith("/api/v1/plans")) {
        return Promise.resolve(jsonResponse(401, { code: "UNAUTHORIZED", message: "expired" }));
      }
      return Promise.resolve(jsonResponse(200, {}));
    }) as typeof fetch;
    installAuthFetchGuard();

    const auth = useAuth();
    auth.user = ownerUser;
    auth.workspaceId = WS_A;
    auth.generation = 1;
    setWorkspaceContext(WS_A, 1);

    // Start in-flight /today under gen 1
    const lateReq = api("/today").catch((e) => e);
    await vi.waitFor(() => expect(resolveLateToday).toBeDefined());

    // Switch generation -> bumps authSessionGen and aborts lateReq
    bumpAuthSessionGen();
    auth.user = ownerUser2;
    auth.workspaceId = WS_B;
    auth.generation = 1;
    setWorkspaceContext(WS_B, 1);

    resolveLateToday(jsonResponse(401, { code: "UNAUTHORIZED", message: "stale 401" }));
    const lateErr = await lateReq;
    expect(isSessionStaleError(lateErr)).toBe(true);
    expect(resets).toHaveLength(0);
    expect(auth.user?.id).toBe(2);

    // POST /system/session 401 throws AuthFormUnauthorizedError (instanceof ApiError) and NEVER resets active workspace
    const ticketErr = await api("/system/session", {
      method: "POST",
      body: { ticket: "bad" },
      omitCsrf: true,
      omitWorkspaceHeaders: true,
    }).catch((e) => e);
    expect(ticketErr).toBeInstanceOf(AuthFormUnauthorizedError);
    expect(ticketErr).toBeInstanceOf(ApiError);
    expect((ticketErr as ApiError).code).toBe("TICKET_INVALID");
    expect(resets).toHaveLength(0);
    expect(auth.user?.id).toBe(2);

    // Active /plans 401 DOES trigger reset & sessionExpired
    await expect(api("/plans")).rejects.toMatchObject({ status: 401 });
    expect(resets).toHaveLength(1);
    expect(auth.sessionExpired).toBe(true);
  });

  it("R-P1-2: late bootstrap 200 / 401 from an earlier generation cannot overwrite newer workspace state or CSRF", async () => {
    freshTestPinia();
    setNavigatorOnline(true);

    let resolveOldBoot!: (r: Response) => void;
    let bootCalls = 0;
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/system/bootstrap")) {
        bootCalls += 1;
        if (bootCalls === 1) {
          return new Promise<Response>((resolve) => {
            resolveOldBoot = resolve;
          });
        }
        return Promise.resolve(
          jsonResponse(
            200,
            makeBootstrap({
              workspace_id: WS_B,
              generation: 2,
              owner_id: 2,
              csrf_token: "csrf-ws-b-fresh",
            }),
          ),
        );
      }
      if (url.includes("/api/v1/sync/pull")) {
        return Promise.resolve(jsonResponse(200, { items: [], next_cursor: 0, has_more: false }));
      }
      return Promise.resolve(jsonResponse(200, {}));
    }) as typeof fetch;

    const auth = useAuth();
    const oldBootPromise = auth.bootstrap();
    await vi.waitFor(() => expect(resolveOldBoot).toBeDefined());

    // Newer session starts and completes on WS_B gen 2
    bumpAuthSessionGen();
    expect(await auth.bootstrap()).toBe(true);
    expect(auth.workspaceId).toBe(WS_B);
    expect(auth.generation).toBe(2);
    expect(getCsrf()).toBe("csrf-ws-b-fresh");

    // Late WS_A gen 1 response arrives -> must be discarded!
    resolveOldBoot(jsonResponse(200, makeBootstrap({ workspace_id: WS_A, generation: 1, csrf_token: "csrf-stale-a" })));
    expect(await oldBootPromise).toBe(false);
    expect(auth.workspaceId).toBe(WS_B);
    expect(auth.generation).toBe(2);
    expect(getCsrf()).toBe("csrf-ws-b-fresh");
  });

  it("R-P1-3: PrivacyPage delayed exportData discards old-session blob across workspace switch", async () => {
    freshTestPinia();
    setNavigatorOnline(true);
    const auth = useAuth();
    auth.user = ownerUser;
    auth.workspaceId = WS_A;
    auth.generation = 1;
    auth.ready = true;

    let resolveExport!: (r: Response) => void;
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      if (String(input).endsWith("/api/v1/privacy/export")) {
        return new Promise<Response>((resolve) => {
          resolveExport = resolve;
        });
      }
      return Promise.resolve(jsonResponse(200, {}));
    }) as typeof fetch;

    const createUrlSpy = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:stale");
    const warnSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/privacy", component: PrivacyPage }],
    });
    await router.push("/privacy");
    const wrapper = mount(PrivacyPage, { global: { plugins: [router] } });

    const exportBtn = wrapper.findAll("button").find((b) => b.text().includes("下载 JSON"))!;
    await exportBtn.trigger("click");
    await vi.waitFor(() => expect(resolveExport).toBeDefined());

    // Switch session while export is in flight
    auth.sessionGen = bumpAuthSessionGen();
    auth.user = ownerUser2;
    resolveExport(
      new Response(JSON.stringify({ secret: "from-A" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await flushPromises();

    expect(createUrlSpy).not.toHaveBeenCalled();
    expect(warnSpy).toHaveBeenCalled();
    wrapper.unmount();
  });

  it("R-P2-2: focus store discards delayed /focus/sessions/current response across workspace switch", async () => {
    freshTestPinia();
    setNavigatorOnline(true);
    const dbA = (await openUserDb(1, { workspaceId: WS_A, generation: 1 }))!;

    let resolveFocus!: (r: Response) => void;
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      if (String(input).endsWith("/api/v1/focus/sessions/current")) {
        return new Promise<Response>((resolve) => {
          resolveFocus = resolve;
        });
      }
      return Promise.resolve(jsonResponse(200, {}));
    }) as typeof fetch;

    const focus = useFocus();
    const p = focus.refresh();
    await vi.waitFor(() => expect(resolveFocus).toBeDefined());

    // Switch to gen 2 before response returns
    await openUserDb(1, { workspaceId: WS_A, generation: 2 });
    resolveFocus(
      jsonResponse(200, {
        session: {
          id: 99,
          status: "running",
          target_minutes: 25,
          accumulated_seconds: 60,
          remaining_seconds: 1440,
          progress: 0.04,
          server_now: "2026-12-15T00:00:00Z",
          started_at: "2026-12-15T00:00:00Z",
          ended_at: null,
          version: 1,
          task: null,
        },
      }),
    );
    await p;
    expect(focus.session).toBeNull();
    expect(dbA.isOpen()).toBe(false);
  });

  it("F-P2-2: module reset (vi.resetModules) preserves monotonic authSessionGen and aborts prior pending fetch with SESSION_STALE", async () => {
    installAuthFetchGuard();
    const gen1 = getAuthSessionGen();

    globalThis.fetch = vi.fn(() => new Promise<Response>(() => {})) as typeof fetch;
    installAuthFetchGuard();
    const pendingReq = globalThis.fetch("/api/v1/today").catch((e) => e);

    vi.resetModules();
    const freshNet = await import("../network");
    const gen2 = freshNet.bumpAuthSessionGen();
    expect(gen2).toBeGreaterThan(gen1);

    const err = await pendingReq;
    expect(isSessionStaleError(err)).toBe(true);
    freshNet.uninstallAuthFetchGuard();
  });

  it("P1-1 (R2): PrivacyPage delete returning generation:2 switches workspace isolation, opens g2 DB, updates last_user.generation, and sync uses gen 2 header", async () => {
    const pinia = freshTestPinia();
    setNavigatorOnline(true);

    let serverGen = 1;
    const syncGenHeaders: string[] = [];
    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const headers = (init?.headers || {}) as Record<string, string>;
      if (url.endsWith("/api/v1/system/bootstrap")) {
        return Promise.resolve(
          jsonResponse(
            200,
            makeBootstrap({
              workspace_id: WS_A,
              generation: serverGen,
              csrf_token: `csrf-gen-${serverGen}`,
            }),
          ),
        );
      }
      if (url.endsWith("/api/v1/privacy/delete-request") && init?.method === "POST") {
        serverGen = 2;
        return Promise.resolve(
          jsonResponse(200, {
            ok: true,
            scopes: ["study"],
            removed: { study: 1 },
            failed_files: 0,
            generation: 2,
          }),
        );
      }
      if (url.includes("/api/v1/sync/pull")) {
        if (headers["X-Workspace-Generation"]) {
          syncGenHeaders.push(`pull:${headers["X-Workspace-Generation"]}`);
        }
        return Promise.resolve(jsonResponse(200, { items: [], next_cursor: 0, has_more: false }));
      }
      if (url.endsWith("/api/v1/sync/push") && init?.method === "POST") {
        if (headers["X-Workspace-Generation"]) {
          syncGenHeaders.push(`push:${headers["X-Workspace-Generation"]}`);
        }
        const parsed = JSON.parse(String(init.body || "{}")) as { ops?: Array<{ op_id: string }> };
        return Promise.resolve(
          jsonResponse(200, {
            results: (parsed.ops ?? []).map((o, idx) => ({
              op_id: o.op_id,
              status: "created",
              server_id: 500 + idx,
              server_version: 1,
              sync_seq: idx + 1,
            })),
          }),
        );
      }
      return Promise.resolve(jsonResponse(200, {}));
    }) as typeof fetch;

    const auth = useAuth(pinia);
    expect(await auth.bootstrap()).toBe(true);
    const sessionGenBefore = auth.sessionGen;
    const dbG1 = getActiveLocalDb()!;
    expect(dbG1.name).toBe(buildLocalDbName(1, { workspaceId: WS_A, generation: 1 }));
    await createTaskLocal(dbG1, { title: "Gen 1 Task", scheduled_date: "2026-12-15" });

    syncGenHeaders.length = 0;

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/privacy", component: PrivacyPage }],
    });
    await router.push("/privacy");
    const wrapper = mount(PrivacyPage, { global: { plugins: [pinia, router] } });

    for (const input of wrapper.findAll(".scope-list input")) await input.setValue(true);
    const confirmCheckbox = wrapper.findAll('input[type="checkbox"]').at(-1)!;
    await confirmCheckbox.setValue(true);
    await wrapper.find("button.btn-danger").trigger("click");
    await wrapper.find("button.btn-danger").trigger("click");
    await vi.waitFor(() => {
      expect(auth.generation).toBe(2);
      expect(getActiveLocalDb()?.name).toBe(buildLocalDbName(1, { workspaceId: WS_A, generation: 2 }));
    });
    await flushPromises();

    expect(auth.sessionGen).toBeGreaterThan(sessionGenBefore);
    expect(auth.generation).toBe(2);
    const dbG2 = getActiveLocalDb()!;
    expect(dbG2.name).toBe(buildLocalDbName(1, { workspaceId: WS_A, generation: 2 }));
    expect(dbG2.workspaceGeneration).toBe(2);
    expect(dbG1.isOpen()).toBe(false);
    expect(readLastUser()?.generation).toBe(2);

    // Subsequent offline write & sync push MUST use generation 2 (never 1)
    await createTaskLocal(dbG2, { title: "Gen 2 Task", scheduled_date: "2026-12-15" });
    await syncNow();
    await flushPromises();

    expect(syncGenHeaders.length).toBeGreaterThan(0);
    expect(syncGenHeaders.every((entry) => entry.endsWith(":2"))).toBe(true);
    expect(syncGenHeaders.some((entry) => entry.endsWith(":1"))).toBe(false);
    wrapper.unmount();
  });

  it("P2-3 (R2): sync ignores codeless 403 without CSRF refresh, and second 403 after CSRF refresh pauses sync without expiring last_user or firing onAuthExpired", async () => {
    freshTestPinia();
    setNavigatorOnline(true);
    vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);
    vi.spyOn(ElMessage, "error").mockImplementation((() => {}) as never);

    const expiredSpy = vi.fn();
    setSyncHooks({ onAuthExpired: expiredSpy });

    let mode: "codeless-403" | "double-403" = "codeless-403";
    let bootCalls = 0;
    let pushCalls = 0;
    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/system/bootstrap")) {
        bootCalls += 1;
        return Promise.resolve(jsonResponse(200, makeBootstrap({ csrf_token: "csrf-refreshed-2" })));
      }
      if (url.includes("/api/v1/sync/pull")) {
        return Promise.resolve(jsonResponse(200, { items: [], next_cursor: 0, has_more: false }));
      }
      if (url.endsWith("/api/v1/sync/push") && init?.method === "POST") {
        pushCalls += 1;
        if (mode === "codeless-403") {
          return Promise.resolve(jsonResponse(403, { message: "generic forbidden" }));
        }
        if (pushCalls === 1) {
          return Promise.resolve(jsonResponse(403, { code: "CSRF_INVALID", message: "csrf expired" }));
        }
        return Promise.resolve(jsonResponse(403, { code: "FORBIDDEN_ACTION", message: "still forbidden" }));
      }
      return Promise.resolve(jsonResponse(200, {}));
    }) as typeof fetch;

    saveLastUser(ownerUser, false, { workspace_id: WS_A, generation: 1 });
    const db = (await startSyncForUser(ownerUser, { workspaceId: WS_A, generation: 1 }))!;
    await syncNow();

    // 1. Codeless 403 does NOT trigger /system/bootstrap CSRF refresh
    await createTaskLocal(db, { title: "Codeless 403 Task", scheduled_date: "2026-12-15" });
    await flushOutbox();
    expect(bootCalls).toBe(0);
    expect(expiredSpy).not.toHaveBeenCalled();
    expect(readLastUser()?.expired).toBe(false);

    // 2. CSRF_INVALID -> bootstrap refresh -> second 403 pauses sync with error code, does NOT expire last_user or fire onAuthExpired
    await db.sync_outbox.clear();
    mode = "double-403";
    pushCalls = 0;
    bootCalls = 0;
    await createTaskLocal(db, { title: "Double 403 Task", scheduled_date: "2026-12-15" });
    await flushOutbox();

    expect(bootCalls).toBe(1);
    expect(pushCalls).toBe(2);
    expect(expiredSpy).not.toHaveBeenCalled();
    expect(readLastUser()?.expired).toBe(false);
    const snap = await getSyncSnapshot();
    expect(snap.status).toBe("paused_auth");
    expect(snap.lastError).toBe("FORBIDDEN_ACTION");
    const ops = await db.sync_outbox.toArray();
    expect(ops).toHaveLength(1);
    expect(ops[0].status).toBe("pending");
  });

  it("P1-2 (restored): skips delayed PrivacyPage 200 local deletion from workspace A when switched to workspace B and enforces WriteGate on clearPrivacyScopesLocal", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    setNavigatorOnline(true);

    let resolveDelete!: (r: Response) => void;
    let deleteStartedResolve!: () => void;
    const deleteStarted = new Promise<void>((r) => {
      deleteStartedResolve = r;
    });

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/privacy/delete-request") && init?.method === "POST") {
        deleteStartedResolve();
        return new Promise<Response>((resolve) => {
          resolveDelete = resolve;
        });
      }
      return Promise.resolve(jsonResponse(200, { items: [], next_cursor: 0, has_more: false }));
    }) as typeof fetch;

    const warnSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);

    auth.user = ownerUser;
    auth.workspaceId = WS_A;
    auth.generation = 1;
    saveLastUser(ownerUser, false, { workspace_id: WS_A, generation: 1 });
    const dbA = (await openUserDb(1, { bumpPersistedEpoch: true, workspaceId: WS_A, generation: 1 }))!;
    const capturedEpochA = getRuntimeAuthEpoch();

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/", component: PrivacyPage }],
    });
    await router.push("/");
    const wrapper = mount(PrivacyPage, { global: { plugins: [pinia, router] } });

    for (const input of wrapper.findAll(".scope-list input")) await input.setValue(true);
    const confirmCheckbox = wrapper.findAll('input[type="checkbox"]').at(-1)!;
    await confirmCheckbox.setValue(true);
    await wrapper.find("button.btn-danger").trigger("click");
    await wrapper.find("button.btn-danger").trigger("click");
    await deleteStarted;

    // Switch to workspace B while A's delete request is still in flight and seed ALL scopes in B
    auth.user = ownerUser2;
    auth.workspaceId = WS_B;
    auth.generation = 1;
    saveLastUser(ownerUser2, false, { workspace_id: WS_B, generation: 1 });
    const dbB = (await startSyncForUser(ownerUser2, { workspaceId: WS_B, generation: 1 }))!;
    const epochB = getRuntimeAuthEpoch();
    await createTaskLocal(dbB, { title: "WS-B Kept Task", scheduled_date: "2026-12-15" });
    await dbB.sync_meta.put({ key: "cursor", value: 42 });
    await dbB.sync_meta.put({
      key: "conflicts",
      value: [
        {
          id: "c-wsb-1",
          entity: "study_task",
          client_uuid: "u-wsb",
          entity_title: "WS-B Kept Task",
          reason: "conflict_server_won",
          local_summary: "local",
          server_summary: "server",
          local_payload: {},
          server_payload: {},
          created_at: "2026-12-15T00:00:00Z",
          unread: true,
        },
      ],
    });
    await cacheReaderDocument(
      dbB,
      {
        id: 88,
        title: "WS-B Personal Doc",
        category: "笔记",
        scope: "personal",
        is_demo: false,
        applies: true,
        applies_reason: "",
        version: {
          id: 88,
          document_id: 88,
          version_no: 1,
          status: "published",
          publisher: "",
          source_url: "",
          file_name: "b.txt",
          file_type: "txt",
          published_at: null,
          effective_at: null,
          expires_at: null,
          departments: [],
          grades: [],
          chunk_count: 1,
          embedding_dimension: 0,
          build_state: "done",
          needs_ocr: false,
          error_message: "",
          withdraw_reason: "",
          is_demo: false,
          created_at: "2026-12-15T00:00:00Z",
        },
        versions: [],
        previous_version_no: null,
        version_changes: [],
        sections: [
          {
            id: "s1",
            heading: "Sec",
            paragraphs: [{ id: 1, text: "工作区B保留隐私文档独有词汇ZXC77", page: 1, locator_text: "P1", cited: 0, hit: false }],
          },
        ],
        paragraph_count: 1,
        notice: "",
      },
      null,
      undefined,
      2,
      epochB,
    );
    await saveSnapshot(dbB, "timetable:2026-1", { courses: ["CS101"] }, 2, epochB);
    await saveSnapshot(dbB, "grades", { gpa: 3.9 }, 2, epochB);
    expect(await searchOfflineBm25(dbB, "ZXC77")).toHaveLength(1);

    // Delayed workspace A 200 arrives now
    resolveDelete(
      jsonResponse(200, {
        ok: true,
        scopes: ["personal_documents", "conversations", "study", "academics"],
        removed: { personal_documents: 1, conversations: 0, study: 2, course_meetings: 1 },
        failed_files: 0,
        generation: 2,
      }),
    );
    await flushPromises();

    expect(warnSpy).toHaveBeenCalled();
    expect((await dbB.study_tasks.toArray()).map((t) => t.title)).toEqual(["WS-B Kept Task"]);
    expect(await dbB.sync_outbox.count()).toBe(1);
    expect((await dbB.sync_meta.get("cursor"))?.value).toBe(42);
    expect((await getConflicts(dbB)).map((c) => c.id)).toEqual(["c-wsb-1"]);
    expect(await searchOfflineBm25(dbB, "ZXC77")).toHaveLength(1);
    expect(await dbB.cached_snapshots.get("timetable:2026-1")).toBeDefined();
    expect(await dbB.cached_snapshots.get("grades")).toBeDefined();

    await expect(
      clearPrivacyScopesLocal(dbA, ["study", "personal_documents"], 1, capturedEpochA),
    ).rejects.toThrow(WriteGateError);
    await expect(
      clearPrivacyScopesLocal(dbB, ["study", "personal_documents", "academics"], 1, capturedEpochA),
    ).rejects.toThrow(WriteGateError);
    wrapper.unmount();
  });

  it("R-P2-1 (restored): flushOutbox checks context after await res.text() so delayed 500 or permanent 4xx from workspace A never pollutes workspace B", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    freshTestPinia();
    setNavigatorOnline(true);

    let pushMode: "500" | "422" = "500";
    let armDeferredPush = false;
    let resolveText500!: (t: string) => void;
    let text500StartedResolve!: () => void;
    const text500Started = new Promise<void>((r) => {
      text500StartedResolve = r;
    });
    let resolveText422!: (t: string) => void;
    let text422StartedResolve!: () => void;
    const text422Started = new Promise<void>((r) => {
      text422StartedResolve = r;
    });

    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/sync/push") && init?.method === "POST") {
        if (!armDeferredPush) {
          const parsed = JSON.parse(String(init.body || "{}")) as { ops?: Array<{ op_id: string }> };
          return Promise.resolve(
            jsonResponse(200, {
              results: (parsed.ops ?? []).map((o, idx) => ({
                op_id: o.op_id,
                status: "created",
                server_id: 700 + idx,
                server_version: 1,
                sync_seq: idx + 1,
              })),
            }),
          );
        }
        if (pushMode === "500") {
          return Promise.resolve({
            ok: false,
            status: 500,
            headers: new Headers(),
            text: () => {
              text500StartedResolve();
              return new Promise<string>((resolve) => {
                resolveText500 = resolve;
              });
            },
          } as unknown as Response);
        }
        return Promise.resolve({
          ok: false,
          status: 422,
          headers: new Headers(),
          text: () => {
            text422StartedResolve();
            return new Promise<string>((resolve) => {
              resolveText422 = resolve;
            });
          },
        } as unknown as Response);
      }
      return Promise.resolve(jsonResponse(200, { items: [], next_cursor: 0, has_more: false }));
    }) as typeof fetch;

    const errSpy = vi.spyOn(ElMessage, "error").mockImplementation((() => {}) as never);

    // 1. Delayed 500 text read
    const dbA = (await startSyncForUser(ownerUser, { workspaceId: WS_A, generation: 1 }))!;
    await syncNow();
    await flushPromises();
    const epochA = getRuntimeAuthEpoch();
    const genA = getAuthSessionGen();
    await createTaskLocal(dbA, { title: "WS-A Push 500", scheduled_date: "2026-12-15" });

    armDeferredPush = true;
    const outbox500Promise = flushOutbox(dbA, 1, epochA, genA);
    await text500Started;
    armDeferredPush = false;

    const dbB = (await startSyncForUser(ownerUser2, { workspaceId: WS_B, generation: 1 }))!;
    await syncNow();
    await flushPromises();

    resolveText500("WS-A Server Error 500");
    await outbox500Promise;
    await flushPromises();

    expect((await getSyncSnapshot()).status).toBe("idle");
    expect((await getSyncSnapshot()).lastError).toBeNull();
    expect(errSpy).not.toHaveBeenCalled();
    expect(await dbB.sync_outbox.count()).toBe(0);

    // 2. Delayed 422 permanent rejection text read
    const dbA2 = (await startSyncForUser(ownerUser, { workspaceId: WS_A, generation: 1 }))!;
    await syncNow();
    await flushPromises();
    await dbA2.sync_outbox.clear();
    pushMode = "422";
    const epochA2 = getRuntimeAuthEpoch();
    const genA2 = getAuthSessionGen();
    await createTaskLocal(dbA2, { title: "WS-A Push 422", scheduled_date: "2026-12-15" });

    armDeferredPush = true;
    const outbox422Promise = flushOutbox(dbA2, 1, epochA2, genA2);
    await text422Started;
    armDeferredPush = false;

    await startSyncForUser(ownerUser2, { workspaceId: WS_B, generation: 1 });
    await syncNow();
    await flushPromises();

    resolveText422(JSON.stringify({ code: "VALIDATION_ERROR", message: "WS-A Secret 422" }));
    await outbox422Promise;
    await flushPromises();

    expect((await getSyncSnapshot()).status).toBe("idle");
    expect((await getSyncSnapshot()).lastError).toBeNull();
    expect(errSpy).not.toHaveBeenCalled();
  });

  it("R-P2-3 (restored): stale handleSync401 persistence await loses to newer workspace bootstrap/switch and never fires onAuthExpired", async () => {
    trackTestUserId(1);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    setNavigatorOnline(true);

    const expiredHookSpy = vi.fn(() => {
      auth.handleSessionExpired();
    });
    setSyncHooks({ onAuthExpired: expiredHookSpy });

    let serverGen = 1;
    let pushCalls = 0;
    globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/system/bootstrap")) {
        return Promise.resolve(
          jsonResponse(
            200,
            makeBootstrap({ workspace_id: WS_A, generation: serverGen, csrf_token: `csrf-g${serverGen}` }),
          ),
        );
      }
      if (url.endsWith("/api/v1/sync/push") && init?.method === "POST") {
        pushCalls += 1;
        if (pushCalls === 1) {
          return Promise.resolve(jsonResponse(401, { code: "UNAUTHORIZED" }));
        }
        const parsed = JSON.parse(String(init.body || "{}")) as { ops?: Array<{ op_id: string }> };
        return Promise.resolve(
          jsonResponse(200, {
            results: (parsed.ops ?? []).map((o, idx) => ({
              op_id: o.op_id,
              status: "created",
              server_id: 900 + idx,
              server_version: 1,
              sync_seq: idx + 1,
            })),
          }),
        );
      }
      return Promise.resolve(jsonResponse(200, { items: [], next_cursor: 0, has_more: false }));
    }) as typeof fetch;

    expect(await auth.bootstrap()).toBe(true);
    await syncNow();
    await flushPromises();
    const dbG1 = getActiveLocalDb()!;

    let releasePauseTx!: () => void;
    const pauseTxHold = new Promise<void>((resolve) => {
      releasePauseTx = resolve;
    });
    let pauseTxEnteredResolve!: () => void;
    const pauseTxEntered = new Promise<void>((resolve) => {
      pauseTxEnteredResolve = resolve;
    });

    const origTx = dbG1.transaction.bind(dbG1);
    const txSpy = vi.spyOn(dbG1, "transaction").mockImplementation(((...args: unknown[]) => {
      const tables = args[1] as unknown;
      if (tables === dbG1.sync_meta) {
        txSpy.mockRestore();
        pauseTxEnteredResolve();
        return pauseTxHold.then(() => (origTx as (...txArgs: unknown[]) => unknown)(...args));
      }
      return (origTx as (...txArgs: unknown[]) => unknown)(...args);
    }) as never);

    await createTaskLocal(dbG1, { title: "Gen1 Outbox Before Re-bootstrap", scheduled_date: "2026-12-15" });
    const epochBefore401 = getRuntimeAuthEpoch();
    const genBefore401 = getAuthSessionGen();
    const flushPromise = flushOutbox(dbG1, 1, epochBefore401, genBefore401);

    await pauseTxEntered;
    expect(pushCalls).toBe(1);

    // Newer generation bootstrap runs while old 401 persistence tx is still pending
    serverGen = 2;
    expect(await auth.bootstrap()).toBe(true);
    await syncNow();
    await flushPromises();
    const dbG2 = getActiveLocalDb()!;
    const epochAfterSwitch = getRuntimeAuthEpoch();

    // Release stale 401 tx -> must NOT fire onAuthExpired or corrupt generation 2
    releasePauseTx();
    await flushPromise;
    await syncNow();
    await flushPromises();

    expect(expiredHookSpy).not.toHaveBeenCalled();
    expect(auth.user?.id).toBe(1);
    expect(auth.generation).toBe(2);
    expect(readLastUser()).toMatchObject({ id: 1, generation: 2, expired: false });
    expect((await getSyncSnapshot()).status).toBe("idle");
    expect(getActiveLocalDb()).toBe(dbG2);
    expect(getRuntimeAuthEpoch()).toBe(epochAfterSwitch);
    expect((await dbG2.sync_meta.get("auth_epoch"))?.value).toBe(epochAfterSwitch);
  });

  it("R-P2-2b (restored): focus.refresh network-degrade sets focus.offline ONLY after local read + context re-check", async () => {
    trackTestUserId(1);
    trackTestUserId(2);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    const focus = useFocus(pinia);
    setNavigatorOnline(true);

    let activeBootstrap = makeBootstrap({ workspace_id: WS_A, generation: 1, owner_id: 1 });
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/system/bootstrap")) {
        return Promise.resolve(jsonResponse(200, activeBootstrap));
      }
      if (url.endsWith("/api/v1/focus/sessions/current")) {
        return Promise.reject(new TypeError("Failed to fetch"));
      }
      return Promise.resolve(jsonResponse(200, { items: [], next_cursor: 0, has_more: false }));
    }) as typeof fetch;

    expect(await auth.bootstrap()).toBe(true);
    await syncNow();
    await flushPromises();
    const dbA = getActiveLocalDb()!;

    let releaseLocalRead!: () => void;
    const localReadHold = new Promise<void>((resolve) => {
      releaseLocalRead = resolve;
    });
    let localReadEnteredResolve!: () => void;
    const localReadEntered = new Promise<void>((resolve) => {
      localReadEnteredResolve = resolve;
    });
    const origToArray = dbA.focus_sessions.toArray.bind(dbA.focus_sessions);
    const toArraySpy = vi.spyOn(dbA.focus_sessions, "toArray").mockImplementation((() => {
      toArraySpy.mockRestore();
      localReadEnteredResolve();
      return localReadHold.then(() => origToArray());
    }) as never);

    focus.offline = false;
    const refreshPromiseA = focus.refresh();
    await localReadEntered;
    expect(focus.offline).toBe(false);

    // Switch to workspace B while A's local read is in flight
    activeBootstrap = makeBootstrap({ workspace_id: WS_B, generation: 1, owner_id: 2 });
    expect(await auth.bootstrap()).toBe(true);
    const wsBSession: FocusSession = {
      id: 888,
      task: { id: 8, title: "WS-B Online Focus" },
      status: "running",
      target_minutes: 25,
      started_at: "2026-12-15T12:00:00Z",
      ended_at: null,
      remaining_seconds: 1400,
      accumulated_seconds: 100,
      progress: 0.1,
      server_now: "2026-12-15T12:02:00Z",
      version: 1,
    };
    focus.apply(wsBSession);
    focus.offline = false;

    releaseLocalRead();
    expect(await refreshPromiseA).toBe(false);
    await flushPromises();

    expect(focus.offline).toBe(false);
    expect(focus.session?.id).toBe(888);
    expect(focus.session?.task?.title).toBe("WS-B Online Focus");
  });

  it("F-P2-1 (restored): concurrent workspace bootstrap while first openUserDb() is in flight does not inherit stale null and yields an open active DB", async () => {
    trackTestUserId(1);
    const pinia = freshTestPinia();
    const auth = useAuth(pinia);
    setNavigatorOnline(true);

    let serverGen = 1;
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/system/bootstrap")) {
        return Promise.resolve(
          jsonResponse(200, makeBootstrap({ workspace_id: WS_A, generation: serverGen })),
        );
      }
      return Promise.resolve(jsonResponse(200, { items: [], next_cursor: 0, has_more: false }));
    }) as typeof fetch;

    const origOpen = CampusLocalDB.prototype.open;
    let openCalls = 0;
    let releaseFirstOpen!: () => void;
    const firstOpenGate = new Promise<void>((r) => {
      releaseFirstOpen = r;
    });
    let firstOpenEnteredResolve!: () => void;
    const firstOpenEntered = new Promise<void>((r) => {
      firstOpenEnteredResolve = r;
    });

    const openSpy = vi.spyOn(CampusLocalDB.prototype, "open").mockImplementation(function (
      this: CampusLocalDB,
    ) {
      openCalls += 1;
      if (openCalls === 1) {
        firstOpenEnteredResolve();
        return firstOpenGate.then(() => origOpen.call(this));
      }
      return origOpen.call(this);
    } as never);

    try {
      const p1 = auth.bootstrap();
      await firstOpenEntered;

      // Second bootstrap with generation 2 while first open() is still pending
      serverGen = 2;
      expect(await auth.bootstrap()).toBe(true);
      const db2 = getActiveLocalDb();
      expect(db2).not.toBeNull();
      expect(db2!.isOpen()).toBe(true);
      expect(db2!.name).toBe(buildLocalDbName(1, { workspaceId: WS_A, generation: 2 }));
      expect(getActiveOfflineUserId()).toBe(1);
      expect(openCalls).toBe(2);

      const epoch2 = getRuntimeAuthEpoch();
      const persisted2 = (await db2!.sync_meta.get("auth_epoch"))?.value;
      expect(persisted2).toBe(epoch2);
      expect(auth.user?.id).toBe(1);
      expect(readLastUser()).toMatchObject({ id: 1, generation: 2, expired: false });

      // Release stale first open -> must write nothing to current session
      releaseFirstOpen();
      await p1;
      await flushPromises();
      await new Promise((r) => setTimeout(r, 15));

      expect(getActiveLocalDb()).toBe(db2);
      expect(db2!.isOpen()).toBe(true);
      expect(getActiveOfflineUserId()).toBe(1);
      expect(getRuntimeAuthEpoch()).toBe(epoch2);
      expect((await db2!.sync_meta.get("auth_epoch"))?.value).toBe(persisted2);
      expect((await getSyncSnapshot()).status).toBe("idle");

      await createTaskLocal(db2!, { title: "Post-switch gen2 task", scheduled_date: "2026-12-15" });
      expect(await db2!.study_tasks.count()).toBe(1);
    } finally {
      releaseFirstOpen?.();
      openSpy.mockRestore();
    }
  });
});
