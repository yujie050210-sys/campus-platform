import { defineStore } from "pinia";
import {
  api,
  ApiError,
  beginDesktopHydration,
  clearDesktopAuthCredentialMemory,
  clearWorkspaceContext,
  completeDesktopHydration,
  getDesktopApiMismatchReason,
  getDesktopApiStatus,
  isDesktopTransportActive,
  newIdempotencyKey,
  reconcileDesktopRuntimeConfig,
  setCsrf,
  setWorkspaceContext,
  type DesktopApiStatus,
} from "../api/client";
import {
  cancelAllActiveLocalGatewayStreams,
  getDesktopRuntimeConfig,
  runSessionCleanupHooks,
  syncDesktopTrayFocus,
  type DesktopRuntimeConfig,
} from "../api/desktop";
import type {
  DemoResetResponse,
  SettingsProfile,
  SystemBootstrapResponse,
  SystemSessionResponse,
  User,
  WorkspaceCapabilities,
  WorkspaceEmbeddingModel,
  WorkspaceGenerationModel,
  WorkspaceProfile,
} from "../api/types";
import {
  clearDesktopRemindersOnShell,
  syncDesktopRemindersFromLocal,
} from "../desktop/reminders";
import { invalidateBm25Cache } from "../offline/bm25";
import {
  buildLocalDbName,
  closeActiveUserDb,
  getActiveLocalDb,
  hasIndexedDB,
  openUserDb,
} from "../offline/db";
import {
  bumpAuthSessionGen,
  getAuthSessionGen,
  installAuthFetchGuard,
  isBrowserOnline,
  isNetworkError,
  isSessionStaleError,
  markLastUserExpiredIfExists,
  readLastUser,
  saveLastUser,
} from "../offline/network";
import {
  pauseSyncMemoryOnly,
  setSyncCsrf,
  startSyncForUser,
} from "../offline/syncEngine";
import { useFocus } from "./focus";
import { useNotifications } from "./notifications";
import { usePreferences } from "./preferences";

const DEFAULT_CAPABILITIES: WorkspaceCapabilities = {
  study: true,
  govern: true,
  sync: true,
  demo_reset: false,
  desktop_gateway: false,
};

const DEFAULT_GENERATION_MODEL: WorkspaceGenerationModel = {
  provider: "mock",
  model: "mock-extractive-v1",
};

const DEFAULT_EMBEDDING_MODEL: WorkspaceEmbeddingModel = {
  provider: "hash",
  model: "mock-hash-bigram-v1",
  dimension: 256,
};

let activeDesktopHydrationPromise: Promise<void> | null = null;

/**
 * 从 URL hash 提取一次性启动票据（例如 `/#ticket=...`），并在返回前立即用 `history.replaceState` 清除，
 * 防止票据残留在地址栏、浏览器历史或 Referer 中（Golf §2）。
 */
export function extractAndClearTicketFromHash(): string | null {
  if (typeof window === "undefined" || !window.location) {
    return null;
  }
  const rawHash = window.location.hash || "";
  if (!rawHash || rawHash === "#") {
    return null;
  }
  const body = rawHash.startsWith("#") ? rawHash.slice(1) : rawHash;
  const params = new URLSearchParams(body);
  if (!params.has("ticket")) {
    return null;
  }
  const ticket = (params.get("ticket") || "").trim();
  params.delete("ticket");
  const remaining = params.toString();
  const nextHash = remaining ? `#${remaining}` : "";
  const cleanUrl = `${window.location.pathname}${window.location.search}${nextHash}`;
  try {
    window.history.replaceState(window.history.state, "", cleanUrl);
  } catch {
    /* ignore restricted history shim */
  }
  return ticket || null;
}

function userFromBootstrap(data: SystemBootstrapResponse): User {
  return {
    id: data.owner_id,
    username: "local-owner",
    role: "student",
    display_name: data.profile.display_name || "同学",
    department: data.profile.department || "",
    grade: data.profile.grade || "",
    major: data.profile.major || "",
    graduation_year: data.profile.graduation_year ?? null,
    school_id: data.profile.school_id,
    school_name: data.profile.school_name || "重庆文理学院",
  };
}

export const useAuth = defineStore("auth", {
  state: () => ({
    authMode: "local" as const,
    workspaceId: "",
    generation: 0,
    ownerId: null as number | null,
    isDemo: false,
    /** 与 isDemo 同步，兼容既有模板引用 */
    demoMode: false,
    profile: null as WorkspaceProfile | null,
    capabilities: { ...DEFAULT_CAPABILITIES } as WorkspaceCapabilities,
    generationModel: { ...DEFAULT_GENERATION_MODEL } as WorkspaceGenerationModel,
    embeddingModel: { ...DEFAULT_EMBEDDING_MODEL } as WorkspaceEmbeddingModel,
    expiresAt: "",
    user: null as User | null,
    offlineSession: false,
    sessionExpired: false,
    staleWorkspace: false,
    provider: "mock",
    appName: "校园知识服务平台",
    school: "重庆文理学院",
    ready: false,
    hydrating: false,
    sessionReady: false,
    loading: false,
    error: "",
    sessionGen: getAuthSessionGen(),
    /** 画像变更代次（切院系/切年级驱动视图重挂载与检索缓存刷新） */
    profileGen: 1,
    pendingDemoResetKey: "",
    desktopApiStatus: "web" as DesktopApiStatus,
    desktopApiOrigin: "",
    desktopApiMismatchReason: "",
    desktopRuntimeConfig: null as DesktopRuntimeConfig | null,
    desktopNativeAuthDisabled: true,
  }),
  getters: {
    isAuthenticated: (state) => Boolean(state.user && !state.sessionExpired),
    canStudy: (state) => Boolean(state.user && state.capabilities.study),
    canGovern: (state) => Boolean(state.user && state.capabilities.govern),
    canSync: (state) => Boolean(state.user && state.capabilities.sync),
    canDemoReset: (state) => Boolean(state.user && state.isDemo && state.capabilities.demo_reset),
  },
  actions: {
    /** 清理桌面端所有在途传输与 Rust 侧用户状态（gateway 流 / 托盘番茄 / 后台提醒）。 */
    async teardownDesktopTransportsAndTimers(): Promise<void> {
      runSessionCleanupHooks();
      await cancelAllActiveLocalGatewayStreams();
      await Promise.allSettled([
        syncDesktopTrayFocus({ phase: "idle", remaining_seconds: 0 }),
        clearDesktopRemindersOnShell(),
      ]);
    },

    /** 兼容桌面清理调用（首版原生认证桥关闭，JS 层不读取或清除明文令牌）。 */
    async clearDesktopCredentialCas(): Promise<void> {
      clearDesktopAuthCredentialMemory();
    },

    applyBootstrapFields(data: SystemBootstrapResponse, nextUser: User): void {
      const prevDept = this.profile?.department;
      const prevGrade = this.profile?.grade;
      const hadProfile = this.profile !== null;

      this.authMode = data.auth_mode || "local";
      this.workspaceId = data.workspace_id;
      this.generation = data.generation;
      this.ownerId = data.owner_id;
      this.isDemo = data.is_demo === true;
      this.demoMode = this.isDemo;
      this.profile = { ...data.profile };
      this.capabilities = {
        ...DEFAULT_CAPABILITIES,
        ...(data.capabilities || {}),
      };
      this.generationModel = {
        ...DEFAULT_GENERATION_MODEL,
        ...(data.generation_model || {}),
      };
      this.embeddingModel = {
        ...DEFAULT_EMBEDDING_MODEL,
        ...(data.embedding_model || {}),
      };
      this.expiresAt = data.expires_at || "";
      this.provider = this.generationModel.provider || "mock";
      this.school = data.profile.school_name || this.school;
      this.user = nextUser;
      this.offlineSession = false;
      this.sessionExpired = false;
      this.staleWorkspace = false;
      this.error = "";

      const csrf = typeof data.csrf_token === "string" ? data.csrf_token : "";
      setCsrf(csrf);
      setSyncCsrf(csrf);
      setWorkspaceContext(data.workspace_id, data.generation);

      if (hadProfile && (prevDept !== data.profile.department || prevGrade !== data.profile.grade)) {
        this.profileGen += 1;
        invalidateBm25Cache();
      }
    },

    /**
     * 切库 / 切代次五步隔离切换（Golf §2 / §3）：
     * ① bumpAuthSessionGen() 中止全部在途 REST/SSE/PDF；
     * ② 停止通知轮询、暂停 sync、取消本地模型流与 Rust 定时器；
     * ③ 关闭旧工作区/代次 Dexie 并重置 preferences/notifications/focus store；
     * ④ 激活新工作区上下文并写入 last_user；
     * ⑤ 打开新 `(workspace_id, generation, owner_id)` Dexie 并从 `cursor=-1` 同步。
     */
    async switchWorkspaceIsolation(data: SystemBootstrapResponse): Promise<number> {
      installAuthFetchGuard();
      const nextGen = bumpAuthSessionGen();
      this.sessionGen = nextGen;
      useNotifications().stopPolling();
      pauseSyncMemoryOnly();
      await this.teardownDesktopTransportsAndTimers();
      if (getAuthSessionGen() !== nextGen) return nextGen;

      if (getActiveLocalDb()) {
        await closeActiveUserDb({
          bumpEpoch: true,
          expectedAuthSessionGen: nextGen,
        }).catch(() => {});
      }
      if (getAuthSessionGen() !== nextGen) return nextGen;

      invalidateBm25Cache();
      usePreferences().reset();
      useNotifications().reset();
      useFocus().reset();

      const nextUser = userFromBootstrap(data);
      this.applyBootstrapFields(data, nextUser);
      saveLastUser(nextUser, false, {
        workspace_id: data.workspace_id,
        generation: data.generation,
        is_demo: data.is_demo,
      });

      if (hasIndexedDB() && this.capabilities.sync) {
        await startSyncForUser(nextUser, {
          bumpPersistedEpoch: true,
          expectedAuthSessionGen: nextGen,
          workspaceId: data.workspace_id,
          generation: data.generation,
        }).catch(() => {});
      }

      if (getAuthSessionGen() === nextGen) {
        void usePreferences().hydrate({
          userId: nextUser.id,
          role: "student",
          authGen: nextGen,
        });
        useNotifications().startPolling({
          userId: nextUser.id,
          role: "student",
          authGen: nextGen,
        });
        void syncDesktopRemindersFromLocal({
          userId: nextUser.id,
          authGen: nextGen,
        });
      }
      return nextGen;
    },

    /** 兑换启动器短时一次性票据（POST /api/v1/system/session）。 */
    async consumeSessionTicket(ticket: string): Promise<SystemSessionResponse> {
      installAuthFetchGuard();
      const cleanTicket = ticket.trim();
      if (!cleanTicket) {
        throw new ApiError("TICKET_INVALID", "启动票据无效或已过期，请从启动器重新打开", 401);
      }
      const data = await api<SystemSessionResponse>("/system/session", {
        method: "POST",
        body: { ticket: cleanTicket },
        omitCsrf: true,
        omitWorkspaceHeaders: true,
      });
      const csrf = typeof data.csrf_token === "string" ? data.csrf_token : "";
      setCsrf(csrf);
      setSyncCsrf(csrf);
      setWorkspaceContext(data.workspace_id, data.generation);
      this.workspaceId = data.workspace_id;
      this.generation = data.generation;
      this.expiresAt = data.expires_at || "";
      this.sessionExpired = false;
      this.staleWorkspace = false;
      this.error = "";
      return data;
    },

    /**
     * 离线降级恢复（仅当本地缓存了有效且未过期的 `(workspace_id, generation, owner_id)` 绑定时才允许打开对应分库；
     * 历史 `campus_local_u*` 无工作区标识时绝不自动续传，遵守 Golf §3 隔离规则）。
     */
    async restoreOfflineWorkspace(capturedGen?: number): Promise<boolean> {
      const expectedGen = capturedGen ?? getAuthSessionGen();
      const last = readLastUser();
      if (
        !last ||
        last.expired ||
        !last.workspace_id ||
        typeof last.generation !== "number" ||
        last.generation <= 0
      ) {
        return false;
      }
      if (getAuthSessionGen() !== expectedGen) return false;
      this.sessionGen = expectedGen;
      this.workspaceId = last.workspace_id;
      this.generation = last.generation;
      this.ownerId = last.id;
      this.isDemo = Boolean(last.is_demo);
      this.demoMode = this.isDemo;
      this.school = last.school_name || this.school;
      this.profile = {
        display_name: last.display_name || "同学",
        department: last.department || "",
        grade: last.grade || "",
        major: last.major || "",
        graduation_year: last.graduation_year ?? null,
        school_id: last.school_id ?? 3442,
        school_name: last.school_name || this.school,
      };
      this.user = {
        id: last.id,
        username: last.username || "local-owner",
        role: "student",
        display_name: this.profile.display_name,
        department: this.profile.department,
        grade: this.profile.grade,
        major: this.profile.major,
        graduation_year: this.profile.graduation_year,
        school_id: this.profile.school_id,
        school_name: this.profile.school_name,
      };
      this.offlineSession = true;
      this.sessionExpired = false;
      this.staleWorkspace = false;
      setWorkspaceContext(last.workspace_id, last.generation);

      if (hasIndexedDB()) {
        await openUserDb(last.id, {
          expectedAuthSessionGen: expectedGen,
          workspaceId: last.workspace_id,
          generation: last.generation,
        });
        if (getAuthSessionGen() !== expectedGen) return false;
        void usePreferences().hydrate({
          userId: last.id,
          role: "student",
          authGen: expectedGen,
          offlineOnly: true,
        });
        void useNotifications().hydrateOfflineCache({
          userId: last.id,
          role: "student",
          authGen: expectedGen,
        });
      }
      return true;
    },

    /**
     * 401 会话失效处理：暂停同步、保留待传数据（绝不清空 Dexie Outbox）、提示从启动器重新打开。
     */
    handleSessionExpired(message = "本机会话已失效，同步已暂停并保留待传数据，请从启动器重新打开"): void {
      this.sessionGen = bumpAuthSessionGen();
      pauseSyncMemoryOnly();
      markLastUserExpiredIfExists();
      this.user = null;
      this.offlineSession = false;
      this.sessionExpired = true;
      this.error = message;
      setCsrf("");
      setSyncCsrf("");
      usePreferences().reset();
      useNotifications().reset();
      useFocus().reset();
    },

    /** 409 WORKSPACE_STALE 处理：暂停旧代次同步、保留待传数据并提示刷新工作区。 */
    handleWorkspaceStale(message = "工作区代次已更新，已暂停同步并保留待传数据，请刷新工作区"): void {
      this.staleWorkspace = true;
      this.error = message;
      pauseSyncMemoryOnly();
    },

    /**
     * 桌面端启动检查：
     * - 校验编译期 API Origin 一致性（origin_mismatch / unconfigured 保持 fail-closed）；
     * - 按 Golf §2，首版桌面原生认证桥关闭，JS 层不读取明文 Token，不注入 Bearer。
     */
    async hydrateDesktopSession(): Promise<void> {
      if (!isDesktopTransportActive()) {
        this.desktopApiStatus = "web";
        this.sessionReady = true;
        return;
      }
      if (activeDesktopHydrationPromise) {
        return activeDesktopHydrationPromise;
      }
      const run = async () => {
        installAuthFetchGuard();
        const capturedGen = getAuthSessionGen();
        this.hydrating = true;
        this.sessionReady = false;
        beginDesktopHydration();
        try {
          const runtimeCfg = await getDesktopRuntimeConfig();
          if (getAuthSessionGen() !== capturedGen) return;
          this.desktopRuntimeConfig = runtimeCfg;
          const reconciled = reconcileDesktopRuntimeConfig(runtimeCfg);
          this.desktopApiStatus = reconciled.status;
          this.desktopApiOrigin = reconciled.apiOrigin;
          this.desktopApiMismatchReason = reconciled.mismatchReason;
          clearDesktopAuthCredentialMemory();
          this.capabilities = {
            ...this.capabilities,
            desktop_gateway: false,
          };
          this.desktopNativeAuthDisabled = true;
          this.user = null;
          this.offlineSession = false;
        } catch {
          clearDesktopAuthCredentialMemory();
          this.desktopApiStatus = getDesktopApiStatus();
          this.desktopApiMismatchReason = getDesktopApiMismatchReason();
          this.user = null;
          this.offlineSession = false;
        } finally {
          this.hydrating = false;
          this.sessionReady = true;
          this.ready = true;
          completeDesktopHydration();
        }
      };

      activeDesktopHydrationPromise = run().finally(() => {
        activeDesktopHydrationPromise = null;
      });
      return activeDesktopHydrationPromise;
    },

    /**
     * 工作区统一引导入口：
     * 1) 若 URL hash 存在 `#ticket=...`，立即清除 hash 并调用 `POST /api/v1/system/session` 兑换会话；
     * 2) 调用 `GET /api/v1/system/bootstrap` 加载工作区、代次、画像、能力与模型元数据；
     * 3) 若离线/网络异常，按已缓存的工作区绑定降级只读/本地离线库；
     * 4) 若 401，暂停同步、保留待传数据并提示从启动器重新打开。
     */
    async bootstrap(options?: { ticket?: string }): Promise<boolean> {
      installAuthFetchGuard();
      if (isDesktopTransportActive()) {
        await this.hydrateDesktopSession();
        return false;
      }

      this.loading = true;
      this.error = "";
      try {
        const ticket = options?.ticket?.trim() || extractAndClearTicketFromHash();
        const ticketGen = getAuthSessionGen();
        if (ticket) {
          if (!isBrowserOnline()) {
            return await this.restoreOfflineWorkspace(ticketGen);
          }
          try {
            await this.consumeSessionTicket(ticket);
          } catch (err) {
            if (isSessionStaleError(err)) return false;
            if (isNetworkError(err)) {
              return await this.restoreOfflineWorkspace(ticketGen);
            }
            const msg =
              err instanceof Error && err.message
                ? err.message
                : "启动票据无效或已过期，请从启动器重新打开";
            this.handleSessionExpired(msg);
            return false;
          }
        }

        const capturedGen = getAuthSessionGen();
        const isStale = () => capturedGen !== getAuthSessionGen();

        if (!isBrowserOnline()) {
          return await this.restoreOfflineWorkspace(capturedGen);
        }

        const data = await api<SystemBootstrapResponse>("/system/bootstrap", {
          omitWorkspaceHeaders: true,
        });
        if (isStale()) return false;

        const targetDbName = buildLocalDbName(data.owner_id, {
          workspaceId: data.workspace_id,
          generation: data.generation,
        });
        const activeDb = getActiveLocalDb();
        const workspaceChanged = Boolean(
          (this.workspaceId &&
            (this.workspaceId !== data.workspace_id ||
              this.generation !== data.generation ||
              (this.ownerId != null && this.ownerId !== data.owner_id))) ||
            (activeDb && activeDb.name !== targetDbName),
        );

        if (workspaceChanged) {
          await this.switchWorkspaceIsolation(data);
          return true;
        }

        const nextUser = userFromBootstrap(data);
        this.applyBootstrapFields(data, nextUser);
        saveLastUser(nextUser, false, {
          workspace_id: data.workspace_id,
          generation: data.generation,
          is_demo: data.is_demo,
        });

        if (hasIndexedDB() && isBrowserOnline() && this.capabilities.sync) {
          if (isStale()) return false;
          await startSyncForUser(nextUser, {
            bumpPersistedEpoch: true,
            expectedAuthSessionGen: capturedGen,
            workspaceId: data.workspace_id,
            generation: data.generation,
          }).catch(() => {});
        }

        if (!isStale()) {
          this.sessionGen = capturedGen;
          void usePreferences().hydrate({
            userId: nextUser.id,
            role: "student",
            authGen: capturedGen,
          });
          useNotifications().startPolling({
            userId: nextUser.id,
            role: "student",
            authGen: capturedGen,
          });
          void syncDesktopRemindersFromLocal({
            userId: nextUser.id,
            authGen: capturedGen,
          });
        }
        return true;
      } catch (err) {
        if (isSessionStaleError(err)) return false;
        if (isNetworkError(err)) {
          return await this.restoreOfflineWorkspace(getAuthSessionGen());
        }
        this.handleSessionExpired(
          err instanceof ApiError && err.status === 401
            ? "本机会话已失效，同步已暂停并保留待传数据，请从启动器重新打开"
            : err instanceof Error && err.message
              ? err.message
              : "初始化工作区失败，请从启动器重新打开",
        );
        return false;
      } finally {
        this.loading = false;
        this.ready = true;
        this.sessionReady = true;
      }
    },

    /**
     * 幂等重置示例库（POST /api/v1/system/demo/reset）：
     * - 重试复用同一 `X-Idempotency-Key` 与原工作区/代次前置条件头；
     * - 成功后刷新 bootstrap，递增代次并切换到新代次 Dexie 分库。
     */
    async resetDemoWorkspace(options?: {
      idempotencyKey?: string;
      skipBootstrap?: boolean;
    }): Promise<DemoResetResponse> {
      installAuthFetchGuard();
      const key = options?.idempotencyKey?.trim() || this.pendingDemoResetKey || newIdempotencyKey();
      this.pendingDemoResetKey = key;
      const wsId = this.workspaceId;
      const wsGen = this.generation;
      try {
        const res = await api<DemoResetResponse>("/system/demo/reset", {
          method: "POST",
          body: { confirm: true },
          headers: { "X-Idempotency-Key": key },
          workspaceId: wsId,
          workspaceGeneration: wsGen,
        });
        this.pendingDemoResetKey = "";
        if (!options?.skipBootstrap) {
          await this.bootstrap();
        }
        return res;
      } catch (err) {
        // 非 409 busy/网络异常的终端错误清理 key；遇忙或断网保留 key 供下次同键幂等重试
        if (
          err instanceof ApiError &&
          err.status > 0 &&
          err.status < 500 &&
          err.code !== "WORKSPACE_BUSY"
        ) {
          this.pendingDemoResetKey = "";
        }
        throw err;
      }
    },

    /** 个人资料保存后更新本地工作区画像；切院系/切年级时递增 profileGen 并失效检索缓存。 */
    applyProfileUpdate(updated: SettingsProfile): void {
      const prevDept = this.profile?.department ?? this.user?.department ?? "";
      const prevGrade = this.profile?.grade ?? this.user?.grade ?? "";
      const nextDept = updated.department || "";
      const nextGrade = updated.grade || "";

      if (this.profile) {
        this.profile = {
          ...this.profile,
          display_name: updated.display_name,
          department: nextDept,
          grade: nextGrade,
          major: updated.major || "",
          graduation_year: updated.graduation_year ?? null,
        };
      }
      if (this.user) {
        this.user = {
          ...this.user,
          display_name: updated.display_name,
          department: nextDept,
          grade: nextGrade,
          major: updated.major || "",
          graduation_year: updated.graduation_year ?? null,
        };
        if (this.workspaceId && this.generation > 0) {
          saveLastUser(this.user, false, {
            workspace_id: this.workspaceId,
            generation: this.generation,
            is_demo: this.isDemo,
          });
        }
      }
      if (prevDept !== nextDept || prevGrade !== nextGrade) {
        this.profileGen += 1;
        invalidateBm25Cache();
      }
    },

    reset(options?: { keepSessionExpired?: boolean }) {
      this.sessionGen = bumpAuthSessionGen();
      this.user = null;
      this.offlineSession = false;
      this.loading = false;
      if (!options?.keepSessionExpired) {
        this.sessionExpired = false;
        this.staleWorkspace = false;
        this.error = "";
        this.workspaceId = "";
        this.generation = 0;
        this.ownerId = null;
        this.profile = null;
        clearWorkspaceContext();
      }
      this.pendingDemoResetKey = "";
      setCsrf("");
      setSyncCsrf("");
      clearDesktopAuthCredentialMemory();
      void this.teardownDesktopTransportsAndTimers();
      usePreferences().reset();
      useNotifications().reset();
      useFocus().reset();
    },
  },
});

export const useWorkspace = useAuth;
