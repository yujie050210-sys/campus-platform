<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import PageHeader from "../../components/PageHeader.vue";
import StatusTag from "../../components/StatusTag.vue";
import EmptyState from "../../components/EmptyState.vue";
import { api, ApiError, formatDateTime } from "../../api/client";
import type { AdminConversationRow } from "../../api/types";

const route = useRoute();
const router = useRouter();

const items = ref<AdminConversationRow[]>([]);
const total = ref(0);
const loading = ref(true);
const error = ref("");

const q = ref(String(route.query.q || ""));
const page = ref(Number(route.query.page || 1));
const pageSize = 20;

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)));

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const params = new URLSearchParams({ page: String(page.value), page_size: String(pageSize) });
    if (q.value) params.set("q", q.value);
    const data = await api<{ items: AdminConversationRow[]; total: number }>(`/admin/messages?${params}`);
    items.value = data.items;
    total.value = data.total;
    await router.replace({
      query: { ...(q.value ? { q: q.value } : {}), ...(page.value > 1 ? { page: String(page.value) } : {}) },
    });
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    loading.value = false;
  }
}

function search() {
  page.value = 1;
  load();
}

function goto(next: number) {
  page.value = Math.min(totalPages.value, Math.max(1, next));
  load();
}

onMounted(load);
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        title="校园问答记录"
        subtitle="仅包含校园知识范围的公开问答，用于核查引用与回答质量；不展示学习计划、专注记录与个人资料内容。"
      />

      <div class="toolbar card">
        <input v-model="q" class="input" placeholder="按问题标题搜索" @keyup.enter="search" />
        <button class="btn btn-primary btn-sm" type="button" @click="search">查询</button>
        <button v-if="q" class="btn btn-quiet btn-sm" type="button" @click="q = ''; search()">清空</button>
        <span class="grow" />
        <span class="caption num">共 {{ total }} 个会话</span>
      </div>

      <p v-if="error" class="banner banner-error">{{ error }}</p>

      <div v-if="loading" class="skeleton" style="height: 200px" />

      <EmptyState
        v-else-if="!items.length"
        :title="q ? '没有匹配的会话' : '还没有校园问答'"
        :description="q ? '换个关键词再试。' : '学生在 AI 助手中提问后会出现在这里。'"
      />

      <div v-else class="table-wrap">
        <table class="data">
          <thead>
            <tr>
              <th>问题</th>
              <th>提问者</th>
              <th>最近回答</th>
              <th>消息数</th>
              <th>最近活动</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in items" :key="item.id">
              <td>
                <RouterLink class="conv-link" :to="`/admin/messages/${item.id}`">{{ item.title || "（未命名会话）" }}</RouterLink>
              </td>
              <td>
                {{ item.owner || "—" }}
                <p class="caption">{{ item.owner_department }}</p>
              </td>
              <td>
                <StatusTag v-if="item.last_status" :status="item.last_status" />
                <span v-else class="caption">—</span>
              </td>
              <td class="num">{{ item.message_count }}</td>
              <td class="num">{{ formatDateTime(item.last_message_at) }}</td>
              <td>
                <RouterLink class="text-link" :to="`/admin/messages/${item.id}`">查看对话</RouterLink>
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
  gap: 10px;
  padding: 14px 16px;
  margin-bottom: 16px;
  flex-wrap: wrap;
}

.toolbar .input {
  width: 280px;
}

.conv-link {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
}

@media (hover: hover) and (pointer: fine) {

.conv-link:hover {
  color: var(--accent-deep);
}
}

.banner {
  border-radius: var(--r-md);
  padding: 12px 16px;
  font-size: 13px;
  margin-bottom: 16px;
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

@media (max-width: 734px) {
  .toolbar .input {
    width: 100%;
  }
}
</style>
