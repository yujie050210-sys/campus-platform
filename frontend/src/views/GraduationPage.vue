<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref } from "vue";
import { RefreshCw, Upload } from "lucide-vue-next";
import GpaSimulator from "../components/academics/GpaSimulator.vue";
import { fetchGrades, fetchGraduation } from "../api/academics";

const ImportDialog = defineAsyncComponent(
  () => import("../components/academics/ImportDialog.vue"),
);
import { ApiError } from "../api/client";
import { getActiveLocalDb, getActiveOfflineUserId, getRuntimeAuthEpoch } from "../offline/db";
import { isBrowserOnline, isNetworkError } from "../offline/network";
import { getSnapshot, saveSnapshot } from "../offline/repository";
import type {
  GradeItem,
  GradesResponse,
  GraduationBranch,
  GraduationResponse,
  ReasonCode,
  SourceRef,
  Verdict,
} from "../api/types";

const REASON_LABELS: Record<ReasonCode, string> = {
  rule_missing: "尚未配置规则",
  source_blocked: "规则或成绩的来源不可用",
  grade_missing: "还没有导入成绩",
  rule_indeterminate: "数据不足，无法判定",
};

const VERDICT_LABELS: Record<Verdict, string> = {
  met: "达标",
  unmet: "未达标",
  unknown: "待确认",
};

const graduationData = ref<GraduationResponse | null>(null);
const gradesData = ref<GradesResponse | null>(null);
const loading = ref(true);
const error = ref("");
const expandedCourses = ref<Record<string, boolean>>({});
const importOpen = ref(false);

function verdictLabel(status: Verdict): string {
  return VERDICT_LABELS[status];
}

function reasonLabel(code: ReasonCode | null): string {
  if (!code) return "";
  return REASON_LABELS[code];
}

function formatNumeric(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return "—";
  }
  return String(value);
}

function sourceShortHash(refObj: SourceRef): string {
  if (!refObj.file_sha256) return "无来源";
  return refObj.file_sha256.slice(0, 8);
}

const studentProfileText = computed(() => {
  const student = graduationData.value?.student;
  if (!student) return "未填写院系/年级";
  const parts = [student.department?.trim(), student.grade?.trim()].filter(Boolean);
  return parts.length > 0 ? parts.join(" · ") : "未填写院系/年级";
});

const allRulesMissing = computed(() => {
  const data = graduationData.value;
  if (!data) return false;
  return (
    data.graduation.status === "unknown" &&
    data.graduation.reason_code === "rule_missing" &&
    data.degree.status === "unknown" &&
    data.degree.reason_code === "rule_missing"
  );
});

const branches = computed<GraduationBranch[]>(() => {
  const data = graduationData.value;
  if (!data) return [];
  return [data.graduation, data.degree];
});

function attemptsForCourse(courseName: string): GradeItem[] {
  const items = gradesData.value?.items ?? [];
  return items.filter((item) => item.course_name === courseName);
}

function toggleCourse(courseName: string) {
  expandedCourses.value = {
    ...expandedCourses.value,
    [courseName]: !expandedCourses.value[courseName],
  };
}

async function load() {
  loading.value = true;
  error.value = "";
  const db = getActiveLocalDb();
  if (!isBrowserOnline() && db) {
    try {
      const [gradSnap, gradesSnap] = await Promise.all([
        getSnapshot<GraduationResponse>(db, "graduation"),
        getSnapshot<GradesResponse>(db, "grades"),
      ]);
      if (gradSnap?.data && gradesSnap?.data) {
        graduationData.value = gradSnap.data;
        gradesData.value = gradesSnap.data;
      } else {
        error.value = "尚未缓存毕业自查与成绩快照，请联网后加载一次";
      }
    } catch {
      error.value = "读取本地毕业自查缓存失败";
    } finally {
      loading.value = false;
    }
    return;
  }
  const capturedUid = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  try {
    const [grad, grades] = await Promise.all([fetchGraduation(), fetchGrades()]);
    graduationData.value = grad;
    gradesData.value = grades;
    if (db && capturedUid != null) {
      void saveSnapshot(db, "graduation", grad, capturedUid, capturedEpoch).catch(() => {});
      void saveSnapshot(db, "grades", grades, capturedUid, capturedEpoch).catch(() => {});
    }
  } catch (err) {
    if (isNetworkError(err) && db) {
      const [gradSnap, gradesSnap] = await Promise.all([
        getSnapshot<GraduationResponse>(db, "graduation"),
        getSnapshot<GradesResponse>(db, "grades"),
      ]);
      if (gradSnap?.data && gradesSnap?.data) {
        graduationData.value = gradSnap.data;
        gradesData.value = gradesSnap.data;
        return;
      }
    }
    error.value =
      err instanceof ApiError
        ? err.message
        : err instanceof Error
          ? err.message
          : "学业与成绩信息加载失败，请稍后重试";
  } finally {
    loading.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="page">
    <div class="container grad-wrap">
      <header class="grad-head">
        <div>
          <h2 class="grad-title" data-page-title>毕业自查</h2>
          <p v-if="graduationData" class="grad-profile" data-testid="student-profile">
            {{ studentProfileText }}
          </p>
        </div>
        <div class="row">
          <button
            type="button"
            class="btn btn-primary btn-sm"
            data-testid="open-grade-import-btn"
            @click="importOpen = true"
          >
            <Upload :size="13" /> 导入成绩单
          </button>
          <button type="button" class="btn btn-sm" :disabled="loading" @click="load">
            <RefreshCw :size="13" /> {{ loading ? "刷新中…" : "刷新" }}
          </button>
        </div>
      </header>

      <div v-if="loading" class="stack" data-testid="loading-state" aria-busy="true">
        <p class="grad-loading">加载中…</p>
        <div class="skeleton" style="height: 120px" />
        <div class="skeleton" style="height: 180px" />
      </div>

      <div v-else-if="error" class="grad-error" data-testid="error-state" role="alert">
        <span>{{ error }}</span>
        <button type="button" class="btn btn-sm" data-testid="retry-btn" @click="load">重试</button>
      </div>

      <template v-else-if="graduationData && gradesData">
        <div
          v-if="allRulesMissing"
          class="grad-empty-banner"
          data-testid="empty-rules-banner"
          role="status"
        >
          尚未配置学业规则，无法给出毕业/学位结论
        </div>

        <section class="branch-grid" aria-label="毕业与学位要求核对">
          <article
            v-for="branch in branches"
            :key="branch.kind"
            class="card branch-card"
            :data-testid="`branch-${branch.kind}`"
          >
            <div class="branch-card__head">
              <h3 class="branch-card__title">
                {{ branch.kind === "graduation" ? "毕业要求" : "学位要求" }}
              </h3>
              <span
                class="status-pill"
                :class="`status-pill--${branch.status}`"
                data-testid="branch-status"
              >
                {{ verdictLabel(branch.status) }}
              </span>
            </div>

            <div class="branch-card__rule" data-testid="branch-rule">
              <template v-if="branch.rule">
                <span>规则 v{{ branch.rule.version_no }} · 来源 {{ branch.rule.source_ref.label }}</span>
                <span
                  v-if="branch.rule.source_ref.usable === false"
                  class="warn-badge"
                  data-testid="source-unusable-badge"
                >
                  来源不可用
                </span>
              </template>
              <span v-else>未绑定规则</span>
            </div>

            <p
              v-if="branch.status === 'unknown' && branch.reason_code"
              class="branch-card__reason"
              data-testid="branch-reason"
            >
              {{ reasonLabel(branch.reason_code) }}
            </p>

            <div class="v3-table branch-table" data-testid="branch-items">
              <div class="branch-table__head" aria-hidden="true">
                <span>要求项</span>
                <span>状态</span>
                <span>要求</span>
                <span>已得</span>
                <span>差额</span>
              </div>

              <p
                v-if="branch.items.length === 0"
                class="branch-table__empty"
                data-testid="branch-empty-items"
              >
                暂无要求明细
              </p>

              <div
                v-for="item in branch.items"
                :key="item.id"
                class="v3-table__row branch-table__row"
                data-testid="requirement-row"
              >
                <span class="req-name">
                  <span>{{ item.title }}</span>
                  <span
                    v-if="item.status === 'unknown' && item.reason_code"
                    class="req-reason"
                    data-testid="item-reason"
                  >
                    {{ reasonLabel(item.reason_code) }}
                  </span>
                </span>
                <span class="req-status">{{ verdictLabel(item.status) }}</span>
                <span class="req-num">{{ formatNumeric(item.required) }}</span>
                <span class="req-num">{{ formatNumeric(item.earned) }}</span>
                <span class="req-num">{{ formatNumeric(item.deficit) }}</span>
              </div>

              <div class="branch-table__totals" data-testid="branch-totals">
                <span>合计</span>
                <span>—</span>
                <span class="req-num">{{ formatNumeric(branch.totals.required) }}</span>
                <span class="req-num">{{ formatNumeric(branch.totals.earned) }}</span>
                <span class="req-num">{{ formatNumeric(branch.totals.deficit) }}</span>
              </div>
            </div>
          </article>
        </section>

        <section class="card grades-card" aria-label="成绩与修读记录">
          <div class="grades-card__head">
            <h3 class="branch-card__title">成绩明细</h3>
            <span class="grades-card__count">共 {{ gradesData.courses.length }} 门课程</span>
          </div>

          <p v-if="gradesData.courses.length === 0" class="branch-table__empty" data-testid="grades-empty">
            还没有导入成绩
          </p>

          <div v-else class="v3-table grades-table">
            <div class="grades-table__head" aria-hidden="true">
              <span>课程名称</span>
              <span>学分</span>
              <span>有效分数</span>
              <span>绩点</span>
              <span>来源指纹</span>
            </div>

            <div
              v-for="course in gradesData.courses"
              :key="course.course_name"
              class="grade-group"
            >
              <button
                type="button"
                class="v3-table__row grades-table__row"
                data-testid="grade-course-row"
                :aria-expanded="Boolean(expandedCourses[course.course_name])"
                @click="toggleCourse(course.course_name)"
              >
                <span class="grade-course-name">
                  <span>{{ course.course_name }}</span>
                  <span class="grade-attempt-tag">{{ course.attempt_count }} 次修读</span>
                </span>
                <span class="req-num">{{ formatNumeric(course.credit) }}</span>
                <span class="req-num">{{ formatNumeric(course.score_numeric) }}</span>
                <span class="req-num">{{ formatNumeric(course.gpa) }}</span>
                <span class="grade-source">
                  <span data-testid="course-source-hash">{{ sourceShortHash(course.source_ref) }}</span>
                  <span
                    v-if="course.source_ref.usable === false"
                    class="warn-badge"
                    data-testid="grade-source-unusable"
                  >
                    来源不可用
                  </span>
                </span>
              </button>

              <div
                v-if="expandedCourses[course.course_name]"
                class="attempts-panel"
                data-testid="course-attempts"
              >
                <div
                  v-for="attempt in attemptsForCourse(course.course_name)"
                  :key="attempt.id"
                  class="attempt-row"
                  data-testid="grade-attempt-row"
                >
                  <span>{{ attempt.term }}</span>
                  <span>{{ attempt.attempt_key }}</span>
                  <span>{{ attempt.score_raw }}</span>
                  <span>GPA {{ formatNumeric(attempt.gpa) }}</span>
                  <span>
                    {{ sourceShortHash(attempt.source_ref) }}
                    <span v-if="attempt.source_ref.usable === false" class="warn-badge">
                      来源不可用
                    </span>
                  </span>
                </div>
              </div>
            </div>
          </div>
        </section>
        <GpaSimulator :items="gradesData.items" />
      </template>

      <ImportDialog
        v-if="importOpen"
        v-model="importOpen"
        default-kind="grades"
        default-profile="flexible_v1"
        @committed="
          importOpen = false;
          void load();
        "
      />
    </div>
  </div>
</template>

<style scoped>
.grad-wrap {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.grad-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.grad-title {
  margin: 0;
  font-family: var(--font-display);
  font-size: 22px;
  font-weight: 700;
  letter-spacing: -0.01em;
  color: var(--ink);
}

.grad-profile {
  margin: 4px 0 0;
  font-size: 12.5px;
  color: var(--ink-3);
}

.grad-loading {
  margin: 0 0 8px;
  font-size: 13px;
  color: var(--ink-3);
}

.grad-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  background: color-mix(in srgb, var(--bad) 14%, transparent);
  color: var(--bad);
  border-radius: var(--r-md);
  padding: 12px 16px;
  font-size: 13px;
}

.grad-empty-banner {
  border-radius: var(--r-md);
  padding: 12px 16px;
  font-size: 13px;
  background: color-mix(in srgb, var(--warn) 14%, transparent);
  color: var(--warn);
  border: 1px solid color-mix(in srgb, var(--warn) 30%, transparent);
}

.branch-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}

.branch-card,
.grades-card {
  padding: 16px;
}

.branch-card__head,
.grades-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 10px;
}

.branch-card__title {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
  color: var(--ink);
}

.grades-card__count {
  font-size: 12.5px;
  color: var(--ink-3);
}

.status-pill {
  padding: 2px 10px;
  border-radius: var(--r-pill);
  font-size: 12px;
  font-weight: 600;
}

.status-pill--met {
  background: color-mix(in srgb, var(--good) 14%, transparent);
  color: var(--good);
}

.status-pill--unmet {
  background: color-mix(in srgb, var(--bad) 14%, transparent);
  color: var(--bad);
}

.status-pill--unknown {
  background: var(--well);
  color: var(--ink-2);
  border: 1px solid var(--well-line);
}

.branch-card__rule {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--ink-2);
  margin-bottom: 8px;
}

.branch-card__reason {
  margin: 0 0 10px;
  font-size: 12.5px;
  color: var(--warn);
}

.warn-badge {
  display: inline-block;
  padding: 1px 7px;
  border-radius: var(--r-pill);
  background: color-mix(in srgb, var(--bad) 14%, transparent);
  color: var(--bad);
  font-size: 11.5px;
  font-weight: 600;
}

/* 表格外框：.v3-table（v3.css）给了 r-lg 圆角 + 卡片描边，这里只压掉它的行高/网格，
   让本表的 5 列网格（.branch-table__* / .grades-table__*）生效 */
.branch-table,
.grades-table {
  border-radius: var(--r-md);
  background: var(--well);
  border: 1px solid var(--well-line);
}

.branch-table .v3-table__row,
.grades-table .v3-table__row {
  display: grid;
  height: auto;
  border-bottom: 1px solid var(--line);
}

.branch-table .v3-table__row:last-child,
.grades-table .v3-table__row:last-child {
  border-bottom: 0;
}

.branch-table__head,
.branch-table__row,
.branch-table__totals {
  display: grid;
  grid-template-columns: minmax(0, 1.8fr) 68px 62px 62px 62px;
  gap: 8px;
  align-items: center;
  padding: 10px 12px;
}

.branch-table__head,
.grades-table__head {
  font-size: 12px;
  color: var(--ink-3);
  border-bottom: 1px solid var(--line);
}

.branch-table__totals {
  font-size: 13px;
  font-weight: 600;
  border-top: 1px solid var(--line-2);
  color: var(--ink);
}

.branch-table__empty {
  padding: 14px 12px;
  margin: 0;
  font-size: 12.5px;
  color: var(--ink-3);
}

.req-name {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 13.5px;
  color: var(--ink);
}

.req-reason {
  font-size: 12px;
  color: var(--warn);
}

.req-status {
  font-size: 12.5px;
  color: var(--ink-2);
}

.req-num {
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 13px;
  text-align: right;
  color: var(--ink);
}

.grades-table__head,
.grades-table__row {
  display: grid;
  grid-template-columns: minmax(0, 1.8fr) 72px 84px 72px minmax(110px, 1fr);
  gap: 8px;
  align-items: center;
  padding: 10px 12px;
}

.grades-table__row {
  width: 100%;
  border: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.grades-table__row:hover {
  background: color-mix(in srgb, var(--ink) 6%, transparent);
}
}

.grade-course-name {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
}

.grade-attempt-tag {
  font-size: 12px;
  font-weight: 400;
  color: var(--ink-3);
}

.grade-source {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--ink-2);
}

.attempts-panel {
  padding: 6px 12px 10px 24px;
  background: var(--card-solid);
  border-top: 1px dashed var(--line-2);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.attempt-row {
  display: grid;
  grid-template-columns: 110px 90px 80px 90px minmax(0, 1fr);
  gap: 8px;
  font-size: 12.5px;
  color: var(--ink-2);
}

@media (max-width: 833px) {
  .branch-grid {
    grid-template-columns: 1fr;
  }
}
</style>
