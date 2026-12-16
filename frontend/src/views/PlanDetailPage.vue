<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { ArrowLeft, Check, Plus } from "lucide-vue-next";
import StatusTag from "../components/StatusTag.vue";
import EmptyState from "../components/EmptyState.vue";
import ConfirmButton from "../components/ConfirmButton.vue";
import { api, ApiError, newIdempotencyKey } from "../api/client";
import type { Plan, Task } from "../api/types";
import { getActiveLocalDb, getActiveOfflineUserId, getRuntimeAuthEpoch } from "../offline/db";
import { isBrowserOnline, isNetworkError } from "../offline/network";
import {
  archiveTaskLocal,
  cachePlansFromRest,
  cacheTasksFromRest,
  createTaskLocal,
  deletePlanLocal,
  getPlanDetailLocal,
  toggleTaskLocal,
  updatePlanLocal,
  updateTaskLocal,
  type TaskViewModel,
} from "../offline/repository";
import { triggerPushDebounced } from "../offline/syncEngine";

const route = useRoute();
const router = useRouter();
const plan = ref<Plan | null>(null);

const planCode = computed(() => {
  const title = plan.value?.title || "";
  const head = title.includes("数学")
    ? "M"
    : title.includes("英语")
      ? "E"
      : /数据|计算机|程序|算法/.test(title)
        ? "C"
        : "L";
  return `${head}${String(Math.abs(plan.value?.id || 1)).padStart(2, "0")}`;
});
const groups = ref<{ date: string; tasks: Task[] }[]>([]);
const loading = ref(true);
const error = ref("");
const newTitle = ref("");
const newDate = ref("");
const adding = ref(false);
const editing = ref<number | null>(null);
const editDate = ref("");
const editClock = ref("");
const busyId = ref<number | null>(null);
const deletingPlan = ref(false);
/** 勾选完成后的一次性播报 */
const announce = ref("");
/** 进度条：首帧 0 → 数据到达后 400ms 长到目标值 */
const barReady = ref(false);

const planParam = computed(() => String(route.params.id || ""));
const planId = computed(() => Number(route.params.id));
const progress = computed(() =>
  plan.value && plan.value.task_total ? Math.round((plan.value.task_done / plan.value.task_total) * 100) : 0,
);

async function load(showSkeleton = false) {
  // loading 只服务首屏：勾选 / 归档 / 改期后走静默刷新，不要整页闪骨架
  if (showSkeleton) loading.value = true;
  error.value = "";
  const db = getActiveLocalDb();
  const isLocalParam = planParam.value.startsWith("local:") || Number(planParam.value) < 0;

  if ((!isBrowserOnline() || isLocalParam) && db) {
    try {
      const data = await getPlanDetailLocal(db, planParam.value);
      if (!data) {
        error.value = "未找到对应学习计划";
      } else {
        plan.value = data.plan;
        groups.value = data.groups;
        newDate.value = data.plan.start_date;
      }
    } catch {
      error.value = "读取本地学习计划失败";
    } finally {
      loading.value = false;
    }
    await nextTick();
    const bar = document.querySelector<HTMLElement>(".progress-bar");
    if (bar) void bar.offsetWidth;
    barReady.value = true;
    return;
  }

  const capturedUid = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  try {
    const data = await api<{ plan: Plan; groups: { date: string; tasks: Task[] }[] }>(`/plans/${planId.value}`);
    plan.value = data.plan;
    groups.value = data.groups;
    newDate.value = data.plan.start_date;
    if (db && capturedUid != null) {
      void cachePlansFromRest(db, [data.plan], capturedUid, capturedEpoch).catch(() => {});
      void cacheTasksFromRest(
        db,
        data.groups.flatMap((g) => g.tasks),
        capturedUid,
        capturedEpoch,
      ).catch(() => {});
    }
  } catch (err) {
    if (isNetworkError(err) && db) {
      const data = await getPlanDetailLocal(db, planParam.value);
      if (data) {
        plan.value = data.plan;
        groups.value = data.groups;
        newDate.value = data.plan.start_date;
      } else {
        error.value = (err as ApiError).message;
      }
    } else {
      error.value = (err as ApiError).message;
    }
  } finally {
    loading.value = false;
  }
  await nextTick();
  // 强制一次样式计算：保证 scaleX(0) → scaleX(p) 有过渡起点
  const bar = document.querySelector<HTMLElement>(".progress-bar");
  if (bar) void bar.offsetWidth;
  barReady.value = true;
}

async function finalizeToggleFocus(task: Task, willDone: boolean) {
  task.status = willDone ? "done" : "todo";
  await load(false);
  busyId.value = null;
  await nextTick();
  const el = document.querySelector<HTMLElement>(`[data-task-id="${task.id}"]`);
  if (el) {
    el.focus({ preventScroll: true });
  } else {
    const label = document.querySelector<HTMLElement>("[data-day-label]");
    if (label) {
      label.tabIndex = -1;
      label.focus({ preventScroll: true });
    }
  }
  announce.value = willDone ? `已把「${task.title}」标记完成` : `已撤销「${task.title}」的完成状态`;
}

async function toggle(task: Task) {
  // 不用 disabled 属性：disabled 会让浏览器立刻 blur，勾选后焦点就掉了
  if (busyId.value === task.id) return;
  busyId.value = task.id;
  const willDone = task.status !== "done";
  const db = getActiveLocalDb();
  const taskKey = (task as TaskViewModel).client_uuid ?? task.id;
  if ((!isBrowserOnline() || task.id < 0) && db) {
    try {
      await toggleTaskLocal(db, taskKey);
      triggerPushDebounced();
      await finalizeToggleFocus(task, willDone);
    } catch {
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
    await finalizeToggleFocus(task, willDone);
  } catch (err) {
    if (isNetworkError(err) && db) {
      await toggleTaskLocal(db, taskKey);
      triggerPushDebounced();
      await finalizeToggleFocus(task, willDone);
      return;
    }
    const apiError = err as ApiError;
    ElMessage.error(apiError.code === "VERSION_CONFLICT" ? "已被修改，已刷新" : apiError.message);
    await load(false);
  } finally {
    busyId.value = null;
  }
}

async function archive(task: Task) {
  const db = getActiveLocalDb();
  const taskKey = (task as TaskViewModel).client_uuid ?? task.id;
  if ((!isBrowserOnline() || task.id < 0) && db) {
    await archiveTaskLocal(db, taskKey);
    triggerPushDebounced();
    ElMessage.success("任务已归档（离线）");
    await load(false);
    return;
  }
  try {
    await api(`/tasks/${task.id}/archive`, {
      method: "POST",
      body: { expected_version: task.version },
    });
    ElMessage.success("任务已归档");
    await load(false);
  } catch (err) {
    if (isNetworkError(err) && db) {
      await archiveTaskLocal(db, taskKey);
      triggerPushDebounced();
      ElMessage.success("任务已归档（离线）");
      await load(false);
      return;
    }
    const apiError = err as ApiError;
    ElMessage.error(apiError.code === "VERSION_CONFLICT" ? "已被修改，已刷新" : apiError.message);
    await load(false);
  }
}

function startEdit(task: Task) {
  editing.value = task.id;
  editDate.value = task.scheduled_date;
  editClock.value = task.planned_start_time ? task.planned_start_time.slice(0, 5) : "";
}

async function saveDate(task: Task) {
  const db = getActiveLocalDb();
  const taskKey = (task as TaskViewModel).client_uuid ?? task.id;
  if ((!isBrowserOnline() || task.id < 0) && db) {
    await updateTaskLocal(db, taskKey, {
      scheduled_date: editDate.value,
      planned_start_time: editClock.value || null,
    });
    triggerPushDebounced();
    editing.value = null;
    ElMessage.success("已改期（离线），统计会按新日期反映");
    await load(false);
    return;
  }
  try {
    await api(`/tasks/${task.id}`, {
      method: "PATCH",
      body: {
        scheduled_date: editDate.value,
        planned_start_time: editClock.value || null,
        expected_version: task.version,
      },
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    editing.value = null;
    ElMessage.success("已改期，统计会按新日期反映");
    await load(false);
  } catch (err) {
    if (isNetworkError(err) && db) {
      await updateTaskLocal(db, taskKey, {
        scheduled_date: editDate.value,
        planned_start_time: editClock.value || null,
      });
      triggerPushDebounced();
      editing.value = null;
      ElMessage.success("已改期（离线），统计会按新日期反映");
      await load(false);
      return;
    }
    const apiError = err as ApiError;
    ElMessage.error(apiError.code === "VERSION_CONFLICT" ? "已被修改，已刷新" : apiError.message);
    await load(false);
  }
}

async function addTask() {
  if (!newTitle.value.trim()) return;
  adding.value = true;
  const db = getActiveLocalDb();
  const planExt = plan.value as (Plan & { client_uuid?: string }) | null;
  if ((!isBrowserOnline() || planParam.value.startsWith("local:") || (plan.value && plan.value.id < 0)) && db) {
    try {
      await createTaskLocal(db, {
        title: newTitle.value,
        plan_client_uuid: planExt?.client_uuid,
        plan_id: plan.value?.id ?? planParam.value,
        scheduled_date: newDate.value || plan.value?.start_date,
        estimated_minutes: 30,
      });
      triggerPushDebounced();
      newTitle.value = "";
      await load(false);
    } catch {
      ElMessage.error("本地添加任务失败");
    } finally {
      adding.value = false;
    }
    return;
  }
  try {
    await api("/tasks", {
      method: "POST",
      body: {
        title: newTitle.value,
        plan_id: planId.value,
        scheduled_date: newDate.value || plan.value?.start_date,
        estimated_minutes: 30,
      },
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    newTitle.value = "";
    await load(false);
  } catch (err) {
    if (isNetworkError(err) && db) {
      await createTaskLocal(db, {
        title: newTitle.value,
        plan_client_uuid: planExt?.client_uuid,
        plan_id: plan.value?.id ?? planParam.value,
        scheduled_date: newDate.value || plan.value?.start_date,
        estimated_minutes: 30,
      });
      triggerPushDebounced();
      newTitle.value = "";
      await load(false);
    } else {
      ElMessage.error((err as ApiError).message);
    }
  } finally {
    adding.value = false;
  }
}

async function archivePlan() {
  if (!plan.value) return;
  const db = getActiveLocalDb();
  const planExt = plan.value as Plan & { client_uuid?: string };
  if ((!isBrowserOnline() || plan.value.id < 0) && db) {
    await updatePlanLocal(db, planExt.client_uuid ?? planParam.value, { status: "archived" });
    triggerPushDebounced();
    ElMessage.success("计划已归档（离线）");
    await load(false);
    return;
  }
  try {
    await api(`/plans/${planId.value}`, {
      method: "PATCH",
      body: { status: "archived", expected_version: plan.value.version },
    });
    ElMessage.success("计划已归档");
    await load(false);
  } catch (err) {
    if (isNetworkError(err) && db) {
      await updatePlanLocal(db, planExt.client_uuid ?? planParam.value, { status: "archived" });
      triggerPushDebounced();
      ElMessage.success("计划已归档（离线）");
      await load(false);
      return;
    }
    const apiError = err as ApiError;
    ElMessage.error(apiError.code === "VERSION_CONFLICT" ? "已被修改，已刷新" : apiError.message);
    await load(false);
  }
}

async function deletePlan() {
  if (!plan.value || deletingPlan.value) return;
  deletingPlan.value = true;
  const db = getActiveLocalDb();
  const planExt = plan.value as Plan & { client_uuid?: string };
  if ((!isBrowserOnline() || plan.value.id < 0) && db) {
    try {
      await deletePlanLocal(db, planExt.client_uuid ?? planParam.value);
      triggerPushDebounced();
      ElMessage.success("计划已删除，任务已保留（离线）");
      await router.push("/plans");
    } catch {
      ElMessage.error("本地删除计划失败");
    } finally {
      deletingPlan.value = false;
    }
    return;
  }
  try {
    await api(`/plans/${planId.value}`, {
      method: "DELETE",
      body: { expected_version: plan.value.version },
    });
    ElMessage.success("计划已删除，任务已保留");
    await router.push("/plans");
  } catch (err) {
    if (isNetworkError(err) && db) {
      await deletePlanLocal(db, planExt.client_uuid ?? planParam.value);
      triggerPushDebounced();
      ElMessage.success("计划已删除，任务已保留（离线）");
      await router.push("/plans");
      return;
    }
    const apiError = err as ApiError;
    if (apiError.code === "VERSION_CONFLICT" || apiError.status === 409) {
      ElMessage.warning("已被修改，已刷新");
      await load(false);
    } else {
      ElMessage.error(apiError.message);
    }
  } finally {
    deletingPlan.value = false;
  }
}

onMounted(() => load(true));
</script>

<template>
  <div class="page">
    <div class="container">
      <button class="back" type="button" @click="router.push('/plans')">
        <ArrowLeft :size="14" /> 返回计划列表
      </button>

      <p v-if="error" class="error-banner">{{ error }}</p>
      <p class="sr-only" role="status" aria-live="polite">{{ announce }}</p>
      <div v-if="loading" class="skeleton" style="height: 200px" />

      <template v-else-if="plan">
        <header class="plan-head">
          <div>
            <p class="eyebrow">学习计划 · Learning plan</p>
            <div class="plan-title-row">
              <span class="plan-code">{{ planCode }}</span>
              <h1 data-page-title>{{ plan.title }}</h1>
            </div>
            <p v-if="plan.goal" class="goal">{{ plan.goal }}</p>
            <div class="meta-row">
              <span class="caption num">{{ plan.start_date }} → {{ plan.end_date }}</span>
              <span class="caption num">每天 {{ plan.daily_minutes }} 分钟</span>
              <span class="caption">{{ plan.task_done }} / {{ plan.task_total }} 个任务完成</span>
              <StatusTag :status="plan.status" />
            </div>
          </div>
          <div class="head-actions">
            <ConfirmButton
              v-if="plan.status !== 'archived'"
              class="btn btn-quiet btn-sm"
              label="归档计划"
              @confirm="archivePlan"
            />
            <ConfirmButton
              class="btn btn-quiet btn-sm"
              label="删除计划"
              confirm-label="确认删除？任务保留"
              :disabled="deletingPlan"
              @confirm="deletePlan"
            />
          </div>
        </header>

        <div class="progress-bar" :class="{ 'is-ready': barReady }">
          <span :style="{ '--p': String(progress / 100) }" />
        </div>

        <div class="add-row card">
          <input v-model="newTitle" class="input" placeholder="添加一条任务到该计划" @keyup.enter="addTask" />
          <input v-model="newDate" class="input date" type="date" />
          <button class="btn btn-primary btn-sm" type="button" :disabled="adding" @click="addTask">
            <Plus :size="13" /> 添加
          </button>
        </div>

        <EmptyState v-if="!groups.length" title="这个计划还没有任务" description="添加第一条任务后，它会出现在对应日期的今日任务里。" />

        <div v-else class="stack">
          <section v-for="group in groups" :key="group.date" class="day-group">
            <h2 class="day-label num" data-day-label>{{ group.date }}</h2>
            <div class="card day-card">
              <div v-for="task in group.tasks" :key="task.id" class="task-row">
                <button
                  class="check"
                  :class="{ checked: task.status === 'done' }"
                  type="button"
                  :aria-pressed="task.status === 'done'"
                  :aria-label="`完成 ${task.title}`"
                  :aria-disabled="busyId === task.id ? 'true' : undefined"
                  :data-task-id="task.id"
                  @click="toggle(task)"
                >
                  <Check :size="12" />
                </button>
                <div class="grow">
                  <p class="task-title" :class="{ done: task.status === 'done' }">{{ task.title }}</p>
                  <div class="task-meta">
                    <StatusTag :status="task.status" />
                    <span v-if="task.planned_start_time" class="caption num">{{ task.planned_start_time.slice(0, 5) }}</span>
                    <span class="caption num">预计 {{ task.estimated_minutes }} 分钟</span>
                    <span v-if="task.is_overdue" class="tag tag-danger">已逾期</span>
                    <span v-if="task.priority === 'high'" class="tag tag-warning">优先</span>
                  </div>
                </div>
                <div v-if="editing === task.id" class="reschedule">
                  <input v-model="editDate" class="input" type="date" />
                  <input v-model="editClock" class="input time" type="time" aria-label="计划开始时刻" />
                  <button class="btn btn-sm btn-primary" type="button" @click="saveDate(task)">保存</button>
                  <button class="btn btn-sm" type="button" @click="editing = null">取消</button>
                </div>
                <div v-else class="task-actions">
                  <button class="btn btn-sm" type="button" @click="startEdit(task)">改期</button>
                  <ConfirmButton
                    v-if="task.status !== 'archived'"
                    class="btn btn-sm"
                    label="归档"
                    :disabled="busyId === task.id"
                    @confirm="archive(task)"
                  />
                </div>
              </div>
            </div>
          </section>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.back {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 12px;
  padding: 6px 10px 6px 8px;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--ink-2);
  font-size: 12.5px;
  font-weight: 550;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.back:hover {
  color: var(--accent-deep);
  background: var(--well);
}

/* ---------- 计划头 ---------- */
.plan-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 24px;
  flex-wrap: wrap;
}

.eyebrow {
  font-size: 11.5px;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--ink-3);
  margin-bottom: 8px;
}

.plan-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.plan-code {
  flex: 0 0 auto;
  min-width: 36px;
  height: 26px;
  padding: 0 8px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 8px;
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  color: var(--accent-deep);
  font-family: var(--num);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.02em;
}

h1 {
  font-family: var(--font-display);
  font-size: 22px;
  font-weight: 700;
  letter-spacing: -0.01em;
  line-height: 1.25;
  color: var(--ink);
}

.goal {
  margin-top: 8px;
  max-width: 640px;
  font-size: 13.5px;
  line-height: 1.65;
  color: var(--ink-2);
}

.meta-row {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 12px;
  flex-wrap: wrap;
}

.meta-row .caption {
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 12.5px;
}

/* 进度条：首帧 scaleX(0)，数据到达后长到目标值（由脚本加 .is-ready） */
.progress-bar {
  height: 8px;
  margin: 18px 0 18px;
  border-radius: var(--r-pill);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  overflow: hidden;
}

.progress-bar span {
  display: block;
  height: 100%;
  width: 100%;
  min-width: 8px;
  border-radius: var(--r-pill);
  background: var(--accent-grad);
  transform-origin: left center;
  transform: scaleX(0);
  transition: transform var(--dur-slow) var(--ease);
}

.progress-bar.is-ready span {
  transform: scaleX(var(--p, 0));
}

.add-row {
  display: flex;
  gap: 8px;
  padding: 12px;
  margin-bottom: 18px;
}

.add-row .date {
  width: 168px;
  flex: 0 0 168px;
}

/* ---------- 按天分组 ---------- */
.day-group {
  margin-bottom: 12px;
}

.day-label {
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-2);
  letter-spacing: 0.02em;
  margin-bottom: 8px;
}

.day-card {
  padding: 4px 16px;
}

.task-row {
  display: flex;
  align-items: center;
  gap: 14px;
  min-height: 52px;
  padding: 10px 0;
  border-top: 1px solid var(--line);
}

.task-row:first-child {
  border-top: 0;
}

/* 22px 圆角勾选框：已勾选是普通 CSS 终态（强调实底 + 深色勾），不靠 keyframes */
.check {
  width: 22px;
  height: 22px;
  flex: 0 0 22px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: 8px;
  background: transparent;
  box-shadow: inset 0 0 0 1.5px var(--line-2);
  color: transparent;
  transition:
    background-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

.check svg {
  opacity: 0;
  transition: opacity var(--dur-fast) var(--ease);
}

.check.checked svg {
  opacity: 1;
}

@media (hover: hover) {
  .check:hover {
    box-shadow: inset 0 0 0 1.5px var(--accent);
    color: var(--accent);
  }
}

.check.checked {
  background: var(--accent);
  box-shadow: none;
  color: var(--accent-ink);
}

.task-title {
  font-size: 14px;
  font-weight: 550;
  line-height: 1.5;
  color: var(--ink);
}

.task-title.done {
  color: var(--ink-3);
  text-decoration: line-through;
  text-decoration-color: var(--ink-4);
}

.task-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 4px;
  flex-wrap: wrap;
}

.task-actions {
  display: flex;
  gap: 4px;
}

.reschedule {
  display: flex;
  align-items: center;
  gap: 6px;
}

.reschedule .input {
  width: 150px;
}

.reschedule .input.time {
  width: 110px;
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.error-banner {
  margin-bottom: 16px;
  padding: 12px 16px;
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--bad) 14%, transparent);
  color: var(--bad);
  font-size: 13px;
}

@media (max-width: 734px) {
  h1 {
    font-size: 20px;
  }
  .add-row {
    flex-wrap: wrap;
  }
  .add-row .date {
    flex: 1;
  }
  .task-actions .btn:last-child {
    display: none;
  }
}
</style>
