<script setup lang="ts">
/**
 * 今日学习 · R10（Golf 终裁视觉语言）
 * - 1 张高饱和渐变特性主卡（--grad-lime + 全覆盖暗遮罩 + 白色强对比文字 + 1 处静态几何装饰）
 * - 软色周专注趋势 SVG 图表 + 本周打卡（修复周汇总回退：不拿单日 data.summary 冒充整周，按工作区/代次/同周读取缓存或显式不可用+重试）
 * - 3×2 扫读型 KPI 网格（30px tabular-nums lining-nums，100% 真实数据，区分课表失败与无排课）
 * - 今日安排（课程只读 + 任务状态切换/冲突提示）+ 下节课/建库入口 + 近 7 天 DDL + 资料更新
 * - 动效守终裁：自动循环 = 0，无入场错峰/数字起跑，时长严格 0 / 90 / 140 / 200ms
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import {
  ArrowRight,
  Check,
  CheckCircle2,
  Play,
  Plus,
  RefreshCw,
  Timer,
  Upload,
} from "lucide-vue-next";
import OnboardingWizard from "../components/OnboardingWizard.vue";
import PageHeader from "../components/PageHeader.vue";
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

/** 周汇总显式来源：绝不拿 /today 单日 summary 冒充整周 */
const weekSummary = ref<Summary | null>(null);
const weekSummarySource = ref<"live" | "cache" | "unavailable">("live");
const weekRetrying = ref(false);
const weekAvailable = computed(() => weekSummary.value !== null && weekSummarySource.value !== "unavailable");

const recentDocs = ref<LibraryDocument[]>([]);
const clockNow = ref(new Date());
const scheduleBase = ref(0);

const dateEyebrow = computed(() => {
  const d = clockNow.value;
  const weekdays = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
  const datePart = `${d.getMonth() + 1} 月 ${d.getDate()} 日 ${weekdays[d.getDay()]}`;
  const weekPart = preferences.weekInfo.label;
  return weekPart ? `${datePart} · ${weekPart}` : datePart;
});

const todoTasks = computed(() => (data.value?.tasks || []).filter((task) => task.status === "todo"));
const doneTasks = computed(() => (data.value?.tasks || []).filter((task) => task.status === "done"));
const allDone = computed(() => todoTasks.value.length === 0 && doneTasks.value.length > 0);
const emptyDay = computed(() => !(data.value?.tasks?.length) && !(data.value?.unplanned?.length));
const totalTasks = computed(() => doneTasks.value.length + todoTasks.value.length);
const donePct = computed(() =>
  totalTasks.value ? Math.round((doneTasks.value.length / totalTasks.value) * 100) : 0,
);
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
const checkinRatio = computed(() => Math.min(1, (checkinDays.value ?? 0) / 7));
const streak = computed(() => summary.value?.streak || 0);

const weekTargetMin = computed(() => preferences.weeklyTargetMinutes);
const weekTargetHours = computed(() => Number((weekTargetMin.value / 60).toFixed(1)));
const weekPct = computed(() => {
  if (weekMinutes.value == null) return 0;
  return Math.min(100, Math.round((weekMinutes.value / Math.max(1, weekTargetMin.value)) * 100));
});

const lastMinute = computed(
  () =>
    focus.session?.status === "running" &&
    focus.remainingSeconds > 0 &&
    focus.remainingSeconds <= 60,
);

const focusClockText = computed(() => {
  if (focus.isActive) return focus.remainingLabel;
  const mins = preferences.prefs.pomodoro_minutes || 25;
  return `${String(mins).padStart(2, "0")}:00`;
});

const focusCaption = computed(() => {
  if (!focus.isActive) return `默认番茄 ${focusClockText.value}`;
  const base =
    focus.session?.task?.title ||
    (focus.session?.status === "paused" ? "已暂停" : "专注进行中");
  return lastMinute.value ? `${base} · 最后一分钟` : `${base} · ${focusClockText.value}`;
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

const headerSubtitle = computed(() => {
  if (nextSlot.value) {
    return `下一项 ${nextSlot.value.task.title}（${fmtMin(nextSlot.value.start)} · ${nextSlot.value.task.estimated_minutes} 分钟）`;
  }
  if (allDone.value) {
    return `今日 ${totalTasks.value} 项任务已全部完成`;
  }
  return "按任务、课程、专注记录与近 7 天截止事项安排今天";
});

const heroSubline = computed(() => {
  if (focus.isActive) {
    return focusCaption.value;
  }
  if (nextSlot.value) {
    return `下一项：${nextSlot.value.task.title} · ${fmtMin(nextSlot.value.start)} (${nextSlot.value.task.estimated_minutes} 分钟)`;
  }
  if (allDone.value) {
    return `今日 ${totalTasks.value} 项计划任务已全部达成`;
  }
  return "保持节奏，从第一个专注番茄或待办任务开始今天";
});

interface WeekChartBar {
  date: string;
  label: string;
  dayNum: number;
  minutes: number;
  checkedIn: boolean;
  isToday: boolean;
  x: number;
  barY: number;
  barH: number;
  cx: number;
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
  const chartTop = 20;
  const chartBottom = 94;
  const maxH = chartBottom - chartTop;
  const colW = 40;
  const barW = 20;

  return ordered.map((day, i) => {
    const minutes = minsList[i];
    const barH = minutes > 0 ? Math.max(10, Math.round((minutes / maxMin) * maxH)) : 5;
    const x = i * colW + (colW - barW) / 2;
    const cx = x + barW / 2;
    return {
      date: day.date,
      label: bizWeekdayLabel(day.date).slice(1),
      dayNum: Number(day.date.slice(8, 10)),
      minutes,
      checkedIn: Boolean(day.checked_in),
      isToday: day.date === todayBizDate.value,
      x,
      barY: chartBottom - barH,
      barH,
      cx,
    };
  });
});

const weekChartHasData = computed(() => weekChartBars.value.some((b) => b.minutes > 0));

const weekChartHighlightDate = computed<string | null>(() => {
  if (!weekChartBars.value.length) return null;
  const todayBar = weekChartBars.value.find((b) => b.isToday);
  if (todayBar) return todayBar.date;
  let peak: WeekChartBar | null = null;
  for (const bar of weekChartBars.value) {
    if (bar.minutes > 0 && (!peak || bar.minutes > peak.minutes)) peak = bar;
  }
  return peak?.date ?? null;
});

const checkinCells = computed(() => {
  if (!weekAvailable.value || !weekSummary.value) return [];
  return weekChartBars.value.map((bar) => ({
    date: bar.date,
    label: bar.label,
    day: bar.dayNum,
    done: bar.checkedIn,
    today: bar.isToday,
  }));
});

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
  } catch (err) {
    if (isNetworkError(err) && db) {
      await checkinTodayLocal(db, { note: checkinNote.value });
      triggerPushDebounced();
      ElMessage.success("已记录今天的打卡（离线）");
      checkinOpen.value = false;
      checkinNote.value = "";
      await load(false);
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

let clockTimer = 0;

onBeforeUnmount(() => {
  window.clearInterval(clockTimer);
});

onMounted(() => {
  void load(true);
  void loadRecent();
  void loadTimetableIfConfigured();
  clockTimer = window.setInterval(() => (clockNow.value = new Date()), 1000);
});
</script>

<template>
  <div class="page today">
    <!-- 页面头：每屏仅 1 个最高级主按钮 -->
    <PageHeader :eyebrow="dateEyebrow" title="今日" :subtitle="headerSubtitle">
      <template #actions>
        <template v-if="nextSlot">
          <button class="btn btn-primary" type="button" @click="startTask(nextSlot.task)">
            <Play :size="13" /> 开始专注
          </button>
          <button class="btn btn-secondary" type="button" @click="openCreateDialog('task')">
            <Plus :size="13" /> 新建任务
          </button>
        </template>
        <template v-else>
          <button class="btn btn-primary" type="button" @click="openCreateDialog('task')">
            <Plus :size="13" /> 新建任务
          </button>
          <RouterLink class="btn btn-secondary" to="/focus">
            <Timer :size="13" /> 进入专注
          </RouterLink>
        </template>
      </template>
    </PageHeader>

    <p v-if="error" class="error-banner">
      {{ error }} <button class="text-link" type="button" @click="load(true)">重试</button>
    </p>

    <p class="sr-only" role="status" aria-live="polite">{{ announce }}</p>

    <Transition name="m-fade" mode="out-in">
      <div v-if="loading" key="skeleton" class="today-stack">
        <div class="today-hero-grid">
          <div class="skeleton" style="height: 224px; border-radius: var(--r-xl)" />
          <div class="skeleton" style="height: 224px; border-radius: var(--r-lg)" />
        </div>
        <div class="skeleton" style="height: 176px; border-radius: var(--r-lg)" />
      </div>

      <div v-else-if="data" key="content" class="today-stack">
        <!-- 默认空库首启引导（可跳过） -->
        <OnboardingWizard
          v-if="showOnboarding"
          embedded
          @done="onOnboardingClosed"
          @skip="onOnboardingClosed"
        />

        <!-- 1. Hero Bento 行：左 1 张饱和渐变特性主卡 + 右软色周趋势图与打卡卡 -->
        <section class="today-hero-grid" aria-label="今日专注概览与本周趋势">
          <!-- 全屏唯一一张饱和渐变特性卡（r24 + 全覆盖暗遮罩 + 白色强对比文字 + 1 处静态几何装饰） -->
          <div class="feature-tile today-hero-tile" data-testid="today-hero-tile">
            <!-- 静态抽象等距几何装饰（窄屏退隐，0 动画，aria-hidden） -->
            <svg
              class="hero-geo-deco"
              viewBox="0 0 200 180"
              fill="none"
              aria-hidden="true"
              focusable="false"
            >
              <g opacity="0.22" stroke="#ffffff" stroke-width="1.25">
                <polygon points="122,22 174,48 122,74 70,48" fill="rgba(255,255,255,0.16)" />
                <polygon points="70,48 122,74 122,120 70,94" fill="rgba(255,255,255,0.08)" />
                <polygon points="174,48 122,74 122,120 174,94" fill="rgba(255,255,255,0.22)" />
                <polygon points="94,88 134,108 94,128 54,108" fill="rgba(255,255,255,0.22)" />
                <polygon points="54,108 94,128 94,158 54,138" fill="rgba(255,255,255,0.1)" />
                <polygon points="134,108 94,128 94,158 134,138" fill="rgba(255,255,255,0.18)" />
                <circle cx="158" cy="138" r="24" stroke-dasharray="4 4" />
                <circle cx="158" cy="138" r="6" fill="rgba(255,255,255,0.5)" stroke="none" />
              </g>
            </svg>

            <div class="today-hero-tile__head">
              <span class="feature-tile__chip">
                {{ focus.isActive ? "专注进行中" : "今日学习焦点" }}
              </span>
              <span class="hero-clock-pill mono">{{ focusClockText }}</span>
            </div>

            <div class="today-hero-tile__body">
              <div class="hero-metric-row">
                <span class="hero-metric__val">{{ focusToday }}</span>
                <span class="hero-metric__unit">分钟 · 今日实测专注</span>
              </div>
              <p class="hero-subline">{{ heroSubline }}</p>
            </div>

            <div class="today-hero-tile__foot">
              <div class="hero-goal-meta">
                <span v-if="weekAvailable">
                  本周进度 <strong class="mono">{{ weekMinutes }} / {{ weekTargetMin }}</strong> 分钟（{{ weekPct }}%）
                  <span v-if="weekSummarySource === 'cache'" class="hero-source-note">· 本地缓存</span>
                </span>
                <span v-else>
                  本周汇总暂不可用
                  <button
                    class="hero-inline-retry"
                    type="button"
                    :disabled="weekRetrying"
                    @click="retryWeekSummary"
                  >
                    {{ weekRetrying ? "重试中…" : "重试" }}
                  </button>
                </span>
                <RouterLink class="hero-goal-link" to="/settings/study">
                  目标 {{ weekTargetHours }}h <ArrowRight :size="12" />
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

          <!-- 右侧：软色本周趋势 SVG 图 + 紧凑打卡区 -->
          <div class="card today-panel today-chart-card" data-testid="today-week-chart-card">
            <header class="panel-head">
              <div class="panel-head__title-row">
                <span class="card-title">本周专注趋势</span>
                <span
                  v-if="weekSummarySource === 'cache'"
                  class="tag tag-info"
                  data-testid="week-summary-source-badge"
                >
                  本地缓存
                </span>
                <span
                  v-else-if="weekSummarySource === 'unavailable'"
                  class="tag tag-warning"
                  data-testid="week-summary-source-badge"
                >
                  暂不可用
                </span>
              </div>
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

            <!-- 软色圆角柱状 SVG 图（或显式不可用占位，绝不拿单日冒充整周） -->
            <div v-if="weekAvailable" class="week-chart-wrap" data-testid="today-week-chart">
              <svg
                class="week-chart-svg"
                viewBox="0 0 280 120"
                role="img"
                :aria-label="`本周每日专注分钟柱状图，合计 ${weekMinutes ?? 0} 分钟`"
              >
                <defs>
                  <linearGradient id="today-week-bar-grad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stop-color="var(--chart-1)" />
                    <stop offset="100%" stop-color="var(--chart-2)" stop-opacity="0.55" />
                  </linearGradient>
                  <linearGradient id="today-week-bar-today" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stop-color="var(--chart-3)" />
                    <stop offset="100%" stop-color="var(--chart-1)" />
                  </linearGradient>
                </defs>

                <line x1="8" y1="94" x2="272" y2="94" stroke="var(--line)" stroke-width="1" />

                <g v-for="bar in weekChartBars" :key="bar.date">
                  <rect
                    :x="bar.x"
                    :y="bar.barY"
                    width="20"
                    :height="bar.barH"
                    rx="7"
                    :fill="
                      bar.minutes === 0
                        ? 'var(--bg2)'
                        : bar.isToday
                          ? 'url(#today-week-bar-today)'
                          : 'url(#today-week-bar-grad)'
                    "
                  />
                  <circle
                    v-if="bar.date === weekChartHighlightDate"
                    :cx="bar.cx"
                    :cy="Math.max(8, bar.barY - 6)"
                    r="4"
                    fill="var(--hi)"
                    stroke="var(--ink)"
                    stroke-width="1.5"
                  />
                  <text
                    v-else-if="bar.minutes > 0"
                    :x="bar.cx"
                    :y="Math.max(12, bar.barY - 5)"
                    text-anchor="middle"
                    class="week-chart-val"
                  >
                    {{ bar.minutes }}
                  </text>
                  <text
                    :x="bar.cx"
                    y="112"
                    text-anchor="middle"
                    class="week-chart-day"
                    :class="{ 'is-today': bar.isToday }"
                  >
                    {{ bar.label }}
                  </text>
                </g>
              </svg>
              <p v-if="!weekChartHasData" class="fine-print">本周暂无专注记录，开始一次番茄即可点亮趋势图。</p>
            </div>

            <div v-else class="week-unavailable" data-testid="week-summary-unavailable">
              <p class="week-unavailable__title">本周专注汇总暂不可用</p>
              <p class="fine-print">未混用单日数据；恢复连接后点击重试即可刷新本周趋势。</p>
            </div>

            <!-- 紧凑打卡条 -->
            <div class="checkin-compact">
              <div class="panel-head">
                <span class="fine-print">
                  本周打卡 · 连续 <strong class="mono">{{ streak }}</strong> 天
                  （<span class="mono">{{ checkinDays ?? "—" }}/7</span>）
                </span>
                <button
                  class="btn btn-secondary btn-xs"
                  type="button"
                  :disabled="Boolean(data?.checkin)"
                  @click="data?.checkin ? null : (checkinOpen = true)"
                >
                  <CheckCircle2 :size="12" />
                  {{ data?.checkin ? "今日已打卡" : "完成今日打卡" }}
                </button>
              </div>
              <div v-if="checkinCells.length" class="checkin-days">
                <div v-for="cell in checkinCells" :key="cell.date" class="checkin-day">
                  <span class="checkin-day__label">{{ cell.label }}</span>
                  <span
                    class="checkin-day__cell"
                    :class="{ 'is-done': cell.done, 'is-today': cell.today }"
                  >{{ cell.day }}</span>
                </div>
              </div>
              <div v-else class="checkin-bar-row">
                <div class="data-bar">
                  <span
                    class="data-bar__fill data-bar__fill--ok"
                    :style="{ transform: `scaleX(${checkinRatio})` }"
                  />
                </div>
              </div>
            </div>
          </div>
        </section>

        <!-- 2. 3×2 扫读型 KPI 网格（30px tabular-nums lining-nums，100% 真实数据） -->
        <section class="kpi-grid kpi-grid--3" aria-label="今日关键指标" data-testid="today-kpi-grid">
          <div class="kpi-cell">
            <div class="kpi-cell__val">
              {{ focusToday }}<span class="kpi-cell__unit">分钟</span>
            </div>
            <div class="kpi-cell__label">今日专注</div>
            <div class="kpi-cell__sub">{{ focusCaption }}</div>
          </div>

          <div class="kpi-cell">
            <div class="kpi-cell__val" :class="{ 'kpi-cell__val--ok': allDone }">
              {{ doneTasks.length }}/{{ totalTasks }}
            </div>
            <div class="kpi-cell__label">今日任务</div>
            <div class="kpi-cell__sub">完成率 {{ donePct }}% · 待办 {{ todoTasks.length }} 项</div>
          </div>

          <div class="kpi-cell" data-testid="rail-focus-card">
            <div class="kpi-cell__val">
              {{ weekMinutes ?? "—" }}<span class="kpi-cell__unit">/ {{ weekTargetMin }} 分钟</span>
            </div>
            <div class="kpi-cell__label">本周专注目标</div>
            <div class="kpi-bar-row">
              <div class="data-bar">
                <span
                  class="data-bar__fill data-bar__fill--data"
                  :class="{ 'is-tween': goalTween }"
                  :style="{ transform: `scaleX(${goalRatio})` }"
                />
              </div>
              <div class="kpi-foot-row">
                <RouterLink class="kpi-cell__sub kpi-link" to="/settings/study">
                  目标 {{ weekTargetHours }} 小时
                </RouterLink>
                <span v-if="weekSummarySource === 'unavailable'" class="kpi-cell__sub kpi-warn">
                  周统计暂不可用
                </span>
                <span v-else-if="weekSummarySource === 'cache'" class="kpi-cell__sub">本地缓存</span>
              </div>
            </div>
          </div>

          <div class="kpi-cell">
            <div class="kpi-cell__val" :class="{ 'kpi-cell__val--ok': streak > 0 }">
              {{ streak }}<span class="kpi-cell__unit">天</span>
            </div>
            <div class="kpi-cell__label">连续打卡</div>
            <div class="kpi-cell__sub">
              {{ weekAvailable ? `本周已打卡 ${checkinDays} / 7 天` : "本周打卡统计暂不可用" }}
            </div>
          </div>

          <div class="kpi-cell" data-testid="today-courses-kpi">
            <div class="kpi-cell__val">
              {{ timetableStatus === "error" ? "—" : todayCourses.length }}<span class="kpi-cell__unit">节</span>
            </div>
            <div class="kpi-cell__label">今日课程</div>
            <div class="kpi-cell__sub kpi-foot-row">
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
              <span v-else class="kpi-ellipsis">
                {{
                  nextTodayCourse
                    ? `${nextTodayCourse.course_name}${nextTodayCourse.startTime ? ` · ${nextTodayCourse.startTime}` : ""}`
                    : timetableStatus === "idle"
                      ? "加载课表中…"
                      : timetableStatus === "unconfigured"
                        ? "未配置学期课表"
                        : "今日无排课"
                }}
              </span>
            </div>
          </div>

          <div class="kpi-cell">
            <div class="kpi-cell__val">
              {{ deadlines.length }}<span class="kpi-cell__unit">项</span>
            </div>
            <div class="kpi-cell__label">近 7 天 DDL</div>
            <div class="kpi-cell__sub">
              {{ urgentDdlCount > 0 ? `${urgentDdlCount} 项临近或已逾期` : "暂无紧急截止" }}
            </div>
          </div>
        </section>

        <!-- 3. 今日安排（课程只读 + 任务列表，去重主按钮） -->
        <section class="card today-panel">
          <header class="panel-head">
            <span class="card-title">今日安排</span>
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
            <p class="caption">点击顶部「新建任务」添加临时事项，或先建立一条学习计划。</p>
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
                <span class="task-row__dot task-row__dot--course" aria-hidden="true" />
                <span class="task-row__time mono">{{ course.startTime || course.sectionLabel }}</span>
                <div class="task-row__main">
                  <span class="task-row__title">{{ course.course_name }}</span>
                  <span class="task-row__sub">
                    {{ course.sectionLabel }}
                    <template v-if="course.startTime && course.endTime"> · {{ course.startTime }}–{{ course.endTime }}</template>
                    <template v-if="course.location"> · {{ course.location }}</template>
                  </span>
                </div>
                <span class="task-row__dur">课程</span>
                <span class="tag tag-info">只读课表</span>
                <span class="task-row__act" />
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
                <span
                  class="task-row__dot"
                  :class="nextSlot?.task.id === slot.task.id ? 'task-row__dot--next' : ''"
                  aria-hidden="true"
                />
                <span class="task-row__time mono">{{ fmtMin(slot.start) }}</span>
                <div class="task-row__main">
                  <span class="task-row__title">{{ slot.task.title }}</span>
                  <span class="task-row__sub">
                    {{ slot.task.plan_title || "临时任务" }}
                    <template v-if="slot.isSuggested"> · 建议时段</template>
                    <template v-if="slot.task.is_overdue"> · 已逾期</template>
                    <span v-if="slot.conflicts.length" class="conflict-pill" data-testid="task-conflict-pill">
                      与「{{ slot.conflicts[0].course_name }}」时间重叠
                    </span>
                  </span>
                </div>
                <span class="task-row__dur mono">{{ slot.task.estimated_minutes }}m</span>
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

            <!-- 已完成任务 -->
            <div v-if="doneSlots.length" class="task-group task-group--done">
              <div class="task-group__label" data-done-label>已完成 · {{ doneSlots.length }}</div>
              <div v-for="slot in doneSlots" :key="slot.task.id" class="task-row is-done">
                <span class="task-row__dot task-row__dot--done" aria-hidden="true" />
                <span class="task-row__time mono">{{ fmtMin(slot.start) }}</span>
                <div class="task-row__main">
                  <span class="task-row__title">{{ slot.task.title }}</span>
                  <span class="task-row__sub">{{ slot.task.plan_title || "临时任务" }}</span>
                </div>
                <span class="task-row__dur mono">{{ slot.task.estimated_minutes }}m</span>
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
        </section>

        <!-- 4. 下节课/建库入口 + 近 7 天 DDL（2 列 Bento） -->
        <section class="mp-split">
          <div class="card today-panel" data-testid="rail-next-card">
            <template v-if="nextTodayCourse">
              <header class="panel-head">
                <span class="card-title">下节课</span>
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
                <span class="card-title">最近阅读</span>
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
                <span class="card-title">开始建库</span>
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
          </div>

          <div class="card today-panel" data-testid="today-deadlines-rail">
            <header class="panel-head">
              <span class="card-title">近 7 天 DDL · {{ deadlines.length }}</span>
              <button class="text-link" type="button" @click="openCreateDialog('deadline')">
                <Plus :size="12" /> 新增 DDL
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
          </div>
        </section>

        <!-- 5. 资料更新（紧凑 2 列卡片网格） -->
        <section class="card today-panel" data-testid="rail-doc-updates">
          <header class="panel-head">
            <span class="card-title">资料更新</span>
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
  font-size: 13px;
  margin-bottom: 14px;
}

/* ---------- Hero Bento 行（7 + 5 栅格） ---------- */
.today-hero-grid {
  display: grid;
  grid-template-columns: minmax(0, 7fr) minmax(0, 5fr);
  gap: 16px;
  align-items: stretch;
}

.today-hero-tile {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 18px;
  min-height: 228px;
  padding: 22px 24px;
}

.hero-geo-deco {
  position: absolute;
  right: -4px;
  bottom: -6px;
  width: 196px;
  height: 176px;
  pointer-events: none;
  z-index: 1;
}

.today-hero-tile__head,
.today-hero-tile__body,
.today-hero-tile__foot {
  position: relative;
  z-index: 2;
}

.today-hero-tile__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.hero-clock-pill {
  display: inline-flex;
  align-items: center;
  height: 24px;
  padding: 0 10px;
  border-radius: var(--r-pill);
  background: rgba(15, 19, 34, 0.28);
  color: var(--feature-ink);
  font-size: 12px;
  font-weight: 600;
}

.today-hero-tile__body {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: 78%;
}

.hero-metric-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}

.hero-metric__val {
  font-size: clamp(34px, 3.2vw, 42px);
  font-weight: 800;
  line-height: 1.05;
  letter-spacing: -0.03em;
  color: var(--feature-ink);
  font-variant-numeric: tabular-nums lining-nums;
  font-feature-settings: var(--num-features);
}

.hero-metric__unit {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--feature-ink);
}

.hero-subline {
  font-size: 13.5px;
  color: var(--feature-ink);
  line-height: 1.45;
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.today-hero-tile__foot {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.hero-goal-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 12.5px;
  color: var(--feature-ink);
}

.hero-source-note {
  color: var(--feature-ink);
}

.hero-inline-retry,
.hero-goal-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--feature-ink);
  font-weight: 600;
  font-size: 12.5px;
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
  height: 7px;
  border-radius: var(--r-pill);
  background: rgba(255, 255, 255, 0.28);
  overflow: hidden;
}

.hero-bar__fill {
  position: absolute;
  inset: 0;
  border-radius: var(--r-pill);
  background: var(--hi);
  transform-origin: left center;
}

.hero-bar__fill.is-tween {
  transition: transform var(--dur-base) var(--ease-standard);
}

/* ---------- 周趋势软色 SVG 图 + 紧凑打卡 ---------- */
.today-chart-card {
  justify-content: space-between;
}

.panel-head__title-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.week-chart-wrap {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.week-chart-svg {
  width: 100%;
  height: 112px;
  display: block;
  overflow: visible;
}

.week-chart-val {
  font-size: 10px;
  font-weight: 600;
  fill: var(--ink-2);
  font-variant-numeric: tabular-nums;
}

.week-chart-day {
  font-size: 11px;
  font-weight: 500;
  fill: var(--ink-3);
}

.week-chart-day.is-today {
  fill: var(--ink);
  font-weight: 700;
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
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}

.checkin-compact {
  padding-top: 10px;
  border-top: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.checkin-bar-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

/* ---------- KPI 补充 ---------- */
.kpi-bar-row {
  margin-top: 4px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.data-bar__fill--data {
  background: var(--accent-data);
}

.kpi-foot-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.kpi-link {
  text-decoration: none;
  transition: color var(--dur-fast) var(--ease-standard);
}

.kpi-warn {
  color: var(--warn);
  font-weight: 600;
}

.kpi-inline-retry {
  font-size: 12px;
}

.kpi-ellipsis {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* ---------- 卡片内统一标题与布局 ---------- */
.today-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.panel-foot {
  margin-top: 2px;
}

.next-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--ink);
  line-height: 1.35;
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
  font-size: 12.5px;
}

.panel-empty {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  padding: 8px 0 4px;
}

.panel-empty__title {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
}

/* ---------- 今日安排列表 ---------- */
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
  font-weight: 600;
  color: var(--ink-3);
}

.task-row {
  display: grid;
  grid-template-columns: 8px 54px minmax(0, 1fr) 52px 80px 68px;
  align-items: center;
  gap: 10px;
  min-height: 40px;
  padding: 6px 8px;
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

.task-row__dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--ink-3);
}

.task-row__dot--next {
  background: var(--accent-data);
}

.task-row__dot--course {
  background: var(--cat-3);
}

.task-row__dot--done {
  background: var(--ok);
}

.task-row__time {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ink-2);
}

.task-row.is-next .task-row__time {
  color: var(--ink);
  font-weight: 600;
}

.task-row__main {
  min-width: 0;
  display: flex;
  align-items: baseline;
  gap: 8px;
}

.task-row__title {
  font-size: 14px;
  font-weight: 500;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-row__sub {
  font-size: 12px;
  color: var(--ink-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-row__dur {
  font-size: 12px;
  color: var(--ink-3);
  text-align: right;
}

.task-toggle {
  justify-self: end;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 10px;
  border-radius: var(--r-pill);
  border: 1px solid var(--ctrl-line);
  background: transparent;
  color: var(--ink-2);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
  transition:
    border-color var(--dur-fast) var(--ease-standard),
    color var(--dur-fast) var(--ease-standard);
}

.task-toggle.is-next {
  border-color: var(--ink);
  color: var(--ink);
  font-weight: 600;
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
  font-weight: 600;
}

.conflict-warn {
  font-size: 12.5px;
  padding: 8px 12px;
  border-radius: var(--r-md);
  background: var(--pill-warn-bg);
  color: var(--pill-warn-ink);
}

/* ---------- 资料更新 2 列紧凑网格 ---------- */
.doc-mini-grid {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px 14px;
}

.doc-mini-link {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  min-height: 36px;
  padding: 6px 10px;
  border-radius: var(--r-sm);
  border: 1px solid var(--line);
  text-decoration: none;
  transition:
    background-color var(--dur-fast) var(--ease-standard),
    border-color var(--dur-fast) var(--ease-standard);
}

.doc-mini-link__title {
  font-size: 13px;
  font-weight: 500;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}

.doc-mini-link__meta {
  font-size: 11.5px;
  color: var(--ink-3);
  white-space: nowrap;
  flex: none;
}

/* ---------- DDL ---------- */
.ddl-item {
  display: flex;
  align-items: center;
  gap: 8px;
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
  font-size: 13.5px;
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
  .kpi-link:hover,
  .hero-goal-link:hover {
    opacity: 0.85;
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

@media (max-width: 960px) {
  .today-hero-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .doc-mini-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 720px) {
  .task-row {
    grid-template-columns: 8px 48px minmax(0, 1fr) auto;
  }

  .task-row__main {
    flex-direction: column;
    gap: 1px;
  }

  .task-row__dur,
  .task-row__act {
    display: none;
  }
}

@media (max-width: 640px) {
  .hero-geo-deco {
    display: none;
  }

  .today-hero-tile__body {
    max-width: 100%;
  }

  .today-hero-tile {
    padding: 18px 18px;
    min-height: 196px;
  }
}
</style>
