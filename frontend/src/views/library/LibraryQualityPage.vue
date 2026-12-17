<script setup lang="ts">
import { onMounted, provide, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ArrowRight, FileBarChart2 } from "lucide-vue-next";
import PageHeader, { PAGE_HEADER_EMBEDDED } from "../../components/PageHeader.vue";
import RagMetricsPanel from "../admin/RagMetricsPanel.vue";
import KnowledgeGapsPage from "../admin/KnowledgeGapsPage.vue";
import FeedbackPage from "../admin/FeedbackPage.vue";
import EvalCandidatesPanel from "../admin/EvalCandidatesPanel.vue";
import EvalReportPanel from "./EvalReportPanel.vue";
import { api, ApiError, formatDateTime } from "../../api/client";
import type { AdminOverview } from "../../api/types";

type QualitySection = "overview" | "gaps" | "feedback" | "candidates" | "report";

const VALID_SECTIONS = new Set<QualitySection>(["overview", "gaps", "feedback", "candidates", "report"]);

const route = useRoute();
const router = useRouter();
provide(PAGE_HEADER_EMBEDDED, true);

function resolveSection(): QualitySection {
  const raw = Array.isArray(route.query.section) ? route.query.section[0] : route.query.section;
  if (typeof raw === "string" && VALID_SECTIONS.has(raw as QualitySection)) {
    return raw as QualitySection;
  }
  return "overview";
}

const section = ref<QualitySection>(resolveSection());
const overview = ref<AdminOverview | null>(null);
const loadingOverview = ref(false);
const overviewError = ref("");

async function loadOverview() {
  loadingOverview.value = true;
  overviewError.value = "";
  try {
    overview.value = await api<AdminOverview>("/admin/overview");
  } catch (err) {
    overviewError.value = err instanceof ApiError ? err.message : "加载概览统计失败";
  } finally {
    loadingOverview.value = false;
  }
}

function switchSection(next: QualitySection) {
  if (section.value === next) return;
  section.value = next;
  void router.replace({ path: "/library/quality", query: { section: next } });
  if (next === "overview" && !overview.value && !loadingOverview.value) {
    void loadOverview();
  }
}

watch(
  () => route.query.section,
  () => {
    section.value = resolveSection();
    if (section.value === "overview" && !overview.value && !loadingOverview.value) {
      void loadOverview();
    }
  },
);

onMounted(() => {
  if (section.value === "overview") {
    void loadOverview();
  }
});
</script>

<template>
  <div class="page" data-testid="library-quality-page">
    <div class="container">
      <PageHeader
        eyebrow="知识库"
        title="知识库 · 质量"
        subtitle="观测检索指标、处理知识缺口与用户反馈、维护评测候选集，并只读查看离线 36 题评测报告。"
        :embedded="false"
      >
        <template #actions>
          <RouterLink class="btn btn-secondary btn-sm" to="/library/quality/eval-report">
            <FileBarChart2 :size="13" /> 独立评测报告页
          </RouterLink>
        </template>
      </PageHeader>

      <div class="qual-tabs" role="tablist" aria-label="质量分区切换">
        <div class="segmented">
          <button
            type="button"
            role="tab"
            :aria-selected="section === 'overview'"
            :class="{ active: section === 'overview' }"
            data-testid="quality-tab-overview"
            @click="switchSection('overview')"
          >
            指标概览
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="section === 'gaps'"
            :class="{ active: section === 'gaps' }"
            data-testid="quality-tab-gaps"
            @click="switchSection('gaps')"
          >
            知识缺口
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="section === 'feedback'"
            :class="{ active: section === 'feedback' }"
            data-testid="quality-tab-feedback"
            @click="switchSection('feedback')"
          >
            用户反馈
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="section === 'candidates'"
            :class="{ active: section === 'candidates' }"
            data-testid="quality-tab-candidates"
            @click="switchSection('candidates')"
          >
            评测候选
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="section === 'report'"
            :class="{ active: section === 'report' }"
            data-testid="quality-tab-report"
            @click="switchSection('report')"
          >
            评测报告（只读）
          </button>
        </div>
      </div>

      <!-- 1. 指标概览（吸收原管理概览真实统计 + RagMetricsPanel） -->
      <section v-if="section === 'overview'" class="stack" data-testid="quality-overview-section">
        <p v-if="overviewError" class="qual-error">
          {{ overviewError }} <button class="text-link" type="button" @click="loadOverview">重试</button>
        </p>
        <div v-if="loadingOverview" class="skeleton" style="height: 92px" />
        <template v-else-if="overview">
          <div class="qual-kpi-grid card">
            <div>
              <span class="caption">校园文档</span>
              <strong class="num qual-kpi__val">{{ overview.documents }}</strong>
            </div>
            <div>
              <span class="caption">已发布版本</span>
              <strong class="num qual-kpi__val">{{ overview.published_versions }}</strong>
            </div>
            <div>
              <span class="caption">待审核版本</span>
              <strong class="num qual-kpi__val">{{ overview.pending_versions }}</strong>
            </div>
            <div>
              <span class="caption">失败任务</span>
              <strong class="num qual-kpi__val">{{ overview.failed_tasks }}</strong>
            </div>
            <div>
              <span class="caption">待处理反馈</span>
              <strong class="num qual-kpi__val">{{ overview.pending_feedback }}</strong>
            </div>
            <div>
              <span class="caption">校园问答会话</span>
              <strong class="num qual-kpi__val">{{ overview.campus_conversations }}</strong>
            </div>
          </div>

          <div v-if="overview.pending_list.length || overview.failed_list.length" class="qual-alerts">
            <div v-if="overview.pending_list.length" class="card">
              <header class="row-between">
                <strong class="tagline">待审核版本（{{ overview.pending_list.length }}）</strong>
                <RouterLink class="text-link" to="/library/govern?section=documents">
                  前往治理 <ArrowRight :size="12" />
                </RouterLink>
              </header>
              <ul class="qual-mini-list">
                <li v-for="item in overview.pending_list.slice(0, 4)" :key="item.version_id">
                  <span>{{ item.title }} · v{{ item.version_no }}</span>
                  <RouterLink class="text-link" :to="`/admin/versions/${item.version_id}`">审核</RouterLink>
                </li>
              </ul>
            </div>

            <div v-if="overview.failed_list.length" class="card">
              <header class="row-between">
                <strong class="tagline">构建失败任务（{{ overview.failed_list.length }}）</strong>
                <RouterLink class="text-link" to="/library/govern?section=tasks">
                  查看任务 <ArrowRight :size="12" />
                </RouterLink>
              </header>
              <ul class="qual-mini-list">
                <li v-for="item in overview.failed_list.slice(0, 4)" :key="item.task_id">
                  <span>{{ item.title }}（{{ item.error }}）</span>
                  <span class="caption num">{{ formatDateTime(overview.date) }}</span>
                </li>
              </ul>
            </div>
          </div>
        </template>

        <RagMetricsPanel />
      </section>

      <!-- 2. 知识缺口（含从缺口补文档入口） -->
      <KnowledgeGapsPage v-else-if="section === 'gaps'" />

      <!-- 3. 用户反馈 -->
      <FeedbackPage v-else-if="section === 'feedback'" />

      <!-- 4. 评测候选 -->
      <EvalCandidatesPanel v-else-if="section === 'candidates'" />

      <!-- 5. 评测报告（只读） -->
      <EvalReportPanel v-else-if="section === 'report'" />
    </div>
  </div>
</template>

<style scoped>
.qual-tabs {
  margin-bottom: 16px;
}

/* 指标带：一条卡内的分栏，和 v4.css 的 .metric-band 同构 */
.qual-kpi-grid {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 0;
  padding: 0;
  overflow: hidden;
}

.qual-kpi-grid > div {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 14px 16px;
  border-left: 1px solid var(--line);
}

.qual-kpi-grid > div:first-child {
  border-left: 0;
}

.qual-kpi__val {
  font-family: var(--num);
  font-size: 24px;
  font-weight: 700;
  line-height: 1.15;
  color: var(--ink);
  font-variant-numeric: tabular-nums;
}

.qual-alerts {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}

.qual-mini-list {
  list-style: none;
  margin: 12px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
}

.qual-mini-list li {
  min-height: 44px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 0;
  border-top: 1px solid var(--line);
  font-size: 13px;
  line-height: 1.5;
  color: var(--ink-2);
}

.qual-mini-list li:first-child {
  border-top: 0;
}

.qual-error {
  padding: 12px 16px;
  border-radius: var(--r-sm);
  background: var(--color-danger-bg);
  color: var(--color-danger);
  font-size: 13px;
  line-height: 1.6;
}

@media (max-width: 1100px) {
  .qual-kpi-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }

  .qual-kpi-grid > div:nth-child(3n + 1) {
    border-left: 0;
  }

  .qual-kpi-grid > div:nth-child(n + 4) {
    border-top: 1px solid var(--line);
  }
}

@media (max-width: 960px) {
  .qual-alerts {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 640px) {
  .qual-kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .qual-kpi-grid > div:nth-child(3n + 1) {
    border-left: 1px solid var(--line);
  }

  .qual-kpi-grid > div:nth-child(2n + 1) {
    border-left: 0;
  }

  .qual-kpi-grid > div:nth-child(n + 3) {
    border-top: 1px solid var(--line);
  }
}
</style>
