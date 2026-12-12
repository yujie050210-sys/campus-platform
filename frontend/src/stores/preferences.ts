import { computed, ref } from "vue";
import { defineStore } from "pinia";
import {
  fetchCalendarCurrent,
  fetchPreferences,
  patchPreferences,
} from "../api/settings";
import type {
  AcademicCalendarCurrentResponse,
  UserPreferences,
  UserPreferencesPatch,
} from "../api/types";
import {
  getActiveLocalDb,
  getActiveOfflineUserId,
  getRuntimeAuthEpoch,
} from "../offline/db";
import {
  getAuthSessionGen,
  isEffectiveOnline,
  isNetworkError,
  isSessionStaleError,
} from "../offline/network";
import {
  cachePreferencesFromRest,
  DEFAULT_USER_PREFERENCE_VALUES,
  getPreferencesLocal,
  getSnapshot,
  localDateISO,
  saveSnapshot,
  updatePreferencesLocal,
} from "../offline/repository";
import { flushOutbox, triggerPushDebounced } from "../offline/syncEngine";
import type { LocalUserPreference } from "../offline/types";
import { applyAppearance } from "./theme";

export type WeekStatus = "in_term" | "before_term" | "after_term" | "unconfigured";

export interface WeekInfo {
  label: string;
  status: WeekStatus;
  weekNumber: number | null;
  source: "term_start_monday" | "academic_calendar" | "none";
}

export interface PreferencesSessionContext {
  userId: number;
  role: "student" | "admin";
  authGen: number;
  offlineOnly?: boolean;
}

const MS_PER_DAY = 86_400_000;
const CALENDAR_SNAPSHOT_KEY = "calendar:current";

function defaultPreferencesState(): UserPreferences {
  return {
    ...DEFAULT_USER_PREFERENCE_VALUES,
    custom_period_times_json: [...DEFAULT_USER_PREFERENCE_VALUES.custom_period_times_json],
    version: 1,
  };
}

function parseIsoDayUtc(iso: string): number | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso.trim());
  if (!m) return null;
  const y = Number(m[1]);
  const mo = Number(m[2]);
  const d = Number(m[3]);
  const dt = new Date(Date.UTC(y, mo - 1, d));
  if (
    dt.getUTCFullYear() !== y ||
    dt.getUTCMonth() !== mo - 1 ||
    dt.getUTCDate() !== d
  ) {
    return null;
  }
  return Math.floor(dt.getTime() / MS_PER_DAY);
}

/**
 * Pure dynamic teaching-week calculation shared by AppShell and TodayPage.
 * Priority:
 * 1) UserPreference.term_start_monday (<0 -> 未开学, 0..30*7-1 -> 第 N 周, >=30*7 -> 未设周次)
 * 2) AcademicCalendar (recomputed dynamically from term_start_date + total_weeks against todayDate)
 * 3) Unconfigured ("未设周次")
 * Never falls back to timetable:<term>.
 */
export function computeWeekInfo(
  termStartMonday: string | null | undefined,
  calendar: AcademicCalendarCurrentResponse | null | undefined,
  todayDate: Date = new Date(),
): WeekInfo {
  const todayIso = localDateISO(todayDate);
  const todayDay = parseIsoDayUtc(todayIso);

  if (termStartMonday && todayDay != null) {
    const startDay = parseIsoDayUtc(termStartMonday);
    if (startDay != null) {
      const diff = todayDay - startDay;
      if (diff < 0) {
        return {
          label: "未开学",
          status: "before_term",
          weekNumber: null,
          source: "term_start_monday",
        };
      }
      if (diff < 30 * 7) {
        const week = Math.floor(diff / 7) + 1;
        return {
          label: `第 ${week} 周`,
          status: "in_term",
          weekNumber: week,
          source: "term_start_monday",
        };
      }
      return {
        label: "未设周次",
        status: "unconfigured",
        weekNumber: null,
        source: "term_start_monday",
      };
    }
  }

  if (
    calendar &&
    calendar.source === "academic_calendar" &&
    calendar.term_start_date &&
    typeof calendar.total_weeks === "number" &&
    calendar.total_weeks > 0 &&
    todayDay != null
  ) {
    const calStartDay = parseIsoDayUtc(calendar.term_start_date);
    if (calStartDay != null) {
      const diff = todayDay - calStartDay;
      if (diff < 0) {
        return {
          label: "未开学",
          status: "before_term",
          weekNumber: null,
          source: "academic_calendar",
        };
      }
      if (diff < calendar.total_weeks * 7) {
        const week = Math.floor(diff / 7) + 1;
        return {
          label: `第 ${week} 周`,
          status: "in_term",
          weekNumber: week,
          source: "academic_calendar",
        };
      }
      return {
        label: "非教学周",
        status: "after_term",
        weekNumber: null,
        source: "academic_calendar",
      };
    }
  }

  return {
    label: "未设周次",
    status: "unconfigured",
    weekNumber: null,
    source: "none",
  };
}

function isValidPreferencesResponse(raw: unknown): raw is UserPreferences {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return false;
  const obj = raw as Record<string, unknown>;
  return (
    typeof obj.weekly_focus_target_minutes === "number" &&
    typeof obj.theme_mode === "string" &&
    typeof obj.ui_density === "string"
  );
}

function isValidCalendarResponse(raw: unknown): raw is AcademicCalendarCurrentResponse {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return false;
  const status = (raw as { status?: unknown }).status;
  return (
    status === "unconfigured" ||
    status === "before_term" ||
    status === "in_term" ||
    status === "after_term"
  );
}

function localPrefToView(row: LocalUserPreference): UserPreferences {
  return {
    current_term: row.current_term,
    term_start_monday: row.term_start_monday,
    gpa_scale: row.gpa_scale,
    custom_period_times_json: Array.isArray(row.custom_period_times_json)
      ? row.custom_period_times_json
      : [],
    weekly_focus_target_minutes: row.weekly_focus_target_minutes || 150,
    pomodoro_minutes: row.pomodoro_minutes || 25,
    short_break_minutes: row.short_break_minutes || 5,
    long_break_minutes: row.long_break_minutes || 15,
    auto_start_break: Boolean(row.auto_start_break),
    sound_enabled: Boolean(row.sound_enabled),
    default_task_minutes: row.default_task_minutes || 30,
    conflict_alert_enabled: Boolean(row.conflict_alert_enabled),
    theme_mode: row.theme_mode,
    ui_density: row.ui_density,
    notify_before_class_minutes: row.notify_before_class_minutes ?? 15,
    notify_ddl_enabled: Boolean(row.notify_ddl_enabled),
    default_rag_scope: row.default_rag_scope,
    web_search_policy: row.web_search_policy,
    answer_style: row.answer_style,
    version: row.version ?? 1,
  };
}

function applyAppearanceFromPrefs(p: UserPreferences): void {
  applyAppearance(p.theme_mode, p.ui_density);
}

export const usePreferences = defineStore("preferences", () => {
  const prefs = ref<UserPreferences>(defaultPreferencesState());
  const calendar = ref<AcademicCalendarCurrentResponse | null>(null);
  const loaded = ref(false);
  const loading = ref(false);
  const ownerUserId = ref<number | null>(null);
  const ownerRole = ref<"student" | "admin" | null>(null);

  const weekInfo = computed<WeekInfo>(() =>
    computeWeekInfo(prefs.value.term_start_monday, calendar.value),
  );

  const weeklyTargetMinutes = computed<number>(() => {
    const val = Number(prefs.value.weekly_focus_target_minutes);
    return Number.isFinite(val) && val > 0 ? val : 150;
  });

  function isSameContext(
    ctx: Pick<PreferencesSessionContext, "userId" | "authGen">,
  ): boolean {
    return (
      getAuthSessionGen() === ctx.authGen &&
      ownerUserId.value === ctx.userId
    );
  }

  async function hydrate(ctx: PreferencesSessionContext): Promise<void> {
    if (getAuthSessionGen() !== ctx.authGen) return;
    ownerUserId.value = ctx.userId;
    ownerRole.value = ctx.role;
    loading.value = true;

    const capturedDb = ctx.role === "student" ? getActiveLocalDb() : null;
    const capturedEpoch = getRuntimeAuthEpoch();

    try {
      // Students hydrate cached local preferences + calendar snapshot first
      if (
        ctx.role === "student" &&
        capturedDb &&
        getActiveOfflineUserId() === ctx.userId
      ) {
        const [localPref, localCalSnap] = await Promise.all([
          getPreferencesLocal(capturedDb).catch(() => null),
          getSnapshot<AcademicCalendarCurrentResponse>(capturedDb, CALENDAR_SNAPSHOT_KEY).catch(
            () => null,
          ),
        ]);
        if (!isSameContext(ctx)) return;
        if (localPref) {
          prefs.value = localPrefToView(localPref);
          applyAppearanceFromPrefs(prefs.value);
          loaded.value = true;
        }
        if (localCalSnap?.data && isValidCalendarResponse(localCalSnap.data)) {
          calendar.value = localCalSnap.data;
        }
      }

      if (ctx.offlineOnly || !isEffectiveOnline()) {
        loaded.value = true;
        return;
      }

      const [prefRes, calRes] = await Promise.allSettled([
        fetchPreferences(),
        fetchCalendarCurrent(),
      ]);

      if (!isSameContext(ctx)) return;

      if (prefRes.status === "fulfilled" && isValidPreferencesResponse(prefRes.value)) {
        prefs.value = prefRes.value;
        applyAppearanceFromPrefs(prefs.value);
        loaded.value = true;
        if (
          ctx.role === "student" &&
          capturedDb &&
          getActiveLocalDb() === capturedDb &&
          getActiveOfflineUserId() === ctx.userId &&
          getRuntimeAuthEpoch() === capturedEpoch
        ) {
          await cachePreferencesFromRest(
            capturedDb,
            prefRes.value,
            ctx.userId,
            capturedEpoch,
          ).catch(() => {});
        }
      }

      if (!isSameContext(ctx)) return;

      if (calRes.status === "fulfilled" && isValidCalendarResponse(calRes.value)) {
        calendar.value = calRes.value;
        if (
          ctx.role === "student" &&
          capturedDb &&
          getActiveLocalDb() === capturedDb &&
          getActiveOfflineUserId() === ctx.userId &&
          getRuntimeAuthEpoch() === capturedEpoch
        ) {
          await saveSnapshot(
            capturedDb,
            CALENDAR_SNAPSHOT_KEY,
            calRes.value,
            ctx.userId,
            capturedEpoch,
          ).catch(() => {});
        }
      }
    } finally {
      if (isSameContext(ctx)) {
        loading.value = false;
        loaded.value = true;
      }
    }
  }

  /**
   * Read-only refresh from local Dexie (triggered by syncEngine pull updates).
   * Never writes to Dexie and never issues HTTP requests (avoids pull-write loops).
   */
  async function refreshFromLocal(ctx: {
    userId: number;
    role: "student" | "admin";
    authGen: number;
  }): Promise<void> {
    if (ctx.role !== "student" || !isSameContext(ctx)) return;
    const db = getActiveLocalDb();
    if (!db || getActiveOfflineUserId() !== ctx.userId) return;
    const [localPref, localCalSnap] = await Promise.all([
      getPreferencesLocal(db).catch(() => null),
      getSnapshot<AcademicCalendarCurrentResponse>(db, CALENDAR_SNAPSHOT_KEY).catch(
        () => null,
      ),
    ]);
    if (!isSameContext(ctx) || getActiveLocalDb() !== db) return;
    if (localPref) {
      prefs.value = localPrefToView(localPref);
      applyAppearanceFromPrefs(prefs.value);
      loaded.value = true;
    }
    if (localCalSnap?.data && isValidCalendarResponse(localCalSnap.data)) {
      calendar.value = localCalSnap.data;
    }
  }

  async function refreshCalendar(
    ctx: { userId: number; role: "student" | "admin"; authGen: number },
    term?: string,
  ): Promise<void> {
    if (!isEffectiveOnline() || !isSameContext(ctx)) return;
    const capturedDb = ctx.role === "student" ? getActiveLocalDb() : null;
    const capturedEpoch = getRuntimeAuthEpoch();
    try {
      const cal = await fetchCalendarCurrent(term);
      if (!isSameContext(ctx) || !isValidCalendarResponse(cal)) return;
      calendar.value = cal;
      if (
        ctx.role === "student" &&
        capturedDb &&
        getActiveLocalDb() === capturedDb &&
        getActiveOfflineUserId() === ctx.userId &&
        getRuntimeAuthEpoch() === capturedEpoch
      ) {
        await saveSnapshot(
          capturedDb,
          CALENDAR_SNAPSHOT_KEY,
          cal,
          ctx.userId,
          capturedEpoch,
        ).catch(() => {});
      }
    } catch {
      /* ignore non-fatal calendar refresh error */
    }
  }

  async function updatePreferences(
    patch: UserPreferencesPatch,
    ctx: { userId: number; role: "student" | "admin"; authGen: number },
  ): Promise<{ saved: "online" | "offline" | "stale" }> {
    if (getAuthSessionGen() !== ctx.authGen) return { saved: "stale" };
    ownerUserId.value = ctx.userId;
    ownerRole.value = ctx.role;

    const capturedDb = ctx.role === "student" ? getActiveLocalDb() : null;
    const capturedEpoch = getRuntimeAuthEpoch();

    const contextIsCurrent = () => isSameContext(ctx) && (ctx.role !== "student" || (
      capturedDb !== null && getActiveLocalDb() === capturedDb &&
      getActiveOfflineUserId() === ctx.userId && getRuntimeAuthEpoch() === capturedEpoch
    ));
    let pendingRemains = false;
    let queuedPatch = patch;
    if (!contextIsCurrent()) return { saved: "stale" };
    if (ctx.role === "student" && capturedDb && isEffectiveOnline()) {
      const local = await getPreferencesLocal(capturedDb);
      if (!contextIsCurrent()) return { saved: "stale" };
      if (local && local.local_pending > 0) {
        try {
          await flushOutbox(capturedDb, ctx.userId, capturedEpoch, ctx.authGen);
        } catch (err) {
          if (!contextIsCurrent() || isSessionStaleError(err)) return { saved: "stale" };
          if (!isNetworkError(err)) throw err;
        }
        if (!contextIsCurrent()) return { saved: "stale" };
        const afterFlush = await getPreferencesLocal(capturedDb);
        if (!contextIsCurrent()) return { saved: "stale" };
        pendingRemains = (afterFlush?.local_pending ?? 0) > 0;
        if (pendingRemains) {
          const queued = await capturedDb.sync_outbox.where("entity").equals("user_preference").sortBy("seq");
          if (!contextIsCurrent()) return { saved: "stale" };
          // Attempted/failed operations stay immutable; carry their field changes
          // into the new operation so a later acknowledgement cannot lose them.
          queuedPatch = queued.reduce<UserPreferencesPatch>((merged, op) => (
            op.action === "upsert" ? { ...merged, ...op.payload } : merged
          ), {});
          queuedPatch = { ...queuedPatch, ...patch };
        }
      }
    }

    if (isEffectiveOnline() && !pendingRemains) {
      try {
        const updated = await patchPreferences(patch);
        if (!contextIsCurrent()) return { saved: "stale" };
        if (isValidPreferencesResponse(updated)) {
          prefs.value = updated;
        } else {
          prefs.value = { ...prefs.value, ...patch };
        }
        applyAppearanceFromPrefs(prefs.value);
        loaded.value = true;

        if (
          ctx.role === "student" &&
          capturedDb &&
          getActiveLocalDb() === capturedDb &&
          getActiveOfflineUserId() === ctx.userId &&
          getRuntimeAuthEpoch() === capturedEpoch
        ) {
          await cachePreferencesFromRest(
            capturedDb,
            prefs.value,
            ctx.userId,
            capturedEpoch,
          ).catch(() => {});
        }
        if (!contextIsCurrent()) return { saved: "stale" };
        if (patch.current_term !== undefined || patch.term_start_monday !== undefined) {
          void refreshCalendar(ctx, prefs.value.current_term || undefined);
        }
        return { saved: "online" };
      } catch (err) {
        if (isSessionStaleError(err) || !contextIsCurrent()) {
          return { saved: "stale" };
        }
        if (ctx.role !== "student" || !isNetworkError(err)) {
          throw err;
        }
        // Student network failure seamlessly falls through to local outbox path
      }
    }

    if (ctx.role !== "student") {
      throw new Error("管理端偏好设置需要联网保存");
    }

    if (
      !contextIsCurrent() ||
      !capturedDb ||
      getActiveLocalDb() !== capturedDb ||
      getActiveOfflineUserId() !== ctx.userId
    ) {
      return { saved: "stale" };
    }

    const localRow = await updatePreferencesLocal(
      capturedDb,
      queuedPatch,
      ctx.userId,
      capturedEpoch,
    );
    if (!contextIsCurrent()) return { saved: "stale" };
    prefs.value = localPrefToView(localRow);
    applyAppearanceFromPrefs(prefs.value);
    loaded.value = true;
    triggerPushDebounced();
    return { saved: "offline" };
  }

  function reset(): void {
    prefs.value = defaultPreferencesState();
    calendar.value = null;
    loaded.value = false;
    loading.value = false;
    ownerUserId.value = null;
    ownerRole.value = null;
  }

  return {
    prefs,
    calendar,
    loaded,
    loading,
    ownerUserId,
    ownerRole,
    weekInfo,
    weeklyTargetMinutes,
    hydrate,
    refreshFromLocal,
    refreshCalendar,
    updatePreferences,
    reset,
  };
});
