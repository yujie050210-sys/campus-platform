<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { PlusCircle, ThumbsDown, ThumbsUp } from "lucide-vue-next";
import PageHeader from "../../components/PageHeader.vue";
import StatusTag from "../../components/StatusTag.vue";
import EmptyState from "../../components/EmptyState.vue";
import { api, ApiError, formatDateTime } from "../../api/client";
import type { EvalCandidate, FeedbackRow } from "../../api/types";

const items = ref<FeedbackRow[]>([]);
const total = ref(0);
const loading = ref(true);
const error = ref("");
const flash = ref("");
const busy = ref<number | null>(null);

const status = ref("");
const page = ref(1);
const pageSize = 20;
const resolving = ref<number | null>(null);
const resolution = ref("");
const addingEvalId = ref<number | null>(null);
const addedCandidates = ref<Record<number, number>>({});

function candidateIdFor(item: FeedbackRow): number | null {
  const local = addedCandidates.value[item.id];
  if (typeof local === "number") return local;
  return typeof item.eval_candidate_id === "number" ? item.eval_candidate_id : null;
}

async function addToEvalCandidate(item: FeedbackRow) {
  if (item.rating !== "down") return;
  if (candidateIdFor(item) != null || addingEvalId.value === item.id) return;
  addingEvalId.value = item.id;
  error.value = "";
  flash.value = "";
  try {
    // 仅传 feedback_id 与 message_id，由服务端执行 redaction_v1 脱敏与去重入库
    const created = await api<EvalCandidate>("/admin/eval-candidates", {
      method: "POST",
      body: {
        feedback_id: item.id,
        message_id: item.message_id,
      },
    });
    addedCandidates.value = { ...addedCandidates.value, [item.id]: created.id };
    flash.value =
      typeof created.occurrence_count === "number" && created.occurrence_count > 1
        ? `已脱敏加入评测候选 #${created.id}（同题累计 ${created.occurrence_count} 次）。`
        : `已脱敏加入评测候选 #${created.id}。`;
  } catch (err) {
    error.value = (err as ApiError).message || "加入评测候选失败";
  } finally {
    addingEvalId.value = null;
  }
}

const filters = [
  { value: "", label: "全部" },
  { value: "pending", label: "待处理" },
  { value: "processing", label: "处理中" },
  { value: "resolved", label: "已解决" },
];

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)));

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const params = new URLSearchParams({ page: String(page.value), page_size: String(pageSize) });
    if (status.value) params.set("status", status.value);
    const data = await api<{ items: FeedbackRow[]; total: number }>(`/admin/feedback?${params}`);
    items.value = data.items;
    total.value = data.total;
    addedCandidates.value = {};
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    loading.value = false;
  }
}

function setStatus(next: string) {
  status.value = next;
  page.value = 1;
  load();
}

function goto(next: number) {
  page.value = Math.min(totalPages.value, Math.max(1, next));
  load();
}

function startResolve(item: FeedbackRow) {
  resolving.value = item.id;
  resolution.value = item.resolution || "";
  flash.value = "";
}

async function patch(item: FeedbackRow, next: string, note = "") {
  busy.value = item.id;
  error.value = "";
  flash.value = "";
  try {
    await api(`/admin/feedback/${item.id}`, { method: "PATCH", body: { status: next, resolution: note } });
    flash.value = next === "resolved" ? "已标记为已解决。" : "已受理，正在处理。";
    resolving.value = null;
    resolution.value = "";
    await load();
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    busy.value = null;
  }
}

onMounted(load);
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        title="用户反馈"
        subtitle="学生在回答下方的「有帮助 / 需改进」反馈。标记已解决时必须说明处理结果，便于回看当时的判断。"
      >
        <template #actions>
          <RouterLink class="btn btn-quiet btn-sm" to="/admin/knowledge-gaps?tab=eval" data-testid="goto-eval-tab">
            评测候选库
          </RouterLink>
          <button class="btn btn-quiet btn-sm" type="button" @click="load">刷新</button>
        </template>
      </PageHeader>

      <div class="toolbar">
        <div class="segmented">
          <button
            v-for="item in filters"
            :key="item.value"
            type="button"
            :class="{ active: status === item.value }"
            @click="setStatus(item.value)"
          >
            {{ item.label }}
          </button>
        </div>
        <span class="caption num">共 {{ total }} 条</span>
      </div>

      <p v-if="flash" class="banner banner-ok">{{ flash }}</p>
      <p v-if="error" class="banner banner-error">{{ error }}</p>

      <div v-if="loading" class="skeleton" style="height: 200px" />

      <EmptyState
        v-else-if="!items.length"
        :title="status ? '该状态下没有反馈' : '还没有收到反馈'"
        description="学生点踩或点赞后会出现在这里。"
      />

      <div v-else class="list">
        <article v-for="item in items" :key="item.id" class="card item">
          <header class="item__head">
            <div class="item__title">
              <span class="rating" :class="item.rating">
                <ThumbsUp v-if="item.rating === 'up'" :size="13" />
                <ThumbsDown v-else :size="13" />
                {{ item.rating === "up" ? "有帮助" : "需改进" }}
              </span>
              <p class="question">{{ item.question?.trim() || "（未能配对原问题）" }}</p>
            </div>
            <StatusTag :status="item.status" />
          </header>

          <p class="answer">{{ item.answer_preview || "（回答正文已不可用）" }}</p>

          <div class="item__meta">
            <span v-if="item.issue_type" class="tag tag-info">{{ item.issue_type }}</span>
            <span class="caption">{{ item.owner }}</span>
            <span class="caption num">{{ formatDateTime(item.created_at) }}</span>
            <RouterLink
              v-if="item.conversation_id != null"
              class="text-link"
              :to="`/admin/messages/${item.conversation_id}`"
              :data-testid="`feedback-context-link-${item.id}`"
            >
              查看上下文
            </RouterLink>
            <RouterLink
              v-if="item.conversation_id != null"
              class="text-link"
              :to="`/assistant/${item.conversation_id}`"
              :data-testid="`feedback-reask-link-${item.id}`"
            >
              去助手复问
            </RouterLink>
          </div>

          <p v-if="item.comment" class="comment">“{{ item.comment }}”</p>

          <div v-if="item.status === 'resolved'" class="resolved">
            <span class="caption">处理说明</span>
            <p>{{ item.resolution || "（未填写）" }}</p>
          </div>

          <div v-if="resolving === item.id" class="resolve-form">
            <textarea
              v-model="resolution"
              class="textarea"
              rows="3"
              placeholder="写清处理结果，例如：该条款已在新版本中更新，已替换旧版本并重新发布。"
            />
            <div class="row">
              <button class="btn btn-primary btn-sm" type="button" :disabled="busy === item.id" @click="patch(item, 'resolved', resolution)">
                确认已解决
              </button>
              <button class="btn btn-quiet btn-sm" type="button" @click="resolving = null">取消</button>
            </div>
          </div>

          <div v-else-if="item.status !== 'resolved'" class="item__actions">
            <button
              v-if="item.status === 'pending'"
              class="btn btn-secondary btn-sm"
              type="button"
              :disabled="busy === item.id"
              @click="patch(item, 'processing')"
            >
              受理
            </button>
            <button class="btn btn-primary btn-sm" type="button" @click="startResolve(item)">标记已解决</button>
            <template v-if="item.rating === 'down'">
              <button
                v-if="candidateIdFor(item) != null"
                class="btn btn-quiet btn-sm eval-added"
                type="button"
                disabled
                :data-testid="`feedback-eval-added-${item.id}`"
              >
                已入候选 #{{ candidateIdFor(item) }}
              </button>
              <button
                v-else
                class="btn btn-secondary btn-sm"
                type="button"
                :disabled="addingEvalId === item.id"
                :data-testid="`feedback-add-eval-${item.id}`"
                @click="addToEvalCandidate(item)"
              >
                <PlusCircle :size="13" />
                {{ addingEvalId === item.id ? "入库中…" : "加入评测候选" }}
              </button>
            </template>
          </div>

          <div v-else-if="item.rating === 'down'" class="item__actions">
            <button
              v-if="candidateIdFor(item) != null"
              class="btn btn-quiet btn-sm eval-added"
              type="button"
              disabled
              :data-testid="`feedback-eval-added-${item.id}`"
            >
              已入候选 #{{ candidateIdFor(item) }}
            </button>
            <button
              v-else
              class="btn btn-secondary btn-sm"
              type="button"
              :disabled="addingEvalId === item.id"
              :data-testid="`feedback-add-eval-${item.id}`"
              @click="addToEvalCandidate(item)"
            >
              <PlusCircle :size="13" />
              {{ addingEvalId === item.id ? "入库中…" : "加入评测候选" }}
            </button>
          </div>
        </article>
      </div>

      <div v-if="items.length" class="pager">
        <span class="caption num">共 {{ total }} 条</span>
        <div class="row">
          <button class="btn btn-sm btn-quiet" type="button" :disabled="page <= 1" @click="goto(page - 1)">上一页</button>
          <span class="caption num">{{ page }} / {{ totalPages }}</span>
          <button class="btn btn-sm btn-quiet" type="button" :disabled="page >= totalPages" @click="goto(page + 1)">下一页</button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.toolbar {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-bottom: 16px;
  flex-wrap: wrap;
}

.list {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.item__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.item__title {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  min-width: 0;
}

.rating {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  font-weight: 600;
  border-radius: var(--r-pill);
  padding: 3px 10px;
  background: var(--well);
  color: var(--ink-2);
}

.rating.down {
  background: var(--color-danger-bg);
  color: var(--color-danger);
}

.rating.up {
  background: var(--color-success-bg);
  color: var(--color-success);
}

.question {
  font-size: 15px;
  font-weight: 600;
}

.answer {
  font-size: 13.5px;
  color: var(--ink-3);
  line-height: 1.7;
  border-left: 2px solid var(--line-2);
  padding-left: 12px;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.item__meta {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 12px;
  flex-wrap: wrap;
}

.comment {
  margin-top: 12px;
  font-size: 13px;
  color: var(--ink);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  border-radius: var(--r-sm);
  padding: 10px 12px;
}

.resolved {
  margin-top: 12px;
  background: color-mix(in srgb, var(--good) 14%, transparent);
  border-radius: var(--r-sm);
  padding: 10px 12px;
  font-size: 13px;
  color: var(--good);
}

.resolved p {
  margin-top: 2px;
}

.resolve-form {
  margin-top: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.item__actions {
  margin-top: 14px;
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.eval-added {
  color: var(--color-success);
  background: var(--color-success-bg);
}

.banner {
  border-radius: var(--r-md);
  padding: 12px 16px;
  font-size: 13px;
  margin-bottom: 16px;
}

.banner-ok {
  background: color-mix(in srgb, var(--good) 14%, transparent);
  color: var(--good);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--good) 30%, transparent);
}

.banner-error {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--bad) 30%, transparent);
}

.pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 4px 0;
}
</style>
