<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { Plus } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import EmptyState from "../components/EmptyState.vue";
import { api, ApiError, newIdempotencyKey, todayISO } from "../api/client";
import type { Plan, Task } from "../api/types";

const router = useRouter();
const plans = ref<Plan[]>([]);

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
});

function defaultEnd() {
  const date = new Date();
  date.setDate(date.getDate() + 7);
  return date.toISOString().slice(0, 10);
}

async function load() {
  loading.value = true;
  try {
    const [planData, taskData] = await Promise.all([
      api<{ items: Plan[] }>("/plans"),
      api<{ items: Task[] }>("/tasks"),
    ]);
    plans.value = planData.items;
    unplanned.value = taskData.items.filter((t) => t.plan_id === null);
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    loading.value = false;
  }
}

async function createPlan() {
  if (!form.value.title.trim()) {
    ElMessage.warning("请填写计划名称");
    return;
  }
  const start = new Date(form.value.start_date);
  const end = new Date(form.value.end_date || defaultEnd());
  if (end < start) {
    ElMessage.warning("结束日期不能早于开始日期");
    return;
  }
  const days = Math.max(1, Math.round((end.getTime() - start.getTime()) / 86400000) + 1);
  const lines = form.value.tasksText
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

  const tasks = lines.map((title, index) => {
    const date = new Date(start);
    date.setDate(start.getDate() + Math.floor((index * days) / Math.max(1, lines.length)));
    return {
      title,
      scheduled_date: date.toISOString().slice(0, 10),
      estimated_minutes: Math.min(form.value.daily_minutes, 60),
    };
  });

  creating.value = true;
  try {
    const result = await api<{ plan: Plan }>("/plans", {
      method: "POST",
      body: {
        title: form.value.title,
        goal: form.value.goal,
        start_date: form.value.start_date,
        end_date: form.value.end_date || defaultEnd(),
        daily_minutes: form.value.daily_minutes,
        tasks,
      },
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    ElMessage.success("计划已创建");
    dialogOpen.value = false;
    form.value = { title: "", goal: "", start_date: todayISO(), end_date: "", daily_minutes: 60, tasksText: "" };
    router.push(`/plans/${result.plan.id}`);
  } catch (err) {
    ElMessage.error((err as ApiError).message);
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
            @click="router.push(`/plans/${plan.id}`)"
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
        <label class="field">
          <span>任务清单（每行一条，按开始日期依次分布）</span>
          <textarea
            v-model="form.tasksText"
            class="textarea"
            rows="5"
            placeholder="复习二叉树遍历&#10;完成图论习题 1–10&#10;整理排序算法对比表"
          />
        </label>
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
  background: var(--color-danger-bg);
  color: var(--color-danger);
  border-radius: var(--radius-md);
  padding: 12px 16px;
  font-size: 13px;
}

.plan-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 20px;
}

.plan-card {
  border: 1px solid var(--v4-glass-stroke);
  border-radius: 16px;
  padding: 18px 20px;
  cursor: pointer;
  transition: border-color var(--dur-fast) var(--ease-standard), box-shadow var(--dur-fast) var(--ease-standard);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.plan-card:hover {
  border-color: var(--v4-accent-line);
  box-shadow: 0 10px 24px rgba(43, 82, 117, 0.10);
}

.plan-head {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
}

.plan-code {
  flex: 0 0 auto;
  min-width: 30px;
  height: 22px;
  padding: 0 6px;
  border-radius: 6px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: rgba(47, 114, 200, 0.08);
  color: var(--v4-accent);
  font-size: 8.5px;
  font-weight: 700;
  letter-spacing: 0.02em;
}

.plan-card h2 {
  font-family: var(--font-display);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.goal {
  font-size: 11.5px;
  color: var(--color-muted);
  line-height: 1.6;
}

.plan-meta {
  display: flex;
  gap: 22px;
  margin: 0;
}

.plan-meta dt {
  font-size: 9px;
  color: var(--color-muted);
  margin-bottom: 3px;
}

.plan-meta dd {
  margin: 0;
  font-size: 11.5px;
  color: var(--v4-ink);
}

.progress {
  height: 3px;
  background: rgba(46, 86, 123, 0.12);
  border-radius: 999px;
  overflow: hidden;
}

.progress span {
  display: block;
  height: 100%;
  background: var(--color-primary);
  border-radius: 999px;
}

.go {
  margin-top: 2px;
}

.unplanned {
  margin-top: 24px;
}

.plain-list {
  list-style: none;
  padding: 0;
  margin: 12px 0 0;
}

.plain-list li {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  padding: 10px 0;
  border-top: 1px solid var(--color-divider);
  font-size: 14px;
}

@media (max-width: 833px) {
  .plan-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
