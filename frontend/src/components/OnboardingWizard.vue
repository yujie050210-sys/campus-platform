<script setup lang="ts">
import { computed, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { ArrowRight, CheckCircle2, FileUp, RefreshCw } from "lucide-vue-next";
import StatusTag from "./StatusTag.vue";
import { usePersonalUploadTask, type PersonalUploadPhase } from "../composables/usePersonalUploadTask";
import { isOnlineRef } from "../offline/network";
import { useAuth } from "../stores/auth";

const props = defineProps<{
  embedded?: boolean;
}>();

const emit = defineEmits<{
  (e: "done"): void;
  (e: "skip"): void;
}>();

const auth = useAuth();
const router = useRouter();
const online = computed(() => isOnlineRef.value);

const workspace = auth.workspaceId || "default";
const finishedUpload = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);
const pickedFile = ref<File | null>(null);
const docTitle = ref("");
const uploadedTitle = ref("");
const errorMsg = ref("");

const uploadTracker = usePersonalUploadTask({
  onSucceeded: ({ documentTitle }) => {
    uploadedTitle.value = documentTitle;
    ElMessage.success("资料已上传并解析完成");
    finishedUpload.value = true;
  },
});

const uploading = computed(() => uploadTracker.state.phase === "uploading");

function uploadPhaseStatus(phase: PersonalUploadPhase): string {
  const map: Record<PersonalUploadPhase, string> = {
    idle: "",
    uploading: "processing",
    queued: "queued",
    running: "processing",
    succeeded: "succeeded",
    failed: "failed",
    canceled: "canceled",
    unconfirmed: "pending",
  };
  return map[phase];
}

function uploadPhaseLabel(phase: PersonalUploadPhase): string {
  const map: Record<PersonalUploadPhase, string> = {
    idle: "",
    uploading: "上传中",
    queued: "排队中",
    running: "解析中",
    succeeded: "解析完成",
    failed: "解析失败",
    canceled: "已取消",
    unconfirmed: "状态待确认",
  };
  return map[phase];
}

function finish(skip = false) {
  uploadTracker.cancel("reset");
  try {
    sessionStorage.removeItem("campus.onboarding.state." + workspace);
    localStorage.setItem("campus.onboarding.done." + workspace, "1");
  } catch { /* 允许在浏览器禁用存储时继续使用 */ }
  if (skip) emit("skip");
  else emit("done");
  if (!props.embedded) void router.push("/today");
}

function onPickFile(event: Event) {
  const input = event.target as HTMLInputElement;
  const f = input.files?.[0] ?? null;
  pickedFile.value = f;
  if (f && !docTitle.value) {
    docTitle.value = f.name.replace(/\.[^.]+$/, "");
  }
}

async function uploadFirstDoc() {
  if (!pickedFile.value) {
    ElMessage.warning("请先选择要上传的资料文件");
    return;
  }
  if (!online.value) {
    ElMessage.warning("离线模式下暂不可上传文件，请联网后重试");
    return;
  }
  errorMsg.value = "";
  const fallbackTitle = docTitle.value.trim() || pickedFile.value.name;
  const form = new FormData();
  form.append("file", pickedFile.value);
  form.append("title", fallbackTitle);
  form.append("category", "课程资料");
  const phase = await uploadTracker.submitUpload(form, fallbackTitle);

  // 文件已被服务端接收（含 200/202 排队、解析、成功、派发失败或待确认），清空选择避免重复上传
  if (phase !== "idle" && !(phase === "failed" && uploadTracker.state.taskId == null)) {
    pickedFile.value = null;
    docTitle.value = "";
    if (fileInput.value) fileInput.value.value = "";
  }
  if (phase === "failed") {
    errorMsg.value = uploadTracker.state.error || "解析失败，请检查文件格式（PDF/DOCX/MD/TXT）";
  }
}

</script>

<template>
  <section class="guide" :class="{ embedded }" data-testid="onboarding-wizard">
    <header class="guide-head">
      <p>可以先浏览校园，之后再从设置导入课程与资料。</p>
      <RouterLink v-if="embedded" to="/onboarding" class="text-link">使用指南</RouterLink>
      <button type="button" class="btn btn-quiet btn-sm" data-testid="onboarding-skip-btn" @click="finish(true)">跳过引导</button>
    </header>
    <template v-if="!embedded">
      <div class="guide-actions">
        <RouterLink class="btn btn-primary" to="/campus">浏览校园</RouterLink>
        <RouterLink class="btn btn-secondary" to="/timetable?import=schedule">导入课表</RouterLink>
        <RouterLink class="btn btn-secondary" to="/settings/term">设置开学周一</RouterLink>
      </div>
      <p class="caption">校园地图和地点随应用提供。课程、成绩、笔记和学习记录由你自行添加，仅保存在当前工作区。</p>
      <p v-if="errorMsg" class="ob-error" role="alert">{{ errorMsg }}</p>
      <div v-if="!finishedUpload" class="guide-upload" data-testid="onboarding-step-2">
        <div class="ob-panel__title">
          <FileUp :size="16" />
          <strong>添加学习资料</strong>
        </div>
        <p class="caption">支持文本 PDF、DOCX、Markdown、TXT（≤ 25 MB），仅存于当前本机工作区。</p>
        <input ref="fileInput" type="file" accept=".pdf,.docx,.md,.txt" hidden @change="onPickFile" />
        <div class="ob-upload-row">
          <button type="button" class="btn btn-secondary btn-sm" @click="fileInput?.click()">
            {{ pickedFile ? pickedFile.name : "选择文件" }}
          </button>
          <input v-model="docTitle" class="input" aria-label="资料标题（可选）" placeholder="资料标题（可选）" />
        </div>
        <div
          v-if="uploadTracker.state.phase !== 'idle'"
          class="ob-upload-status"
          role="status"
          aria-live="polite"
          data-testid="ob-upload-status"
        >
          <div class="ob-upload-status__row">
            <StatusTag
              :status="uploadPhaseStatus(uploadTracker.state.phase)"
              :label="uploadPhaseLabel(uploadTracker.state.phase)"
            />
            <span>{{ uploadTracker.state.message }}</span>
          </div>
          <p
            v-if="uploadTracker.state.phase === 'queued' || uploadTracker.state.phase === 'running'"
            class="caption"
          >
            无需在此等待，稍后可到「知识库 → 我的资料」查看解析进度。
          </p>
          <button
            v-if="
              uploadTracker.state.phase === 'unconfirmed' ||
              uploadTracker.state.phase === 'queued' ||
              uploadTracker.state.phase === 'running'
            "
            type="button"
            class="btn btn-secondary btn-xs"
            :disabled="uploadTracker.state.refreshing"
            data-testid="ob-upload-refresh-btn"
            @click="uploadTracker.manualRefresh()"
          >
            <RefreshCw :size="11" /> {{ uploadTracker.state.refreshing ? "查询中…" : "手动刷新状态" }}
          </button>
        </div>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="uploading || !pickedFile || !online"
          data-testid="ob-upload-btn"
          @click="uploadFirstDoc"
        >
          {{ uploading ? "上传中…" : "上传并解析" }}
        </button>
      </div>
      <p v-else data-testid="onboarding-step-3" role="status">
        <CheckCircle2 :size="16" /> 已解析《{{ uploadedTitle }}》，可前往知识库阅读。
      </p>
      <div class="guide-actions">
        <RouterLink class="btn btn-secondary" to="/library">查看资料</RouterLink>
        <RouterLink class="btn btn-secondary" to="/assistant">打开助手</RouterLink>
        <button type="button" class="btn btn-quiet" data-testid="onboarding-finish-btn" @click="finish()">
          返回今日 <ArrowRight :size="14" />
        </button>
      </div>
    </template>
  </section>
</template>

<style scoped>
.guide {
  display: grid;
  gap: 18px;
  padding: 22px;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 18px;
  font-size: 14px;
  overflow-wrap: anywhere;
}
.guide.embedded { background: transparent; padding: 8px 14px; font-size: 13px; }
.guide-head, .guide-actions, .ob-upload-row, .ob-panel__title, .ob-upload-status__row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.guide-head p { flex: 1 1 180px; margin: 0; }
.guide-upload {
  display: grid;
  gap: 10px;
  justify-items: start;
  border-block: 1px solid var(--line);
  padding-block: 18px;
  min-width: 0;
}
.ob-upload-row { min-width: 0; width: 100%; }
.ob-upload-row button { max-width: 100%; white-space: normal; }
.ob-upload-row input { flex: 1 1 180px; min-width: 0; }
.ob-error { color: var(--bad); }
</style>
