<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { Upload } from "lucide-vue-next";
import PageHeader from "../../components/PageHeader.vue";
import EmptyState from "../../components/EmptyState.vue";
import StatusTag from "../../components/StatusTag.vue";
import { api, ApiError, formatDate } from "../../api/client";
import type { LibraryDocument } from "../../api/types";

const route = useRoute();
const router = useRouter();

const items = ref<LibraryDocument[]>([]);
const total = ref(0);
const loading = ref(true);
const error = ref("");

const q = ref(String(route.query.q || ""));
const status = ref(String(route.query.status || ""));
const category = ref(String(route.query.category || ""));
const page = ref(Number(route.query.page || 1));
const pageSize = 20;

const categories = ["教务制度", "学籍管理", "奖助学金", "培养方案", "毕业设计", "课程资料", "综合"];
const statuses = [
  { value: "", label: "全部状态" },
  { value: "published", label: "已发布" },
  { value: "ready", label: "待审核" },
  { value: "processing", label: "处理中" },
  { value: "failed", label: "处理失败" },
  { value: "withdrawn", label: "已下架" },
];

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)));

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const params = new URLSearchParams({ page: String(page.value), page_size: String(pageSize) });
    if (q.value) params.set("q", q.value);
    if (status.value) params.set("status", status.value);
    if (category.value) params.set("category", category.value);
    const data = await api<{ items: LibraryDocument[]; total: number }>(`/admin/documents?${params}`);
    items.value = data.items;
    total.value = data.total;
    await router.replace({ query: { ...(q.value ? { q: q.value } : {}), ...(status.value ? { status: status.value } : {}), ...(category.value ? { category: category.value } : {}), ...(page.value > 1 ? { page: String(page.value) } : {}) } });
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

function reset() {
  q.value = "";
  status.value = "";
  category.value = "";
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
      <PageHeader title="知识文档" subtitle="列表主体是逻辑文档；版本数量与可用范围来自后端，不把多个版本压成“唯一最新版”。">
        <template #actions>
          <RouterLink class="btn btn-primary btn-sm" to="/admin/documents/new"><Upload :size="14" /> 上传文档</RouterLink>
        </template>
      </PageHeader>

      <div class="toolbar card">
        <input v-model="q" class="input" placeholder="按标题搜索" @keyup.enter="search" />
        <select v-model="category" class="select" @change="search">
          <option value="">全部分类</option>
          <option v-for="item in categories" :key="item" :value="item">{{ item }}</option>
        </select>
        <select v-model="status" class="select" @change="search">
          <option v-for="item in statuses" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
        <button class="btn btn-primary btn-sm" type="button" @click="search">查询</button>
        <button class="btn btn-quiet btn-sm" type="button" @click="reset">重置</button>
      </div>

      <p v-if="error" class="error-banner">{{ error }} <button class="text-link" @click="load">重试</button></p>

      <div v-if="loading" class="table-wrap">
        <div class="skeleton" style="height: 200px; margin: 16px" />
      </div>

      <EmptyState v-else-if="!items.length && !q && !status && !category" title="还没有上传文档" description="上传第一份校园公开资料，构建成功后可审核发布。">
        <RouterLink class="btn btn-primary btn-sm" to="/admin/documents/new">上传文档</RouterLink>
      </EmptyState>
      <EmptyState v-else-if="!items.length" title="没有符合条件的记录" description="可以调整筛选条件后重试。">
        <button class="btn btn-secondary btn-sm" type="button" @click="reset">重置筛选</button>
      </EmptyState>

      <div v-else class="table-wrap">
        <table class="data">
          <thead>
            <tr>
              <th>文档标题</th>
              <th>分类</th>
              <th>版本</th>
              <th>可用范围</th>
              <th>最近更新</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="doc in items" :key="doc.id">
              <td>
                <RouterLink :to="`/admin/documents/${doc.id}`" class="doc-link">{{ doc.title }}</RouterLink>
                <span v-if="doc.is_demo" class="tag tag-warning">演示</span>
                <p class="caption">{{ doc.latest_version?.publisher }}</p>
              </td>
              <td>{{ doc.category }}</td>
              <td>
                <div class="row">
                  <span class="num">v{{ doc.latest_version?.version_no || "—" }}</span>
                  <StatusTag v-if="doc.latest_version" :status="doc.latest_version.status" />
                </div>
              </td>
              <td>
                <div class="scope-tags">
                  <span v-for="(item, i) in doc.available_scopes" :key="i" class="tag">
                    v{{ item.version_no }} · {{ item.grades.length ? item.grades.join("、") : "不限" }}
                  </span>
                  <span v-if="!doc.available_scopes.length" class="caption">尚未发布</span>
                </div>
              </td>
              <td class="num">{{ formatDate(doc.latest_version?.created_at) }}</td>
              <td>
                <RouterLink class="text-link" :to="`/admin/documents/${doc.id}`">查看</RouterLink>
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
  gap: 10px;
  padding: 14px;
  align-items: center;
  flex-wrap: wrap;
  margin-bottom: 20px;
}

.toolbar .input {
  width: 240px;
}

.toolbar .select {
  width: 150px;
}

.doc-link {
  font-size: 14px;
  color: var(--color-ink);
  font-weight: 600;
}

.doc-link:hover {
  color: var(--color-primary);
}

td .tag {
  margin-left: 6px;
}

.scope-tags {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}

.pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 4px 0;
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
  .toolbar .input,
  .toolbar .select {
    width: 100%;
  }
}
</style>
