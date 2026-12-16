<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { FileBarChart2, RefreshCw } from "lucide-vue-next";
import EmptyState from "../../components/EmptyState.vue";
import {
  CANDIDATE_LABELS,
  EVAL_REPORT_URL,
  fetchEvalReport,
  formatMetricCount,
  formatMetricRate,
  formatMetricScore,
  formatTextOrUnknown,
  type EvalCandidateGroup,
  type EvalCandidateMethod,
  type EvalGateAblationRow,
  type EvalGenerationChannel,
  type EvalReportDocument,
} from "../../api/evalReport";

const props = defineProps<{
  reportUrl?: string;
}>();

const loading = ref(true);
const state = ref<"ready" | "empty" | "error">("empty");
const errorMsg = ref("");
const report = ref<EvalReportDocument | null>(null);

const selectedMethod = ref<EvalCandidateMethod>("rrf");
const itemFilter = ref<"all" | "failed" | "wrong_version" | "negative">("all");
const groupFilter = ref<string>("all");

async function load() {
  loading.value = true;
  errorMsg.value = "";
  const result = await fetchEvalReport(props.reportUrl || EVAL_REPORT_URL);
  if (result.state === "ready") {
    report.value = result.report;
    state.value = "ready";
    const available = result.report.candidates.map((c) => c.name);
    if (available.length && !available.includes(selectedMethod.value)) {
      selectedMethod.value = available[0];
    }
  } else if (result.state === "empty") {
    report.value = null;
    state.value = "empty";
  } else {
    report.value = null;
    state.value = "error";
    errorMsg.value = result.message;
  }
  loading.value = false;
}

const candidates = computed<EvalCandidateGroup[]>(() => report.value?.candidates ?? []);

const activeCandidate = computed<EvalCandidateGroup | null>(
  () => candidates.value.find((c) => c.name === selectedMethod.value) ?? candidates.value[0] ?? null,
);

const availableGroups = computed<string[]>(() => {
  const set = new Set<string>();
  for (const item of activeCandidate.value?.items ?? []) {
    if (item.group) set.add(item.group);
  }
  return Array.from(set);
});

const filteredItems = computed(() => {
  const list = activeCandidate.value?.items ?? [];
  return list.filter((item) => {
    if (groupFilter.value !== "all" && item.group !== groupFilter.value) return false;
    if (itemFilter.value === "failed") return !item.hit || Boolean(item.failure_reason);
    if (itemFilter.value === "wrong_version") {
      return (
        item.status === "wrong_version" ||
        (Boolean(item.expected_version) &&
          Boolean(item.retrieved_version) &&
          item.expected_version !== item.retrieved_version)
      );
    }
    if (itemFilter.value === "negative") {
      return item.group.toLowerCase().includes("neg") || item.group.includes("负例");
    }
    return true;
  });
});

const ablationRows = computed<EvalGateAblationRow[]>(() => {
  const g = report.value?.gate_ablation;
  if (!g) return [];
  if (Array.isArray(g.rows) && g.rows.length) return g.rows;
  const out: EvalGateAblationRow[] = [];
  if (g.without_gate) out.push({ ...g.without_gate, label: g.without_gate.label || "无门控" });
  if (g.with_gate) out.push({ ...g.with_gate, label: g.with_gate.label || "开启门控" });
  return out;
});

const mockGeneration = computed<EvalGenerationChannel | null>(() => {
  const gen = report.value?.generation;
  if (!gen) return null;
  if (gen.mock) return gen.mock;
  if (gen.mode === "mock") {
    return {
      mode: "mock",
      provider: gen.provider ?? "mock",
      model_name: gen.model_name ?? null,
      note: gen.note ?? null,
      arms: gen.arms ?? [],
      token_usage: gen.token_usage ?? null,
    };
  }
  return null;
});

const realGeneration = computed<EvalGenerationChannel | null>(() => {
  const gen = report.value?.generation;
  if (!gen) return null;
  if (gen.real) return gen.real;
  if (gen.mode === "real") {
    return {
      mode: "real",
      provider: gen.provider ?? null,
      model_name: gen.model_name ?? null,
      note: gen.note ?? null,
      arms: gen.arms ?? [],
      token_usage: gen.token_usage ?? null,
    };
  }
  return null;
});

function candidateLabel(c: EvalCandidateGroup): string {
  return c.label || CANDIDATE_LABELS[c.name] || c.name;
}

onMounted(load);
</script>

<template>
  <section class="eval-report" data-testid="eval-report-panel">
    <header class="eval-head card">
      <div>
        <h2 class="tagline">
          <FileBarChart2 :size="16" style="vertical-align: -3px; margin-right: 6px" />
          离线评测报告（只读）
        </h2>
        <p class="caption">
          读取静态产物 <code>/eval-report.json</code>（A2 冻结集 36 题 × 三组检索策略；模拟与真实生成严格分报，缺失标「未知」）。
        </p>
      </div>
      <button type="button" class="btn btn-quiet btn-sm" :disabled="loading" @click="load">
        <RefreshCw :size="13" /> {{ loading ? "加载中…" : "重新加载" }}
      </button>
    </header>

    <div v-if="loading" class="skeleton" style="height: 180px" />

    <p v-else-if="state === 'error'" class="eval-error" role="alert" data-testid="eval-report-error">
      {{ errorMsg }}
    </p>

    <EmptyState
      v-else-if="state === 'empty' || !report"
      title="尚未生成评测报告"
      description="请先在本地运行离线评测脚本并将产出拷贝至 frontend/public/eval-report.json，再刷新此页查看 36 题检索排序、错版统计与门控消融结果。"
      data-testid="eval-report-empty"
    >
      <code class="eval-cli-hint">evaluation runner → frontend/public/eval-report.json</code>
    </EmptyState>

    <template v-else>
      <!-- 1. 实验元数据 -->
      <section class="card eval-meta" data-testid="eval-report-meta">
        <div class="eval-meta__item">
          <span class="caption">生成时间</span>
          <strong class="num">{{ formatTextOrUnknown(report.generated_at) }}</strong>
        </div>
        <div class="eval-meta__item">
          <span class="caption">语料 SHA-256</span>
          <strong class="mono eval-sha">{{ formatTextOrUnknown(report.corpus_sha256) }}</strong>
        </div>
        <div class="eval-meta__item">
          <span class="caption">切分日期</span>
          <strong class="num">{{ formatTextOrUnknown(report.split_date) }}</strong>
        </div>
        <div class="eval-meta__item">
          <span class="caption">评测画像</span>
          <strong>
            {{ formatTextOrUnknown(report.profile?.school_name) }} ·
            {{ formatTextOrUnknown(report.profile?.department) }} ·
            {{ formatTextOrUnknown(report.profile?.grade) }}
          </strong>
        </div>
      </section>

      <!-- 2. 三组核心指标对比（稀疏 / 256 维字符哈希 / RRF） -->
      <section class="card" data-testid="eval-candidates-summary">
        <header class="section-head">
          <h3>检索策略指标对比（三组各 36 题）</h3>
          <span class="caption">关闭交叉引用 · 同候选预算</span>
        </header>
        <div class="table-wrap">
          <table class="data">
            <thead>
              <tr>
                <th>策略</th>
                <th>题数</th>
                <th>Hit@1</th>
                <th>MRR</th>
                <th>Recall@5</th>
                <th>错版数</th>
                <th>负例误答率</th>
                <th>正例误拒率</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="cand in candidates"
                :key="cand.name"
                :class="{ 'is-selected': cand.name === activeCandidate?.name }"
              >
                <td>
                  <strong>{{ candidateLabel(cand) }}</strong>
                  <span class="caption" style="margin-left: 6px">({{ cand.name }})</span>
                </td>
                <td class="num">{{ formatMetricCount(cand.metrics.total_items ?? cand.items.length) }}</td>
                <td class="num">{{ formatMetricRate(cand.metrics.hit_at_1) }}</td>
                <td class="num">{{ formatMetricScore(cand.metrics.mrr) }}</td>
                <td class="num">{{ formatMetricRate(cand.metrics.recall_at_5) }}</td>
                <td class="num">{{ formatMetricCount(cand.metrics.wrong_version) }}</td>
                <td class="num">{{ formatMetricRate(cand.metrics.negative_false_answer_rate) }}</td>
                <td class="num">{{ formatMetricRate(cand.metrics.positive_false_refusal_rate) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <!-- 3. 门控消融 -->
      <section class="card" data-testid="eval-gate-ablation">
        <header class="section-head">
          <h3>门控消融（Gate Ablation）</h3>
          <span class="caption">{{ formatTextOrUnknown(report.gate_ablation?.summary) }}</span>
        </header>
        <div v-if="ablationRows.length" class="table-wrap">
          <table class="data">
            <thead>
              <tr>
                <th>配置</th>
                <th>Hit@1</th>
                <th>MRR</th>
                <th>错版数</th>
                <th>负例误答率</th>
                <th>正例误拒率</th>
                <th>说明</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in ablationRows" :key="row.variant">
                <td><strong>{{ row.label || row.variant }}</strong></td>
                <td class="num">{{ formatMetricRate(row.hit_at_1) }}</td>
                <td class="num">{{ formatMetricScore(row.mrr) }}</td>
                <td class="num">{{ formatMetricCount(row.wrong_version) }}</td>
                <td class="num">{{ formatMetricRate(row.negative_false_answer_rate) }}</td>
                <td class="num">{{ formatMetricRate(row.positive_false_refusal_rate) }}</td>
                <td class="caption">{{ formatTextOrUnknown(row.note) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="caption">门控消融数据：未知（本次报告未包含消融行）。</p>
      </section>

      <!-- 4. 模拟与真实生成分报 -->
      <section class="eval-gen-grid" data-testid="eval-generation-split">
        <article class="card" data-testid="eval-gen-mock">
          <header class="section-head">
            <h3>模拟生成报告（Mock）</h3>
            <span class="tag">{{ mockGeneration ? "已记录" : "未知" }}</span>
          </header>
          <template v-if="mockGeneration">
            <p class="caption">
              模型：{{ formatTextOrUnknown(mockGeneration.model_name) }} ·
              说明：{{ formatTextOrUnknown(mockGeneration.note) }}
            </p>
            <p class="caption num" style="margin-top: 6px">
              Token 用量：输入 {{ formatTextOrUnknown(mockGeneration.token_usage?.prompt_tokens) }} /
              输出 {{ formatTextOrUnknown(mockGeneration.token_usage?.completion_tokens) }} /
              合计 {{ formatTextOrUnknown(mockGeneration.token_usage?.total_tokens) }}
            </p>
            <table v-if="mockGeneration.arms?.length" class="data" style="margin-top: 10px">
              <thead>
                <tr>
                  <th>对照组</th>
                  <th>正确性均值</th>
                  <th>引用支持率</th>
                  <th>总 Token</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="arm in mockGeneration.arms" :key="arm.arm">
                  <td>{{ arm.label || arm.arm }}</td>
                  <td class="num">{{ formatMetricScore(arm.correctness_avg) }}</td>
                  <td class="num">{{ formatMetricRate(arm.citation_support_rate) }}</td>
                  <td class="num">{{ formatMetricCount(arm.total_tokens) }}</td>
                </tr>
              </tbody>
            </table>
          </template>
          <p v-else class="caption">模拟生成：未知（未提供模拟生成分报）。</p>
        </article>

        <article class="card" data-testid="eval-gen-real">
          <header class="section-head">
            <h3>真实生成报告（Real）</h3>
            <span class="tag tag-blue">{{ realGeneration ? "已记录" : "未知" }}</span>
          </header>
          <template v-if="realGeneration">
            <p class="caption">
              模型：{{ formatTextOrUnknown(realGeneration.provider) }} /
              {{ formatTextOrUnknown(realGeneration.model_name) }} ·
              说明：{{ formatTextOrUnknown(realGeneration.note) }}
            </p>
            <p class="caption num" style="margin-top: 6px">
              实际 Token 用量：输入 {{ formatTextOrUnknown(realGeneration.token_usage?.prompt_tokens) }} /
              输出 {{ formatTextOrUnknown(realGeneration.token_usage?.completion_tokens) }} /
              合计 {{ formatTextOrUnknown(realGeneration.token_usage?.total_tokens) }}
            </p>
            <table v-if="realGeneration.arms?.length" class="data" style="margin-top: 10px">
              <thead>
                <tr>
                  <th>对照组</th>
                  <th>正确性均值</th>
                  <th>引用支持率</th>
                  <th>总 Token</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="arm in realGeneration.arms" :key="arm.arm">
                  <td>{{ arm.label || arm.arm }}</td>
                  <td class="num">{{ formatMetricScore(arm.correctness_avg) }}</td>
                  <td class="num">{{ formatMetricRate(arm.citation_support_rate) }}</td>
                  <td class="num">{{ formatMetricCount(arm.total_tokens) }}</td>
                </tr>
              </tbody>
            </table>
          </template>
          <p v-else class="caption">真实生成：未知（仅跑模拟或尚未接入云端真实模型评分时，此处严禁混入模拟数据）。</p>
        </article>
      </section>

      <!-- 5. 逐题详情与失败原因 -->
      <section class="card" data-testid="eval-items-section">
        <header class="eval-items__head">
          <div class="segmented" role="tablist" aria-label="切换检索策略查看逐题明细">
            <button
              v-for="cand in candidates"
              :key="cand.name"
              type="button"
              role="tab"
              :aria-selected="selectedMethod === cand.name"
              :class="{ active: selectedMethod === cand.name }"
              :data-testid="`eval-method-${cand.name}`"
              @click="selectedMethod = cand.name"
            >
              {{ cand.name }} ({{ cand.items.length }})
            </button>
          </div>

          <div class="eval-items__filters">
            <select v-model="itemFilter" class="select" aria-label="按结果筛选">
              <option value="all">全部题目</option>
              <option value="failed">仅看失败 / 错版</option>
              <option value="wrong_version">仅看错版</option>
              <option value="negative">仅看负例</option>
            </select>
            <select v-model="groupFilter" class="select" aria-label="按分组筛选">
              <option value="all">全部分组</option>
              <option v-for="g in availableGroups" :key="g" :value="g">{{ g }}</option>
            </select>
          </div>
        </header>

        <div class="table-wrap">
          <table class="data">
            <thead>
              <tr>
                <th>题号</th>
                <th>分组</th>
                <th>问题</th>
                <th>金标版本</th>
                <th>命中版本</th>
                <th>Rank</th>
                <th>状态</th>
                <th>失败原因</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in filteredItems" :key="item.id" data-testid="eval-item-row">
                <td class="mono">{{ item.id }}</td>
                <td><span class="tag">{{ formatTextOrUnknown(item.group) }}</span></td>
                <td>{{ item.question }}</td>
                <td class="num">{{ formatTextOrUnknown(item.expected_version) }}</td>
                <td class="num">{{ formatTextOrUnknown(item.retrieved_version) }}</td>
                <td class="num">{{ item.rank != null ? `#${item.rank}` : "—" }}</td>
                <td>
                  <span class="tag" :class="item.hit ? 'tag-ok' : 'tag-warn'">
                    {{ item.hit ? "命中" : formatTextOrUnknown(item.status) }}
                  </span>
                </td>
                <td class="caption">{{ item.failure_reason || (item.hit ? "—" : "未知") }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="!filteredItems.length" class="caption" style="margin-top: 12px">
          当前筛选条件下没有匹配的评测题项。
        </p>
      </section>
    </template>
  </section>
</template>

<style scoped>
.eval-report {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.eval-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px 16px;
  flex-wrap: wrap;
}

.eval-head .tagline {
  font-size: 16px;
  color: var(--ink);
}

.eval-head .caption {
  margin-top: 4px;
  max-width: 760px;
}

.eval-head code {
  font-family: var(--font-mono);
  font-size: 12px;
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--well);
  color: var(--ink-2);
}

.eval-cli-hint {
  font-family: var(--font-mono);
  font-size: 12px;
  padding: 8px 14px;
  border-radius: var(--r-sm);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  color: var(--ink-2);
}

.eval-error {
  padding: 12px 16px;
  border-radius: var(--r-sm);
  background: var(--color-danger-bg);
  color: var(--color-danger);
  font-size: 13px;
  line-height: 1.6;
}

/* 元数据：一条卡内四格 */
.eval-meta {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 0;
  padding: 0;
  overflow: hidden;
}

.eval-meta__item {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 16px 18px;
  border-left: 1px solid var(--line);
}

.eval-meta__item:first-child {
  border-left: 0;
}

.eval-meta__item strong {
  font-size: 14px;
  font-weight: 600;
  line-height: 1.45;
  color: var(--ink);
}

.eval-sha {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.eval-gen-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 18px;
}

.eval-gen-grid .caption + .caption {
  margin-top: 4px;
}

.eval-items__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px 16px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}

.eval-items__filters {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.eval-items__filters .select {
  flex: 0 0 156px;
}

/* 逐题表：题号 / 版本 / Rank 用等宽数字 */
[data-testid="eval-items-section"] td.mono,
[data-testid="eval-items-section"] td.num {
  font-variant-numeric: tabular-nums;
}

.is-selected td {
  background: var(--accent-soft);
}

.tag-ok {
  background: var(--color-success-bg);
  color: var(--color-success);
  box-shadow: none;
}

.tag-warn {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  box-shadow: none;
}

@media (max-width: 900px) {
  .eval-meta {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .eval-meta__item:nth-child(2n + 1) {
    border-left: 0;
  }

  .eval-meta__item:nth-child(n + 3) {
    border-top: 1px solid var(--line);
  }

  .eval-gen-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .eval-items__filters .select {
    flex: 1 1 140px;
  }
}
</style>
