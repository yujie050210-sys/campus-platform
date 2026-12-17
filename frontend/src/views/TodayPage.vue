<script setup lang="ts">
/**
 * 今日学习 · R9（Magpie 桌面应用主参考）
 * 结构：压平页面头（唯一主按钮）
 * → 3×2 hairline KPI 网格（24px 700 等宽数字，100% 真实数据，6px --accent-data 周专注进度条）
 * → 今日安排（下一项提示 + 课程与任务密排列表）
 * → 下节课/最近阅读/空库建库 + 资料更新（2 列紧凑卡）
 * → 近 7 天 DDL + 本周打卡（2 列紧凑卡，6px --ok 打卡条）。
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

const weekSummary = ref<Summary | null>(null);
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

const focusToday = computed(() => Math.round((summary.value?.totals.focus_seconds || 0) / 60));
const week = computed(() => weekSummary.value || summary.value);
const weekMinutes = computed(() =>
  Math.round((week.value?.days || []).reduce((sum, day) => sum + day.focus_seconds, 0) / 60),
);
const checkinDays = computed(() => (week.value?.days || []).filter((day) => day.checked_in).length);
const checkinRatio = computed(() => Math.min(1, checkinDays.value / 7));
const streak = computed(() => summary.value?.streak || 0);

const weekTargetMin = computed(() => preferences.weeklyTargetMinutes);
const weekTargetHours = computed(() => Number((weekTargetMin.value / 60).toFixed(1)));
const weekPct = computed(() =>
  Math.min(100, Math.round((weekMinutes.value / Math.max(1, weekTargetMin.value)) * 100)),
);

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

/* Golf R7 §07：周目标条，仅同周同目标且分钟数变化时补间（200ms）。 */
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

const checkinCells = computed(() =>
  (week.value?.days || []).map((day) => ({
    date: day.date,
    label: bizWeekdayLabel(day.date).slice(1),
    day: Number(day.date.slice(8, 10)),
    done: day.checked_in,
    today: day.date === data.value?.date,
  })),
);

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
    <!-- 压平页面头：全屏仅保留 1 个主按钮 -->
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
        <div class="skeleton" style="height: 168px" />
        <div class="skeleton" style="height: 180px" />
      </div>

      <div v-else-if="data" key="content" class="today-stack">
        <!-- 默认空库首启引导（可跳过） -->
        <OnboardingWizard
          v-if="showOnboarding"
          embedded
          @done="onOnboardingClosed"
          @skip="onOnboardingClosed"
        />

        <!-- 1. 3×2 发丝线 KPI 指标网格（24px 700 等宽数字为主角，100% 真实数据） -->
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
              {{ weekMinutes }}<span class="kpi-cell__unit">/ {{ weekTargetMin }} 分钟</span>
            </div>
            <div class="kpi-cell__label">本周专注目标</div>
            <div class="kpi-bar-row">
              <div class="data-bar">
                <span
                  class="data-bar__fill"
                  :class="{ 'is-tween': goalTween }"
                  :style="{ transform: `scaleX(${goalRatio})` }"
                />
              </div>
              <RouterLink class="kpi-cell__sub kpi-link" to="/settings/study">
                目标 {{ weekTargetHours }} 小时
              </RouterLink>
            </div>
          </div>

          <div class="kpi-cell">
            <div class="kpi-cell__val" :class="{ 'kpi-cell__val--ok': streak > 0 }">
              {{ streak }}<span class="kpi-cell__unit">天</span>
            </div>
            <div class="kpi-cell__label">连续打卡</div>
            <div class="kpi-cell__sub">本周已打卡 {{ checkinDays }} / 7 天</div>
          </div>

          <div class="kpi-cell">
            <div class="kpi-cell__val">
              {{ todayCourses.length }}<span class="kpi-cell__unit">节</span>
            </div>
            <div class="kpi-cell__label">今日课程</div>
            <div class="kpi-cell__sub kpi-ellipsis">
              {{
                nextTodayCourse
                  ? `${nextTodayCourse.course_name}${nextTodayCourse.startTime ? ` · ${nextTodayCourse.startTime}` : ""}`
                  : "今日无排课"
              }}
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

        <!-- 2. 今日安排（任务与今日课程前置；卡内 12.5px 弱标题，去重主按钮） -->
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
                <span class="tag">只读课表</span>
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

        <!-- 3. 下一件事/建库入口 + 资料更新（2 列紧凑卡） -->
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

          <div class="card today-panel" data-testid="rail-doc-updates">
            <header class="panel-head">
              <span class="card-title">资料更新</span>
              <RouterLink class="text-link" to="/library">
                全部 <ArrowRight :size="12" />
              </RouterLink>
            </header>
            <ul v-if="recentDocs.length" class="doc-mini-list">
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
          </div>
        </section>

        <!-- 4. 近 7 天 DDL + 本周打卡（2 列紧凑卡，6px 语义绿打卡条） -->
        <section class="mp-split">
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
                  class="ddl-item__badge mono"
                  :class="{
                    'is-overdue': formatDeadlineCountdown(ddl.due_at).isOverdue,
                    'is-urgent': formatDeadlineCountdown(ddl.due_at).isUrgent,
                  }"
                >
                  {{ formatDeadlineCountdown(ddl.due_at).label }}
                </span>
              </li>
            </ul>
            <p v-else class="caption">近 7 天暂无待办截止事项。</p>
          </div>

          <div class="card today-panel">
            <header class="panel-head">
              <span class="card-title">本周打卡 · 连续 {{ streak }} 天</span>
              <button
                class="btn btn-secondary btn-xs"
                type="button"
                :disabled="Boolean(data?.checkin)"
                @click="data?.checkin ? null : (checkinOpen = true)"
              >
                <CheckCircle2 :size="12" />
                {{ data?.checkin ? "今日已打卡" : "完成今日打卡" }}
              </button>
            </header>
            <div class="checkin-bar-row">
              <div class="data-bar">
                <span
                  class="data-bar__fill data-bar__fill--ok"
                  :style="{ transform: `scaleX(${checkinRatio})` }"
                />
              </div>
              <span class="fine-print mono">{{ checkinDays }}/7 天</span>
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
          </div>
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
  gap: 14px;
}

.error-banner {
  border: 1px solid var(--bad);
  background: var(--card);
  color: var(--bad);
  border-radius: var(--r-md);
  padding: 9px 12px;
  font-size: 13px;
  margin-bottom: 12px;
}

.kpi-bar-row {
  margin-top: 4px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.kpi-link {
  text-decoration: none;
  transition: color var(--dur-fast) var(--ease-standard);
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
  gap: 10px;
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
  font-size: 14.5px;
  font-weight: 600;
  color: var(--ink);
  line-height: 1.35;
}

.panel-empty {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  padding: 6px 0 2px;
}

.panel-empty__title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
}

/* ---------- 今日安排密排列表（行高 ≥36px，保证舒适阅读） ---------- */
.task-list {
  display: flex;
  flex-direction: column;
}

.task-group + .task-group {
  border-top: 1px solid var(--line);
  margin-top: 4px;
  padding-top: 4px;
}

.task-group__label {
  padding: 6px 0 4px;
  font-size: 11px;
  font-weight: 500;
  color: var(--ink-3);
}

.task-row {
  display: grid;
  grid-template-columns: 8px 54px minmax(0, 1fr) 52px 76px 64px;
  align-items: center;
  gap: 10px;
  min-height: 38px;
  padding: 6px 6px;
  border-radius: 7px;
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
  font-size: 13.5px;
  font-weight: 500;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-row__sub {
  font-size: 11.5px;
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
  height: 24px;
  padding: 0 8px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--ink-2);
  font-size: 11.5px;
  font-weight: 500;
  white-space: nowrap;
  transition: border-color var(--dur-fast) var(--ease-standard), color var(--dur-fast) var(--ease-standard);
}

.task-toggle.is-next {
  border-color: var(--ink);
  color: var(--ink);
  font-weight: 560;
}

.task-toggle.is-done {
  color: var(--ink-2);
  border-color: var(--line-2);
}

.task-toggle__check {
  width: 13px;
  height: 13px;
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
  padding: 0 6px;
  border-radius: var(--r-pill);
  border: 1px solid var(--warn);
  color: var(--warn);
  font-size: 11px;
}

.conflict-warn {
  font-size: 12.5px;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--warn);
  background: var(--bg2);
  color: var(--warn);
}

/* ---------- 资料更新密排行 ---------- */
.doc-mini-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
}

.doc-mini-link {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  min-height: 32px;
  padding: 4px 6px;
  border-radius: 6px;
  text-decoration: none;
  transition: background-color var(--dur-fast) var(--ease-standard);
}

.doc-mini-link__title {
  font-size: 13px;
  font-weight: 450;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}

.doc-mini-link__meta {
  font-size: 11px;
  color: var(--ink-3);
  white-space: nowrap;
  flex: none;
}

/* ---------- DDL 与打卡 ---------- */
.ddl-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 0;
}

.ddl-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--accent-data);
  flex: none;
}

.ddl-dot.is-urgent {
  background: var(--cat-3);
}

.ddl-dot.is-overdue {
  background: var(--bad);
}

.ddl-item__title {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ddl-item__badge {
  font-size: 11.5px;
  color: var(--ink-2);
  white-space: nowrap;
  flex: none;
}

.ddl-item__badge.is-urgent {
  color: var(--warn);
}

.ddl-item__badge.is-overdue {
  color: var(--bad);
}

.checkin-bar-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

@media (hover: hover) and (pointer: fine) {
  .kpi-link:hover {
    color: var(--ink);
  }

  .task-row:not(.is-next):hover {
    background: var(--hover);
  }

  .doc-mini-link:hover {
    background: var(--hover);
  }

  .task-toggle:hover {
    border-color: var(--line-2);
    color: var(--ink);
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
</style>
