<script setup lang="ts">
/**
 * 校园文档构建任务列表 · R10 P2-A
 * - 行级重试走 POST /admin/tasks/{task_id}/retry，带 X-Idempotency-Key（网络重发复用原键，新动作新键，按行防重）
 * - 手动重试严格以 can_retry 为准（移除前端 attempt < 3 / 已达上限推断），覆盖 failed 与 dead_letter
 * - 409 TASK_RUNNING / INVALID_STATE 显式展示原因并刷新列表；StatusTag 传业务标签避免显示「专注中」
 */
import { computed, onMounted, ref } from "vue";
import { RotateCcw } from "lucide-vue-next";
import PageHeader from "../../components/PageHeader.vue";
import StatusTag from "../../components/StatusTag.vue";
import EmptyState from "../../components/EmptyState.vue";
import { api, ApiError, formatDateTime, newIdempotencyKey } from "../../api/client";
import { isNetworkError } from "../../offline/network";
import type { DocumentVersion, IngestionTaskRow } from "../../api/types";

const items = ref<IngestionTaskRow[]>([]);
const total = ref(0);
const loading = ref(true);
const error = ref("");
const flash = ref("");
const retryingIds = ref<Set<number>>(new Set());
const pendingRetryKeys = new Map<number, string>();

const status = ref("");
const page = ref(1);
const pageSize = 20;
let loadSeq = 0;

const filters = [
  { value: "", label: "全部" },
  { value: "queued", label: "排队中" },
  { value: "running", label: "构建中" },
  { value: "succeeded", label: "已完成" },
  { value: "failed", label: "失败" },
  { value: "dead_letter", label: "死信" },
];

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)));

const pageBuildingCount = computed(
  () => items.value.filter((item) => item.status === "running" || item.status === "queued").length,
);

function canRetryTask(task: IngestionTaskRow): boolean {
  if (typeof task.can_retry === "boolean") return task.can_retry;
  return task.status === "failed" || task.status === "dead_letter";
}

function isRowRetrying(taskId: number): boolean {
  return retryingIds.value.has(taskId);
}

function setRowRetrying(taskId: number, active: boolean) {
  const next = new Set(retryingIds.value);
  if (active) next.add(taskId);
  else next.delete(taskId);
  retryingIds.value = next;
}

async function load() {
  const seq = ++loadSeq;
  loading.value = true;
  error.value = "";
  try {
    const params = new URLSearchParams({ page: String(page.value), page_size: String(pageSize) });
    if (status.value) params.set("status", status.value);
    const data = await api<{ items: IngestionTaskRow[]; total: number }>(`/admin/tasks?${params}`);
    if (seq !== loadSeq) return;
    items.value = Array.isArray(data.items) ? data.items : [];
    total.value = typeof data.total === "number" ? data.total : items.value.length;
  } catch (err) {
    if (seq !== loadSeq) return;
    error.value = err instanceof ApiError ? err.message : "加载构建任务失败";
  } finally {
    if (seq === loadSeq) loading.value = false;
  }
}

function setStatus(next: string) {
  status.value = next;
  page.value = 1;
  void load();
}

function goto(next: number) {
  page.value = Math.min(totalPages.value, Math.max(1, next));
  void load();
}

async function retry(task: IngestionTaskRow) {
  if (!canRetryTask(task) || isRowRetrying(task.id)) return;
  setRowRetrying(task.id, true);
  error.value = "";
  flash.value = "";

  // 同一次操作网络失败后重发复用原幂等键；新动作生成新键
  const idempotencyKey = pendingRetryKeys.get(task.id) ?? newIdempotencyKey();
  pendingRetryKeys.set(task.id, idempotencyKey);

  try {
    const version = await api<DocumentVersion>(`/admin/tasks/${task.id}/retry`, {
      method: "POST",
      headers: { "X-Idempotency-Key": idempotencyKey },
    });
    pendingRetryKeys.delete(task.id);

    const docName = task.document_title || `版本 #${task.version_id}`;
    const verLabel = `v${version?.version_no ?? task.version_no}`;
    const buildState = version?.build_state || "";
    const verStatus = version?.status || "";

    await load();

    if (buildState === "failed" || verStatus === "failed") {
      error.value = `任务 #${task.id}（《${docName}》${verLabel}）重试后构建失败：${version?.error_message || "请检查文件或日志"}`;
    } else if (buildState === "queued" || buildState === "running" || verStatus === "processing") {
      flash.value = `已重新触发任务 #${task.id}（《${docName}》${verLabel}），当前处于排队/构建中。`;
    } else {
      flash.value = `任务 #${task.id}（《${docName}》${verLabel}）已重新构建完成。`;
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      pendingRetryKeys.delete(task.id);
      const reason =
        err.code === "TASK_RUNNING"
          ? `任务正在构建中：${err.message || "该任务或同版本已有构建进行中"}`
          : err.code === "INVALID_STATE"
            ? `当前状态不可重试：${err.message || "任务或版本状态已变更"}`
            : err.message || "任务状态冲突，已刷新列表";
      await load();
      error.value = reason;
    } else if (isNetworkError(err)) {
      // 网络中断：保留该行幂等键，便于用户安全重发
      error.value = `网络异常，任务 #${task.id} 重试结果未确认；再次点击「重试」将复用同一幂等键安全重发。`;
    } else {
      pendingRetryKeys.delete(task.id);
      error.value = err instanceof ApiError ? err.message : "重试构建失败，请稍后重试";
    }
  } finally {
    setRowRetrying(task.id, false);
  }
}

function stageLabel(stage: string): string {
  const map: Record<string, string> = {
    queued: "排队",
    parse: "解析",
    chunk: "切分",
    embed: "向量化",
    done: "完成",
    failed: "失败",
    dead_letter: "死信",
    canceled: "已取消",
  };
  return map[stage] || stage;
}

function taskStatusLabel(st: string): string {
  const map: Record<string, string> = {
    queued: "排队中",
    running: "构建中",
    succeeded: "构建完成",
    failed: "构建失败",
    dead_letter: "死信",
    canceled: "已取消",
  };
  return map[st] || st;
}

onMounted(() => {
  void load();
});
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        title="构建任务"
        subtitle="上传后的解析与索引构建记录。自动重试最多 3 次；失败或死信任务若可重试，可按任务行手动重新触发。"
      >
        <template #actions>
          <button class="btn btn-secondary btn-sm" type="button" @click="load">刷新</button>
        </template>
      </PageHeader>

      <div class="toolbar">
        <div class="segmented" role="tablist" aria-label="任务状态筛选">
          <button
            v-for="item in filters"
            :key="item.value"
            type="button"
            :class="{ active: status === item.value }"
            :data-testid="`tasks-filter-${item.value || 'all'}`"
            @click="setStatus(item.value)"
          >
            {{ item.label }}
          </button>
        </div>
        <span v-if="pageBuildingCount" class="tag tag-info num" data-testid="tasks-page-running-count">
          本页构建中 {{ pageBuildingCount }} 个
        </span>
      </div>

      <p v-if="flash" class="banner banner-ok" data-testid="tasks-flash">{{ flash }}</p>
      <p v-if="error" class="banner banner-error" data-testid="tasks-error">{{ error }}</p>

      <div v-if="loading" class="skeleton" style="height: 200px; border-radius: var(--r-lg)" />

      <EmptyState
        v-else-if="!items.length"
        :title="status ? '没有该状态的任务' : '还没有构建任务'"
        :description="status ? '换一个状态筛选看看。' : '上传文档后会自动创建构建任务。'"
      >
        <RouterLink class="btn btn-primary btn-sm" to="/admin/documents/new">上传文档</RouterLink>
      </EmptyState>

      <div v-else class="table-wrap card tasks-table-card">
        <table class="data">
          <thead>
            <tr>
              <th>文档 / 任务</th>
              <th>阶段</th>
              <th>状态</th>
              <th>自动尝试</th>
              <th>进度</th>
              <th>失败原因</th>
              <th>更新时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="task in items" :key="task.id" :data-testid="`task-row-${task.id}`">
              <td>
                <RouterLink class="doc-link" :to="`/admin/versions/${task.version_id}`">
                  {{ task.document_title || "（文档已删除）" }}
                </RouterLink>
                <p class="caption num">v{{ task.version_no }} · 任务 #{{ task.id }}</p>
              </td>
              <td>{{ stageLabel(task.stage) }}</td>
              <td>
                <StatusTag :status="task.status" :label="taskStatusLabel(task.status)" />
              </td>
              <td class="num">
                <span>自动 {{ task.attempt }} 次</span>
                <span v-if="task.is_dead_letter || task.status === 'dead_letter'" class="dead-letter-note">
                  已入死信
                </span>
              </td>
              <td>
                <div class="progress" :title="`${Math.round(task.progress * 100)}%`">
                  <span
                    :style="{ transform: `scaleX(${Math.max(0, Math.min(1, task.progress))})` }"
                    :class="{ failed: task.status === 'failed' || task.status === 'dead_letter' }"
                  />
                </div>
              </td>
              <td class="reason" :title="task.error_message || undefined">{{ task.error_message || "—" }}</td>
              <td class="num">{{ formatDateTime(task.updated_at) }}</td>
              <td>
                <div class="row">
                  <button
                    v-if="canRetryTask(task)"
                    class="btn btn-sm btn-secondary"
                    type="button"
                    :disabled="isRowRetrying(task.id)"
                    :data-testid="`task-retry-btn-${task.id}`"
                    @click="retry(task)"
                  >
                    <RotateCcw :size="13" /> {{ isRowRetrying(task.id) ? "重试中…" : "重试此任务" }}
                  </button>
                  <RouterLink class="text-link" :to="`/admin/versions/${task.version_id}`">查看</RouterLink>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="items.length" class="pager">
        <span class="caption num">共 {{ total }} 条</span>
        <div class="row">
          <button class="btn btn-sm btn-secondary" type="button" :disabled="page <= 1" @click="goto(page - 1)">
            上一页
          </button>
          <span class="caption num">{{ page }} / {{ totalPages }}</span>
          <button
            class="btn btn-sm btn-secondary"
            type="button"
            :disabled="page >= totalPages"
            @click="goto(page + 1)"
          >
            下一页
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 16px;
  flex-wrap: wrap;
}

.tasks-table-card {
  padding: 0;
  overflow-x: auto;
}

.doc-link {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
}

.dead-letter-note {
  display: block;
  font-size: 11px;
  color: var(--bad);
  margin-top: 2px;
}

@media (hover: hover) and (pointer: fine) {
  .doc-link:hover {
    color: var(--accent-deep);
  }
}

.progress {
  position: relative;
  width: 96px;
  height: 6px;
  border-radius: var(--r-pill);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  overflow: hidden;
}

.progress span {
  position: absolute;
  inset: 0;
  background: var(--accent-data);
  border-radius: var(--r-pill);
  transform-origin: left center;
}

.progress span.failed {
  background: var(--bad);
}

.reason {
  max-width: 220px;
  font-size: 12.5px;
  color: var(--ink-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.banner {
  border-radius: var(--r-md);
  padding: 12px 16px;
  font-size: 13px;
  margin-bottom: 16px;
}

.banner-ok {
  background: var(--pill-good-bg);
  color: var(--pill-good-ink);
}

.banner-error {
  background: var(--pill-bad-bg);
  color: var(--pill-bad-ink);
}

.pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 4px 0;
}
</style>
