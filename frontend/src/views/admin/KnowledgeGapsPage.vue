<script setup lang="ts">
import { computed, inject, onMounted, ref, watch } from "vue";
import { routeLocationKey, routerKey } from "vue-router";
import { FilePlus2, PlusCircle, RefreshCw } from "lucide-vue-next";
import PageHeader from "../../components/PageHeader.vue";
import EmptyState from "../../components/EmptyState.vue";
import EvalCandidatesPanel from "./EvalCandidatesPanel.vue";
import { api, ApiError, formatDate } from "../../api/client";
import type {
  EvalCandidate,
  KnowledgeGap,
  KnowledgeGapCategory,
  KnowledgeGapResult,
} from "../../api/types";

const route = inject(routeLocationKey, null);
const router = inject(routerKey, null);

type TabKey = "gaps" | "eval";

const CATEGORY_META: Record<KnowledgeGapCategory, { label: string; tone: string }> = {
  missing_document: { label: "真缺文档", tone: "warning" },
  candidate_but_refused: { label: "有候选却拒答", tone: "danger" },
  needs_profile: { label: "缺适用条件", tone: "info" },
  config_or_system: { label: "配置/系统异常", tone: "muted" },
  legacy_unknown: { label: "历史待核查", tone: "muted" },
};

const CATEGORY_ORDER: KnowledgeGapCategory[] = [
  "missing_document",
  "candidate_but_refused",
  "needs_profile",
  "config_or_system",
  "legacy_unknown",
];

function resolveInitialTab(): TabKey {
  if (route?.query?.tab === "eval") return "eval";
  if (typeof window !== "undefined") {
    const sp = new URLSearchParams(window.location.search);
    if (sp.get("tab") === "eval") return "eval";
  }
  return "gaps";
}

const activeTab = ref<TabKey>(resolveInitialTab());
const selectedCategory = ref<"" | KnowledgeGapCategory>("");

const data = ref<KnowledgeGapResult | null>(null);
const loading = ref(true);
const error = ref("");
const flash = ref("");
const addingKey = ref<string | null>(null);
const addedMap = ref<Record<string, number>>({});

const allItems = computed(() => data.value?.items ?? []);
const hasCategoryData = computed(
  () =>
    Boolean(data.value?.summary?.buckets) ||
    allItems.value.some((item) => Boolean(item.category)),
);

const items = computed(() => {
  if (!selectedCategory.value) return allItems.value;
  return allItems.value.filter((item) => item.category === selectedCategory.value);
});

const categoryCounts = computed(() => {
  const buckets = data.value?.summary?.buckets;
  const counts: Record<KnowledgeGapCategory, number> = {
    missing_document: 0,
    candidate_but_refused: 0,
    needs_profile: 0,
    config_or_system: 0,
    legacy_unknown: 0,
  };
  if (buckets) {
    for (const key of CATEGORY_ORDER) {
      counts[key] = Number(buckets[key] ?? 0);
    }
    return counts;
  }
  for (const item of allItems.value) {
    if (item.category && item.category in counts) {
      counts[item.category] += 1;
    }
  }
  return counts;
});

const REASON_LABELS: Record<string, string> = {
  NO_EVIDENCE: "无检索依据",
  NO_PUBLISHED_SOURCE: "无已发布资料",
  MISSING_SCOPE_CONDITION: "缺适用条件",
};

function reasonLabel(code: string): string {
  return REASON_LABELS[code] || code || "未标注";
}

function categoryLabel(cat: KnowledgeGapCategory | undefined): string {
  if (!cat) return "";
  return CATEGORY_META[cat]?.label || cat;
}

function categoryTone(cat: KnowledgeGapCategory | undefined): string {
  if (!cat) return "muted";
  return CATEGORY_META[cat]?.tone || "muted";
}

function gapRowKey(gap: KnowledgeGap): string {
  return gap.gap_key || `${gap.question}:${gap.category || ""}`;
}

function candidateIdOf(gap: KnowledgeGap): number | null {
  const local = addedMap.value[gapRowKey(gap)];
  if (typeof local === "number") return local;
  return typeof gap.eval_candidate_id === "number" ? gap.eval_candidate_id : null;
}

function switchTab(next: TabKey) {
  if (activeTab.value === next) return;
  activeTab.value = next;
  if (router?.replace && route) {
    const nextQuery = { ...route.query };
    if (next === "eval") nextQuery.tab = "eval";
    else delete nextQuery.tab;
    void router.replace({ query: nextQuery });
  }
  if (next === "gaps" && !data.value && !loading.value) {
    void load();
  }
}

async function load() {
  loading.value = true;
  error.value = "";
  try {
    data.value = await api<KnowledgeGapResult>("/admin/knowledge-gaps");
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : "知识缺口加载失败，请稍后重试";
  } finally {
    loading.value = false;
  }
}

function fillDocFromGap(gap: KnowledgeGap) {
  const cleanTitle = gap.question.replace(/[？?。！!]+$/g, "").slice(0, 60);
  if (router?.push) {
    void router.push({
      path: "/library/govern",
      query: { section: "documents", action: "upload", title: cleanTitle },
    });
  }
}

async function addToEvalCandidate(gap: KnowledgeGap) {
  if (!gap.sample_message_id) return;
  const key = gapRowKey(gap);
  if (candidateIdOf(gap) != null || addingKey.value === key) return;
  addingKey.value = key;
  error.value = "";
  flash.value = "";
  try {
    const created = await api<EvalCandidate>("/admin/eval-candidates", {
      method: "POST",
      body: {
        source_type: "knowledge_gap",
        message_id: gap.sample_message_id,
      },
    });
    addedMap.value = { ...addedMap.value, [key]: created.id };
    flash.value = `已脱敏加入评测候选 #${created.id}。`;
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : "加入评测候选失败";
  } finally {
    addingKey.value = null;
  }
}

watch(
  () => route?.query?.tab,
  (next) => {
    const target: TabKey = next === "eval" ? "eval" : "gaps";
    if (activeTab.value !== target) {
      activeTab.value = target;
      if (target === "gaps" && !data.value) {
        void load();
      }
    }
  },
);

onMounted(() => {
  if (activeTab.value === "gaps") {
    void load();
  } else {
    loading.value = false;
  }
});
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        title="知识缺口"
        subtitle="把学生真实提问里被拒答或需要澄清的问题聚合起来，区分缺口归因并沉淀为评测候选集。"
      >
        <template #actions>
          <button
            v-if="activeTab === 'gaps'"
            type="button"
            class="btn btn-sm"
            :disabled="loading"
            @click="load"
          >
            <RefreshCw :size="13" /> {{ loading ? "刷新中…" : "刷新" }}
          </button>
        </template>
      </PageHeader>

      <div class="tab-bar" role="tablist" aria-label="知识缺口与评测候选" data-testid="gaps-tab-switcher">
        <div class="segmented">
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'gaps'"
            :class="{ active: activeTab === 'gaps' }"
            data-testid="tab-gaps"
            @click="switchTab('gaps')"
          >
            知识缺口
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'eval'"
            :class="{ active: activeTab === 'eval' }"
            data-testid="tab-eval"
            @click="switchTab('eval')"
          >
            评测候选库
          </button>
        </div>
      </div>

      <EvalCandidatesPanel v-if="activeTab === 'eval'" />

      <template v-else>
        <p v-if="flash" class="gap-flash" data-testid="gap-flash">{{ flash }}</p>
        <p v-if="error" class="gap-error" role="alert">{{ error }}</p>

        <div v-if="loading" class="stack" aria-busy="true" aria-label="正在加载知识缺口">
          <div class="skeleton" style="height: 48px" />
          <div class="skeleton" style="height: 180px" />
        </div>

        <template v-else-if="data">
          <div class="gap-summary">
            <b>{{ data.summary.gap_count }}</b> 类缺口
            <span class="gap-summary__dot">·</span>
            <b>{{ data.summary.refused_total }}</b> 次拒答
            <span class="gap-summary__note">{{ data.summary.note }}</span>
          </div>

          <div
            v-if="hasCategoryData"
            class="category-bar"
            role="tablist"
            aria-label="缺口五类归因筛选"
            data-testid="gap-category-filter"
          >
            <button
              type="button"
              class="cat-chip"
              :class="{ active: selectedCategory === '' }"
              data-testid="cat-all"
              @click="selectedCategory = ''"
            >
              全部 ({{ allItems.length }})
            </button>
            <button
              v-for="cat in CATEGORY_ORDER"
              :key="cat"
              type="button"
              class="cat-chip"
              :class="{ active: selectedCategory === cat }"
              :data-testid="`cat-${cat}`"
              @click="selectedCategory = cat"
            >
              {{ categoryLabel(cat) }} ({{ categoryCounts[cat] }})
            </button>
          </div>

          <EmptyState
            v-if="!items.length"
            title="暂无知识缺口"
            description="最近没有出现被拒答或需要澄清的校园提问。等学生提问后，这里会按问题自动聚合。"
          />

          <div v-else class="v3-table gaps">
            <div class="gaps__head" aria-hidden="true">
              <span>问题</span>
              <span>被问</span>
              <span>拒答</span>
              <span>最近</span>
              <span>建议与操作</span>
            </div>
            <div v-for="gap in items" :key="gapRowKey(gap)" class="gap-row">
              <span class="gap-question">
                {{ gap.question }}
                <span
                  v-if="gap.category"
                  class="gap-cat"
                  :class="`gap-cat--${categoryTone(gap.category)}`"
                  :data-testid="`gap-category-${gap.category}`"
                >
                  {{ categoryLabel(gap.category) }}
                </span>
                <span class="gap-reason">{{ reasonLabel(gap.reason_code) }}</span>
              </span>
              <span class="gap-num"><em>被问</em>{{ gap.asked }}</span>
              <span class="gap-num gap-num--warn"><em>拒答</em>{{ gap.refused }}</span>
              <span class="gap-date"><em>最近</em>{{ formatDate(gap.last_asked) }}</span>
              <span class="gap-suggestion">
                <span>{{ gap.suggestion }}</span>
                <span class="gap-eval-action">
                  <button
                    type="button"
                    class="gap-eval-btn"
                    data-testid="gap-fill-doc-btn"
                    @click="fillDocFromGap(gap)"
                  >
                    <FilePlus2 :size="12" />
                    从缺口补文档
                  </button>
                  <template v-if="gap.sample_message_id">
                    <button
                      v-if="candidateIdOf(gap) != null"
                      type="button"
                      class="gap-eval-btn gap-eval-btn--done"
                      disabled
                      data-testid="gap-added-badge"
                    >
                      已入候选 #{{ candidateIdOf(gap) }}
                    </button>
                    <button
                      v-else
                      type="button"
                      class="gap-eval-btn"
                      :disabled="addingKey === gapRowKey(gap)"
                      data-testid="gap-add-eval-btn"
                      @click="addToEvalCandidate(gap)"
                    >
                      <PlusCircle :size="12" />
                      {{ addingKey === gapRowKey(gap) ? "入库中…" : "加入评测候选" }}
                    </button>
                  </template>
                </span>
              </span>
            </div>
          </div>
        </template>
      </template>
    </div>
  </div>
</template>

<style scoped>
.tab-bar {
  margin-bottom: 16px;
}

.gap-flash {
  background: color-mix(in srgb, var(--good) 14%, transparent);
  color: var(--good);
  border: 1px solid color-mix(in srgb, var(--good) 30%, transparent);
  border-radius: var(--r-md);
  padding: 12px 16px;
  font-size: 13px;
  margin-bottom: 16px;
}

.gap-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  font-size: 13px;
  color: var(--ink-2);
  margin-bottom: 16px;
}

.gap-summary b {
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 18px;
  font-weight: 600;
  color: var(--ink);
}

.gap-summary__dot {
  color: var(--ink-4);
}

.gap-summary__note {
  flex-basis: 100%;
  font-size: 12px;
  line-height: 1.6;
  color: var(--ink-3);
}

.category-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 16px;
}

.cat-chip {
  background: var(--well);
  border: 1px solid var(--well-line);
  color: var(--ink-2);
  border-radius: var(--r-pill);
  padding: 6px 13px;
  font-size: 12.5px;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.cat-chip:hover {
  box-shadow: inset 0 0 0 1px var(--line-2);
  color: var(--ink);
}
}

.cat-chip.active {
  background: var(--accent);
  box-shadow: none;
  color: var(--accent-ink);
  font-weight: 600;
}

.gaps__head,
.gap-row {
  display: grid;
  grid-template-columns: minmax(0, 1.5fr) 56px 56px 96px minmax(0, 1.1fr);
  gap: 12px;
  align-items: center;
  padding: 0 20px;
}

.gaps__head {
  height: 40px;
  font-size: 12px;
  color: var(--ink-3);
  background: var(--well);
  border-bottom: 1px solid var(--line);
}

.gaps__head span:nth-child(2),
.gaps__head span:nth-child(3),
.gaps__head span:nth-child(4) {
  text-align: right;
}

.gap-row {
  min-height: 64px;
  border-bottom: 1px solid var(--line);
  padding-top: 12px;
  padding-bottom: 12px;
  transition: background-color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.gap-row:hover {
  background: var(--well);
}
}

.gap-row:last-child {
  border-bottom: 0;
}

.gap-question {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
  line-height: 1.6;
}

.gap-cat {
  display: inline-block;
  margin-left: 6px;
  padding: 2px 8px;
  border-radius: var(--r-pill);
  font-size: 11.5px;
  font-weight: 600;
  vertical-align: 1px;
  white-space: nowrap;
}

.gap-cat--warning {
  background: var(--color-warning-bg);
  color: var(--color-warning);
}

.gap-cat--danger {
  background: var(--color-danger-bg);
  color: var(--color-danger);
}

.gap-cat--info {
  background: var(--accent-soft);
  color: var(--accent-deep);
  box-shadow: inset 0 0 0 1px var(--accent-line);
}

.gap-cat--muted {
  background: var(--well);
  color: var(--ink-3);
  box-shadow: inset 0 0 0 1px var(--well-line);
}

.gap-reason {
  display: inline-block;
  margin-left: 6px;
  padding: 2px 8px;
  border-radius: var(--r-pill);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  font-size: 11.5px;
  font-weight: 400;
  color: var(--ink-3);
  vertical-align: 1px;
  white-space: nowrap;
}

.gap-num,
.gap-date {
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 12.5px;
  color: var(--ink-2);
  text-align: right;
  white-space: nowrap;
}

.gap-num--warn {
  color: var(--warn);
  font-weight: 600;
}

.gap-num em,
.gap-date em {
  display: none;
  font-style: normal;
  font-family: var(--font);
  color: var(--ink-3);
  font-size: 12px;
}

.gap-suggestion {
  font-size: 12.5px;
  color: var(--ink-2);
  line-height: 1.6;
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
}

.gap-eval-action {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 6px;
}

.gap-eval-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 0;
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  color: var(--accent-deep);
  border-radius: var(--r-pill);
  padding: 4px 10px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.gap-eval-btn:hover:not(:disabled) {
  background: color-mix(in srgb, var(--accent) 22%, transparent);
}
}

.gap-eval-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.gap-eval-btn--done,
.gap-eval-btn--done:disabled {
  color: var(--good);
  background: color-mix(in srgb, var(--good) 14%, transparent);
  box-shadow: none;
  opacity: 1;
  cursor: default;
}

.gap-error {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--bad) 30%, transparent);
  border-radius: var(--r-md);
  padding: 12px 16px;
  font-size: 13px;
  margin-bottom: 16px;
}

@media (max-width: 833px) {
  .gaps__head {
    display: none;
  }

  .gap-row {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px 10px;
    padding: 13px 14px;
    min-height: 0;
  }

  .gap-question,
  .gap-suggestion {
    grid-column: 1 / -1;
  }

  .gap-num,
  .gap-date {
    display: flex;
    align-items: baseline;
    gap: 4px;
    text-align: left;
  }

  .gap-num em,
  .gap-date em {
    display: inline;
  }

  .gap-suggestion {
    padding-top: 8px;
    border-top: 1px dashed var(--line-2);
  }
}
</style>
