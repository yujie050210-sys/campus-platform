<script setup lang="ts">
import {computed,nextTick,onBeforeUnmount,onMounted,ref,watch} from 'vue'
import {useRoute,useRouter} from 'vue-router'
import {ElMessage} from 'element-plus'
import {ArrowUpRight,BookOpen,CalendarDays,Check,ChevronLeft,ChevronRight,Clock3,MapPin,Plus,Sparkles,Timer,Upload,Star,ListChecks} from 'lucide-vue-next'
import {vLens} from "../campus/lens"
import CampusScene from '../campus/CampusScene.vue'
import {useCampusPreferences,zones} from '../campus/preferences'
import {resolvePlace} from '../campus/catalog'
import OnboardingWizard from '../components/OnboardingWizard.vue'
import { useMotionPreference } from "../composables/useMotionPreference";
import { useAuth } from "../stores/auth";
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
  addBizDays, computeDateWeekInfo,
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
const clockNow=ref(Date.now())
const nowMinutes=computed(()=>Math.floor((clockNow.value+28800000)/60000)%1440)

const scheduleBase = ref(0);

const todoTasks = computed(() => (data.value?.tasks || []).filter((task) => task.status === "todo"));
const doneTasks = computed(() => (data.value?.tasks || []).filter((task) => task.status === "done"));
const emptyDay = computed(() => !(data.value?.tasks?.length) && !(data.value?.unplanned?.length));
const summary = computed(() => data.value?.summary || null);

const focusToday = computed(() => Math.round((summary.value?.totals?.focus_seconds || 0) / 60));
const weekMinutes = computed(() => {
  if (!weekAvailable.value || !weekSummary.value) return null;
  return Math.round((weekSummary.value.days || []).reduce((sum, day) => sum + (day.focus_seconds || 0), 0) / 60);
});
const weekTargetMin = computed(() => preferences.weeklyTargetMinutes);
function pad(value: number): string {
  return String(value).padStart(2, "0");
}

function fmtMin(total: number): string {
  const minutes = ((Math.round(total) % 1440) + 1440) % 1440;
  return `${pad(Math.floor(minutes / 60))}:${pad(minutes % 60)}`;
}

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
        scheduleBase.value = nowMinutes.value;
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
    scheduleBase.value = nowMinutes.value;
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
      scheduleBase.value = nowMinutes.value;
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
        ;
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
    recentDocs.value = merged;
    if (db && capturedUid != null && campusItems.length) {
      void cacheDocumentCatalog(db, campusItems, capturedUid, capturedEpoch).catch(() => {});
    }
  } catch (err) {
    if (isNetworkError(err) && db) {
      const docs = await db.cached_documents.toArray();
      recentDocs.value = docs
        .map((d) => d.meta)
        .filter((m): m is LibraryDocument => Boolean(m))
        ;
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
  if(!draftTitle.value)draftMinutes.value=preferences.prefs.default_task_minutes||30
  draftDate.value=toBizDateISO()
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

  if(creating.value)return;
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

function onOnboardingClosed() {
  onboardingDismissed.value = true;
  void load(false);
  void loadRecent();
}


const mapPrefs=useCampusPreferences()
const route=useRoute()
const full=computed(()=>route.name==='campus')
const day=ref(typeof route.query.date==='string'&&/^\d{4}-\d\d-\d\d$/.test(route.query.date)?route.query.date:toBizDateISO())
const isToday=computed(()=>day.value===todayBizDate.value)
const days=computed(()=>Array.from({length:7},(_,i)=>addBizDays(day.value,i+1-bizWeekday1to7(day.value))))
const week=computed(()=>(preferences.prefs.current_term||preferences.prefs.term_start_monday)?computeDateWeekInfo(day.value,preferences.prefs.term_start_monday,preferences.calendar).weekNumber:null)
const courses=computed(()=>isToday.value?todayCourses.value:getDailyCourses({date:day.value,timetable:timetable.value,termStartMonday:preferences.prefs.term_start_monday,calendar:preferences.calendar,customPeriods:preferences.prefs.custom_period_times_json}))
const nextTodayCourse=computed(()=>isToday.value?courses.value.find(c=>c.hasClockTime&&c.endMinutes!>nowMinutes.value):undefined)
const selection=ref('')
const selected=computed(()=>courses.value.find(c=>c.key===selection.value)||nextTodayCourse.value||
  (isToday.value?courses.value.find(c=>!c.hasClockTime):courses.value[0]))
const details=ref<TimelineCourseBlock>()
const detailsOpen=computed({get:()=>!!details.value,set:v=>{if(!v)details.value=undefined}})
const linked=(c:TimelineCourseBlock)=>recentDocs.value.filter(d=>mapPrefs.materials['course:'+c.course_name]?.includes(d.id))
const readings=computed(()=>mapPrefs.reading.map(id=>recentDocs.value.find(d=>d.id===id)).filter((d):d is LibraryDocument=>!!d).slice(0,3))
const emptyTable=computed(()=>!timetable.value?.meetings?.length)
const place=computed(()=>resolvePlace(selected.value?.location))
const timeOf=(c:TimelineCourseBlock)=>c.hasClockTime?c.startTime?.slice(0,5)+' – '+c.endTime?.slice(0,5):c.sectionLabel
const dateLabel=computed(()=>Number(day.value.slice(5,7))+' 月 '+Number(day.value.slice(8))+' 日 · '+bizWeekdayLabel(day.value).replace('周','星期'))
const stateLabel=computed(()=>{
  const c=selected.value
  if(!c)return ''
  if(!c.hasClockTime)return '时间待定'
  if(c!==nextTodayCourse.value)return isToday.value&&c.endMinutes!<=nowMinutes.value?'已结束':'课程预览'
  const delta=c.startMinutes!-nowMinutes.value
  return delta<=0?'进行中':'下一节 · '+(delta>=60?Math.floor(delta/60)+' 小时 ':'')+(delta%60?delta%60+' 分钟':'')+'后'
})
const headline=computed(()=>{
  if(timetableStatus.value==='idle')return '正在读取课表'
  if(timetableStatus.value==='error')return '课表暂不可用'
  if(emptyTable.value)return zones[mapPrefs.remember&&mapPrefs.lastZone||mapPrefs.zone]
  if(!week.value)return '设置学期周次'
  if(isToday.value&&courses.value.length)return '今日课程已结束'
  return isToday.value?'今天没有课':'当天没有课'
})
function choose(c:TimelineCourseBlock){selection.value=c.key}
const library=(c:TimelineCourseBlock)=>({path:'/library',query:{course:c.course_name}})
const study=(c:TimelineCourseBlock)=>({path:'/assistant',query:{scope:'personal',q:'请结合我的学习资料，帮我预习《'+c.course_name+'》，列出关键概念和需要先读的章节。'}})
function expand(target?:string){
  details.value=undefined
  void router.push({path:'/campus',query:{place:target||place.value?.name,date:day.value,course:selected.value?.course_name}})
}
function readRoute(){
  if(!full.value)return
  const c=courses.value.find(v=>v.course_name===route.query.course&&(!route.query.location||v.location===route.query.location))
  if(c&&!selection.value)choose(c)
}
watch(courses,readRoute,{immediate:true})
watch(day,()=>selection.value='')
watch(full,v=>{if(!v)nextTick(()=>document.querySelector<HTMLButtonElement>('.open-campus')?.focus({preventScroll:true}))})
watch(()=>preferences.prefs.current_term,()=>{selection.value='';void loadTimetableIfConfigured()})
let clockTimer=0
function refreshCalendar(){void loadTimetableIfConfigured()}
onMounted(()=>{
  void load(true);void loadRecent();refreshCalendar()
  window.addEventListener('academics:changed',refreshCalendar)
  clockTimer=window.setInterval(()=>{
    const before=toBizDateISO(clockNow.value)
    clockNow.value=Date.now()
    if(before!==toBizDateISO()&&isToday.value){day.value=toBizDateISO();void load();refreshCalendar()}
  },15000)
})
onBeforeUnmount(()=>{clearInterval(clockTimer);clearTimeout(checkinBeamTimer);window.removeEventListener('academics:changed',refreshCalendar)})
</script>

<template>
<div class="day-page" :class="{mapping:full}">
  <header v-if="!full" class="day-heading">
    <div class="day-name"><h1 data-page-title>{{isToday?'今日':'日程'}}</h1>
      <span>{{dateLabel}} <template v-if="week"> · 第 {{week}} 教学周</template></span>
    </div>
    <div class="day-stats" v-if="todayCourses.length||slots.length||summary?.streak||focusToday">
      <span v-if="todayCourses.length">今日课程<b>{{todayCourses.length}} <small>节</small></b></span>
      <span v-if="slots.length">已完成<b>{{doneTasks.length}} <small>/ {{slots.length}}</small></b></span>
      <span v-if="summary?.streak">连续打卡<b>{{summary.streak}} <small>天</small></b></span>
      <span v-if="focusToday">今日专注<b>{{focusToday}} <small>分</small></b></span>
    </div>
    <div class="date-rail" v-lens>
      <button class="day-chip" title="上周" @click="day=addBizDays(day,-7)"><ChevronLeft :size="15"/></button>
      <button v-for="d in days" :key="d" class="day-chip" :aria-pressed="day===d" :aria-label="d" @click="day=d">
        <span>{{bizWeekdayLabel(d)}}　{{Number(d.slice(8))}}</span><i/>
      </button>
      <button class="day-chip" title="下周" @click="day=addBizDays(day,7)"><ChevronRight :size="15"/></button>
      <button v-if="!isToday" class="day-chip" @click="day=todayBizDate">今</button>
    </div>
  </header>
  <CampusScene :full="full" :courses="courses" :date="day" :selected="selected" :next="nextTodayCourse" @expand="expand" @choose="choose" @detail="details=$event">
    <article class="day-intro" :key="selected?.key||headline">
      <template v-if="selected">
        <strong class="day-eyebrow"><i/>{{stateLabel}}</strong>
        <h2>{{selected.course_name}}</h2>
        <p><Clock3 :size="17"/>{{timeOf(selected)}} <span v-if="selected.hasClockTime"> · {{selected.sectionLabel}}</span></p>
        <p><MapPin :size="17"/>{{place?zones[place.zone]+' · ':''}}{{selected.location||'地点待确认'}}</p>
        <div class="day-actions">
          <button v-if="place" class="day-button primary open-campus" @click="expand()">在地图中查看<ArrowUpRight :size="16"/></button>
          <RouterLink v-else class="day-button" to="/timetable">核对课表</RouterLink>
          <button class="day-button" @click="details=selected">课程详情</button>
          <RouterLink class="day-link" :to="study(selected)">课前预习</RouterLink>
        </div>
      </template>
      <template v-else>
        <strong class="day-eyebrow"><i/> 三维校园</strong>
        <h2>{{headline}}</h2>
        <p v-if="timetableStatus==='error'" data-testid="timetable-error-notice">课表加载失败</p>
          <p v-else>{{emptyTable?'导入课表后，在这里查看上课时间、教室和教学楼。':todoTasks[0]?'待办 · '+todoTasks[0].title:'可以浏览校园，或安排一段专注时间。'}}</p>
        <div class="day-actions">
          <button v-if="timetableStatus==='error'" class="day-button" :disabled="timetableRetrying" @click="retryTimetable">重试</button>
          <RouterLink v-else-if="emptyTable" class="day-button primary" to="/timetable?import=schedule"><Upload :size="16"/>导入课表</RouterLink>
          <RouterLink v-else-if="!week" class="day-button primary" to="/settings/term">学期设置</RouterLink>
          <RouterLink v-else class="day-button primary" to="/focus">开始专注</RouterLink>
          <button class="day-button open-campus" @click="expand()">浏览校园<ArrowUpRight :size="16"/></button>
        </div>
      </template>
    </article>
  </CampusScene>
  <template v-if="!full">
    <p v-if="error" role="alert">{{error}} <button class="day-link" @click="load(true)">重新加载</button></p>
    <p v-if="timetableStatus==='cache'">当前显示本机缓存的课表。</p>
    <div class="day-columns">
      <template v-for="m in mapPrefs.modules" :key="m">
      <section v-if="m==='课程'" class="day-group day-courses" data-testid="today-courses-kpi">
        <header><h2><CalendarDays/>{{isToday?'今日课表':'当日课表'}}</h2><RouterLink class="day-link" to="/timetable">周课表 <ChevronRight/></RouterLink></header>
        <button v-for="c in courses" :key="c.key" class="course-row" :aria-pressed="selected===c" @click="choose(c)">
          <time>{{c.startTime?.slice(0,5)||c.sectionLabel}}<small>{{c.endTime?.slice(0,5)||'时间待定'}}</small></time>
          <span>{{c.course_name}}<small>{{c.location||'地点待确认'}}</small></span><ChevronRight :size="15"/>
        </button>
        <div v-if="!courses.length" class="day-empty">
          <p v-if="timetableStatus==='error'" data-testid="timetable-error-notice">课表加载失败</p>
          <p v-else>{{emptyTable?'还没有课程安排':headline}}</p>
          <RouterLink class="day-link" :to="emptyTable?'/timetable?import=schedule':'/timetable'">{{emptyTable?'导入或补录课程':'查看本周安排'}} <ArrowUpRight/></RouterLink>
        </div>
      </section>
      <section v-if="m==='待办'" class="day-group day-tasks">
        <header><h2><ListChecks/>待办任务</h2><button title="新建任务" class="day-link" @click="openCreateDialog()"><Plus/>新建任务</button></header>
        <span class="sr-only" aria-live="polite">{{announce}}</span>
        <p v-if="loading">正在同步任务…</p>
        <div v-else-if="emptyDay&&!deadlines.length" class="day-empty">
          <p>今天还没有待办</p><button class="day-link" @click="openCreateDialog('deadline')">添加作业截止时间 <ArrowUpRight/></button>
        </div>
        <div v-for="s in slots" :key="s.task.id" class="task-line" :class="{checked:isChecked(s.task)}">
          <button :data-task-id="s.task.id" class="task-state" :aria-label="(isChecked(s.task)?'撤销完成':'完成')+s.task.title" :disabled="busyId===s.task.id" @click="toggle(s.task)"><Check v-if="isChecked(s.task)" :size="14"/></button>
          <div><b>{{s.task.title}}</b><small>{{s.isSuggested?'建议 ':''}}{{fmtMin(s.start)}} · {{s.task.estimated_minutes}} 分钟 {{s.conflicts.length?' · 与课程冲突':''}}</small></div>
          <button v-if="s.task.plan_id" class="day-link" @click="openTask(s.task)">计划</button>
          <button v-if="!isChecked(s.task)" class="day-link" title="专注此任务" @click="startTask(s.task)"><Timer/></button>
        </div>
        <div v-for="task in deadlines" :key="'d'+task.id" class="task-line">
          <button class="task-state" :aria-label="'切换完成状态 '+task.title" @click="toggle(task)"><Check v-if="isChecked(task)" :size="14"/></button>
          <div>{{task.title}}<small>{{formatDeadlineCountdown(task.due_at,clockNow).label}}</small></div>
        </div>
        <footer><RouterLink to="/plans">学习计划 <ChevronRight/></RouterLink><button class="day-link" @click="openCreateDialog('deadline')">添加截止事项</button></footer>
      </section>
      <section v-if="m==='学习'" class="day-group" data-testid="rail-focus-card">
        <header><h2><Timer/>学习与专注</h2><RouterLink class="day-link" to="/insights">记录 <ChevronRight/></RouterLink></header>
        <div class="study-bar"><RouterLink class="day-button primary" to="/focus"><Timer :size="16"/>{{focus.isActive?focus.remainingLabel:'开始专注'}}</RouterLink>
        <button class="day-button" data-testid="today-checkin-btn" :disabled="!!data?.checkin" @click="checkinOpen=true">{{data?.checkin?'已打卡':'今日打卡'}}</button></div>
        <div v-if="weekAvailable" class="micro-week" data-testid="today-week-chart" :class="{flash:checkinBeamKey}">
          <span>本周专注目标 {{Number((weekTargetMin/60).toFixed(1))}} 小时 · {{weekMinutes}} / {{weekTargetMin}} 分钟</span>
          <i v-for="d in weekChartBars" :key="d.date" :title="d.date+' · '+d.minutes+' 分钟'" :style="{'--pct':d.heightPct+'%'}"/>
          <small v-if="weekSummarySource==='cache'" class="tag-info" data-testid="week-summary-source-badge">本地缓存</small>
        </div>
        <div v-else data-testid="week-summary-unavailable"><span class="tag-warning" data-testid="week-summary-source-badge">— 周统计暂不可用</span> <button class="day-link" :disabled="weekRetrying" data-testid="week-summary-retry-btn" @click="retryWeekSummary">重试</button></div>
        <footer><span><BookOpen/>{{readings.length?'最近阅读':'学习资料'}}</span><RouterLink data-testid="rail-empty-upload-btn" class="day-link" to="/library?upload=1">添加资料 <Plus/></RouterLink></footer>
        <RouterLink v-for="d in readings" :key="d.id" class="reading" :to="'/library/'+d.id">{{d.title}}</RouterLink>
      </section>
      <section v-if="m==='常用地点'&&mapPrefs.favorites.length" class="day-group favorites">
        <header><h2><Star/>常用地点</h2></header>
        <button class="day-button" v-for="name in mapPrefs.favorites" :key="name" @click="expand(name)">{{name}}</button>
      </section>
      </template>
    </div>
    <OnboardingWizard v-if="showOnboarding&&!loading" embedded @done="onOnboardingClosed" @skip="onOnboardingClosed"/>
  </template>
  <el-dialog v-model="detailsOpen" title="课程详情" width="min(430px,94vw)" align-center>
    <div v-if="details" class="day-detail">
      <h2>{{details.course_name}}</h2>
      <p>{{dateLabel}} · {{timeOf(details)}}</p>
      <p>{{details.location||'地点待确认'}} {{details.teacher}}</p>
      <RouterLink v-for="d in linked(details)" :key="d.id" class="day-link" :to="'/library/'+d.id"><BookOpen/>{{d.title}}</RouterLink>
      <div class="day-actions"><RouterLink class="day-button" :to="library(details)">关联资料</RouterLink>
      <RouterLink class="day-button primary" :to="study(details)"><Sparkles :size="15"/>课前预习</RouterLink>
      <RouterLink class="day-link" to="/timetable">查看课表</RouterLink></div>
    </div>
  </el-dialog>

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
<style src="../campus/day.css"></style>
