import { defineStore } from "pinia";
import { ElMessage } from "element-plus";
import {
  api,
  ApiError,
  beginDesktopHydration,
  clearDesktopAuthCredentialMemory,
  completeDesktopHydration,
  getActiveApiOrigin,
  getDesktopApiMismatchReason,
  getDesktopApiStatus,
  getDesktopAuthCredential,
  getDesktopBearerToken,
  isDesktopApiConfigured,
  isDesktopTransportActive,
  reconcileDesktopRuntimeConfig,
  setCsrf,
  setDesktopAuthCredential,
  setDesktopCredentialGen,
  type DesktopApiStatus,
} from "../api/client";
import {
  cancelAllActiveLocalGatewayStreams,
  clearDesktopToken,
  getDesktopRuntimeConfig,
  loadDesktopToken,
  runSessionCleanupHooks,
  saveDesktopToken,
  syncDesktopTrayFocus,
  type DesktopRuntimeConfig,
} from "../api/desktop";
import type { ConfigResponse, MeResponse, User } from "../api/types";
import {
  clearDesktopRemindersOnShell,
  syncDesktopRemindersFromLocal,
} from "../desktop/reminders";
import {
  closeActiveUserDb,
  countPendingOpsForUser,
  getActiveLocalDb,
  hasIndexedDB,
  openUserDb,
} from "../offline/db";
import {
  bumpAuthSessionGen,
  clearLastUser,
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
  stopSync,
} from "../offline/syncEngine";
import { useFocus } from "./focus";
import { useNotifications } from "./notifications";
import { usePreferences } from "./preferences";

const DESKTOP_COLD_ME_TIMEOUT_MS = 2_000;

let activeDesktopHydrationPromise: Promise<void> | null = null;

export const useAuth = defineStore("auth", {
  state: () => ({
    user: null as User | null,
    offlineSession: false,
    // 保守默认：拿到服务端配置（/auth/me、/auth/login、/auth/register、/auth/config）
    // 之前不展示任何演示账号信息；DEMO_MODE=false 的首屏必须保持隐藏（B06-02 F2）。
    demoMode: false,
    provider: "mock",
    appName: "校园知识服务平台",
    school: "重庆文理学院",
    ready: false,
    hydrating: false,
    sessionReady: false,
    loading: false,
    error: "",
    sessionGen: getAuthSessionGen(),
    desktopApiStatus: "web" as DesktopApiStatus,
    desktopApiOrigin: "",
    desktopApiMismatchReason: "",
    desktopRuntimeConfig: null as DesktopRuntimeConfig | null,
  }),
  getters: {
    isAdmin: (state) => state.user?.role === "admin",
    isStudent: (state) => state.user?.role === "student",
  },
  actions: {
    /**
     * 桌面端 CAS 清除 Windows Credential Manager 凭据（P1-02 / P2-10）：
     * 先清空进程内存令牌，再携带 captured `{ expectedTokenSha256, expectedGen }` 走 Rust per-origin CAS 删除。
     */
    async clearDesktopCredentialCas(override?: {
      origin?: string;
      tokenSha256?: string;
      gen?: number;
    }): Promise<void> {
      const current = getDesktopAuthCredential();
      const origin = override?.origin ?? getActiveApiOrigin();
      const tokenSha256 = override?.tokenSha256 ?? current.tokenSha256;
      const gen = override?.gen ?? current.gen;
      clearDesktopAuthCredentialMemory();
      if (!isDesktopTransportActive() || !origin || !tokenSha256) {
        return;
      }
      try {
        const res = await clearDesktopToken({
          origin,
          expectedTokenSha256: tokenSha256,
          expectedGen: gen,
        });
        setDesktopCredentialGen(res.gen);
      } catch {
        /* 凭据库异常不阻塞登出/过期清理；内存令牌已清空 */
      }
    },

    /** 清理桌面端所有在途传输与 Rust 侧用户状态（WS / gateway 流 / 托盘番茄 / 后台提醒）。 */
    async teardownDesktopTransportsAndTimers(): Promise<void> {
      runSessionCleanupHooks();
      await cancelAllActiveLocalGatewayStreams();
      await Promise.allSettled([
        syncDesktopTrayFocus({ phase: "idle", remaining_seconds: 0 }),
        clearDesktopRemindersOnShell(),
      ]);
    },

    /**
     * §2.3 五步 A→B 全量隔离切换（闭合 P1-01 / P2-09）：
     * ① bumpAuthSessionGen() 中止全部在途 REST/SSE/PDF；
     * ② 关闭社区 WS + cancel 全部在途本地模型流；
     * ③ 停止 sync 与通知轮询，清空 Rust 托盘番茄与后台提醒定时器；
     * ④ 关闭 A 的 Dexie、重置 preferences/notifications/focus store（`this.sessionGen` 变化驱动 App.vue remount）；
     * ⑤ 写入 B 带当前 token_fingerprint 的 last_user，再打开 B 的 Dexie、偏好、通知、sync 与提醒调度。
     */
    async switchAccountIsolation(
      nextUser: User,
      csrfToken: string,
      tokenFingerprint?: string,
    ): Promise<number> {
      installAuthFetchGuard();
      // ① 中止全部在途 REST/SSE/PDF
      const nextGen = bumpAuthSessionGen();
      this.sessionGen = nextGen;
      // ② + ③ 关闭 WS、本地模型流、sync/轮询与 Rust 定时器
      useNotifications().stopPolling();
      pauseSyncMemoryOnly();
      await this.teardownDesktopTransportsAndTimers();
      if (getAuthSessionGen() !== nextGen) return nextGen;
      // ④ 关闭旧用户 Dexie 并重置全部状态 store
      if (getActiveLocalDb()) {
        await closeActiveUserDb().catch(() => {});
      }
      if (getAuthSessionGen() !== nextGen) return nextGen;
      usePreferences().reset();
      useNotifications().reset();
      useFocus().reset();

      // ⑤ 激活用户 B 上下文
      setCsrf(csrfToken);
      setSyncCsrf(csrfToken);
      this.user = nextUser;
      this.offlineSession = false;
      saveLastUser(nextUser, false, tokenFingerprint);

      if (nextUser.role === "student" && hasIndexedDB()) {
        await startSyncForUser(nextUser, {
          bumpPersistedEpoch: true,
          expectedAuthSessionGen: nextGen,
        }).catch(() => {});
      }
      if (getAuthSessionGen() === nextGen) {
        void usePreferences().hydrate({
          userId: nextUser.id,
          role: nextUser.role,
          authGen: nextGen,
        });
        useNotifications().startPolling({
          userId: nextUser.id,
          role: nextUser.role,
          authGen: nextGen,
        });
        if (nextUser.role === "student") {
          void syncDesktopRemindersFromLocal({
            userId: nextUser.id,
            authGen: nextGen,
          });
        }
      }
      return nextGen;
    },

    async activateUserSession(
      user: User,
      csrfToken: string,
      tokenFingerprint?: string,
    ): Promise<number> {
      const prevUid = this.user?.id ?? null;
      if (prevUid !== null && prevUid !== user.id) {
        return this.switchAccountIsolation(user, csrfToken, tokenFingerprint);
      }
      installAuthFetchGuard();
      const sessionGen = bumpAuthSessionGen();
      this.sessionGen = sessionGen;
      setCsrf(csrfToken);
      setSyncCsrf(csrfToken);
      this.user = user;
      this.offlineSession = false;
      saveLastUser(user, false, tokenFingerprint);
      if (user.role === "student" && hasIndexedDB()) {
        await startSyncForUser(user, {
          bumpPersistedEpoch: true,
          expectedAuthSessionGen: sessionGen,
        });
      }
      if (getAuthSessionGen() === sessionGen) {
        void usePreferences().hydrate({
          userId: user.id,
          role: user.role,
          authGen: sessionGen,
        });
        useNotifications().startPolling({
          userId: user.id,
          role: user.role,
          authGen: sessionGen,
        });
        if (user.role === "student") {
          void syncDesktopRemindersFromLocal({
            userId: user.id,
            authGen: sessionGen,
          });
        }
      }
      return sessionGen;
    },

    /**
     * M4-A 桌面冷启动纯本地指纹水合（§2.3，通常 <10ms，零网络阻塞）：
     * - 水合完成前禁止发出任何无 Bearer 云端请求（`beginDesktopHydration` 门控）；
     * - 核验前后端编译期 Origin 一致性，不一致 fail-closed 至 `origin_mismatch`（零请求）；
     * - 仅当 `load_token` 返回的 `token_sha256` 与未过期 `last_user.token_fingerprint` 精确一致时
     *   才打开该用户 Dexie 并释放离线工作台；否则停留在中性登录态（绝不打开任何用户 Dexie）；
     * - 水合完成后在后台以 2s 短超时并行触发 `/auth/me` 与 `/auth/config`。
     */
    async hydrateDesktopSession(options?: { backgroundVerify?: boolean }): Promise<void> {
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

        let shouldVerifyOnline = false;
        try {
          const runtimeCfg = await getDesktopRuntimeConfig();
          if (getAuthSessionGen() !== capturedGen) return;
          this.desktopRuntimeConfig = runtimeCfg;

          const reconciled = reconcileDesktopRuntimeConfig(runtimeCfg);
          this.desktopApiStatus = reconciled.status;
          this.desktopApiOrigin = reconciled.apiOrigin;
          this.desktopApiMismatchReason = reconciled.mismatchReason;

          if (reconciled.status !== "online" || !reconciled.apiOrigin) {
            // 未配置服务器或前后端编译期 Origin 不一致：fail-closed，零出站请求，零 Dexie 打开
            clearDesktopAuthCredentialMemory();
            this.user = null;
            this.offlineSession = false;
            return;
          }

          // 单活跃 realm 隔离：构建切换了 API Origin 时失效旧 last_user 并尝试清理旧 origin 凭据
          if (runtimeCfg.realm_changed) {
            clearLastUser();
            if (runtimeCfg.previous_api_origin) {
              try {
                const prev = await loadDesktopToken(runtimeCfg.previous_api_origin);
                if (prev.token_sha256) {
                  await clearDesktopToken({
                    origin: runtimeCfg.previous_api_origin,
                    expectedTokenSha256: prev.token_sha256,
                    expectedGen: prev.gen,
                  });
                }
              } catch {
                /* best-effort realm cleanup */
              }
            }
          }

          const loaded = await loadDesktopToken(reconciled.apiOrigin);
          if (getAuthSessionGen() !== capturedGen) return;
          setDesktopCredentialGen(loaded.gen);

          const last = readLastUser();
          const hasValidToken = Boolean(loaded.token && loaded.token_sha256);
          const fingerprintMatched = Boolean(
            hasValidToken &&
              last &&
              !last.expired &&
              typeof last.token_fingerprint === "string" &&
              last.token_fingerprint === loaded.token_sha256,
          );

          if (hasValidToken) {
            setDesktopAuthCredential({
              token: loaded.token!,
              tokenSha256: loaded.token_sha256!,
              gen: loaded.gen,
            });
            shouldVerifyOnline = true;
          } else {
            clearDesktopAuthCredentialMemory();
          }

          if (fingerprintMatched && last) {
            this.sessionGen = capturedGen;
            this.user = {
              id: last.id,
              username: last.username,
              role: last.role,
              display_name: last.display_name,
              department: last.department,
              grade: last.grade,
            };
            this.offlineSession = true;
            if (last.role === "student" && hasIndexedDB()) {
              await openUserDb(last.id, { expectedAuthSessionGen: capturedGen });
              if (getAuthSessionGen() !== capturedGen) return;
              void usePreferences().hydrate({
                userId: last.id,
                role: last.role,
                authGen: capturedGen,
                offlineOnly: true,
              });
              void useNotifications().hydrateOfflineCache({
                userId: last.id,
                role: last.role,
                authGen: capturedGen,
              });
              void syncDesktopRemindersFromLocal({
                userId: last.id,
                authGen: capturedGen,
              });
            }
          } else {
            // 无 Token / 无 last_user / 已过期 / Token B + last_user A 指纹不匹配：
            // 绝不打开任何用户 Dexie，停留中性登录态。
            this.user = null;
            this.offlineSession = false;
          }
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

        if (
          options?.backgroundVerify !== false &&
          isDesktopApiConfigured() &&
          isBrowserOnline() &&
          getAuthSessionGen() === capturedGen
        ) {
          void this.fetchConfig();
          if (shouldVerifyOnline && getDesktopBearerToken()) {
            void this.verifyDesktopSessionInBackground(capturedGen);
          }
        }
      };

      activeDesktopHydrationPromise = run().finally(() => {
        activeDesktopHydrationPromise = null;
      });
      return activeDesktopHydrationPromise;
    },

    /** 后台 2s 短超时 `/auth/me` 校验：网络/超时保留离线态，200 切号执行五步隔离，401 CAS 清凭据。 */
    async verifyDesktopSessionInBackground(capturedGen?: number): Promise<void> {
      if (!isDesktopTransportActive() || !isDesktopApiConfigured() || !getDesktopBearerToken()) {
        return;
      }
      const expectedGen = capturedGen ?? getAuthSessionGen();
      const isStale = () => getAuthSessionGen() !== expectedGen;
      try {
        const data = await api<MeResponse>("/auth/me", {
          timeoutMs: DESKTOP_COLD_ME_TIMEOUT_MS,
        });
        if (isStale()) return;
        this.demoMode = data?.demo_mode === true;
        this.provider = typeof data?.model_provider === "string" ? data.model_provider : "mock";
        this.appName = typeof data?.app_name === "string" ? data.app_name : this.appName;
        this.school = typeof data?.school === "string" ? data.school : this.school;
        if (!data.user || typeof data.user.id !== "number") return;

        const currentSha = getDesktopAuthCredential().tokenSha256 || undefined;
        const prevUid = this.user?.id ?? null;
        if (prevUid !== data.user.id) {
          // 含 Token B + last_user A 指纹不匹配（prevUid === null）或 A→B 真实账号变化
          await this.switchAccountIsolation(data.user, data.csrf_token || "", currentSha);
          return;
        }

        setCsrf(data.csrf_token || "");
        setSyncCsrf(data.csrf_token || "");
        this.user = data.user;
        this.offlineSession = false;
        saveLastUser(data.user, false, currentSha);
        if (data.user.role === "student" && hasIndexedDB() && isBrowserOnline()) {
          if (isStale()) return;
          await startSyncForUser(data.user, {
            bumpPersistedEpoch: true,
            expectedAuthSessionGen: expectedGen,
          }).catch(() => {});
        }
        if (!isStale()) {
          this.sessionGen = expectedGen;
          void usePreferences().hydrate({
            userId: data.user.id,
            role: data.user.role,
            authGen: expectedGen,
          });
          useNotifications().startPolling({
            userId: data.user.id,
            role: data.user.role,
            authGen: expectedGen,
          });
          if (data.user.role === "student") {
            void syncDesktopRemindersFromLocal({
              userId: data.user.id,
              authGen: expectedGen,
            });
          }
        }
      } catch (err) {
        if (isStale() || isSessionStaleError(err)) return;
        if (err instanceof ApiError && err.code === "SESSION_HYDRATING") return;
        if (isNetworkError(err)) {
          // 网络错误或 2s 超时：保留内存与 Credential Manager 凭据，维持离线未验证态
          return;
        }
        if (err instanceof ApiError && err.status === 401) {
          await this.clearDesktopCredentialCas();
          if (isStale()) return;
          this.sessionGen = bumpAuthSessionGen();
          pauseSyncMemoryOnly();
          markLastUserExpiredIfExists();
          await this.teardownDesktopTransportsAndTimers();
          this.user = null;
          this.offlineSession = false;
          setCsrf("");
          setSyncCsrf("");
          usePreferences().reset();
          useNotifications().reset();
          useFocus().reset();
        }
      }
    },

    async login(username: string, password: string) {
      installAuthFetchGuard();
      const capturedGen = getAuthSessionGen();
      let activeGen = capturedGen;
      const isStale = () => getAuthSessionGen() !== activeGen;
      const desktop = isDesktopTransportActive();
      this.loading = true;
      this.error = "";
      try {
        const data = await api<MeResponse>("/auth/login", {
          method: "POST",
          body: { username, password },
          ...(desktop ? { headers: { "X-Client-Mode": "desktop" }, omitAuth: true } : {}),
        });
        if (isStale()) return;

        let tokenFingerprint: string | undefined;
        if (desktop) {
          const origin = getActiveApiOrigin();
          const token = typeof data.session_token === "string" ? data.session_token.trim() : "";
          if (!origin || !token) {
            throw new ApiError("DESKTOP_TOKEN_MISSING", "服务端未返回桌面会话令牌，请检查后端版本", 0);
          }
          // 崩溃一致顺序① + save 侧 CAS（P1-01 / P2-10）：先落盘 Credential Manager，再写 last_user
          const expectedGen = getDesktopAuthCredential().gen;
          const saveRes = await saveDesktopToken({ origin, token, expectedGen });
          if (isStale()) return;
          setDesktopCredentialGen(saveRes.gen);
          if (!saveRes.saved || !saveRes.token_sha256) {
            throw new ApiError("CREDENTIAL_CAS_CONFLICT", "凭据保存发生并发冲突，请重试登录", 0);
          }
          setDesktopAuthCredential({
            token,
            tokenSha256: saveRes.token_sha256,
            gen: saveRes.gen,
          });
          tokenFingerprint = saveRes.token_sha256;
        }

        this.demoMode = data?.demo_mode === true;
        this.provider = typeof data?.model_provider === "string" ? data.model_provider : "mock";
        this.ready = true;
        this.sessionReady = true;
        if (data.user && typeof data.user.id === "number") {
          // 崩溃一致顺序②：Credential Manager 落盘确认后，再写入带 token_fingerprint 的 last_user
          activeGen = await this.activateUserSession(data.user, data.csrf_token, tokenFingerprint);
        } else {
          activeGen = bumpAuthSessionGen();
          setCsrf(data.csrf_token);
          setSyncCsrf(data.csrf_token);
          this.user = data.user;
        }
      } catch (error) {
        if (isStale() || isSessionStaleError(error)) return;
        this.error = error instanceof Error ? error.message : "登录失败";
        throw error;
      } finally {
        if (!isStale()) {
          this.loading = false;
        }
      }
    },

    async register(username: string, password: string, displayName = "") {
      installAuthFetchGuard();
      const capturedGen = getAuthSessionGen();
      let activeGen = capturedGen;
      const isStale = () => getAuthSessionGen() !== activeGen;
      const desktop = isDesktopTransportActive();
      this.loading = true;
      this.error = "";
      try {
        const data = await api<MeResponse>("/auth/register", {
          method: "POST",
          body: { username, password, display_name: displayName },
          ...(desktop ? { headers: { "X-Client-Mode": "desktop" }, omitAuth: true } : {}),
        });
        if (isStale()) return;

        let tokenFingerprint: string | undefined;
        if (desktop) {
          const origin = getActiveApiOrigin();
          const token = typeof data.session_token === "string" ? data.session_token.trim() : "";
          if (!origin || !token) {
            throw new ApiError("DESKTOP_TOKEN_MISSING", "服务端未返回桌面会话令牌，请检查后端版本", 0);
          }
          const expectedGen = getDesktopAuthCredential().gen;
          const saveRes = await saveDesktopToken({ origin, token, expectedGen });
          if (isStale()) return;
          setDesktopCredentialGen(saveRes.gen);
          if (!saveRes.saved || !saveRes.token_sha256) {
            throw new ApiError("CREDENTIAL_CAS_CONFLICT", "凭据保存发生并发冲突，请重试注册", 0);
          }
          setDesktopAuthCredential({
            token,
            tokenSha256: saveRes.token_sha256,
            gen: saveRes.gen,
          });
          tokenFingerprint = saveRes.token_sha256;
        }

        this.demoMode = data?.demo_mode === true;
        this.provider = typeof data?.model_provider === "string" ? data.model_provider : "mock";
        this.ready = true;
        this.sessionReady = true;
        if (data.user && typeof data.user.id === "number") {
          activeGen = await this.activateUserSession(data.user, data.csrf_token, tokenFingerprint);
        } else {
          activeGen = bumpAuthSessionGen();
          setCsrf(data.csrf_token);
          setSyncCsrf(data.csrf_token);
          this.user = data.user;
        }
      } catch (error) {
        if (isStale() || isSessionStaleError(error)) return;
        this.error = error instanceof Error ? error.message : "注册失败";
        throw error;
      } finally {
        if (!isStale()) {
          this.loading = false;
        }
      }
    },

    async fetchMe() {
      installAuthFetchGuard();
      if (isDesktopTransportActive()) {
        if (!this.sessionReady) {
          await this.hydrateDesktopSession({ backgroundVerify: false });
        }
        await this.verifyDesktopSessionInBackground();
        return;
      }
      const capturedGen = getAuthSessionGen();
      const isStale = () => capturedGen !== getAuthSessionGen();
      try {
        const data = await api<MeResponse>("/auth/me");
        if (isStale()) return;
        setCsrf(data.csrf_token);
        setSyncCsrf(data.csrf_token);
        this.user = data.user;
        this.demoMode = data?.demo_mode === true;
        this.provider = typeof data?.model_provider === "string" ? data.model_provider : "mock";
        this.appName = typeof data?.app_name === "string" ? data.app_name : this.appName;
        this.school = typeof data?.school === "string" ? data.school : this.school;
        this.offlineSession = false;
        if (this.user && typeof this.user.id === "number") {
          saveLastUser(this.user, false);
          if (this.user.role === "student" && hasIndexedDB() && isBrowserOnline()) {
            if (isStale()) return;
            await startSyncForUser(this.user, {
              bumpPersistedEpoch: true,
              expectedAuthSessionGen: capturedGen,
            }).catch(() => {});
          }
          if (!isStale()) {
            this.sessionGen = capturedGen;
            void usePreferences().hydrate({
              userId: this.user.id,
              role: this.user.role,
              authGen: capturedGen,
            });
            useNotifications().startPolling({
              userId: this.user.id,
              role: this.user.role,
              authGen: capturedGen,
            });
          }
        }
      } catch (err) {
        if (isStale() || isSessionStaleError(err)) return;
        if (isNetworkError(err)) {
          const last = readLastUser();
          if (last && !last.expired) {
            if (isStale()) return;
            this.sessionGen = capturedGen;
            this.user = {
              id: last.id,
              username: last.username,
              role: last.role,
              display_name: last.display_name,
              department: last.department,
              grade: last.grade,
            };
            this.offlineSession = true;
            if (last.role === "student" && hasIndexedDB()) {
              await openUserDb(last.id, { expectedAuthSessionGen: capturedGen });
              if (isStale()) return;
              void usePreferences().hydrate({
                userId: last.id,
                role: last.role,
                authGen: capturedGen,
                offlineOnly: true,
              });
              void useNotifications().hydrateOfflineCache({
                userId: last.id,
                role: last.role,
                authGen: capturedGen,
              });
            }
            return;
          }
        }
        if (isStale()) return;
        // HTTP 401 or non-network error: fail-closed, ZERO Dexie access, ZERO extra fetch
        this.sessionGen = bumpAuthSessionGen();
        pauseSyncMemoryOnly();
        markLastUserExpiredIfExists();
        this.user = null;
        this.offlineSession = false;
        setCsrf("");
        setSyncCsrf("");
        usePreferences().reset();
        useNotifications().reset();
      } finally {
        if (!isStale() || !this.ready) {
          this.ready = true;
          this.sessionReady = true;
        }
      }
    },

    /** 读取未登录首屏也可访问的公开运行配置，失败时保留安全默认值。 */
    async fetchConfig() {
      installAuthFetchGuard();
      if (isDesktopTransportActive() && !isDesktopApiConfigured()) {
        this.demoMode = false;
        return;
      }
      try {
        const data = await api<ConfigResponse>("/auth/config", {
          ...(isDesktopTransportActive() ? { timeoutMs: DESKTOP_COLD_ME_TIMEOUT_MS } : {}),
        });
        if (!data || typeof data !== "object" || Array.isArray(data)) {
          this.demoMode = false;
          return;
        }
        this.demoMode = typeof data.demo_mode === "boolean" ? data.demo_mode : false;
        if (typeof data.model_provider === "string" && data.model_provider.trim()) {
          this.provider = data.model_provider;
        }
      } catch {
        this.demoMode = false;
        /* 保持保守默认值，避免离线或首屏未就绪时阻塞登录页 */
      }
    },

    async logout() {
      installAuthFetchGuard();
      const logoutGen = bumpAuthSessionGen();
      this.sessionGen = logoutGen;
      useNotifications().stopPolling();
      const isStale = () => getAuthSessionGen() !== logoutGen;
      const uid = this.user?.id ?? null;
      const desktop = isDesktopTransportActive();
      const capturedCred = getDesktopAuthCredential();
      const capturedOrigin = getActiveApiOrigin();

      // 崩溃一致顺序（§2.3 / P1-01 / P1-1）：在任何 await 之前同步清空 last_user 与桌面内存 Token；
      // 即使后续 /auth/logout 或 pending 统计挂起期间进程终止，离线重启也绝不恢复旧账号。
      clearLastUser();
      if (desktop) {
        clearDesktopAuthCredentialMemory();
      }

      let pendingLeft = 0;
      if (uid != null && hasIndexedDB()) {
        try {
          pendingLeft = await countPendingOpsForUser(uid);
        } catch {
          pendingLeft = 0;
        }
        if (isStale()) return;
      }
      if (!desktop || (isDesktopApiConfigured() && capturedCred.token)) {
        try {
          await api("/auth/logout", {
            method: "POST",
            ...(desktop && capturedCred.token
              ? { headers: { Authorization: `Bearer ${capturedCred.token}` } }
              : {}),
          });
        } catch {
          /* 会话已失效也继续清理本地状态 */
        }
      }
      if (isStale()) return;
      await this.teardownDesktopTransportsAndTimers();
      if (isStale()) return;
      if (getActiveLocalDb() || hasIndexedDB()) {
        await stopSync({
          bumpEpoch: true,
          clearReadOnlyCachesIfOutboxEmpty: true,
          expectedAuthSessionGen: logoutGen,
        });
      } else {
        pauseSyncMemoryOnly();
      }
      if (isStale()) return;
      if (desktop) {
        await this.clearDesktopCredentialCas({
          origin: capturedOrigin,
          tokenSha256: capturedCred.tokenSha256,
          gen: capturedCred.gen,
        });
      }
      if (isStale()) return;
      if (pendingLeft > 0) {
        try {
          ElMessage.info(`已退出登录；本机仍有 ${pendingLeft} 条未同步修改保留在该账号离线库中`);
        } catch {
          /* ignore */
        }
      }
      if (isStale()) return;
      this.reset();
    },

    reset(options?: { clearDesktopCredential?: boolean }) {
      this.sessionGen = bumpAuthSessionGen();
      this.user = null;
      this.offlineSession = false;
      this.loading = false;
      setCsrf("");
      setSyncCsrf("");
      if (options?.clearDesktopCredential) {
        void this.clearDesktopCredentialCas();
      } else {
        clearDesktopAuthCredentialMemory();
      }
      void this.teardownDesktopTransportsAndTimers();
      usePreferences().reset();
      useNotifications().reset();
      useFocus().reset();
    },
  },
});
