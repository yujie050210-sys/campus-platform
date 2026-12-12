<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ArrowRight, Upload } from "lucide-vue-next";
import PageHeader from "../../components/PageHeader.vue";
import StatusTag from "../../components/StatusTag.vue";
import RagMetricsPanel from "./RagMetricsPanel.vue";
import { api, ApiError, formatDateTime } from "../../api/client";
import type { AdminOverview } from "../../api/types";

const router = useRouter();
const data = ref<AdminOverview | null>(null);
const loading = ref(true);
const error = ref("");

async function load() {
  loading.value = true;
  error.value = "";
  try {
    data.value = await api<AdminOverview>("/admin/overview");
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    loading.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        title="管理概览"
        :subtitle="`统计日期 ${data?.date || ''}。指标口径来自真实业务数据，读取失败不会显示 0。`"
      >
        <template #actions>
          <button class="btn btn-primary btn-sm" type="button" @click="router.push('/admin/documents/new')">
            <Upload :size="14" /> 上传文档
          </button>
        </template>
      </PageHeader>

      <p v-if="error" class="error-banner">{{ error }} <button class="text-link" @click="load">重试</button></p>
      <div v-if="loading" class="skeleton" style="height: 100px" />

      <template v-else-if="data">
        <section class="metric-band">
          <div>
            <p class="metric-label">校园文档</p>
            <p class="metric-value num">{{ data.documents }}</p>
          </div>
          <div>
            <p class="metric-label">已发布版本</p>
            <p class="metric-value num">{{ data.published_versions }}</p>
          </div>
          <div>
            <p class="metric-label">待审核版本</p>
            <p class="metric-value num">{{ data.pending_versions }}</p>
          </div>
          <div>
            <p class="metric-label">失败任务</p>
            <p class="metric-value num">{{ data.failed_tasks }}</p>
          </div>
          <div>
            <p class="metric-label">待处理反馈</p>
            <p class="metric-value num">{{ data.pending_feedback }}</p>
          </div>
          <div>
            <p class="metric-label">校园问答会话</p>
            <p class="metric-value num">{{ data.campus_conversations }}</p>
          </div>
        </section>
        <p class="fine-print metric-note">{{ data.metric_note }}</p>
      </template>

      <RagMetricsPanel class="rag-section" />

      <template v-if="!loading && data">
        <div class="grid-2 lists">
          <section class="card">
            <header class="row-between">
              <h2 class="tagline">待审核版本</h2>
              <RouterLink class="text-link" to="/admin/documents">全部文档</RouterLink>
            </header>
            <p v-if="!data.pending_list.length" class="caption empty">没有待审核版本。</p>
            <ul v-else class="rows">
              <li v-for="item in data.pending_list" :key="item.version_id">
                <div>
                  <p class="row-title">{{ item.title }}</p>
                  <p class="caption num">v{{ item.version_no }} · {{ formatDateTime(item.updated_at) }}</p>
                </div>
                <RouterLink class="btn btn-sm btn-secondary" :to="`/admin/versions/${item.version_id}`">审核</RouterLink>
              </li>
            </ul>
          </section>

          <section class="card">
            <header class="row-between">
              <h2 class="tagline">构建失败</h2>
              <RouterLink class="text-link" to="/admin/tasks">构建任务</RouterLink>
            </header>
            <p v-if="!data.failed_list.length" class="caption empty">没有失败任务。</p>
            <ul v-else class="rows">
              <li v-for="item in data.failed_list" :key="item.task_id">
                <div>
                  <p class="row-title">{{ item.title }}</p>
                  <p class="caption">{{ item.error }}</p>
                </div>
                <RouterLink class="btn btn-sm btn-secondary" :to="`/admin/tasks?task=${item.task_id}`">查看</RouterLink>
              </li>
            </ul>
          </section>
        </div>

        <div class="quick">
          <RouterLink class="quick-card" to="/admin/messages">
            <span class="quick-title">校园问答记录</span>
            <span class="caption">核对检索片段、引用与耗时</span>
            <ArrowRight :size="14" class="quick-arrow" />
          </RouterLink>
          <RouterLink class="quick-card" to="/admin/feedback">
            <span class="quick-title">用户反馈</span>
            <span class="caption">处理回答错误、资料过期等问题</span>
            <ArrowRight :size="14" class="quick-arrow" />
          </RouterLink>
          <RouterLink class="quick-card" to="/admin/chat-reports">
            <span class="quick-title">聊天治理</span>
            <span class="caption">举报、隐藏消息与禁言记录</span>
            <ArrowRight :size="14" class="quick-arrow" />
          </RouterLink>
        </div>

        <section class="card notice">
          <h2 class="tagline">数据边界</h2>
          <p class="caption">
            管理端只开放校园问答与校园文档。学生的私人资料、私人会话与打卡心得默认没有全文入口；
            Agent 运行记录只向本人展示详情，管理员仅能看到脱敏的错误与成本元数据。
          </p>
          <StatusTag status="published" label="首版边界" />
        </section>
      </template>
    </div>
  </div>
</template>

<style scoped>
.metric-band {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  border-top: 1px solid var(--color-hairline);
  border-bottom: 1px solid var(--color-hairline);
  padding: 20px 0;
}

.metric-band > div {
  padding: 0 20px;
  border-left: 1px solid var(--color-divider);
}

.metric-band > div:first-child {
  border-left: 0;
  padding-left: 0;
}

.metric-label {
  font-size: 12px;
  color: var(--color-muted);
  margin-bottom: 8px;
}

.metric-value {
  font-size: 28px;
  font-weight: 600;
  letter-spacing: -0.4px;
  line-height: 1.1;
}

.metric-note {
  margin-top: 8px;
}

.rag-section {
  margin-top: 24px;
}

.lists {
  margin-top: 28px;
}

.rows {
  list-style: none;
  padding: 0;
  margin: 10px 0 0;
}

.rows li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 0;
  border-top: 1px solid var(--color-divider);
}

.row-title {
  font-size: 14px;
  line-height: 1.4;
}

.empty {
  padding: 20px 0 8px;
}

.quick {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
  margin-top: 24px;
}

.quick-card {
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-lg);
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  color: var(--color-ink);
  position: relative;
}

.quick-card:hover {
  border-color: var(--color-primary);
  text-decoration: none;
}

.quick-title {
  font-size: 15px;
  font-weight: 600;
}

.quick-arrow {
  position: absolute;
  right: 18px;
  top: 22px;
  color: var(--color-muted);
}

.notice {
  margin-top: 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
}

.error-banner {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  border-radius: var(--radius-md);
  padding: 12px 16px;
  font-size: 13px;
}

@media (max-width: 1023px) {
  .metric-band {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 16px 0;
  }
  .metric-band > div:nth-child(4) {
    border-left: 0;
    padding-left: 0;
  }
  .quick {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 640px) {
  .metric-band {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .metric-band > div:nth-child(odd) {
    border-left: 0;
    padding-left: 0;
  }
}
</style>
