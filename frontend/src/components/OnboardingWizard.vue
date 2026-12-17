<script setup lang="ts">
import { computed, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { ArrowRight, CheckCircle2, Copy, FileUp, RefreshCw, Sparkles, Terminal, UserCheck } from "lucide-vue-next";
import StatusTag from "./StatusTag.vue";
import { usePersonalUploadTask, type PersonalUploadPhase } from "../composables/usePersonalUploadTask";
import { patchProfile } from "../api/settings";
import type { SettingsProfilePatch } from "../api/types";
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

const STATE_KEY = computed(() => `campus.onboarding.state.${auth.workspaceId || "default"}`);
const DONE_KEY = computed(() => `campus.onboarding.done.${auth.workspaceId || "default"}`);

interface PersistedOnboardingState {
  step: 1 | 2 | 3;
  profileSaved: boolean;
  uploadedTitle: string;
}

function readPersistedState(): PersistedOnboardingState {
  if (typeof sessionStorage === "undefined") {
    return { step: 1, profileSaved: false, uploadedTitle: "" };
  }
  try {
    const raw = sessionStorage.getItem(STATE_KEY.value);
    if (!raw) return { step: 1, profileSaved: false, uploadedTitle: "" };
    const parsed = JSON.parse(raw) as Partial<PersistedOnboardingState>;
    const validStep: 1 | 2 | 3 = parsed.step === 2 || parsed.step === 3 ? parsed.step : 1;
    return {
      step: validStep,
      profileSaved: Boolean(parsed.profileSaved),
      uploadedTitle: typeof parsed.uploadedTitle === "string" ? parsed.uploadedTitle : "",
    };
  } catch {
    return { step: 1, profileSaved: false, uploadedTitle: "" };
  }
}

function persistWizardState(next?: Partial<PersistedOnboardingState>) {
  if (typeof sessionStorage === "undefined") return;
  try {
    const payload: PersistedOnboardingState = {
      step: next?.step ?? step.value,
      profileSaved: next?.profileSaved ?? profileSaved.value,
      uploadedTitle: next?.uploadedTitle ?? uploadedTitle.value,
    };
    sessionStorage.setItem(STATE_KEY.value, JSON.stringify(payload));
  } catch {
    /* ignore storage quota errors */
  }
}

function clearWizardState() {
  if (typeof sessionStorage === "undefined") return;
  try {
    sessionStorage.removeItem(STATE_KEY.value);
  } catch {
    /* ignore */
  }
}

const initial = readPersistedState();
const step = ref<1 | 2 | 3>(initial.step);
const displayName = ref(auth.profile?.display_name ?? auth.user?.display_name ?? "同学");
const department = ref(auth.profile?.department ?? auth.user?.department ?? "");
const grade = ref(auth.profile?.grade ?? auth.user?.grade ?? "");
const savingProfile = ref(false);
const profileSaved = ref(initial.profileSaved);

const fileInput = ref<HTMLInputElement | null>(null);
const pickedFile = ref<File | null>(null);
const docTitle = ref("");
const uploadedTitle = ref(initial.uploadedTitle);
const showDemoGuide = ref(false);
const errorMsg = ref("");

const uploadTracker = usePersonalUploadTask({
  onSucceeded: ({ documentTitle }) => {
    uploadedTitle.value = documentTitle;
    ElMessage.success("资料已上传并解析完成");
    if (step.value === 2) {
      step.value = 3;
      persistWizardState({ step: 3, uploadedTitle: documentTitle });
    } else {
      persistWizardState({ uploadedTitle: documentTitle });
    }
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

const GRADE_PRESETS = ["2022级", "2023级", "2024级", "2025级"];
const DEMO_CMD = "python -m app.cli serve --demo";

function setStep(next: 1 | 2 | 3) {
  step.value = next;
  persistWizardState({ step: next });
}

function markDone() {
  uploadTracker.cancel("reset");
  clearWizardState();
  if (typeof localStorage !== "undefined") {
    localStorage.setItem(DONE_KEY.value, "1");
  }
}

function skipAll() {
  markDone();
  emit("skip");
  if (!props.embedded) {
    void router.push("/today");
  }
}

async function saveProfileStep() {
  errorMsg.value = "";
  const cleanName = displayName.value.trim() || auth.user?.display_name || "同学";
  if (!online.value) {
    setStep(2);
    return;
  }
  savingProfile.value = true;
  try {
    const patch: SettingsProfilePatch = {
      display_name: cleanName,
      department: department.value.trim(),
      grade: grade.value.trim(),
      major: auth.profile?.major ?? auth.user?.major ?? "",
      graduation_year: auth.profile?.graduation_year ?? auth.user?.graduation_year ?? null,
    };
    const updated = await patchProfile(patch);
    // 先将向导进度写入 sessionStorage，再调用 applyProfileUpdate：
    // 院系或年级变更会递增 profileGen 并触发 App.vue keyed RouterView 重挂载，
    // 重建后的向导将直接恢复至第 2 步，同时保持“切年级必重挂载”契约不变。
    profileSaved.value = true;
    step.value = 2;
    persistWizardState({ step: 2, profileSaved: true });
    auth.applyProfileUpdate(updated);
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : "保存画像失败，可直接跳过继续";
  } finally {
    savingProfile.value = false;
  }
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
  if (phase === "queued" || phase === "running") {
    uploadedTitle.value = uploadTracker.state.documentTitle || fallbackTitle;
    persistWizardState({ uploadedTitle: uploadedTitle.value });
  } else if (phase === "failed") {
    errorMsg.value = uploadTracker.state.error || "解析失败，请检查文件格式（PDF/DOCX/MD/TXT）";
  }
}

async function copyDemoCommand() {
  try {
    await navigator.clipboard?.writeText(DEMO_CMD);
    ElMessage.success("已复制示例库启动命令");
  } catch {
    ElMessage.info(`请在终端执行：${DEMO_CMD}`);
  }
}

function goAsk(prompt?: string) {
  markDone();
  emit("done");
  void router.push(prompt ? { path: "/assistant", query: { q: prompt } } : "/assistant");
}

function finishToToday() {
  markDone();
  emit("done");
  if (!props.embedded) {
    void router.push("/today");
  }
}
</script>

<template>
  <section class="ob-card" data-testid="onboarding-wizard">
    <header class="ob-head">
      <div>
        <span class="ob-eyebrow">首启引导 · 本地优先知识工作台</span>
        <h2 class="ob-title">三步准备好你的个人校园知识库</h2>
        <p class="ob-sub">
          默认空库启动，不写入虚假数据。所有步骤均可随时跳过，之后可在右侧头像或设置中随时修改。
        </p>
      </div>
      <button
        type="button"
        class="btn btn-quiet btn-sm"
        data-testid="onboarding-skip-btn"
        @click="skipAll"
      >
        跳过引导
      </button>
    </header>

    <!-- 步骤条 -->
    <ol class="ob-steps" aria-label="引导步骤">
      <li :class="{ 'is-active': step === 1, 'is-done': step > 1 }">
        <button type="button" @click="setStep(1)">
          <span class="ob-steps__num">1</span>
          <span>填院系与年级</span>
        </button>
      </li>
      <li :class="{ 'is-active': step === 2, 'is-done': step > 2 }">
        <button type="button" @click="setStep(2)">
          <span class="ob-steps__num">2</span>
          <span>上传资料或载入示例</span>
        </button>
      </li>
      <li :class="{ 'is-active': step === 3 }">
        <button type="button" @click="setStep(3)">
          <span class="ob-steps__num">3</span>
          <span>去提问</span>
        </button>
      </li>
    </ol>

    <p v-if="errorMsg" class="ob-error" role="alert">{{ errorMsg }}</p>

    <!-- Step 1: 院系与年级 -->
    <div v-if="step === 1" class="ob-panel" data-testid="onboarding-step-1">
      <div class="ob-panel__title">
        <UserCheck :size="16" />
        <strong>配置院系与年级</strong>
        <span class="caption">用于按年级精准匹配校规版本（学校：{{ auth.school }}）</span>
      </div>
      <div class="ob-grid-3">
        <label class="field">
          <span>显示名称</span>
          <input v-model="displayName" class="input" maxlength="64" placeholder="例如 同学" data-testid="ob-display-name" />
        </label>
        <label class="field">
          <span>院系</span>
          <input v-model="department" class="input" maxlength="64" placeholder="例如 人工智能学院" data-testid="ob-department" />
        </label>
        <label class="field">
          <span>年级</span>
          <input v-model="grade" class="input" maxlength="16" placeholder="例如 2023级" data-testid="ob-grade" />
        </label>
      </div>
      <div class="ob-chips">
        <button
          v-for="g in GRADE_PRESETS"
          :key="g"
          type="button"
          class="ob-chip"
          :class="{ 'is-on': grade === g }"
          @click="grade = g"
        >
          {{ g }}
        </button>
      </div>
      <div class="ob-actions">
        <button
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="savingProfile"
          data-testid="ob-save-profile-btn"
          @click="saveProfileStep"
        >
          {{ savingProfile ? "保存中…" : "保存并下一步" }} <ArrowRight :size="13" />
        </button>
        <button type="button" class="btn btn-quiet btn-sm" @click="setStep(2)">暂不填写，下一步</button>
      </div>
    </div>

    <!-- Step 2: 上传资料或载入示例 -->
    <div v-else-if="step === 2" class="ob-panel" data-testid="onboarding-step-2">
      <div class="ob-split">
        <div class="ob-box">
          <div class="ob-panel__title">
            <FileUp :size="16" />
            <strong>上传第一份资料</strong>
          </div>
          <p class="caption">支持文本 PDF、DOCX、Markdown、TXT（≤ 25 MB），仅存于当前本机工作区。</p>
          <input ref="fileInput" type="file" accept=".pdf,.docx,.md,.txt" hidden @change="onPickFile" />
          <div class="ob-upload-row">
            <button type="button" class="btn btn-secondary btn-sm" @click="fileInput?.click()">
              {{ pickedFile ? pickedFile.name : "选择文件" }}
            </button>
            <input v-model="docTitle" class="input" placeholder="资料标题（可选）" />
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
              你现在就可以点击下方「下一步」继续引导，稍后可到「知识库 → 我的资料」查看解析进度。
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
          <p v-else-if="uploadedTitle" class="ob-ok">
            <CheckCircle2 :size="13" /> 已上传《{{ uploadedTitle }}》
          </p>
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

        <div class="ob-box ob-box--demo">
          <div class="ob-panel__title">
            <Terminal :size="16" />
            <strong>载入示例工作区</strong>
          </div>
          <template v-if="auth.isDemo">
            <p class="caption">当前已运行在独立示例库，已预置合成校规（2023/2024 级差异）、待审文档与课程示例。</p>
            <button type="button" class="btn btn-secondary btn-sm" @click="setStep(3)">
              直接去体验提问 <ArrowRight :size="13" />
            </button>
          </template>
          <template v-else>
            <p class="caption">
              为保证个人库与示例库物理隔离、零串写，示例库由启动器或后端独立 CLI 目录启动（需后端/启动器提供示例库入口），不污染当前个人库。
            </p>
            <button
              type="button"
              class="btn btn-secondary btn-sm"
              data-testid="ob-load-demo-btn"
              @click="showDemoGuide = !showDemoGuide"
            >
              {{ showDemoGuide ? "收起示例启动说明" : "载入示例（查看启动说明）" }}
            </button>
            <div v-if="showDemoGuide" class="ob-cmd" data-testid="ob-demo-guide">
              <code>{{ DEMO_CMD }}</code>
              <button type="button" class="btn btn-quiet btn-sm" @click="copyDemoCommand">
                <Copy :size="12" /> 复制
              </button>
            </div>
          </template>
        </div>
      </div>

      <div class="ob-actions">
        <button type="button" class="btn btn-quiet btn-sm" @click="setStep(1)">上一步</button>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          data-testid="ob-step2-next-btn"
          @click="setStep(3)"
        >
          下一步：去提问 <ArrowRight :size="13" />
        </button>
      </div>
    </div>

    <!-- Step 3: 去提问 / 完成进入今日 -->
    <div v-else class="ob-panel" data-testid="onboarding-step-3">
      <div class="ob-panel__title">
        <Sparkles :size="16" />
        <strong>准备好向助手提问了</strong>
        <span class="caption">所有回答均按当前年级检索并附原文引用，缺证据时主动拒答</span>
      </div>

      <div class="ob-prompts">
        <button
          type="button"
          class="ob-prompt-btn"
          @click="goAsk('每学期原则上最多修多少学分？')"
        >
          <span>试问：每学期原则上最多修多少学分？</span>
          <ArrowRight :size="13" />
        </button>
        <button
          type="button"
          class="ob-prompt-btn"
          @click="goAsk('本学期有哪些需要核对的毕业学分条件？')"
        >
          <span>试问：本学期有哪些需要核对的毕业学分条件？</span>
          <ArrowRight :size="13" />
        </button>
      </div>

      <div class="ob-actions">
        <button type="button" class="btn btn-quiet btn-sm" @click="setStep(2)">上一步</button>
        <button type="button" class="btn btn-secondary btn-sm" @click="goAsk()">
          前往助手
        </button>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          data-testid="onboarding-finish-btn"
          @click="finishToToday"
        >
          完成并进入今日
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.ob-card {
  border-radius: var(--r-lg);
  padding: 20px 22px;
  background: var(--card);
  border: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.ob-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
}

.ob-eyebrow {
  display: inline-block;
  font-size: 11px;
  font-weight: 650;
  color: var(--accent-deep);
  margin-bottom: 4px;
}

.ob-title {
  font-size: 18px;
  font-weight: 700;
  color: var(--ink);
}

.ob-sub {
  margin-top: 4px;
  font-size: 12.5px;
  color: var(--ink-3);
}

.ob-steps {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  list-style: none;
  margin: 0;
  padding: 0;
}

.ob-steps li button {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 32px;
  padding: 0 12px 0 8px;
  border-radius: var(--r-pill);
  background: var(--well);
  border: 1px solid var(--line-2);
  color: var(--ink-2);
  font-size: 12.5px;
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.ob-steps li button:hover {
  color: var(--ink);
}
}

/* 78：当前步立即标出（实底反相），不做补间 */
.ob-steps li.is-active button {
  background: var(--btn);
  border-color: var(--btn);
  color: var(--btn-ink);
  font-weight: 600;
}

.ob-steps li.is-done button {
  border-color: color-mix(in srgb, var(--good) 40%, var(--line));
  color: var(--good);
}

.ob-steps__num {
  width: 18px;
  height: 18px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  font-size: 11px;
  font-weight: 700;
  background: color-mix(in srgb, var(--ink) 10%, transparent);
}

.ob-steps li.is-active .ob-steps__num {
  background: color-mix(in srgb, var(--btn-ink) 16%, transparent);
}

.ob-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ob-panel__title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 14px;
  color: var(--ink);
}

.ob-grid-3 {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.ob-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.ob-chip {
  height: 26px;
  padding: 0 11px;
  border-radius: var(--r-pill);
  border: 0;
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--line-2);
  color: var(--ink-2);
  font-size: 12px;
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);}

@media (hover: hover) and (pointer: fine) {

.ob-chip:hover {
  color: var(--ink);
}
}

.ob-chip.is-on {
  background: var(--btn);
  border-color: var(--btn);
  color: var(--btn-ink);
  font-weight: 600;
}

.ob-split {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.ob-box {
  padding: 14px;
  border-radius: var(--r-md);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  display: flex;
  flex-direction: column;
  gap: 10px;
  align-items: flex-start;
}

.ob-upload-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}

.ob-upload-row .input {
  flex: 1;
  min-width: 140px;
}

.ob-cmd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 8px 10px;
  border-radius: var(--r-sm);
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--line-2);
  font-family: var(--font-mono);
  font-size: 12px;
}

.ob-prompts {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ob-prompt-btn {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 14px;
  border-radius: var(--r-md);
  border: 0;
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--line-2);
  color: var(--ink);
  font-size: 13px;
  text-align: left;
  transition: background-color var(--dur-fast) var(--ease);}

@media (hover: hover) and (pointer: fine) {

.ob-prompt-btn:hover {
  background: var(--bg2);
}
}

.ob-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.ob-error {
  padding: 8px 12px;
  border-radius: var(--r-sm);
  background: color-mix(in srgb, var(--bad) 14%, transparent);
  color: var(--bad);
  font-size: 12.5px;
}

.ob-ok {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--good);
}

.ob-upload-status {
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  padding: 10px 12px;
  border-radius: var(--r-sm);
  background: var(--card-solid);
  border: 1px solid var(--line-2);
  font-size: 12.5px;
  color: var(--ink);
}

.ob-upload-status__row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

@media (max-width: 820px) {
  .ob-grid-3,
  .ob-split {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
