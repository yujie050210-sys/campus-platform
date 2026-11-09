<script setup lang="ts">
/**
 * 本周安排：7 列周视图，任务可拖拽改期。
 * 拖拽结果先存本地草稿（demoState.moves），不写后端；
 * 后端接好后把 `reschedule` 换成 PATCH /tasks/{id} 即可。
 */
import { computed, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ChevronLeft, ChevronRight, Clock, GripVertical, MapPin, RotateCcw, X } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import StatusTag from "../components/StatusTag.vue";
import { api, ApiError } from "../api/client";
import type { Task } from "../api/types";
import { WEEK_COURSES } from "../mock/demo";
import { demoState, removeCapture, reschedule, weekdayLabel } from "../mock/store";

const router = useRouter();

const offset = ref(0);
const loading = ref(true);
const error = ref("");
const byDate = ref<Record<string, Task[]>>({});
const dragging = ref<Task | null>(null);
const hoverDate = ref("");

function iso(date: Date): string {
  const offsetMs = date.getTimezoneOffset() * 60000;
  return new Date(date.getTime() - offsetMs).toISOString().slice(0, 10);
}

const monday = computed(() => {
  const now = new Date();
  const shift = (now.getDay() + 6) % 7;
  const date = new Date(now);
  date.setDate(now.getDate() - shift + offset.value * 7);
  date.setHours(0, 0, 0, 0);
  return date;
});

type Day = { date: string; label: string; day: number; isToday: boolean; weekday: number };

const days = computed<Day[]>(() => {
  const today = iso(new Date());
  return Array.from({ length: 7 }, (_, index) => {
    const date = new Date(monday.value);
    date.setDate(monday.value.getDate() + index);
    const key = iso(date);
    return { date: key, label: weekdayLabel(key), day: date.getDate(), isToday: key === today, weekday: index + 1 };
  });
});

/** 把「本地改期」覆盖到任务上，展示时以覆盖结果为准。 */
function tasksOf(date: string): Task[] {
  const moved: Task[] = [];
  for (const [taskId, target] of Object.entries(demoState.moves)) {
    if (target !== date) continue;
    const found = Object.values(byDate.value)
      .flat()
      .find((task) => String(task.id) === taskId);
    if (found) moved.push(found);
  }
  const own = (byDate.value[date] || []).filter((task) => !demoState.moves[String(task.id)]);
  return [...own, ...moved];
}

function isMoved(task: Task): boolean {
  const target = demoState.moves[String(task.id)];
  return Boolean(target && target !== task.scheduled_date);
}

const capturesOf = (date: string) => demoState.captures.filter((item) => item.date === date);

const coursesOf = (weekday: number) => WEEK_COURSES.filter((item) => item.weekday === weekday);

function showEmpty(day: Day): boolean {
  return !tasksOf(day.date).length && !capturesOf(day.date).length && !coursesOf(day.weekday).length;
}

const weekMinutes = computed(() =>
  days.value.reduce((sum, day) => sum + tasksOf(day.date).reduce((acc, task) => acc + task.estimated_minutes, 0), 0),
);

const weekTasks = computed(() => days.value.reduce((sum, day) => sum + tasksOf(day.date).length, 0));

const hasDraft = computed(() => Object.keys(demoState.moves).length > 0 || demoState.captures.length > 0);

const rangeLabel = computed(() => {
  const start = days.value[0];
  const end = days.value[6];
  return `${start.date.slice(5)} — ${end.date.slice(5)}`;
});

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const results = await Promise.all(
      days.value.map((day) => api<{ items: Task[] }>(`/tasks?date=${day.date}`).catch(() => ({ items: [] }))),
    );
    const map: Record<string, Task[]> = {};
    days.value.forEach((day, index) => {
      map[day.date] = results[index].items;
    });
    byDate.value = map;
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    loading.value = false;
  }
}

function onDragStart(event: DragEvent, task: Task) {
  dragging.value = task;
  event.dataTransfer?.setData("text/plain", String(task.id));
  if (event.dataTransfer) event.dataTransfer.effectAllowed = "move";
}

function onDrop(date: string) {
  if (dragging.value) {
    reschedule(dragging.value.id, date);
    dragging.value = null;
    hoverDate.value = "";
  }
}

function shift(step: number) {
  offset.value += step;
  void load();
}

function resetDrafts() {
  demoState.moves = {};
  demoState.captures = [];
}

watch(offset, load);
onMounted(load);
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        eyebrow="Week view"
        title="本周安排"
        subtitle="按天铺开任务，拖到别的日期即可改期。拖拽结果先存在本地草稿，接口接好后自动同步。"
      >
        <template #actions>
          <button class="btn btn-quiet btn-sm" type="button" @click="shift(-1)">
            <ChevronLeft :size="14" /> 上一周
          </button>
          <button class="btn btn-secondary btn-sm" type="button" @click="offset = 0; load()">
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
        <span class="caption">{{ WEEK_COURSES.length }} 节课</span>
        <span class="grow" />
        <span v-if="hasDraft" class="tag tag-warning">有本地草稿</span>
        <button v-if="hasDraft" class="btn btn-quiet btn-sm" type="button" @click="resetDrafts">
          <RotateCcw :size="12" /> 重置草稿
        </button>
      </div>

      <p v-if="error" class="banner">{{ error }}</p>

      <div v-if="loading" class="week">
        <div v-for="i in 7" :key="i" class="col">
          <div class="skeleton" style="height: 18px; margin-bottom: 12px" />
          <div class="skeleton" style="height: 64px; margin-bottom: 8px" />
          <div class="skeleton" style="height: 52px" />
        </div>
      </div>

      <div v-else class="week">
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
            <article
              v-for="course in coursesOf(day.weekday)"
              :key="course.title + course.start"
              class="course"
            >
              <p class="course__time num">{{ course.start }}–{{ course.end }}</p>
              <p class="course__title">{{ course.title }}</p>
              <p class="course__place"><MapPin :size="10" /> {{ course.place }}</p>
            </article>

            <article
              v-for="task in tasksOf(day.date)"
              :key="task.id"
              class="task"
              :class="{ done: task.status === 'done', moved: isMoved(task) }"
              draggable="true"
              @dragstart="onDragStart($event, task)"
            >
              <header class="task__head">
                <GripVertical :size="12" class="task__grip" />
                <span class="task__title">{{ task.title }}</span>
              </header>
              <div class="task__meta">
                <span class="num">{{ task.estimated_minutes }} 分钟</span>
                <span v-if="task.plan_title" class="task__plan">{{ task.plan_title }}</span>
              </div>
              <footer class="task__foot">
                <StatusTag :status="task.status" />
                <span v-if="task.is_overdue" class="tag tag-danger">逾期</span>
                <span v-if="isMoved(task)" class="tag tag-warning">本地草稿</span>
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
        拖拽只改变本机展示。恢复真实写入需要后端提供「一次改期 + 版本校验」的接口，届时把本地草稿换成
        <code>PATCH /tasks/{id}</code> 即可，页面结构不用动。
      </p>
    </div>
  </div>
</template>

<style scoped>
.strip {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 12px 16px;
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-md);
  background: var(--color-card);
  margin-bottom: 16px;
  flex-wrap: wrap;
}

.strip__sep {
  width: 1px;
  height: 14px;
  background: var(--color-hairline);
}

.week {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: 8px;
  align-items: stretch;
  padding-bottom: 4px;
}

.col {
  border: 1px solid var(--v4-glass-stroke);
  border-radius: 14px;
  background: var(--v4-glass-weak);
  box-shadow: 0 6px 16px rgba(43, 82, 117, 0.06);
  min-height: 320px;
  min-width: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  transition: border-color var(--dur-fast) var(--ease-standard), background-color var(--dur-fast) var(--ease-standard);
}

.col.is-today {
  border-color: var(--v4-accent-line);
  background: rgba(255, 255, 255, 0.52);
}

.col.is-drag {
  background: var(--v4-accent-soft);
  border-color: var(--v4-accent-line);
}

.col__head {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 9px 11px;
  border-bottom: 1px solid var(--color-divider);
  background: var(--color-card);
  border-radius: var(--radius-md) var(--radius-md) 0 0;
}

.col__label {
  font-size: 12px;
  color: var(--color-muted);
}

.col__day {
  font-size: 15px;
  font-weight: 600;
}

.col__head .tag {
  margin-left: auto;
  font-size: 10px;
}

.col__empty {
  margin: auto 0;
  text-align: center;
  font-size: 11px;
  color: var(--color-muted);
  border: 1px dashed var(--color-hairline);
  border-radius: 8px;
  padding: 10px 6px;
}

.col__empty {
  margin: auto 0;
  text-align: center;
  font-size: 11px;
  color: var(--color-muted);
  border: 1px dashed var(--color-hairline);
  border-radius: 8px;
  padding: 10px 6px;
}

.col__body {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 8px;
  min-height: 268px;
  flex: 1;
  min-width: 0;
}

.course {
  border-left: 2px solid var(--v4-accent-line);
  padding: 6px 7px;
  background: rgba(47, 114, 200, 0.06);
  border-radius: 0 7px 7px 0;
  min-width: 0;
}

.course__time {
  font-size: 10px;
  color: var(--color-muted);
}

.course__title {
  font-size: 11px;
  font-weight: 600;
  margin-top: 2px;
  line-height: 1.4;
}

.course__place {
  display: flex;
  align-items: center;
  gap: 3px;
  font-size: 10px;
  color: var(--color-muted);
  margin-top: 2px;
}

.task {
  border: 1px solid rgba(255, 255, 255, 0.72);
  border-radius: 9px;
  background: rgba(255, 255, 255, 0.5);
  padding: 7px 8px;
  min-width: 0;
  cursor: grab;
  transition: transform 120ms var(--ease), box-shadow 120ms var(--ease);
}

.task:hover {
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.08);
}

.task:active {
  cursor: grabbing;
  transform: scale(0.98);
}

.task.done {
  opacity: 0.6;
}

.task.moved {
  border-style: dashed;
  border-color: var(--color-warning);
}

.task__head {
  display: flex;
  align-items: flex-start;
  gap: 4px;
}

.task__grip {
  color: var(--color-chip);
  flex-shrink: 0;
  margin-top: 2px;
}

.task__title {
  font-size: 12px;
  line-height: 1.45;
  color: var(--color-ink);
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.task__meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 4px;
  font-size: 10px;
  color: var(--color-muted);
  white-space: nowrap;
  overflow: hidden;
}

.task__plan {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task__foot {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-top: 6px;
  flex-wrap: wrap;
}

.task__foot .tag {
  font-size: 10px;
  padding: 1px 5px;
}

.task__link {
  border: 0;
  background: transparent;
  font-size: 10px;
  color: var(--color-primary);
  padding: 0;
  margin-left: auto;
}

.capture {
  border: 1px dashed var(--color-primary);
  border-radius: 8px;
  padding: 6px 8px;
  min-width: 0;
  background: var(--color-info-bg);
}

.capture__head {
  display: flex;
  align-items: flex-start;
  gap: 4px;
}

.capture__title {
  font-size: 12px;
  color: var(--color-ink);
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.capture .caption {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.capture__x {
  border: 0;
  background: transparent;
  color: var(--color-muted);
  padding: 0;
  display: flex;
}

.banner {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  border-radius: var(--radius-md);
  padding: 12px 16px;
  font-size: 13px;
  margin-bottom: 16px;
}

.draft-note {
  margin-top: 16px;
  max-width: 720px;
}

.draft-note code {
  font-family: var(--font-mono);
  font-size: 11px;
  background: var(--color-parchment);
  padding: 1px 4px;
  border-radius: 4px;
}

@media (max-width: 1180px) {
  .week {
    grid-template-columns: repeat(7, minmax(150px, 1fr));
    overflow-x: auto;
  }
}
</style>

<style scoped>
/* 深色场景：今日列不能再用白色底，否则浅字压浅底 */
:root[data-theme="dark"] .col {
  background: rgba(255, 255, 255, 0.02);
  border-color: rgba(255, 255, 255, 0.16);
  box-shadow: 0 10px 28px rgba(0, 0, 0, 0.40);
}

:root[data-theme="dark"] .col.is-today {
  background: rgba(79, 148, 242, 0.10);
  border-color: rgba(79, 148, 242, 0.38);
}

:root[data-theme="dark"] .col__head {
  background: transparent;
  border-bottom-color: rgba(255, 255, 255, 0.07);
}

:root[data-theme="dark"] .col__label {
  color: #98a2ac;
}

:root[data-theme="dark"] .col__day {
  color: var(--v4-ink);
}

:root[data-theme="dark"] .course {
  background: rgba(255, 255, 255, 0.05);
  border-left-color: rgba(79, 148, 242, 0.40);
}

:root[data-theme="dark"] .course__time,
:root[data-theme="dark"] .course__place {
  color: #7c8794;
}

:root[data-theme="dark"] .course__title {
  color: var(--v4-ink);
}

:root[data-theme="dark"] .task {
  background: rgba(255, 255, 255, 0.04);
  border-color: rgba(255, 255, 255, 0.12);
}

:root[data-theme="dark"] .task__grip {
  color: #59646f;
}

:root[data-theme="dark"] .task__title {
  color: var(--v4-ink);
}

:root[data-theme="dark"] .task__meta {
  color: #7c8794;
}

:root[data-theme="dark"] .capture {
  background: rgba(79, 148, 242, 0.08);
  border-color: rgba(79, 148, 242, 0.35);
}

:root[data-theme="dark"] .col__empty {
  border-color: rgba(255, 255, 255, 0.10);
  color: #7c8794;
}
</style>
