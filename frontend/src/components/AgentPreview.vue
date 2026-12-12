<script setup lang="ts">
import { computed, ref } from "vue";
import { ElMessage } from "element-plus";
import { ArrowUpRight, Check, X } from "lucide-vue-next";
import { api, ApiError, newIdempotencyKey } from "../api/client";
import type { AgentAction, AgentClarify, AgentClarifyCandidate } from "../api/types";
import PlanDayBuilder from "./PlanDayBuilder.vue";

const props = defineProps<{ action?: AgentAction | null; clarify?: AgentClarify | null }>();
const emit = defineEmits<{
  (e: "resolved", action: AgentAction): void;
  (e: "cancel"): void;
  (e: "choose", candidate: AgentClarifyCandidate): void;
}>();

const busy = ref(false);
const localStatus = ref(props.action?.status ?? "pending");
const result = ref(props.action?.result ?? {});

const preview = computed(() => props.action?.preview ?? {});
const tasks = computed(() => preview.value.plan?.tasks || []);
const expiresLabel = computed(() => {
  if (!props.action) return "";
  const diff = new Date(props.action.expires_at).getTime() - Date.now();
  if (diff <= 0) return "预览已过期";
  return `有效期剩余 ${Math.ceil(diff / 60000)} 分钟`;
});

const isPlan = computed(() => props.action?.action_type === "plan.create");

async function confirm() {
  if (!props.action) return;
  busy.value = true;
  try {
    const data = await api<{ action: AgentAction }>(`/agent/actions/${props.action.id}/confirm`, {
      method: "POST",
      body: { preview_hash: props.action.preview_hash },
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    localStatus.value = data.action.status;
    result.value = data.action.result;
    ElMessage.success("已写入，可在计划页查看");
    emit("resolved", data.action);
  } catch (error) {
    const err = error as ApiError;
    if (err.code === "ACTION_EXPIRED" || err.code === "VERSION_CONFLICT" || err.code === "PREVIEW_MISMATCH") {
      localStatus.value = "expired";
    }
    if (err.code === "MUTATION_KEY_CONFLICT" || err.code === "MUTATION_IN_PROGRESS") {
      ElMessage.error("该操作正在处理或已处理，请刷新");
    } else {
      // 兜底：未知错误码显示服务端消息（含已移除错误码的旧服务端）。
      ElMessage.error(err.message);
    }
  } finally {
    busy.value = false;
  }
}

async function cancel() {
  if (!props.action) return;
  busy.value = true;
  try {
    await api(`/agent/actions/${props.action.id}/cancel`, { method: "POST" });
    localStatus.value = "cancelled";
    emit("cancel");
  } finally {
    busy.value = false;
  }
}

/** 候选必须由用户点选；组件不设置任何默认选中项。 */
function choose(candidate: AgentClarifyCandidate) {
  if (busy.value) return;
  emit("choose", candidate);
}
</script>

<template>
  <section v-if="clarify" class="preview preview--clarify" aria-label="需要补充信息">
    <header class="preview__head">
      <div>
        <p class="preview__eyebrow">需要补充信息</p>
        <h3>选择要调整的任务</h3>
      </div>
      <span class="tag tag-warning">未写入</span>
    </header>

    <p class="clarify-reason">{{ clarify.reason }}</p>

    <ul class="clarify-list">
      <li v-for="candidate in clarify.candidates" :key="candidate.id" class="clarify-item">
        <div>
          <p class="clarify-title">{{ candidate.title }}</p>
          <p class="fine-print">{{ candidate.scheduled_date }}</p>
        </div>
        <button class="btn btn-sm btn-quiet" type="button" :disabled="busy" @click="choose(candidate)">
          选择
        </button>
      </li>
    </ul>

    <p class="fine-print clarify-note">
      不会预先选中任何任务；点选后会带上你的原始需求重新生成预览，仍需再次确认才会写入。
    </p>
  </section>

  <section v-else-if="action" class="preview" :class="{ done: localStatus === 'succeeded' }" aria-label="待确认的操作">
    <header class="preview__head">
      <div>
        <p class="preview__eyebrow">待确认的操作</p>
        <h3>{{ isPlan ? "创建学习计划" : "调整任务日期" }}</h3>
      </div>
      <span class="tag" :class="localStatus === 'succeeded' ? 'tag-success' : 'tag-blue'">
        {{ localStatus === "succeeded" ? "已写入" : localStatus === "expired" ? "已过期" : "等待确认" }}
      </span>
    </header>

    <dl class="facts">
      <div v-if="isPlan">
        <dt>计划</dt>
        <dd>{{ preview.plan?.title }}</dd>
      </div>
      <div v-if="isPlan">
        <dt>起止</dt>
        <dd>{{ preview.plan?.start_date }} → {{ preview.plan?.end_date }}</dd>
      </div>
      <div v-if="isPlan">
        <dt>任务</dt>
        <dd>{{ preview.task_count }} 条 · 每天约 {{ preview.plan?.daily_minutes }} 分钟</dd>
      </div>
      <div v-if="!isPlan">
        <dt>任务</dt>
        <dd>{{ preview.title }}</dd>
      </div>
      <div v-if="!isPlan">
        <dt>日期</dt>
        <dd>{{ preview.from_date }} → {{ preview.to_date }}</dd>
      </div>
      <div>
        <dt>受影响日期</dt>
        <dd>{{ (preview.affected_dates || []).join("、") }}</dd>
      </div>
    </dl>

    <div v-if="tasks.length" class="task-preview">
      <PlanDayBuilder
        :model-value="tasks"
        :start-date="preview.plan?.start_date || tasks[0]?.scheduled_date || ''"
        :end-date="preview.plan?.end_date || tasks[tasks.length - 1]?.scheduled_date || ''"
        :daily-minutes="preview.plan?.daily_minutes || 60"
        :readonly="true"
      />
    </div>

    <div v-if="localStatus === 'succeeded'" class="result-line">
      <Check :size="15" />
      <span>已创建真实记录。</span>
      <RouterLink v-if="result?.href" :to="result.href" class="text-link">
        查看计划 <ArrowUpRight :size="12" />
      </RouterLink>
    </div>

    <footer v-else class="preview__foot">
      <span class="fine-print">{{ expiresLabel }} · 确认前不会写入任何数据</span>
      <div class="row">
        <button class="btn btn-sm btn-quiet" type="button" :disabled="busy" @click="cancel">
          <X :size="13" /> 取消
        </button>
        <button
          class="btn btn-sm btn-primary"
          type="button"
          :disabled="busy || localStatus === 'expired'"
          @click="confirm"
        >
          <Check :size="13" /> {{ busy ? "写入中…" : "确认写入" }}
        </button>
      </div>
    </footer>
  </section>
</template>

<style scoped>
.preview {
  border: 1.5px solid var(--color-primary);
  border-radius: var(--radius-lg);
  padding: 20px;
  background: var(--color-canvas);
  margin-top: 14px;
}

.preview.done {
  border-color: var(--color-hairline);
  background: var(--color-pearl);
}

.preview__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}

.preview__eyebrow {
  font-size: 11px;
  letter-spacing: 0.08em;
  color: var(--color-primary);
  margin-bottom: 4px;
}

.preview h3 {
  font-family: var(--font-display);
  font-size: 18px;
  font-weight: 600;
}

.facts {
  margin: 0 0 14px;
  display: grid;
  gap: 8px;
}

.facts div {
  display: grid;
  grid-template-columns: 76px 1fr;
  gap: 10px;
  font-size: 13px;
}

.facts dt {
  color: var(--color-muted);
}

.facts dd {
  margin: 0;
}

.clarify-reason {
  margin: 0 0 12px;
  font-size: 13px;
  color: var(--color-muted);
}

.clarify-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 8px;
}

.clarify-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  border: 1px solid var(--color-divider);
  border-radius: var(--radius-md);
  padding: 10px 12px;
  background: var(--color-canvas);
}

.clarify-title {
  font-size: 13px;
  margin-bottom: 2px;
}

.clarify-note {
  margin-top: 12px;
}

.task-preview {
  border-top: 1px solid var(--color-divider);
  padding-top: 12px;
  display: grid;
  gap: 6px;
}

.task-line {
  display: grid;
  grid-template-columns: 52px 1fr 42px;
  gap: 10px;
  font-size: 13px;
  align-items: baseline;
}

.task-date {
  color: var(--color-muted);
  font-size: 12px;
}

.task-min {
  text-align: right;
  color: var(--color-muted);
  font-size: 12px;
}

.preview__foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--color-divider);
  flex-wrap: wrap;
}

.result-line {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--color-success);
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--color-divider);
}
</style>
