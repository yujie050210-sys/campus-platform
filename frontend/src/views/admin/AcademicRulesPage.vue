<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { Plus, RefreshCw, Trash2 } from "lucide-vue-next";
import PageHeader from "../../components/PageHeader.vue";
import { saveAcademicRule } from "../../api/academics";
import { api, ApiError } from "../../api/client";
import type {
  DocumentVersion,
  LibraryDocument,
  RuleRequirementDraft,
  RuleSaveResponse,
} from "../../api/types";

interface AdminMeta {
  departments: string[];
  grades: string[];
}

interface RequirementRowDraft {
  key: number;
  title: string;
  kind: "credit_sum" | "gpa_avg";
  coursesText: string;
  alternativesText: string;
  minCreditInput: string;
  minGpaInput: string;
}

const MAX_ITEM_TEXT = 64;
const MAX_REQUIREMENTS = 64;

let nextRowKey = 1;

function createBlankRow(): RequirementRowDraft {
  return {
    key: nextRowKey++,
    title: "",
    kind: "credit_sum",
    coursesText: "",
    alternativesText: "",
    minCreditInput: "",
    minGpaInput: "",
  };
}

function parseCourseList(raw: string): string[] {
  return raw
    .split(/[,，]/)
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

function parseNonNegativeNumber(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed) || parsed < 0) return null;
  return parsed;
}

const meta = ref<AdminMeta>({ departments: [], grades: [] });
const documents = ref<LibraryDocument[]>([]);
const versions = ref<DocumentVersion[]>([]);

const department = ref("");
const grade = ref("");
const kind = ref<"" | "graduation" | "degree">("");
const selectedDocumentId = ref<number | "">("");
const selectedVersionId = ref<number | "">("");

const rows = ref<RequirementRowDraft[]>([createBlankRow()]);

const initLoading = ref(true);
const initError = ref("");
const versionsLoading = ref(false);
const versionsError = ref("");

const saving = ref(false);
const saveBanner = ref("");
const saveError = ref<{ code: string; message: string; hint: string } | null>(null);

const selectedDocument = computed(
  () => documents.value.find((item) => item.id === selectedDocumentId.value) ?? null,
);

const publishedVersions = computed(() =>
  versions.value.filter((item) => item.status === "published"),
);

const sourceBound = computed(
  () => selectedDocumentId.value !== "" && selectedVersionId.value !== "",
);

function validateRow(row: RequirementRowDraft): string[] {
  const errors: string[] = [];
  const title = row.title.trim();
  if (!title) {
    errors.push("请填写要求项标题");
  } else if (title.length > MAX_ITEM_TEXT) {
    errors.push("标题长度不能超过 64 字符");
  }

  const courses = parseCourseList(row.coursesText);
  if (courses.length === 0) {
    errors.push("请至少填写 1 门要求课程");
  } else if (courses.length > MAX_REQUIREMENTS || courses.some((c) => c.length > MAX_ITEM_TEXT)) {
    errors.push("课程列表条目数或单条长度超出限制");
  }

  const alternatives = parseCourseList(row.alternativesText);
  if (alternatives.length > MAX_REQUIREMENTS || alternatives.some((c) => c.length > MAX_ITEM_TEXT)) {
    errors.push("替代课程条目数或单条长度超出限制");
  }

  const rawThreshold = row.kind === "credit_sum" ? row.minCreditInput : row.minGpaInput;
  if (parseNonNegativeNumber(rawThreshold) === null) {
    errors.push(
      row.kind === "credit_sum"
        ? "最低学分必须是非负有限数字"
        : "最低绩点必须是非负有限数字",
    );
  }
  return errors;
}

const rowErrors = computed(() => rows.value.map((row) => validateRow(row)));

const canSave = computed(() => {
  if (initLoading.value || saving.value) return false;
  if (!department.value || !grade.value || !kind.value) return false;
  if (!sourceBound.value) return false;
  if (rows.value.length === 0 || rows.value.length > MAX_REQUIREMENTS) return false;
  return rowErrors.value.every((errs) => errs.length === 0);
});

async function loadInitial() {
  initLoading.value = true;
  initError.value = "";
  try {
    const [metaData, docsData] = await Promise.all([
      api<AdminMeta>("/admin/meta"),
      api<{ items: LibraryDocument[]; total: number }>("/admin/documents?page_size=100"),
    ]);
    meta.value = {
      departments: metaData.departments || [],
      grades: metaData.grades || [],
    };
    documents.value = docsData.items || [];
  } catch (err) {
    initError.value = err instanceof ApiError ? err.message : "规则配置初始化加载失败，请重试";
  } finally {
    initLoading.value = false;
  }
}

async function onDocumentChange() {
  selectedVersionId.value = "";
  versions.value = [];
  versionsError.value = "";
  if (selectedDocumentId.value === "") return;

  versionsLoading.value = true;
  try {
    const detail = await api<LibraryDocument>(`/admin/documents/${selectedDocumentId.value}`);
    versions.value = detail.versions || [];
  } catch (err) {
    versionsError.value = err instanceof ApiError ? err.message : "加载文档版本失败，请重试";
  } finally {
    versionsLoading.value = false;
  }
}

function addRow() {
  rows.value.push(createBlankRow());
}

function removeRow(index: number) {
  rows.value.splice(index, 1);
}

function onKindChange(row: RequirementRowDraft) {
  if (row.kind === "credit_sum") {
    row.minGpaInput = "";
  } else {
    row.minCreditInput = "";
  }
}

function buildRequirements(): RuleRequirementDraft[] {
  return rows.value.map((row, index) => {
    const isCredit = row.kind === "credit_sum";
    const threshold = parseNonNegativeNumber(
      isCredit ? row.minCreditInput : row.minGpaInput,
    );
    return {
      id: `req-${index + 1}`,
      title: row.title.trim(),
      kind: row.kind,
      courses: parseCourseList(row.coursesText),
      alternatives: parseCourseList(row.alternativesText),
      min_credit: isCredit ? threshold : null,
      min_gpa: isCredit ? null : threshold,
      pass_score: null,
    };
  });
}

async function handleSave() {
  if (!canSave.value || kind.value === "" || selectedVersionId.value === "") return;
  saving.value = true;
  saveError.value = null;
  try {
    const res: RuleSaveResponse = await saveAcademicRule({
      department: department.value,
      grade: grade.value,
      kind: kind.value,
      source_version_id: Number(selectedVersionId.value),
      rule_json: {
        requirements: buildRequirements(),
      },
    });
    saveBanner.value = `已保存：v${res.version_no} · 来源 ${res.source_ref.label}`;
  } catch (err) {
    saveBanner.value = "";
    if (err instanceof ApiError) {
      saveError.value = {
        code: err.code,
        message: err.message,
        hint:
          err.code === "RULE_SOURCE_UNUSABLE"
            ? "来源不可用：需为已发布的校园文档版本"
            : "",
      };
    } else {
      saveError.value = {
        code: "REQUEST_FAILED",
        message: err instanceof Error ? err.message : "保存失败，请稍后重试",
        hint: "",
      };
    }
  } finally {
    saving.value = false;
  }
}

onMounted(loadInitial);
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        title="学业规则"
        subtitle="按院系、年级与规则类别编辑要求项，并绑定已发布的校园文档版本作为依据。"
      >
        <template #actions>
          <button type="button" class="btn btn-sm" :disabled="initLoading" @click="loadInitial">
            <RefreshCw :size="13" /> {{ initLoading ? "刷新中…" : "刷新" }}
          </button>
        </template>
      </PageHeader>

      <div v-if="saveBanner" class="rules-banner rules-banner--ok" data-testid="save-success" role="status">
        {{ saveBanner }}
      </div>

      <div v-if="saveError" class="rules-banner rules-banner--err" data-testid="save-error" role="alert">
        <div><strong>{{ saveError.code }}</strong>：{{ saveError.message }}</div>
        <div v-if="saveError.hint" class="rules-banner__hint">{{ saveError.hint }}</div>
      </div>

      <p v-if="initError" class="rules-banner rules-banner--err" role="alert">
        {{ initError }}
        <button type="button" class="text-link" @click="loadInitial">重试</button>
      </p>

      <div v-if="initLoading" class="stack" aria-busy="true" aria-label="正在加载规则配置元数据">
        <div class="skeleton" style="height: 76px" />
        <div class="skeleton" style="height: 220px" />
      </div>

      <template v-else>
        <section class="card rules-panel">
          <div class="rules-grid">
            <label class="field">
              <span class="field__label">院系</span>
              <select v-model="department" class="select" data-testid="rule-department">
                <option value="">请选择院系</option>
                <option v-for="item in meta.departments" :key="item" :value="item">{{ item }}</option>
              </select>
            </label>

            <label class="field">
              <span class="field__label">年级</span>
              <select v-model="grade" class="select" data-testid="rule-grade">
                <option value="">请选择年级</option>
                <option v-for="item in meta.grades" :key="item" :value="item">{{ item }}</option>
              </select>
            </label>

            <label class="field">
              <span class="field__label">规则类别</span>
              <select v-model="kind" class="select" data-testid="rule-kind">
                <option value="">请选择类别</option>
                <option value="graduation">毕业要求</option>
                <option value="degree">学位要求</option>
              </select>
            </label>
          </div>

          <div class="rules-source">
            <label class="field">
              <span class="field__label">来源文档</span>
              <select
                v-model="selectedDocumentId"
                class="select"
                data-testid="rule-document"
                @change="onDocumentChange"
              >
                <option value="">请选择校园文档</option>
                <option v-for="doc in documents" :key="doc.id" :value="doc.id">
                  {{ doc.title }}
                </option>
              </select>
            </label>

            <label class="field">
              <span class="field__label">来源版本（仅已发布）</span>
              <select
                v-model="selectedVersionId"
                class="select"
                data-testid="rule-version"
                :disabled="selectedDocumentId === '' || versionsLoading"
              >
                <option value="">
                  {{ versionsLoading ? "版本加载中…" : "请选择已发布版本" }}
                </option>
                <option v-for="ver in publishedVersions" :key="ver.id" :value="ver.id">
                  v{{ ver.version_no }} · {{ ver.document_title || selectedDocument?.title || "" }}
                </option>
              </select>
            </label>
          </div>

          <p v-if="!sourceBound" class="rules-hint" data-testid="source-hint">
            请先绑定来源文档版本
          </p>
          <p v-if="versionsError" class="rules-banner rules-banner--err" role="alert">
            {{ versionsError }}
          </p>
        </section>

        <section class="card rules-panel">
          <div class="rules-panel__head">
            <h3 class="rules-panel__title">要求项列表</h3>
            <button type="button" class="btn btn-sm" data-testid="req-add" @click="addRow">
              <Plus :size="13" /> 新增要求行
            </button>
          </div>

          <p v-if="rows.length === 0" class="rules-hint" data-testid="req-empty-hint">
            至少需要 1 条要求项
          </p>
          <p v-else-if="rows.length > MAX_REQUIREMENTS" class="rules-banner rules-banner--err">
            要求项数量不能超过 64 条
          </p>

          <div v-else class="req-list">
            <div
              v-for="(row, index) in rows"
              :key="row.key"
              class="req-row"
              :class="{ 'is-invalid': rowErrors[index].length > 0 }"
              data-testid="req-row"
            >
              <div class="req-row__top">
                <span class="req-row__id">req-{{ index + 1 }}</span>

                <label class="field req-row__title">
                  <span class="field__label">要求项名称</span>
                  <input
                    v-model="row.title"
                    type="text"
                    class="input"
                    data-testid="req-title"
                    placeholder="填写要求项标题"
                  />
                </label>

                <label class="field req-row__kind">
                  <span class="field__label">算子</span>
                  <select
                    v-model="row.kind"
                    class="select"
                    data-testid="req-kind"
                    @change="onKindChange(row)"
                  >
                    <option value="credit_sum">学分累计</option>
                    <option value="gpa_avg">平均绩点</option>
                  </select>
                </label>

                <label v-if="row.kind === 'credit_sum'" class="field req-row__threshold">
                  <span class="field__label">最低学分</span>
                  <input
                    v-model="row.minCreditInput"
                    type="text"
                    inputmode="decimal"
                    class="input"
                    data-testid="req-min-credit"
                    placeholder="最低学分"
                  />
                </label>
                <label v-else class="field req-row__threshold">
                  <span class="field__label">最低绩点</span>
                  <input
                    v-model="row.minGpaInput"
                    type="text"
                    inputmode="decimal"
                    class="input"
                    data-testid="req-min-gpa"
                    placeholder="最低绩点"
                  />
                </label>

                <button
                  type="button"
                  class="btn btn-sm req-row__remove"
                  data-testid="req-remove"
                  aria-label="删除要求行"
                  @click="removeRow(index)"
                >
                  <Trash2 :size="13" /> 删除
                </button>
              </div>

              <div class="req-row__courses">
                <label class="field">
                  <span class="field__label">要求课程（逗号分隔）</span>
                  <input
                    v-model="row.coursesText"
                    type="text"
                    class="input"
                    data-testid="req-courses"
                    placeholder="课程名，多门请用逗号分隔"
                  />
                </label>

                <label class="field">
                  <span class="field__label">替代课程（逗号分隔，可选）</span>
                  <input
                    v-model="row.alternativesText"
                    type="text"
                    class="input"
                    data-testid="req-alternatives"
                    placeholder="可替代课程，可选"
                  />
                </label>
              </div>

              <p
                v-if="rowErrors[index].length > 0"
                class="req-row__error"
                data-testid="req-row-error"
              >
                {{ rowErrors[index].join("；") }}
              </p>
            </div>
          </div>

          <div class="rules-actions">
            <button
              type="button"
              class="btn btn-primary"
              data-testid="save-rule-btn"
              :disabled="!canSave"
              @click="handleSave"
            >
              {{ saving ? "保存中…" : "保存规则版本" }}
            </button>
          </div>
        </section>
      </template>
    </div>
  </div>
</template>

<style scoped>
.rules-panel {
  padding: 20px;
  margin-bottom: 16px;
}

.rules-panel__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
}

.rules-panel__title {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
  color: var(--ink);
}

.rules-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}

.rules-source {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.field__label {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ink-2);
}

.rules-hint {
  margin: 12px 0 0;
  font-size: 12.5px;
  color: var(--warn);
}

.rules-banner {
  border-radius: var(--r-md);
  padding: 12px 16px;
  font-size: 13px;
  margin-bottom: 16px;
}

.rules-banner--ok {
  background: color-mix(in srgb, var(--good) 14%, transparent);
  color: var(--good);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--good) 30%, transparent);
}

.rules-banner--err {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--bad) 30%, transparent);
}

.rules-banner__hint {
  margin-top: 4px;
  font-size: 12.5px;
}

.req-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.req-row {
  padding: 16px;
  border-radius: var(--r-md);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
}

.req-row.is-invalid {
  box-shadow: inset 0 0 0 1.5px color-mix(in srgb, var(--bad) 55%, transparent);
}

.req-row__top {
  display: grid;
  grid-template-columns: 56px minmax(0, 1.5fr) 128px 128px auto;
  gap: 12px;
  align-items: end;
  margin-bottom: 12px;
}

.req-row__id {
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-3);
  padding-bottom: 10px;
}

.req-row__courses {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.req-row__error {
  margin: 8px 0 0;
  font-size: 12.5px;
  color: var(--color-danger);
}

.rules-actions {
  margin-top: 16px;
  display: flex;
  justify-content: flex-end;
}

@media (max-width: 833px) {
  .rules-grid,
  .rules-source,
  .req-row__top,
  .req-row__courses {
    grid-template-columns: 1fr;
  }
}
</style>
