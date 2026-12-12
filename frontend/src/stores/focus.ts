import { defineStore } from "pinia";
import { ElMessage } from "element-plus";
import { api, ApiError } from "../api/client";
import { syncDesktopTrayFocus } from "../api/desktop";
import type { FocusHeartbeatResponse, FocusSession } from "../api/types";
import {
  getActiveLocalDb,
  getActiveOfflineUserId,
  getRuntimeAuthEpoch,
} from "../offline/db";
import {
  getAuthSessionGen,
  installAuthFetchGuard,
  isBrowserOnline,
  isNetworkError,
  isSessionStaleError,
} from "../offline/network";
import {
  cacheFocusFromRest,
  getCurrentFocusLocal,
  getCurrentFocusLocalWithMeta,
  logManualFocusLocal,
  startFocusLocal,
  transitionFocusLocal,
} from "../offline/repository";
import { triggerPushDebounced } from "../offline/syncEngine";
import { usePreferences } from "./preferences";

/**
 * 后端 FOCUS_STALE_SECONDS / 60。current 路由为了保持既有响应形状不单列
 * stale_minutes，因此这里保留同值兜底；start/transition 的视图若带分钟数则优先用。
 */
export const FOCUS_STALE_MINUTES = 60;

/** M4-B1 专注在线心跳周期（60s，与后端 Redis ZSET TTL 120s 配套）。 */
export const FOCUS_HEARTBEAT_INTERVAL_MS = 60_000;

/** 使用浏览器原生 Web Audio API 播放柔和提示音，headless 或自动播放策略拒绝时静默降级。 */
export function playFocusChime(): void {
  try {
    const AudioCtx =
      (window as unknown as { AudioContext?: typeof AudioContext; webkitAudioContext?: typeof AudioContext })
        .AudioContext ??
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(587.33, ctx.currentTime);
    gain.gain.setValueAtTime(0.08, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.5);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.52);
    osc.onended = () => {
      void ctx.close().catch(() => {});
    };
  } catch {
    /* headless / autoplay restricted — silent degradation */
  }
}

type StaleCapable = { stale_truncated?: boolean; stale_minutes?: number };

interface FocusAuthContext {
  db: ReturnType<typeof getActiveLocalDb>;
  uid: number | null;
  epoch: number;
  authGen: number;
}

function captureFocusAuthContext(): FocusAuthContext {
  return {
    db: getActiveLocalDb(),
    uid: getActiveOfflineUserId(),
    epoch: getRuntimeAuthEpoch(),
    authGen: getAuthSessionGen(),
  };
}

function isSameFocusAuthContext(ctx: FocusAuthContext): boolean {
  if (getAuthSessionGen() !== ctx.authGen) return false;
  if (ctx.db != null) {
    return (
      getActiveLocalDb() === ctx.db &&
      getActiveOfflineUserId() === ctx.uid &&
      getRuntimeAuthEpoch() === ctx.epoch
    );
  }
  return (
    getActiveLocalDb() === null &&
    getActiveOfflineUserId() === ctx.uid &&
    getRuntimeAuthEpoch() === ctx.epoch
  );
}

export const useFocus = defineStore("focus", {
  state: () => ({
    session: null as FocusSession | null,
    fetchedAt: 0,
    tick: 0,
    loading: false,
    offline: false,
    /** 待提示的失联结算：只有 FocusPage 真正展示后才清除，refresh 不得覆盖。 */
    staleTruncated: false,
    staleMinutes: null as number | null,
    timer: 0 as number | ReturnType<typeof setInterval>,
    autoFinishing: false,
    /** 纯前端内存休息阶段：严禁写入 FocusSession / outbox / 统计。 */
    breakActive: false,
    breakKind: "short" as "short" | "long",
    breakEndsAt: 0,
    breakDurationSec: 0,
    breakTimer: 0 as number | ReturnType<typeof setInterval>,
    breakTick: 0,
    /** M4-B1 显式在线专注人数上报开关：严格默认 false，纯内存态，绝不写 Dexie/outbox。 */
    shareFocusPresence: false,
    heartbeatTimer: 0 as number | ReturnType<typeof setInterval>,
    heartbeatInFlight: false,
    heartbeatSessionId: null as number | null,
    heartbeatAuthGen: 0,
    heartbeatSchool: "",
  }),
  getters: {
    isActive: (state) => state.session?.status === "running" || state.session?.status === "paused",
    remainingSeconds(): number {
      if (!this.session) return 0;
      if (this.session.status !== "running") return this.session.remaining_seconds;
      const elapsed = (Date.now() - this.fetchedAt) / 1000;
      // tick 依赖：让 getter 随秒刷新
      void this.tick;
      return Math.max(0, Math.round(this.session.remaining_seconds - elapsed));
    },
    elapsedLabel(): string {
      const total = Math.max(0, (this.session?.target_minutes || 0) * 60 - this.remainingSeconds);
      const minutes = Math.floor(total / 60);
      const seconds = total % 60;
      return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
    },
    remainingLabel(): string {
      const minutes = Math.floor(this.remainingSeconds / 60);
      const seconds = this.remainingSeconds % 60;
      return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
    },
    breakRemainingSeconds(): number {
      if (!this.breakActive) return 0;
      void this.breakTick;
      return Math.max(0, Math.ceil((this.breakEndsAt - Date.now()) / 1000));
    },
    breakRemainingLabel(): string {
      const sec = this.breakRemainingSeconds;
      const m = Math.floor(sec / 60);
      const s = sec % 60;
      return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
    },
  },
  actions: {
    /** 将番茄钟阶段与截止时间戳同步给 Rust 托盘/通知调度器（绝不传课程/任务敏感文本，§6）。 */
    syncDesktopTrayState() {
      if (this.breakActive) {
        const rem = this.breakRemainingSeconds;
        void syncDesktopTrayFocus({
          phase: "break",
          remaining_seconds: rem,
          ends_at_ms: this.breakEndsAt > 0 ? this.breakEndsAt : Date.now() + rem * 1000,
          session_key: `break:${this.breakEndsAt || Date.now()}`,
        });
        return;
      }
      if (this.session?.status === "running") {
        const rem = this.remainingSeconds;
        const key = this.session.client_uuid || String(this.session.id);
        void syncDesktopTrayFocus({
          phase: "running",
          remaining_seconds: rem,
          ends_at_ms: Date.now() + rem * 1000,
          session_key: `focus:${key}`,
        });
        return;
      }
      if (this.session?.status === "paused") {
        const rem = this.remainingSeconds;
        const key = this.session.client_uuid || String(this.session.id);
        void syncDesktopTrayFocus({
          phase: "paused",
          remaining_seconds: rem,
          ends_at_ms: null,
          session_key: `focus:${key}`,
        });
        return;
      }
      void syncDesktopTrayFocus({
        phase: "idle",
        remaining_seconds: 0,
        ends_at_ms: null,
        session_key: null,
      });
    },
    reset() {
      this.stopTicking();
      this.stopHeartbeat();
      this.skipBreak();
      this.shareFocusPresence = false;
      this.heartbeatAuthGen = 0;
      this.heartbeatSchool = "";
      this.session = null;
      this.fetchedAt = 0;
      this.tick = 0;
      this.loading = false;
      this.offline = false;
      this.staleTruncated = false;
      this.staleMinutes = null;
      this.autoFinishing = false;
      this.syncDesktopTrayState();
    },
    /** M4-B1：停止专注在线心跳定时器与在途状态（登出/暂停/完成/换校/卸载均调用）。 */
    stopHeartbeat() {
      if (this.heartbeatTimer) {
        window.clearInterval(this.heartbeatTimer);
        this.heartbeatTimer = 0;
      }
      this.heartbeatSessionId = null;
      this.heartbeatInFlight = false;
    },
    /** M4-B1：换校时立刻清理心跳定时器并关闭显式上报，避免跨校残留。 */
    handleSchoolChange() {
      this.stopHeartbeat();
      this.shareFocusPresence = false;
      this.heartbeatSchool = "";
    },
    /** M4-B1：切换是否参与在线专注人数统计（显式用户动作，默认 false）。 */
    setShareFocusPresence(enabled: boolean, school?: string) {
      this.shareFocusPresence = Boolean(enabled);
      if (typeof school === "string") {
        this.heartbeatSchool = school;
      }
      if (!this.shareFocusPresence) {
        this.stopHeartbeat();
        return;
      }
      this.syncHeartbeatLoop(school);
    },
    /** M4-B1：单次专注在线心跳上报（仅运行中 + 在线 + 服务端正整数 ID + 开关开启）。 */
    async sendFocusHeartbeat(): Promise<void> {
      if (
        !this.shareFocusPresence ||
        !this.session ||
        this.session.status !== "running" ||
        this.session.id <= 0 ||
        !isBrowserOnline()
      ) {
        this.stopHeartbeat();
        return;
      }
      if (this.heartbeatInFlight) return;
      const ctx = captureFocusAuthContext();
      const targetSessionId = this.session.id;
      const capturedSchool = this.heartbeatSchool;
      this.heartbeatInFlight = true;
      try {
        const res = await api<FocusHeartbeatResponse>("/study/focus/heartbeat", {
          method: "POST",
          body: { session_id: targetSessionId },
        });
        if (
          !isSameFocusAuthContext(ctx) ||
          this.heartbeatSchool !== capturedSchool ||
          !this.shareFocusPresence ||
          this.session?.id !== targetSessionId ||
          this.session?.status !== "running"
        ) {
          this.stopHeartbeat();
          return;
        }
        if (res?.revoked) {
          this.stopHeartbeat();
        }
      } catch (err) {
        if (
          isSessionStaleError(err) ||
          !isSameFocusAuthContext(ctx) ||
          this.heartbeatSchool !== capturedSchool
        ) {
          this.stopHeartbeat();
          return;
        }
        if (err instanceof ApiError && (err.status === 401 || err.status === 403 || err.status === 404 || err.status === 409)) {
          this.stopHeartbeat();
        }
        /* 网络波动静默跳过本拍，由下一 60s 周期重试，不打断专注 */
      } finally {
        if (isSameFocusAuthContext(ctx)) {
          this.heartbeatInFlight = false;
        }
      }
    },
    /** M4-B1：按当前会话状态同步 60s 心跳循环。 */
    syncHeartbeatLoop(school?: string) {
      if (typeof school === "string") {
        this.heartbeatSchool = school;
      }
      if (
        !this.shareFocusPresence ||
        !this.session ||
        this.session.status !== "running" ||
        this.session.id <= 0 ||
        !isBrowserOnline()
      ) {
        this.stopHeartbeat();
        return;
      }
      const currentGen = getAuthSessionGen();
      if (
        this.heartbeatTimer &&
        this.heartbeatSessionId === this.session.id &&
        this.heartbeatAuthGen === currentGen
      ) {
        return;
      }
      this.stopHeartbeat();
      this.heartbeatSessionId = this.session.id;
      this.heartbeatAuthGen = currentGen;
      void this.sendFocusHeartbeat();
      this.heartbeatTimer = window.setInterval(() => {
        void this.sendFocusHeartbeat();
      }, FOCUS_HEARTBEAT_INTERVAL_MS);
    },
    startBreak(kind: "short" | "long" = "short", customMinutes?: number) {
      this.skipBreak();
      const prefs = usePreferences().prefs;
      const mins =
        customMinutes ?? (kind === "long" ? prefs.long_break_minutes : prefs.short_break_minutes);
      const safeSec = Math.max(1, Math.min(60, Math.round(mins || 5))) * 60;
      this.breakKind = kind;
      this.breakDurationSec = safeSec;
      this.breakEndsAt = Date.now() + safeSec * 1000;
      this.breakActive = true;
      this.breakTick = Date.now();
      this.syncDesktopTrayState();
      this.breakTimer = window.setInterval(() => {
        this.breakTick = Date.now();
        if (this.breakRemainingSeconds <= 0) {
          this.skipBreak();
          if (usePreferences().prefs.sound_enabled) {
            playFocusChime();
          }
        }
      }, 1000);
    },
    skipBreak() {
      if (this.breakTimer) {
        window.clearInterval(this.breakTimer);
        this.breakTimer = 0;
      }
      const wasActive = this.breakActive;
      this.breakActive = false;
      this.breakEndsAt = 0;
      this.breakDurationSec = 0;
      if (wasActive) {
        this.syncDesktopTrayState();
      }
    },
    apply(session: FocusSession | null) {
      this.session = session;
      this.fetchedAt = Date.now();
      this.syncDesktopTrayState();
      if (!session || session.status !== "running" || session.id <= 0) {
        this.stopHeartbeat();
      } else if (this.shareFocusPresence) {
        this.syncHeartbeatLoop();
      }
    },
    /** 只增不减：本次响应没有 flag 时保留尚未消费的待提示。 */
    rememberStale(data: StaleCapable) {
      if (!data.stale_truncated) return;
      this.staleTruncated = true;
      this.staleMinutes =
        typeof data.stale_minutes === "number" ? data.stale_minutes : FOCUS_STALE_MINUTES;
    },
    /** 消费一次并清除；返回分钟数，没有待提示时返回 null。 */
    consumeStaleNotice(): number | null {
      if (!this.staleTruncated) return null;
      const minutes = this.staleMinutes ?? FOCUS_STALE_MINUTES;
      this.staleTruncated = false;
      this.staleMinutes = null;
      return minutes;
    },
    async refresh(): Promise<boolean> {
      installAuthFetchGuard();
      const ctx = captureFocusAuthContext();
      // 请求前先捕获本地已知 target_minutes，用于 /current 失联时推导动态 staleMinutes
      let capturedTarget = this.session?.target_minutes ?? null;
      if (capturedTarget == null && ctx.db) {
        try {
          const localSnap = await getCurrentFocusLocal(ctx.db);
          if (!isSameFocusAuthContext(ctx)) return false;
          capturedTarget = localSnap?.target_minutes ?? null;
        } catch {
          capturedTarget = null;
        }
      }
      if (!isBrowserOnline()) {
        try {
          const localRes = ctx.db
            ? await getCurrentFocusLocalWithMeta(ctx.db)
            : { session: null, stale_truncated: false, stale_minutes: null };
          if (!isSameFocusAuthContext(ctx)) return false;
          this.apply(localRes.session);
          if (localRes.stale_truncated) {
            this.rememberStale({
              stale_truncated: true,
              stale_minutes: localRes.stale_minutes ?? FOCUS_STALE_MINUTES,
            });
            triggerPushDebounced();
          }
          this.offline = true;
        } catch (localErr) {
          if (!isSameFocusAuthContext(ctx)) return false;
          throw localErr;
        }
        return this.staleTruncated;
      }
      try {
        const data = await api<{ session: FocusSession | null } & StaleCapable>(
          "/focus/sessions/current",
        );
        if (!isSameFocusAuthContext(ctx)) return false;
        this.apply(data.session);
        if (data.stale_truncated) {
          const derivedMinutes =
            typeof data.stale_minutes === "number"
              ? data.stale_minutes
              : Math.max(FOCUS_STALE_MINUTES, capturedTarget ?? FOCUS_STALE_MINUTES);
          this.rememberStale({ stale_truncated: true, stale_minutes: derivedMinutes });
        }
        this.offline = false;
        if (ctx.db && ctx.uid != null) {
          void cacheFocusFromRest(ctx.db, data.session, ctx.uid, ctx.epoch).catch(() => {});
        }
        return this.staleTruncated;
      } catch (err) {
        if (isSessionStaleError(err) || !isSameFocusAuthContext(ctx)) {
          return false;
        }
        const netErr = isNetworkError(err);
        if (netErr && ctx.db) {
          try {
            const localRes = await getCurrentFocusLocalWithMeta(ctx.db);
            if (!isSameFocusAuthContext(ctx)) return false;
            this.offline = true;
            this.apply(localRes.session);
            if (localRes.stale_truncated) {
              this.rememberStale({
                stale_truncated: true,
                stale_minutes: localRes.stale_minutes ?? FOCUS_STALE_MINUTES,
              });
              triggerPushDebounced();
            }
          } catch (localErr) {
            if (!isSameFocusAuthContext(ctx)) return false;
            throw localErr;
          }
        } else {
          if (!isSameFocusAuthContext(ctx)) return false;
          this.offline = netErr;
        }
        return this.staleTruncated;
      }
    },
    startTicking() {
      if (this.timer) return;
      this.timer = window.setInterval(() => {
        this.tick = Date.now();
        if (
          this.session?.status === "running" &&
          this.remainingSeconds === 0 &&
          !this.autoFinishing
        ) {
          void this.handleNaturalZeroFinish();
        }
      }, 1000);
    },
    async handleNaturalZeroFinish() {
      if (this.autoFinishing || !this.session || this.session.status !== "running") return;
      const ctx = captureFocusAuthContext();
      this.autoFinishing = true;
      try {
        const res = await this.transition("finish", { natural: true });
        if (!isSameFocusAuthContext(ctx) || !res) return;
        const prefs = usePreferences().prefs;
        if (prefs.sound_enabled) {
          playFocusChime();
        }
        if (res.status === "completed" && prefs.auto_start_break) {
          this.startBreak("short");
        }
      } catch {
        /* 交由用户手动重刷或下次 tick 恢复 */
      } finally {
        if (isSameFocusAuthContext(ctx)) {
          this.autoFinishing = false;
        }
      }
    },
    stopTicking() {
      if (this.timer) {
        window.clearInterval(this.timer);
        this.timer = 0;
      }
    },
    async logManual(input: {
      ended_at: string;
      duration_minutes: number;
      task_id: number | null;
      key: string;
    }) {
      installAuthFetchGuard();
      const ctx = captureFocusAuthContext();
      if (!isBrowserOnline() && ctx.db) {
        const local = await logManualFocusLocal(ctx.db, {
          ended_at: input.ended_at,
          duration_minutes: input.duration_minutes,
          task_id: input.task_id,
        });
        if (!isSameFocusAuthContext(ctx)) return null;
        triggerPushDebounced();
        return local;
      }
      try {
        const data = await api<FocusSession>("/focus/sessions/manual", {
          method: "POST",
          body: {
            ended_at: input.ended_at,
            duration_minutes: input.duration_minutes,
            task_id: input.task_id,
          },
          headers: { "X-Idempotency-Key": input.key },
        });
        if (!isSameFocusAuthContext(ctx)) return null;
        if (ctx.db && ctx.uid != null) {
          void cacheFocusFromRest(ctx.db, data, ctx.uid, ctx.epoch).catch(() => {});
        }
        return data;
      } catch (err) {
        if (isSessionStaleError(err) || !isSameFocusAuthContext(ctx)) return null;
        if (isNetworkError(err) && ctx.db) {
          const local = await logManualFocusLocal(ctx.db, {
            ended_at: input.ended_at,
            duration_minutes: input.duration_minutes,
            task_id: input.task_id,
          });
          if (!isSameFocusAuthContext(ctx)) return null;
          triggerPushDebounced();
          return local;
        }
        throw err;
      }
    },
    async start(duration: number, taskId: number | null, key: string) {
      installAuthFetchGuard();
      const ctx = captureFocusAuthContext();
      if (!isBrowserOnline() && ctx.db) {
        try {
          const local = await startFocusLocal(ctx.db, {
            duration_minutes: duration,
            task_id: taskId,
          });
          if (!isSameFocusAuthContext(ctx)) return null;
          this.apply(local);
          this.offline = true;
          triggerPushDebounced();
          return local;
        } catch (localErr) {
          if (!isSameFocusAuthContext(ctx)) return null;
          throw localErr;
        }
      }
      try {
        const data = await api<FocusSession>("/focus/sessions", {
          method: "POST",
          body: { duration_minutes: duration, task_id: taskId },
          headers: { "X-Idempotency-Key": key },
        });
        if (!isSameFocusAuthContext(ctx)) return null;
        this.apply(data);
        this.rememberStale(data);
        this.offline = false;
        if (ctx.db && ctx.uid != null) {
          void cacheFocusFromRest(ctx.db, data, ctx.uid, ctx.epoch).catch(() => {});
        }
        return data;
      } catch (err) {
        if (isSessionStaleError(err) || !isSameFocusAuthContext(ctx)) {
          return null;
        }
        if (isNetworkError(err) && ctx.db) {
          try {
            const local = await startFocusLocal(ctx.db, {
              duration_minutes: duration,
              task_id: taskId,
            });
            if (!isSameFocusAuthContext(ctx)) return null;
            this.apply(local);
            this.offline = true;
            triggerPushDebounced();
            return local;
          } catch (localErr) {
            if (!isSameFocusAuthContext(ctx)) return null;
            throw localErr;
          }
        }
        throw err;
      }
    },
    async transition(action: "pause" | "resume" | "finish", options?: { natural?: boolean }) {
      if (!this.session) return null;
      if (action === "pause" || action === "finish") {
        // 暂停/结束前立即停掉 60s 心跳，避免在途定时器晚到续租
        this.stopHeartbeat();
      }
      installAuthFetchGuard();
      const ctx = captureFocusAuthContext();
      const targetKey =
        (this.session as FocusSession & { client_uuid?: string }).client_uuid ??
        this.session.id;

      if ((!isBrowserOnline() || this.session.id < 0) && ctx.db) {
        try {
          const local = await transitionFocusLocal(ctx.db, targetKey, action, options);
          if (!isSameFocusAuthContext(ctx)) return null;
          if (local.clock_skew_detected) {
            try {
              ElMessage.warning("检测到本机时钟回拨，本次片段计为 0 秒以保护统计准确。");
            } catch {
              /* ignore */
            }
          }
          this.apply(local);
          this.rememberStale(local);
          this.offline = !isBrowserOnline();
          triggerPushDebounced();
          return local;
        } catch (localErr) {
          if (!isSameFocusAuthContext(ctx)) return null;
          throw localErr;
        }
      }
      try {
        const data = await api<FocusSession>(`/focus/sessions/${this.session.id}/transition`, {
          method: "POST",
          body: { action, expected_version: this.session.version },
        });
        if (!isSameFocusAuthContext(ctx)) return null;
        this.apply(data);
        this.rememberStale(data);
        this.offline = false;
        if (ctx.db && ctx.uid != null) {
          void cacheFocusFromRest(ctx.db, data, ctx.uid, ctx.epoch).catch(() => {});
        }
        return data;
      } catch (err) {
        if (isSessionStaleError(err) || !isSameFocusAuthContext(ctx)) {
          return null;
        }
        if (isNetworkError(err) && ctx.db) {
          try {
            const local = await transitionFocusLocal(ctx.db, targetKey, action, options);
            if (!isSameFocusAuthContext(ctx)) return null;
            if (local.clock_skew_detected) {
              try {
                ElMessage.warning("检测到本机时钟回拨，本次片段计为 0 秒以保护统计准确。");
              } catch {
                /* ignore */
              }
            }
            this.apply(local);
            this.rememberStale(local);
            this.offline = true;
            triggerPushDebounced();
            return local;
          } catch (localErr) {
            if (!isSameFocusAuthContext(ctx)) return null;
            throw localErr;
          }
        }
        throw err;
      }
    },
  },
});
