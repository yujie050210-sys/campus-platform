<script setup lang="ts">
/**
 * 本周安排：7 列周视图，任务可拖拽改期。
 * 一次 GET /tasks?start=&end= 拉整周；拖拽直接 PATCH /tasks/{id}（带 expected_version）。
 * 请求失败必须显式报错并可重试，不允许把错误伪装成「这周没任务」。
 */
import { computed, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { getActivePinia } from "pinia";
import { ElMessage } from "element-plus";
import { ChevronLeft, ChevronRight, Clock, GripVertical, Inbox, RotateCcw, X } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import StatusTag from "../components/StatusTag.vue";
import { api, ApiError, newIdempotencyKey } from "../api/client";
import { fetchAcademicTimetable } from "../api/academics";
import type { AcademicTimetableResponse, Task } from "../api/types";
import { demoState, removeCapture } from "../mock/store";
import { usePreferences } from "../stores/preferences";
import { getActiveLocalDb, getActiveOfflineUserId, getRuntimeAuthEpoch } from "../offline/db";
import { isBrowserOnline, isNetworkError } from "../offline/network";
import {
  cacheTasksFromRest,
  getScheduleWeekLocal,
  getSnapshot,
  saveSnapshot,
  updateTaskLocal,
  type TaskViewModel,
} from "../offline/repository";
import { triggerPushDebounced } from "../offline/syncEngine";
import {
  addBizDays,
  bizWeekday1to7,
  bizWeekdayLabel,
  getDailyCourses,
  toBizDateISO,
  type TimelineCourseBlock,
} from "../utils/timeline";

const router = useRouter();
const preferences = getActivePinia() ? usePreferences() : null;

const offset = ref(0);
const loading = ref(true);
const error = ref("");
const byDate = ref<Record<string, Task[]>>({});
const backlog = ref<Task[]>([]);
const backlogOpen = ref(false);
const timetable = ref<AcademicTimetableResponse | null>(null);
const dragging = ref<Task | null>(null);
const draggingFromBacklog = ref(false);
const hoverDate = ref("");
const hoverBacklog = ref(false);

const mondayIso = computed(() => {
  const today = toBizDateISO();
  const dow = bizWeekday1to7(today); // 1..7
  return addBizDays(today, -(dow - 1) + offset.value * 7);
});

type Day = { date: string; label: string; day: number; isToday: boolean; weekday: number };

const days = computed<Day[]>(() => {
  const today = toBizDateISO();
  return Array.from({ length: 7 }, (_, index) => {
    const key = addBizDays(mondayIso.value, index);
    return {
      date: key,
      label: bizWeekdayLabel(key),
      day: Number(key.slice(8, 10)),
      isToday: key === today,
      weekday: index + 1,
    };
  });
});

function coursesOf(date: string): TimelineCourseBlock[] {
  if (!timetable.value) return [];
  return getDailyCourses({
    date,
    timetable: timetable.value,
    termStartMonday: preferences?.prefs.term_start_monday ?? null,
    calendar: preferences?.calendar ?? null,
    customPeriods: preferences?.prefs.custom_period_times_json ?? [],
  });
}

/** 课程色：同一门课（按课程名，与课表页同一算法）稳定落在 --c1…--c8 之一，不随列内位置变。 */
function courseColorVar(course: TimelineCourseBlock): string {
  let hash = 0;
  for (const ch of course.course_name) hash = (hash * 31 + ch.codePointAt(0)!) >>> 0;
  return `var(--c${(hash % 8) + 1})`;
}

/** 周数据按 scheduled_date 分组；拖拽成功/失败只改动这张映射。 */
function tasksOf(date: string): Task[] {
  return byDate.value[date] || [];
}

function detachTask(task: Task) {
  for (const list of Object.values(byDate.value)) {
    const index = list.findIndex((item) => item.id === task.id);
    if (index >= 0) list.splice(index, 1);
  }
}

function attachTask(task: Task, date: string) {
  const list = byDate.value[date] || (byDate.value[date] = []);
  list.push(task);
}

const capturesOf = (date: string) => demoState.captures.filter((item) => item.date === date);

function showEmpty(day: Day): boolean {
  return !tasksOf(day.date).length && !capturesOf(day.date).length;
}

const weekMinutes = computed(() =>
  days.value.reduce((sum, day) => sum + tasksOf(day.date).reduce((acc, task) => acc + task.estimated_minutes, 0), 0),
);

const weekTasks = computed(() => days.value.reduce((sum, day) => sum + tasksOf(day.date).length, 0));

const hasDraft = computed(() => demoState.captures.length > 0);

const rangeLabel = computed(() => {
  const start = days.value[0];
  const end = days.value[6];
  return `${start.date.slice(5)} — ${end.date.slice(5)}`;
});

let loadSeq = 0;

async function loadTimetableIfConfigured() {
  const term = preferences?.prefs.current_term?.trim() || "";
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

async function load() {
  const seq = ++loadSeq;
  loading.value = true;
  error.value = "";
  const week = days.value;
  const start = week[0].date;
  const end = week[6].date;
  const db = getActiveLocalDb();
  const groupItems = (items: Task[], nextBacklog: Task[] = []) => {
    const map: Record<string, Task[]> = {};
    for (const day of week) map[day.date] = [];
    for (const task of items) {
      if (!map[task.scheduled_date]) map[task.scheduled_date] = [];
      map[task.scheduled_date].push(task);
    }
    byDate.value = map;
    backlog.value = nextBacklog;
    if (nextBacklog.length > 0 && !backlogOpen.value) {
      backlogOpen.value = true;
    }
  };

  if (!isBrowserOnline()) {
    if (db) {
      try {
        const localWeek = await getScheduleWeekLocal(db, start, end);
        if (seq !== loadSeq) return;
        groupItems(localWeek.items, localWeek.backlog);
      } catch {
        if (seq === loadSeq) error.value = "加载失败：本地缓存不可用";
      }
    } else if (seq === loadSeq) {
      groupItems([], []);
    }
    if (seq === loadSeq) loading.value = false;
    void loadTimetableIfConfigured();
    return;
  }

  const capturedUid = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  try {
    const data = await api<{ items: Task[]; backlog?: Task[] }>(`/tasks?start=${start}&end=${end}`);
    if (seq !== loadSeq) return;
    const nextBacklog = Array.isArray(data.backlog) ? data.backlog : [];
    groupItems(data.items, nextBacklog);
    if (db && capturedUid != null) {
      const dedup = new Map<number, Task>();
      for (const t of [...data.items, ...nextBacklog]) {
        if (Number.isFinite(t.id) && t.id > 0) dedup.set(t.id, t);
      }
      void cacheTasksFromRest(db, Array.from(dedup.values()), capturedUid, capturedEpoch).catch(() => {});
    }
  } catch (err) {
    if (seq !== loadSeq) return;
    if (isNetworkError(err) && db) {
      const localWeek = await getScheduleWeekLocal(db, start, end);
      if (seq === loadSeq) groupItems(localWeek.items, localWeek.backlog);
    } else {
      const message = (err as ApiError).message || "请求失败";
      error.value = `加载失败：${message}`;
    }
  } finally {
    if (seq === loadSeq) loading.value = false;
  }
  void loadTimetableIfConfigured();
}

function onDragStart(event: DragEvent, task: Task, fromBacklog = false) {
  dragging.value = task;
  draggingFromBacklog.value = fromBacklog;
  event.dataTransfer?.setData("text/plain", String(task.id));
  if (event.dataTransfer) event.dataTransfer.effectAllowed = "move";
}

function removeFromBacklog(taskId: number) {
  const idx = backlog.value.findIndex((t) => t.id === taskId);
  if (idx >= 0) backlog.value.splice(idx, 1);
}

async function rescheduleTask(
  task: Task,
  targetDate: string,
  extraPatch: { planned_start_time?: string | null } = {},
) {
  const from = task.scheduled_date;
  const fromBacklog = backlog.value.some((b) => b.id === task.id);
  const version = task.version;
  detachTask(task);
  if (fromBacklog) removeFromBacklog(task.id);
  const optimistic: Task = {
    ...task,
    scheduled_date: targetDate,
    ...(extraPatch.planned_start_time !== undefined
      ? { planned_start_time: extraPatch.planned_start_time }
      : {}),
  };
  attachTask(optimistic, targetDate);

  const db = getActiveLocalDb();
  const taskKey = (task as TaskViewModel).client_uuid ?? task.id;
  const bodyPatch: Record<string, unknown> = {
    scheduled_date: targetDate,
    ...(extraPatch.planned_start_time !== undefined
      ? { planned_start_time: extraPatch.planned_start_time }
      : {}),
  };

  if (!isBrowserOnline() && db) {
    try {
      const updated = await updateTaskLocal(db, taskKey, bodyPatch as Partial<TaskViewModel>);
      triggerPushDebounced();
      detachTask(optimistic);
      attachTask(updated, updated.scheduled_date || targetDate);
    } catch {
      detachTask(optimistic);
      attachTask(task, from);
      if (fromBacklog) backlog.value.push(task);
      ElMessage.error("本地改期失败，已恢复原位");
    }
    return;
  }

  const capturedUid = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  try {
    const updated = await api<Task>(`/tasks/${task.id}`, {
      method: "PATCH",
      body: { ...bodyPatch, expected_version: version },
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    detachTask(optimistic);
    attachTask(updated, updated.scheduled_date || targetDate);
    if (db && capturedUid != null) {
      void cacheTasksFromRest(db, [updated], capturedUid, capturedEpoch).catch(() => {});
    }
  } catch (err) {
    if (isNetworkError(err) && db) {
      const updated = await updateTaskLocal(db, taskKey, bodyPatch as Partial<TaskViewModel>);
      triggerPushDebounced();
      detachTask(optimistic);
      attachTask(updated, updated.scheduled_date || targetDate);
      return;
    }
    const apiError = err as ApiError;
    if (apiError.code === "VERSION_CONFLICT" || apiError.status === 409) {
      ElMessage.warning("已被修改，已刷新");
      await load();
      return;
    }
    detachTask(optimistic);
    attachTask(task, from);
    if (fromBacklog) backlog.value.push(task);
    ElMessage.error(apiError.message || "改期失败，已恢复原位");
  }
}

async function onDrop(date: string) {
  const task = dragging.value;
  const fromPool = draggingFromBacklog.value;
  dragging.value = null;
  draggingFromBacklog.value = false;
  hoverDate.value = "";
  if (!task || (!fromPool && task.scheduled_date === date)) return;
  await rescheduleTask(task, date);
}

async function onDropToBacklog() {
  const task = dragging.value;
  dragging.value = null;
  draggingFromBacklog.value = false;
  hoverBacklog.value = false;
  if (!task || !task.planned_start_time) return;
  await rescheduleTask(task, task.scheduled_date, { planned_start_time: null });
  if (!backlog.value.some((b) => b.id === task.id)) {
    backlog.value.push({ ...task, planned_start_time: null });
  }
}

async function nudgeTaskDay(task: Task, deltaDays: number) {
  const target = addBizDays(task.scheduled_date, deltaDays);
  await rescheduleTask(task, target);
}

function onTaskKeydown(event: KeyboardEvent, task: Task) {
  if (event.key === "ArrowLeft") {
    event.preventDefault();
    void nudgeTaskDay(task, -1);
  } else if (event.key === "ArrowRight") {
    event.preventDefault();
    void nudgeTaskDay(task, 1);
  }
}

function shift(step: number) {
  offset.value += step;
}

/** 回到本周：已在本周时完全无操作；跨周只改 offset，由 watch 发起一次 load。 */
function goCurrentWeek() {
  if (offset.value === 0) return;
  offset.value = 0;
}

function resetDrafts() {
  demoState.captures = [];
}

watch(offset, () => {
  void load();
});
onMounted(load);
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        eyebrow="Week view"
        title="本周安排"
        subtitle="按天铺开任务，拖到别的日期即可改期。课程表已独立到「课表」页，这里只留任务与速记。"
      >
        <template #actions>
          <button class="btn btn-quiet btn-sm" type="button" @click="shift(-1)">
            <ChevronLeft :size="14" /> 上一周
          </button>
          <button class="btn btn-secondary btn-sm" type="button" @click="goCurrentWeek">
            <Clock :size="13" /> 回到本周
          </button>
          <button class="btn btn-quiet btn-sm" type="button" @click="shift(1)">
            下一周 <ChevronRight :size="14" />
          </button>
        </template>
      </PageHeader>

      <div class="strip">
        <span class="mono">{{ rangeLabel }}</span>
        <span class="strip__sep" />
        <span class="caption">{{ weekTasks }} 个任务</span>
        <span class="caption num">预计 {{ Math.floor(weekMinutes / 60) }} 小时 {{ weekMinutes % 60 }} 分钟</span>
        <span class="grow" />
        <button
          class="btn btn-quiet btn-sm"
          type="button"
          data-testid="toggle-backlog-btn"
          @click="backlogOpen = !backlogOpen"
        >
          <Inbox :size="12" /> 待排池 ({{ backlog.length }})
        </button>
        <span v-if="hasDraft" class="tag tag-warning">有本地草稿</span>
        <button v-if="hasDraft" class="btn btn-quiet btn-sm" type="button" @click="resetDrafts">
          <RotateCcw :size="12" /> 重置草稿
        </button>
      </div>

      <section
        v-if="!loading && !error && backlogOpen"
        class="backlog-panel"
        :class="{ 'is-drag': hoverBacklog }"
        data-testid="schedule-backlog-panel"
        @dragover.prevent="hoverBacklog = true"
        @dragleave="hoverBacklog = false"
        @drop.prevent="onDropToBacklog"
      >
        <header class="backlog-panel__head">
          <strong>待排任务池</strong>
          <span class="caption">逾期未完成与本周未定时任务；可拖入下方任意一天，或点击快捷排期。</span>
        </header>
        <div v-if="backlog.length" class="backlog-list">
          <div
            v-for="item in backlog"
            :key="`backlog-${item.id}`"
            class="backlog-item"
            draggable="true"
            data-testid="backlog-item"
            @dragstart="onDragStart($event, item, true)"
          >
            <GripVertical :size="12" class="task__grip" />
            <span class="backlog-item__title">{{ item.title }}</span>
            <span class="caption num">{{ item.estimated_minutes }}m</span>
            <span v-if="item.is_overdue" class="tag tag-danger">逾期</span>
            <button
              class="btn btn-quiet btn-xs"
              type="button"
              @click="rescheduleTask(item, days[0].date)"
            >
              排到周一
            </button>
          </div>
        </div>
        <p v-else class="caption">待排池为空，将日列中有时刻的任务拖到此处可清空时刻。</p>
      </section>

      <div v-if="error" class="banner" role="alert">
        <span>{{ error }}</span>
        <button class="btn btn-secondary btn-sm" type="button" @click="load()">重试</button>
      </div>

      <div v-if="loading" class="week">
        <div v-for="i in 7" :key="i" class="col">
          <div class="skeleton" style="height: 18px; margin-bottom: 12px" />
          <div class="skeleton" style="height: 64px; margin-bottom: 8px" />
          <div class="skeleton" style="height: 52px" />
        </div>
      </div>

      <div v-else-if="!error" class="week">
        <section
          v-for="day in days"
          :key="day.date"
          class="col"
          :class="{ 'is-drag': hoverDate === day.date, 'is-today': day.isToday }"
          @dragover.prevent="hoverDate = day.date"
          @dragleave="hoverDate = ''"
          @drop.prevent="onDrop(day.date)"
        >
          <header class="col__head">
            <span class="col__label">{{ day.label }}</span>
            <span class="col__day num">{{ day.day }}</span>
            <span v-if="day.isToday" class="tag tag-blue">今天</span>
          </header>

          <div class="col__body">
            <div v-if="coursesOf(day.date).length" class="col__courses" data-testid="day-course-summary">
              <span
                v-for="c in coursesOf(day.date)"
                :key="c.key"
                class="course-chip"
                :style="{ '--c': courseColorVar(c) }"
                :title="`${c.course_name} ${c.startTime ? c.startTime + '-' + c.endTime : c.sectionLabel}`"
              >
                {{ c.startTime || c.sectionLabel }} {{ c.course_name }}
              </span>
            </div>

            <article
              v-for="task in tasksOf(day.date)"
              :key="task.id"
              class="task"
              :class="{ done: task.status === 'done' }"
              draggable="true"
              tabindex="0"
              @dragstart="onDragStart($event, task, false)"
              @keydown="onTaskKeydown($event, task)"
            >
              <header class="task__head">
                <GripVertical :size="12" class="task__grip" />
                <span class="task__title">{{ task.title }}</span>
              </header>
              <div class="task__meta">
                <span v-if="task.planned_start_time" class="num">{{ task.planned_start_time.slice(0, 5) }}</span>
                <span class="num">{{ task.estimated_minutes }} 分钟</span>
                <span v-if="task.plan_title" class="task__plan">{{ task.plan_title }}</span>
              </div>
              <footer class="task__foot">
                <StatusTag :status="task.status" />
                <span v-if="task.is_overdue" class="tag tag-danger">逾期</span>
                <button
                  class="task__nudge"
                  type="button"
                  title="前移一天"
                  aria-label="前移一天"
                  @click.stop="nudgeTaskDay(task, -1)"
                >
                  ‹
                </button>
                <button
                  class="task__nudge"
                  type="button"
                  title="后移一天"
                  aria-label="后移一天"
                  @click.stop="nudgeTaskDay(task, 1)"
                >
                  ›
                </button>
                <button class="task__link" type="button" @click="router.push(`/plans/${task.plan_id || ''}`)">
                  查看
                </button>
              </footer>
            </article>

            <article v-for="capture in capturesOf(day.date)" :key="capture.id" class="capture">
              <header class="capture__head">
                <span class="capture__title">{{ capture.title }}</span>
                <button class="capture__x" type="button" aria-label="删除速记" @click="removeCapture(capture.id)">
                  <X :size="11" />
                </button>
              </header>
              <p class="caption num">
                {{ capture.clock || "未定时间" }} · {{ capture.minutes }} 分钟 · 速记
              </p>
            </article>

            <p v-if="showEmpty(day)" class="col__empty">拖任务到这里</p>
          </div>
        </section>
      </div>

      <p class="fine-print draft-note">
        拖拽会立即通过 <code>PATCH /tasks/{id}</code> 写回后端，并带 <code>expected_version</code> 做版本校验；
        若任务已被其他页面修改，会提示并刷新当周数据。
      </p>
    </div>
  </div>
</template>

<style scoped>
.strip {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  margin-bottom: 16px;
  border-radius: var(--r-md);
  background: var(--card);
  box-shadow: var(--shadow), inset 0 0 0 1px var(--card-edge), inset 0 1px 0 var(--card-line);
  flex-wrap: wrap;
}

.strip .mono {
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
}

.strip__sep {
  width: 1px;
  height: 14px;
  background: var(--line-2);
}

/* ---------- 七列周视图：每列一张卡，今日列换成强调浅底 ---------- */
.week {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: 10px;
  align-items: stretch;
  padding-bottom: 4px;
}

.col {
  min-width: 0;
  min-height: 320px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border-radius: var(--r-md);
  background: var(--card);
  box-shadow: var(--shadow), inset 0 0 0 1px var(--card-edge), inset 0 1px 0 var(--card-line);
  transition:
    background-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.col.is-today {
  background: var(--accent-soft);
  box-shadow: var(--shadow), inset 0 0 0 1.5px var(--accent-line);
}

.col.is-drag {
  background: color-mix(in srgb, var(--accent) 20%, transparent);
  box-shadow: var(--shadow), inset 0 0 0 1.5px var(--accent);
}

.col__head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 14px 10px;
  border-bottom: 1px solid var(--line);
}

.col__label {
  font-size: 13px;
  color: var(--ink-2);
}

.col__day {
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 18px;
  font-weight: 600;
  line-height: 1.2;
  color: var(--ink);
}

.col.is-today .col__label,
.col.is-today .col__day {
  color: var(--accent-deep);
}

.col__head .tag {
  margin-left: auto;
}

.col__body {
  flex: 1;
  min-width: 0;
  min-height: 268px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
}

.col__empty {
  margin: auto 0;
  padding: 12px 8px;
  border-radius: var(--r-sm);
  box-shadow: inset 0 0 0 1px var(--line-2);
  text-align: center;
  font-size: 12px;
  color: var(--ink-3);
}

/* 课程条：左侧课程色竖条 + 时间 + 课程名（课程色由模板按课程名算好，写在行内 --c 上） */
.col__courses {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-bottom: 2px;
}

.course-chip {
  --c: var(--accent);
  display: block;
  padding: 5px 8px 5px 11px;
  border-radius: var(--r-sm);
  background: color-mix(in srgb, var(--c) 16%, var(--card-solid));
  box-shadow: inset 3px 0 0 var(--c);
  font-size: 12px;
  line-height: 1.4;
  color: var(--ink-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 行内没有 --c 时的兜底（理论上不会走到）：固定用主色，而不是按位置轮换。 */

/* ---------- 任务卡 ---------- */
.task {
  min-width: 0;
  padding: 10px 10px 9px;
  border-radius: var(--r-sm);
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--line-2);
  cursor: grab;
  transition: box-shadow var(--dur-fast) var(--ease);
}

.task:hover {
  box-shadow: inset 0 0 0 1px var(--accent-line), var(--shadow);
}

.task:active {
  cursor: grabbing;
}

.task.done {
  opacity: 0.62;
}

.task.moved {
  box-shadow: inset 0 0 0 1px var(--warn);
}

.task__head {
  display: flex;
  align-items: flex-start;
  gap: 6px;
}

.task__grip {
  flex-shrink: 0;
  margin-top: 3px;
  color: var(--ink-4);
}

.task__title {
  font-size: 14px;
  font-weight: 550;
  line-height: 1.45;
  color: var(--ink);
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.task__meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 12px;
  color: var(--ink-3);
  white-space: nowrap;
  overflow: hidden;
}

.task__plan {
  font-family: var(--font);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task__foot {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
  flex-wrap: wrap;
}

.task__nudge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border: 0;
  border-radius: var(--r-sm);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  font-size: 13px;
  line-height: 1;
  color: var(--ink-3);
  transition:
    color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.task__nudge:hover {
  color: var(--ink);
  box-shadow: inset 0 0 0 1px var(--line-2);
}

.task__link {
  border: 0;
  background: transparent;
  margin-left: auto;
  padding: 0;
  font-size: 12px;
  color: var(--accent-deep);
}

.task__link:hover {
  color: var(--accent);
}

/* ---------- 速记草稿 ---------- */
.capture {
  min-width: 0;
  padding: 9px 10px;
  border-radius: var(--r-sm);
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
}

.capture__head {
  display: flex;
  align-items: flex-start;
  gap: 6px;
}

.capture__title {
  flex: 1;
  min-width: 0;
  font-size: 14px;
  font-weight: 550;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.capture .caption {
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.capture__x {
  display: flex;
  border: 0;
  background: transparent;
  padding: 2px;
  border-radius: var(--r-pill);
  color: var(--ink-3);
}

.capture__x:hover {
  color: var(--bad);
}

/* ---------- 待排池 ---------- */
.backlog-panel {
  margin-bottom: 14px;
  padding: 14px 16px;
  border-radius: var(--r-md);
  background: var(--card);
  box-shadow: var(--shadow), inset 0 0 0 1px var(--card-edge), inset 0 1px 0 var(--card-line);
  transition:
    background-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.backlog-panel.is-drag {
  background: var(--accent-soft);
  box-shadow: var(--shadow), inset 0 0 0 1.5px var(--accent);
}

.backlog-panel__head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}

.backlog-panel__head strong {
  font-size: 14.5px;
  font-weight: 650;
  color: var(--ink);
}

.backlog-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.backlog-item {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-height: 36px;
  padding: 6px 8px 6px 10px;
  border-radius: var(--r-pill);
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--line-2);
  font-size: 13px;
  cursor: grab;
}

.backlog-item__title {
  font-size: 14px;
  font-weight: 550;
  color: var(--ink);
}

.banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
  padding: 12px 16px;
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--bad) 14%, transparent);
  color: var(--bad);
  font-size: 13px;
}

.draft-note {
  margin-top: 16px;
  max-width: 720px;
}

.draft-note code {
  font-family: var(--font-mono);
  font-size: 12px;
  padding: 1px 5px;
  border-radius: 6px;
  background: var(--well);
}

@media (max-width: 1180px) {
  .week {
    grid-template-columns: repeat(7, minmax(168px, 1fr));
    overflow-x: auto;
  }
}
</style>
