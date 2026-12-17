<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import { getActivePinia } from "pinia";
import { ElDialog, ElMessage } from "element-plus";
import { AlertTriangle, CheckCircle2, Download, FileUp, LoaderCircle, RefreshCw } from "lucide-vue-next";
import {
  ACADEMIC_ACCEPT_ATTR,
  FLEXIBLE_ACCEPT_ATTR,
  buildAcademicCommitPayload,
  buildPreviewMetaSnapshot,
  commitAcademicImport,
  downloadAcademicTemplateBlob,
  getAcademicTemplateUrl,
  nextAcademicIdempotencyKey,
  parseJsonPasteRecords,
  previewAcademicImport,
  validateAcademicFile,
  validateAcademicText,
  type AcademicPreviewRequest,
} from "../../api/academics";
import { isDesktopTransportActive } from "../../api/client";
import type {
  AcademicImportCommitRequest,
  AcademicImportCommitResponse,
  AcademicImportFormat,
  AcademicImportKind,
  AcademicImportMeta,
  AcademicImportNeedsMappingResponse,
  AcademicImportPreviewedResponse,
  AcademicImportScope,
  AcademicImportSourceProfile,
} from "../../api/types";
import { usePreferences } from "../../stores/preferences";
import ColumnMappingStep from "./ColumnMappingStep.vue";
import ImportPreview from "./ImportPreview.vue";
import { classifyImportError, type ClassifiedImportError } from "./importErrors";

export type ImportPhase =
  | "idle"
  | "picking"
  | "previewing"
  | "mapping"
  | "previewed"
  | "committing"
  | "committed"
  | "failed";

type PendingCommitState = {
  batchId: number;
  payload: AcademicImportCommitRequest;
};

const props = withDefaults(
  defineProps<{
    modelValue: boolean;
    defaultProfile?: AcademicImportSourceProfile;
    defaultKind?: AcademicImportKind;
  }>(),
  {
    defaultProfile: "p1_template",
    defaultKind: "schedule",
  },
);

const emit = defineEmits<{
  (event: "update:modelValue", value: boolean): void;
  (event: "committed", result: AcademicImportCommitResponse): void;
}>();

const preferences = getActivePinia() ? usePreferences() : null;
const phase = ref<ImportPhase>("idle");
const inputMode = ref<"file" | "text">("file");
const activeProfile = ref<AcademicImportSourceProfile>(props.defaultProfile);

const form = reactive<{
  kind: AcademicImportKind;
  term: string;
  scope: AcademicImportScope;
  textFormat: "json" | "csv" | "tsv";
  rawText: string;
}>({
  kind: props.defaultKind,
  term:
    props.defaultProfile === "flexible_v1"
      ? (preferences?.prefs.current_term?.trim() ?? "")
      : "",
  scope: "partial",
  textFormat: "json",
  rawText: "",
});

const termSuggestions = computed<string[]>(() => {
  const year = new Date().getFullYear();
  const list: string[] = [];
  const prefTerm = preferences?.prefs.current_term?.trim();
  if (prefTerm) list.push(prefTerm);
  for (let y = year + 1; y >= year - 4; y -= 1) {
    const t2 = `${y - 1}-${y}-2`;
    const t1 = `${y - 1}-${y}-1`;
    if (!list.includes(t2)) list.push(t2);
    if (!list.includes(t1)) list.push(t1);
  }
  return list;
});

const acceptAttr = computed(() =>
  activeProfile.value === "flexible_v1" ? FLEXIBLE_ACCEPT_ATTR : ACADEMIC_ACCEPT_ATTR,
);

const allowEmptyTerm = computed(
  () => activeProfile.value === "flexible_v1" && form.kind === "grades",
);

const templateDownloadUrl = computed(() => getAcademicTemplateUrl(form.kind));
const downloadingTemplate = ref(false);

async function onTemplateDownloadClick(event: MouseEvent) {
  if (!isDesktopTransportActive()) return;
  event.preventDefault();
  if (downloadingTemplate.value) return;
  downloadingTemplate.value = true;
  try {
    const { blob, filename } = await downloadAcademicTemplateBlob(form.kind);
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.click();
    URL.revokeObjectURL(url);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "下载模板失败，请稍后重试");
  } finally {
    downloadingTemplate.value = false;
  }
}

const selectedFile = ref<File | null>(null);
const detectedFileFormat = ref<AcademicImportFormat | null>(null);
const dragging = ref(false);

const firstFocusRef = ref<HTMLSelectElement | null>(null);
const fileInputRef = ref<HTMLInputElement | null>(null);
const confirmCancelRef = ref<HTMLButtonElement | null>(null);

const localError = ref("");
const cancelNotice = ref("");
const errorState = ref<ClassifiedImportError | null>(null);

const previewResult = ref<AcademicImportPreviewedResponse | null>(null);
const mappingState = ref<AcademicImportNeedsMappingResponse | null>(null);
const previewSnapshot = ref<AcademicImportMeta | null>(null);
const commitIdempotencyKey = ref("");
const pendingCommit = ref<PendingCommitState | null>(null);
const commitResult = ref<AcademicImportCommitResponse | null>(null);
const confirmOpen = ref(false);

const nowMs = ref(Date.now());
let countdownTimer: number | null = null;
let previewAbortController: AbortController | null = null;
let requestEpoch = 0;
let isUnmounted = false;

const isCommitInFlight = computed(() => phase.value === "committing");
const isPreviewInFlight = computed(() => phase.value === "previewing");

const showInputForm = computed(() => {
  if (phase.value === "idle" || phase.value === "picking" || phase.value === "previewing") {
    return true;
  }
  return phase.value === "failed" && previewResult.value === null;
});

const isLocallyExpired = computed(() => {
  if (!previewResult.value) return false;
  return isExpiredAt(previewResult.value.expires_at, nowMs.value);
});

const remainingText = computed(() => {
  if (!previewResult.value) return "";
  const expiresMs = new Date(previewResult.value.expires_at).getTime();
  if (Number.isNaN(expiresMs)) return previewResult.value.expires_at;
  const diffMs = expiresMs - nowMs.value;
  if (diffMs <= 0) return "本地预览已到期";
  const mins = Math.max(1, Math.ceil(diffMs / 60000));
  return `有效期剩余 ${mins} 分钟`;
});

const kindLabel = computed(() => {
  const kind = previewResult.value?.kind ?? form.kind;
  return kind === "schedule" ? "课表 (schedule)" : "成绩 (grades)";
});

const canConfirmSameKey = computed(
  () =>
    phase.value === "failed" &&
    errorState.value?.recovery === "confirm_same_key" &&
    pendingCommit.value !== null,
);

const isAuthOrPermissionBlocked = computed(
  () =>
    phase.value === "failed" &&
    (errorState.value?.recovery === "unauthorized" || errorState.value?.recovery === "keep_form"),
);

function isExpiredAt(expiresAt: string, currentMs: number): boolean {
  const target = new Date(expiresAt).getTime();
  if (Number.isNaN(target)) return false;
  return currentMs >= target;
}

function stopCountdown() {
  if (countdownTimer !== null) {
    window.clearInterval(countdownTimer);
    countdownTimer = null;
  }
}

function startCountdown() {
  stopCountdown();
  nowMs.value = Date.now();
  countdownTimer = window.setInterval(() => {
    nowMs.value = Date.now();
  }, 15000);
}

function abortPreviewRequest() {
  if (previewAbortController) {
    previewAbortController.abort();
    previewAbortController = null;
  }
}

function cleanupAndReset() {
  requestEpoch += 1;
  abortPreviewRequest();
  stopCountdown();
  phase.value = "idle";
  localError.value = "";
  cancelNotice.value = "";
  errorState.value = null;
  previewResult.value = null;
  mappingState.value = null;
  previewSnapshot.value = null;
  commitIdempotencyKey.value = "";
  pendingCommit.value = null;
  commitResult.value = null;
  confirmOpen.value = false;
  selectedFile.value = null;
  detectedFileFormat.value = null;
  dragging.value = false;
  activeProfile.value = props.defaultProfile;
  form.kind = props.defaultKind;
  form.rawText = "";
  if (fileInputRef.value) {
    fileInputRef.value.value = "";
  }
}

function focusFirstControl() {
  firstFocusRef.value?.focus();
  nextTick(() => {
    nextTick(() => {
      if (props.modelValue && !confirmOpen.value && showInputForm.value) {
        firstFocusRef.value?.focus();
      }
    });
  });
}

watch(
  () => props.modelValue,
  (open, wasOpen) => {
    if (open && !wasOpen) {
      nextTick(focusFirstControl);
    } else if (!open && wasOpen) {
      cleanupAndReset();
    }
  },
);

onMounted(() => {
  if (props.modelValue) {
    nextTick(focusFirstControl);
  }
});

onBeforeUnmount(() => {
  isUnmounted = true;
  requestEpoch += 1;
  abortPreviewRequest();
  stopCountdown();
});

function markPicking() {
  if (phase.value === "idle") {
    phase.value = "picking";
  } else if (phase.value === "failed" && previewResult.value === null && isAuthOrPermissionBlocked.value) {
    errorState.value = null;
    phase.value = "picking";
  }
  cancelNotice.value = "";
}

function switchInputMode(mode: "file" | "text") {
  if (isPreviewInFlight.value || isCommitInFlight.value || mode === inputMode.value) return;
  inputMode.value = mode;
  localError.value = "";
  markPicking();
  errorState.value = null;
}

function openFilePicker() {
  if (isPreviewInFlight.value || isCommitInFlight.value) return;
  fileInputRef.value?.click();
}

function switchProfile(profile: AcademicImportSourceProfile) {
  if (isPreviewInFlight.value || isCommitInFlight.value || activeProfile.value === profile) return;
  activeProfile.value = profile;
  localError.value = "";
  errorState.value = null;
  if (selectedFile.value) {
    const check = validateAcademicFile(selectedFile.value, activeProfile.value);
    if (!check.ok) {
      localError.value = check.message;
      selectedFile.value = null;
      detectedFileFormat.value = null;
    } else {
      detectedFileFormat.value = check.format;
    }
  }
}

function acceptFile(file: File) {
  markPicking();
  errorState.value = null;
  const check = validateAcademicFile(file, activeProfile.value);
  if (!check.ok) {
    localError.value = check.message;
    selectedFile.value = null;
    detectedFileFormat.value = null;
    phase.value = "picking";
    return;
  }
  localError.value = "";
  selectedFile.value = file;
  detectedFileFormat.value = check.format;
  phase.value = "picking";
}

function acceptFileList(files: FileList | null | undefined) {
  if (!files || files.length === 0) return;
  if (files.length > 1) {
    markPicking();
    errorState.value = null;
    localError.value = "一次只能导入一个文件，请重新选择单个文件";
    selectedFile.value = null;
    detectedFileFormat.value = null;
    if (fileInputRef.value) {
      fileInputRef.value.value = "";
    }
    phase.value = "picking";
    return;
  }
  acceptFile(files[0]);
}

function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement;
  acceptFileList(input.files);
}

function onDropFile(event: DragEvent) {
  dragging.value = false;
  if (isPreviewInFlight.value || isCommitInFlight.value) return;
  acceptFileList(event.dataTransfer?.files);
}

function buildPreviewRequest(
  columnMapping?: Record<string, string | number>,
): AcademicPreviewRequest | null {
  const trimmedTerm = form.term.trim();
  if (!trimmedTerm && !allowEmptyTerm.value) {
    localError.value = "请填写学期（term），最多 32 个字符";
    return null;
  }
  const profile = activeProfile.value;
  const mappingPart =
    profile === "flexible_v1" && columnMapping && Object.keys(columnMapping).length > 0
      ? { column_mapping: columnMapping }
      : {};

  if (inputMode.value === "file") {
    if (!selectedFile.value) {
      localError.value =
        profile === "flexible_v1"
          ? "请先选择要导入的文件（.xlsx / .xls / .html / .csv / .tsv / .pdf / .json）"
          : "请先选择要导入的文件（.xlsx / .csv / .tsv / .pdf / .json）";
      return null;
    }
    const check = validateAcademicFile(selectedFile.value, profile);
    if (!check.ok) {
      localError.value = check.message;
      return null;
    }
    detectedFileFormat.value = check.format;
    return {
      mode: "file",
      kind: form.kind,
      term: trimmedTerm,
      scope: form.scope,
      source_profile: profile,
      source_format: check.format,
      file: selectedFile.value,
      ...mappingPart,
    };
  }

  const textCheck = validateAcademicText(form.rawText);
  if (!textCheck.ok) {
    localError.value = textCheck.message;
    return null;
  }

  if (form.textFormat === "json") {
    const parsed = parseJsonPasteRecords(form.rawText);
    if (!parsed.ok) {
      localError.value = parsed.message;
      return null;
    }
    return {
      mode: "json",
      kind: form.kind,
      term: trimmedTerm,
      scope: form.scope,
      source_profile: profile,
      records: parsed.records,
      ...mappingPart,
    };
  }

  return {
    mode: "text",
    kind: form.kind,
    term: trimmedTerm,
    scope: form.scope,
    source_profile: profile,
    source_format: form.textFormat,
    raw_text: form.rawText,
    ...mappingPart,
  };
}

async function submitPreview(columnMapping?: Record<string, string | number>) {
  if (isPreviewInFlight.value || isCommitInFlight.value || isAuthOrPermissionBlocked.value) return;
  localError.value = "";
  cancelNotice.value = "";
  errorState.value = null;

  const request = buildPreviewRequest(columnMapping);
  if (!request) {
    if (phase.value === "idle") phase.value = "picking";
    return;
  }

  // 重新预览一律作为独立新批次：清除旧批次状态与旧幂等键，省略 replaces_batch_id
  stopCountdown();
  previewResult.value = null;
  mappingState.value = null;
  previewSnapshot.value = null;
  pendingCommit.value = null;
  commitResult.value = null;
  commitIdempotencyKey.value = "";

  const epoch = ++requestEpoch;
  const controller = new AbortController();
  previewAbortController = controller;
  const snapshot = buildPreviewMetaSnapshot(request);
  phase.value = "previewing";

  try {
    const response = await previewAcademicImport(request, controller.signal);
    if (isUnmounted || epoch !== requestEpoch || !props.modelValue) return;
    previewAbortController = null;
    if (response.status === "needs_mapping") {
      mappingState.value = response;
      previewSnapshot.value = snapshot;
      phase.value = "mapping";
      return;
    }
    previewResult.value = response;
    previewSnapshot.value = snapshot;
    // 新 preview 成功后才生成新的 idempotency_key
    commitIdempotencyKey.value = nextAcademicIdempotencyKey();
    pendingCommit.value = null;
    phase.value = "previewed";
    startCountdown();
  } catch (error) {
    if (isUnmounted || epoch !== requestEpoch || !props.modelValue) return;
    previewAbortController = null;
    const classified = classifyImportError(error, "preview");
    errorState.value = classified;
    phase.value = classified.recovery === "back_to_picking" ? "picking" : "failed";
  }
}

function handleMappingConfirm(columnMapping: Record<string, string | number>) {
  void submitPreview(columnMapping);
}

function handleMappingBack() {
  mappingState.value = null;
  phase.value = "picking";
}

function cancelPreview() {
  if (!isPreviewInFlight.value) return;
  requestEpoch += 1;
  abortPreviewRequest();
  errorState.value = null;
  localError.value = "";
  cancelNotice.value = "已取消等待（仅中止前端请求等待，不表示服务端已撤销处理）。";
  phase.value = "picking";
}

function startFreshRepreview() {
  if (isCommitInFlight.value) return;
  stopCountdown();
  previewResult.value = null;
  previewSnapshot.value = null;
  pendingCommit.value = null;
  commitResult.value = null;
  commitIdempotencyKey.value = "";
  errorState.value = null;
  localError.value = "";
  cancelNotice.value = "";
  confirmOpen.value = false;
  phase.value = "picking";
}

function openCommitConfirm() {
  if (phase.value !== "previewed" || !previewResult.value) return;
  nowMs.value = Date.now();
  if (isExpiredAt(previewResult.value.expires_at, nowMs.value)) {
    errorState.value = {
      code: "",
      status: null,
      requestId: "",
      title: "本地预览已到期",
      message: "预览有效期已过，已阻止发起首次提交。",
      actionHint: "本地到期不自动重发预览，请点击「重新导入」重新预览。",
      detailItems: [],
      recovery: "restart_repreview",
      stopOldKey: true,
      autoRetryable: false,
      isUnknownCode: false,
      isNetworkError: false,
    };
    return;
  }
  errorState.value = null;
  confirmOpen.value = true;
  nextTick(() => confirmCancelRef.value?.focus());
}

function closeCommitConfirm() {
  if (isCommitInFlight.value) return;
  // 取消二次确认绝不销毁当前预览批次
  confirmOpen.value = false;
}

async function executeCommit(target: PendingCommitState) {
  if (isCommitInFlight.value) return;
  const epoch = ++requestEpoch;
  phase.value = "committing";
  errorState.value = null;
  cancelNotice.value = "";

  try {
    const response = await commitAcademicImport(target.batchId, target.payload);
    if (isUnmounted || epoch !== requestEpoch || !props.modelValue) return;
    commitResult.value = response;
    pendingCommit.value = null;
    stopCountdown();
    phase.value = "committed";
    emit("committed", response);
  } catch (error) {
    if (isUnmounted || epoch !== requestEpoch || !props.modelValue) return;
    const classified = classifyImportError(error, "commit");
    errorState.value = classified;

    if (classified.recovery === "reset_idle_repreview") {
      stopCountdown();
      previewResult.value = null;
      previewSnapshot.value = null;
      pendingCommit.value = null;
      commitIdempotencyKey.value = "";
      phase.value = "idle";
      return;
    }

    if (classified.stopOldKey) {
      // 终态冲突 / MUTATION_KEY_INVALID / 未知码：立即停止旧键与原提交体
      pendingCommit.value = null;
      commitIdempotencyKey.value = "";
    }

    phase.value = "failed";
  }
}

async function confirmAndCommit() {
  if (isCommitInFlight.value || !previewResult.value) return;
  nowMs.value = Date.now();
  // 本地到期只阻止首次提交；若已发出过请求，由 retryCommitSameKey 负责同键确认
  if (!pendingCommit.value && isExpiredAt(previewResult.value.expires_at, nowMs.value)) {
    confirmOpen.value = false;
    errorState.value = {
      code: "",
      status: null,
      requestId: "",
      title: "本地预览已到期",
      message: "预览有效期已过，已阻止发起首次提交。",
      actionHint: "本地到期不自动重发预览，请点击「重新导入」重新预览。",
      detailItems: [],
      recovery: "restart_repreview",
      stopOldKey: true,
      autoRetryable: false,
      isUnknownCode: false,
      isNetworkError: false,
    };
    return;
  }

  const key = commitIdempotencyKey.value || nextAcademicIdempotencyKey();
  commitIdempotencyKey.value = key;
  const payload = buildAcademicCommitPayload(previewResult.value, key);
  const target: PendingCommitState = {
    batchId: previewResult.value.batch_id,
    payload,
  };
  pendingCommit.value = target;
  confirmOpen.value = false;
  await executeCommit(target);
}

async function retryCommitSameKey() {
  if (isCommitInFlight.value || !pendingCommit.value) return;
  // 允许在本地过期后对已发出且结果未知的请求继续同键确认原结果
  await executeCommit(pendingCommit.value);
}

function handleBeforeClose(done: () => void) {
  if (isCommitInFlight.value) return;
  cleanupAndReset();
  done();
}

function handleModelValueUpdate(next: boolean) {
  if (!next && isCommitInFlight.value) return;
  if (!next) {
    cleanupAndReset();
  }
  emit("update:modelValue", next);
}

function requestClose() {
  if (isCommitInFlight.value) return;
  cleanupAndReset();
  emit("update:modelValue", false);
}

function humanSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MiB`;
}
</script>

<template>
  <ElDialog
    :model-value="modelValue"
    title="导入课表 / 成绩"
    width="880px"
    align-center
    :close-on-click-modal="!isCommitInFlight"
    :close-on-press-escape="!isCommitInFlight && !confirmOpen"
    :show-close="!isCommitInFlight"
    :before-close="handleBeforeClose"
    @update:model-value="handleModelValueUpdate"
    @open-auto-focus="focusFirstControl"
    @opened="focusFirstControl"
  >
    <div v-if="modelValue" class="import-dialog" :data-phase="phase">
      <div class="phase-strip">
        <span class="tag tag-blue">状态：{{ phase }}</span>
        <span class="caption">
          来源模板：{{ activeProfile }}（{{ activeProfile === "flexible_v1" ? "通用智能识别" : "手工声明 · 用户自证" }}）
        </span>
        <div v-if="defaultProfile === 'flexible_v1'" class="profile-switcher" data-testid="profile-switcher">
          <button
            type="button"
            class="btn btn-xs"
            :class="activeProfile === 'flexible_v1' ? 'btn-primary' : 'btn-quiet'"
            data-testid="profile-btn-flexible"
            @click="switchProfile('flexible_v1')"
          >
            通用智能识别
          </button>
          <button
            type="button"
            class="btn btn-xs"
            :class="activeProfile === 'p1_template' ? 'btn-primary' : 'btn-quiet'"
            data-testid="profile-btn-p1"
            @click="switchProfile('p1_template')"
          >
            严格标准模板
          </button>
        </div>
      </div>

      <div v-if="cancelNotice" class="notice-banner" role="status">
        <span>[提示] {{ cancelNotice }}</span>
      </div>

      <div v-if="localError" class="error-banner" role="alert">
        <AlertTriangle :size="16" />
        <span>[校验提示] {{ localError }}</span>
      </div>

      <div v-if="errorState" class="error-banner error-banner--stack" role="alert">
        <div class="error-banner__head">
          <AlertTriangle :size="16" />
          <strong>[错误] {{ errorState.title }}</strong>
          <span v-if="errorState.code" class="tag tag-danger mono">{{ errorState.code }}</span>
          <span v-if="errorState.requestId" class="caption mono">请求编号：{{ errorState.requestId }}</span>
        </div>
        <p class="raw-pre">{{ errorState.message }}</p>
        <p class="caption">{{ errorState.actionHint }}</p>
        <dl v-if="errorState.detailItems.length > 0" class="error-detail-list">
          <div v-for="(item, idx) in errorState.detailItems" :key="idx" class="error-detail-item">
            <dt>[错误定位] {{ item.label }}</dt>
            <dd class="raw-pre">{{ item.value }}</dd>
          </div>
        </dl>
      </div>

      <template v-if="phase === 'committed' && commitResult">
        <section class="commit-success" aria-label="导入提交完成">
          <div class="commit-success__head">
            <CheckCircle2 :size="20" />
            <h3>导入已提交并落库</h3>
          </div>
          <dl class="commit-facts">
            <div>
              <dt>写入记录数</dt>
              <dd class="num">{{ commitResult.record_count }} 条</dd>
            </div>
            <div>
              <dt>数据版本 (revision)</dt>
              <dd class="num">{{ commitResult.revision }}</dd>
            </div>
          </dl>
          <p class="caption">
            数据已持久化保存。若已在课表页查询对应学期，课表将自动刷新；否则请在课表页输入学期后查询查看。
          </p>
        </section>
      </template>

      <template v-else-if="showInputForm">
        <div class="stack-sm">
          <div class="grid-3">
            <label class="field">
              <span>数据类型 (kind)</span>
              <select
                ref="firstFocusRef"
                v-model="form.kind"
                class="select"
                :disabled="isPreviewInFlight"
                @change="markPicking"
              >
                <option value="schedule">课表 (schedule)</option>
                <option value="grades">成绩 (grades)</option>
              </select>
            </label>

            <label class="field">
              <span>{{ allowEmptyTerm ? "学年学期 (term，多学期总成绩单可留空)" : "学年学期 (term，必填)" }}</span>
              <input
                v-model="form.term"
                class="input"
                type="text"
                list="academic-term-suggestions"
                :placeholder="allowEmptyTerm ? '留空自动分学期识别，或填 2026-2027-1' : '例如：2026-2027-1'"
                :disabled="isPreviewInFlight"
                @input="markPicking"
              />
              <datalist id="academic-term-suggestions">
                <option v-for="t in termSuggestions" :key="t" :value="t" />
              </datalist>
            </label>

            <label class="field">
              <span>写入范围 (scope)</span>
              <select
                v-model="form.scope"
                class="select"
                :disabled="isPreviewInFlight"
                @change="markPicking"
              >
                <option value="partial">合并更新 (partial)</option>
                <option value="full">整批替换 (full)</option>
              </select>
            </label>
          </div>

          <div class="mode-bar">
            <div class="segmented" role="tablist" aria-label="输入方式">
              <button
                type="button"
                role="tab"
                :aria-selected="inputMode === 'file'"
                :aria-disabled="isPreviewInFlight || inputMode === 'file'"
                :class="{ active: inputMode === 'file' }"
                :disabled="isPreviewInFlight || inputMode === 'file'"
                @click="switchInputMode('file')"
              >
                上传文件
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="inputMode === 'text'"
                :aria-disabled="isPreviewInFlight || inputMode === 'text'"
                :class="{ active: inputMode === 'text' }"
                :disabled="isPreviewInFlight || inputMode === 'text'"
                @click="switchInputMode('text')"
              >
                粘贴文本
              </button>
            </div>
            <span class="fine-print">
              <template v-if="activeProfile === 'flexible_v1'">
                支持正方/强智/青果等导出表（.xlsx / 伪 .xls HTML / .html / .csv / .tsv / .pdf / .json）。
              </template>
              <template v-else>
                PDF 仅支持 P1 合成标准成绩单模板（TAB 分隔 4 列），不支持课表 PDF 或任意学校成绩单。
              </template>
            </span>
            <a
              :href="templateDownloadUrl"
              download
              class="btn btn-quiet btn-xs"
              data-testid="download-template-link"
              @click="onTemplateDownloadClick"
            >
              <Download :size="12" /> 下载标准{{ form.kind === "schedule" ? "课表" : "成绩" }}模板 (.xlsx)
            </a>
          </div>

          <div v-if="inputMode === 'file'" class="stack-sm">
            <input
              ref="fileInputRef"
              type="file"
              :accept="acceptAttr"
              class="sr-only"
              tabindex="-1"
              @click.stop
              @change="onFileChange"
            />
            <div
              class="dropzone"
              :class="{ 'is-dragging': dragging, 'has-file': !!selectedFile }"
              role="button"
              tabindex="0"
              aria-label="选择或拖入导入文件"
              @click="openFilePicker"
              @keydown.enter.prevent="openFilePicker"
              @keydown.space.prevent="openFilePicker"
              @dragover.prevent="dragging = true"
              @dragleave.prevent="dragging = false"
              @drop.prevent="onDropFile"
            >
              <FileUp :size="22" />
              <template v-if="selectedFile">
                <p class="dropzone__title">{{ selectedFile.name }}</p>
                <p class="caption num">
                  {{ humanSize(selectedFile.size) }} · 格式：{{ detectedFileFormat }} · 点击或按回车可更换
                </p>
              </template>
              <template v-else>
                <p class="dropzone__title">拖入文件，或点击 / 按回车选择</p>
                <p class="caption">支持 .xlsx / .csv / .tsv / .pdf / .json，单文件 ≤ 10 MiB</p>
              </template>
            </div>
            <div>
              <button
                type="button"
                class="btn btn-quiet btn-sm"
                :disabled="isPreviewInFlight"
                @click="openFilePicker"
              >
                选择文件
              </button>
            </div>
          </div>

          <div v-else class="stack-sm">
            <label class="field">
              <span>文本格式</span>
              <select
                v-model="form.textFormat"
                class="select"
                :disabled="isPreviewInFlight"
                @change="markPicking"
              >
                <option value="json">JSON（记录数组或 {"records": [...]}）</option>
                <option value="csv">文本（CSV 逗号分隔）</option>
                <option value="tsv">文本（TSV 制表符分隔）</option>
              </select>
            </label>
            <label class="field">
              <span>粘贴内容（上传时保留原文与首尾空格）</span>
              <textarea
                v-model="form.rawText"
                class="textarea raw-pre"
                rows="6"
                placeholder="粘贴 JSON 记录或 CSV / TSV 文本..."
                :disabled="isPreviewInFlight"
                @input="markPicking"
              />
            </label>
          </div>

          <div v-if="isPreviewInFlight" class="inflight-bar" role="status">
            <LoaderCircle :size="15" class="spin" />
            <span>上传/解析预览中…（取消仅中止前端等待，不会发送撤销请求）</span>
          </div>
        </div>
      </template>

      <template v-else-if="phase === 'mapping' && mappingState">
        <ColumnMappingStep
          :mapping="mappingState"
          :submitting="isPreviewInFlight"
          @confirm="handleMappingConfirm"
          @back="handleMappingBack"
        />
      </template>

      <template v-else-if="previewResult && previewSnapshot">
        <div v-if="isCommitInFlight" class="inflight-bar" role="status">
          <LoaderCircle :size="15" class="spin" />
          <span>提交中… 请勿刷新页面（已锁定关闭与 Esc）</span>
        </div>

        <ImportPreview
          :preview="previewResult"
          :source-profile="previewSnapshot.source_profile"
          :source-format="previewSnapshot.source_format"
          :is-expired="isLocallyExpired"
          :remaining-text="remainingText"
        />
      </template>

      <ElDialog
        v-if="confirmOpen && previewResult"
        :model-value="confirmOpen"
        title="确认提交学业导入"
        width="520px"
        align-center
        :close-on-click-modal="false"
        :close-on-press-escape="!isCommitInFlight"
        :show-close="!isCommitInFlight"
        @open-auto-focus="() => confirmCancelRef?.focus()"
        @update:model-value="(val: boolean) => { if (!val) closeCommitConfirm(); }"
      >
        <div class="confirm-card">
          <dl class="confirm-facts">
            <div>
              <dt>数据类型</dt>
              <dd>{{ kindLabel }}</dd>
            </div>
            <div>
              <dt>学年学期</dt>
              <dd class="raw-pre">{{ previewResult.term }}</dd>
            </div>
            <div>
              <dt>记录数量</dt>
              <dd class="num">{{ previewResult.record_count }} 条</dd>
            </div>
            <div>
              <dt>写入范围</dt>
              <dd>
                <span v-if="previewResult.scope === 'partial'">
                  合并更新 (partial)：按稳定业务键增量更新或新增，不删除同范围既有其他记录。
                </span>
                <span v-else class="confirm-full-danger">
                  [整批替换警示] 整批替换 (full)：将替换当前用户在「{{ kindLabel }}」与学期「{{
                    previewResult.terms && previewResult.terms.length > 1
                      ? previewResult.terms.join("、")
                      : previewResult.term
                  }}」下的全部事实记录；替换范围仅限该用户该 {{ previewResult.kind }} 与上述学期，不跨类型、不删除另一类课表或成绩数据，也不删除其他学期的历史记录。
                </span>
              </dd>
            </div>
          </dl>
        </div>
        <template #footer>
          <div class="confirm-actions">
            <button
              ref="confirmCancelRef"
              type="button"
              class="btn btn-quiet btn-sm"
              :disabled="isCommitInFlight"
              @click="closeCommitConfirm"
            >
              取消
            </button>
            <button
              type="button"
              class="btn btn-primary btn-sm"
              :disabled="isCommitInFlight"
              @click="confirmAndCommit"
            >
              确认提交
            </button>
          </div>
        </template>
      </ElDialog>
    </div>

    <template #footer>
      <div class="dialog-footer">
        <template v-if="phase === 'committed'">
          <button type="button" class="btn btn-quiet btn-sm" @click="startFreshRepreview">继续导入</button>
          <button type="button" class="btn btn-primary btn-sm" @click="requestClose">关闭</button>
        </template>

        <template v-else-if="isPreviewInFlight">
          <button type="button" class="btn btn-quiet btn-sm" @click="cancelPreview">取消等待</button>
          <button type="button" class="btn btn-primary btn-sm" disabled>上传/解析预览中…</button>
        </template>

        <template v-else-if="isCommitInFlight">
          <button type="button" class="btn btn-quiet btn-sm" disabled>提交中不可关闭</button>
          <button type="button" class="btn btn-primary btn-sm" disabled>提交中…</button>
        </template>

        <template v-else-if="phase === 'previewed'">
          <button type="button" class="btn btn-quiet btn-sm" @click="requestClose">关闭</button>
          <button type="button" class="btn btn-secondary btn-sm" @click="startFreshRepreview">
            <RefreshCw :size="13" /> 重新导入
          </button>
          <button
            type="button"
            class="btn btn-primary btn-sm"
            :disabled="isLocallyExpired"
            @click="openCommitConfirm"
          >
            提交导入
          </button>
        </template>

        <template v-else-if="phase === 'failed' && previewResult !== null">
          <button type="button" class="btn btn-quiet btn-sm" @click="requestClose">关闭</button>
          <button
            v-if="errorState?.recovery !== 'already_committed' && !isAuthOrPermissionBlocked"
            type="button"
            class="btn btn-secondary btn-sm"
            @click="startFreshRepreview"
          >
            重新导入
          </button>
          <button
            v-else-if="errorState?.recovery === 'already_committed'"
            type="button"
            class="btn btn-secondary btn-sm"
            @click="startFreshRepreview"
          >
            新建导入
          </button>
          <button
            v-if="canConfirmSameKey"
            type="button"
            class="btn btn-primary btn-sm"
            @click="retryCommitSameKey"
          >
            同键确认提交
          </button>
        </template>

        <template v-else-if="phase === 'mapping'">
          <button type="button" class="btn btn-quiet btn-sm" @click="requestClose">关闭</button>
        </template>

        <template v-else>
          <button type="button" class="btn btn-quiet btn-sm" @click="requestClose">关闭</button>
          <button v-if="!isAuthOrPermissionBlocked" type="button" class="btn btn-primary btn-sm" @click="() => submitPreview()">
            {{ phase === "failed" ? "重新预览" : "生成预览" }}
          </button>
        </template>
      </div>
    </template>
  </ElDialog>
</template>

<style scoped>
.import-dialog {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.phase-strip {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.notice-banner {
  padding: 10px 12px;
  border: 1px solid var(--color-info);
  border-radius: var(--radius-md);
  background: var(--color-info-bg);
  color: var(--color-info);
  font-size: 12px;
}

.error-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--color-danger);
  border-radius: var(--radius-md);
  background: var(--color-danger-bg);
  color: var(--color-danger);
  font-size: 12px;
}

.error-banner--stack {
  flex-direction: column;
  align-items: stretch;
  gap: 6px;
}

.error-banner__head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.error-detail-list {
  margin: 4px 0 0;
  padding-top: 6px;
  border-top: 1px solid var(--line);
  display: grid;
  gap: 4px;
}

.error-detail-item {
  display: flex;
  gap: 8px;
  font-size: 11.5px;
}

.error-detail-item dt {
  font-weight: 600;
}

.error-detail-item dd {
  margin: 0;
}

.mode-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.dropzone {
  border: 1.5px dashed var(--color-chip);
  border-radius: var(--radius-md);
  padding: 22px 16px;
  text-align: center;
  background: var(--color-pearl);
  cursor: pointer;
  color: var(--color-muted);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}

.dropzone.is-dragging {
  border-color: var(--color-primary);
  background: var(--color-info-bg);
}

@media (hover: hover) and (pointer: fine) {

.dropzone:hover {
  border-color: var(--color-primary);
  background: var(--color-info-bg);
}
}

.dropzone.has-file {
  border-style: solid;
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.dropzone__title {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-ink);
}

.inflight-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 12px;
  border: 1px solid var(--v4-accent-line);
  border-radius: var(--radius-md);
  background: var(--v4-accent-soft);
  color: var(--color-primary);
  font-size: 12px;
}

.commit-success {
  padding: 16px;
  border: 1px solid var(--color-success);
  border-radius: var(--radius-md);
  background: var(--color-success-bg);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.commit-success__head {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--color-success);
}

.commit-success__head h3 {
  font-size: 15px;
  font-weight: 600;
}

.commit-facts,
.confirm-facts {
  margin: 0;
  display: grid;
  gap: 6px;
}

.commit-facts div,
.confirm-facts div {
  display: grid;
  grid-template-columns: 110px 1fr;
  gap: 10px;
  font-size: 12.5px;
}

.commit-facts dt,
.confirm-facts dt {
  color: var(--color-muted);
}

.commit-facts dd,
.confirm-facts dd {
  margin: 0;
  color: var(--color-ink);
}

.confirm-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.confirm-full-danger {
  color: var(--color-danger);
  font-weight: 600;
}

.confirm-actions,
.dialog-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  flex-wrap: wrap;
}

.raw-pre {
  white-space: pre-wrap;
}
</style>
