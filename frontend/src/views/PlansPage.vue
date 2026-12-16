<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { Plus } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import EmptyState from "../components/EmptyState.vue";
import ConfirmButton from "../components/ConfirmButton.vue";
import PlanDayBuilder, { type PlanDayTaskDraft } from "../components/PlanDayBuilder.vue";
import { api, ApiError, newIdempotencyKey, todayISO } from "../api/client";
import { addBizDays, toBizDateISO } from "../utils/timeline";
import type { Plan, Task } from "../api/types";
import { getActiveLocalDb, getActiveOfflineUserId, getRuntimeAuthEpoch } from "../offline/db";
import { isBrowserOnline, isNetworkError } from "../offline/network";
import {
  cachePlansFromRest,
  cacheTasksFromRest,
  createPlanLocal,
  deletePlanLocal,
  getPlansLocal,
  type PlanViewModel,
} from "../offline/repository";
import { triggerPushDebounced } from "../offline/syncEngine";

const router = useRouter();
const plans = ref<Plan[]>([]);
const deletingId = ref<number | null>(null);

/** 线路编号：数学 M / 英语 E / 数据与计算机 C / 其他 L */
function planCode(plan: Plan, index: number): string {
  const head = plan.title.includes("数学")
    ? "M"
    : plan.title.includes("英语")
      ? "E"
      : /数据|计算机|程序|算法/.test(plan.title)
        ? "C"
        : "L";
  return `${head}${String(index + 1).padStart(2, "0")}`;
}
const unplanned = ref<Task[]>([]);
const loading = ref(true);
const error = ref("");
const dialogOpen = ref(false);
const creating = ref(false);

const form = ref({
  title: "",
  goal: "",
  start_date: todayISO(),
  end_date: "",
  daily_minutes: 60,
  tasksText: "",
  dayTasks: [] as PlanDayTaskDraft[],
});

function defaultEnd() {
  return addBizDays(form.value.start_date || toBizDateISO(), 7);
}

function planRouteTarget(plan: Plan): string {
  const ext = plan as PlanViewModel;
  if (ext.server_id != null) return `/plans/${ext.server_id}`;
  if (plan.id < 0 && ext.client_uuid) return `/plans/local:${ext.client_uuid}`;
  return `/plans/${plan.id}`;
}

async function loadLocalIntoState(db: NonNullable<ReturnType<typeof getActiveLocalDb>>) {
  plans.value = await getPlansLocal(db);
  const rawPlans = await db.study_plans.toArray();
  const planByUuid = new Map(rawPlans.map((p) => [p.client_uuid, p]));
  const rawTasks = await db.study_tasks.toArray();
  unplanned.value = rawTasks
    .filter((t) => {
      if (t.deleted_at || t.status === "archived") return false;
      const hasPlan =
        (t.plan_client_uuid && planByUuid.get(t.plan_client_uuid) && !planByUuid.get(t.plan_client_uuid)!.deleted_at) ||
        t.plan_server_id != null;
      return !hasPlan;
    })
    .map((t) => ({
      id: t.server_id ?? t.local_id,
      plan_id: null,
      plan_title: null,
      title: t.title,
      scheduled_date: t.scheduled_date,
      planned_start_time: t.planned_start_time,
      estimated_minutes: t.estimated_minutes,
      priority: t.priority,
      status: t.status,
      version: t.version ?? 0,
      completed_at: t.completed_at,
      is_overdue: false,
    }));
}

async function load() {
  loading.value = true;
  error.value = "";
  const db = getActiveLocalDb();
  if (!isBrowserOnline()) {
    if (db) {
      try {
        await loadLocalIntoState(db);
      } catch {
        error.value = "读取本地学习计划失败";
      }
    }
    loading.value = false;
    return;
  }
  const capturedUid = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  try {
    const [planData, taskData] = await Promise.all([
      api<{ items: Plan[] }>("/plans"),
      api<{ items: Task[] }>("/tasks"),
    ]);
    plans.value = planData.items;
    unplanned.value = taskData.items.filter((t) => t.plan_id === null);
    if (db && capturedUid != null) {
      void cachePlansFromRest(db, planData.items, capturedUid, capturedEpoch).catch(() => {});
      void cacheTasksFromRest(db, taskData.items, capturedUid, capturedEpoch).catch(() => {});
    }
  } catch (err) {
    if (isNetworkError(err) && db) {
      await loadLocalIntoState(db);
    } else {
      error.value = (err as ApiError).message;
    }
  } finally {
    loading.value = false;
  }
}

async function deletePlan(plan: Plan) {
  if (deletingId.value === plan.id) return;
  deletingId.value = plan.id;
  const db = getActiveLocalDb();
  const planKey = (plan as PlanViewModel).client_uuid ?? plan.id;
  if (!isBrowserOnline() && db) {
    try {
      await deletePlanLocal(db, planKey);
      triggerPushDebounced();
      plans.value = plans.value.filter((item) => item.id !== plan.id);
      ElMessage.success("计划已删除，任务已保留（离线）");
    } catch {
      ElMessage.error("本地删除计划失败");
    } finally {
      deletingId.value = null;
    }
    return;
  }
  try {
    await api(`/plans/${plan.id}`, {
      method: "DELETE",
      body: { expected_version: plan.version },
    });
    plans.value = plans.value.filter((item) => item.id !== plan.id);
    ElMessage.success("计划已删除，任务已保留");
  } catch (err) {
    if (isNetworkError(err) && db) {
      await deletePlanLocal(db, planKey);
      triggerPushDebounced();
      plans.value = plans.value.filter((item) => item.id !== plan.id);
      ElMessage.success("计划已删除，任务已保留（离线）");
      return;
    }
    const apiError = err as ApiError;
    if (apiError.code === "VERSION_CONFLICT" || apiError.status === 409) {
      ElMessage.warning("已被修改，已刷新");
      await load();
    } else {
      ElMessage.error(apiError.message);
    }
  } finally {
    deletingId.value = null;
  }
}

async function createPlan() {
  if (!form.value.title.trim()) {
    ElMessage.warning("请填写计划名称");
    return;
  }
  const endDateStr = form.value.end_date || defaultEnd();
  if (endDateStr < form.value.start_date) {
    ElMessage.warning("结束日期不能早于开始日期");
    return;
  }

  const structuredTasks = form.value.dayTasks
    .filter((t) => t.title.trim().length > 0)
    .map((t) => ({
      title: t.title.trim(),
      scheduled_date: t.scheduled_date || form.value.start_date,
      estimated_minutes: Math.min(480, Math.max(5, Number(t.estimated_minutes) || 30)),
      ...(t.planned_start_time ? { planned_start_time: t.planned_start_time } : {}),
    }));

  const lines = form.value.tasksText
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

  const startMs = Date.parse(`${form.value.start_date}T00:00:00Z`);
  const endMs = Date.parse(`${endDateStr}T00:00:00Z`);
  const days = Math.max(1, Math.round((endMs - startMs) / 86400000) + 1);
  const textTasks = lines.map((title, index) => ({
    title,
    scheduled_date: addBizDays(
      form.value.start_date,
      Math.floor((index * days) / Math.max(1, lines.length)),
    ),
    estimated_minutes: Math.min(form.value.daily_minutes, 60),
  }));

  const tasks = structuredTasks.length > 0 ? structuredTasks : textTasks;

  creating.value = true;
  const db = getActiveLocalDb();
  const payload = {
    title: form.value.title,
    goal: form.value.goal,
    start_date: form.value.start_date,
    end_date: endDateStr,
    daily_minutes: form.value.daily_minutes,
    tasks,
  };
  const resetForm = () => {
    dialogOpen.value = false;
    form.value = {
      title: "",
      goal: "",
      start_date: todayISO(),
      end_date: "",
      daily_minutes: 60,
      tasksText: "",
      dayTasks: [],
    };
  };

  if (!isBrowserOnline() && db) {
    try {
      const result = await createPlanLocal(db, payload);
      triggerPushDebounced();
      ElMessage.success("计划已创建（离线）");
      resetForm();
      router.push(planRouteTarget(result.plan));
    } catch {
      ElMessage.error("本地创建计划失败");
    } finally {
      creating.value = false;
    }
    return;
  }

  try {
    const result = await api<{ plan: Plan }>("/plans", {
      method: "POST",
      body: payload,
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    ElMessage.success("计划已创建");
    resetForm();
    router.push(planRouteTarget(result.plan));
  } catch (err) {
    if (isNetworkError(err) && db) {
      const result = await createPlanLocal(db, payload);
      triggerPushDebounced();
      ElMessage.success("计划已创建（离线）");
      resetForm();
      router.push(planRouteTarget(result.plan));
    } else {
      ElMessage.error((err as ApiError).message);
    }
  } finally {
    creating.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        title="学习计划"
        subtitle="一个计划包含多条任务，任务落在具体日期上。今日任务就是这张表的当天视图。"
      >
        <template #actions>
          <button class="btn btn-primary btn-sm" type="button" @click="dialogOpen = true">
            <Plus :size="14" /> 新建计划
          </button>
        </template>
      </PageHeader>

      <p v-if="error" class="error-banner">{{ error }}</p>

      <div v-if="loading" class="stack">
        <div class="skeleton" style="height: 88px" />
        <div class="skeleton" style="height: 88px" />
      </div>

      <template v-else>
        <EmptyState
          v-if="!plans.length"
          title="还没有学习计划"
          description="计划把目标拆成每天能完成的任务。你可以先建立一个两周的复习计划。"
        >
          <button class="btn btn-primary btn-sm" type="button" @click="dialogOpen = true">新建计划</button>
        </EmptyState>

        <div v-else class="plan-grid">
          <article
            v-for="(plan, index) in plans"
            :key="plan.id"
            class="plan-card ticket"
            @click="router.push(planRouteTarget(plan))"
          >
            <header class="row-between">
              <div class="plan-head">
                <span class="plan-code">{{ planCode(plan, index) }}</span>
                <h2>{{ plan.title }}</h2>
              </div>
              <span class="tag" :class="plan.status === 'archived' ? '' : 'tag-blue'">
                {{ plan.status === "archived" ? "已归档" : "进行中" }}
              </span>
            </header>
            <p v-if="plan.goal" class="goal">{{ plan.goal }}</p>
            <dl class="plan-meta">
              <div>
                <dt>起止</dt>
                <dd class="num">{{ plan.start_date }} → {{ plan.end_date }}</dd>
              </div>
              <div>
                <dt>每日可用</dt>
                <dd class="num">{{ plan.daily_minutes }} 分钟</dd>
              </div>
              <div>
                <dt>任务</dt>
                <dd class="num">{{ plan.task_done }} / {{ plan.task_total }}</dd>
              </div>
            </dl>
            <div class="progress">
              <span :style="{ width: `${plan.task_total ? (plan.task_done / plan.task_total) * 100 : 0}%` }" />
            </div>
            <span class="text-link go">查看任务 →</span>
            <div class="plan-actions" @click.stop>
              <ConfirmButton
                class="btn btn-quiet btn-sm"
                label="删除计划"
                confirm-label="确认删除？任务保留"
                :disabled="deletingId === plan.id"
                @confirm="deletePlan(plan)"
              />
            </div>
          </article>
        </div>

        <section v-if="unplanned.length" class="card unplanned">
          <header class="row-between">
            <h2 class="tagline">未归属计划的任务</h2>
            <span class="caption">这些任务仍会出现在对应日期的“今日任务”中</span>
          </header>
          <ul class="plain-list">
            <li v-for="task in unplanned" :key="task.id">
              <span>{{ task.title }}</span>
              <span class="caption num">{{ task.scheduled_date }}</span>
            </li>
          </ul>
        </section>
      </template>
    </div>

    <el-dialog v-model="dialogOpen" title="新建学习计划" width="560px" align-center>
      <div class="stack-sm">
        <label class="field">
          <span>计划名称</span>
          <input v-model="form.title" class="input" placeholder="例如：数据结构期末复习" />
        </label>
        <label class="field">
          <span>目标（可选）</span>
          <textarea v-model="form.goal" class="textarea" rows="2" placeholder="希望达成什么，例如覆盖四章内容并完成两套真题" />
        </label>
        <div class="row">
          <label class="field grow">
            <span>开始日期</span>
            <input v-model="form.start_date" class="input" type="date" />
          </label>
          <label class="field grow">
            <span>结束日期</span>
            <input v-model="form.end_date" class="input" type="date" :placeholder="defaultEnd()" />
          </label>
          <label class="field grow">
            <span>每天可用（分钟）</span>
            <input v-model.number="form.daily_minutes" class="input" type="number" min="10" max="600" step="10" />
          </label>
        </div>
        <PlanDayBuilder
          v-model="form.dayTasks"
          :start-date="form.start_date"
          :end-date="form.end_date || defaultEnd()"
          :daily-minutes="form.daily_minutes"
        />
        <p class="fine-print">预计时长只是估计。计划与任务会在同一事务中保存。</p>
      </div>
      <template #footer>
        <button class="btn btn-quiet btn-sm" type="button" @click="dialogOpen = false">取消</button>
        <button class="btn btn-primary btn-sm" type="button" :disabled="creating" @click="createPlan">
          {{ creating ? "创建中…" : "创建计划" }}
        </button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.error-banner {
  margin-bottom: 16px;
  padding: 12px 16px;
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--bad) 14%, transparent);
  color: var(--bad);
  font-size: 13px;
}

/* ---------- 计划卡 ---------- */
.plan-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}

.plan-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 18px 20px;
  border-radius: var(--r-lg);
  background: var(--card);
  box-shadow: var(--shadow), inset 0 0 0 1px var(--card-edge), inset 0 1px 0 var(--card-line);
  cursor: pointer;
  transition: box-shadow var(--dur-fast) var(--ease);
}

.plan-card:hover {
  box-shadow: var(--shadow-hover), inset 0 0 0 1px var(--accent-line), inset 0 1px 0 var(--card-line);
}

.plan-head {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.plan-code {
  flex: 0 0 auto;
  min-width: 34px;
  height: 24px;
  padding: 0 7px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 8px;
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  color: var(--accent-deep);
  font-family: var(--num);
  font-size: 11.5px;
  font-weight: 700;
  letter-spacing: 0.02em;
}

.plan-card h2 {
  font-family: var(--font-display);
  font-size: 16px;
  font-weight: 650;
  line-height: 1.35;
  letter-spacing: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.goal {
  font-size: 13px;
  line-height: 1.6;
  color: var(--ink-2);
}

/* 起止 / 每日可用 / 任务：凹槽 kv；起止占满一行，日期区间不被挤断 */
.plan-meta {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  margin: 0;
}

.plan-meta > div {
  min-width: 0;
  padding: 10px 12px;
  border-radius: var(--r-sm);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
}

.plan-meta > div:first-child {
  grid-column: 1 / -1;
}

.plan-meta dt {
  font-size: 12px;
  color: var(--ink-3);
  margin-bottom: 2px;
}

.plan-meta dd {
  margin: 0;
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.progress {
  height: 6px;
  border-radius: var(--r-pill);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  overflow: hidden;
}

.progress span {
  display: block;
  height: 100%;
  border-radius: var(--r-pill);
  background: var(--accent);
}

.go {
  margin-top: 0;
}

.plan-actions {
  display: flex;
  justify-content: flex-end;
}

/* ---------- 未归属计划的任务：每行一条凹槽行（对齐原型 .sched 的写法） ---------- */
.unplanned {
  margin-top: 20px;
}

.plain-list {
  list-style: none;
  padding: 0;
  margin: 12px 0 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.plain-list li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  min-height: 44px;
  padding: 10px 12px;
  border-radius: var(--r-sm);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  font-size: 14px;
  color: var(--ink);
}

.plain-list .caption {
  flex: 0 0 auto;
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
}

@media (max-width: 833px) {
  .plan-grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .plan-meta {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
