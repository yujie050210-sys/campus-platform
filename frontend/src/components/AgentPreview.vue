<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { ArrowUpRight, Check, X } from "lucide-vue-next";
import { api, ApiError, newIdempotencyKey } from "../api/client";
import type { AgentAction, AgentClarify, AgentClarifyCandidate } from "../api/types";
import PlanDayBuilder from "./PlanDayBuilder.vue";

/**
 * projectId：创建该 run 时已验证的项目归属（O-002）。
 * 只有绑定会话的 run 才带项目参数；未绑定会话的旧 run 保持原行为，不得借项目参数认领。
 */
const props = defineProps<{
  action?: AgentAction | null;
  clarify?: AgentClarify | null;
  projectId?: number | null;
}>();

function actionPath(suffix: "confirm" | "cancel"): string {
  const base = `/agent/actions/${props.action?.id}/${suffix}`;
  return props.projectId && props.projectId > 0 ? `${base}?project_id=${props.projectId}` : base;
}
const emit = defineEmits<{
  (e: "resolved", action: AgentAction): void;
  (e: "cancel", action: AgentAction): void;
  (e: "choose", candidate: AgentClarifyCandidate): void;
}>();

const busy = ref(false);
const localStatus = ref<AgentAction["status"]>(props.action?.status ?? "pending");
const result = ref(props.action?.result ?? {});

watch(
  () => props.action,
  (next) => {
    if (!next) return;
    localStatus.value = next.status;
    result.value = next.result ?? {};
  },
);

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
  if (!props.action || busy.value || localStatus.value !== "pending") return;
  busy.value = true;
  try {
    const data = await api<{ action: AgentAction }>(actionPath("confirm"), {
      method: "POST",
      body: { preview_hash: props.action.preview_hash },
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    const nextAction = data?.action;
    if (!nextAction) {
      ElMessage.error("确认响应异常，请重试");
      return;
    }
    localStatus.value = nextAction.status;
    result.value = nextAction.result ?? {};
    if (nextAction.status === "succeeded") {
      ElMessage.success("已写入，可在计划页查看");
      emit("resolved", nextAction);
    } else if (nextAction.status === "cancelled") {
      emit("cancel", nextAction);
    } else {
      emit("resolved", nextAction);
    }
  } catch (error) {
    const err = error as ApiError;
    if (err.code === "ACTION_CANCELLED") {
      const cancelledAction: AgentAction = { ...props.action, status: "cancelled" };
      localStatus.value = "cancelled";
      result.value = {};
      emit("cancel", cancelledAction);
      ElMessage.error(err.message || "该操作已取消");
    } else if (err.code === "ACTION_EXPIRED" || err.code === "VERSION_CONFLICT" || err.code === "PREVIEW_MISMATCH") {
      localStatus.value = "expired";
      ElMessage.error(err.message);
    } else if (err.code === "MUTATION_KEY_CONFLICT" || err.code === "MUTATION_IN_PROGRESS") {
      ElMessage.error("该操作正在处理或已处理，请刷新");
    } else {
      // 兜底：未知错误码显示服务端消息（含已移除错误码的旧服务端）。
      ElMessage.error(err.message || "操作失败，请重试");
    }
  } finally {
    busy.value = false;
  }
}

async function cancel() {
  if (!props.action || busy.value || localStatus.value !== "pending") return;
  busy.value = true;
  try {
    const data = await api<{ action: AgentAction }>(actionPath("cancel"), {
      method: "POST",
    });
    const nextAction = data?.action;
    if (!nextAction) {
      ElMessage.error("取消失败，请重试");
      return;
    }
    localStatus.value = nextAction.status;
    result.value = nextAction.result ?? {};
    if (nextAction.status === "succeeded") {
      ElMessage.success("该操作已确认写入，可在计划页查看");
      emit("resolved", nextAction);
    } else if (nextAction.status === "cancelled") {
      emit("cancel", nextAction);
    } else {
      emit("resolved", nextAction);
    }
  } catch (error) {
    const err = error as ApiError;
    ElMessage.error(err?.message || "取消失败，请检查网络后重试");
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

  <section v-else-if="action" class="preview" :class="{ done: localStatus !== 'pending' }" aria-label="待确认的操作">
    <header class="preview__head">
      <div>
        <p class="preview__eyebrow">待确认的操作</p>
        <h3>{{ isPlan ? "创建学习计划" : "调整任务日期" }}</h3>
      </div>
      <span
        class="tag"
        :class="
          localStatus === 'succeeded'
            ? 'tag-success'
            : localStatus === 'cancelled' || localStatus === 'expired'
              ? 'tag-warning'
              : localStatus === 'failed'
                ? 'tag-danger'
                : 'tag-blue'
        "
        data-testid="agent-action-status"
      >
        {{
          localStatus === "succeeded"
            ? "已写入"
            : localStatus === "cancelled"
              ? "已取消"
              : localStatus === "expired"
                ? "已过期"
                : localStatus === "failed"
                  ? "执行失败"
                  : "等待确认"
        }}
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

    <div v-if="localStatus === 'succeeded'" class="result-line" data-testid="agent-action-succeeded">
      <Check :size="15" />
      <span>已创建真实记录。</span>
      <RouterLink v-if="result?.href" :to="result.href" class="text-link" data-testid="agent-action-result-link">
        查看计划 <ArrowUpRight :size="12" />
      </RouterLink>
    </div>

    <div v-else-if="localStatus === 'cancelled'" class="result-line result-line--muted" data-testid="agent-action-cancelled">
      <X :size="15" />
      <span>已取消，未创建计划和任务。</span>
    </div>

    <div v-else-if="localStatus === 'expired'" class="result-line result-line--muted" data-testid="agent-action-expired">
      <span>预览已过期，请重新生成。</span>
    </div>

    <div v-else-if="localStatus === 'failed'" class="result-line result-line--muted" data-testid="agent-action-failed">
      <span>操作未完成，请重新生成。</span>
    </div>

    <footer v-else-if="localStatus === 'pending'" class="preview__foot" data-testid="agent-action-controls">
      <span class="fine-print">{{ expiresLabel }} · 确认后才创建计划和任务</span>
      <div class="row">
        <button class="btn btn-sm btn-quiet" type="button" :disabled="busy" data-testid="agent-cancel-btn" @click="cancel">
          <X :size="13" /> {{ busy ? "处理中…" : "取消" }}
        </button>
        <button
          class="btn btn-sm btn-primary"
          type="button"
          :disabled="busy"
          data-testid="agent-confirm-btn"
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

.result-line--muted {
  color: var(--color-muted);
}
</style>
