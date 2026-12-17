<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { getActivePinia } from "pinia";
import { Plus, RotateCcw, Trash2 } from "lucide-vue-next";
import type { GradeItem } from "../../api/types";
import { usePreferences } from "../../stores/preferences";
import {
  calculateGpa,
  gradeItemsToEntries,
  type GpaCourseEntry,
  type GpaScale,
  type RetakeMode,
} from "../../utils/gpa";

const props = defineProps<{
  items: GradeItem[];
}>();

const preferences = getActivePinia() ? usePreferences() : null;

const scale = ref<GpaScale>(preferences?.prefs.gpa_scale === "5.0" ? "5.0" : "4.0");
const forceUnifiedScale = ref(false);
const retakeMode = ref<RetakeMode>("highest");
const selectedTerm = ref<string>("ALL");
const showAddForm = ref(false);

// 仅存组件响应式内存，零写接口、零落库
const includedMap = ref<Record<string, boolean>>({});
const simulatedScores = ref<Record<string, string>>({});
const hypotheticals = ref<GpaCourseEntry[]>([]);

const draftName = ref("");
const draftCredit = ref(2);
const draftScore = ref("85");
const draftTerm = ref("2026-2027-1");

let nextHypId = 1;

watch(
  () => preferences?.prefs.gpa_scale,
  (val) => {
    if (val === "4.0" || val === "5.0") {
      scale.value = val;
    }
  },
);

const realEntries = computed<GpaCourseEntry[]>(() => gradeItemsToEntries(props.items));

const simulatedEntries = computed<GpaCourseEntry[]>(() => {
  const mappedReal = realEntries.value.map((entry) => ({
    ...entry,
    included: includedMap.value[entry.key] !== false,
    simulatedScoreRaw: simulatedScores.value[entry.key],
  }));
  return [...mappedReal, ...hypotheticals.value];
});

const realResult = computed(() =>
  calculateGpa(realEntries.value, {
    scale: scale.value,
    forceUnifiedScale: forceUnifiedScale.value,
    retakeMode: retakeMode.value,
    selectedTerm: selectedTerm.value,
  }),
);

const simResult = computed(() =>
  calculateGpa(simulatedEntries.value, {
    scale: scale.value,
    forceUnifiedScale: forceUnifiedScale.value,
    retakeMode: retakeMode.value,
    selectedTerm: selectedTerm.value,
  }),
);

const deltaGpa = computed<number | null>(() => {
  if (realResult.value.gpa === null || simResult.value.gpa === null) return null;
  return Number((simResult.value.gpa - realResult.value.gpa).toFixed(2));
});

const allTerms = computed<string[]>(() => {
  const set = new Set<string>();
  for (const e of simulatedEntries.value) {
    if (e.term) set.add(e.term);
  }
  return Array.from(set).sort();
});

const hasSimulationEdits = computed(
  () =>
    hypotheticals.value.length > 0 ||
    Object.keys(simulatedScores.value).some((k) => Boolean(simulatedScores.value[k]?.trim())) ||
    Object.values(includedMap.value).some((v) => v === false),
);

const showSimulatorBody = computed(() => props.items.length > 0 || hypotheticals.value.length > 0 || showAddForm.value);

function addHypotheticalCourse() {
  const name = draftName.value.trim();
  const credit = Number(draftCredit.value);
  if (!name || !Number.isFinite(credit) || credit < 0.5 || credit > 30) return;
  hypotheticals.value.push({
    key: `hyp:${nextHypId++}`,
    term: draftTerm.value.trim() || "2026-2027-1",
    course_name: name,
    credit,
    score_raw: draftScore.value.trim() || "85",
    score_numeric: null,
    gpa: null,
    isHypothetical: true,
    included: true,
    simulatedScoreRaw: draftScore.value.trim() || "85",
  });
  draftName.value = "";
  showAddForm.value = false;
}

function removeHypothetical(key: string) {
  hypotheticals.value = hypotheticals.value.filter((h) => h.key !== key);
}

function setEntryIncluded(entry: GpaCourseEntry, checked: boolean) {
  if (entry.isHypothetical) {
    entry.included = checked;
  } else {
    includedMap.value = { ...includedMap.value, [entry.key]: checked };
  }
}

function setSimulatedScore(entry: GpaCourseEntry, val: string) {
  if (entry.isHypothetical) {
    entry.simulatedScoreRaw = val;
    entry.score_raw = val;
  } else {
    simulatedScores.value = { ...simulatedScores.value, [entry.key]: val };
  }
}

function resetAll() {
  includedMap.value = {};
  simulatedScores.value = {};
  hypotheticals.value = [];
  selectedTerm.value = "ALL";
}
</script>

<template>
  <section class="card gpa-sim" data-testid="gpa-simulator" aria-label="GPA 模拟器">
    <header class="gpa-sim__head">
      <div>
        <h3 class="gpa-sim__title">GPA 模拟测算</h3>
        <p class="gpa-sim__sub">纯前端只读沙盒，不修改真实成绩与毕业判定，离线可用。</p>
      </div>
      <div class="gpa-sim__head-actions">
        <button
          type="button"
          class="btn btn-quiet btn-xs"
          data-testid="gpa-add-hyp-toggle"
          @click="showAddForm = !showAddForm"
        >
          <Plus :size="12" /> 添加假设课程
        </button>
        <button
          v-if="hasSimulationEdits"
          type="button"
          class="btn btn-quiet btn-xs"
          data-testid="gpa-reset-btn"
          @click="resetAll"
        >
          <RotateCcw :size="12" /> 重置模拟
        </button>
      </div>
    </header>

    <div v-if="!showSimulatorBody" class="gpa-sim__empty" data-testid="gpa-sim-empty">
      导入成绩或点击「添加假设课程」即可在本地试算 GPA 变化。
    </div>

    <template v-else>
      <div class="gpa-kpi-grid">
        <div class="gpa-kpi" data-testid="gpa-real-card">
          <span class="gpa-kpi__label">真实 GPA</span>
          <strong class="gpa-kpi__value num" data-testid="gpa-real-value">{{ realResult.formattedGpa }}</strong>
          <span class="gpa-kpi__meta">计入学分 {{ realResult.totalCredits }} · {{ realResult.countedCount }} 门</span>
        </div>
        <div class="gpa-kpi" data-testid="gpa-sim-card">
          <span class="gpa-kpi__label">模拟 GPA</span>
          <div class="gpa-kpi__row">
            <strong class="gpa-kpi__value num" data-testid="gpa-sim-value">{{ simResult.formattedGpa }}</strong>
            <span
              v-if="deltaGpa !== null"
              class="gpa-delta num"
              :class="{ 'is-up': deltaGpa > 0, 'is-down': deltaGpa < 0 }"
              data-testid="gpa-delta"
            >
              {{ deltaGpa > 0 ? `+${deltaGpa.toFixed(2)}` : deltaGpa.toFixed(2) }}
            </span>
          </div>
          <span class="gpa-kpi__meta">计入学分 {{ simResult.totalCredits }} · {{ simResult.countedCount }} 门</span>
        </div>
      </div>

      <div class="gpa-controls">
        <label class="gpa-ctrl">
          <span>绩点制式</span>
          <select v-model="scale" class="select" data-testid="gpa-scale-select">
            <option value="4.0">4.0 制</option>
            <option value="5.0">5.0 制</option>
          </select>
        </label>
        <label class="gpa-ctrl">
          <span>重修口径</span>
          <select v-model="retakeMode" class="select" data-testid="gpa-retake-select">
            <option value="highest">同课取最高（默认）</option>
            <option value="all">包含全部修读记录</option>
          </select>
        </label>
        <label class="gpa-ctrl">
          <span>学期筛选</span>
          <select v-model="selectedTerm" class="select" data-testid="gpa-term-select">
            <option value="ALL">全部学期</option>
            <option v-for="t in allTerms" :key="t" :value="t">{{ t }}</option>
          </select>
        </label>
        <label class="gpa-check">
          <input v-model="forceUnifiedScale" type="checkbox" data-testid="gpa-unified-checkbox" />
          <span>统一按所选制式重算</span>
        </label>
      </div>

      <div v-if="showAddForm" class="gpa-add-form" data-testid="gpa-hyp-form">
        <input v-model="draftName" class="input" placeholder="假设课程名称" data-testid="gpa-hyp-name" />
        <input
          v-model.number="draftCredit"
          class="input gpa-add-small"
          type="number"
          min="0.5"
          max="30"
          step="0.5"
          placeholder="学分"
          data-testid="gpa-hyp-credit"
        />
        <input
          v-model="draftScore"
          class="input gpa-add-small"
          placeholder="分数/等级"
          data-testid="gpa-hyp-score"
        />
        <input v-model="draftTerm" class="input gpa-add-term" placeholder="学期" data-testid="gpa-hyp-term" />
        <button type="button" class="btn btn-primary btn-xs" data-testid="gpa-hyp-submit" @click="addHypotheticalCourse">
          加入
        </button>
      </div>

      <div v-if="simResult.termTrends.length" class="gpa-trends" data-testid="gpa-term-trends">
        <div v-for="t in simResult.termTrends" :key="t.term" class="gpa-trend-bar">
          <span class="gpa-trend-term num">{{ t.term }}</span>
          <span class="gpa-trend-track">
            <i
              class="gpa-trend-fill"
              :style="{
                width: `${t.gpa !== null ? Math.min(100, Math.round((t.gpa / (scale === '5.0' ? 5 : 4)) * 100)) : 0}%`,
              }"
            />
          </span>
          <span class="gpa-trend-val num">{{ t.formattedGpa }}</span>
        </div>
      </div>

      <div class="gpa-table">
        <div
          v-for="entry in simulatedEntries"
          :key="entry.key"
          class="gpa-row"
          data-testid="gpa-sim-row"
        >
          <input
            type="checkbox"
            :checked="entry.included !== false"
            :aria-label="`计入 ${entry.course_name}`"
            @change="setEntryIncluded(entry, ($event.target as HTMLInputElement).checked)"
          />
          <span class="gpa-row__name">
            {{ entry.course_name }}
            <span v-if="entry.isHypothetical" class="tag tag-blue">假设</span>
          </span>
          <span class="caption num">{{ entry.term }}</span>
          <span class="caption num">{{ entry.credit ?? "—" }} 学分</span>
          <input
            class="input gpa-row__score"
            :value="entry.simulatedScoreRaw ?? entry.score_raw"
            :aria-label="`${entry.course_name} 模拟分数`"
            @input="setSimulatedScore(entry, ($event.target as HTMLInputElement).value)"
          />
          <button
            v-if="entry.isHypothetical"
            type="button"
            class="btn btn-quiet btn-xs"
            aria-label="删除假设课程"
            @click="removeHypothetical(entry.key)"
          >
            <Trash2 :size="12" />
          </button>
        </div>
      </div>

      <div v-if="simResult.excluded.length" class="gpa-excluded" data-testid="gpa-excluded-box">
        <strong>未计入统计（{{ simResult.excluded.length }} 项）：</strong>
        <span v-for="(ex, idx) in simResult.excluded" :key="`${ex.key}-${idx}`" class="gpa-ex-chip">
          {{ ex.course_name }}（{{ ex.reason }}）
        </span>
      </div>
    </template>
  </section>
</template>

<style scoped>
.gpa-sim {
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.gpa-sim__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.gpa-sim__title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
}

.gpa-sim__sub {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--v3-muted);
}

.gpa-sim__head-actions {
  display: flex;
  gap: 8px;
}

.gpa-sim__empty {
  font-size: 12.5px;
  color: var(--v3-muted);
}

.gpa-kpi-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.gpa-kpi {
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-md);
  padding: 10px 12px;
  background: var(--color-pearl);
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.gpa-kpi__label {
  font-size: 11px;
  color: var(--v3-muted);
}

.gpa-kpi__row {
  display: flex;
  align-items: baseline;
  gap: 8px;
}

.gpa-kpi__value {
  font-size: 24px;
  font-weight: 700;
}

.gpa-kpi__meta {
  font-size: 11.5px;
  color: var(--v3-soft);
}

.gpa-delta {
  font-size: 12px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: var(--r-lg);
  background: var(--color-divider);
}

.gpa-delta.is-up {
  background: rgba(34, 139, 94, 0.14);
  color: var(--v3-ok);
}

.gpa-delta.is-down {
  background: var(--color-danger-bg);
  color: var(--color-danger);
}

.gpa-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.gpa-ctrl {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}

.gpa-check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}

.gpa-add-form {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  padding: 8px;
  border: 1px dashed var(--color-hairline);
  border-radius: var(--radius-md);
}

.gpa-add-small {
  width: 84px;
}

.gpa-add-term {
  width: 120px;
}

.gpa-trends {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.gpa-trend-bar {
  display: grid;
  grid-template-columns: 100px 1fr 48px;
  gap: 8px;
  align-items: center;
  font-size: 11.5px;
}

.gpa-trend-track {
  height: 7px;
  border-radius: 99px;
  background: var(--v3-track);
  overflow: hidden;
}

.gpa-trend-fill {
  display: block;
  height: 100%;
  background: var(--color-primary);
  border-radius: 99px;
}

.gpa-table {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.gpa-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  padding: 4px 0;
  border-bottom: 1px solid var(--v3-track);
}

.gpa-row__name {
  flex: 1;
  min-width: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.gpa-row__score {
  width: 78px;
}

.gpa-excluded {
  font-size: 11.5px;
  color: var(--v3-muted);
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.gpa-ex-chip {
  padding: 1px 6px;
  border-radius: 6px;
  background: rgba(120, 132, 148, 0.12);
}
</style>
