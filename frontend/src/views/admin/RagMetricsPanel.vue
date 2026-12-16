<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { RefreshCw } from "lucide-vue-next";
import { api, ApiError } from "../../api/client";
import type {
  RagDownvoteBucketKey,
  RagMetricsResponse,
  RagMetricsSeriesPoint,
} from "../../api/types";
import { getAuthSessionGen } from "../../offline/network";

const WINDOW_OPTIONS = [7, 14, 30] as const;
type WindowDays = (typeof WINDOW_OPTIONS)[number];

const BUCKET_LABELS: Record<RagDownvoteBucketKey, string> = {
  incorrect: "回答错误",
  outdated: "资料过期",
  irrelevant: "答非所问",
  other: "其他原因",
  unknown: "未分类",
};
const BUCKET_KEYS: RagDownvoteBucketKey[] = [
  "incorrect",
  "outdated",
  "irrelevant",
  "other",
  "unknown",
];

const SVG_WIDTH = 560;
const SVG_HEIGHT = 180;
const PAD_LEFT = 40;
const PAD_RIGHT = 16;
const PAD_TOP = 16;
const PAD_BOTTOM = 28;

const days = ref<WindowDays>(14);
const data = ref<RagMetricsResponse | null>(null);
const loading = ref(true);
const error = ref("");
let reqSeq = 0;
let unmounted = false;

const series = computed<RagMetricsSeriesPoint[]>(() => {
  if (!data.value) return [];
  return data.value.series?.length ? data.value.series : (data.value.daily ?? []);
});

const maxDailyTotal = computed(() =>
  Math.max(1, ...series.value.map((pt) => pt.qa_total || 0)),
);

const hasAnyDailyQa = computed(() => series.value.some((pt) => (pt.qa_total || 0) > 0));

function formatRate(rate: number | null | undefined): string {
  if (typeof rate !== "number" || !Number.isFinite(rate)) return "暂无样本";
  return `${(rate * 100).toFixed(1)}%`;
}

function formatLatency(ms: number | null | undefined): string {
  if (typeof ms !== "number" || !Number.isFinite(ms)) return "暂无样本";
  return `${Math.round(ms)} ms`;
}

function shortDate(dateStr: string): string {
  return dateStr.length >= 10 ? dateStr.slice(5, 10) : dateStr;
}

function barHeightPct(count: number): string {
  if (!count || count <= 0) return "0%";
  const pct = (count / maxDailyTotal.value) * 100;
  return `${Math.max(4, Math.min(100, pct))}%`;
}

function xForIndex(index: number, total: number): number {
  const usableW = SVG_WIDTH - PAD_LEFT - PAD_RIGHT;
  if (total <= 1) return PAD_LEFT + usableW / 2;
  return PAD_LEFT + (index / (total - 1)) * usableW;
}

function yForRate(rate: number): number {
  const clamped = Math.max(0, Math.min(1, rate));
  const usableH = SVG_HEIGHT - PAD_TOP - PAD_BOTTOM;
  return PAD_TOP + (1 - clamped) * usableH;
}

interface SvgPoint {
  date: string;
  rate: number;
  x: number;
  y: number;
}

function buildRateGeometry(getter: (pt: RagMetricsSeriesPoint) => number | null | undefined): {
  segments: string[];
  points: SvgPoint[];
} {
  const list = series.value;
  const segments: string[] = [];
  const points: SvgPoint[] = [];
  let currentRun: SvgPoint[] = [];

  for (let i = 0; i < list.length; i += 1) {
    const raw = getter(list[i]);
    if (typeof raw === "number" && Number.isFinite(raw)) {
      const pt: SvgPoint = {
        date: list[i].date,
        rate: raw,
        x: xForIndex(i, list.length),
        y: yForRate(raw),
      };
      points.push(pt);
      currentRun.push(pt);
    } else {
      if (currentRun.length >= 2) {
        segments.push(currentRun.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" "));
      }
      currentRun = [];
    }
  }
  if (currentRun.length >= 2) {
    segments.push(currentRun.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" "));
  }
  return { segments, points };
}

const refusalGeom = computed(() => buildRateGeometry((pt) => pt.refusal_rate));
const emptyGeom = computed(() => buildRateGeometry((pt) => pt.retrieval_empty_rate));

const hasAnyRatePoint = computed(
  () => refusalGeom.value.points.length > 0 || emptyGeom.value.points.length > 0,
);

const xAxisTicks = computed(() => {
  const list = series.value;
  if (!list.length) return [];
  const step = Math.max(1, Math.ceil(list.length / 6));
  const ticks: Array<{ label: string; x: number }> = [];
  for (let i = 0; i < list.length; i += step) {
    ticks.push({ label: shortDate(list[i].date), x: xForIndex(i, list.length) });
  }
  const lastIdx = list.length - 1;
  if (lastIdx > 0 && ticks[ticks.length - 1]?.label !== shortDate(list[lastIdx].date)) {
    ticks.push({ label: shortDate(list[lastIdx].date), x: xForIndex(lastIdx, list.length) });
  }
  return ticks;
});

const downvoteRows = computed(() => {
  const summary = data.value?.summary;
  if (!summary) return [];
  const buckets = summary.downvote_buckets || ({} as Record<RagDownvoteBucketKey, { count: number; rate: number | null }>);
  return BUCKET_KEYS.map((key) => {
    const entry = buckets[key] ?? { count: 0, rate: null };
    const pct =
      typeof entry.rate === "number" && Number.isFinite(entry.rate)
        ? Math.max(entry.count > 0 ? 4 : 0, Math.min(100, entry.rate * 100))
        : 0;
    return {
      key,
      label: BUCKET_LABELS[key],
      count: entry.count || 0,
      rateLabel: formatRate(entry.rate),
      widthPct: `${pct.toFixed(1)}%`,
    };
  }).sort((a, b) => b.count - a.count);
});

const labelInterval = computed(() => (series.value.length > 16 ? 5 : series.value.length > 8 ? 2 : 1));

async function load(targetDays: WindowDays = days.value) {
  const mySeq = ++reqSeq;
  const authGen = getAuthSessionGen();
  loading.value = true;
  error.value = "";
  try {
    const res = await api<RagMetricsResponse>(`/admin/rag-metrics?days=${targetDays}`);
    if (unmounted || mySeq !== reqSeq || getAuthSessionGen() !== authGen) return;
    data.value = res;
  } catch (err) {
    if (unmounted || mySeq !== reqSeq || getAuthSessionGen() !== authGen) return;
    data.value = null;
    error.value = err instanceof ApiError ? err.message : "RAG 指标加载失败，请稍后重试";
  } finally {
    if (!unmounted && mySeq === reqSeq && getAuthSessionGen() === authGen) {
      loading.value = false;
    }
  }
}

function selectDays(next: WindowDays) {
  if (days.value === next && !error.value) return;
  days.value = next;
  void load(next);
}

onMounted(() => {
  void load(days.value);
});

onBeforeUnmount(() => {
  unmounted = true;
});
</script>

<template>
  <section class="rag-panel card" data-testid="rag-metrics-panel">
    <header class="rag-panel__head">
      <div>
        <h2 class="tagline">RAG 问答质量可观测</h2>
        <p class="caption">
          <template v-if="data">
            统计窗口 {{ data.window.start }} ~ {{ data.window.end }}（{{ data.window.timezone }}）· 仅统计校园问答终态，读取失败绝不伪造 0。
          </template>
          <template v-else>
            校园问答核心质量指标与每日趋势，独立加载与错误隔离。
          </template>
        </p>
      </div>
      <div class="rag-panel__controls">
        <div class="segmented" role="tablist" aria-label="统计天数窗口" data-testid="rag-days-switcher">
          <button
            v-for="opt in WINDOW_OPTIONS"
            :key="opt"
            type="button"
            role="tab"
            :aria-selected="days === opt"
            :class="{ active: days === opt }"
            :data-testid="`days-${opt}`"
            @click="selectDays(opt)"
          >
            {{ opt }} 天
          </button>
        </div>
        <button
          type="button"
          class="btn btn-quiet btn-sm"
          :disabled="loading"
          data-testid="rag-refresh-btn"
          @click="load(days)"
        >
          <RefreshCw :size="13" /> 刷新
        </button>
      </div>
    </header>

    <p v-if="error" class="rag-error" role="alert" data-testid="rag-metrics-error">
      {{ error }}
      <button type="button" class="text-link" @click="load(days)">重试</button>
    </p>

    <div v-else-if="loading" class="stack-sm" aria-busy="true" data-testid="rag-metrics-loading">
      <div class="skeleton" style="height: 76px" />
      <div class="skeleton" style="height: 180px" />
    </div>

    <template v-else-if="data">
      <!-- 4 项核心 KPI -->
      <div class="kpi-grid" data-testid="rag-kpi-grid">
        <div class="kpi-card">
          <p class="kpi-label">近 {{ data.window.days }} 天问答量</p>
          <p class="kpi-value num" data-testid="kpi-qa-total">{{ data.summary.qa_total }}</p>
          <p class="kpi-sub num">
            RAG 尝试 {{ data.summary.rag_attempts }} · 已取消 {{ data.summary.cancelled_count }}
          </p>
        </div>

        <div class="kpi-card">
          <p class="kpi-label">拒答率</p>
          <p class="kpi-value num" data-testid="kpi-refusal-rate">{{ formatRate(data.summary.refusal_rate) }}</p>
          <p class="kpi-sub num">
            拒答 {{ data.summary.refused_count }} / 有效 {{ data.summary.answered_count + data.summary.refused_count + data.summary.clarify_count }}
          </p>
        </div>

        <div class="kpi-card">
          <p class="kpi-label">来源核验打开率（代理）</p>
          <p class="kpi-value num" data-testid="kpi-citation-open-rate">{{ formatRate(data.summary.citation_open_rate) }}</p>
          <p class="kpi-sub num">
            已打开 {{ data.summary.citation_open_count }} / 已签发 {{ data.summary.citation_count }}（无曝光分母）
          </p>
        </div>

        <div class="kpi-card">
          <p class="kpi-label">P95 延迟</p>
          <p class="kpi-value num" data-testid="kpi-p95-latency">{{ formatLatency(data.summary.p95_latency_ms) }}</p>
          <p class="kpi-sub num">
            样本 {{ data.summary.p95_sample_count }} · 排除分体 {{ data.summary.p95_split_excluded_count }}
          </p>
        </div>
      </div>

      <!-- 双列趋势图区 -->
      <div class="grid-2 charts-row">
        <!-- 1. 每日问答量柱状图（纯 CSS） -->
        <div class="chart-card">
          <div class="chart-card__head">
            <h3 class="chart-title">每日问答量</h3>
            <div class="chart-legend">
              <span><i class="swatch swatch--answered" />已回答</span>
              <span><i class="swatch swatch--refused" />拒答/澄清</span>
              <span><i class="swatch swatch--error" />异常</span>
            </div>
          </div>

          <p v-if="!hasAnyDailyQa" class="chart-empty" data-testid="daily-bars-empty">
            近 {{ data.window.days }} 天暂无校园问答记录。
          </p>
          <div v-else class="rag-bars" data-testid="rag-daily-bars" role="img" aria-label="每日校园问答量柱状图">
            <div
              v-for="(pt, idx) in series"
              :key="pt.date"
              class="bar-col"
              tabindex="0"
              :title="`${pt.date}：总计 ${pt.qa_total}（已答 ${pt.answered_count} / 拒答 ${pt.refused_count} / 澄清 ${pt.clarify_count} / 异常 ${pt.error_count}）`"
              :aria-label="`${pt.date} 总计 ${pt.qa_total} 次问答`"
            >
              <div class="bar-track">
                <div v-if="pt.qa_total > 0" class="bar-stack" :style="{ height: barHeightPct(pt.qa_total) }">
                  <span
                    v-if="pt.error_count > 0"
                    class="bar-seg bar-seg--error"
                    :style="{ flexGrow: pt.error_count }"
                  />
                  <span
                    v-if="pt.refused_count + pt.clarify_count > 0"
                    class="bar-seg bar-seg--refused"
                    :style="{ flexGrow: pt.refused_count + pt.clarify_count }"
                  />
                  <span
                    v-if="pt.answered_count > 0"
                    class="bar-seg bar-seg--answered"
                    :style="{ flexGrow: pt.answered_count }"
                  />
                </div>
              </div>
              <span class="bar-label num">
                {{ idx % labelInterval === 0 || idx === series.length - 1 ? shortDate(pt.date) : "" }}
              </span>
            </div>
          </div>
        </div>

        <!-- 2. 拒答率 & 空检索率双折线图（纯 SVG，空日断点不伪造 0%） -->
        <div class="chart-card">
          <div class="chart-card__head">
            <h3 class="chart-title">拒答率 &amp; 空检索率趋势</h3>
            <div class="chart-legend">
              <span><i class="swatch swatch--danger" />拒答率</span>
              <span><i class="swatch swatch--warning" />空检索率</span>
            </div>
          </div>

          <p v-if="!hasAnyRatePoint" class="chart-empty" data-testid="rate-svg-empty">
            近 {{ data.window.days }} 天暂无有效比率样本（空日不补 0%）。
          </p>
          <svg
            v-else
            class="rate-svg"
            :viewBox="`0 0 ${SVG_WIDTH} ${SVG_HEIGHT}`"
            role="img"
            aria-label="拒答率与空检索率双折线趋势图"
            data-testid="rag-rate-svg"
          >
            <!-- 横向基线 0% / 50% / 100% -->
            <g class="svg-grid">
              <line :x1="PAD_LEFT" :x2="SVG_WIDTH - PAD_RIGHT" :y1="yForRate(1)" :y2="yForRate(1)" />
              <line :x1="PAD_LEFT" :x2="SVG_WIDTH - PAD_RIGHT" :y1="yForRate(0.5)" :y2="yForRate(0.5)" />
              <line :x1="PAD_LEFT" :x2="SVG_WIDTH - PAD_RIGHT" :y1="yForRate(0)" :y2="yForRate(0)" />
              <text :x="PAD_LEFT - 6" :y="yForRate(1) + 4" text-anchor="end">100%</text>
              <text :x="PAD_LEFT - 6" :y="yForRate(0.5) + 4" text-anchor="end">50%</text>
              <text :x="PAD_LEFT - 6" :y="yForRate(0) + 4" text-anchor="end">0%</text>
            </g>

            <!-- 拒答率断点折线段 -->
            <polyline
              v-for="(seg, idx) in refusalGeom.segments"
              :key="`ref-${idx}`"
              class="line-refusal"
              fill="none"
              :points="seg"
              data-testid="refusal-segment"
            />
            <!-- 空检索率断点折线段 -->
            <polyline
              v-for="(seg, idx) in emptyGeom.segments"
              :key="`emp-${idx}`"
              class="line-empty"
              fill="none"
              :points="seg"
              data-testid="empty-segment"
            />

            <!-- 拒答率非空数据点 -->
            <circle
              v-for="pt in refusalGeom.points"
              :key="`ref-pt-${pt.date}`"
              class="dot-refusal"
              :cx="pt.x"
              :cy="pt.y"
              r="3.5"
              data-testid="refusal-point"
            >
              <title>{{ pt.date }} 拒答率 {{ formatRate(pt.rate) }}</title>
            </circle>

            <!-- 空检索率非空数据点 -->
            <circle
              v-for="pt in emptyGeom.points"
              :key="`emp-pt-${pt.date}`"
              class="dot-empty"
              :cx="pt.x"
              :cy="pt.y"
              r="3.5"
              data-testid="empty-point"
            >
              <title>{{ pt.date }} 空检索率 {{ formatRate(pt.rate) }}</title>
            </circle>

            <!-- X 轴日期刻度 -->
            <g class="svg-axis">
              <text
                v-for="tick in xAxisTicks"
                :key="tick.label"
                :x="tick.x"
                :y="SVG_HEIGHT - 8"
                text-anchor="middle"
              >
                {{ tick.label }}
              </text>
            </g>
          </svg>
          <p class="fine-print">无提问或未知遥测日按断点断开，不伪造 0%。</p>
        </div>
      </div>

      <!-- 3. 点踩原因分桶条 -->
      <div class="buckets-card" data-testid="rag-downvote-buckets">
        <div class="chart-card__head">
          <h3 class="chart-title">
            点踩原因分桶
            <span class="caption num">
              （点踩率 {{ formatRate(data.summary.downvote_rate) }} · 共 {{ data.summary.downvote_count }} / {{ data.summary.feedback_count }} 条反馈）
            </span>
          </h3>
          <div class="bucket-links">
            <RouterLink class="text-link" to="/admin/knowledge-gaps">知识缺口</RouterLink>
            <RouterLink class="text-link" to="/admin/knowledge-gaps?tab=eval">评测候选库</RouterLink>
            <RouterLink class="text-link" to="/admin/feedback">用户反馈</RouterLink>
          </div>
        </div>

        <p v-if="data.summary.downvote_count === 0" class="chart-empty" data-testid="downvote-buckets-empty">
          近 {{ data.window.days }} 天暂无点踩反馈。
        </p>
        <div v-else class="bucket-list">
          <div v-for="row in downvoteRows" :key="row.key" class="bucket-row" :data-testid="`bucket-${row.key}`">
            <span class="bucket-name">{{ row.label }}</span>
            <div class="bucket-track">
              <div class="bucket-fill" :style="{ width: row.widthPct }" />
            </div>
            <span class="bucket-val num">{{ row.count }} ({{ row.rateLabel }})</span>
          </div>
        </div>
      </div>

      <p class="fine-print rag-footnote">
        口径说明：{{ data.definitions?.citation_open_rate || "来源核验打开率（点击引用打开来源抽屉代理，无曝光分母）。" }}
        · 学校归属口径：{{ data.school_attribution || "current_user_school" }}。
      </p>
    </template>
  </section>
</template>

<style scoped>
.rag-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.rag-panel__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.rag-panel__controls {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.rag-error {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--bad) 30%, transparent);
  border-radius: var(--r-md);
  padding: 12px 16px;
  font-size: 13px;
  display: flex;
  align-items: center;
  gap: 10px;
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

.kpi-card {
  padding: 14px 16px;
  border-radius: var(--r-md);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
}

.kpi-label {
  font-size: 12.5px;
  color: var(--ink-3);
}

.kpi-value {
  margin-top: 6px;
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 22px;
  font-weight: 600;
  color: var(--ink);
  line-height: 1.2;
}

.kpi-sub {
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--ink-3);
}

.charts-row {
  gap: 14px;
}

.chart-card {
  border-radius: var(--r-md);
  padding: 16px;
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--card-edge);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.chart-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.chart-title {
  font-size: 14px;
  font-weight: 650;
  color: var(--ink);
}

.chart-legend {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  font-size: 12px;
  color: var(--ink-3);
}

.chart-legend span {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.swatch {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 2px;
}

.swatch--answered {
  background: var(--accent);
}

.swatch--refused,
.swatch--warning {
  background: var(--warn);
}

.swatch--error,
.swatch--danger {
  background: var(--bad);
}

.chart-empty {
  padding: 36px 16px;
  text-align: center;
  font-size: 12.5px;
  color: var(--ink-3);
  border-radius: var(--r-sm);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
}

.rag-bars {
  display: flex;
  align-items: flex-end;
  gap: 4px;
  height: 164px;
  padding-top: 8px;
}

.bar-col {
  flex: 1 1 0;
  min-width: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}

.bar-track {
  flex: 1;
  width: 100%;
  max-width: 24px;
  display: flex;
  align-items: flex-end;
  background: var(--well);
  border-radius: 6px 6px 3px 3px;
  overflow: hidden;
}

.bar-stack {
  width: 100%;
  display: flex;
  flex-direction: column;
  transform-origin: bottom;
  transition: height var(--dur-base) var(--ease);
}

.bar-seg {
  width: 100%;
  min-height: 2px;
}

.bar-seg--answered {
  background: var(--accent);
}

.bar-seg--refused {
  background: var(--warn);
}

.bar-seg--error {
  background: var(--bad);
}

.bar-label {
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 11px;
  line-height: 16px;
  color: var(--ink-3);
  height: 16px;
  white-space: nowrap;
}

.rate-svg {
  width: 100%;
  height: 164px;
  display: block;
}

.svg-grid line {
  stroke: var(--chart-grid);
  stroke-dasharray: 3 3;
  stroke-width: 1;
}

.svg-grid text,
.svg-axis text {
  fill: var(--ink-3);
  /* viewBox 560×180 实际渲染高度 164px（≈0.91 倍），12.5 用户单位 ≈ 11.4px */
  font-size: 12.5px;
}

.line-refusal {
  stroke: var(--bad);
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.line-empty {
  stroke: var(--warn);
  stroke-width: 2;
  stroke-dasharray: 5 3;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.dot-refusal {
  fill: var(--bad);
}

.dot-empty {
  fill: var(--warn);
}

.buckets-card {
  border-radius: var(--r-md);
  padding: 16px;
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--card-edge);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.bucket-links {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  font-size: 12px;
}

.bucket-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.bucket-row {
  display: grid;
  grid-template-columns: 76px minmax(0, 1fr) 92px;
  align-items: center;
  gap: 12px;
  font-size: 12.5px;
}

.bucket-name {
  color: var(--ink);
}

.bucket-track {
  height: 8px;
  border-radius: var(--r-pill);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  overflow: hidden;
}

.bucket-fill {
  height: 100%;
  border-radius: var(--r-pill);
  background: var(--bad);
  transition: width var(--dur-base) var(--ease);
}

.bucket-val {
  text-align: right;
  color: var(--ink-3);
  white-space: nowrap;
}

.rag-footnote {
  margin-top: 2px;
}

@media (prefers-reduced-motion: reduce) {
  .bar-stack,
  .bucket-fill {
    transition: none;
  }
}

@media (max-width: 1023px) {
  .kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 640px) {
  .kpi-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
