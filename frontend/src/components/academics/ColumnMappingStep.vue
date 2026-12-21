<script setup lang="ts">
import { computed, reactive, watch } from "vue";
import type { AcademicImportNeedsMappingResponse } from "../../api/types";

const FIELD_LABELS: Record<string, string> = {
  course_name: "课程名称",
  weekday: "星期",
  section: "节次",
  section_start: "开始节次",
  section_end: "结束节次",
  weeks: "周次",
  teacher: "教师",
  location: "地点",
  campus: "校区",
  score: "成绩",
  score_raw: "成绩",
  credit: "学分",
  gpa: "绩点",
  term: "学期",
  academic_year: "学年",
  semester: "学期序号",
  course_kind: "课程性质",
  attempt_hint: "修读/考核性质",
};

const props = withDefaults(
  defineProps<{
    mapping: AcademicImportNeedsMappingResponse;
    submitting?: boolean;
  }>(),
  { submitting: false },
);

const emit = defineEmits<{
  (e: "confirm", columnMapping: Record<string, string | number>): void;
  (e: "back"): void;
}>();

const selected = reactive<Record<string, string>>({});

function initFromAuto() {
  for (const key of Object.keys(selected)) delete selected[key];
  const headers = props.mapping.detected_headers ?? [];
  const allFields = [...props.mapping.required_fields, ...props.mapping.optional_fields];
  for (const field of allFields) {
    const auto = props.mapping.auto_mapping?.[field];
    if (typeof auto === "number" && Number.isInteger(auto) && auto >= 0 && auto < headers.length) {
      selected[field] = String(auto);
    } else if (typeof auto === "string" && auto.trim() !== "") {
      const idx = headers.indexOf(auto);
      selected[field] = idx >= 0 ? String(idx) : "";
    } else {
      selected[field] = "";
    }
  }
}

initFromAuto();
watch(() => props.mapping, initFromAuto);

const missingRequired = computed(() =>
  props.mapping.required_fields.filter((f) => selected[f] === undefined || selected[f].trim() === ""),
);
const hasDuplicate = computed(() => {
  const columns = Object.values(selected).filter(Boolean);
  return new Set(columns).size !== columns.length;
});

function fieldLabel(field: string): string {
  return FIELD_LABELS[field] ? `${FIELD_LABELS[field]} (${field})` : field;
}

function sampleCell(row: Record<string, unknown> | string[], idx: number, header: string): string {
  if (Array.isArray(row)) {
    const v = row[idx];
    return v == null ? "" : String(v);
  }
  const v = row[header];
  return v == null ? "" : String(v);
}

function handleConfirm() {
  if (missingRequired.value.length > 0 || hasDuplicate.value || props.submitting) return;
  const out: Record<string, string | number> = {};
  for (const [k, v] of Object.entries(selected)) {
    if (v !== undefined && v.trim() !== "") {
      const idx = Number(v);
      out[k] = Number.isInteger(idx) && idx >= 0 ? idx : v;
    }
  }
  emit("confirm", out);
}
</script>

<template>
  <section class="mapping-step" data-testid="column-mapping-step" aria-label="交互式列映射">
    <div class="mapping-step__head">
      <h3>需要确认列映射</h3>
      <p class="caption">
        未能自动匹配全部必填列（缺少：{{ mapping.missing_fields.map(fieldLabel).join("、") }}）。
        请为下方字段选择对应的源表头后继续预览。
      </p>
    </div>

    <div class="mapping-grid">
      <label v-for="field in mapping.required_fields" :key="`req-${field}`" class="field">
        <span>{{ fieldLabel(field) }} <strong class="req-star">*</strong></span>
        <select
          v-model="selected[field]"
          class="select"
          :data-testid="`mapping-select-${field}`"
          :disabled="submitting"
        >
          <option value="">-- 请选择源列 --</option>
          <option v-for="(header, idx) in mapping.detected_headers" :key="`${header}-${idx}`" :value="String(idx)">
            {{ header }}
          </option>
        </select>
      </label>

      <label v-for="field in mapping.optional_fields" :key="`opt-${field}`" class="field">
        <span>{{ fieldLabel(field) }}（可选）</span>
        <select
          v-model="selected[field]"
          class="select"
          :data-testid="`mapping-select-${field}`"
          :disabled="submitting"
        >
          <option value="">不映射</option>
          <option v-for="(header, idx) in mapping.detected_headers" :key="`${header}-${idx}`" :value="String(idx)">
            {{ header }}
          </option>
        </select>
      </label>
    </div>

    <div v-if="mapping.sample_rows.length > 0" class="mapping-samples">
      <p class="caption">源表样例（前 {{ mapping.sample_rows.length }} 行）：</p>
      <div class="table-wrap">
        <table class="data mapping-table">
          <thead>
            <tr>
              <th v-for="(h, idx) in mapping.detected_headers" :key="`sh-${idx}`">{{ h }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(row, rIdx) in mapping.sample_rows.slice(0, 5)" :key="`sr-${rIdx}`">
              <td v-for="(h, cIdx) in mapping.detected_headers" :key="`sc-${rIdx}-${cIdx}`">
                {{ sampleCell(row, cIdx, h) || "—" }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <p v-if="hasDuplicate" role="alert" class="req-star">同一列只能对应一个字段，请检查重复选择的列。</p>
    <div class="mapping-actions">
      <button type="button" class="btn btn-quiet btn-sm" :disabled="submitting" @click="emit('back')">
        返回修改文件
      </button>
      <button
        type="button"
        class="btn btn-primary btn-sm"
        :disabled="submitting || missingRequired.length > 0 || hasDuplicate"
        data-testid="mapping-confirm-btn"
        @click="handleConfirm"
      >
        {{ submitting ? "重新预览中…" : "确认映射并预览" }}
      </button>
    </div>
  </section>
</template>

<style scoped>
.mapping-step {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.mapping-step__head h3 {
  margin: 0 0 4px;
  font-size: 15px;
}

.mapping-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(210px, 100%), 1fr));
  gap: 10px;
}

.req-star {
  color: var(--color-danger);
}

.mapping-samples {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.mapping-table {
  font-size: 12px;
}
.mapping-step .select { min-width: 0; max-width: 100%; }
.mapping-step .field { min-width: 0; }

.mapping-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
}
</style>
