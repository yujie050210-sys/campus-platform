<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { Download, RefreshCw } from "lucide-vue-next";
import EmptyState from "../../components/EmptyState.vue";
import { api, apiBlob, ApiError, formatDateTime } from "../../api/client";
import type {
  EvalCandidate,
  EvalCandidateList,
  EvalCandidatePatchInput,
  EvalCandidateStatus,
  EvalExportBatch,
} from "../../api/types";
import { getAuthSessionGen, isSessionStaleError } from "../../offline/network";
import { useAuth } from "../../stores/auth";

const auth = useAuth();

const STATUS_META: Record<EvalCandidateStatus, { label: string; tone: string }> = {
  needs_review: { label: "待复核脱敏", tone: "warning" },
  draft: { label: "草稿", tone: "neutral" },
  labelled: { label: "已标注", tone: "info" },
  approved: { label: "待导出", tone: "success" },
  exporting: { label: "导出中", tone: "ops" },
  export_failed: { label: "导出隔离", tone: "danger" },
  exported: { label: "已导出", tone: "primary" },
  rejected: { label: "已拒绝", tone: "muted" },
  retracted: { label: "已撤回", tone: "muted" },
};

const STATUS_FILTERS: Array<{ value: "" | EvalCandidateStatus; label: string }> = [
  { value: "", label: "全部" },
  { value: "needs_review", label: "待复核" },
  { value: "draft", label: "草稿" },
  { value: "labelled", label: "已标注" },
  { value: "approved", label: "待导出" },
  { value: "exporting", label: "导出中" },
  { value: "export_failed", label: "导出隔离" },
  { value: "exported", label: "已导出" },
  { value: "rejected", label: "已拒绝" },
  { value: "retracted", label: "已撤回" },
];

const UNEXPORTED_SET = new Set<EvalCandidateStatus>([
  "draft",
  "needs_review",
  "labelled",
  "approved",
  "rejected",
]);

const items = ref<EvalCandidate[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = 20;
const statusFilter = ref<"" | EvalCandidateStatus>("");
const loading = ref(true);
const error = ref("");
const flash = ref("");
const downloadError = ref("");
const busyId = ref<number | null>(null);
const exporting = ref(false);
const downloadingBatchId = ref<string | null>(null);
const lastExportBatch = ref<EvalExportBatch | null>(null);

// 内联标注编辑状态
const editingId = ref<number | null>(null);
const editQuestion = ref("");
const editExpectedStatus = ref<"answered" | "refused" | "clarify">("answered");
const editGoldenAnswer = ref("");
const editExpectedReason = ref("");
const editEvidenceKeys = ref("");
const editTags = ref("");

// 内联拒绝原因状态
const rejectingId = ref<number | null>(null);
const rejectReason = ref("");

let listReqSeq = 0;
let unmounted = false;
let downloadAbortController: AbortController | null = null;

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)));

function statusLabel(st: EvalCandidateStatus): string {
  return STATUS_META[st]?.label || st;
}

function statusTone(st: EvalCandidateStatus): string {
  return STATUS_META[st]?.tone || "neutral";
}

function formatDownloadError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 409) {
      return `[409] ${err.message || "批次尚未就绪或完整性校验失败，禁止下载"}`;
    }
    if (err.status === 410) {
      return `[410] ${err.message || "该导出批次已隔离或撤回，禁止下载"}`;
    }
    if (err.status === 503) {
      return `[503] ${err.message || "导出清单已损坏，请联系运维核查修复"}`;
    }
    return err.status ? `[${err.status}] ${err.message}` : err.message;
  }
  return err instanceof Error ? err.message : "下载导出批次失败";
}

function abortActiveDownload() {
  if (downloadAbortController) {
    downloadAbortController.abort();
    downloadAbortController = null;
  }
}

async function load() {
  const mySeq = ++listReqSeq;
  const authGen = getAuthSessionGen();
  const storeGen = auth.sessionGen;
  loading.value = true;
  error.value = "";
  try {
    const params = new URLSearchParams({
      page: String(page.value),
      page_size: String(pageSize),
    });
    if (statusFilter.value) params.set("status", statusFilter.value);
    const res = await api<EvalCandidateList>(`/admin/eval-candidates?${params}`);
    if (unmounted || mySeq !== listReqSeq || getAuthSessionGen() !== authGen || auth.sessionGen !== storeGen) {
      return;
    }
    items.value = res.items || [];
    total.value = res.total || 0;
  } catch (err) {
    if (unmounted || mySeq !== listReqSeq || getAuthSessionGen() !== authGen || auth.sessionGen !== storeGen) {
      return;
    }
    error.value = err instanceof ApiError ? err.message : "评测候选加载失败";
  } finally {
    if (!unmounted && mySeq === listReqSeq && getAuthSessionGen() === authGen && auth.sessionGen === storeGen) {
      loading.value = false;
    }
  }
}

function setStatusFilter(next: "" | EvalCandidateStatus) {
  statusFilter.value = next;
  page.value = 1;
  void load();
}

function gotoPage(next: number) {
  page.value = Math.min(totalPages.value, Math.max(1, next));
  void load();
}

function startEdit(item: EvalCandidate) {
  rejectingId.value = null;
  editingId.value = item.id;
  editQuestion.value = item.question_redacted;
  editExpectedStatus.value =
    item.expected_status === "refused" || item.expected_status === "clarify"
      ? item.expected_status
      : "answered";
  editGoldenAnswer.value = item.golden_answer || "";
  editExpectedReason.value = item.expected_reason_code || "";
  editEvidenceKeys.value = (item.gold_evidence_keys || []).join(", ");
  editTags.value = (item.tags || []).join(", ");
  error.value = "";
  flash.value = "";
}

function startReject(item: EvalCandidate) {
  editingId.value = null;
  rejectingId.value = item.id;
  rejectReason.value = item.reject_reason || "";
  error.value = "";
  flash.value = "";
}

async function patchItem(item: EvalCandidate, payload: EvalCandidatePatchInput, successText: string) {
  const authGen = getAuthSessionGen();
  const storeGen = auth.sessionGen;
  busyId.value = item.id;
  error.value = "";
  flash.value = "";
  try {
    const updated = await api<EvalCandidate>(`/admin/eval-candidates/${item.id}`, {
      method: "PATCH",
      body: payload,
    });
    if (unmounted || getAuthSessionGen() !== authGen || auth.sessionGen !== storeGen) return;
    const idx = items.value.findIndex((row) => row.id === item.id);
    if (idx >= 0) items.value[idx] = updated;
    editingId.value = null;
    rejectingId.value = null;
    rejectReason.value = "";
    flash.value = successText;
  } catch (err) {
    if (unmounted || getAuthSessionGen() !== authGen || auth.sessionGen !== storeGen) return;
    if (err instanceof ApiError && err.code === "VERSION_CONFLICT") {
      error.value = "该候选已被他人更新（版本冲突），正在刷新最新状态。";
      void load();
    } else if (err instanceof ApiError && err.code === "PII_DETECTED_IN_GOLDEN") {
      error.value = "标注内容检测到疑似个人敏感信息（PII），请脱敏后再保存。";
    } else {
      error.value = err instanceof ApiError ? err.message : "更新候选状态失败";
    }
  } finally {
    if (!unmounted && getAuthSessionGen() === authGen && auth.sessionGen === storeGen) {
      busyId.value = null;
    }
  }
}

async function saveLabel(item: EvalCandidate) {
  const evidenceKeys = editEvidenceKeys.value
    .split(/[,，\n]/)
    .map((s) => s.trim())
    .filter(Boolean);
  const tags = editTags.value
    .split(/[,，\n]/)
    .map((s) => s.trim())
    .filter(Boolean);
  const targetStatus: EvalCandidateStatus = item.status === "approved" ? "draft" : "labelled";
  await patchItem(
    item,
    {
      expected_version: item.version,
      status: targetStatus,
      question_redacted: editQuestion.value.trim(),
      expected_status: editExpectedStatus.value,
      golden_answer: editGoldenAnswer.value.trim(),
      expected_reason_code: editExpectedReason.value.trim(),
      gold_evidence_keys: evidenceKeys,
      tags,
    },
    targetStatus === "draft" ? "已保存修改并退回草稿重新审核。" : "已保存标注并进入待审核。",
  );
}

async function submitReject(item: EvalCandidate) {
  const reason = rejectReason.value.trim();
  if (!reason) {
    error.value = "请填写拒绝原因。";
    return;
  }
  await patchItem(
    item,
    {
      expected_version: item.version,
      status: "rejected",
      reject_reason: reason,
    },
    "已标记为已拒绝。",
  );
}

async function deleteItem(item: EvalCandidate) {
  if (!UNEXPORTED_SET.has(item.status)) return;
  const authGen = getAuthSessionGen();
  const storeGen = auth.sessionGen;
  busyId.value = item.id;
  error.value = "";
  flash.value = "";
  try {
    await api(`/admin/eval-candidates/${item.id}`, { method: "DELETE" });
    if (unmounted || getAuthSessionGen() !== authGen || auth.sessionGen !== storeGen) return;
    flash.value = `已删除未导出候选 #${item.id}。`;
    await load();
  } catch (err) {
    if (unmounted || getAuthSessionGen() !== authGen || auth.sessionGen !== storeGen) return;
    error.value = err instanceof ApiError ? err.message : "删除候选失败";
  } finally {
    if (!unmounted && getAuthSessionGen() === authGen && auth.sessionGen === storeGen) {
      busyId.value = null;
    }
  }
}

async function exportApproved() {
  const authGen = getAuthSessionGen();
  const storeGen = auth.sessionGen;
  exporting.value = true;
  error.value = "";
  downloadError.value = "";
  flash.value = "";
  try {
    const res = await api<EvalExportBatch>("/admin/eval-candidates/export", {
      method: "POST",
      body: {},
    });
    if (unmounted || getAuthSessionGen() !== authGen || auth.sessionGen !== storeGen) return;
    if (!res.batch_id || res.exported_count === 0) {
      flash.value = "当前没有可导出的已通过（approved）候选。";
      return;
    }
    lastExportBatch.value = res;
    flash.value = `已生成导出批次 ${res.batch_id}（共 ${res.exported_count} 条），请点击下方按钮安全下载。`;
    await load();
  } catch (err) {
    if (unmounted || getAuthSessionGen() !== authGen || auth.sessionGen !== storeGen) return;
    downloadError.value = formatDownloadError(err);
  } finally {
    if (!unmounted && getAuthSessionGen() === authGen && auth.sessionGen === storeGen) {
      exporting.value = false;
    }
  }
}

/** 严格通过 apiBlob + AbortController + auth.sessionGen 守卫下载批次 JSONL（禁止直链 <a href>）。 */
async function downloadBatch(batchId: string) {
  if (!batchId) return;
  abortActiveDownload();
  const capturedNetGen = getAuthSessionGen();
  const capturedStoreGen = auth.sessionGen;
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  downloadAbortController = controller;
  downloadingBatchId.value = batchId;
  downloadError.value = "";
  flash.value = "";

  try {
    const { blob } = await apiBlob(
      `/admin/eval-candidates/exports/${encodeURIComponent(batchId)}/download`,
      { ...(controller ? { signal: controller.signal } : {}) },
    );
    if (unmounted) return;
    if (getAuthSessionGen() !== capturedNetGen || auth.sessionGen !== capturedStoreGen) {
      downloadError.value = "检测到工作区会话已切换，已丢弃旧会话导出文件以避免跨工作区泄露。";
      return;
    }
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `batch-${batchId}.jsonl`;
    link.click();
    URL.revokeObjectURL(url);
    flash.value = `已下载导出批次 ${batchId}。`;
  } catch (err) {
    if (unmounted) return;
    if (
      isSessionStaleError(err) ||
      getAuthSessionGen() !== capturedNetGen ||
      auth.sessionGen !== capturedStoreGen
    ) {
      downloadError.value = "检测到工作区会话已切换，已取消下载。";
      return;
    }
    if ((err as { name?: string })?.name === "AbortError") {
      return;
    }
    downloadError.value = formatDownloadError(err);
  } finally {
    if (downloadAbortController === controller) {
      downloadAbortController = null;
    }
    if (!unmounted) {
      downloadingBatchId.value = null;
    }
  }
}

watch(
  () => auth.sessionGen,
  () => {
    abortActiveDownload();
  },
);

onMounted(() => {
  void load();
});

onBeforeUnmount(() => {
  unmounted = true;
  abortActiveDownload();
});
</script>

<template>
  <section class="eval-panel" data-testid="eval-candidates-panel">
    <div class="eval-toolbar">
      <div class="segmented eval-filters" role="tablist" aria-label="候选状态筛选" data-testid="eval-status-filters">
        <button
          v-for="opt in STATUS_FILTERS"
          :key="opt.value || 'all'"
          type="button"
          role="tab"
          :aria-selected="statusFilter === opt.value"
          :class="{ active: statusFilter === opt.value }"
          :data-testid="`eval-filter-${opt.value || 'all'}`"
          @click="setStatusFilter(opt.value)"
        >
          {{ opt.label }}
        </button>
      </div>

      <div class="eval-toolbar__actions">
        <button
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="exporting"
          data-testid="export-approved-btn"
          @click="exportApproved"
        >
          <Download :size="13" /> {{ exporting ? "导出中…" : "导出已通过批次" }}
        </button>
        <button
          type="button"
          class="btn btn-quiet btn-sm"
          :disabled="loading"
          data-testid="eval-refresh-btn"
          @click="load"
        >
          <RefreshCw :size="13" /> 刷新
        </button>
      </div>
    </div>

    <div v-if="lastExportBatch?.batch_id" class="batch-ready" data-testid="last-export-batch">
      <span>
        最新导出批次 <b class="num">{{ lastExportBatch.batch_id }}</b>（{{ lastExportBatch.exported_count }} 条）
      </span>
      <button
        type="button"
        class="btn btn-secondary btn-sm"
        :disabled="downloadingBatchId === lastExportBatch.batch_id"
        data-testid="download-last-batch-btn"
        @click="downloadBatch(lastExportBatch.batch_id!)"
      >
        <Download :size="13" />
        {{ downloadingBatchId === lastExportBatch.batch_id ? "下载中…" : "安全下载 JSONL" }}
      </button>
    </div>

    <p v-if="flash" class="banner banner-ok" data-testid="eval-flash">{{ flash }}</p>
    <p v-if="error" class="banner banner-error" role="alert" data-testid="eval-error">{{ error }}</p>
    <p v-if="downloadError" class="banner banner-error" role="alert" data-testid="eval-download-error">
      {{ downloadError }}
    </p>

    <div v-if="loading" class="stack-sm" aria-busy="true" data-testid="eval-loading">
      <div class="skeleton" style="height: 84px" />
      <div class="skeleton" style="height: 84px" />
    </div>

    <EmptyState
      v-else-if="!items.length"
      title="暂无评测候选"
      description="可以从知识缺口或点踩反馈中一键脱敏入库，标注审核通过后导出 JSONL 批次。"
    />

    <div v-else class="eval-list">
      <article
        v-for="item in items"
        :key="item.id"
        class="card eval-card"
        :data-testid="`eval-card-${item.id}`"
      >
        <header class="eval-card__head">
          <div class="eval-card__title-wrap">
            <span
              class="status-pill"
              :class="`status-pill--${statusTone(item.status)}`"
              :data-testid="`status-badge-${item.id}`"
            >
              {{ statusLabel(item.status) }}
            </span>
            <span class="caption num">#{{ item.id }} · v{{ item.version }}</span>
            <span class="tag">{{ item.source_type }}</span>
            <span class="caption num">出现 {{ item.occurrence_count }} 次</span>
            <span v-if="item.export_batch" class="caption num">批次 {{ item.export_batch }}</span>
          </div>
          <span class="caption num">{{ formatDateTime(item.updated_at || item.created_at) }}</span>
        </header>

        <p class="eval-question">{{ item.question_redacted }}</p>
        <p v-if="item.bad_answer_redacted" class="eval-bad-answer">
          原回答摘要（已脱敏）：{{ item.bad_answer_redacted }}
        </p>

        <div class="eval-meta">
          <span v-if="item.expected_status" class="tag tag-info">预期：{{ item.expected_status }}</span>
          <span v-if="item.expected_reason_code" class="caption">预期原因：{{ item.expected_reason_code }}</span>
          <span v-if="item.reason_code" class="caption">原始原因：{{ item.reason_code }}</span>
          <span v-for="t in item.tags" :key="t" class="tag">{{ t }}</span>
        </div>

        <p v-if="item.golden_answer" class="eval-golden">参考真值：{{ item.golden_answer }}</p>
        <p v-if="item.status === 'export_failed'" class="eval-alert" data-testid="export-failed-reason">
          导出失败隔离原因：{{ item.export_error || "MANIFEST_SHA_MISMATCH" }}（已禁止下载，请退回草稿或撤回）
        </p>
        <p v-if="item.status === 'rejected' && item.reject_reason" class="caption">
          拒绝原因：{{ item.reject_reason }}
        </p>

        <!-- 内联标注表单 -->
        <form
          v-if="editingId === item.id"
          class="eval-edit-form"
          data-testid="eval-edit-form"
          @submit.prevent="saveLabel(item)"
        >
          <label class="field">
            <span>脱敏问题</span>
            <textarea v-model="editQuestion" class="textarea" rows="2" required />
          </label>
          <div class="edit-row">
            <label class="field">
              <span>预期回答状态</span>
              <select v-model="editExpectedStatus" class="select" data-testid="edit-expected-status">
                <option value="answered">answered（应回答）</option>
                <option value="refused">refused（应拒答）</option>
                <option value="clarify">clarify（应澄清）</option>
              </select>
            </label>
            <label class="field">
              <span>预期原因码（拒答/澄清必填）</span>
              <input v-model="editExpectedReason" class="input" placeholder="如 NO_EVIDENCE" />
            </label>
          </div>
          <label class="field">
            <span>参考标准答案（应回答必填，禁止含 PII）</span>
            <textarea
              v-model="editGoldenAnswer"
              class="textarea"
              rows="2"
              data-testid="edit-golden-answer"
              placeholder="输入脱敏后的标准答案要点"
            />
          </label>
          <div class="edit-row">
            <label class="field">
              <span>参考证据键（逗号分隔，应回答必填）</span>
              <input
                v-model="editEvidenceKeys"
                class="input"
                data-testid="edit-evidence-keys"
                placeholder="如 doc:12:v1#sec3"
              />
            </label>
            <label class="field">
              <span>标签（逗号分隔）</span>
              <input v-model="editTags" class="input" placeholder="如 教务, 学分" />
            </label>
          </div>
          <div class="eval-actions">
            <button
              type="submit"
              class="btn btn-primary btn-sm"
              :disabled="busyId === item.id"
              data-testid="save-label-btn"
            >
              保存标注
            </button>
            <button type="button" class="btn btn-quiet btn-sm" @click="editingId = null">取消</button>
          </div>
        </form>

        <!-- 内联拒绝表单 -->
        <form
          v-else-if="rejectingId === item.id"
          class="eval-edit-form"
          data-testid="eval-reject-form"
          @submit.prevent="submitReject(item)"
        >
          <label class="field">
            <span>拒绝原因（必填）</span>
            <input
              v-model="rejectReason"
              class="input"
              data-testid="reject-reason-input"
              placeholder="如：重复问题或无效提问"
            />
          </label>
          <div class="eval-actions">
            <button
              type="submit"
              class="btn btn-primary btn-sm"
              :disabled="busyId === item.id"
              data-testid="confirm-reject-btn"
            >
              确认拒绝
            </button>
            <button type="button" class="btn btn-quiet btn-sm" @click="rejectingId = null">取消</button>
          </div>
        </form>

        <!-- 状态动作按钮 -->
        <div v-else class="eval-actions">
          <button
            v-if="item.status === 'needs_review'"
            type="button"
            class="btn btn-primary btn-sm"
            :disabled="busyId === item.id"
            data-testid="confirm-redaction-btn"
            @click="patchItem(item, { expected_version: item.version, status: 'draft' }, '已确认脱敏无误，进入草稿。')"
          >
            确认脱敏
          </button>

          <button
            v-if="item.status === 'draft' || item.status === 'labelled' || item.status === 'approved'"
            type="button"
            class="btn btn-secondary btn-sm"
            :disabled="busyId === item.id"
            data-testid="open-edit-btn"
            @click="startEdit(item)"
          >
            标注编辑
          </button>

          <button
            v-if="item.status === 'labelled'"
            type="button"
            class="btn btn-primary btn-sm"
            :disabled="busyId === item.id"
            data-testid="approve-candidate-btn"
            @click="patchItem(item, { expected_version: item.version, status: 'approved' }, '已审核通过，等待批次导出。')"
          >
            审核通过
          </button>

          <button
            v-if="item.status === 'labelled' || item.status === 'approved' || item.status === 'rejected' || item.status === 'export_failed'"
            type="button"
            class="btn btn-quiet btn-sm"
            :disabled="busyId === item.id"
            data-testid="back-to-draft-btn"
            @click="patchItem(item, { expected_version: item.version, status: 'draft' }, '已退回草稿。')"
          >
            {{ item.status === 'export_failed' ? '清理隔离并退回草稿' : '退回草稿' }}
          </button>

          <button
            v-if="item.status === 'needs_review' || item.status === 'draft' || item.status === 'labelled' || item.status === 'approved'"
            type="button"
            class="btn btn-quiet btn-sm"
            :disabled="busyId === item.id"
            data-testid="open-reject-btn"
            @click="startReject(item)"
          >
            拒绝
          </button>

          <button
            v-if="item.export_batch && (item.status === 'exported' || item.status === 'export_failed' || item.status === 'exporting')"
            type="button"
            class="btn btn-secondary btn-sm"
            :disabled="downloadingBatchId === item.export_batch"
            :data-testid="`download-batch-${item.id}`"
            @click="downloadBatch(item.export_batch)"
          >
            <Download :size="12" /> 下载批次
          </button>

          <button
            v-if="item.status === 'export_failed' || item.status === 'exported'"
            type="button"
            class="btn btn-quiet btn-sm"
            :disabled="busyId === item.id"
            data-testid="retract-candidate-btn"
            @click="patchItem(item, { expected_version: item.version, status: 'retracted' }, '已标记撤回并更新撤回清单。')"
          >
            撤回
          </button>

          <button
            v-if="UNEXPORTED_SET.has(item.status)"
            type="button"
            class="btn btn-quiet btn-sm danger-text"
            :disabled="busyId === item.id"
            data-testid="delete-candidate-btn"
            @click="deleteItem(item)"
          >
            删除
          </button>
        </div>
      </article>
    </div>

    <div v-if="items.length" class="pager">
      <span class="caption num">共 {{ total }} 条</span>
      <div class="row">
        <button class="btn btn-sm btn-quiet" type="button" :disabled="page <= 1" @click="gotoPage(page - 1)">
          上一页
        </button>
        <span class="caption num">{{ page }} / {{ totalPages }}</span>
        <button class="btn btn-sm btn-quiet" type="button" :disabled="page >= totalPages" @click="gotoPage(page + 1)">
          下一页
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.eval-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.eval-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.eval-filters {
  flex-wrap: wrap;
}

.eval-toolbar__actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.batch-ready {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 16px;
  border-radius: var(--r-md);
  background: var(--accent-soft);
  border: 1px solid var(--accent-line);
  font-size: 13px;
  color: var(--ink-2);
}

.banner {
  border-radius: var(--r-md);
  padding: 12px 16px;
  font-size: 13px;
}

.banner-ok {
  background: color-mix(in srgb, var(--good) 14%, transparent);
  color: var(--good);
  border: 1px solid color-mix(in srgb, var(--good) 30%, transparent);
}

.banner-error {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  border: 1px solid color-mix(in srgb, var(--bad) 30%, transparent);
}

.eval-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.eval-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 20px;
}

.eval-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.eval-card__title-wrap {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.status-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 10px;
  border-radius: var(--r-pill);
  font-size: 12px;
  font-weight: 600;
}

.status-pill--warning,
.status-pill--ops {
  background: var(--color-warning-bg);
  color: var(--color-warning);
}

.status-pill--danger {
  background: var(--color-danger-bg);
  color: var(--color-danger);
}

.status-pill--success {
  background: var(--color-success-bg);
  color: var(--color-success);
}

.status-pill--primary,
.status-pill--info {
  background: var(--accent-soft);
  color: var(--accent-deep);
  border: 1px solid var(--accent-line);
}

.status-pill--neutral,
.status-pill--muted {
  background: var(--well);
  color: var(--ink-3);
  border: 1px solid var(--well-line);
}

.eval-question {
  font-size: 14px;
  font-weight: 600;
  color: var(--color-ink);
  line-height: 1.5;
}

.eval-bad-answer {
  font-size: 12.5px;
  color: var(--ink-3);
  border-left: 2px solid var(--line-2);
  padding-left: 12px;
  line-height: 1.6;
}

.eval-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.eval-golden {
  font-size: 13px;
  line-height: 1.7;
  color: var(--ink);
  background: var(--well);
  border: 1px solid var(--well-line);
  border-radius: var(--r-sm);
  padding: 10px 12px;
}

.eval-alert {
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--color-danger);
  background: var(--color-danger-bg);
  border-radius: var(--r-sm);
  padding: 10px 12px;
}

.eval-edit-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
  border-radius: var(--r-md);
  background: var(--well);
  border: 1px solid var(--well-line);
}

.edit-row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ink-2);
}

.eval-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 2px;
}

.danger-text {
  color: var(--color-danger);
}

.pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 8px;
}

@media (max-width: 734px) {
  .edit-row {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
