<script setup lang="ts">
/**
 * 今日学习 · 时刻表 V4
 * 结构：出发看板 → 今日指标带 → 今日时刻表 → 最近打开；右栏：站台时钟 / 专注票 / 本周专注 / 打卡 / 换乘提示。
 * 后端契约不变：全部读写仍走 /today、/tasks、/checkins、/focus。
 * 时刻为「按预计时长排布」的展示值（任务暂无开始时间字段），不写入数据库。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import {
  ArrowLeftRight,
  ArrowRight,
  Check,
  CheckCircle2,
  FileText,
  Minus,
  Play,
  Plus,
  Settings2,
} from "lucide-vue-next";
import { api, ApiError, newIdempotencyKey, todayISO } from "../api/client";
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
import heroLake from "../assets/hero-lake.jpg";

const router = useRouter();
const focus = useFocus();
const preferences = usePreferences();

const data = ref<TodayResponse | null>(null);
const loading = ref(true);
const error = ref("");
const busyId = ref<number | null>(null);

/** 勾选完成 / 撤销的一次性播报 */
const announce = ref("");
/** Completion Bloom 的一次性信号：只在勾完最后一个任务那一次为 true */
const bloom = ref(false);
let bloomTimer = 0;

/** Check Draw 的乐观态：先在原节点画出勾号，140ms 后再拉真实数据重排 */
const CHECK_DRAW_MS = 140;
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
const checkinShare = ref(false);
const checkinBusy = ref(false);

const weekSummary = ref<Summary | null>(null);
const recentDocs = ref<LibraryDocument[]>([]);
const focusMinutes = ref(25);
const clockNow = ref(new Date());
const scheduleBase = ref(0);

const todoTasks = computed(() => (data.value?.tasks || []).filter((task) => task.status === "todo"));
const doneTasks = computed(() => (data.value?.tasks || []).filter((task) => task.status === "done"));
const allDone = computed(() => todoTasks.value.length === 0 && doneTasks.value.length > 0);
const emptyDay = computed(() => !data.value?.tasks.length && !data.value?.unplanned.length);
const totalTasks = computed(() => doneTasks.value.length + todoTasks.value.length);
const summary = computed(() => data.value?.summary || null);

const focusToday = computed(() => Math.round((summary.value?.totals.focus_seconds || 0) / 60));
/** /today 只回当天，周视图另取 /study/summary（start=周一, end=周日） */
const week = computed(() => weekSummary.value || summary.value);
const weekMinutes = computed(() =>
  Math.round((week.value?.days || []).reduce((sum, day) => sum + day.focus_seconds, 0) / 60),
);
const weekHours = computed(() => (weekMinutes.value / 60).toFixed(1));
const checkinDays = computed(() => (week.value?.days || []).filter((day) => day.checked_in).length);
const streak = computed(() => summary.value?.streak || 0);
const donePct = computed(() =>
  totalTasks.value ? Math.round((doneTasks.value.length / totalTasks.value) * 100) : 0,
);

const yesterdayFocus = computed(() => {
  const days = summary.value?.days || [];
  return Math.round((days[days.length - 2]?.focus_seconds || 0) / 60);
});
const focusDelta = computed(() => {
  if (!yesterdayFocus.value) return null;
  return Math.round(((focusToday.value - yesterdayFocus.value) / yesterdayFocus.value) * 100);
});

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

function fmtMin(total: number): string {
  const minutes = ((Math.round(total) % 1440) + 1440) % 1440;
  return `${pad(Math.floor(minutes / 60))}:${pad(minutes % 60)}`;
}

const nowMinutes = computed(() => clockNow.value.getHours() * 60 + clockNow.value.getMinutes());
const nowLabel = computed(() => fmtMin(nowMinutes.value));

const weekText = computed(() => preferences.weekInfo.label);
const weekTargetHours = computed(() => Number((preferences.weeklyTargetMinutes / 60).toFixed(1)));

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

  const todoSlots: Slot[] = [];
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
    todoSlots.push({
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
    todoSlots.push({
      task,
      start: candidate,
      end: candidate + dur,
      isDone: false,
      isSuggested: true,
      conflicts: [],
    });
    start = candidate + dur + 10;
  }

  todoSlots.sort((a, b) => a.start - b.start || a.task.id - b.task.id);
  return [...doneSlots, ...todoSlots];
});

const doneSlots = computed(() => slots.value.filter((slot) => slot.isDone));
const todoSlots = computed(() => slots.value.filter((slot) => !slot.isDone));
const nextSlot = computed(() => todoSlots.value[0] || null);
const upcomingRows = computed(() => todoSlots.value.slice(1, 4));
const countdown = computed(() => (nextSlot.value ? Math.max(1, nextSlot.value.start - nowMinutes.value) : 0));

type StatusKey = "done" | "next" | "ontime" | "scheduled";

function statusOf(slot: Slot): StatusKey {
  if (slot.isDone) return "done";
  if (nextSlot.value?.task.id === slot.task.id) return "next";
  return slot.start - nowMinutes.value <= 30 ? "ontime" : "scheduled";
}

const statusText: Record<StatusKey, string> = {
  done: "已完成",
  next: "即将出发",
  ontime: "准时",
  scheduled: "已排定",
};

const boardLine = computed(() => {
  const plan = data.value?.plans[0];
  if (!plan) return "M03";
  const head = plan.title.includes("数学") ? "M" : plan.title.includes("英语") ? "E" : "C";
  return `${head}${String(plan.id).padStart(2, "0")}`;
});

const transferTip = computed(() => {
  if (!nextSlot.value) return "今天没有排定的班次，留一点空白";
  const later = todoSlots.value[1];
  if (later && later.start - nextSlot.value.end >= 60) {
    return `${fmtMin(later.start - 10)} 前留 10 分钟休息`;
  }
  return "下一节前留 10 分钟换乘";
});

/* ---- 站台时钟 ---- */
const tickList = Array.from({ length: 60 }, (_, index) => index);
const CLOCK_R = 88;
const CLOCK_C = 2 * Math.PI * CLOCK_R;

const hourAngle = computed(
  () => (clockNow.value.getHours() % 12) * 30 + clockNow.value.getMinutes() * 0.5,
);
const minuteAngle = computed(() => clockNow.value.getMinutes() * 6 + clockNow.value.getSeconds() * 0.1);
const secondAngle = computed(() => clockNow.value.getSeconds() * 6);

const clockArc = computed(() => {
  const slot = nextSlot.value;
  if (!slot) return { start: 0, length: 0 };
  const startAngle = ((slot.start % 720) / 720) * 360;
  const sweep = Math.max(10, ((slot.end - slot.start) / 720) * 360);
  return { start: (startAngle / 360) * CLOCK_C, length: (sweep / 360) * CLOCK_C };
});

const bars = computed(() => {
  const days = week.value?.days || [];
  const max = Math.max(30, ...days.map((day) => day.focus_seconds / 60));
  return days.map((day) => ({
    date: day.date,
    label: bizWeekdayLabel(day.date).slice(1),
    minutes: Math.round(day.focus_seconds / 60),
    height: Math.max(3, Math.round((day.focus_seconds / 60 / max) * 44)),
    today: day.date === data.value?.date,
  }));
});

const checkinCells = computed(() =>
  (week.value?.days || []).map((day) => ({
    date: day.date,
    label: bizWeekdayLabel(day.date).slice(1),
    day: Number(day.date.slice(8, 10)),
    done: day.checked_in,
    today: day.date === data.value?.date,
  })),
);

const roundNo = computed(() => (summary.value?.totals.full_pomodoros || 0) + 1);
const currentFocus = computed(() => data.value?.focus || null);

/* ---- 数据 ---- */
function currentWeek(): { start: string; end: string } {
  const today = toBizDateISO();
  const dow = bizWeekday1to7(today);
  const start = addBizDays(today, -(dow - 1));
  return { start, end: addBizDays(start, 6) };
}

async function loadTimetableIfConfigured() {
  const term = preferences.prefs.current_term?.trim() || "";
  if (!term) {
    timetable.value = null;
    return;
  }
  const db = getActiveLocalDb();
  const cacheKey = `timetable:${term}`;
  if (!isBrowserOnline()) {
    if (db) {
      const snap = await getSnapshot<AcademicTimetableResponse>(db, cacheKey).catch(() => null);
      timetable.value = snap?.data ?? null;
    }
    return;
  }
  try {
    const res = await fetchAcademicTimetable(term);
    timetable.value = res;
    if (db) {
      void saveSnapshot(db, cacheKey, res).catch(() => {});
    }
  } catch {
    if (db) {
      const snap = await getSnapshot<AcademicTimetableResponse>(db, cacheKey).catch(() => null);
      timetable.value = snap?.data ?? null;
    }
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
    const [today, weekly] = await Promise.all([
      api<TodayResponse>("/today"),
      api<Summary>(`/study/summary?start=${range.start}&end=${range.end}`).catch(() => null),
    ]);
    if (!isSameSession()) return;
    data.value = today;
    weekSummary.value = weekly;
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
      const docs = await db.cached_documents.where("scope").equals("campus").toArray();
      recentDocs.value = docs
        .map((d) => d.meta)
        .filter((m): m is LibraryDocument => Boolean(m))
        .slice(0, 2);
    } else {
      recentDocs.value = [];
    }
    return;
  }
  const capturedUid = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  try {
    const result = await api<{ items: LibraryDocument[] }>("/library?scope=campus");
    if (
      db != null &&
      (getActiveLocalDb() !== db ||
        getActiveOfflineUserId() !== capturedUid ||
        getRuntimeAuthEpoch() !== capturedEpoch)
    ) {
      return;
    }
    recentDocs.value = result.items.slice(0, 2);
    if (db && capturedUid != null) {
      void cacheDocumentCatalog(db, result.items, capturedUid, capturedEpoch).catch(() => {});
    }
  } catch (err) {
    if (isNetworkError(err) && db) {
      const docs = await db.cached_documents.where("scope").equals("campus").toArray();
      recentDocs.value = docs
        .map((d) => d.meta)
        .filter((m): m is LibraryDocument => Boolean(m))
        .slice(0, 2);
    } else {
      recentDocs.value = [];
    }
  }
}

async function finishToggleUi(task: Task, willDone: boolean) {
  if (willDone) pendingDone.value.add(task.id);
  else pendingDone.value.delete(task.id);
  await new Promise((resolve) => window.setTimeout(resolve, CHECK_DRAW_MS));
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
  if (willDone && allDone.value) {
    bloom.value = true;
    window.clearTimeout(bloomTimer);
    bloomTimer = window.setTimeout(() => (bloom.value = false), 600);
  }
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
      await checkinTodayLocal(db, { note: checkinNote.value, share_note: checkinShare.value });
      triggerPushDebounced();
      ElMessage.success("已记录今天的打卡（离线）");
      checkinOpen.value = false;
      checkinNote.value = "";
      checkinShare.value = false;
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
      body: { note: checkinNote.value, share_note: checkinShare.value },
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    ElMessage.success("已记录今天的打卡");
    checkinOpen.value = false;
    checkinNote.value = "";
    checkinShare.value = false;
    await load(false);
  } catch (err) {
    if (isNetworkError(err) && db) {
      await checkinTodayLocal(db, { note: checkinNote.value, share_note: checkinShare.value });
      triggerPushDebounced();
      ElMessage.success("已记录今天的打卡（离线）");
      checkinOpen.value = false;
      checkinNote.value = "";
      checkinShare.value = false;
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

function goFocus() {
  router.push({
    path: "/focus",
    query: {
      minutes: String(focusMinutes.value),
      task: nextSlot.value ? String(nextSlot.value.task.id) : undefined,
    },
  });
}

function adjustFocus(step: number) {
  focusMinutes.value = Math.min(120, Math.max(5, focusMinutes.value + step));
}

function openTask(task: Task) {
  const ext = task as TaskViewModel;
  if (task.plan_id != null && task.plan_id < 0 && ext.plan_client_uuid) {
    router.push(`/plans/local:${ext.plan_client_uuid}`);
    return;
  }
  if (task.plan_id) router.push(`/plans/${task.plan_id}`);
}

function relativeTime(iso: string): string {
  const time = new Date(iso).getTime();
  if (Number.isNaN(time)) return "知识库";
  const diff = Date.now() - time;
  if (diff < 3600000) return `${Math.max(1, Math.round(diff / 60000))} 分钟前`;
  if (diff < 86400000) return `${Math.round(diff / 3600000)} 小时前`;
  if (diff < 172800000) return "昨天";
  return new Date(iso).toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" });
}

function docType(doc: LibraryDocument): string {
  return (doc.latest_version?.file_type || "pdf").replace(".", "").toUpperCase();
}

let clockTimer = 0;

onBeforeUnmount(() => {
  window.clearInterval(clockTimer);
  window.clearTimeout(bloomTimer);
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
    <p v-if="error" class="error-banner">
      {{ error }} <button class="text-link" type="button" @click="load(true)">重试</button>
    </p>

    <p class="sr-only" role="status" aria-live="polite">{{ announce }}</p>

    <Transition name="m-fade" mode="out-in">
      <div v-if="loading" key="skeleton" class="today-stack">
        <div class="skeleton" style="height: 236px" />
        <div class="skeleton" style="height: 44px" />
        <div class="skeleton" style="height: 240px" />
      </div>

      <div v-else-if="data" key="content" class="today-stack m-stagger">
        <!-- 出发看板 -->
        <section class="board" :class="{ 'board--short': !upcomingRows.length }">
          <div class="board__main">
            <header class="board__head">
              <div class="board__title">
                <span class="board__micro">今日出发</span>
                <span class="board__en">departures</span>
                <i class="board__live" />
              </div>
              <RouterLink class="board__all" to="/schedule">
                共 {{ totalTasks }} 班 · 全部 <ArrowRight :size="11" />
              </RouterLink>
            </header>

            <div class="board__gap" />

            <div v-if="nextSlot" class="board__next">
              <div class="board__time">
                <span class="board__time-num">{{ fmtMin(nextSlot.start) }}</span>
                <span class="board__time-label">NEXT</span>
              </div>
              <div class="board__info">
                <span class="board__name">{{ nextSlot.task.title }}</span>
                <div class="board__meta">
                  <span>{{ nextSlot.task.plan_title || "临时任务" }}</span>
                  <i class="board__meta-dot" />
                  <span>{{ nextSlot.task.estimated_minutes }} 分钟</span>
                  <i v-if="nextSlot.task.priority === 'high'" class="board__meta-dot" />
                  <span v-if="nextSlot.task.priority === 'high'">优先</span>
                </div>
              </div>
              <span class="board__count"><i class="board__count-dot" />{{ countdown }} 分钟后</span>
              <button class="btn btn-primary board__cta" type="button" @click="startTask(nextSlot.task)">
                <Play :size="11" /> 开始这一节
              </button>
            </div>

            <div v-else class="board__next board__next--empty">
              <div class="board__time">
                <span class="board__time-num">--:--</span>
                <span class="board__time-label">IDLE</span>
              </div>
              <div class="board__info">
                <span class="board__name">{{ allDone ? "今天的班次都发车了。" : "今天还没有安排。" }}</span>
                <div class="board__meta">
                  <span>{{ allDone ? "可以复盘，或者留一点空白" : "新建一条任务，时刻表会自动排班" }}</span>
                </div>
              </div>
              <button class="btn btn-quiet board__cta" type="button" @click="dialogOpen = true">
                <Plus :size="11" /> 新建任务
              </button>
            </div>

            <div v-if="nextSlot && !upcomingRows.length" class="board__hint">
              <span>今天只有这一班。留一点空白，或者再加一节。</span>
              <button type="button" @click="dialogOpen = true">新建任务 <Plus :size="10" /></button>
            </div>

            <div v-if="upcomingRows.length" class="board__rows">
              <button
                v-for="slot in upcomingRows"
                :key="slot.task.id"
                class="board-row"
                type="button"
                @click="openTask(slot.task)"
              >
                <span class="board-row__time">{{ fmtMin(slot.start) }}</span>
                <span class="board-row__main">
                  <span class="board-row__name">{{ slot.task.title }}</span>
                  <span class="board-row__course">{{ slot.task.plan_title || "临时任务" }}</span>
                </span>
                <span class="board-row__dur">{{ slot.task.estimated_minutes }} 分钟</span>
                <span class="board-row__status">{{ statusOf(slot) === "ontime" ? "准时" : "已排定" }}</span>
                <ArrowRight class="board-row__arrow" :size="12" />
              </button>
            </div>
          </div>

          <div class="board__aside" aria-hidden="true">
            <img class="board__photo" :src="heroLake" alt="" />
            <div class="board__photo-veil" />
            <span class="board__photo-tag">窗外 · {{ boardLine }}</span>
            <div class="board__photo-caption">
              <small>{{ nextSlot?.task.plan_title || "自习室 · 第 3 排" }}</small>
              <strong>湖畔自习室 · 站台 03</strong>
            </div>
            <div class="board__perf perf" />
          </div>
        </section>

        <!-- 今日指标带 -->
        <section class="metric-band" :class="{ 'is-bloom': bloom }" aria-label="今日指标">
          <div class="metric">
            <div class="metric__main">
              <span class="metric__label">今日专注</span>
              <span class="metric__value"><span class="metric__num">{{ focusToday }}</span><span class="metric__unit">分钟</span></span>
            </div>
            <span v-if="focusDelta !== null" class="metric__delta" :class="{ 'is-up': focusDelta >= 0 }">
              {{ focusDelta >= 0 ? "+" : "" }}{{ focusDelta }}% 较昨日
            </span>
            <span v-else class="metric__delta">今天刚开始</span>
          </div>
          <div class="metric">
            <div class="metric__main">
              <span class="metric__label">完成进度</span>
              <span class="metric__value">
                <span class="metric__num">{{ doneTasks.length }} / {{ totalTasks }}</span><span class="metric__unit">项</span>
              </span>
            </div>
            <span class="metric__delta">{{ donePct }}% 完成率</span>
          </div>
          <div class="metric">
            <div class="metric__main">
              <span class="metric__label">连续学习</span>
              <span class="metric__value"><span class="metric__num">{{ streak }}</span><span class="metric__unit">天</span></span>
            </div>
            <span class="metric__delta">本周 {{ checkinDays }} 天</span>
          </div>
          <div class="metric">
            <div class="metric__main">
              <span class="metric__label">本周里程</span>
              <span class="metric__value"><span class="metric__num">{{ weekHours }}</span><span class="metric__unit">小时</span></span>
            </div>
            <span class="metric__delta">目标 {{ weekTargetHours }} 小时</span>
          </div>
        </section>

        <!-- 今日时刻表 -->
        <section class="v4-section">
          <header class="v4-section__head">
            <div class="v4-section__title">
              <h2>今日时刻表</h2>
              <span class="v4-section__en">timetable</span>
            </div>
            <RouterLink class="v4-link" to="/schedule">全部安排 <ArrowRight :size="11" /></RouterLink>
          </header>

          <div v-if="emptyDay && !todayCourses.length" class="v4-empty">
            <strong>今天还没有安排任务</strong>
            <p>先建立一条学习计划，或直接添加临时任务。系统不会预填虚假的学习时长。</p>
            <div class="row">
              <button class="btn btn-primary btn-sm" type="button" @click="dialogOpen = true">添加任务</button>
              <RouterLink class="btn btn-quiet btn-sm" to="/plans">建立计划</RouterLink>
            </div>
          </div>

          <div v-else class="timetable">
            <div v-if="todayCourses.length" class="course-block" data-testid="today-courses-block">
              <div
                v-for="course in todayCourses"
                :key="course.key"
                class="t-row is-course"
                data-testid="today-course-row"
              >
                <span class="t-time">{{ course.startTime || course.sectionLabel }}</span>
                <span class="t-station"><i class="t-station__line" /><i class="t-station__dot" /></span>
                <span class="t-main">
                  <span class="t-name">{{ course.course_name }}</span>
                  <span class="t-sub">
                    {{ course.sectionLabel }}
                    <template v-if="course.startTime && course.endTime"> · {{ course.startTime }}-{{ course.endTime }}</template>
                    <template v-if="course.location"> · {{ course.location }}</template>
                  </span>
                </span>
                <span class="t-dur">课程</span>
                <span class="t-status t-status--course">只读课表</span>
                <span class="t-arrow" />
              </div>
            </div>

            <div v-if="doneSlots.length" class="done-block">
            <div v-for="slot in doneSlots" :key="slot.task.id" class="t-row is-done">
              <span class="t-time">{{ fmtMin(slot.start) }}</span>
              <span class="t-station"><i class="t-station__line" /><i class="t-station__dot" /></span>
              <span class="t-main">
                <span class="t-name">{{ slot.task.title }}</span>
                <span class="t-sub">{{ slot.task.plan_title || "临时任务" }}</span>
              </span>
              <span class="t-dur">{{ slot.task.estimated_minutes }} 分钟</span>
              <button
                class="t-status check"
                :class="isChecked(slot.task) ? 't-status--done' : `t-status--${statusOf(slot)}`"
                type="button"
                :data-task-id="slot.task.id"
                :aria-label="`${isChecked(slot.task) ? '撤销' : '完成'} ${slot.task.title}`"
                :aria-pressed="isChecked(slot.task)"
                :aria-disabled="busyId === slot.task.id ? 'true' : undefined"
                :title="isChecked(slot.task) ? '撤销完成' : '标记完成'"
                @click="toggle(slot.task)"
              >
                <span v-if="isChecked(slot.task)" class="t-status__check"><Check :size="7" /></span>
                {{ isChecked(slot.task) ? "已完成" : statusText[statusOf(slot)] }}
              </button>
              <button
                v-if="slot.task.plan_id"
                class="t-arrow"
                type="button"
                :aria-label="`查看 ${slot.task.title} 所属计划`"
                @click="openTask(slot.task)"
              >
                <ArrowRight :size="12" />
              </button>
              <span v-else class="t-arrow" />
            </div>
            </div>

            <div class="now-row">
              <span class="now-row__label">现在</span>
              <span class="now-row__station"><i class="now-row__dot" /></span>
              <span class="now-row__line" />
              <span class="now-row__time">{{ nowLabel }}</span>
            </div>

            <div
              v-for="slot in todoSlots"
              :key="slot.task.id"
              class="t-row"
              :class="{ 'is-todo': true, 'is-next': nextSlot?.task.id === slot.task.id }"
            >
              <span class="t-time">{{ fmtMin(slot.start) }}</span>
              <span class="t-station"><i class="t-station__line" /><i class="t-station__dot" /></span>
              <span class="t-main">
                <span class="t-name">{{ slot.task.title }}</span>
                <span class="t-sub">
                  {{ slot.task.plan_title || "临时任务" }}
                  <template v-if="slot.isSuggested"> · 建议时段</template>
                  <template v-if="slot.task.is_overdue"> · 已逾期</template>
                  <span v-if="slot.conflicts.length" class="conflict-pill" data-testid="task-conflict-pill">
                    与「{{ slot.conflicts[0].course_name }}」时间重叠
                  </span>
                </span>
              </span>
              <span class="t-dur">{{ slot.task.estimated_minutes }} 分钟</span>
              <button
                class="t-status check"
                :class="isChecked(slot.task) ? 't-status--done' : `t-status--${statusOf(slot)}`"
                type="button"
                :data-task-id="slot.task.id"
                :aria-label="`${isChecked(slot.task) ? '撤销' : '完成'} ${slot.task.title}`"
                :aria-pressed="isChecked(slot.task)"
                :aria-disabled="busyId === slot.task.id ? 'true' : undefined"
                :title="isChecked(slot.task) ? '撤销完成' : '标记完成'"
                @click="toggle(slot.task)"
              >
                <span v-if="isChecked(slot.task)" class="t-status__check"><Check :size="7" /></span>
                {{ isChecked(slot.task) ? "已完成" : statusText[statusOf(slot)] }}
              </button>
              <button
                v-if="nextSlot?.task.id === slot.task.id"
                class="t-start"
                type="button"
                :aria-label="`开始 ${slot.task.title}`"
                @click="startTask(slot.task)"
              >
                <Play :size="10" />
              </button>
              <button
                v-else-if="slot.task.plan_id"
                class="t-arrow"
                type="button"
                :aria-label="`查看 ${slot.task.title} 所属计划`"
                @click="openTask(slot.task)"
              >
                <ArrowRight :size="12" />
              </button>
              <span v-else class="t-arrow" />
            </div>
          </div>
        </section>

        <!-- 最近打开 -->
        <section class="v4-section">
          <header class="v4-section__head">
            <div class="v4-section__title">
              <h2>最近打开</h2>
              <span class="v4-section__en">recent</span>
            </div>
            <RouterLink class="v4-link" to="/library">进入知识库 <ArrowRight :size="11" /></RouterLink>
          </header>
          <div v-if="recentDocs.length" class="doc-grid">
            <RouterLink
              v-for="doc in recentDocs"
              :key="doc.id"
              class="doc-ticket"
              :to="`/library`"
            >
              <span class="doc-ticket__icon"><FileText :size="12" /></span>
              <span class="doc-ticket__text">
                <span class="doc-ticket__title">{{ doc.title }}</span>
                <span class="doc-ticket__meta">
                  NO.{{ String(doc.id).padStart(3, "0") }} · 知识库 · {{ relativeTime(doc.created_at) }}
                </span>
              </span>
              <span class="doc-ticket__type">{{ docType(doc) }}</span>
            </RouterLink>
          </div>
          <p v-else class="rail-note">知识库暂时没有可展示的文档。</p>
        </section>
      </div>
    </Transition>

    <!-- 新建任务 / DDL -->
    <el-dialog v-model="dialogOpen" title="新建任务 / DDL" width="460px" align-center>
      <div class="stack-sm">
        <div class="row">
          <button
            class="btn btn-sm"
            :class="draftKind === 'task' ? 'btn-primary' : 'btn-quiet'"
            type="button"
            @click="draftKind = 'task'"
          >
            学习任务
          </button>
          <button
            class="btn btn-sm"
            :class="draftKind === 'deadline' ? 'btn-primary' : 'btn-quiet'"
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
          <span>今日心得（可选，默认仅自己可见）</span>
          <textarea
            v-model="checkinNote"
            class="textarea"
            maxlength="1000"
            placeholder="今天推进了哪一节？"
          />
        </label>
        <label class="checkline">
          <input v-model="checkinShare" type="checkbox" />
          允许将心得展示在个人记录中（不会自动发到交流室）
        </label>
      </div>
      <template #footer>
        <button class="btn btn-quiet btn-sm" type="button" @click="checkinOpen = false">取消</button>
        <button class="btn btn-primary btn-sm" type="button" :disabled="checkinBusy" @click="submitCheckin">
          {{ checkinBusy ? "记录中…" : "记录今天" }}
        </button>
      </template>
    </el-dialog>

    <!-- 右栏：站台时钟 / 专注票 / 运力 / 打卡 / 换乘 -->
  <Teleport to="#app-rail" defer>
    <div class="rail-inner">
      <div class="rail-head">
        <div class="rail-title">
          <span class="rail-title__main">站台时钟</span>
          <span class="rail-title__en">station clock</span>
        </div>
        <button class="rail-action" type="button" aria-label="专注设置" @click="goFocus">
          <Settings2 :size="13" />
        </button>
      </div>

      <div class="rail-gap" />

      <div class="clock" role="img" :aria-label="`站台时钟，现在 ${nowLabel}`">
        <div class="clock__inner" />
        <span
          v-for="tick in tickList"
          :key="tick"
          class="clock__tick"
          :class="{ 'is-major': tick % 5 === 0 }"
          :style="{ transform: `rotate(${tick * 6}deg) translateY(-92px)` }"
        />
        <svg class="clock__arc" viewBox="0 0 196 196" aria-hidden="true">
          <circle
            cx="98"
            cy="98"
            :r="CLOCK_R"
            fill="none"
            stroke="var(--v4-accent)"
            stroke-width="2.5"
            stroke-linecap="round"
            :stroke-dasharray="`${clockArc.length} ${CLOCK_C}`"
            :stroke-dashoffset="-clockArc.start"
            opacity="0.5"
            transform="rotate(-90 98 98)"
          />
        </svg>
        <span class="clock__hand clock__hand--hour" :style="{ transform: `rotate(${hourAngle}deg)` }" />
        <span class="clock__hand clock__hand--minute" :style="{ transform: `rotate(${minuteAngle}deg)` }" />
        <span class="clock__hand clock__hand--second" :style="{ transform: `rotate(${secondAngle}deg)` }" />
        <span class="clock__center" />
      </div>

      <div class="rail-gap" />

      <div class="clock__readout">
        <span class="clock__readout-label">现在</span>
        <span class="clock__readout-time">{{ nowLabel }}</span>
        <span class="clock__readout-meta">{{ data?.weekday }} · {{ weekText }}</span>
      </div>

      <div class="rail-gap" />

      <div class="rail-legend">
        <i class="rail-legend__dot" />
        <span v-if="nextSlot">下一节 {{ fmtMin(nextSlot.start) }} — {{ fmtMin(nextSlot.end) }}</span>
        <span v-else>今天没有下一节</span>
        <span class="rail-legend__push" />
        <strong v-if="nextSlot">{{ nextSlot.task.estimated_minutes }} 分钟</strong>
      </div>

      <div class="rail-gap" />
      <hr class="rail-rule" />
      <div class="rail-gap" />

      <div class="focus-ticket ticket">
        <div class="focus-ticket__head">
          <div class="focus-ticket__title">
            <strong>专注票</strong>
            <span>focus pass</span>
          </div>
          <span class="focus-ticket__round">第 {{ roundNo }} 轮</span>
        </div>
        <div class="focus-ticket__body">
          <div class="focus-ticket__time">
            <span class="focus-ticket__num">
              {{ currentFocus ? focus.remainingLabel : `${pad(focusMinutes)}:00` }}
            </span>
            <span class="focus-ticket__caption">
              {{ currentFocus?.task?.title || nextSlot?.task.title || "自由专注" }}
            </span>
          </div>
          <button class="focus-ticket__start" type="button" :aria-label="currentFocus ? '返回专注模式' : '开始专注'" @click="goFocus">
            <Play :size="15" />
          </button>
        </div>
        <div class="focus-ticket__perf" />
        <div class="focus-ticket__foot">
          <span>站台 03 · {{ currentFocus?.target_minutes || focusMinutes }} 分钟</span>
          <span class="focus-ticket__adjust">
            <button type="button" aria-label="减少五分钟" @click="adjustFocus(-5)"><Minus :size="9" /></button>
            <span>{{ focusMinutes }}</span>
            <button type="button" aria-label="增加五分钟" @click="adjustFocus(5)"><Plus :size="9" /></button>
          </span>
        </div>
      </div>

      <div class="rail-gap" />
      <hr class="rail-rule" />
      <div class="rail-gap" />

      <div class="load-head">
        <div class="load-title"><strong>本周专注</strong><span>load</span></div>
        <span class="load-total">{{ weekHours }} 小时</span>
      </div>
      <div class="week-bars">
        <div v-for="bar in bars" :key="bar.date" class="week-col" :class="{ 'is-today': bar.today }">
          <span
            class="week-bar"
            :class="{ 'is-today': bar.today }"
            :style="{ height: `${bar.height}px` }"
            :title="`${bar.date} · ${bar.minutes} 分钟`"
          />
          <span class="week-label">{{ bar.label }}</span>
        </div>
      </div>

      <div class="rail-gap" />

      <div class="checkin-head">
        <div class="load-title"><strong>本周打卡</strong><span>check-in</span></div>
        <span class="load-total">连续 {{ streak }} 天</span>
      </div>
      <div class="checkin-days">
        <div v-for="cell in checkinCells" :key="cell.date" class="checkin-day">
          <span class="checkin-day__label">{{ cell.label }}</span>
          <span
            class="checkin-day__cell"
            :class="{ 'is-done': cell.done, 'is-today': cell.today }"
          >{{ cell.day }}</span>
        </div>
      </div>
      <button
        class="checkin-btn"
        type="button"
        :disabled="Boolean(data?.checkin)"
        @click="data?.checkin ? null : (checkinOpen = true)"
      >
        <CheckCircle2 :size="12" />
        {{ data?.checkin ? "今日已打卡" : "完成今日打卡" }}
      </button>

      <div class="rail-gap" />
      <hr class="rail-rule" />
      <div class="rail-gap" />

      <div class="ddl-rail" data-testid="today-deadlines-rail">
        <div class="load-head">
          <span class="load-title">近 7 天 DDL</span>
          <span class="load-total">{{ deadlines.length }} 项</span>
        </div>
        <div v-if="deadlines.length" class="ddl-list">
          <div v-for="ddl in deadlines" :key="`ddl-${ddl.id}`" class="ddl-item" data-testid="today-deadline-item">
            <span class="ddl-item__title">{{ ddl.title }}</span>
            <span
              class="ddl-item__badge"
              :class="{
                'is-overdue': formatDeadlineCountdown(ddl.due_at).isOverdue,
                'is-urgent': formatDeadlineCountdown(ddl.due_at).isUrgent,
              }"
            >
              {{ formatDeadlineCountdown(ddl.due_at).label }}
            </span>
          </div>
        </div>
        <p v-else class="rail-note">近 7 天暂无待办截止事项。</p>
      </div>

      <div class="rail-gap" />
      <hr class="rail-rule" />
      <div class="rail-gap" />

      <div class="tip">
        <span class="tip__icon"><ArrowLeftRight :size="11" /></span>
        <span class="tip__text">
          <span class="tip__label">换乘提示</span>
          <span class="tip__content">{{ transferTip }}</span>
        </span>
        <ArrowRight :size="11" class="muted" />
      </div>

      <div class="rail-spacer" />
      <p class="rail-note">演示数据 · 视觉方案预览</p>
    </div>
  </Teleport>
  </div>
</template>

<style scoped>
.today-stack {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.error-banner {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  border-radius: var(--radius-md);
  padding: 9px 12px;
  font-size: 11.5px;
  margin-bottom: 12px;
}

.board__next--empty {
  align-items: center;
}

.metric-band {
  position: relative;
  overflow: hidden;
}

.metric-band.is-bloom::after {
  content: "";
  position: absolute;
  inset: 0;
  z-index: 0;
  border-radius: inherit;
  background-image: radial-gradient(closest-side, var(--color-primary), transparent 72%);
  opacity: 0;
  animation: m-bloom var(--dur-ceiling) var(--ease-enter) 1 both;
  pointer-events: none;
}

.metric-band > .metric {
  position: relative;
  z-index: 1;
}

:root[data-theme="dark"] .metric-band.is-bloom::after {
  mix-blend-mode: screen;
}

.checkin-btn:disabled {
  opacity: 0.62;
  cursor: default;
}

.t-row.is-course {
  opacity: 0.72;
  background: rgba(45, 118, 210, 0.06);
  border-radius: 10px;
}

.t-status--course {
  background: rgba(45, 118, 210, 0.12);
  color: var(--color-primary);
}

.conflict-pill {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 6px;
  border-radius: 99px;
  background: var(--color-warning-bg, rgba(245, 158, 11, 0.15));
  color: var(--color-warning, #b45309);
  font-size: 10.5px;
}

.conflict-warn {
  font-size: 12px;
  padding: 8px 10px;
  border-radius: 8px;
  background: rgba(245, 158, 11, 0.14);
  color: #9a6700;
}

.ddl-rail {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ddl-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.ddl-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
}

.ddl-item__title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ddl-item__badge {
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: 99px;
  background: var(--color-pearl);
  color: var(--color-muted);
  flex-shrink: 0;
}

.ddl-item__badge.is-urgent {
  background: rgba(245, 158, 11, 0.15);
  color: #9a6700;
}

.ddl-item__badge.is-overdue {
  background: var(--color-danger-bg);
  color: var(--color-danger);
}
</style>
