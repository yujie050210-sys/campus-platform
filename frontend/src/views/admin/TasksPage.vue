<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { RotateCcw } from "lucide-vue-next";
import PageHeader from "../../components/PageHeader.vue";
import StatusTag from "../../components/StatusTag.vue";
import EmptyState from "../../components/EmptyState.vue";
import { api, ApiError, formatDateTime } from "../../api/client";
import type { IngestionTaskRow } from "../../api/types";

const items = ref<IngestionTaskRow[]>([]);
const total = ref(0);
const loading = ref(true);
const error = ref("");
const flash = ref("");
const retrying = ref<number | null>(null);

const status = ref("");
const page = ref(1);
const pageSize = 20;

const filters = [
  { value: "", label: "全部" },
  { value: "running", label: "构建中" },
  { value: "succeeded", label: "已完成" },
  { value: "failed", label: "失败" },
];

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)));

const runningCount = computed(() => items.value.filter((item) => item.status === "running").length);

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const params = new URLSearchParams({ page: String(page.value), page_size: String(pageSize) });
    if (status.value) params.set("status", status.value);
    const data = await api<{ items: IngestionTaskRow[]; total: number }>(`/admin/tasks?${params}`);
    items.value = data.items;
    total.value = data.total;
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

async function retry(task: IngestionTaskRow) {
  retrying.value = task.id;
  error.value = "";
  flash.value = "";
  try {
    await api(`/admin/versions/${task.version_id}/retry`, { method: "POST" });
    flash.value = `已重新触发《${task.document_title}》v${task.version_no} 的构建。`;
    await load();
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    retrying.value = null;
  }
}

function stageLabel(stage: string): string {
  const map: Record<string, string> = { parse: "解析", chunk: "切分", embed: "向量化", done: "完成", failed: "失败" };
  return map[stage] || stage;
}

onMounted(load);
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        title="构建任务"
        subtitle="上传后的解析与索引构建记录。失败可重试，最多 3 次；达上限后需修正文件重新上传。"
      >
        <template #actions>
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
        <span v-if="runningCount" class="caption">{{ runningCount }} 个任务正在构建</span>
      </div>

      <p v-if="flash" class="banner banner-ok">{{ flash }}</p>
      <p v-if="error" class="banner banner-error">{{ error }}</p>

      <div v-if="loading" class="skeleton" style="height: 200px" />

      <EmptyState
        v-else-if="!items.length"
        :title="status ? '没有该状态的任务' : '还没有构建任务'"
        :description="status ? '换一个状态看看。' : '上传文档后会自动创建构建任务。'"
      >
        <RouterLink class="btn btn-primary btn-sm" to="/admin/documents/new">上传文档</RouterLink>
      </EmptyState>

      <div v-else class="table-wrap">
        <table class="data">
          <thead>
            <tr>
              <th>文档</th>
              <th>阶段</th>
              <th>状态</th>
              <th>尝试</th>
              <th>进度</th>
              <th>失败原因</th>
              <th>更新时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="task in items" :key="task.id">
              <td>
                <RouterLink class="doc-link" :to="`/admin/versions/${task.version_id}`">
                  {{ task.document_title || "（文档已删除）" }}
                </RouterLink>
                <p class="caption num">v{{ task.version_no }}</p>
              </td>
              <td>{{ stageLabel(task.stage) }}</td>
              <td><StatusTag :status="task.status" /></td>
              <td class="num">{{ task.attempt }} / 3</td>
              <td>
                <div class="progress" :title="`${Math.round(task.progress * 100)}%`">
                  <span :style="{ width: `${Math.round(task.progress * 100)}%` }" :class="{ failed: task.status === 'failed' }" />
                </div>
              </td>
              <td class="reason">{{ task.error_message || "—" }}</td>
              <td class="num">{{ formatDateTime(task.updated_at) }}</td>
              <td>
                <button
                  v-if="task.status === 'failed' && task.attempt < 3"
                  class="btn btn-sm btn-quiet"
                  type="button"
                  :disabled="retrying === task.id"
                  @click="retry(task)"
                >
                  <RotateCcw :size="13" /> {{ retrying === task.id ? "重试中" : "重试" }}
                </button>
                <span v-else-if="task.status === 'failed'" class="caption">已达上限</span>
                <RouterLink v-else class="text-link" :to="`/admin/versions/${task.version_id}`">查看</RouterLink>
              </td>
            </tr>
          </tbody>
        </table>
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

.doc-link {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
}

@media (hover: hover) and (pointer: fine) {

.doc-link:hover {
  color: var(--accent-deep);
}
}

.progress {
  width: 96px;
  height: 6px;
  border-radius: var(--r-pill);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  overflow: hidden;
}

.progress span {
  display: block;
  height: 100%;
  background: var(--accent);
  border-radius: var(--r-pill);
}

.progress span.failed {
  background: var(--color-danger);
}

.reason {
  max-width: 220px;
  font-size: 12.5px;
  color: var(--ink-3);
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
