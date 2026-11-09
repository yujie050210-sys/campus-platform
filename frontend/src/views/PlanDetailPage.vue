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
  return `${head}${String(plan.value?.id || 1).padStart(2, "0")}`;
});
const groups = ref<{ date: string; tasks: Task[] }[]>([]);
const loading = ref(true);
const error = ref("");
const newTitle = ref("");
const newDate = ref("");
const adding = ref(false);
const editing = ref<number | null>(null);
const editDate = ref("");
const busyId = ref<number | null>(null);
/** 勾选完成后的一次性播报 */
const announce = ref("");
/** 进度条：首帧 0 → 数据到达后 400ms 长到目标值 */
const barReady = ref(false);

const planId = computed(() => Number(route.params.id));
const progress = computed(() =>
  plan.value && plan.value.task_total ? Math.round((plan.value.task_done / plan.value.task_total) * 100) : 0,
);

async function load(showSkeleton = false) {
  // loading 只服务首屏：勾选 / 归档 / 改期后走静默刷新，不要整页闪骨架
  if (showSkeleton) loading.value = true;
  error.value = "";
  try {
    const data = await api<{ plan: Plan; groups: { date: string; tasks: Task[] }[] }>(`/plans/${planId.value}`);
    plan.value = data.plan;
    groups.value = data.groups;
    newDate.value = data.plan.start_date;
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    loading.value = false;
  }
  await nextTick();
  // 强制一次样式计算：保证 scaleX(0) → scaleX(p) 有过渡起点
  const bar = document.querySelector<HTMLElement>(".progress-bar");
  if (bar) void bar.offsetWidth;
  barReady.value = true;
}

async function toggle(task: Task) {
  // 不用 disabled 属性：disabled 会让浏览器立刻 blur，勾选后焦点就掉了
  if (busyId.value === task.id) return;
  busyId.value = task.id;
  const willDone = task.status !== "done";
  try {
    await api(`/tasks/${task.id}/${task.status === "done" ? "reopen" : "complete"}`, { method: "POST" });
    // 乐观翻转：本页的行不会因为完成而换位置，所以勾号能在同一节点上画出来
    task.status = willDone ? "done" : "todo";
    await load(false);
    // 先解除 disabled：disabled 的元素 focus 不上，否则焦点送不回去
    busyId.value = null;
    await nextTick();
    // 焦点保持：刷新后原按钮已被移除，焦点要回到同一任务的勾选框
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
  } catch (err) {
    ElMessage.error((err as ApiError).message);
    await load(false);
  } finally {
    busyId.value = null;
  }
}

async function archive(task: Task) {
  try {
    await api(`/tasks/${task.id}/archive`, { method: "POST" });
    ElMessage.success("任务已归档");
    await load(false);
  } catch (err) {
    ElMessage.error((err as ApiError).message);
  }
}

function startEdit(task: Task) {
  editing.value = task.id;
  editDate.value = task.scheduled_date;
}

async function saveDate(task: Task) {
  try {
    await api(`/tasks/${task.id}`, {
      method: "PATCH",
      body: { scheduled_date: editDate.value, expected_version: task.version },
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    editing.value = null;
    ElMessage.success("已改期，统计会按新日期反映");
    await load(false);
  } catch (err) {
    const apiError = err as ApiError;
    ElMessage.error(apiError.code === "VERSION_CONFLICT" ? "任务已被修改，请刷新后重试" : apiError.message);
    await load(false);
  }
}

async function addTask() {
  if (!newTitle.value.trim()) return;
  adding.value = true;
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
    ElMessage.error((err as ApiError).message);
  } finally {
    adding.value = false;
  }
}

async function archivePlan() {
  if (!plan.value) return;
  try {
    await api(`/plans/${planId.value}`, {
      method: "PATCH",
      body: { status: "archived", expected_version: plan.value.version },
    });
    ElMessage.success("计划已归档");
    await load(false);
  } catch (err) {
    ElMessage.error((err as ApiError).message);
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
                    <span class="caption num">预计 {{ task.estimated_minutes }} 分钟</span>
                    <span v-if="task.is_overdue" class="tag tag-danger">已逾期</span>
                    <span v-if="task.priority === 'high'" class="tag tag-warning">优先</span>
                  </div>
                </div>
                <div v-if="editing === task.id" class="reschedule">
                  <input v-model="editDate" class="input" type="date" />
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
  gap: 5px;
  border: 0;
  background: transparent;
  color: var(--color-muted);
  font-size: 10.5px;
  padding: 0;
  margin-bottom: 12px;
}

.back:hover {
  color: var(--color-primary);
}

.plan-head {
  display: flex;
  justify-content: space-between;
  gap: 24px;
  align-items: flex-start;
  flex-wrap: wrap;
}

.eyebrow {
  font-size: 8.5px;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--color-muted);
  margin-bottom: 6px;
}

.plan-title-row {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
}

.plan-code {
  flex: 0 0 auto;
  min-width: 32px;
  height: 24px;
  padding: 0 7px;
  border-radius: 7px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: rgba(47, 114, 200, 0.08);
  border: 1px solid var(--v4-accent-line);
  color: var(--v4-accent);
  font-size: 9px;
  font-weight: 700;
}

h1 {
  font-family: var(--font-display);
  font-size: 22px;
  font-weight: 700;
  letter-spacing: -0.2px;
  line-height: 1.2;
  color: var(--v4-ink);
}

.goal {
  margin-top: 6px;
  font-size: 11.5px;
  line-height: 1.65;
  color: var(--color-muted);
  max-width: 640px;
}

.meta-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 8px;
  flex-wrap: wrap;
}

.meta-row .caption {
  font-size: 10px;
}

.progress-bar {
  height: 3px;
  background: rgba(46, 86, 123, 0.12);
  border-radius: 999px;
  margin: 14px 0 16px;
  overflow: hidden;
}

.progress-bar span {
  display: block;
  height: 100%;
  width: 100%;
  min-width: 6px;
  background-color: var(--color-primary);
  border-radius: 999px;
  transform-origin: left center;
  transform: scaleX(0);
  transition: transform var(--dur-deliberate) var(--ease-standard);
}

.progress-bar.is-ready span {
  transform: scaleX(var(--p, 0));
}

.add-row {
  display: flex;
  gap: 8px;
  padding: 10px;
  margin-bottom: 16px;
}

.add-row .date {
  width: 160px;
  flex: 0 0 160px;
}

.day-group {
  margin-bottom: 8px;
}

.day-label {
  font-size: 10.5px;
  color: var(--color-muted);
  font-weight: 600;
  margin-bottom: 6px;
  letter-spacing: 0.04em;
}

.day-card {
  padding: 2px 16px;
}

.task-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 0;
  border-top: 1px solid var(--color-divider);
}

.task-row:first-child {
  border-top: 0;
}

/* Check Draw：与 TodayPage 同一套（勾号是普通 CSS 终态，不是 keyframes） */
.check {
  width: 18px;
  height: 18px;
  flex: 0 0 18px;
  border-radius: 999px;
  border: 1.5px solid var(--color-control-border);
  background-color: transparent;
  color: transparent;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition:
    background-color var(--dur-instant) var(--ease-standard),
    border-color var(--dur-instant) var(--ease-standard),
    color var(--dur-instant) var(--ease-standard);
}

.check svg {
  opacity: 0;
  transform: scale(0.6);
  transition:
    transform var(--dur-fast) var(--ease-spring),
    opacity var(--dur-fast) var(--ease-standard);
}

.check.checked svg {
  opacity: 1;
  transform: scale(1);
}

@media (hover: hover) {
  .check:hover {
    border-color: var(--color-primary);
    color: var(--color-primary);
  }
}

.check.checked {
  background-color: var(--color-primary);
  border-color: var(--color-primary);
  color: #fff;
}

.task-title {
  font-size: 12px;
  font-weight: 500;
  line-height: 1.45;
}

.task-title.done {
  color: var(--color-muted);
  text-decoration: line-through;
}

.task-meta {
  display: flex;
  gap: 6px;
  margin-top: 3px;
  align-items: center;
  gap: 10px;
  align-items: center;
  margin-top: 5px;
  flex-wrap: wrap;
}

.task-actions {
  display: flex;
  gap: 2px;
}

.reschedule {
  display: flex;
  gap: 6px;
  align-items: center;
}

.reschedule .input {
  width: 150px;
}

.error-banner {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  border-radius: var(--radius-md);
  padding: 12px 16px;
  font-size: 13px;
  margin-bottom: 16px;
}

@media (max-width: 734px) {
  h1 {
    font-size: 28px;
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
