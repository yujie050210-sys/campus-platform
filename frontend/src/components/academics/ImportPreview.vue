<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { meetingPlace } from "./meetingPlace";
import type {
  AcademicGradeRecord,
  AcademicImportPreviewedResponse,
  AcademicImportPreviewResponse,
  AcademicImportRecord,
  AcademicScheduleRecord,
} from "../../api/types";

const PAGE_SIZE = 50;

const WEEKDAY_LABELS: Record<number, string> = {
  1: "周一",
  2: "周二",
  3: "周三",
  4: "周四",
  5: "周五",
  6: "周六",
  7: "周日",
};

const props = defineProps<{
  preview: AcademicImportPreviewResponse;
  sourceProfile: string;
  sourceFormat: string;
  isExpired: boolean;
  remainingText: string;
}>();

const currentPage = ref(1);
const warningsExpanded = ref(false);
const expandedIndex = ref<number | null>(null);

watch(
  () => props.preview,
  () => {
    currentPage.value = 1;
    warningsExpanded.value = false;
    expandedIndex.value = null;
  },
);

const previewData = computed<AcademicImportPreviewedResponse>(() =>
  props.preview as AcademicImportPreviewedResponse,
);

const isSchedule = computed(() => previewData.value.kind === "schedule");
const locations = computed(() => {
  const resolved = new Map<string | null, ReturnType<typeof meetingPlace>>();
  if (isSchedule.value) {
    for (const record of previewData.value.records) {
      const { location } = asSchedule(record);
      if (!resolved.has(location)) resolved.set(location, meetingPlace(location));
    }
  }
  return resolved;
});
const unresolved = computed(() => [...locations.value.values()].filter(place => place.needsReview).length);
const hasMultiTerms = computed(
  () =>
    (previewData.value.terms?.length ?? 0) > 1 ||
    (previewData.value.term_groups?.length ?? 0) > 1,
);
const termGroups = computed(() => previewData.value.term_groups ?? []);
const totalRecords = computed(() => previewData.value.records.length);
const totalPages = computed(() => Math.max(1, Math.ceil(totalRecords.value / PAGE_SIZE)));
const hasCountMismatch = computed(
  () => previewData.value.record_count !== previewData.value.records.length,
);
const columnSpan = computed(() => {
  const base = isSchedule.value ? 8 : 7;
  return hasMultiTerms.value ? base + 1 : base;
});

const visibleWarnings = computed(() =>
  warningsExpanded.value
    ? previewData.value.warnings
    : previewData.value.warnings.slice(0, 3),
);

const pagedRows = computed(() => {
  const start = (currentPage.value - 1) * PAGE_SIZE;
  return previewData.value.records.slice(start, start + PAGE_SIZE).map((record, offset) => ({
    displayIndex: start + offset + 1,
    record,
  }));
});

function gotoPage(next: number) {
  currentPage.value = Math.min(totalPages.value, Math.max(1, next));
  expandedIndex.value = null;
}

function toggleDetail(displayIndex: number) {
  expandedIndex.value = expandedIndex.value === displayIndex ? null : displayIndex;
}

function formatKind(kind: string): string {
  if (kind === "schedule") return "课表";
  if (kind === "grades") return "成绩";
  return kind;
}

function formatScope(scope: string): string {
  if (scope === "partial") return "合并更新 (partial)";
  if (scope === "full") return "整批替换 (full)";
  return scope;
}

function formatRaw(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  return String(value);
}

function titleText(value: unknown): string | undefined {
  if (value === null || value === undefined || value === "") return undefined;
  return String(value);
}

function asSchedule(record: AcademicImportRecord): AcademicScheduleRecord {
  return record as AcademicScheduleRecord;
}

function asGrade(record: AcademicImportRecord): AcademicGradeRecord {
  return record as AcademicGradeRecord;
}

function formatWeekday(value: unknown): string {
  if (typeof value === "number" && value in WEEKDAY_LABELS) {
    return WEEKDAY_LABELS[value];
  }
  return formatRaw(value);
}

function formatWeeks(weeks: unknown): string {
  if (!Array.isArray(weeks) || weeks.length === 0) return "—";
  return weeks.join(", ");
}

function detailFields(record: AcademicImportRecord): { label: string; value: string }[] {
  if (isSchedule.value) {
    const item = asSchedule(record);
    return [
      { label: "课程名称", value: formatRaw(item.course_name) },
      { label: "教师", value: formatRaw(item.teacher) },
      { label: "地点", value: formatRaw(item.location) },
      { label: "星期", value: formatWeekday(item.weekday) },
      { label: "节次起", value: formatRaw(item.section_start) },
      { label: "节次止", value: formatRaw(item.section_end) },
      { label: "周次", value: formatWeeks(item.weeks) },
      { label: "学期 (term)", value: formatRaw(item.term) },
    ];
  }
  const item = asGrade(record);
  return [
    { label: "课程名称", value: formatRaw(item.course_name) },
    { label: "课程性质", value: formatRaw(item.course_kind) },
    { label: "原始成绩", value: formatRaw(item.score_raw) },
    { label: "数值成绩", value: formatRaw(item.score_numeric) },
    { label: "学分", value: formatRaw(item.credit) },
    { label: "绩点", value: formatRaw(item.gpa) },
    { label: "考核标识 (attempt_key)", value: formatRaw(item.attempt_key) },
    { label: "学期 (term)", value: formatRaw(item.term) },
  ];
}
</script>

<template>
  <section class="import-preview" aria-label="导入预览结果">
    <div class="meta-bar">
      <div class="meta-item">
        <span class="meta-label">类型</span>
        <span class="meta-value">{{ formatKind(previewData.kind) }}</span>
      </div>
      <div class="meta-item">
        <span class="meta-label">学期</span>
        <span class="meta-value raw-pre">{{ hasMultiTerms ? '多学期' : previewData.term }}</span>
      </div>
      <div class="meta-item">
        <span class="meta-label">写入范围</span>
        <span class="meta-value" :class="{ 'is-full': previewData.scope === 'full' }">
          {{ formatScope(previewData.scope) }}
        </span>
      </div>
      <div class="meta-item">
        <span class="meta-label">服务端计数</span>
        <span class="meta-value num">{{ previewData.record_count }} 条</span>
      </div>
      <div class="meta-item">
        <span class="meta-label">有效期</span>
        <span class="meta-value num" :class="{ 'is-expired': isExpired }" :title="previewData.expires_at">
          {{ remainingText }}
        </span>
      </div>
    </div>
    <details class="fine-print">
      <summary>解析信息</summary>
      {{ sourceProfile }} / {{ sourceFormat }} · {{ previewData.adapter_version }}
      <span v-if="previewData.identity_status !== 'user_attested'">{{ previewData.identity_status }}</span>
    </details>

    <p v-if="unresolved" class="preview-mismatch" role="status">
      {{ unresolved }} 种地点缺失或无法唯一匹配。仍可导入，之后点课表中的课程可纠正地点。
    </p>

    <div v-if="hasMultiTerms" class="term-groups-bar" data-testid="preview-term-groups">
      <span class="caption">已识别多学期成绩单（{{ previewData.terms?.length ?? termGroups.length }} 个学期）：</span>
      <span
        v-for="group in termGroups"
        :key="group.term"
        class="tag tag-blue num"
      >
        {{ group.term }} · {{ group.record_count }} 条
      </span>
    </div>

    <div v-if="previewData.warnings.length > 0" class="preview-warnings" role="status">
      <div class="preview-warnings__head">
        <span>[批级告警] 共 {{ previewData.warnings.length }} 条</span>
        <button
          v-if="previewData.warnings.length > 3"
          type="button"
          class="btn btn-quiet btn-sm"
          @click="warningsExpanded = !warningsExpanded"
        >
          {{ warningsExpanded ? "收起告警" : `展开全部 ${previewData.warnings.length} 条` }}
        </button>
      </div>
      <ul class="preview-warnings__list">
        <li v-for="(warning, idx) in visibleWarnings" :key="idx" class="raw-pre">{{ warning }}</li>
      </ul>
    </div>

    <div v-if="hasCountMismatch" class="preview-mismatch" role="alert">
      [数量提示] 服务端 record_count 为 {{ previewData.record_count }} 条，但实际返回记录数组长度为
      {{ totalRecords }} 条；下表严格按实际数组分页展示，未截断或补空。
    </div>

    <p class="fine-print preview-index-note">
      说明：表内「行号」为当前返回数组的显示序号（1-based），不代表原文件物理行号。
    </p>

    <div class="table-wrap preview-table-wrap">
      <table class="data preview-table">
        <thead>
          <tr v-if="isSchedule">
            <th>行号</th>
            <th>课程名称</th>
            <th>教师</th>
            <th>地点</th>
            <th>星期</th>
            <th>节次起</th>
            <th>节次止</th>
            <th>周次</th>
          </tr>
          <tr v-else>
            <th>行号</th>
            <th>课程名称</th>
            <th v-if="hasMultiTerms" data-testid="preview-term-col">学期</th>
            <th>课程性质</th>
            <th>原始成绩</th>
            <th>数值成绩</th>
            <th>学分</th>
            <th>绩点</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="row in pagedRows" :key="row.displayIndex">
            <tr v-if="isSchedule">
              <td class="num">{{ row.displayIndex }}</td>
              <td>
                <div class="course-cell">
                  <span class="cell-truncate" :title="titleText(asSchedule(row.record).course_name)">{{ formatRaw(asSchedule(row.record).course_name) }}</span>
                  <button
                    type="button"
                    class="detail-btn"
                    :aria-expanded="expandedIndex === row.displayIndex"
                    @click="toggleDetail(row.displayIndex)"
                  >
                    {{ expandedIndex === row.displayIndex ? "收起" : "详情" }}
                  </button>
                </div>
              </td>
              <td>
                <span class="cell-truncate" :title="titleText(asSchedule(row.record).teacher)">{{ formatRaw(asSchedule(row.record).teacher) }}</span>
              </td>
              <td>
                <span v-if="asSchedule(row.record).location" class="cell-truncate" :title="titleText(asSchedule(row.record).location)">{{ formatRaw(asSchedule(row.record).location) }}</span>
                <small class="place-label" :class="{ 'needs-review': locations.get(asSchedule(row.record).location)?.needsReview }">
                  {{ locations.get(asSchedule(row.record).location)?.label }}
                </small>
              </td>
              <td>{{ formatWeekday(asSchedule(row.record).weekday) }}</td>
              <td class="num">{{ formatRaw(asSchedule(row.record).section_start) }}</td>
              <td class="num">{{ formatRaw(asSchedule(row.record).section_end) }}</td>
              <td>
                <span class="cell-truncate" :title="formatWeeks(asSchedule(row.record).weeks)">{{ formatWeeks(asSchedule(row.record).weeks) }}</span>
              </td>
            </tr>
            <tr v-else>
              <td class="num">{{ row.displayIndex }}</td>
              <td>
                <div class="course-cell">
                  <span class="cell-truncate" :title="titleText(asGrade(row.record).course_name)">{{ formatRaw(asGrade(row.record).course_name) }}</span>
                  <button
                    type="button"
                    class="detail-btn"
                    :aria-expanded="expandedIndex === row.displayIndex"
                    @click="toggleDetail(row.displayIndex)"
                  >
                    {{ expandedIndex === row.displayIndex ? "收起" : "详情" }}
                  </button>
                </div>
              </td>
              <td v-if="hasMultiTerms" class="num">{{ formatRaw(asGrade(row.record).term) }}</td>
              <td>
                <span class="cell-truncate" :title="titleText(asGrade(row.record).course_kind)">{{ formatRaw(asGrade(row.record).course_kind) }}</span>
              </td>
              <td>
                <span class="cell-truncate" :title="titleText(asGrade(row.record).score_raw)">{{ formatRaw(asGrade(row.record).score_raw) }}</span>
              </td>
              <td class="num">{{ formatRaw(asGrade(row.record).score_numeric) }}</td>
              <td class="num">{{ formatRaw(asGrade(row.record).credit) }}</td>
              <td class="num">{{ formatRaw(asGrade(row.record).gpa) }}</td>
            </tr>

            <tr v-if="expandedIndex === row.displayIndex" class="detail-row">
              <td :colspan="columnSpan">
                <dl class="detail-grid">
                  <div v-for="field in detailFields(row.record)" :key="field.label" class="detail-field">
                    <dt>{{ field.label }}</dt>
                    <dd class="raw-pre">{{ field.value }}</dd>
                  </div>
                </dl>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>

    <div class="preview-pager">
      <span class="caption num">共 {{ totalRecords }} 条记录（第 {{ currentPage }} / {{ totalPages }} 页）</span>
      <div class="row">
        <button
          type="button"
          class="btn btn-quiet btn-sm"
          :disabled="currentPage <= 1"
          @click="gotoPage(currentPage - 1)"
        >
          上一页
        </button>
        <span class="caption num">{{ currentPage }} / {{ totalPages }}</span>
        <button
          type="button"
          class="btn btn-quiet btn-sm"
          :disabled="currentPage >= totalPages"
          @click="gotoPage(currentPage + 1)"
        >
          下一页
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.import-preview {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  overflow-wrap: anywhere;
}

.place-label { display: block; color: var(--ink-2); white-space: nowrap; }
.needs-review { color: var(--color-warning); }
.preview-table { min-width: 690px; }

.meta-bar {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(112px, 1fr));
  gap: 8px 12px;
  padding: 10px 12px;
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-md);
  background: var(--v4-glass-weak);
}

.meta-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.meta-label {
  font-size: 10px;
  color: var(--color-muted);
}

.meta-value {
  font-size: 12px;
  color: var(--color-ink);
  word-break: break-all;
}

.meta-value.is-full {
  color: var(--color-danger);
  font-weight: 600;
}

.meta-value.is-expired {
  color: var(--color-danger);
  font-weight: 600;
}

.preview-warnings {
  padding: 10px 12px;
  border: 1px solid var(--color-warning);
  border-radius: var(--radius-md);
  background: var(--color-warning-bg);
  color: var(--color-warning);
  font-size: 12px;
}

.preview-warnings__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-weight: 600;
  margin-bottom: 6px;
}

.preview-warnings__list {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.preview-mismatch {
  padding: 10px 12px;
  border: 1px solid var(--color-warning);
  border-radius: var(--radius-md);
  background: var(--color-warning-bg);
  color: var(--color-warning);
  font-size: 12px;
  font-weight: 500;
}

.preview-index-note {
  margin: 0;
}

.preview-table-wrap {
  max-height: 360px;
  overflow: auto;
}

.preview-table th,
.preview-table td {
  padding: 8px 10px;
}

.course-cell {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}

.cell-truncate {
  display: inline-block;
  max-width: 200px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: pre;
  vertical-align: middle;
}

.detail-btn {
  flex: 0 0 auto;
  border: 1px solid var(--color-hairline);
  border-radius: 6px;
  background: transparent;
  padding: 2px 6px;
  font-size: 10.5px;
  color: var(--color-primary);
}

@media (hover: hover) and (pointer: fine) {

.detail-btn:hover {
  background: var(--v4-accent-soft);
}
}

.detail-row td {
  background: var(--color-pearl);
}

.detail-grid {
  margin: 0;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 8px 14px;
}

.detail-field {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.detail-field dt {
  font-size: 10px;
  color: var(--color-muted);
}

.detail-field dd {
  margin: 0;
  font-size: 12px;
  color: var(--color-ink);
  word-break: break-word;
}

.raw-pre {
  white-space: pre-wrap;
}

.preview-pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
</style>
