<script setup lang="ts">
/**
 * 今日学习 · R10（Golf 2026-12-17 质感裁决：tmp/redo/golf-r10-quality.md §3 / §5–§7）
 * - 两列概览：左列（亮 lime 主卡 + 今日安排）、右列（周趋势与打卡玻璃面板 + 近 7 天截止 + 下节课/最近阅读/建库），资料更新收尾
 * - 六个真实 .kpi-cell 放回对应功能块（主卡分钟、本周目标、今日任务、今日课程、连续打卡、截止数），每项只渲染一次
 * - 主卡：左侧分钟数与主操作，右侧计时玻璃片 + 刻度环；周图七条列轴，柱与打卡日期对齐，只排一行星期
 * - 动效：Aurora 光带（可暂停）、打卡成功 BorderBeam、计时件附近 CardSpotlight、分钟数 NumberTicker；
 *   prefers-reduced-motion / data-motion="off" 全停，data-transparency="off" 玻璃退实底
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import {
  ArrowRight,
  Check,
  CheckCircle2,
  Pause,
  Play,
  Plus,
  RefreshCw,
  Timer,
  Upload,
} from "lucide-vue-next";
import OnboardingWizard from "../components/OnboardingWizard.vue";
import PageHeader from "../components/PageHeader.vue";
import WorkspaceSubnav from "../components/WorkspaceSubnav.vue";
import { useMotionPreference } from "../composables/useMotionPreference";
import { useAuth } from "../stores/auth";
import { api, ApiError, formatDate, newIdempotencyKey, todayISO } from "../api/client";
import { fetchAcademicTimetable } from "../api/academics";
import type {
  AcademicTimetableResponse,
  LibraryDocument,
  Summary,
  Task,
  TodayResponse,
} from "../api/types";
import { useFocus } from "../stores/focus";
import { usePreferences } from "../stores/preferences";
import { getActiveLocalDb, getActiveOfflineUserId, getRuntimeAuthEpoch } from "../offline/db";
import {
  getAuthSessionGen,
  isBrowserOnline,
  isNetworkError,
  isSessionStaleError,
} from "../offline/network";
import { cacheDocumentCatalog } from "../offline/bm25";
import {
  cacheTodayFromRest,
  checkinTodayLocal,
  createTaskLocal,
  getSnapshot,
  getSummaryLocal,
  getTodayLocal,
  saveSnapshot,
  toggleTaskLocal,
  type TaskViewModel,
} from "../offline/repository";
import { triggerPushDebounced } from "../offline/syncEngine";
import {
  addBizDays,
  bizDateTimeToUtcIso,
  bizWeekday1to7,
  bizWeekdayLabel,
  detectTaskCourseConflicts,
  formatDeadlineCountdown,
  formatMinutesToHHMM,
  getDailyCourses,
  hasHalfOpenOverlap,
  parseTimeToMinutes,
  toBizDateISO,
  type TimelineCourseBlock,
} from "../utils/timeline";

const router = useRouter();
const auth = useAuth();
const focus = useFocus();
const preferences = usePreferences();
const { reduced: motionReduced } = useMotionPreference();

const onboardingDismissed = ref(
  typeof localStorage !== "undefined" &&
    localStorage.getItem(`campus.onboarding.done.${auth.workspaceId || "default"}`) === "1",
);

const data = ref<TodayResponse | null>(null);
const loading = ref(true);
const error = ref("");
const busyId = ref<number | null>(null);

const announce = ref("");
const pendingDone = ref<Set<number>>(new Set());
const isChecked = (task: Task) => task.status === "done" || pendingDone.value.has(task.id);

const dialogOpen = ref(false);
const draftKind = ref<"task" | "deadline">("task");
const draftTitle = ref("");
const draftMinutes = ref(30);
const draftDate = ref(todayISO());
const draftStartTime = ref("");
const draftEndTime = ref("");
const draftDueTime = ref("23:59");
const draftPlanId = ref<number | null>(null);
const creating = ref(false);

const timetable = ref<AcademicTimetableResponse | null>(null);
const timetableStatus = ref<"idle" | "unconfigured" | "loaded" | "cache" | "error">("idle");
const timetableRetrying = ref(false);

const todayBizDate = computed(() => data.value?.date || toBizDateISO());
const todayCourses = computed<TimelineCourseBlock[]>(() => {
  if (!timetable.value) return [];
  return getDailyCourses({
    date: todayBizDate.value,
    timetable: timetable.value,
    termStartMonday: preferences.prefs.term_start_monday,
    calendar: preferences.calendar,
    customPeriods: preferences.prefs.custom_period_times_json,
  });
});

const deadlines = computed<Task[]>(() => data.value?.deadlines ?? []);
const urgentDdlCount = computed(() =>
  deadlines.value.filter((d) => {
    const info = formatDeadlineCountdown(d.due_at);
    return info.isOverdue || info.isUrgent;
  }).length,
);

const draftConflicts = computed<TimelineCourseBlock[]>(() => {
  if (!preferences.prefs.conflict_alert_enabled) return [];
  if (draftKind.value !== "task" || !draftStartTime.value || draftDate.value !== todayBizDate.value) {
    return [];
  }
  return detectTaskCourseConflicts(
    { planned_start_time: draftStartTime.value, estimated_minutes: draftMinutes.value },
    todayCourses.value,
  );
});

function syncEndFromStartAndMinutes() {
  const s = parseTimeToMinutes(draftStartTime.value);
  if (s == null) {
    draftEndTime.value = "";
    return;
  }
  const dur = Math.min(480, Math.max(5, Number(draftMinutes.value) || 30));
  draftEndTime.value = formatMinutesToHHMM(Math.min(23 * 60 + 59, s + dur));
}

function syncMinutesFromStartAndEnd() {
  const s = parseTimeToMinutes(draftStartTime.value);
  const e = parseTimeToMinutes(draftEndTime.value);
  if (s != null && e != null && e > s) {
    draftMinutes.value = Math.min(480, Math.max(5, e - s));
  }
}

const checkinOpen = ref(false);
const checkinNote = ref("");
const checkinBusy = ref(false);
/** 打卡成功后沿打卡区边缘走一次光（650ms）；只在真实成功事件后挂载，结束后移除。 */
const checkinBeamKey = ref(0);
let checkinBeamTimer = 0;
function fireCheckinBeam() {
  if (motionReduced.value) return;
  window.clearTimeout(checkinBeamTimer);
  checkinBeamKey.value += 1;
  checkinBeamTimer = window.setTimeout(() => {
    checkinBeamKey.value = 0;
  }, 700);
}

/** 周汇总显式来源：绝不拿 /today 单日 summary 冒充整周 */
const weekSummary = ref<Summary | null>(null);
const weekSummarySource = ref<"live" | "cache" | "unavailable">("live");
const weekRetrying = ref(false);
const weekAvailable = computed(() => weekSummary.value !== null && weekSummarySource.value !== "unavailable");

const recentDocs = ref<LibraryDocument[]>([]);
const clockNow = ref(new Date());
const scheduleBase = ref(0);

/* 页面头：日期 H1 + 周次（同业日口径；未设周次只在顶栏出现一次，不在此重复） */
const heroTitle = computed(() => {
  const iso = todayBizDate.value;
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  if (!match) return "今日";
  return `${Number(match[2])} 月 ${Number(match[3])} 日 ${bizWeekdayLabel(iso)}`;
});
const weekChip = computed(() =>
  preferences.weekInfo.weekNumber != null ? preferences.weekInfo.label : "",
);

const todoTasks = computed(() => (data.value?.tasks || []).filter((task) => task.status === "todo"));
const doneTasks = computed(() => (data.value?.tasks || []).filter((task) => task.status === "done"));
const allDone = computed(() => todoTasks.value.length === 0 && doneTasks.value.length > 0);
const emptyDay = computed(() => !(data.value?.tasks?.length) && !(data.value?.unplanned?.length));
const totalTasks = computed(() => doneTasks.value.length + todoTasks.value.length);
const summary = computed(() => data.value?.summary || null);

const focusToday = computed(() => Math.round((summary.value?.totals?.focus_seconds || 0) / 60));
const weekMinutes = computed(() => {
  if (!weekAvailable.value || !weekSummary.value) return null;
  return Math.round((weekSummary.value.days || []).reduce((sum, day) => sum + (day.focus_seconds || 0), 0) / 60);
});
const checkinDays = computed(() => {
  if (!weekAvailable.value || !weekSummary.value) return null;
  return (weekSummary.value.days || []).filter((day) => day.checked_in).length;
});
const streak = computed(() => summary.value?.streak || 0);

const weekTargetMin = computed(() => preferences.weeklyTargetMinutes);
const weekTargetHours = computed(() => Number((weekTargetMin.value / 60).toFixed(1)));
const weekPct = computed(() => {
  if (weekMinutes.value == null) return 0;
  return Math.min(100, Math.round((weekMinutes.value / Math.max(1, weekTargetMin.value)) * 100));
});

/* 计时玻璃片：未开始时只显示偏好里的默认时长；进行中显示真实剩余时间与状态 */
const focusClockText = computed(() => {
  if (focus.isActive) return focus.remainingLabel;
  const mins = preferences.prefs.pomodoro_minutes || 25;
  return `${String(mins).padStart(2, "0")}:00`;
});
const focusClockState = computed(() => {
  if (!focus.isActive) return "尚未开始";
  return focus.session?.status === "paused" ? "已暂停" : "专注中";
});
const remainingRatio = computed(() => {
  if (!focus.isActive || !focus.session) return 0;
  const total = (focus.session.target_minutes || 0) * 60;
  if (total <= 0) return 0;
  return Math.min(1, Math.max(0, focus.remainingSeconds / total));
});

/* Golf R7 / R10：周目标条，仅同周同目标且分钟数变化时补间（200ms）。 */
const goalRatio = ref(0);
const goalTween = ref(false);
let goalKey: string | null = null;
watch(
  [weekPct, weekTargetMin, () => preferences.weekInfo.label] as const,
  ([pct, target, weekLbl]) => {
    const key = `${weekLbl}|${target}`;
    goalTween.value = goalKey !== null && key === goalKey;
    goalKey = key;
    goalRatio.value = pct / 100;
  },
  { immediate: true },
);

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

function fmtMin(total: number): string {
  const minutes = ((Math.round(total) % 1440) + 1440) % 1440;
  return `${pad(Math.floor(minutes / 60))}:${pad(minutes % 60)}`;
}

const nowMinutes = computed(() => clockNow.value.getHours() * 60 + clockNow.value.getMinutes());

interface Slot {
  task: Task;
  start: number;
  end: number;
  isDone: boolean;
  isSuggested: boolean;
  conflicts: TimelineCourseBlock[];
}

const slots = computed<Slot[]>(() => {
  const base = scheduleBase.value || nowMinutes.value;
  const courseOccupied = todayCourses.value
    .filter((c) => c.hasClockTime && c.startMinutes != null && c.endMinutes != null)
    .map((c) => ({ start: c.startMinutes!, end: c.endMinutes! }));

  const done = [...doneTasks.value].sort((a, b) =>
    String(a.completed_at).localeCompare(String(b.completed_at)),
  );
  const doneSlots: Slot[] = [];
  let cursor = Math.max(
    8 * 60,
    base - 10 - done.reduce((sum, task) => sum + task.estimated_minutes + 5, 0),
  );
  for (const task of done) {
    const explicitStart = parseTimeToMinutes(task.planned_start_time);
    const s = explicitStart ?? cursor;
    doneSlots.push({
      task,
      start: s,
      end: s + task.estimated_minutes,
      isDone: true,
      isSuggested: explicitStart == null,
      conflicts: [],
    });
    if (explicitStart == null) cursor += task.estimated_minutes + 5;
  }

  const todoSlotsList: Slot[] = [];
  const occupied = [...courseOccupied];
  const timedTodo: Task[] = [];
  const untimedTodo: Task[] = [];
  for (const t of todoTasks.value) {
    if (parseTimeToMinutes(t.planned_start_time) != null) {
      timedTodo.push(t);
      const s = parseTimeToMinutes(t.planned_start_time)!;
      occupied.push({ start: s, end: s + Math.max(5, t.estimated_minutes) });
    } else {
      untimedTodo.push(t);
    }
  }
  occupied.sort((a, b) => a.start - b.start || a.end - b.end);

  for (const task of timedTodo) {
    const s = parseTimeToMinutes(task.planned_start_time)!;
    const conflicts = preferences.prefs.conflict_alert_enabled
      ? detectTaskCourseConflicts(task, todayCourses.value)
      : [];
    todoSlotsList.push({
      task,
      start: s,
      end: s + task.estimated_minutes,
      isDone: false,
      isSuggested: false,
      conflicts,
    });
  }

  let start = Math.max(Math.ceil((base + 10) / 5) * 5, cursor + 10);
  for (const task of untimedTodo) {
    const dur = Math.max(5, task.estimated_minutes);
    let candidate = start;
    let moved = true;
    while (moved && candidate + dur <= 23 * 60 + 30) {
      moved = false;
      for (const blk of occupied) {
        if (hasHalfOpenOverlap(candidate, candidate + dur, blk.start, blk.end)) {
          candidate = blk.end + 10;
          moved = true;
          break;
        }
      }
    }
    occupied.push({ start: candidate, end: candidate + dur });
    occupied.sort((a, b) => a.start - b.start || a.end - b.end);
    todoSlotsList.push({
      task,
      start: candidate,
      end: candidate + dur,
      isDone: false,
      isSuggested: true,
      conflicts: [],
    });
    start = candidate + dur + 10;
  }

  todoSlotsList.sort((a, b) => a.start - b.start || a.task.id - b.task.id);
  return [...doneSlots, ...todoSlotsList];
});

const doneSlots = computed(() => slots.value.filter((slot) => slot.isDone));
const todoSlots = computed(() => slots.value.filter((slot) => !slot.isDone));
const nextSlot = computed(() => todoSlots.value[0] || null);

const heroSubline = computed(() => {
  if (focus.isActive) {
    const title = focus.session?.task?.title;
    return title ? `正在专注「${title}」` : "专注进行中";
  }
  if (nextSlot.value) {
    return `下一项：${nextSlot.value.task.title} · ${fmtMin(nextSlot.value.start)} · ${nextSlot.value.task.estimated_minutes} 分钟`;
  }
  if (allDone.value) {
    return `今日 ${totalTasks.value} 项计划任务已全部达成`;
  }
  return "先新建一个任务，或直接开始一次专注";
});

interface WeekChartBar {
  date: string;
  label: string;
  dayNum: number;
  minutes: number;
  checkedIn: boolean;
  isToday: boolean;
  /** 非零柱按分钟比例（分母取本周峰值，且不低于 30 分钟）；零值不画柱，落在基线 */
  heightPct: number;
}

const weekChartBars = computed<WeekChartBar[]>(() => {
  if (!weekAvailable.value || !weekSummary.value) return [];
  const rawDays = weekSummary.value.days || [];
  const range = currentWeek();
  const byDate = new Map(rawDays.map((d) => [d.date, d]));
  const ordered =
    rawDays.length >= 7
      ? rawDays.slice(0, 7)
      : Array.from({ length: 7 }, (_, i) => {
          const date = addBizDays(range.start, i);
          return byDate.get(date) ?? { date, focus_seconds: 0, tasks_done: 0, checked_in: false };
        });

  const minsList = ordered.map((d) => Math.round((d.focus_seconds || 0) / 60));
  const maxMin = Math.max(30, ...minsList);

  return ordered.map((day, i) => {
    const minutes = minsList[i];
    return {
      date: day.date,
      label: bizWeekdayLabel(day.date).slice(1),
      dayNum: Number(day.date.slice(8, 10)),
      minutes,
      checkedIn: Boolean(day.checked_in),
      isToday: day.date === todayBizDate.value,
      heightPct: minutes > 0 ? (minutes / maxMin) * 100 : 0,
    };
  });
});

const weekChartHasData = computed(() => weekChartBars.value.some((b) => b.minutes > 0));

const weekChartLabel = computed(
  () => `本周每日专注分钟，合计 ${weekMinutes.value ?? 0} 分钟；柱下方为星期与打卡日期`,
);

/* ---- 数据与周汇总缓存校验 ---- */
function currentWeek(): { start: string; end: string } {
  const today = toBizDateISO();
  const dow = bizWeekday1to7(today);
  const start = addBizDays(today, -(dow - 1));
  return { start, end: addBizDays(start, 6) };
}

function weekCacheKey(range: { start: string; end: string }): string {
  const ws = auth.workspaceId || "default";
  const gen = auth.generation || 0;
  return `summary:${ws}:g${gen}:${range.start}:${range.end}`;
}

function isValidLiveWeekSummary(raw: unknown, range: { start: string; end: string }): raw is Summary {
  if (!raw || typeof raw !== "object") return false;
  const candidate = raw as Partial<Summary>;
  if (!Array.isArray(candidate.days)) return false;
  if (candidate.start && candidate.start !== range.start) return false;
  if (candidate.end && candidate.end !== range.end) return false;
  return true;
}

function isStrictCachedWeekSummary(raw: unknown, range: { start: string; end: string }): raw is Summary {
  if (!raw || typeof raw !== "object") return false;
  const candidate = raw as Partial<Summary>;
  return (
    candidate.start === range.start &&
    candidate.end === range.end &&
    Array.isArray(candidate.days)
  );
}

async function resolveWeekSummaryOnline(
  range: { start: string; end: string },
  db: ReturnType<typeof getActiveLocalDb>,
): Promise<{ data: Summary | null; source: "live" | "cache" | "unavailable" }> {
  const cacheKey = weekCacheKey(range);
  try {
    const res = await api<Summary>(`/study/summary?start=${range.start}&end=${range.end}`);
    if (isValidLiveWeekSummary(res, range)) {
      if (db && isStrictCachedWeekSummary(res, range)) {
        void saveSnapshot(db, cacheKey, res).catch(() => {});
      }
      return { data: res, source: "live" };
    }
  } catch (err) {
    if (isSessionStaleError(err)) throw err;
  }

  // 在线周汇总失败：仅允许使用同工作区、同代次、同周有效快照，绝不回退为 /today 单日 summary
  if (db) {
    const snap = await getSnapshot<Summary>(db, cacheKey).catch(() => null);
    if (snap && isStrictCachedWeekSummary(snap.data, range)) {
      return { data: snap.data, source: "cache" };
    }
  }
  return { data: null, source: "unavailable" };
}

async function retryWeekSummary() {
  if (weekRetrying.value) return;
  weekRetrying.value = true;
  const range = currentWeek();
  const db = getActiveLocalDb();
  const capturedAuthGen = getAuthSessionGen();
  try {
    if (!isBrowserOnline()) {
      if (db) {
        const weekly = await getSummaryLocal(db, range.start, range.end);
        if (getAuthSessionGen() !== capturedAuthGen) return;
        weekSummary.value = weekly;
        weekSummarySource.value = "cache";
      }
      return;
    }
    const resolved = await resolveWeekSummaryOnline(range, db);
    if (getAuthSessionGen() !== capturedAuthGen) return;
    weekSummary.value = resolved.data;
    weekSummarySource.value = resolved.source;
  } catch (err) {
    if (!isSessionStaleError(err)) {
      weekSummary.value = null;
      weekSummarySource.value = "unavailable";
    }
  } finally {
    weekRetrying.value = false;
  }
}

async function loadTimetableIfConfigured() {
  const term = preferences.prefs.current_term?.trim() || "";
  if (!term) {
    timetable.value = null;
    timetableStatus.value = "unconfigured";
    return;
  }
  const db = getActiveLocalDb();
  const cacheKey = `timetable:${term}`;
  if (!isBrowserOnline()) {
    if (db) {
      const snap = await getSnapshot<AcademicTimetableResponse>(db, cacheKey).catch(() => null);
      if (snap?.data) {
        timetable.value = snap.data;
        timetableStatus.value = "cache";
        return;
      }
    }
    timetable.value = null;
    timetableStatus.value = "error";
    return;
  }
  try {
    const res = await fetchAcademicTimetable(term);
    timetable.value = res;
    timetableStatus.value = "loaded";
    if (db) {
      void saveSnapshot(db, cacheKey, res).catch(() => {});
    }
  } catch {
    if (db) {
      const snap = await getSnapshot<AcademicTimetableResponse>(db, cacheKey).catch(() => null);
      if (snap?.data) {
        timetable.value = snap.data;
        timetableStatus.value = "cache";
        return;
      }
    }
    timetable.value = null;
    timetableStatus.value = "error";
  }
}

async function retryTimetable() {
  if (timetableRetrying.value) return;
  timetableRetrying.value = true;
  try {
    await loadTimetableIfConfigured();
  } finally {
    timetableRetrying.value = false;
  }
}

async function load(showSkeleton = false) {
  if (showSkeleton) loading.value = true;
  error.value = "";
  const range = currentWeek();
  const db = getActiveLocalDb();
  const capturedUid = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  const capturedAuthGen = getAuthSessionGen();
  const isSameSession = () =>
    getAuthSessionGen() === capturedAuthGen &&
    (db != null
      ? getActiveLocalDb() === db &&
        getActiveOfflineUserId() === capturedUid &&
        getRuntimeAuthEpoch() === capturedEpoch
      : getActiveLocalDb() == null);
  if (!isBrowserOnline()) {
    if (db) {
      try {
        const [today, weekly] = await Promise.all([
          getTodayLocal(db),
          getSummaryLocal(db, range.start, range.end),
        ]);
        if (!isSameSession()) return;
        data.value = today;
        weekSummary.value = weekly;
        weekSummarySource.value = "cache";
        if (today.focus) focus.apply(today.focus);
        scheduleBase.value = new Date().getHours() * 60 + new Date().getMinutes();
      } catch {
        if (!isSameSession()) return;
        error.value = "读取本地学习数据失败";
      }
    }
    loading.value = false;
    return;
  }
  try {
    const [today, weeklyResolved] = await Promise.all([
      api<TodayResponse>("/today"),
      resolveWeekSummaryOnline(range, db),
    ]);
    if (!isSameSession()) return;
    data.value = today;
    weekSummary.value = weeklyResolved.data;
    weekSummarySource.value = weeklyResolved.source;
    if (today.focus) focus.apply(today.focus);
    scheduleBase.value = new Date().getHours() * 60 + new Date().getMinutes();
    if (db && capturedUid != null) {
      void cacheTodayFromRest(db, today, capturedUid, capturedEpoch).catch(() => {});
    }
  } catch (err) {
    if (isSessionStaleError(err) || !isSameSession()) {
      return;
    }
    if (isNetworkError(err) && db) {
      const [today, weekly] = await Promise.all([
        getTodayLocal(db),
        getSummaryLocal(db, range.start, range.end),
      ]);
      if (!isSameSession()) return;
      data.value = today;
      weekSummary.value = weekly;
      weekSummarySource.value = "cache";
      if (today.focus) focus.apply(today.focus);
      scheduleBase.value = new Date().getHours() * 60 + new Date().getMinutes();
    } else {
      error.value = (err as ApiError).message;
    }
  } finally {
    loading.value = false;
  }
}

async function loadRecent() {
  const db = getActiveLocalDb();
  if (!isBrowserOnline()) {
    if (db) {
      const docs = await db.cached_documents.toArray();
      recentDocs.value = docs
        .map((d) => d.meta)
        .filter((m): m is LibraryDocument => Boolean(m))
        .slice(0, 4);
    } else {
      recentDocs.value = [];
    }
    return;
  }
  const capturedUid = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  try {
    const [campusRes, personalRes] = await Promise.all([
      api<{ items?: LibraryDocument[] }>("/library?scope=campus").catch(() => ({ items: [] })),
      api<{ items?: LibraryDocument[] }>("/library?scope=personal").catch(() => ({ items: [] })),
    ]);
    if (
      db != null &&
      (getActiveLocalDb() !== db ||
        getActiveOfflineUserId() !== capturedUid ||
        getRuntimeAuthEpoch() !== capturedEpoch)
    ) {
      return;
    }
    const campusItems = Array.isArray(campusRes?.items) ? campusRes.items : [];
    const personalItems = Array.isArray(personalRes?.items) ? personalRes.items : [];
    const merged = [...personalItems, ...campusItems].sort((a, b) =>
      String(b.latest_version?.created_at || b.created_at).localeCompare(
        String(a.latest_version?.created_at || a.created_at),
      ),
    );
    recentDocs.value = merged.slice(0, 4);
    if (db && capturedUid != null && campusItems.length) {
      void cacheDocumentCatalog(db, campusItems, capturedUid, capturedEpoch).catch(() => {});
    }
  } catch (err) {
    if (isNetworkError(err) && db) {
      const docs = await db.cached_documents.toArray();
      recentDocs.value = docs
        .map((d) => d.meta)
        .filter((m): m is LibraryDocument => Boolean(m))
        .slice(0, 4);
    } else {
      recentDocs.value = [];
    }
  }
}

async function finishToggleUi(task: Task, willDone: boolean) {
  if (willDone) pendingDone.value.add(task.id);
  else pendingDone.value.delete(task.id);
  await load(false);
  pendingDone.value.delete(task.id);
  busyId.value = null;
  await nextTick();
  const el = document.querySelector<HTMLElement>(`[data-task-id="${task.id}"]`);
  if (el) {
    el.focus({ preventScroll: true });
  } else {
    const label = document.querySelector<HTMLElement>("[data-done-label]");
    if (label) {
      label.tabIndex = -1;
      label.focus({ preventScroll: true });
    }
  }
  announce.value = willDone
    ? `已把「${task.title}」标记完成，已移入已完成区`
    : `已撤销「${task.title}」的完成状态`;
}

async function toggle(task: Task) {
  if (busyId.value === task.id) return;
  busyId.value = task.id;
  const willDone = task.status !== "done";
  const db = getActiveLocalDb();
  const taskKey = (task as TaskViewModel).client_uuid ?? task.id;
  if (!isBrowserOnline() && db) {
    try {
      await toggleTaskLocal(db, taskKey);
      triggerPushDebounced();
      await finishToggleUi(task, willDone);
    } catch {
      pendingDone.value.delete(task.id);
      ElMessage.error("本地更新任务状态失败");
    } finally {
      busyId.value = null;
    }
    return;
  }
  try {
    await api(`/tasks/${task.id}/${task.status === "done" ? "reopen" : "complete"}`, {
      method: "POST",
      body: { expected_version: task.version },
    });
    await finishToggleUi(task, willDone);
  } catch (err) {
    if (isNetworkError(err) && db) {
      await toggleTaskLocal(db, taskKey);
      triggerPushDebounced();
      await finishToggleUi(task, willDone);
      return;
    }
    pendingDone.value.delete(task.id);
    const apiError = err as ApiError;
    ElMessage.error(apiError.code === "VERSION_CONFLICT" ? "已被修改，已刷新" : apiError.message);
    await load(false);
  } finally {
    busyId.value = null;
  }
}

function openCreateDialog(kind: "task" | "deadline" = "task") {
  draftKind.value = kind;
  dialogOpen.value = true;
}

async function createTask() {
  if (!draftTitle.value.trim()) {
    ElMessage.warning("请填写任务名称");
    return;
  }
  const safeMinutes = Math.min(480, Math.max(5, Math.round(Number(draftMinutes.value) || 30)));
  const dueAtIso =
    draftKind.value === "deadline" ? bizDateTimeToUtcIso(draftDate.value, draftDueTime.value || "23:59") : null;
  const plannedTime = draftKind.value === "task" && draftStartTime.value ? draftStartTime.value : null;

  creating.value = true;
  const db = getActiveLocalDb();
  const resetDraft = () => {
    dialogOpen.value = false;
    draftTitle.value = "";
    draftKind.value = "task";
    draftStartTime.value = "";
    draftEndTime.value = "";
    draftDueTime.value = "23:59";
    draftPlanId.value = null;
  };
  if (!isBrowserOnline() && db) {
    try {
      await createTaskLocal(db, {
        title: draftTitle.value,
        scheduled_date: draftDate.value,
        planned_start_time: plannedTime,
        estimated_minutes: safeMinutes,
        kind: draftKind.value,
        due_at: dueAtIso,
        plan_id: draftPlanId.value,
      });
      triggerPushDebounced();
      resetDraft();
      ElMessage.success(draftKind.value === "deadline" ? "DDL 已保存（离线）" : "任务已加入当天安排（离线）");
      await load(false);
    } catch {
      ElMessage.error("本地创建任务失败");
    } finally {
      creating.value = false;
    }
    return;
  }
  try {
    await api("/tasks", {
      method: "POST",
      body: {
        title: draftTitle.value,
        scheduled_date: draftDate.value,
        planned_start_time: plannedTime,
        estimated_minutes: safeMinutes,
        kind: draftKind.value,
        ...(dueAtIso ? { due_at: dueAtIso } : {}),
        ...(draftPlanId.value != null ? { plan_id: draftPlanId.value } : {}),
      },
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    resetDraft();
    ElMessage.success(draftKind.value === "deadline" ? "DDL 已创建" : "任务已加入当天安排");
    await load(false);
  } catch (err) {
    if (isNetworkError(err) && db) {
      await createTaskLocal(db, {
        title: draftTitle.value,
        scheduled_date: draftDate.value,
        planned_start_time: plannedTime,
        estimated_minutes: safeMinutes,
        kind: draftKind.value,
        due_at: dueAtIso,
        plan_id: draftPlanId.value,
      });
      triggerPushDebounced();
      resetDraft();
      ElMessage.success("任务已加入当天安排（离线）");
      await load(false);
    } else {
      ElMessage.error((err as ApiError).message);
    }
  } finally {
    creating.value = false;
  }
}

async function submitCheckin() {
  checkinBusy.value = true;
  const db = getActiveLocalDb();
  if (!isBrowserOnline() && db) {
    try {
      await checkinTodayLocal(db, { note: checkinNote.value });
      triggerPushDebounced();
      ElMessage.success("已记录今天的打卡（离线）");
      checkinOpen.value = false;
      checkinNote.value = "";
      await load(false);
      fireCheckinBeam();
    } catch {
      ElMessage.error("本地打卡失败");
    } finally {
      checkinBusy.value = false;
    }
    return;
  }
  try {
    await api("/checkins", {
      method: "POST",
      body: { note: checkinNote.value },
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    ElMessage.success("已记录今天的打卡");
    checkinOpen.value = false;
    checkinNote.value = "";
    await load(false);
    fireCheckinBeam();
  } catch (err) {
    if (isNetworkError(err) && db) {
      await checkinTodayLocal(db, { note: checkinNote.value });
      triggerPushDebounced();
      ElMessage.success("已记录今天的打卡（离线）");
      checkinOpen.value = false;
      checkinNote.value = "";
      await load(false);
      fireCheckinBeam();
    } else {
      ElMessage.error((err as ApiError).message);
    }
  } finally {
    checkinBusy.value = false;
  }
}

function startTask(task: Task) {
  router.push({ path: "/focus", query: { task: String(task.id) } });
}

function openTask(task: Task) {
  const ext = task as TaskViewModel;
  if (task.plan_id != null && task.plan_id < 0 && ext.plan_client_uuid) {
    router.push(`/plans/local:${ext.plan_client_uuid}`);
    return;
  }
  if (task.plan_id) router.push(`/plans/${task.plan_id}`);
}

const showOnboarding = computed(
  () =>
    !auth.isDemo &&
    !onboardingDismissed.value &&
    emptyDay.value &&
    todayCourses.value.length === 0 &&
    recentDocs.value.length === 0,
);

const nextTodayCourse = computed<TimelineCourseBlock | null>(() => {
  if (!todayCourses.value.length) return null;
  const upcoming = todayCourses.value.find((c) => c.endMinutes == null || c.endMinutes > nowMinutes.value);
  return upcoming ?? todayCourses.value[0];
});

const latestRecentDoc = computed<LibraryDocument | null>(() => recentDocs.value[0] ?? null);

function onOnboardingClosed() {
  onboardingDismissed.value = true;
  void load(false);
  void loadRecent();
}

/* ---- NumberTicker（Golf §7.1 P2）：分钟数只在真实值变化后做一次 200ms 插值 ----
   首屏、日期切换、缓存恢复、未知数值都直接显示真值；读屏读的是 DOM 里的真实值。 */
const focusTicker = ref(0);
let tickerRaf = 0;
let tickerFrom = 0;
let tickerTo = 0;
let tickerStart = 0;
let tickerPrimed = false;
let tickerKey = "";

function stopTicker() {
  if (tickerRaf) {
    window.cancelAnimationFrame(tickerRaf);
    tickerRaf = 0;
  }
}

function runTicker(now: number) {
  const t = Math.min(1, (now - tickerStart) / 200);
  focusTicker.value = tickerFrom + (tickerTo - tickerFrom) * t;
  if (t < 1) {
    tickerRaf = window.requestAnimationFrame(runTicker);
    return;
  }
  tickerRaf = 0;
  focusTicker.value = tickerTo;
}

watch(
  focusToday,
  (next) => {
    /* 首屏、日期切换、工作区切换、缓存恢复都直接显示真值；只有同一上下文里真值再次变化才插值 */
    const key = `${auth.workspaceId || "default"}|${data.value?.date ?? ""}`;
    if (data.value == null || key !== tickerKey) {
      tickerKey = key;
      tickerPrimed = false;
      stopTicker();
    }
    if (!tickerPrimed) {
      tickerPrimed = true;
      tickerTo = next;
      focusTicker.value = next;
      return;
    }
    if (next === tickerTo) return;
    const from = focusTicker.value;
    tickerTo = next;
    stopTicker();
    if (motionReduced.value || typeof window === "undefined" || typeof window.requestAnimationFrame !== "function") {
      focusTicker.value = next;
      return;
    }
    tickerFrom = from;
    tickerStart = window.performance.now();
    focusTicker.value = from;
    tickerRaf = window.requestAnimationFrame(runTicker);
  },
  { immediate: true },
);
watch(motionReduced, (reduced) => {
  if (!reduced) return;
  stopTicker();
  focusTicker.value = tickerTo;
});

/* ---- CardSpotlight（Golf §7.1）：只在主卡计时件附近跟随指针，透明度上限 .22 ---- */
const heroRef = ref<HTMLElement | null>(null);
const spotlightRef = ref<HTMLElement | null>(null);
const spotlightOn = ref(false);
const spotlightAt = ref<{ x: number; y: number } | null>(null);
let spotlightRaf = 0;
let heroRect: DOMRect | null = null;
let timerRect: DOMRect | null = null;
function placeSpotlight() {
  spotlightRaf = 0;
  const el = spotlightRef.value;
  const at = spotlightAt.value;
  if (!el || !at || !heroRect) return;
  el.style.transform = `translate3d(${Math.round(at.x - 72)}px, ${Math.round(at.y - 72)}px, 0)`;
}

function scheduleSpotlight() {
  if (spotlightRaf) return;
  spotlightRaf = window.requestAnimationFrame(placeSpotlight);
}

function measureRects() {
  heroRect = heroRef.value?.getBoundingClientRect() ?? null;
  timerRect = heroRef.value?.querySelector<HTMLElement>(".r10-timer")?.getBoundingClientRect() ?? null;
}

/* 尺寸或滚动变化后下次指针事件重新取边界 */
function invalidateRects() {
  heroRect = null;
  timerRect = null;
}

/* 光斑离计时片越近越亮：计时片外扩 72px 处为 0，贴近时到 .22 */
function spotlightStrength(clientX: number, clientY: number): number {
  if (!heroRect || !timerRect) return 0;
  const dx = Math.max(timerRect.left - clientX, 0, clientX - timerRect.right);
  const dy = Math.max(timerRect.top - clientY, 0, clientY - timerRect.bottom);
  const dist = Math.hypot(dx, dy);
  return Math.max(0, 1 - dist / 72);
}

function onHeroPointerMove(event: PointerEvent) {
  if (event.pointerType !== "mouse" && event.pointerType !== "pen") return;
  if (motionReduced.value) return;
  if (!heroRect) measureRects();
  if (!heroRect) return;
  const strength = spotlightStrength(event.clientX, event.clientY);
  spotlightOn.value = strength > 0;
  if (strength <= 0) return;
  spotlightAt.value = { x: event.clientX - heroRect.left, y: event.clientY - heroRect.top };
  scheduleSpotlight();
}

function onHeroPointerLeave() {
  spotlightOn.value = false;
}

/* 键盘聚焦主操作时在固定位置亮起，焦点环另画 */
function onHeroFocusIn(event: FocusEvent) {
  if (motionReduced.value) return;
  const target = event.target as HTMLElement | null;
  if (!target?.closest?.(".hero-actions")) return;
  measureRects();
  if (!heroRect || !timerRect) return;
  spotlightAt.value = {
    x: timerRect.left - heroRect.left + timerRect.width / 2,
    y: timerRect.top - heroRect.top + timerRect.height / 2,
  };
  spotlightOn.value = true;
  scheduleSpotlight();
}

function onHeroFocusOut(event: FocusEvent) {
  const next = event.relatedTarget as Node | null;
  if (next && heroRef.value?.contains(next)) return;
  spotlightOn.value = false;
}

/* ---- Aurora：常驻可聚焦的暂停入口 + 页面隐藏时冻结；用户暂停优先 ---- */
const AURORA_KEY = "campus.today.aurora";
const auroraPaused = ref(false);
const pageHidden = ref(false);
const heroOffscreen = ref(false);
const auroraState = computed(() =>
  auroraPaused.value || pageHidden.value || heroOffscreen.value ? "paused" : "running",
);

watch(
  () => auth.workspaceId,
  (ws) => {
    if (typeof localStorage === "undefined") return;
    auroraPaused.value = localStorage.getItem(`${AURORA_KEY}.${ws || "default"}`) === "paused";
  },
  { immediate: true },
);

function toggleAurora() {
  auroraPaused.value = !auroraPaused.value;
  if (typeof localStorage === "undefined") return;
  const key = `${AURORA_KEY}.${auth.workspaceId || "default"}`;
  if (auroraPaused.value) localStorage.setItem(key, "paused");
  else localStorage.removeItem(key);
}

let clockTimer = 0;
let heroIntersection: IntersectionObserver | null = null;
let heroResize: ResizeObserver | null = null;
let timerResize: ResizeObserver | null = null;
let heroStopWatch: (() => void) | null = null;

function onVisibilityChange() {
  pageHidden.value = document.visibilityState === "hidden";
}

/* 主卡与计时片出现后才取边界、挂观察器；卸载时一并释放 */
function watchHero() {
  heroStopWatch?.();
  heroStopWatch = null;
  const hero = heroRef.value;
  if (!hero) return;
  measureRects();
  window.addEventListener("scroll", invalidateRects, { passive: true });
  if (typeof ResizeObserver !== "undefined") {
    heroResize = new ResizeObserver(invalidateRects);
    heroResize.observe(hero);
    const timer = hero.querySelector<HTMLElement>(".r10-timer");
    if (timer) {
      timerResize = new ResizeObserver(invalidateRects);
      timerResize.observe(timer);
    }
  }
  if (typeof IntersectionObserver !== "undefined") {
    heroIntersection = new IntersectionObserver((entries) => {
      heroOffscreen.value = !entries.some((entry) => entry.isIntersecting);
    });
    heroIntersection.observe(hero);
  }
}

onBeforeUnmount(() => {
  window.clearInterval(clockTimer);
  window.clearTimeout(checkinBeamTimer);
  stopTicker();
  if (spotlightRaf) window.cancelAnimationFrame(spotlightRaf);
  spotlightRaf = 0;
  heroStopWatch?.();
  heroStopWatch = null;
  heroResize?.disconnect();
  timerResize?.disconnect();
  heroIntersection?.disconnect();
  window.removeEventListener("scroll", invalidateRects);
  document.removeEventListener("visibilitychange", onVisibilityChange);
});

onMounted(() => {
  void load(true);
  void loadRecent();
  void loadTimetableIfConfigured();
  clockTimer = window.setInterval(() => (clockNow.value = new Date()), 1000);
  onVisibilityChange();
  document.addEventListener("visibilitychange", onVisibilityChange);
});

watch(
  heroRef,
  (hero) => {
    heroStopWatch?.();
    heroStopWatch = null;
    if (!hero) return;
    watchHero();
    heroStopWatch = () => {
      heroResize?.disconnect();
      timerResize?.disconnect();
      heroIntersection?.disconnect();
      heroResize = null;
      timerResize = null;
      heroIntersection = null;
      window.removeEventListener("scroll", invalidateRects);
    };
  },
  { immediate: true },
);
</script>

<template>
  <div class="page today">
    <!-- 页面头：一行放日期 H1 和周次，二级导航在同行右端；主动作在主卡 -->
    <PageHeader :title="heroTitle">
      <template #title-extra>
        <RouterLink v-if="weekChip" class="week-chip" to="/settings/term">{{ weekChip }}</RouterLink>
      </template>
      <template #actions>
        <WorkspaceSubnav />
      </template>
    </PageHeader>

    <p v-if="error" class="error-banner">
      {{ error }} <button class="text-link" type="button" @click="load(true)">重试</button>
    </p>

    <p class="sr-only" role="status" aria-live="polite">{{ announce }}</p>

    <Transition name="m-fade" mode="out-in">
      <div v-if="loading" key="skeleton" class="today-stack">
        <div class="today-overview">
          <div class="today-col">
            <div class="skeleton" style="height: 264px; border-radius: var(--r-xl)" />
            <div class="skeleton" style="height: 220px; border-radius: var(--r-lg)" />
          </div>
          <div class="today-col">
            <div class="skeleton" style="height: 264px; border-radius: var(--r-xl)" />
            <div class="skeleton" style="height: 150px; border-radius: var(--r-lg)" />
          </div>
        </div>
      </div>

      <div v-else-if="data" key="content" class="today-stack">
        <!-- 默认空库首启引导（可跳过） -->
        <OnboardingWizard
          v-if="showOnboarding"
          embedded
          @done="onOnboardingClosed"
          @skip="onOnboardingClosed"
        />

        <!-- 两列概览：左（主卡 + 今日安排）、右（周趋势与打卡玻璃面板 + 近 7 天截止 + 下节课/最近阅读/建库）。
             六个真实指标单元各自只渲染一次，分散在对应功能块内。 -->
        <section class="today-overview" aria-label="今日概览" data-testid="today-kpi-grid">
          <div class="today-col today-col--main">
            <!-- 亮 lime 主卡：左侧分钟数、下一项或空态、主操作；右侧计时玻璃片 + 刻度环 -->
            <div
              ref="heroRef"
              class="feature-tile today-hero-tile r10-bright"
              data-testid="today-hero-tile"
              :style="{ '--aurora-state': auroraState }"
              @pointermove="onHeroPointerMove"
              @pointerleave="onHeroPointerLeave"
              @focusin="onHeroFocusIn"
              @focusout="onHeroFocusOut"
            >
              <span class="r10-aurora" aria-hidden="true" />
              <span
                ref="spotlightRef"
                class="r10-spotlight"
                :class="{ 'is-on': spotlightOn }"
                aria-hidden="true"
              />

              <div class="hero-main">
                <div class="hero-metric-row kpi-cell hero-kpi">
                  <span
                    class="hero-metric__val"
                    data-testid="hero-focus-minutes"
                  >{{ Math.round(focusTicker) }}</span>
                  <span class="hero-metric__unit">分钟 · 今日实测专注</span>
                </div>
                <p class="hero-subline">{{ heroSubline }}</p>

                <div class="hero-actions">
                  <template v-if="focus.isActive">
                    <RouterLink class="btn btn-hero-solid" to="/focus" data-testid="hero-resume-focus">
                      <Play :size="13" /> 回到当前专注
                    </RouterLink>
                    <button class="btn btn-hero-ghost" type="button" @click="openCreateDialog('task')">
                      <Plus :size="13" /> 新建任务
                    </button>
                  </template>
                  <template v-else-if="nextSlot">
                    <button class="btn btn-hero-solid" type="button" @click="startTask(nextSlot.task)">
                      <Play :size="13" /> 开始专注
                    </button>
                    <button class="btn btn-hero-ghost" type="button" @click="openCreateDialog('task')">
                      <Plus :size="13" /> 新建任务
                    </button>
                  </template>
                  <template v-else>
                    <button class="btn btn-hero-solid" type="button" @click="openCreateDialog('task')">
                      <Plus :size="13" /> 新建任务
                    </button>
                    <RouterLink class="btn btn-hero-ghost" to="/focus">
                      <Timer :size="13" /> 进入专注
                    </RouterLink>
                  </template>
                </div>

                <!-- 本周目标（原 rail-focus-card）：进度与分钟数只在主卡出现一次 -->
                <div class="hero-goal kpi-cell" data-testid="rail-focus-card">
                  <div class="hero-goal-meta">
                    <span>
                      本周专注目标 <strong class="mono">{{ weekMinutes ?? "—" }} / {{ weekTargetMin }}</strong> 分钟
                      <template v-if="weekAvailable">（{{ weekPct }}%）</template>
                      <template v-else>
                        · <span class="hero-source-note">周统计暂不可用</span>
                        <button
                          class="hero-inline-retry"
                          type="button"
                          :disabled="weekRetrying"
                          @click="retryWeekSummary"
                        >
                          {{ weekRetrying ? "重试中…" : "重试" }}
                        </button>
                      </template>
                      <span v-if="weekSummarySource === 'cache'" class="hero-source-note">· 本地缓存</span>
                    </span>
                    <RouterLink class="hero-goal-link" to="/settings/study">
                      目标 {{ weekTargetHours }} 小时 <ArrowRight :size="12" />
                    </RouterLink>
                  </div>
                  <div class="hero-bar">
                    <span
                      class="hero-bar__fill"
                      :class="{ 'is-tween': goalTween }"
                      :style="{ transform: `scaleX(${goalRatio})` }"
                    />
                  </div>
                </div>
              </div>

              <div class="hero-side">
                <div class="r10-timer">
                  <span class="r10-ring r10-ring--back" aria-hidden="true" />
                  <div class="r10-glass r10-timer__piece">
                    <span class="r10-grain" aria-hidden="true" />
                    <div class="r10-content r10-readable r10-timer__body">
                      <span class="r10-timer__label">
                        {{ focus.isActive ? "剩余时间" : "默认时长" }}
                      </span>
                      <span class="r10-timer__clock">{{ focusClockText }}</span>
                      <span class="r10-timer__state">{{ focusClockState }}</span>
                      <span v-if="focus.isActive" class="r10-timer__progress" aria-hidden="true">
                        <span :style="{ transform: `scaleX(${remainingRatio})` }" />
                      </span>
                    </div>
                  </div>
                  <span class="r10-ring r10-ring--front" aria-hidden="true" />
                </div>
                <button
                  class="hero-aurora-toggle"
                  type="button"
                  :aria-pressed="auroraPaused"
                  data-testid="aurora-toggle"
                  @click="toggleAurora"
                >
                  <Play v-if="auroraPaused" :size="11" />
                  <Pause v-else :size="11" />
                  {{ auroraPaused ? "恢复背景动效" : "暂停背景动效" }}
                </button>
              </div>
            </div>

            <!-- 今日安排：任务完成数与课程数放入标题行 -->
            <section class="card today-panel today-schedule">
              <header class="panel-head">
                <h2 class="section-title">
                  今日安排
                  <span class="section-title__meta">
                    <span class="kpi-cell kpi-cell--inline">
                      任务 <strong class="mono" :class="{ 'kpi-ok': allDone }">{{ doneTasks.length }}/{{ totalTasks }}</strong>
                    </span>
                    <span class="kpi-cell kpi-cell--inline" data-testid="today-courses-kpi">
                      课程
                      <strong class="mono">{{ timetableStatus === "error" ? "—" : todayCourses.length }}</strong>
                      <template v-if="timetableStatus === 'error'">
                        <span class="kpi-warn">课表加载失败</span>
                        <button
                          class="text-link kpi-inline-retry"
                          type="button"
                          :disabled="timetableRetrying"
                          data-testid="timetable-retry-btn"
                          @click="retryTimetable"
                        >
                          {{ timetableRetrying ? "重试中" : "重试" }}
                        </button>
                      </template>
                      <span v-else-if="timetableStatus === 'unconfigured'" class="kpi-note">未配置学期课表</span>
                    </span>
                  </span>
                </h2>
                <div class="row">
                  <button class="text-link" type="button" @click="openCreateDialog('task')">
                    <Plus :size="12" /> 新建任务
                  </button>
                  <RouterLink class="text-link" to="/schedule">
                    本周安排 <ArrowRight :size="12" />
                  </RouterLink>
                </div>
              </header>

              <p v-if="timetableStatus === 'error'" class="inline-notice" data-testid="timetable-error-notice">
                <span>课表数据加载失败，当前仅展示今日任务。</span>
                <button class="text-link" type="button" :disabled="timetableRetrying" @click="retryTimetable">
                  {{ timetableRetrying ? "重试中…" : "重新加载课表" }}
                </button>
              </p>

              <div v-if="emptyDay && !todayCourses.length" class="panel-empty">
                <p class="panel-empty__title">今天还没有安排任务</p>
                <p class="caption">新建一个任务，或先建立一条学习计划。</p>
                <div class="row">
                  <RouterLink class="btn btn-secondary btn-sm" to="/plans">建立学习计划</RouterLink>
                  <RouterLink class="text-link" to="/timetable">查看课表 <ArrowRight :size="12" /></RouterLink>
                </div>
              </div>

              <div v-else class="task-list">
                <!-- 今日课程（只读） -->
                <div v-if="todayCourses.length" class="task-group" data-testid="today-courses-block">
                  <div
                    v-for="course in todayCourses"
                    :key="course.key"
                    class="task-row task-row--course"
                    data-testid="today-course-row"
                  >
                    <span class="task-row__time mono">{{ course.startTime || course.sectionLabel }}</span>
                    <div class="task-row__main">
                      <span class="task-row__title">{{ course.course_name }}</span>
                      <span class="task-row__sub">
                        <template v-if="course.startTime && course.endTime">{{ course.startTime }}–{{ course.endTime }}</template>
                        <template v-else>{{ course.sectionLabel }}</template>
                        <template v-if="course.location"> · {{ course.location }}</template>
                      </span>
                    </div>
                    <div class="task-row__side">
                      <span class="tag tag-info">只读课表</span>
                    </div>
                  </div>
                </div>

                <!-- 待办任务 -->
                <div v-if="todoSlots.length" class="task-group">
                  <div
                    v-for="slot in todoSlots"
                    :key="slot.task.id"
                    class="task-row"
                    :class="{ 'is-next': nextSlot?.task.id === slot.task.id }"
                  >
                    <span class="task-row__time mono">{{ fmtMin(slot.start) }}</span>
                    <div class="task-row__main">
                      <span class="task-row__title">{{ slot.task.title }}</span>
                      <span class="task-row__sub">
                        {{ slot.task.plan_title || "临时任务" }} · {{ slot.task.estimated_minutes }} 分钟
                        <template v-if="slot.isSuggested"> · 建议时段</template>
                        <template v-if="slot.task.is_overdue"> · 已逾期</template>
                        <span v-if="slot.conflicts.length" class="conflict-pill" data-testid="task-conflict-pill">
                          与「{{ slot.conflicts[0].course_name }}」时间重叠
                        </span>
                      </span>
                    </div>
                    <div class="task-row__side">
                      <button
                        class="task-toggle"
                        :class="{
                          'is-done': isChecked(slot.task),
                          'is-next': !isChecked(slot.task) && nextSlot?.task.id === slot.task.id,
                        }"
                        type="button"
                        :data-task-id="slot.task.id"
                        :aria-label="`${isChecked(slot.task) ? '撤销' : '完成'} ${slot.task.title}`"
                        :aria-pressed="isChecked(slot.task)"
                        :aria-disabled="busyId === slot.task.id ? 'true' : undefined"
                        :title="isChecked(slot.task) ? '撤销完成' : '标记完成'"
                        @click="toggle(slot.task)"
                      >
                        <span v-if="isChecked(slot.task)" class="task-toggle__check"><Check :size="9" /></span>
                        {{
                          isChecked(slot.task)
                            ? "已完成"
                            : nextSlot?.task.id === slot.task.id
                              ? "下一项"
                              : "待完成"
                        }}
                      </button>
                      <div class="task-row__act">
                        <button
                          v-if="nextSlot?.task.id === slot.task.id"
                          class="btn btn-secondary btn-xs"
                          type="button"
                          :aria-label="`开始 ${slot.task.title}`"
                          @click="startTask(slot.task)"
                        >
                          <Play :size="10" /> 专注
                        </button>
                        <button
                          v-else-if="slot.task.plan_id"
                          class="icon-btn"
                          type="button"
                          :aria-label="`查看 ${slot.task.title} 所属计划`"
                          @click="openTask(slot.task)"
                        >
                          <ArrowRight :size="13" />
                        </button>
                      </div>
                    </div>
                  </div>
                </div>

                <!-- 已完成任务 -->
                <div v-if="doneSlots.length" class="task-group task-group--done">
                  <div class="task-group__label" data-done-label>已完成 · {{ doneSlots.length }}</div>
                  <div v-for="slot in doneSlots" :key="slot.task.id" class="task-row is-done">
                    <span class="task-row__time mono">{{ fmtMin(slot.start) }}</span>
                    <div class="task-row__main">
                      <span class="task-row__title">{{ slot.task.title }}</span>
                      <span class="task-row__sub">
                        {{ slot.task.plan_title || "临时任务" }} · {{ slot.task.estimated_minutes }} 分钟
                      </span>
                    </div>
                    <div class="task-row__side">
                      <button
                        class="task-toggle is-done"
                        type="button"
                        :data-task-id="slot.task.id"
                        :aria-label="`${isChecked(slot.task) ? '撤销' : '完成'} ${slot.task.title}`"
                        :aria-pressed="isChecked(slot.task)"
                        :aria-disabled="busyId === slot.task.id ? 'true' : undefined"
                        :title="isChecked(slot.task) ? '撤销完成' : '标记完成'"
                        @click="toggle(slot.task)"
                      >
                        <span v-if="isChecked(slot.task)" class="task-toggle__check"><Check :size="9" /></span>
                        {{ isChecked(slot.task) ? "已完成" : "待完成" }}
                      </button>
                      <div class="task-row__act">
                        <button
                          v-if="slot.task.plan_id"
                          class="icon-btn"
                          type="button"
                          :aria-label="`查看 ${slot.task.title} 所属计划`"
                          @click="openTask(slot.task)"
                        >
                          <ArrowRight :size="13" />
                        </button>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </section>
          </div>

          <div class="today-col today-col--side">
            <!-- 周趋势与打卡合并一面玻璃：先趋势与记录入口，再七日图、连续天数与打卡 -->
            <div class="r10-scene today-chart-scene">
              <span class="r10-light" aria-hidden="true" />
              <section
                class="card today-panel today-chart-card r10-glass"
                aria-label="本周专注趋势与打卡"
                data-testid="today-week-chart-card"
              >
                <span class="r10-grain" aria-hidden="true" />
                <div class="r10-content today-chart-content">
                  <header class="panel-head">
                    <h2 class="section-title">本周专注趋势</h2>
                    <div class="row">
                      <button
                        v-if="weekSummarySource !== 'live'"
                        class="text-link"
                        type="button"
                        :disabled="weekRetrying"
                        data-testid="week-summary-retry-btn"
                        @click="retryWeekSummary"
                      >
                        <RefreshCw :size="12" /> {{ weekRetrying ? "重试中…" : "重试" }}
                      </button>
                      <RouterLink class="text-link" to="/insights">
                        记录 <ArrowRight :size="12" />
                      </RouterLink>
                    </div>
                  </header>

                  <div v-if="weekSummarySource !== 'live'" class="week-source">
                    <span
                      class="tag"
                      :class="weekSummarySource === 'cache' ? 'tag-info' : 'tag-warning'"
                      data-testid="week-summary-source-badge"
                    >
                      {{ weekSummarySource === "cache" ? "本地缓存" : "暂不可用" }}
                    </span>
                  </div>

                  <!-- 七日图：七条列轴，柱与下方打卡日期对齐，只排一行星期 -->
                  <div
                    v-if="weekAvailable"
                    class="week-chart"
                    :class="{ 'is-empty': !weekChartHasData }"
                    data-testid="today-week-chart"
                  >
                    <div class="week-chart__plot" role="img" :aria-label="weekChartLabel">
                      <div v-for="bar in weekChartBars" :key="bar.date" class="week-col">
                        <span v-if="bar.minutes > 0" class="week-col__val mono">{{ bar.minutes }}</span>
                        <span class="week-col__track">
                          <span
                            v-if="bar.minutes > 0"
                            class="week-col__bar"
                            :class="{ 'is-today': bar.isToday }"
                            :style="{ height: `${bar.heightPct}%` }"
                          />
                        </span>
                      </div>
                    </div>
                    <div class="week-axis" aria-hidden="true">
                      <span
                        v-for="bar in weekChartBars"
                        :key="bar.date"
                        class="week-axis__day"
                        :class="{ 'is-today': bar.isToday }"
                      >{{ bar.label }}</span>
                    </div>
                    <div class="week-dates">
                      <span
                        v-for="bar in weekChartBars"
                        :key="bar.date"
                        class="week-dates__cell"
                        :class="{ 'is-done': bar.checkedIn, 'is-today': bar.isToday }"
                      >{{ bar.dayNum }}</span>
                    </div>
                    <ul class="sr-only">
                      <li v-for="bar in weekChartBars" :key="`sr-${bar.date}`">
                        {{ bar.label }} {{ bar.dayNum }} 日：{{ bar.minutes }} 分钟，{{ bar.checkedIn ? "已打卡" : "未打卡" }}
                      </li>
                    </ul>
                    <p v-if="!weekChartHasData" class="fine-print">本周暂无专注记录，开始一次番茄即可点亮趋势图。</p>
                  </div>

                  <div v-else class="week-unavailable" data-testid="week-summary-unavailable">
                    <p class="week-unavailable__title">本周专注汇总暂不可用</p>
                    <p class="fine-print">未混用单日数据；恢复连接后点击重试即可刷新本周趋势。</p>
                  </div>

                  <!-- 连续天数与打卡 -->
                  <div class="checkin-compact kpi-cell">
                    <div class="panel-head">
                      <span class="fine-print">
                        连续打卡 <strong class="mono">{{ streak }}</strong> 天
                        （本周 <span class="mono">{{ checkinDays ?? "—" }}/7</span>）
                      </span>
                      <span class="checkin-cta">
                        <span v-if="checkinBeamKey" :key="checkinBeamKey" class="r10-beam" aria-hidden="true">
                          <span class="r10-beam__spin" />
                        </span>
                        <button
                          class="btn btn-secondary btn-xs"
                          type="button"
                          :disabled="Boolean(data?.checkin)"
                          data-testid="today-checkin-btn"
                          @click="data?.checkin ? null : (checkinOpen = true)"
                        >
                          <CheckCircle2 :size="12" />
                          {{ data?.checkin ? "今日已打卡" : "完成今日打卡" }}
                        </button>
                      </span>
                    </div>
                  </div>
                </div>
              </section>
            </div>

            <!-- 近 7 天截止：数量在标题，列表按到期顺序 -->
            <section class="card today-panel" data-testid="today-deadlines-rail">
              <header class="panel-head">
                <h2 class="section-title">
                  近 7 天截止
                  <span class="kpi-cell kpi-cell--inline">
                    <strong class="mono" :class="{ 'kpi-warn': urgentDdlCount > 0 }">{{ deadlines.length }}</strong> 项
                  </span>
                </h2>
                <button class="text-link" type="button" @click="openCreateDialog('deadline')">
                  <Plus :size="12" /> 新增
                </button>
              </header>
              <ul v-if="deadlines.length" class="mp-list ddl-list">
                <li
                  v-for="ddl in deadlines"
                  :key="`ddl-${ddl.id}`"
                  class="ddl-item"
                  data-testid="today-deadline-item"
                >
                  <span
                    class="ddl-dot"
                    :class="{
                      'is-overdue': formatDeadlineCountdown(ddl.due_at).isOverdue,
                      'is-urgent': formatDeadlineCountdown(ddl.due_at).isUrgent,
                    }"
                    aria-hidden="true"
                  />
                  <span class="ddl-item__title">{{ ddl.title }}</span>
                  <span
                    class="tag ddl-item__badge mono"
                    :class="{
                      'tag-danger': formatDeadlineCountdown(ddl.due_at).isOverdue,
                      'tag-warning': !formatDeadlineCountdown(ddl.due_at).isOverdue && formatDeadlineCountdown(ddl.due_at).isUrgent,
                    }"
                  >
                    {{ formatDeadlineCountdown(ddl.due_at).label }}
                  </span>
                </li>
              </ul>
              <p v-else class="caption">近 7 天暂无待办截止事项。</p>
            </section>

            <!-- 下节课 / 最近阅读 / 建库入口（原有条件分支） -->
            <section class="card today-panel" data-testid="rail-next-card">
              <template v-if="nextTodayCourse">
                <header class="panel-head">
                  <h2 class="section-title">下节课</h2>
                  <RouterLink class="text-link" to="/timetable">
                    课表 <ArrowRight :size="12" />
                  </RouterLink>
                </header>
                <strong class="next-title">{{ nextTodayCourse.course_name }}</strong>
                <p class="caption">
                  {{
                    nextTodayCourse.startTime && nextTodayCourse.endTime
                      ? `${nextTodayCourse.startTime}–${nextTodayCourse.endTime}`
                      : nextTodayCourse.sectionLabel
                  }}
                  <template v-if="nextTodayCourse.location"> · {{ nextTodayCourse.location }}</template>
                </p>
              </template>

              <template v-else-if="latestRecentDoc">
                <header class="panel-head">
                  <h2 class="section-title">最近阅读</h2>
                  <RouterLink class="text-link" :to="`/library/${latestRecentDoc.id}`">
                    继续阅读 <ArrowRight :size="12" />
                  </RouterLink>
                </header>
                <strong class="next-title">{{ latestRecentDoc.title }}</strong>
                <p class="caption">
                  {{ latestRecentDoc.category }} · {{ latestRecentDoc.scope === "campus" ? "校园资料" : "个人资料" }}
                </p>
              </template>

              <template v-else>
                <header class="panel-head">
                  <h2 class="section-title">开始建库</h2>
                </header>
                <strong class="next-title">还没有课表与资料</strong>
                <p class="caption">上传第一份讲义或校规文档，即可体验带原文引用的问答。</p>
                <div class="panel-foot">
                  <RouterLink
                    class="btn btn-secondary btn-sm"
                    to="/library"
                    data-testid="rail-empty-upload-btn"
                  >
                    <Upload :size="12" /> 上传资料
                  </RouterLink>
                </div>
              </template>
            </section>
          </div>
        </section>

        <!-- 资料更新：多项时两列短列表，单项全宽，空时收成一行 -->
        <section
          class="card today-panel today-docs"
          :class="{ 'is-single': recentDocs.length === 1, 'is-empty': !recentDocs.length }"
          data-testid="rail-doc-updates"
        >
          <header class="panel-head">
            <h2 class="section-title">资料更新</h2>
            <RouterLink class="text-link" to="/library">
              全部资料 <ArrowRight :size="12" />
            </RouterLink>
          </header>
          <ul v-if="recentDocs.length" class="doc-mini-grid">
            <li v-for="doc in recentDocs.slice(0, 4)" :key="doc.id">
              <RouterLink class="doc-mini-link" :to="`/library/${doc.id}`">
                <span class="doc-mini-link__title">{{ doc.title }}</span>
                <span class="doc-mini-link__meta mono">
                  {{ doc.latest_version ? `v${doc.latest_version.version_no}` : "文档" }} ·
                  {{ formatDate(doc.latest_version?.created_at || doc.created_at) }}
                </span>
              </RouterLink>
            </li>
          </ul>
          <p v-else class="caption">暂无资料更新，可前往知识库上传个人资料或查看校园制度。</p>
        </section>
      </div>
    </Transition>

    <!-- 新建任务 / DDL -->
    <el-dialog v-model="dialogOpen" title="新建任务 / DDL" width="460px" align-center>
      <div class="stack-sm">
        <div class="row">
          <button
            class="btn btn-sm"
            :class="draftKind === 'task' ? 'btn-primary' : 'btn-secondary'"
            type="button"
            @click="draftKind = 'task'"
          >
            学习任务
          </button>
          <button
            class="btn btn-sm"
            :class="draftKind === 'deadline' ? 'btn-primary' : 'btn-secondary'"
            type="button"
            data-testid="draft-kind-deadline"
            @click="draftKind = 'deadline'"
          >
            截止日期 (DDL)
          </button>
        </div>

        <label class="field">
          <span>{{ draftKind === "deadline" ? "DDL 事项名称" : "任务名称" }}</span>
          <input v-model="draftTitle" class="input" placeholder="例如：复习二叉树遍历" @keyup.enter="createTask" />
        </label>

        <div class="row">
          <label class="field grow">
            <span>{{ draftKind === "deadline" ? "截止日期" : "日期" }}</span>
            <input v-model="draftDate" class="input" type="date" />
          </label>
          <label v-if="draftKind === 'deadline'" class="field grow">
            <span>截止时刻 (Asia/Shanghai)</span>
            <input v-model="draftDueTime" class="input" type="time" />
          </label>
          <label v-else class="field grow">
            <span>预计分钟 (5–480)</span>
            <input
              v-model.number="draftMinutes"
              class="input"
              type="number"
              min="5"
              max="480"
              step="5"
              @change="syncEndFromStartAndMinutes"
            />
          </label>
        </div>

        <div v-if="draftKind === 'task'" class="row">
          <label class="field grow">
            <span>计划开始时刻（可选）</span>
            <input v-model="draftStartTime" class="input" type="time" @change="syncEndFromStartAndMinutes" />
          </label>
          <label class="field grow">
            <span>计划结束时刻（联动）</span>
            <input v-model="draftEndTime" class="input" type="time" @change="syncMinutesFromStartAndEnd" />
          </label>
        </div>

        <label v-if="data?.plans?.length" class="field">
          <span>所属学习计划（可选）</span>
          <select v-model="draftPlanId" class="select">
            <option :value="null">不归属计划（临时任务）</option>
            <option v-for="p in data.plans" :key="p.id" :value="p.id">{{ p.title }}</option>
          </select>
        </label>

        <p v-if="draftConflicts.length" class="conflict-warn" data-testid="draft-conflict-warning">
          提醒：所选时段与今日课程「{{ draftConflicts.map((c) => c.course_name).join("、") }}」存在重叠；你仍可确认保存。
        </p>

        <p class="fine-print">预计时长只是估计，不计入实测学习时长。</p>
      </div>
      <template #footer>
        <button class="btn btn-quiet btn-sm" type="button" @click="dialogOpen = false">取消</button>
        <button class="btn btn-primary btn-sm" type="button" :disabled="creating" @click="createTask">
          {{ creating ? "保存中…" : draftKind === "deadline" ? "保存 DDL" : "加入今日" }}
        </button>
      </template>
    </el-dialog>

    <!-- 今日打卡 -->
    <el-dialog v-model="checkinOpen" title="完成今日打卡" width="420px" align-center>
      <div class="stack-sm">
        <p class="caption">打卡是你主动确认的学习记录，不等于考勤，也不增加专注时长。</p>
        <label class="field">
          <span>今日心得（可选，仅保存在个人学习记录中）</span>
          <textarea
            v-model="checkinNote"
            class="textarea"
            maxlength="1000"
            placeholder="今天推进了哪一节？"
          />
        </label>
      </div>
      <template #footer>
        <button class="btn btn-quiet btn-sm" type="button" @click="checkinOpen = false">取消</button>
        <button class="btn btn-primary btn-sm" type="button" :disabled="checkinBusy" @click="submitCheckin">
          {{ checkinBusy ? "记录中…" : "记录今天" }}
        </button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
/* ---------- 页面骨架：两列概览 + 资料更新收尾（Golf §3.1） ---------- */
.today-stack {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.error-banner {
  border: 1px solid var(--bad);
  background: var(--pill-bad-bg);
  color: var(--pill-bad-ink);
  border-radius: var(--r-md);
  padding: 10px 14px;
  font-size: 14px;
  margin-bottom: 14px;
}

.week-chip {
  display: inline-flex;
  align-items: center;
  height: 24px;
  padding: 0 10px;
  border-radius: var(--r-pill);
  background: var(--card);
  border: 1px solid var(--line);
  font-size: 12px;
  font-weight: var(--fw-semibold);
  color: var(--ink-2);
  white-space: nowrap;
  transition: border-color var(--dur-fast) var(--ease-standard);
}

/* 内容宽 ≥900px 两列；低于 900px 依 DOM 顺序单列 */
.today-overview {
  display: grid;
  grid-template-columns: minmax(0, 1.63fr) minmax(320px, 1fr);
  gap: 16px;
  align-items: start;
}

.today-col {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

/* 视口 <1156px 时内容宽 <900px（208 侧栏 + 2×24 gutter），依 DOM 顺序单列 */
@media (max-width: 1155px) {
  .today-overview {
    grid-template-columns: minmax(0, 1fr);
  }
}

/* 去掉统计墙的发丝线底、等高单元与 min-height；各指标单元只在自己的功能块里出现一次 */
.today-overview .kpi-cell {
  min-height: 0;
  padding: 0;
  background: transparent;
  gap: 0;
}

.today-overview .kpi-cell--inline {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
  font-size: 13px;
  font-weight: var(--fw-medium);
  color: var(--ink-2);
}

.today-overview .kpi-cell--inline strong {
  font-family: var(--font-num);
  font-size: 15px;
  font-weight: var(--fw-semibold);
  color: var(--ink);
  font-variant-numeric: tabular-nums lining-nums;
}

.today-overview .kpi-cell--inline strong.kpi-ok {
  color: var(--good);
}

.today-overview .kpi-cell--inline strong.kpi-warn {
  color: var(--warn);
}

.kpi-note {
  color: var(--ink-3);
}

.kpi-warn {
  color: var(--warn);
  font-weight: var(--fw-semibold);
}

.kpi-inline-retry {
  font-size: 12px;
}

/* ---------- 主卡：亮 lime 面 + 左侧数字与操作 + 右侧计时玻璃片 ---------- */
.today-hero-tile {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 16px 20px;
  min-height: 256px;
  padding: 24px;
  text-shadow: none;
}

/* 亮卡上的焦点环用深色：蓝色焦点色在 lime 面上对比不足 */
.today-hero-tile :focus-visible {
  outline-color: #082c27;
}

.hero-main {
  position: relative;
  z-index: 2;
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.hero-metric-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}

.hero-metric__val {
  min-width: 2ch;
  font-family: var(--font-num);
  font-size: clamp(52px, 4.2vw, 60px);
  font-weight: var(--fw-bold);
  line-height: 1;
  letter-spacing: -0.03em;
  color: var(--feature-ink);
  font-variant-numeric: tabular-nums lining-nums;
  font-feature-settings: var(--num-features);
}

.hero-metric__unit {
  font-size: 15px;
  font-weight: var(--fw-semibold);
  color: var(--feature-ink);
}

.hero-subline {
  margin: 0;
  font-size: 14px;
  line-height: 1.55;
  color: var(--feature-ink);
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.hero-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 2px;
}

/* 白字只放在局部深色实底按钮上；次操作用同色描边 */
.btn-hero-solid {
  height: var(--control-h);
  padding: 0 18px;
  font-size: 14px;
  background: #082c27;
  border-color: #082c27;
  color: #f4fff9;
}

.btn-hero-ghost {
  height: var(--control-h);
  padding: 0 16px;
  font-size: 14px;
  background: rgb(8 44 39 / 0.1);
  border-color: rgb(8 44 39 / 0.72);
  color: var(--feature-ink);
}

.hero-goal {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 4px;
}

.hero-goal-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 13px;
  line-height: 1.5;
  color: var(--feature-ink);
}

.hero-goal-meta strong {
  font-weight: var(--fw-bold);
}

.hero-inline-retry,
.hero-goal-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--feature-ink);
  font-weight: var(--fw-semibold);
  font-size: 13px;
  text-decoration: underline;
  text-underline-offset: 2px;
  border: 0;
  background: transparent;
  padding: 0;
  margin-left: 6px;
}

.hero-goal-link {
  text-decoration: none;
  margin-left: 0;
}

.hero-bar {
  position: relative;
  height: 8px;
  border-radius: var(--r-pill);
  overflow: hidden;
}

.hero-bar__fill {
  position: absolute;
  inset: 0;
  border-radius: var(--r-pill);
  transform-origin: left center;
}

.hero-bar__fill.is-tween {
  transition: transform var(--dur-base) var(--ease-standard);
}

.hero-side {
  position: relative;
  z-index: 2;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
}

.hero-aurora-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 8px;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--feature-ink);
  font-size: 12px;
  font-weight: var(--fw-semibold);
  white-space: nowrap;
  transition: background-color var(--dur-fast) var(--ease-standard);
}

/* ---------- 周趋势 + 打卡玻璃面板 ---------- */
.today-chart-scene {
  /* 弧带在卡外 8–12px，右侧留出空间 */
  margin: 8px 10px 0 8px;
}

.today-chart-card {
  display: flex;
  flex-direction: column;
  padding: 22px;
}

.today-chart-content {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.week-source {
  display: flex;
}

.week-chart {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

/* 柱和打卡日期对齐：三层共用同一套七列轨道 */
.week-chart__plot,
.week-axis,
.week-dates {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: 0 6px;
}

.week-chart__plot {
  height: 96px;
  align-items: end;
  border-bottom: 1px solid var(--line);
  /* 零数据时把图表压到约 56px，给提示与打卡留位 */
  transition: height var(--dur-base) var(--ease-standard);
}

.week-chart.is-empty .week-chart__plot {
  height: 56px;
}

.week-col {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: flex-end;
  height: 100%;
  min-width: 0;
}

.week-col__val {
  margin-bottom: 3px;
  font-size: 11px;
  font-weight: var(--fw-semibold);
  line-height: 1.2;
  color: var(--ink-2);
}

.week-col__track {
  position: relative;
  flex: 1;
  width: 100%;
  min-height: 0;
}

.week-col__bar {
  position: absolute;
  left: 50%;
  bottom: 0;
  width: 20px;
  max-width: 100%;
  transform: translateX(-50%);
  border-radius: 7px 7px 2px 2px;
  /* 软彩柱配暗色轮廓，不靠颜色单独表意 */
  background: linear-gradient(180deg, var(--chart-1), color-mix(in srgb, var(--chart-2) 55%, transparent));
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--ink) 22%, transparent);
}

.week-col__bar.is-today {
  background: linear-gradient(180deg, var(--chart-3), var(--chart-1));
}

.week-axis__day {
  text-align: center;
  font-size: 12px;
  font-weight: var(--fw-medium);
  line-height: 1.4;
  color: var(--ink-3);
}

.week-axis__day.is-today {
  color: var(--ink);
  font-weight: var(--fw-bold);
}

.week-dates__cell {
  justify-self: center;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: var(--r-pill);
  background: var(--card-2);
  border: 1px solid var(--line);
  color: var(--ink-2);
  font-family: var(--font-num);
  font-size: 12px;
  font-weight: var(--fw-semibold);
  font-variant-numeric: tabular-nums lining-nums;
}

.week-dates__cell.is-done {
  background: var(--pill-good-bg);
  border-color: transparent;
  color: var(--pill-good-ink);
}

.week-dates__cell.is-today {
  border-color: var(--ink);
  border-width: 2px;
  color: var(--ink);
}

.week-dates__cell.is-done.is-today {
  background: var(--btn);
  border-color: var(--btn);
  color: var(--btn-ink);
}

.week-unavailable {
  padding: 16px 12px;
  border-radius: var(--r-md);
  border: 1px dashed var(--line-2);
  background: var(--bg2);
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.week-unavailable__title {
  font-size: 14px;
  font-weight: var(--fw-semibold);
  color: var(--ink);
}

.checkin-compact {
  padding-top: 12px;
  border-top: 1px solid var(--line);
}

.checkin-cta {
  position: relative;
  display: inline-flex;
  border-radius: var(--r-pill);
}

/* ---------- 卡片内统一标题与布局 ---------- */
.today-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 22px;
  border-radius: 24px;
}

.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  min-height: 26px;
}

.section-title {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 4px 10px;
  margin: 0;
  font-family: var(--font-display);
  font-size: 18px;
  font-weight: var(--fw-semibold);
  line-height: 1.35;
  color: var(--ink);
}

.section-title__meta {
  display: inline-flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 4px 12px;
}

.panel-foot {
  margin-top: 2px;
}

.next-title {
  font-size: 16px;
  font-weight: var(--fw-semibold);
  color: var(--ink);
  line-height: 1.4;
}

.inline-notice {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 12px;
  border-radius: var(--r-md);
  background: var(--pill-warn-bg);
  color: var(--pill-warn-ink);
  font-size: 13px;
}

.panel-empty {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  padding: 8px 0 4px;
}

.panel-empty__title {
  font-size: 15px;
  font-weight: var(--fw-semibold);
  color: var(--ink);
}

/* ---------- 今日安排列表：时间 56px / 标题弹性 / 状态与操作自适应 ---------- */
.task-list {
  display: flex;
  flex-direction: column;
}

.task-group + .task-group {
  border-top: 1px solid var(--line);
  margin-top: 6px;
  padding-top: 6px;
}

.task-group__label {
  padding: 6px 0 4px;
  font-size: 12px;
  font-weight: var(--fw-semibold);
  color: var(--ink-3);
}

.task-row {
  display: grid;
  grid-template-columns: 56px minmax(0, 1fr) auto;
  align-items: center;
  gap: 4px 12px;
  min-height: 52px;
  padding: 8px 10px;
  border-radius: var(--r-md);
  transition: background-color var(--dur-fast) var(--ease-standard);
}

.task-row.is-next {
  background: var(--active);
}

.task-row.is-done .task-row__title {
  color: var(--ink-3);
  text-decoration: line-through;
  text-decoration-color: var(--ink-4);
}

.task-row__time {
  align-self: start;
  padding-top: 2px;
  font-size: 13px;
  font-weight: var(--fw-medium);
  color: var(--ink-2);
}

.task-row.is-next .task-row__time {
  color: var(--ink);
  font-weight: var(--fw-semibold);
}

.task-row__main {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.task-row__title {
  font-size: 15px;
  font-weight: var(--fw-semibold);
  line-height: 1.4;
  color: var(--ink);
  overflow-wrap: anywhere;
}

.task-row__sub {
  font-size: 12px;
  line-height: 1.5;
  color: var(--ink-3);
  overflow-wrap: anywhere;
}

.task-row__side {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.task-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 28px;
  padding: 0 10px;
  border-radius: var(--r-pill);
  border: 1px solid var(--ctrl-line);
  background: transparent;
  color: var(--ink-2);
  font-size: 12px;
  font-weight: var(--fw-medium);
  white-space: nowrap;
  transition:
    border-color var(--dur-fast) var(--ease-standard),
    color var(--dur-fast) var(--ease-standard);
}

.task-toggle.is-next {
  border-color: var(--ink);
  color: var(--ink);
  font-weight: var(--fw-semibold);
}

.task-toggle.is-done {
  color: var(--ink-2);
  border-color: var(--line-2);
}

.task-toggle__check {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--btn);
  color: var(--btn-ink);
  animation: m-mark var(--dur-instant) var(--ease-standard);
}

.task-row__act {
  display: flex;
  justify-content: flex-end;
}

.conflict-pill {
  display: inline-block;
  margin-left: 6px;
  padding: 0 7px;
  border-radius: var(--r-pill);
  background: var(--pill-warn-bg);
  color: var(--pill-warn-ink);
  font-size: 11px;
  font-weight: var(--fw-semibold);
}

.conflict-warn {
  font-size: 13px;
  padding: 8px 12px;
  border-radius: var(--r-md);
  background: var(--pill-warn-bg);
  color: var(--pill-warn-ink);
}

/* ---------- 资料更新：多项两列短列表，单项全宽，空时收成一行 ---------- */
.doc-mini-grid {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 14px;
}

.today-docs.is-single .doc-mini-grid {
  grid-template-columns: minmax(0, 1fr);
}

/* 空时收成一行：标题、说明与入口同行 */
.today-docs.is-empty {
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
}

.doc-mini-link {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  min-height: 44px;
  padding: 8px 12px;
  border-radius: var(--r-sm);
  border: 1px solid var(--line);
  text-decoration: none;
  transition:
    background-color var(--dur-fast) var(--ease-standard),
    border-color var(--dur-fast) var(--ease-standard);
}

.doc-mini-link__title {
  font-size: 15px;
  font-weight: var(--fw-semibold);
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}

.doc-mini-link__meta {
  font-size: 12px;
  color: var(--ink-3);
  white-space: nowrap;
  flex: none;
}

/* ---------- 近 7 天截止 ---------- */
.ddl-item {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 44px;
  padding: 8px 0;
}

.ddl-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--accent-data);
  flex: none;
}

.ddl-dot.is-urgent {
  background: var(--warn);
}

.ddl-dot.is-overdue {
  background: var(--bad);
}

.ddl-item__title {
  flex: 1;
  min-width: 0;
  font-size: 15px;
  font-weight: var(--fw-medium);
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ddl-item__badge {
  white-space: nowrap;
  flex: none;
}

@media (hover: hover) and (pointer: fine) {
  .hero-goal-link:hover {
    opacity: 0.85;
  }

  .hero-aurora-toggle:hover {
    background: rgb(8 44 39 / 0.1);
  }

  .week-chip:hover {
    border-color: var(--ink);
    color: var(--ink);
  }

  .btn-hero-solid:hover:not(:disabled) {
    opacity: 0.9;
  }

  .btn-hero-ghost:hover:not(:disabled) {
    background: rgb(8 44 39 / 0.18);
    border-color: var(--feature-ink);
  }

  .task-row:not(.is-next):hover {
    background: var(--hover);
  }

  .doc-mini-link:hover {
    background: var(--hover);
    border-color: var(--line-2);
  }

  .task-toggle:hover {
    border-color: var(--ink);
    color: var(--ink);
  }
}

/* ---------- 窄屏：390px 左右各 16px，主卡 208–240px ---------- */
@media (max-width: 720px) {
  .today-hero-tile {
    min-height: 208px;
    padding: 20px;
    gap: 12px 14px;
  }

  .hero-metric__val {
    font-size: 44px;
  }

  /* 窄屏把状态与操作转到第二行，专注和查看计划保持可用 */
  .task-row {
    grid-template-columns: 56px minmax(0, 1fr);
    align-items: start;
  }

  .task-row__side {
    grid-column: 2;
    justify-content: flex-start;
  }

  .doc-mini-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 420px) {
  .today-hero-tile {
    grid-template-columns: minmax(0, 1fr) auto;
    padding: 18px 16px;
  }

  .hero-metric__val {
    font-size: 40px;
  }

  .hero-actions .btn {
    height: 40px;
  }
}
</style>
