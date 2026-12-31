<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { ArrowUp, Award, CalendarDays, Copy, CreditCard, FileText, MapPin, Plus, Printer, Receipt, ThumbsDown, ThumbsUp, Trash2, Wrench } from "lucide-vue-next";
import SourceDrawer from "../components/SourceDrawer.vue";
import AgentPreview from "../components/AgentPreview.vue";
import SlidingSegmented from "../components/SlidingSegmented.vue";
import { api, ApiError, formatDateTime, newIdempotencyKey, newRequestId } from "../api/client";
import { createProjectConversation, sendTurn, withProjectQuery, type TurnSourceInput } from "../api/projects";
import { firstQueryValue, normalizeCitationId } from "../api/citations";
import ContextPicker from "../components/ContextPicker.vue";
import { FOLIO_PANEL_KEY } from "../components/panel";
import { useProjects } from "../stores/projects";
import { listenFocusAssistant } from "../api/desktop";
import {
  cancelDesktopLocalGatewayStream,
  isTauriRuntime,
  LOCAL_GATEWAY_PRESETS,
  LocalGatewayError,
  resolveDesktopGatewayTarget,
  streamLocalGatewayChat,
} from "../api/localGateway";
import { isProjectConversation, isSessionCitation } from "../api/types";
import type {
  AgentAction,
  AgentClarify,
  AgentClarifyCandidate,
  Citation,
  CommitLocalAnswerResponse,
  Conversation,
  LlmLocalPreset,
  LlmSettings,
  Message,
  OfflineSearchHit,
  PrepareRetrievalResponse,
} from "../api/types";
import { contextKey } from "../stores/projects";
import { searchOfflineBm25 } from "../offline/bm25";
import { getActiveLocalDb } from "../offline/db";
import { attachNetworkListeners, isBrowserOnline, isNetworkError, isOnlineRef } from "../offline/network";
import { createTaskLocal } from "../offline/repository";
import { triggerPushDebounced } from "../offline/syncEngine";
import { getActivePinia } from "pinia";
import { usePreferences } from "../stores/preferences";
import { useAuth } from "../stores/auth";
import { renderBlocks } from "../utils/render";
import { extractDeadlineClues, type ExtractedDeadlineClue } from "../utils/timeline";

type Scope = "campus" | "personal" | "study";
const SPLIT_RECONCILE_BACKOFF_MS = [2000, 4000, 8000] as const;
const MAX_LOCAL_ANSWER_CHARS = 4000;
const offline = computed(() => !isOnlineRef.value);
const isDesktop = computed(() => isTauriRuntime());

const auth = computed(() => (getActivePinia() ? useAuth() : null));
const route = useRoute();
const router = useRouter();
/** 壳层按需面板（存在时引用在右侧「来源」页签打开；独立挂载时退回页内抽屉）。 */
const panel = inject(FOLIO_PANEL_KEY, null);
const projects = getActivePinia() ? useProjects() : null;
const projectId = computed(() => {
  const raw = route.params.projectId;
  const id = Number(Array.isArray(raw) ? raw[0] : raw);
  return Number.isInteger(id) && id > 0 ? id : null;
});
const isProjectMode = computed(() => projectId.value !== null);
const pickerProjectId = computed(() => projectId.value ?? 0);
const pickerRef = ref<InstanceType<typeof ContextPicker> | null>(null);
/** 项目模式下的提示（非错误）：按轮发送尚未接入时说明草稿去向。 */
const notice = ref("");
/** 项目切换 / 卸载即失效：晚到的列表与消息响应一律丢弃，不回填。 */
let viewToken = 0;

function homeRoute(): string {
  return projectId.value !== null ? `/p/${projectId.value}` : "/assistant";
}

function convRoute(id: number): string {
  return projectId.value !== null ? `/p/${projectId.value}/c/${id}` : `/assistant/${id}`;
}

/** 项目模式下的会话级请求统一带 project_id（同所有者跨项目一律 404）。 */
function convPath(id: number, suffix = ""): string {
  return withProjectQuery(`/conversations/${id}${suffix}`, projectId.value);
}

const activeModelBadge = computed(() => {
  const mode =
    llmSettings.value?.mode ||
    auth.value?.generationModel.provider ||
    auth.value?.provider ||
    "mock";
  const modelName =
    llmSettings.value?.model_name ||
    auth.value?.generationModel.model ||
    "mock-extractive-v1";
  if (mode === "mock") {
    return { label: `模拟模型 · ${modelName}`, isMock: true };
  }
  if (mode === "local_gateway") {
    return { label: `本机模型 · ${modelName}`, isMock: false };
  }
  return { label: `实际模型 · ${modelName}`, isMock: false };
});

const scope = ref<Scope>(getActivePinia() && usePreferences().prefs.default_rag_scope === "personal" ? "personal" : "campus");
const conversations = ref<Conversation[]>([]);
const messages = ref<Message[]>([]);
const currentId = ref<number | null>(null);
const loading = ref(false);
const sending = ref(false);
const cancelling = ref(false);
const pendingRequestId = ref<string | null>(null);
const pendingConversationId = ref<number | null>(null);
let sendToken = 0;
let nextOptimisticId = -1;
const error = ref("");
const draft = ref("");
const composing = ref(false);
const listError = ref("");
/** 引用编号保持字符串：文档引用是正整数，会话引用是 `s-{turn_id}-{citation_no}`。 */
const sourceCitation = ref<string | null>(null);
const composerInputRef = ref<HTMLTextAreaElement | null>(null);

// M4-A：桌面本机网关配置、流式草稿、Prepare Replay 对账状态机与纯内存离线临时回答
const llmSettings = ref<LlmSettings | null>(null);
const streamingDraft = ref("");
const activeGatewayRequestId = ref<string | null>(null);
const reconcilingState = ref<"idle" | "reconciling" | "unknown_pending">("idle");
const reconcileContext = ref<{
  convId: number;
  content: string;
  clientRequestId: string;
  optimisticId: number;
} | null>(null);

interface OfflineMemoryAnswer {
  id: number;
  question: string;
  content: string;
  hits: OfflineSearchHit[];
  createdAt: string;
  streaming: boolean;
}
const offlineMemoryAnswers = ref<OfflineMemoryAnswer[]>([]);
let nextOfflineAnswerId = -1;
let activeGatewayAbort: AbortController | null = null;
let reconcileTimer: ReturnType<typeof setTimeout> | null = null;
let unmounted = false;
let unlistenFocusAssistant: (() => void) | null = null;

const isDesktopLocalGatewayMode = computed(
  () => isDesktop.value && llmSettings.value?.mode === "local_gateway",
);

const resolvedLocalPreset = computed<LlmLocalPreset>(() => {
  const p = llmSettings.value?.provider_preset;
  if (p && p in LOCAL_GATEWAY_PRESETS) return p as LlmLocalPreset;
  return "magpie";
});

const resolvedLocalModel = computed(() => (llmSettings.value?.model_name || "").trim());

function clearReconcileTimer() {
  if (reconcileTimer !== null) {
    clearTimeout(reconcileTimer);
    reconcileTimer = null;
  }
}

function abortActiveGatewayStream() {
  if (activeGatewayAbort) {
    try {
      activeGatewayAbort.abort();
    } catch {
      /* ignore */
    }
    activeGatewayAbort = null;
  }
  const reqId = activeGatewayRequestId.value;
  activeGatewayRequestId.value = null;
  if (reqId) {
    void cancelDesktopLocalGatewayStream(reqId);
  }
}

async function loadDesktopLlmSettings() {
  if (!isDesktop.value || offline.value) return;
  try {
    const res = await api<LlmSettings>("/settings/llm");
    if (!unmounted && res && typeof res === "object") {
      llmSettings.value = res;
    }
  } catch {
    /* 保持默认值，不阻塞会话加载 */
  }
}

function sleepWithAbort(ms: number, signal?: AbortSignal): Promise<boolean> {
  if (signal?.aborted || unmounted) return Promise.resolve(false);
  return new Promise<boolean>((resolve) => {
    const onAbort = () => {
      clearReconcileTimer();
      resolve(false);
    };
    signal?.addEventListener("abort", onAbort, { once: true });
    reconcileTimer = setTimeout(() => {
      reconcileTimer = null;
      signal?.removeEventListener("abort", onAbort);
      resolve(!unmounted && !signal?.aborted);
    }, ms);
  });
}

type AgentRunView = {
  /** 创建该 run 时已验证的项目归属；未绑定项目的旧 run 为 null。 */
  projectId: number | null;
  /** 原始需求：澄清后选候选时用它 + 候选标题重新发起一次 run。 */
  message: string;
  reply: string;
  tools: string[];
  rounds: number;
  action: AgentAction | null;
  clarify: AgentClarify | null;
};

const agentRuns = ref<AgentRunView[]>([]);
const feedbackOpen = ref<number | null>(null);
const feedbackType = ref("incorrect");
const feedbackComment = ref("");
const pendingDdlClue = ref<ExtractedDeadlineClue | null>(null);
const ddlConfirming = ref(false);
const confirmedDdlKeys = ref<Set<string>>(new Set());

// P1 纠错复问对照：仅留本页面内存，切会话 / 换画像 / 切库 / 卸载立即失效丢弃。
interface ReaskContext {
  compareToken: number;
  workspaceId: string;
  workspaceGeneration: number;
  profileGen: number;
  conversationId: number;
  originalAssistantId: number;
  originalQuestion: string;
  newRequestId: string;
}

interface CompareViewState {
  context: ReaskContext;
  phase: "sending" | "refreshing" | "ready" | "refresh_failed" | "reconcile_needed";
  oldMessage: Message | null;
  newMessage: Message | null;
  error: string;
}

const compareState = ref<CompareViewState | null>(null);
const reaskBusy = ref(false);
let compareToken = 0;

const CITATION_REASON_LABELS: Record<string, string> = {
  source_withdrawn: "已撤回",
  withdrawn: "已撤回",
  source_deleted: "已删除",
  deleted: "已删除",
  source_expired: "已过期",
  expired: "已过期",
  source_not_effective: "未生效",
  not_effective: "未生效",
  source_not_applicable: "不符合所选适用条件",
  not_applicable: "不符合所选适用条件",
  source_school_unavailable: "校园知识库不可用",
  school_unavailable: "校园知识库不可用",
  source_unlinked: "来源未关联",
  unlinked: "来源未关联",
};

function currentWorkspaceStamp() {
  return {
    workspaceId: auth.value?.workspaceId ?? "",
    workspaceGeneration: auth.value?.generation ?? 0,
    profileGen: auth.value?.profileGen ?? 0,
  };
}

function resetCompareState() {
  compareToken += 1;
  compareState.value = null;
  reaskBusy.value = false;
}

function isCompareContextStillValid(ctx: ReaskContext): boolean {
  if (unmounted) return false;
  if (ctx.compareToken !== compareToken) return false;
  if (currentId.value !== ctx.conversationId) return false;
  if (scope.value !== "campus") return false;
  const stamp = currentWorkspaceStamp();
  return (
    stamp.workspaceId === ctx.workspaceId &&
    stamp.workspaceGeneration === ctx.workspaceGeneration &&
    stamp.profileGen === ctx.profileGen
  );
}

function isCitationInvalid(citation: Citation): boolean {
  if (isSessionCitation(citation)) return citation.accessible === false;
  if (citation.accessible === false || citation.usable === false) return true;
  if (citation.source_ref && citation.source_ref.usable === false) return true;
  if (citation.state && citation.state !== "available") return true;
  if (citation.reason) return true;
  return false;
}

function citationInvalidSummary(citation: Citation): string {
  if (isSessionCitation(citation)) return "会话资料已不可用";
  const rawReason = citation.reason || citation.source_ref?.block_reason || "";
  const rawState = citation.state && citation.state !== "available" ? citation.state : "";
  const label =
    (rawReason && CITATION_REASON_LABELS[rawReason]) ||
    (rawState && CITATION_REASON_LABELS[rawState]) ||
    "依据已失效";
  const detail = rawReason || rawState;
  return detail ? `${label}（${detail}）` : label;
}

function isMessageMasked(message: Message): boolean {
  // F02-03 §4.3：逐轮回答整体掩码时正文与引用均为空，只展示掩码提示。
  if (message.masked === true) return true;
  if ((message.content || "").trim() !== "") return false;
  if (message.citations.some(isCitationInvalid)) return true;
  if (message.answer_status === "answered") return true;
  return false;
}

function answerStatusLabel(status: Message["answer_status"]): string {
  if (status === "answered") return "已回答";
  if (status === "clarify") return "需要补充条件";
  if (status === "refused") return "未找到依据";
  if (status === "cancelled") return "已取消";
  if (status === "error") return "回答未完成";
  return "未知状态";
}

function findOriginalQuestion(assistantMsg: Message): string | null {
  if (assistantMsg.role !== "assistant" || assistantMsg.id <= 0) return null;
  const reqId = (assistantMsg.request_id || "").trim();
  if (!reqId) return null;
  const msgIdx = messages.value.findIndex((m) => m.id === assistantMsg.id);
  const candidates = messages.value.filter((m, idx) => {
    if (m.role !== "user") return false;
    if (msgIdx >= 0 && idx >= msgIdx) return false;
    if (m.id > 0 && m.id >= assistantMsg.id) return false;
    return (m.request_id || "").trim() === reqId;
  });
  if (!candidates.length) return null;
  const unique = new Set(candidates.map((m) => m.content.trim()).filter(Boolean));
  if (unique.size !== 1) return null;
  return Array.from(unique)[0];
}

function canShowReaskCompare(message: Message): boolean {
  if (scope.value !== "campus" || currentId.value === null) return false;
  if (currentConversation.value && currentConversation.value.scope !== "campus") return false;
  return findOriginalQuestion(message) !== null;
}

function canReaskCompare(message: Message): boolean {
  if (!canShowReaskCompare(message)) return false;
  if (offline.value) return false;
  if (sending.value || loading.value || cancelling.value || reaskBusy.value) return false;
  if (reconcilingState.value !== "idle" || reconcileContext.value !== null) return false;
  if (draft.value.trim().length > 0) return false;
  if (
    compareState.value &&
    (compareState.value.phase === "sending" ||
      compareState.value.phase === "refreshing" ||
      compareState.value.phase === "reconcile_needed")
  ) {
    return false;
  }
  return true;
}

function generateFreshReaskRequestId(oldRequestId?: string | null): string {
  const used = new Set<string>();
  if (oldRequestId) used.add(oldRequestId);
  for (const m of messages.value) {
    if (m.request_id) used.add(m.request_id);
  }
  let candidate = newRequestId("reask");
  let attempts = 0;
  while (used.has(candidate) && attempts < 10) {
    attempts += 1;
    candidate = `${newRequestId("reask")}-${attempts}`;
  }
  if (used.has(candidate)) {
    candidate = `reask-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  }
  return candidate.slice(0, 64);
}

function ddlCluesFor(message: Message): ExtractedDeadlineClue[] {
  if (message.role !== "assistant" || message.answer_status !== "answered") return [];
  return extractDeadlineClues(message.content);
}

function openDdlConfirm(clue: ExtractedDeadlineClue) {
  pendingDdlClue.value = { ...clue };
}

async function confirmCreateDdl() {
  const clue = pendingDdlClue.value;
  if (!clue || ddlConfirming.value) return;
  ddlConfirming.value = true;
  const db = getActiveLocalDb();
  const dedupKey = `${clue.scheduledDate}:${clue.dueTime}:${clue.title}`;
  try {
    if (!isBrowserOnline() && db) {
      await createTaskLocal(db, {
        title: clue.title,
        scheduled_date: clue.scheduledDate,
        estimated_minutes: 30,
        kind: "deadline",
        due_at: clue.dueAtUtcIso,
      });
      triggerPushDebounced();
      confirmedDdlKeys.value.add(dedupKey);
      pendingDdlClue.value = null;
      ElMessage.success("已离线添加为 DDL，联网后自动同步");
      return;
    }
    await api("/tasks", {
      method: "POST",
      body: {
        title: clue.title,
        scheduled_date: clue.scheduledDate,
        estimated_minutes: 30,
        kind: "deadline",
        due_at: clue.dueAtUtcIso,
      },
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    confirmedDdlKeys.value.add(dedupKey);
    pendingDdlClue.value = null;
    ElMessage.success("已添加为 DDL，可在今日学习右栏查看");
  } catch (err) {
    if (isNetworkError(err) && db) {
      await createTaskLocal(db, {
        title: clue.title,
        scheduled_date: clue.scheduledDate,
        estimated_minutes: 30,
        kind: "deadline",
        due_at: clue.dueAtUtcIso,
      });
      triggerPushDebounced();
      confirmedDdlKeys.value.add(dedupKey);
      pendingDdlClue.value = null;
      ElMessage.success("已离线添加为 DDL");
    } else {
      ElMessage.error((err as ApiError).message || "添加 DDL 失败");
    }
  } finally {
    ddlConfirming.value = false;
  }
}

const scopeLabels: Record<Scope, string> = {
  campus: "校园问答",
  personal: "个人资料",
  study: "学习操作",
};

const scopeOptions: { value: Scope; label: string }[] = [
  { value: "campus", label: "校园问答" },
  { value: "personal", label: "个人资料" },
  { value: "study", label: "学习操作" },
];

const REASON_LABELS: Record<string, string> = {
  STUDY_SUMMARY: "数据来自学习记录",
  SOURCE_UNAVAILABLE: "引用来源已失效",
  USER_CANCELLED: "已由你取消",
};

function reasonLabel(code: string | undefined): string {
  if (!code) return "";
  return Object.prototype.hasOwnProperty.call(REASON_LABELS, code) ? REASON_LABELS[code] : "";
}

/** 引用展示：会话引用只有固定标题与定位，没有版本、发布单位与生效日期。 */
function citeVersionLabel(citation: Citation): string {
  return isSessionCitation(citation) ? "" : ` · v${citation.version_no}`;
}
function citePublisher(citation: Citation): string {
  return isSessionCitation(citation) ? "会话资料" : citation.publisher || "未知发布单位";
}
function citePublishedAt(citation: Citation): string {
  return isSessionCitation(citation) ? "" : citation.published_at || "";
}
function citeEffectiveAt(citation: Citation): string {
  return isSessionCitation(citation) ? "" : citation.effective_at || "";
}

function upsertMessage(list: Message[], message: Message) {
  const index = list.findIndex((item) => item.id === message.id);
  if (index >= 0) {
    list[index] = message;
  } else {
    list.push(message);
  }
}

function applyMessageResponse(
  convId: number,
  data: { user: Message | null; assistant: Message },
  optimisticId?: number,
) {
  if (currentId.value !== convId) return;
  if (data.user !== null) {
    if (optimisticId !== undefined) {
      const existingServerIndex = messages.value.findIndex((m) => m.id === data.user!.id);
      if (existingServerIndex >= 0) {
        messages.value[existingServerIndex] = data.user;
        messages.value = messages.value.filter((m) => m.id !== optimisticId);
      } else {
        const optIndex = messages.value.findIndex((m) => m.id === optimisticId);
        if (optIndex >= 0) {
          messages.value[optIndex] = data.user;
        } else {
          upsertMessage(messages.value, data.user);
        }
      }
    } else {
      upsertMessage(messages.value, data.user);
    }
  }
  upsertMessage(messages.value, data.assistant);
  newMessageIds.value = [data.assistant.id];
}

/** 只有「本次会话新增的那几条」进入场动画；历史消息一动不动 */
const newMessageIds = ref<number[]>([]);
/** 分段控件的 v-model 桥接（内部 scope 是联合类型） */
const scopeModel = computed({
  get: () => scope.value as string,
  set: (value: string) => selectScope(value as Scope),
});

const suggestions = [
  "国家奖学金的奖励标准是多少？",
  "课程平时成绩占多大比例？",
  "毕业设计查重率超过多少不能答辩？",
  "图书馆可以续借多久？",
];

/** 校园办事入口：低频事务不再单独占一页，点一下直接在校园问答里提问。 */
const servicePrompts = [
  { label: "在读证明", question: "怎么开具在读证明？需要哪些材料？", icon: FileText },
  { label: "成绩单", question: "成绩单怎么打印？英文成绩单怎么办理？", icon: Printer },
  { label: "请假销假", question: "请假三天怎么走审批？", icon: CalendarDays },
  { label: "补办学生证", question: "学生证丢了怎么补办？", icon: CreditCard },
  { label: "宿舍报修", question: "宿舍网络和水电报修找谁？", icon: Wrench },
  { label: "费用报销", question: "活动经费和医药费怎么报销？", icon: Receipt },
  { label: "户口迁移", question: "新生户口怎么迁入？毕业怎么迁出？", icon: MapPin },
  { label: "奖学金申请", question: "国家奖学金申请条件和材料是什么？", icon: Award },
];

const visibleScopeOptions = computed(() =>
  isProjectMode.value ? scopeOptions.filter((o) => o.value !== "study") : scopeOptions,
);
const composerPlaceholder = computed(() => {
  if (isProjectMode.value) return "向 Folio 提问，输入 @ 引用资料";
  return scope.value === "study"
    ? "例如：帮我制定一个两周的复习计划，每天 90 分钟"
    : scope.value === "campus"
      ? "输入你想了解的校园问题"
      : "针对你的资料提问";
});
/** 新会话（没有任何内容）时输入框居中；有消息后固定在正文下方。 */
const isProjectEmpty = computed(
  () =>
    isProjectMode.value &&
    !messages.value.length &&
    !loading.value &&
    !agentRuns.value.length &&
    !offlineMemoryAnswers.value.length &&
    !streamingDraft.value &&
    reconcilingState.value === "idle",
);
const projectTitle = computed(() => {
  const name = projects?.projectById(projectId.value)?.name;
  return name ? `${name} · 新会话` : "新会话";
});

function onDraftInput(event: Event) {
  if (!isProjectMode.value) return;
  const data = (event as InputEvent).data;
  if (typeof data === "string" && data.endsWith("@")) pickerRef.value?.openPicker();
}

function onContextPick() {
  if (draft.value.endsWith("@")) draft.value = draft.value.slice(0, -1);
}

const canSend = computed(() => {
  if (draft.value.trim().length === 0 || sending.value) return false;
  if (reconcilingState.value === "reconciling") return false;
  if (!offline.value) return true;
  // D6：桌面端离线支持校园/个人资料本地 BM25 + 仅内存本机回答；study Agent 离线禁写
  return isDesktop.value && scope.value !== "study";
});
const currentConversation = computed(() => conversations.value.find((item) => item.id === currentId.value) || null);

async function loadConversations() {
  const token = viewToken;
  try {
    const path =
      projectId.value !== null ? `/conversations?project_id=${projectId.value}` : "/conversations";
    const data = await api<{ items: Conversation[] }>(path);
    if (token !== viewToken) return;
    conversations.value = data.items;
  } catch (err) {
    if (token !== viewToken) return;
    listError.value = (err as ApiError).message;
  }
}

async function loadMessages(id: number) {
  const token = viewToken;
  loading.value = true;
  error.value = "";
  try {
    const data = await api<{ items: Message[] }>(convPath(id, "/messages"));
    if (token !== viewToken) return;
    messages.value = data.items;
    newMessageIds.value = [];
    const conv = conversations.value.find((item) => item.id === id);
    // 逐轮会话（scope="project"）不属于旧三值范围：不转换，旧范围选择状态保持不变
    if (conv && conv.scope !== "project") scope.value = conv.scope;
    await nextTick();
    scrollToBottom(true);
  } catch (err) {
    if (token !== viewToken) return;
    error.value = (err as ApiError).message;
    messages.value = [];
  } finally {
    if (token === viewToken) loading.value = false;
  }
}

const scrollBox = ref<HTMLElement | null>(null);

function scrollToBottom(force = false) {
  const box = scrollBox.value;
  if (!box) return;
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 120;
  if (force || nearBottom) box.scrollTop = box.scrollHeight;
}

function selectScope(next: Scope) {
  if (isProjectMode.value && next === "study") return;
  resetCompareState();
  scope.value = next;
  if (next === "study") {
    currentId.value = null;
    router.replace(homeRoute());
    return;
  }
  if (currentConversation.value && currentConversation.value.scope === next) return;
  currentId.value = null;
  messages.value = [];
  router.replace(homeRoute());
}

function newConversation() {
  resetCompareState();
  currentId.value = null;
  messages.value = [];
  newMessageIds.value = [];
  agentRuns.value = [];
  draft.value = "";
  sourceCitation.value = null;
  notice.value = "";
  router.replace(homeRoute());
}

async function openConversation(item: Conversation) {
  resetCompareState();
  currentId.value = item.id;
  if (item.scope !== "project") scope.value = item.scope;
  await router.replace(convRoute(item.id));
  await loadMessages(item.id);
}

async function ensureConversation(target: Scope): Promise<number> {
  if (currentId.value) return currentId.value;
  const conv =
    projectId.value !== null
      ? await createProjectConversation(projectId.value)
      : await api<Conversation>("/conversations", { method: "POST", body: { scope: target } });
  conversations.value.unshift(conv);
  currentId.value = conv.id;
  await router.replace(convRoute(conv.id));
  return conv.id;
}

function abandonReconcileContext() {
  clearReconcileTimer();
  const abandonedOptId = reconcileContext.value?.optimisticId;
  reconcilingState.value = "idle";
  reconcileContext.value = null;
  streamingDraft.value = "";
  error.value = "";
  if (abandonedOptId !== undefined) {
    messages.value = messages.value.filter((m) => m.id !== abandonedOptId);
  }
}

/**
 * M4-A P1-03 / P2-08：Commit 不确定结果（网络超时或 409 TICKET_REPLAYED）Prepare Replay 对账状态机。
 * 保持同一 `client_request_id` 与同一 `content`：
 * - 分支 A：`replayed === true && assistant` → 确认落库，展示权威 assistant；
 * - 分支 B：`replayed === false && retrieval_ticket == null && assistant != null` → 终态拒答/澄清，直接展示并结束（P2-08）；
 * - 分支 C：`replayed === false && retrieval_ticket != null` → 严格判定 `unknown/pending`，立即丢弃新票据，
 *   按 2s → 4s → 8s 有界退避重试对账，窗口内严禁生成或提交；结束仍未确认则提示「未确认同步，可点击重试」。
 */
async function reconcileSplitCommit(
  ctx: { convId: number; content: string; clientRequestId: string; optimisticId: number },
  snapshot: number,
  immediateCheck = false,
): Promise<"resolved" | "unknown_pending" | "aborted"> {
  reconcilingState.value = "reconciling";
  reconcileContext.value = ctx;
  streamingDraft.value = "";

  const runCheck = async (): Promise<"resolved" | "pending" | "aborted"> => {
    if (unmounted || snapshot !== sendToken) return "aborted";
    try {
      const prep = await api<PrepareRetrievalResponse>(
        convPath(ctx.convId, "/prepare-retrieval"),
        {
          method: "POST",
          body: { content: ctx.content, client_request_id: ctx.clientRequestId },
        },
      );
      if (unmounted || snapshot !== sendToken) return "aborted";

      // 分支 A：已重放落库
      if (prep.replayed === true && prep.assistant) {
        applyMessageResponse(ctx.convId, { user: null, assistant: prep.assistant }, ctx.optimisticId);
        reconcilingState.value = "idle";
        reconcileContext.value = null;
        void loadConversations();
        return "resolved";
      }

      // 分支 B（P2-08）：终态拒答/澄清（replayed=false && retrieval_ticket==null && assistant!=null）
      if (prep.replayed === false && prep.retrieval_ticket == null && prep.assistant != null) {
        applyMessageResponse(ctx.convId, { user: null, assistant: prep.assistant }, ctx.optimisticId);
        reconcilingState.value = "idle";
        reconcileContext.value = null;
        void loadConversations();
        return "resolved";
      }

      // 分支 C：仅当 retrieval_ticket != null 才判定 unknown/pending；立即丢弃新票据，严禁生成与提交
      return "pending";
    } catch {
      return "pending";
    }
  };

  if (immediateCheck) {
    const first = await runCheck();
    if (first === "resolved" || first === "aborted") return first;
  }

  for (const delayMs of SPLIT_RECONCILE_BACKOFF_MS) {
    const ok = await sleepWithAbort(delayMs);
    if (!ok || snapshot !== sendToken) return "aborted";
    const status = await runCheck();
    if (status === "resolved" || status === "aborted") return status;
  }

  if (unmounted || snapshot !== sendToken) return "aborted";
  reconcilingState.value = "unknown_pending";
  reconcileContext.value = ctx;
  return "unknown_pending";
}

/**
 * M4-A §5.4：在线 campus + local_gateway 分体协议执行链路（prepare-retrieval → Rust 流式 → commit-local-answer）。
 * 检索票据 `retrieval_ticket` 严格仅存于当前调用栈内存，严禁落盘或输出日志。
 */
async function executeSplitLocalGateway(
  convId: number,
  text: string,
  clientRequestId: string,
  optimisticId: number,
  snapshot: number,
) {
  streamingDraft.value = "";
  const prep = await api<PrepareRetrievalResponse>(`/conversations/${convId}/prepare-retrieval`, {
    method: "POST",
    body: { content: text, client_request_id: clientRequestId },
  });
  if (unmounted || snapshot !== sendToken) return;

  // 重放或终态拒答/澄清：直接展示后端权威 assistant，不调用本机模型
  if ((prep.replayed === true && prep.assistant) || (prep.retrieval_ticket == null && prep.assistant != null)) {
    applyMessageResponse(convId, { user: null, assistant: prep.assistant }, optimisticId);
    reconcilingState.value = "idle";
    reconcileContext.value = null;
    await nextTick();
    scrollToBottom();
    void loadConversations();
    return;
  }

  const retrievalTicket = prep.retrieval_ticket;
  if (!retrievalTicket || !prep.system_prompt || !prep.user_prompt) {
    throw new ApiError("SPLIT_PREPARE_INVALID", "检索准备响应缺少必要上下文，请稍后重试", 0);
  }

  const target = resolveDesktopGatewayTarget(
    llmSettings.value?.base_url || LOCAL_GATEWAY_PRESETS[resolvedLocalPreset.value].baseUrl,
    resolvedLocalPreset.value,
  );
  const model = resolvedLocalModel.value || "default";
  const gwReqId = newRequestId("lgw").replace(/[^A-Za-z0-9_-]/g, "_").slice(0, 48);
  activeGatewayRequestId.value = gwReqId;
  const controller = new AbortController();
  activeGatewayAbort = controller;

  let generatedText = "";
  try {
    const streamResult = await streamLocalGatewayChat({
      requestId: gwReqId,
      preset: target.preset,
      loopbackHost: target.loopbackHost,
      model,
      messages: [
        { role: "system", content: prep.system_prompt },
        { role: "user", content: prep.user_prompt },
      ],
      signal: controller.signal,
      onChunk: (_delta, acc) => {
        if (snapshot === sendToken && !unmounted) {
          streamingDraft.value = acc;
          scrollToBottom();
        }
      },
    });
    generatedText = streamResult.text;
  } finally {
    if (activeGatewayAbort === controller) activeGatewayAbort = null;
    if (activeGatewayRequestId.value === gwReqId) activeGatewayRequestId.value = null;
  }

  if (unmounted || snapshot !== sendToken) return;
  if (!generatedText.trim() || Array.from(generatedText).length > MAX_LOCAL_ANSWER_CHARS) {
    streamingDraft.value = "";
    throw new LocalGatewayError(
      "LOCAL_GATEWAY_RESPONSE_TOO_LARGE",
      "本机模型回答为空或超过 4000 字上限，已拒绝提交",
    );
  }

  try {
    const committed = await api<CommitLocalAnswerResponse>(
      convPath(convId, "/commit-local-answer"),
      {
        method: "POST",
        body: {
          retrieval_ticket: retrievalTicket,
          answer_text: generatedText,
        },
      },
    );
    if (unmounted || snapshot !== sendToken) return;
    streamingDraft.value = "";
    reconcilingState.value = "idle";
    reconcileContext.value = null;
    applyMessageResponse(convId, committed, optimisticId);
    await nextTick();
    scrollToBottom();
    void loadConversations();
  } catch (commitErr) {
    if (unmounted || snapshot !== sendToken) return;
    const isConflict409 =
      commitErr instanceof ApiError &&
      (commitErr.status === 409 || commitErr.code === "TICKET_REPLAYED");
    if (isConflict409 || isNetworkError(commitErr)) {
      await reconcileSplitCommit(
        { convId, content: text, clientRequestId, optimisticId },
        snapshot,
        isConflict409,
      );
      return;
    }
    throw commitErr;
  }
}

async function retryUnknownPending() {
  const ctx = reconcileContext.value;
  if (!ctx || sending.value) return;
  const snapshot = ++sendToken;
  sending.value = true;
  error.value = "";
  pendingRequestId.value = ctx.clientRequestId;
  pendingConversationId.value = ctx.convId;
  reconcilingState.value = "idle";
  try {
    // 严格保持同一 client_request_id（§5.4 / V8）
    await executeSplitLocalGateway(
      ctx.convId,
      ctx.content,
      ctx.clientRequestId,
      ctx.optimisticId,
      snapshot,
    );
    const activeCompare = compareState.value?.context;
    if (
      activeCompare &&
      activeCompare.newRequestId === ctx.clientRequestId &&
      reconcilingState.value === "idle" &&
      isCompareContextStillValid(activeCompare)
    ) {
      await refreshCompareMessages(activeCompare);
    }
  } catch (err) {
    if (snapshot === sendToken) {
      streamingDraft.value = "";
      error.value = err instanceof Error ? err.message : "重试失败";
    }
  } finally {
    if (snapshot === sendToken) {
      sending.value = false;
      pendingRequestId.value = null;
      pendingConversationId.value = null;
    }
  }
}

/**
 * M4-A D6 / V9：离线本机 BM25 + 仅内存本机模型回答。
 * 严禁写入 Dexie、严禁入 sync Outbox、严禁伪造或复用 retrieval_ticket。
 */
async function sendOfflineLocalAnswer(text: string, snapshot: number) {
  sending.value = true;
  error.value = "";
  draft.value = "";
  const answerId = nextOfflineAnswerId--;
  const db = getActiveLocalDb();
  let hits: OfflineSearchHit[] = [];
  if (db) {
    try {
      hits = await searchOfflineBm25(db, text, {
        scope: scope.value === "personal" ? "personal" : "campus",
        limit: 5,
      });
    } catch {
      hits = [];
    }
  }
  if (unmounted || snapshot !== sendToken) return;

  const entry: OfflineMemoryAnswer = {
    id: answerId,
    question: text,
    content: "",
    hits,
    createdAt: new Date().toISOString(),
    streaming: true,
  };
  offlineMemoryAnswers.value.push(entry);
  await nextTick();
  scrollToBottom(true);

  const contextText =
    hits.length > 0
      ? hits.map((h, i) => `[本地片段${i + 1}] ${h.doc_title}（${h.locator_text}）：${h.snippet}`).join("\n")
      : "（当前设备未命中本地缓存片段，以下仅为离线本机临时参考）";

  const preset = resolvedLocalPreset.value;
  const model = resolvedLocalModel.value || "default";
  const gwReqId = newRequestId("off").replace(/[^A-Za-z0-9_-]/g, "_").slice(0, 48);
  activeGatewayRequestId.value = gwReqId;
  const controller = new AbortController();
  activeGatewayAbort = controller;

  try {
    const res = await streamLocalGatewayChat({
      requestId: gwReqId,
      preset,
      model,
      messages: [
        {
          role: "system",
          content: "你正在离线模式下仅依据用户设备本地缓存片段作答，请简明准确，不要编造校规条款。",
        },
        {
          role: "user",
          content: `问题：${text}\n\n本地检索片段：\n${contextText}`,
        },
      ],
      signal: controller.signal,
      onChunk: (_delta, acc) => {
        if (snapshot === sendToken && !unmounted) {
          entry.content = acc;
          scrollToBottom();
        }
      },
    });
    if (snapshot === sendToken && !unmounted) {
      entry.content = res.text;
    }
  } catch (err) {
    if (snapshot === sendToken && !unmounted) {
      if (hits.length > 0) {
        entry.content = `本机模型暂不可用，以下为本地 BM25 检索到的原文片段：\n${hits
          .map((h, i) => `${i + 1}. 《${h.doc_title}》${h.locator_text}：${h.snippet}`)
          .join("\n")}`;
      } else {
        entry.content =
          err instanceof Error
            ? `离线本机模型未就绪（${err.message}），且本地未命中相关缓存资料。`
            : "离线本机模型未就绪，且本地未命中相关缓存资料。";
      }
    }
  } finally {
    entry.streaming = false;
    if (activeGatewayAbort === controller) activeGatewayAbort = null;
    if (activeGatewayRequestId.value === gwReqId) activeGatewayRequestId.value = null;
    if (snapshot === sendToken && !unmounted) {
      sending.value = false;
    }
  }
}

/* ---------------- F02-03（0017）逐轮发送 ---------------- */

/** 发送前置拒绝：未产生请求号，草稿与已选资料保持不变。 */
class TurnRefusal extends Error {
  constructor(message: string) {
    super(message);
    this.name = "TurnRefusal";
  }
}

/** 逐轮在途 / 待对账上下文：按项目与会话槽保存，切换会话后仍可按原请求号对账。 */
interface TurnPending {
  projectId: number;
  conversationId: number;
  content: string;
  clientRequestId: string;
  optimisticId: number;
  /** 本次已提交的最终清单：成功后只清除这些。 */
  sources: TurnSourceInput[];
  expectedRevision: number;
  /** 结果未知：必须复用原请求号与原业务输入对账。 */
  unknown: boolean;
  /** 发起时的工作区/代次计数：变化后本请求的一切结果作废（§7.2）。 */
  workspaceEpoch: number;
}

interface TurnRefreshItem {
  key: string;
  kind: TurnSourceInput["kind"];
  source_id: string;
  title: string;
  mode: TurnSourceInput["mode"];
  oldVersion: string;
  state: "unchanged" | "updated" | "missing";
  newVersion: string;
  newTitle: string;
  /** updated 项必须由用户明确选择，不预选、不静默替换。 */
  choice: "keep" | "update" | "remove" | null;
  /** 是否提供「保留原版本」：仅 fixed 的文件/知识包，且旧版未被服务端再次拒绝过。 */
  keepAllowed: boolean;
}

/** 待对账的逐轮请求按「项目:会话」槽保存：切换会话不丢，也不阻塞别的会话。 */
const turnPendingBySlot = ref<Record<string, TurnPending>>({});
const turnSending = ref(false);
let lastRefreshCode = "REVISION_CONFLICT";

function pendingKey(projectId: number, conversationId: number): string {
  return `${projectId}:${conversationId}`;
}
const currentTurnPending = computed<TurnPending | null>(
  () =>
    (projectId.value !== null && currentId.value !== null
      ? turnPendingBySlot.value[pendingKey(projectId.value, currentId.value)]
      : undefined) ?? null,
);
interface TurnRefreshPanel {
  seq: number;
  code: string;
  projectId: number;
  /** null 表示新会话临时槽。 */
  conversationId: number | null;
  /** 触发刷新的原始来源清单：重试刷新沿用它，不受之后改选择的影响。 */
  sources: TurnSourceInput[];
  items: TurnRefreshItem[];
  busy: boolean;
  error: string;
}
/** 刷新面板按「项目:会话」槽保存：离开期间完成的结果留在原会话，别的会话开面板不覆盖它。 */
const turnRefreshBySlot = ref<Record<string, TurnRefreshPanel | null>>({});
let turnRefreshSeq = 0;
function refreshSlotKey(projectId: number, conversationId: number | null): string {
  return `${projectId}:${conversationId ?? "new"}`;
}
/** 当前会话是否有待对账的逐轮请求。 */
const turnUnknown = computed(() => currentTurnPending.value?.unknown === true);
const turnRefreshPanel = computed<TurnRefreshPanel | null>(() =>
  projectId.value === null ? null : (turnRefreshBySlot.value[refreshSlotKey(projectId.value, currentId.value)] ?? null),
);
const turnRefreshReady = computed(() => {
  const panel = turnRefreshPanel.value;
  // 加载中或刷新失败时不可确认；刷新成功且没有需要处理的项时可直接确认
  return Boolean(panel && !panel.busy && !panel.error && panel.items.every((item) => item.choice !== null));
});
const usedTurnRequestIds = new Set<string>();
/** 创建结果未知时复用同一创建键，避免重复建会话。 */
let pendingCreate: { projectId: number; title: string; key: string } | null = null;
/** 工作区 / 代次 / 画像代次变化计数：在途逐轮请求与待对账状态一律作废（§7.2）。 */
let turnWorkspaceEpoch = 0;
/** 上一次刷新确认中明确选了「保留原版本」的项（项目 → `key:version`）。 */
const keptChoicesByProject = new Map<number, Set<string>>();
/** 已明确选过「保留原版本」却仍被服务端以 SOURCE_UNAVAILABLE 拒绝的 fixed 项：不再提供保留，避免循环。 */
const keptFixedVersions = new Set<string>();
function keptKey(projectId: number, conversationId: number | null, key: string, version: string): string {
  return `${projectId}:${conversationId ?? "new"}:${key}:${version}`;
}

/** 确定性拒绝（服务端明确未写入）：修正后可用新请求号重发。 */
const DETERMINISTIC_TURN_CODES = new Set([
  "UNAUTHORIZED",
  "FORBIDDEN",
  "ORIGIN_REJECTED",
  "CSRF_INVALID",
  "NOT_FOUND",
  "CONTEXT_MODE_UNSUPPORTED",
  "REVISION_CONFLICT",
  "SOURCE_UNAVAILABLE",
  "MUTATION_KEY_CONFLICT",
  "MUTATION_KEY_INVALID",
  "MUTATION_KEY_EXPIRED",
  "WORKSPACE_STALE",
  "WORKSPACE_BUSY",
  "LOCAL_GATEWAY_REQUIRES_DESKTOP",
  "VALIDATION_ERROR",
  "CONTEXT_REQUIRED",
  "NO_EVIDENCE",
  "CONTEXT_TOO_LARGE",
  "RATE_LIMITED",
  "GENERATION_ERROR",
  "LLM_CONFIG_INVALID",
]);
// INTERNAL_ERROR 不在此列：契约 §2.4 只把 500 定义为「其他未预期内部错误」，没有承诺零写入——
// 短写事务提交后构造响应、中间件或反向代理出错同样会返回 500，客户端无法区分。
// 按「结果未知」沿用原请求号对账：已提交则重放返回同一 Turn，不会重复生成；
// 若按确定性拒绝自动换新请求号重发，反而会在「提交后 500」时产生重复 Turn 与重复消息。
// 非契约的 502/503/504 同理（保守）。

const TURN_FAILURE_HINTS: Record<string, string> = {
  CONTEXT_REQUIRED: "本轮没有可用资料，请先在输入框下方添加资料",
  NO_EVIDENCE: "所选资料里没有可用的内容，请调整选择",
  CONTEXT_TOO_LARGE: "所选资料超出本轮装配上限，请减少后重试",
  NOT_FOUND: "会话或所选资料已不可访问，请重新选择",
  CONTEXT_MODE_UNSUPPORTED: "该会话不支持按轮发送",
  MUTATION_KEY_CONFLICT: "同一请求号已用于其他内容，请重新发送",
  MUTATION_KEY_INVALID: "原请求号已失效，请重新发送",
  MUTATION_KEY_EXPIRED: "原请求号已过期，请重新发送",
  WORKSPACE_STALE: "工作区状态已变更，请刷新工作区后重试",
  WORKSPACE_BUSY: "工作区正在维护，请稍后重试",
  LOCAL_GATEWAY_REQUIRES_DESKTOP: "按轮发送暂不支持本机网关配置，请切换模型模式",
  RATE_LIMITED: "请求过于频繁，请稍后再发送",
  GENERATION_ERROR: "模型生成失败，本轮没有写入任何内容",
  LLM_CONFIG_INVALID: "模型服务配置不合法，请检查 AI 设置",
};

function conversationMode(conv: Conversation | null): "legacy" | "per_turn" | "unknown" {
  if (!conv) return "unknown";
  const mode = (conv as { context_mode?: unknown }).context_mode;
  if (mode === "per_turn") return "per_turn";
  if (mode === "legacy" || mode === null) return "legacy";
  // 旧后端不带 context_mode：旧三值按 legacy 解释；scope=project 却读不到模式时不得猜，拒绝发送。
  if (mode === undefined) return conv.scope === "project" ? "unknown" : "legacy";
  return "unknown";
}

/** 当前路由指向的项目与会话（不含 query）：用于判定「等待期间视图是否被切走」。 */
function routeViewKey(): string {
  return `${String(route.params.projectId ?? "")}:${String(route.params.id ?? "")}`;
}

/** 先确定模式：legacy 走原链路；项目新会话按 per_turn 创建；模式读不到则拒绝。 */
async function resolveSendMode(): Promise<"legacy" | "per_turn" | "unknown"> {
  const pid = projectId.value;
  if (pid === null) return "legacy";
  let conv = currentConversation.value;
  if (!conv && currentId.value !== null) {
    const id = currentId.value;
    const token = viewToken;
    const path = routeViewKey();
    try {
      const data = await api<{ conversation?: Conversation }>(convPath(id));
      // 详情迟到：视图已切到别的会话或项目，丢弃响应，不改当前列表（§7.2）
      if (token !== viewToken || projectId.value !== pid || currentId.value !== id || routeViewKey() !== path) {
        return "unknown";
      }
      conv = data?.conversation ?? null;
      if (conv) conversations.value = [conv, ...conversations.value.filter((c) => c.id !== conv!.id)];
    } catch {
      return "unknown";
    }
  }
  if (!conv) return currentId.value === null ? "per_turn" : "unknown";
  const mode = conversationMode(conv);
  if (mode === "per_turn" && conv.project_id !== pid) return "unknown";
  return mode;
}

function isTurnResultUnknown(err: unknown): boolean {
  if (!(err instanceof ApiError)) return true;
  if (isNetworkError(err) || err.status <= 0) return true;
  return !DETERMINISTIC_TURN_CODES.has(err.code);
}

function turnFailureMessage(err: unknown): string {
  if (err instanceof TurnRefusal) return err.message;
  if (!(err instanceof ApiError)) {
    const base = err instanceof Error ? err.message : "发送失败";
    return `${base}。本轮未发送，草稿与已选资料已保留。`;
  }
  const hint = TURN_FAILURE_HINTS[err.code];
  const base = err.message || "发送失败";
  return hint ? `${hint}（${base}）。本轮未发送，草稿与已选资料已保留。` : `${base}。本轮未发送，草稿与已选资料已保留。`;
}

function newTurnRequestId(): string {
  let candidate = newRequestId("turn").slice(0, 64);
  let attempts = 0;
  while (usedTurnRequestIds.has(candidate) && attempts < 20) {
    attempts += 1;
    candidate = `${newRequestId("turn").slice(0, 60)}-${attempts}`;
  }
  usedTurnRequestIds.add(candidate);
  return candidate;
}

/** 同一请求号只退回一次草稿，避免对账再次失败时把正文重复拼进输入框。 */
const draftsRestored = new Set<string>();

/** 成功后只清除本次已提交的正文：发送期间新输入的内容原样保留。 */
function withoutCommitted(current: string, content: string): string {
  if (current === content) return "";
  // 发送期间在已提交正文后追加的新输入：只去掉已提交的那一段，其余原样保留
  if (current.startsWith(content)) return current.slice(content.length).replace(/^\n/, "");
  return current;
}

function restoreTurnDraft(content: string, requestId = "") {
  if (requestId) {
    if (draftsRestored.has(requestId)) return;
    draftsRestored.add(requestId);
  }
  const current = draft.value;
  draft.value = current && current !== content ? `${content}\n${current}` : content;
}

/** 把输入框内容镜像到当前槽：切换会话后回到该槽时草稿仍在。 */
function syncDraftToSlot(slot: string) {
  if (slot) projects?.setDraftFor(slot, draft.value);
}

/**
 * 发送前置期间用户已切走（创建会话期间草稿槽被 hold 住，输入框没跟着换绑）：
 * 把期间输入的内容归入当前视图的槽，再取回该槽自己的草稿。
 */
function reclaimDraftSlot() {
  if (!projects || projectId.value === null) return;
  const next = projects.slotKey(projectId.value, currentId.value);
  if (next === boundSlot) return;
  if (draft.value) projects.setDraftFor(next, draft.value);
  boundSlot = next;
  draft.value = projects.draftFor(next);
}

/** 迟到失败 / 迟到未知：把正文退回该会话槽的草稿，不覆盖槽里更新的输入。 */
function restoreDraftIntoSlot(slot: string, content: string, requestId: string) {
  if (!slot || !projects || draftsRestored.has(requestId)) return;
  draftsRestored.add(requestId);
  const current = projects.draftFor(slot);
  if (current === content || current.startsWith(`${content}\n`)) return;
  projects.setDraftFor(slot, current ? `${content}\n${current}` : content);
}

function removeOptimisticTurn(optimisticId: number, conversationId: number) {
  if (currentId.value !== conversationId) return;
  messages.value = messages.value.filter((m) => m.id !== optimisticId);
}

/** 项目新会话：在线创建 scope=project 会话，创建成功后把临时槽状态迁到真实会话 ID。 */
async function ensureProjectConversation(
  text: string,
  stillLive: () => boolean,
  fromSlot: string,
): Promise<number> {
  const pid = projectId.value;
  if (pid === null) throw new TurnRefusal("当前不在项目内，无法创建按轮会话");
  const epoch = turnWorkspaceEpoch;
  const title = text.slice(0, 60);
  // 只有确定性拒绝才清空创建键；网络/超时结果未知时保留同键重试，避免重复建空会话
  const reusable = pendingCreate && pendingCreate.projectId === pid && pendingCreate.title === title;
  const key = reusable ? pendingCreate!.key : newIdempotencyKey();
  pendingCreate = { projectId: pid, title, key };
  let created: Conversation;
  try {
    created = await createProjectConversation(pid, { title, idempotencyKey: key });
  } catch (err) {
    if (err instanceof ApiError && !isNetworkError(err) && err.status > 0) pendingCreate = null;
    throw err;
  }
  pendingCreate = null;
  if (!isProjectConversation(created)) {
    throw new TurnRefusal("新建会话不是按轮模式，本轮未发送，草稿已保留");
  }
  if (!stillLive()) {
    // 创建期间用户已切走：会话已在服务端建好；把临时槽与正文迁到新会话槽，不改当前视图与路由
    projects?.noteSessionCreated(pid, created);
    // 代次已变化：旧代次的临时槽与正文不得迁入新代次
    if (epoch === turnWorkspaceEpoch) {
      projects?.adoptNewSessionPins(pid, created.id, fromSlot);
      projects?.setDraftFor(projects.slotKey(pid, created.id), text);
    }
    return created.id;
  }
  conversations.value = [created, ...conversations.value.filter((c) => c.id !== created.id)];
  projects?.noteSessionCreated(pid, created);
  projects?.adoptNewSessionPins(pid, created.id);
  currentId.value = created.id;
  await router.replace(convRoute(created.id));
  return created.id;
}

/** 同一 POST 提交或对账；成功（含重放与掩码）后按 Turn 与消息 ID 对账，不重复追加。 */
async function postTurn(ctx: TurnPending, snapshot: number, token: number): Promise<void> {
  const res = await sendTurn(ctx.conversationId, ctx.projectId, {
    client_request_id: ctx.clientRequestId,
    content: ctx.content,
    expected_revision: ctx.expectedRevision,
    sources: ctx.sources,
  });
  if (ctx.workspaceEpoch !== turnWorkspaceEpoch) {
    // 工作区或代次已变化：旧代次的回答一律丢弃，不写当前视图、不动新代次状态（§7.2）
    return;
  }
  delete turnPendingBySlot.value[pendingKey(ctx.projectId, ctx.conversationId)];
  const live =
    token === viewToken &&
    snapshot === sendToken &&
    projectId.value === ctx.projectId &&
    currentId.value === ctx.conversationId;
  if (live) {
    applyMessageResponse(ctx.conversationId, { user: res.user, assistant: res.assistant }, ctx.optimisticId);
  } else {
    // 迟到成功：只清理该会话槽的已提交选择，不写入当前视图
    removeOptimisticTurn(ctx.optimisticId, ctx.conversationId);
  }
  projects?.clearSubmittedTurn(ctx.projectId, ctx.conversationId, ctx.sources);
  // 成功后只清除本次已提交的正文：发送期间新输入的内容留在输入框与该槽里
  if (live) {
    draft.value = withoutCommitted(draft.value, ctx.content);
    syncDraftToSlot(projects ? projects.slotKey(ctx.projectId, ctx.conversationId) : "");
  } else if (projects) {
    const slot = projects.slotKey(ctx.projectId, ctx.conversationId);
    projects.setDraftFor(slot, withoutCommitted(projects.draftFor(slot), ctx.content));
  }
  if (live) {
    notice.value = res.replayed ? "已按原请求号对账：同一轮回答，没有重复生成。" : "";
    error.value = "";
    await nextTick();
    scrollToBottom();
    void loadConversations();
  }
}

async function openTurnRefresh(
  code: string,
  ctx: { projectId: number; conversationId: number | null; sources: TurnSourceInput[] },
) {
  const store = projects;
  if (!store) return;
  const titles = new Map(
    store.itemsFor(ctx.projectId, ctx.conversationId).map((item) => [contextKey(item), item.title]),
  );
  lastRefreshCode = code;
  const seq = ++turnRefreshSeq;
  const slotKeyForPanel = refreshSlotKey(ctx.projectId, ctx.conversationId);
  const panel: TurnRefreshPanel = {
    seq,
    code,
    projectId: ctx.projectId,
    conversationId: ctx.conversationId,
    sources: ctx.sources.map((source) => ({ ...source })),
    items: [],
    busy: true,
    error: "",
  };
  turnRefreshBySlot.value = { ...turnRefreshBySlot.value, [slotKeyForPanel]: panel };
  const settle = (items: TurnRefreshItem[], error: string) => {
    // 面板已被新一轮刷新或代次变化取代：丢弃本次结果
    if (turnRefreshBySlot.value[slotKeyForPanel]?.seq !== seq) return;
    panel.items = items;
    panel.error = error;
    panel.busy = false;
  };
  try {
    const fresh = await store.refreshForTurn(
      ctx.projectId,
      ctx.sources.map((source) => ({
        kind: source.kind,
        source_id: source.source_id,
        title: titles.get(`${source.kind}:${source.source_id}`) || "",
      })),
    );
    const byKey = new Map(fresh.options.map((option) => [contextKey(option), option]));
    const items: TurnRefreshItem[] = ctx.sources.map((source) => {
      const key = `${source.kind}:${source.source_id}`;
      const option = byKey.get(key);
      const base = {
        key,
        kind: source.kind,
        source_id: source.source_id,
        title: titles.get(key) || source.source_id,
        mode: source.mode,
        oldVersion: source.version,
      };
      // 候选已完整取回仍未出现：已撤回、删除或不可访问，只能移除，不得自动恢复
      if (!option) {
        return { ...base, state: "missing", newVersion: "", newTitle: "", choice: "remove", keepAllowed: false };
      }
      if (option.version === source.version) {
        return { ...base, state: "unchanged", newVersion: option.version, newTitle: option.title, choice: "keep", keepAllowed: true };
      }
      // fixed 的文件/知识包可继续固定仍可读的原版本；default 与会话来源必须重新确认。
      // 选过「保留原版本」却再次被服务端拒绝的旧版不再提供保留，避免 SOURCE_UNAVAILABLE 循环。
      const keepAllowed =
        source.mode === "fixed" &&
        source.kind !== "session" &&
        !keptFixedVersions.has(keptKey(ctx.projectId, ctx.conversationId, key, source.version));
      // updated 项一律不预选，由用户明确选择
      return { ...base, state: "updated", newVersion: option.version, newTitle: option.title, choice: null, keepAllowed };
    });
    // 离开期间完成也按槽落盘：回到该会话即可继续确认，不会停在 busy
    settle(items, "");
  } catch (err) {
    // 刷新失败：禁止发送，不回退全库检索；草稿与安全的选择保持不变。
    settle([], `资料刷新失败（${err instanceof Error ? err.message : "未知错误"}）。本轮未发送，草稿已保留；请稍后重试刷新。`);
  }
}

function refreshChoiceOptions(item: TurnRefreshItem): { value: "keep" | "update" | "remove"; label: string }[] {
  if (item.state === "missing") return [{ value: "remove", label: "已不可用，移除" }];
  if (item.state === "unchanged") return [{ value: "keep", label: "保留" }, { value: "remove", label: "移除" }];
  const options: { value: "keep" | "update" | "remove"; label: string }[] = [];
  if (item.keepAllowed) options.push({ value: "keep", label: "保留原版本" });
  options.push({ value: "update", label: "改用新版本" }, { value: "remove", label: "移除" });
  return options;
}

function refreshStateLabel(item: TurnRefreshItem): string {
  if (item.state === "missing") return "已撤回、删除或不可访问";
  if (item.state === "unchanged") return "未变化";
  return "已有新版本";
}

async function retryTurnRefresh() {
  const panel = turnRefreshPanel.value;
  const store = projects;
  if (!panel || !store || panel.busy) return;
  // 沿用触发刷新的原始清单：失败后用户改过的选择不应改变待确认项
  await openTurnRefresh(panel.code, {
    projectId: panel.projectId,
    conversationId: panel.conversationId,
    sources: panel.sources,
  });
}

async function confirmTurnRefresh(resend: boolean) {
  const panel = turnRefreshPanel.value;
  const store = projects;
  if (!panel || !store || panel.busy || !turnRefreshReady.value) return;
  const epoch = turnWorkspaceEpoch;
  const viewProject = projectId.value;
  const viewConversation = currentId.value;
  const viewPath = routeViewKey();
  // 记下本次明确保留的旧版本：再次被服务端拒绝后不再提供「保留原版本」
  keptChoicesByProject.set(
    panel.projectId,
    new Set(
      panel.items
        .filter((item) => item.choice === "keep" && item.state === "updated")
        .map((item) => `${item.key}:${item.oldVersion}`),
    ),
  );
  panel.busy = true;
  panel.error = "";
  try {
    await store.applyTurnRefresh(panel.projectId, panel.conversationId, {
      updates: panel.items
        .filter((item) => item.choice === "update")
        .map((item) => ({
          key: item.key,
          kind: item.kind,
          source_id: item.source_id,
          version: item.newVersion,
          title: item.newTitle,
        })),
      removes: panel.items.filter((item) => item.choice === "remove").map((item) => item.key),
    });
    if (turnRefreshBySlot.value[refreshSlotKey(panel.projectId, panel.conversationId)]?.seq !== panel.seq) return;
    turnRefreshBySlot.value = { ...turnRefreshBySlot.value, [refreshSlotKey(panel.projectId, panel.conversationId)]: null };
    if (epoch !== turnWorkspaceEpoch) return;
    // 确认期间用户已切走：不改当前视图的提示，也不把正文发到别的会话
    const sameView =
      projectId.value === viewProject && currentId.value === viewConversation && routeViewKey() === viewPath;
    if (!sameView) return;
    notice.value = resend ? "已按你的确认更新资料，正在重新发送。" : "已按你的确认更新资料，草稿已保留。";
    if (resend) await send();
  } catch (err) {
    if (turnRefreshBySlot.value[refreshSlotKey(panel.projectId, panel.conversationId)]?.seq !== panel.seq) return;
    panel.busy = false;
    panel.error = `确认失败（${err instanceof Error ? err.message : "未知错误"}），资料未改动。`;
  }
}

async function handleTurnFailure(ctx: TurnPending, err: unknown): Promise<void> {
  const code = err instanceof ApiError ? err.code : "";
  const waiting = code === "MUTATION_IN_PROGRESS";
  if (ctx.workspaceEpoch !== turnWorkspaceEpoch) {
    // 工作区或代次已变化：旧请求作废，不留待对账、不回填草稿、不写当前视图，也不动新代次的待对账记录
    return;
  }
  const live =
    projectId.value === ctx.projectId &&
    currentId.value === ctx.conversationId &&
    !unmounted;
  const slot = projects ? projects.slotKey(ctx.projectId, ctx.conversationId) : "";
  if (waiting || isTurnResultUnknown(err)) {
    // 结果未知：保留原请求与原请求号，优先用同一 POST 对账，不自动换键。
    turnPendingBySlot.value = {
      ...turnPendingBySlot.value,
      [pendingKey(ctx.projectId, ctx.conversationId)]: { ...ctx, unknown: true },
    };
    if (!live) {
      restoreDraftIntoSlot(slot, ctx.content, ctx.clientRequestId);
      return;
    }
    removeOptimisticTurn(ctx.optimisticId, ctx.conversationId);
    restoreTurnDraft(ctx.content, ctx.clientRequestId);
    syncDraftToSlot(slot);
    error.value = waiting
      ? "同一请求仍在处理中，请按原请求号对账确认结果。"
      : isNetworkError(err)
        ? "网络中断或响应超时，本轮结果尚未确认。草稿已保留，请按原请求号对账。"
        : "本轮结果尚未确认。草稿已保留，请按原请求号对账。";
    return;
  }
  delete turnPendingBySlot.value[pendingKey(ctx.projectId, ctx.conversationId)];
  if (!live) {
    // 迟到失败：只把正文退回该会话槽的草稿，不写入当前视图
    restoreDraftIntoSlot(slot, ctx.content, ctx.clientRequestId);
    return;
  }
  removeOptimisticTurn(ctx.optimisticId, ctx.conversationId);
  restoreTurnDraft(ctx.content, ctx.clientRequestId);
  syncDraftToSlot(slot);
  error.value = turnFailureMessage(err);
  // 选过「保留原版本」仍被服务端拒绝（404 / 409）：记下该旧版，刷新面板不再提供保留，避免来回循环
  const kept = keptChoicesByProject.get(ctx.projectId);
  const rejectedKept = ctx.sources.filter((source) => {
    if (source.mode !== "fixed" || source.kind === "session") return false;
    return kept?.has(`${source.kind}:${source.source_id}:${source.version}`) === true;
  });
  if ((code === "SOURCE_UNAVAILABLE" || code === "NOT_FOUND") && rejectedKept.length) {
    for (const source of rejectedKept) {
      keptFixedVersions.add(
        keptKey(ctx.projectId, ctx.conversationId, `${source.kind}:${source.source_id}`, source.version),
      );
    }
  }
  // 404 只有在可能是「保留的旧版已不可访问」时才进入刷新确认；否则按契约只展示修订要求。
  // 迟到失败（用户已切走）不开面板：回到该会话再发送时由服务端重新裁决，不覆盖当前会话的面板。
  const needsRefresh =
    code === "REVISION_CONFLICT" || code === "SOURCE_UNAVAILABLE" || (code === "NOT_FOUND" && rejectedKept.length > 0);
  if (needsRefresh && live) {
    await openTurnRefresh(code === "NOT_FOUND" ? "SOURCE_UNAVAILABLE" : code, ctx);
  }
}

async function retryUnknownTurn() {
  const ctx = currentTurnPending.value;
  if (!ctx || !ctx.unknown || sending.value) return;
  if (ctx.projectId !== projectId.value || ctx.conversationId !== currentId.value) {
    error.value = "请回到原会话再按原请求号对账。";
    return;
  }
  if (offline.value) {
    error.value = "当前已离线：按轮发送需要联网，原请求号已保留。";
    return;
  }
  const snapshot = ++sendToken;
  const token = viewToken;
  const epoch = turnWorkspaceEpoch;
  sending.value = true;
  turnSending.value = true;
  error.value = "";
  try {
    await postTurn({ ...ctx, workspaceEpoch: epoch }, snapshot, token);
  } catch (err) {
    await handleTurnFailure({ ...ctx, workspaceEpoch: epoch }, err);
  } finally {
    if (snapshot === sendToken) {
      sending.value = false;
      turnSending.value = false;
    }
  }
}

/** 明确放弃结果未知的原请求：之后发起的是独立新轮次，使用新请求号。 */
function abandonUnknownTurn() {
  const ctx = currentTurnPending.value;
  if (!ctx) return;
  delete turnPendingBySlot.value[pendingKey(ctx.projectId, ctx.conversationId)];
  removeOptimisticTurn(ctx.optimisticId, ctx.conversationId);
  restoreTurnDraft(ctx.content, ctx.clientRequestId);
  syncDraftToSlot(projects ? projects.slotKey(ctx.projectId, ctx.conversationId) : "");
  error.value = "";
  notice.value = "已放弃上一轮；再次发送将使用新的请求号。";
}

async function sendPerTurn(text: string) {
  const pid = projectId.value;
  const store = projects;
  if (pid === null || !store) return;
  // per_turn 离线：拒绝，不进入 BM25、分体协议、旧五入口或离线写队列。
  if (offline.value) {
    error.value = "当前已离线：按轮发送需要联网。草稿与已选资料已保留。";
    return;
  }
  const pending = currentTurnPending.value;
  if (pending?.unknown) {
    if (pending.projectId === pid && pending.conversationId === currentId.value && pending.content === text) {
      await retryUnknownTurn();
      return;
    }
    error.value = "上一轮结果尚未确认：请先「按原请求号对账」或「放弃本轮」，再提交新的问题。";
    return;
  }
  if (turnRefreshPanel.value) {
    error.value = "项目资料版本已变化，请先在上方确认处理方式后再发送。";
    return;
  }
  // 标记只在它所属项目的上下文里拦发送；刚切回项目时由 readyRevision 重新载入并作废旧标记
  if (store.refreshRequired && store.dataProjectId === pid) {
    error.value = "项目资料版本已变化，请先确认刷新结果后再发送。";
    await openTurnRefresh(lastRefreshCode, {
      projectId: pid,
      conversationId: currentId.value,
      sources: store.turnSources(pid, currentId.value),
    });
    return;
  }

  const snapshot = ++sendToken;
  const token = viewToken;
  const epoch = turnWorkspaceEpoch;
  let originSlot = store.slotKey(pid, currentId.value);
  sending.value = true;
  turnSending.value = true;
  error.value = "";
  notice.value = "";
  const optimistic: Message = {
    id: nextOptimisticId--,
    role: "user",
    content: text,
    answer_status: null,
    reason_code: "",
    created_at: new Date().toISOString(),
    citations: [],
    feedback: null,
  };
  messages.value.push(optimistic);
  newMessageIds.value = [optimistic.id];
  draft.value = "";
  syncDraftToSlot(originSlot);
  await nextTick();
  scrollToBottom(true);

  let ctx: TurnPending | null = null;
  let restored = false;
  const viewIsOurs = () =>
    token === viewToken && snapshot === sendToken && epoch === turnWorkspaceEpoch && projectId.value === pid;
  /** 把尚未发出的正文退回发起会话：视图仍在原处时回填输入框，否则只写回该会话槽。 */
  const restoreSubmitted = () => {
    if (restored || epoch !== turnWorkspaceEpoch) return;
    restored = true;
    if (viewIsOurs() || boundSlot === originSlot) {
      restoreTurnDraft(text);
      syncDraftToSlot(originSlot);
    } else {
      // 视图已切走：不覆盖当前输入框，正文退回发起会话槽
      restoreDraftIntoSlot(originSlot, text, `pre-${snapshot}`);
    }
  };
  /** POST /turns 尚未发出就被导航或代次变化中止：移除乐观消息，正文绝不静默丢失。 */
  const abortBeforePost = () => {
    removeOptimisticTurn(optimistic.id, currentId.value ?? -1);
    restoreSubmitted();
  };
  try {
    let convId = currentId.value;
    const stillLive = () => token === viewToken && snapshot === sendToken && epoch === turnWorkspaceEpoch;
    if (convId === null) {
      holdDraftSlot = true;
      try {
        convId = await ensureProjectConversation(text, stillLive, originSlot);
        await nextTick();
      } finally {
        holdDraftSlot = false;
      }
      // 会话已建：发起槽随之改为真实会话槽，之后被中止时正文退回这里
      if (epoch === turnWorkspaceEpoch) originSlot = store.slotKey(pid, convId);
      if (stillLive()) syncDraftToSlot(originSlot);
      else reclaimDraftSlot();
    }
    if (!stillLive()) {
      // POST /turns 尚未发出就被导航或代次变化中止：正文必须退回原槽，绝不静默丢失
      abortBeforePost();
      return;
    }
    // 等待项目默认写入完成，再校验 revision 与最终清单
    await store.sourcesSettled();
    const revision = await store.readyRevision(pid);
    if (!stillLive()) {
      abortBeforePost();
      return;
    }
    const conflicts = store.versionConflicts(pid, convId);
    if (conflicts.length) {
      const first = conflicts[0];
      throw new TurnRefusal(
        `「${first.title}」同时选中了多个版本（${first.candidates.map((c) => `v${c.version}`).join("、")}），请在输入框下方明确选择要用的版本。草稿已保留。`,
      );
    }
    const sources = store.turnSources(pid, convId);
    if (!sources.length) {
      throw new TurnRefusal("本轮还没有可用资料：请先在输入框下方添加资料，或关闭「仅用所选资料」。草稿已保留。");
    }
    if (sources.length > 100) {
      throw new TurnRefusal("本轮所选资料超过 100 项上限，请减少后再发送。草稿已保留。");
    }
    ctx = {
      projectId: pid,
      conversationId: convId,
      content: text,
      clientRequestId: newTurnRequestId(),
      optimisticId: optimistic.id,
      sources,
      expectedRevision: revision,
      unknown: false,
      workspaceEpoch: epoch,
    };
    turnPendingBySlot.value = { ...turnPendingBySlot.value, [pendingKey(pid, convId)]: ctx };
    await postTurn(ctx, snapshot, token);
  } catch (err) {
    if (ctx) {
      await handleTurnFailure(ctx, err);
    } else {
      // 发送前置失败（创建会话、revision、最终清单）：没有产生请求号，正文必须退回
      removeOptimisticTurn(optimistic.id, currentId.value ?? -1);
      const ours = viewIsOurs();
      if (!ours) reclaimDraftSlot();
      restoreSubmitted();
      if (ours) {
        error.value = isNetworkError(err) ? "网络已断开，未发送，草稿已保留" : turnFailureMessage(err);
      }
    }
  } finally {
    if (snapshot === sendToken) {
      sending.value = false;
      turnSending.value = false;
    }
  }
}

async function send() {
  const text = draft.value.trim();
  if (!text || sending.value) return;
  notice.value = "";

  // 先确定模式，再决定离线路径（§7.3）
  const sendProject = projectId.value;
  const sendConversation = currentId.value;
  const sendViewToken = viewToken;
  const sendPath = routeViewKey();
  const mode = await resolveSendMode();
  if (sending.value) return;
  // 判定期间用户切了会话或项目：本次提交作废，草稿留在原槽，不发送到别的会话
  if (
    viewToken !== sendViewToken ||
    projectId.value !== sendProject ||
    currentId.value !== sendConversation ||
    routeViewKey() !== sendPath
  ) {
    error.value = "会话已切换，本轮未发送，草稿已保留在原会话。";
    return;
  }
  if (mode === "unknown") {
    error.value = "无法确认会话模式，本轮未发送，草稿已保留。请稍后重试。";
    return;
  }
  if (mode === "per_turn") {
    await sendPerTurn(text);
    return;
  }

  if (offline.value) {
    if (isDesktop.value && scope.value !== "study") {
      const snapshot = ++sendToken;
      await sendOfflineLocalAnswer(text, snapshot);
      return;
    }
    error.value =
      scope.value === "study"
        ? "当前已离线，AI 学习操作需联网使用"
        : "当前已离线，请联网后再发送提问";
    return;
  }

  // D7：personal 下明确提示不支持云端本机网关分体协议
  if (isDesktopLocalGatewayMode.value && scope.value === "personal") {
    error.value =
      "当前为本机网关模式，个人资料暂不支持云端分体检索协议；请在 AI 设置中切换 BYOK/演示模型，或使用学习资料离线检索。";
    return;
  }

  // P2-4：若上一轮 commit 仍处于对账或 unknown/pending，严禁无条件换新 client_request_id：
  // - 同文重发：路由至 retryUnknownPending()，严格沿用原 client_request_id；
  // - 新问题：显式阻断并提示“上一轮尚未确认同步”，须由用户点击「放弃草稿」显式确认后才分配新 ID。
  if (reconcilingState.value === "reconciling") {
    error.value = "上一轮正在与云端对账确认同步，请等待对账完成";
    return;
  }
  if (reconcilingState.value === "unknown_pending" && reconcileContext.value) {
    const ctx = reconcileContext.value;
    if (text === ctx.content && (currentId.value === null || currentId.value === ctx.convId)) {
      draft.value = "";
      await retryUnknownPending();
      return;
    }
    error.value =
      "上一轮尚未确认同步，请先点击「点击重试」完成同步或点击「放弃草稿」确认放弃后再提交新问题。";
    return;
  }

  const snapshot = ++sendToken;
  if (scope.value === "study") {
    await runAgent(text);
    return;
  }

  const targetScope = scope.value;
  const requestId = newRequestId("msg");
  sending.value = true;
  pendingRequestId.value = requestId;
  pendingConversationId.value = null;
  error.value = "";
  const optimistic: Message = {
    id: nextOptimisticId--,
    role: "user",
    content: text,
    answer_status: null,
    reason_code: "",
    created_at: new Date().toISOString(),
    citations: [],
    feedback: null,
  };
  messages.value.push(optimistic);
  newMessageIds.value = [optimistic.id];
  draft.value = "";
  await nextTick();
  scrollToBottom(true);

  try {
    const convId = await ensureConversation(targetScope);
    if (snapshot === sendToken) {
      pendingConversationId.value = convId;
    }
    if (isDesktopLocalGatewayMode.value && targetScope === "campus") {
      await executeSplitLocalGateway(convId, text, requestId, optimistic.id, snapshot);
      return;
    }
    const data = await api<{ user: Message | null; assistant: Message }>(convPath(convId, "/messages"), {
      method: "POST",
      body: { content: text, client_request_id: requestId },
    });
    if (snapshot === sendToken) {
      applyMessageResponse(convId, data, optimistic.id);
      await nextTick();
      scrollToBottom();
      void loadConversations();
    }
  } catch (err) {
    if (snapshot === sendToken) {
      streamingDraft.value = "";
      messages.value = messages.value.filter((m) => m.id !== optimistic.id);
      draft.value = text;
      error.value = isNetworkError(err) ? "网络已断开，未发送草稿已保留" : (err as ApiError).message;
    }
  } finally {
    if (snapshot === sendToken) {
      sending.value = false;
      pendingRequestId.value = null;
      pendingConversationId.value = null;
    }
  }
}

async function refreshCompareMessages(ctx: ReaskContext): Promise<boolean> {
  if (!isCompareContextStillValid(ctx)) return false;
  reaskBusy.value = true;
  compareState.value = {
    context: ctx,
    phase: "refreshing",
    oldMessage: null,
    newMessage: null,
    error: "",
  };
  try {
    const fresh = await api<{ items: Message[] }>(convPath(ctx.conversationId, "/messages"));
    if (!isCompareContextStillValid(ctx)) return false;
    messages.value = fresh.items;
    newMessageIds.value = [];
    const oldMsg =
      fresh.items.find((m) => m.role === "assistant" && m.id === ctx.originalAssistantId) ?? null;
    const newMsg =
      fresh.items.find((m) => m.role === "assistant" && m.request_id === ctx.newRequestId) ?? null;
    if (!oldMsg || !newMsg) {
      compareState.value = {
        context: ctx,
        phase: "refresh_failed",
        oldMessage: null,
        newMessage: null,
        error: "暂未在会话历史中匹配到完整终态，请重新读取。",
      };
      return false;
    }
    compareState.value = {
      context: ctx,
      phase: "ready",
      oldMessage: oldMsg,
      newMessage: newMsg,
      error: "",
    };
    await nextTick();
    scrollToBottom();
    return true;
  } catch (err) {
    if (!isCompareContextStillValid(ctx)) return false;
    compareState.value = {
      context: ctx,
      phase: "refresh_failed",
      oldMessage: null,
      newMessage: null,
      error: (err as ApiError)?.message || "刷新会话投影失败，请重新读取。",
    };
    return false;
  } finally {
    if (isCompareContextStillValid(ctx)) {
      reaskBusy.value = false;
    }
  }
}

async function executeReaskRequest(ctx: ReaskContext, isReconcileRetry = false) {
  if (!isCompareContextStillValid(ctx)) return;
  const snapshot = ++sendToken;
  sending.value = true;
  reaskBusy.value = true;
  pendingRequestId.value = ctx.newRequestId;
  pendingConversationId.value = ctx.conversationId;
  error.value = "";
  compareState.value = {
    context: ctx,
    phase: "sending",
    oldMessage: null,
    newMessage: null,
    error: "",
  };

  let optimisticId: number | undefined;
  if (!isReconcileRetry) {
    const optimistic: Message = {
      id: nextOptimisticId--,
      role: "user",
      request_id: ctx.newRequestId,
      content: ctx.originalQuestion,
      answer_status: null,
      reason_code: "",
      created_at: new Date().toISOString(),
      citations: [],
      feedback: null,
    };
    messages.value.push(optimistic);
    newMessageIds.value = [optimistic.id];
    optimisticId = optimistic.id;
    await nextTick();
    scrollToBottom(true);
  }

  let persisted = false;
  try {
    if (isDesktopLocalGatewayMode.value) {
      await executeSplitLocalGateway(
        ctx.conversationId,
        ctx.originalQuestion,
        ctx.newRequestId,
        optimisticId ?? nextOptimisticId--,
        snapshot,
      );
      if (!isCompareContextStillValid(ctx) || snapshot !== sendToken) return;
      if (reconcilingState.value !== "idle") {
        compareState.value = {
          context: ctx,
          phase: "reconcile_needed",
          oldMessage: null,
          newMessage: null,
          error: "本次复问尚未确认同步，请使用同一请求号重试对账。",
        };
        return;
      }
      persisted = true;
    } else {
      const data = await api<{ user: Message | null; assistant: Message }>(
        convPath(ctx.conversationId, "/messages"),
        {
          method: "POST",
          body: { content: ctx.originalQuestion, client_request_id: ctx.newRequestId },
        },
      );
      if (!isCompareContextStillValid(ctx) || snapshot !== sendToken) return;
      applyMessageResponse(ctx.conversationId, data, optimisticId);
      void loadConversations();
      persisted = true;
    }
  } catch (err) {
    if (!isCompareContextStillValid(ctx) || snapshot !== sendToken) return;
    const isDroppedResponse =
      isNetworkError(err) ||
      (err instanceof ApiError && (err.status === 0 || err.status === 502 || err.status === 503 || err.status === 504));
    if (isDroppedResponse) {
      compareState.value = {
        context: ctx,
        phase: "reconcile_needed",
        oldMessage: null,
        newMessage: null,
        error: "网络中断或响应丢失，请按同一请求号对账确认（不会分配新请求号）。",
      };
      return;
    }
    if (optimisticId !== undefined) {
      messages.value = messages.value.filter((m) => m.id !== optimisticId);
    }
    error.value = (err as ApiError)?.message || "复问失败";
    compareState.value = null;
    return;
  } finally {
    if (snapshot === sendToken) {
      sending.value = false;
      pendingRequestId.value = null;
      pendingConversationId.value = null;
    }
    if (isCompareContextStillValid(ctx)) {
      reaskBusy.value = false;
    }
  }

  if (persisted && isCompareContextStillValid(ctx)) {
    await refreshCompareMessages(ctx);
  }
}

async function reaskAndCompare(origMsg: Message) {
  if (!canReaskCompare(origMsg)) return;
  const questionText = findOriginalQuestion(origMsg);
  if (!questionText || currentId.value === null) return;
  const stamp = currentWorkspaceStamp();
  const token = ++compareToken;
  const ctx: ReaskContext = {
    compareToken: token,
    workspaceId: stamp.workspaceId,
    workspaceGeneration: stamp.workspaceGeneration,
    profileGen: stamp.profileGen,
    conversationId: currentId.value,
    originalAssistantId: origMsg.id,
    originalQuestion: questionText,
    newRequestId: generateFreshReaskRequestId(origMsg.request_id),
  };
  await executeReaskRequest(ctx, false);
}

async function reconcileReaskCompare() {
  const current = compareState.value;
  if (!current || sending.value || reaskBusy.value) return;
  const ctx = current.context;
  if (!isCompareContextStillValid(ctx)) return;
  if (reconcileContext.value && reconcileContext.value.clientRequestId === ctx.newRequestId) {
    await retryUnknownPending();
    return;
  }
  reaskBusy.value = true;
  compareState.value = {
    context: ctx,
    phase: "refreshing",
    oldMessage: null,
    newMessage: null,
    error: "",
  };
  try {
    const fresh = await api<{ items: Message[] }>(convPath(ctx.conversationId, "/messages"));
    if (!isCompareContextStillValid(ctx)) return;
    const foundNew = fresh.items.find(
      (m) => m.role === "assistant" && m.request_id === ctx.newRequestId,
    );
    if (foundNew) {
      messages.value = fresh.items;
      const oldMsg =
        fresh.items.find((m) => m.role === "assistant" && m.id === ctx.originalAssistantId) ?? null;
      compareState.value = oldMsg
        ? { context: ctx, phase: "ready", oldMessage: oldMsg, newMessage: foundNew, error: "" }
        : {
            context: ctx,
            phase: "refresh_failed",
            oldMessage: null,
            newMessage: null,
            error: "未找到原回答记录，请重新读取。",
          };
      return;
    }
  } catch {
    if (!isCompareContextStillValid(ctx)) return;
  } finally {
    if (isCompareContextStillValid(ctx)) {
      reaskBusy.value = false;
    }
  }
  await executeReaskRequest(ctx, true);
}

async function cancelPending() {
  if (cancelling.value) return;
  if (activeGatewayAbort || activeGatewayRequestId.value) {
    cancelling.value = true;
    try {
      abortActiveGatewayStream();
      streamingDraft.value = "";
      sendToken += 1;
      sending.value = false;
      pendingRequestId.value = null;
      pendingConversationId.value = null;
    } finally {
      cancelling.value = false;
    }
    return;
  }
  if (!pendingRequestId.value || pendingConversationId.value === null) return;
  const cancelToken = sendToken;
  const cancelConvId = pendingConversationId.value;
  const cancelRequestId = pendingRequestId.value;
  cancelling.value = true;
  try {
    const data = await api<{ user: Message | null; assistant: Message }>(
      convPath(cancelConvId, "/messages/cancel"),
      {
        method: "POST",
        body: { request_id: cancelRequestId },
      },
    );
    applyMessageResponse(cancelConvId, data);
    if (sendToken === cancelToken) {
      sending.value = false;
      pendingRequestId.value = null;
      pendingConversationId.value = null;
      sendToken = sendToken + 1;
    }
    await nextTick();
    scrollToBottom();
    void loadConversations();
    const activeCompare = compareState.value?.context;
    if (
      activeCompare &&
      activeCompare.newRequestId === cancelRequestId &&
      isCompareContextStillValid(activeCompare)
    ) {
      await refreshCompareMessages(activeCompare);
    }
  } catch (err) {
    error.value = (err as ApiError).message || "取消失败";
  } finally {
    cancelling.value = false;
  }
}

async function runAgent(text: string) {
  if (offline.value) {
    error.value = "当前已离线，AI 学习操作需联网使用";
    return;
  }
  sending.value = true;
  error.value = "";
  draft.value = "";
  // O-002：只有已验证的项目会话才显式带 project_id 并绑定会话；未绑定会话的旧 run 不带项目参数。
  const boundProjectId =
    projectId.value !== null && currentId.value !== null && currentConversation.value !== null
      ? projectId.value
      : null;
  try {
    const data = await api<{
      run: { id: number | null; reply: string; tools: string[]; rounds: number };
      action: AgentAction | null;
      clarify?: AgentClarify | null;
    }>(withProjectQuery("/agent/runs", boundProjectId), {
      method: "POST",
      body: boundProjectId === null ? { message: text } : { message: text, conversation_id: currentId.value },
    });
    agentRuns.value.push({
      projectId: boundProjectId,
      message: text,
      reply: data.run.reply,
      tools: data.run.tools,
      rounds: data.run.rounds,
      action: data.action,
      clarify: data.clarify ?? null,
    });
    await nextTick();
    scrollToBottom(true);
  } catch (err) {
    error.value = (err as ApiError).message;
    draft.value = text;
  } finally {
    sending.value = false;
  }
}

function onKeydown(event: KeyboardEvent) {
  if (event.key !== "Enter" || event.shiftKey) return;
  if (composing.value) return;
  event.preventDefault();
  send();
}

/** 办事入口直接发送；若当前不在校园问答，先切回并清空当前会话上下文。 */
function askService(question: string) {
  if (sending.value || offline.value) return;
  if (scope.value !== "campus") {
    scope.value = "campus";
    currentId.value = null;
    messages.value = [];
    agentRuns.value = [];
    void router.replace(homeRoute());
  }
  draft.value = question;
  void send();
}

let sourceTrigger: HTMLElement | null = null;

/** 引用编号可以是数字或 `s-{turn_id}-{citation_no}` 字符串；非法编号不打开面板。 */
async function openSource(rawId: string | number) {
  const citationId = normalizeCitationId(rawId);
  if (!citationId) return;
  // 记住首次打开面板的触发控件：Esc/关闭时把焦点还回去（换源不覆盖）
  if (sourceCitation.value === null && !panel && document.activeElement instanceof HTMLElement) {
    sourceTrigger = document.activeElement;
  }
  if (!panel) sourceCitation.value = citationId;
  await router.replace({ query: { ...route.query, citation: citationId } });
}

function openCitation(message: Message, no: number) {
  const citation = message.citations.find((item) => item.citation_no === no);
  if (citation) void openSource(citation.citation_id);
}

async function closeSource() {
  sourceCitation.value = null;
  const query = { ...route.query };
  delete query.citation;
  await router.replace({ query });
  const target = sourceTrigger;
  sourceTrigger = null;
  if (target && document.contains(target)) target.focus({ preventScroll: true });
}

async function copyMessage(message: Message) {
  if (!message.content || isMessageMasked(message)) return;
  await navigator.clipboard.writeText(message.content);
  ElMessage.success("已复制回答");
}

async function rate(message: Message, rating: "up" | "down") {
  if (rating === "down") {
    feedbackOpen.value = message.id;
    return;
  }
  try {
    const res = await api<{ ok?: boolean; feedback?: { id: number; rating: string; status: string } }>(
      withProjectQuery(`/messages/${message.id}/feedback`, projectId.value),
      { method: "POST", body: { rating } },
    );
    message.feedback = {
      rating: res?.feedback?.rating || rating,
      issue_type: "",
      status: res?.feedback?.status || "pending",
    };
    ElMessage.success("反馈已提交");
  } catch (err) {
    ElMessage.error((err as ApiError).message);
  }
}

async function submitDownFeedback(message: Message) {
  try {
    const res = await api<{ ok?: boolean; feedback?: { id: number; rating: string; status: string } }>(
      withProjectQuery(`/messages/${message.id}/feedback`, projectId.value),
      {
        method: "POST",
        body: { rating: "down", issue_type: feedbackType.value, comment: feedbackComment.value },
      },
    );
    message.feedback = {
      rating: res?.feedback?.rating || "down",
      issue_type: feedbackType.value,
      status: res?.feedback?.status || "pending",
    };
    feedbackOpen.value = null;
    feedbackComment.value = "";
    ElMessage.success("反馈已提交");
  } catch (err) {
    ElMessage.error((err as ApiError).message);
  }
}

async function rename(item: Conversation) {
  const next = window.prompt("重命名会话", item.title);
  if (!next || next === item.title) return;
  await api(convPath(item.id), { method: "PATCH", body: { title: next } });
  item.title = next;
}

async function remove(item: Conversation) {
  if (!window.confirm(`删除会话「${item.title}」？`)) return;
  await api(convPath(item.id), { method: "DELETE" });
  conversations.value = conversations.value.filter((c) => c.id !== item.id);
  if (currentId.value === item.id) newConversation();
}

function onAgentResolved(run: AgentRunView, action: AgentAction) {
  run.action = action;
  run.clarify = null;
  void loadConversations();
}

function onAgentCancelled(run: AgentRunView, action: AgentAction) {
  run.action = action;
  run.clarify = null;
}

/** 候选只在用户点选后才生效：不预先选中，也不用默认项。 */
function onClarifyChoose(run: AgentRunView, candidate: AgentClarifyCandidate) {
  if (sending.value) return;
  run.clarify = null; // 收起旧候选，避免同一张卡片被重复点选
  void runAgent(`${run.message} ${candidate.title}`);
}

/** 同项目内切换会话：作废在途的逐轮请求（迟到响应只按槽记录），不阻塞新会话。 */
function invalidateTurnInFlight() {
  if (!turnSending.value) return;
  sendToken += 1;
  sending.value = false;
  turnSending.value = false;
}

function resetForProjectSwitch() {
  viewToken += 1;
  sendToken += 1;
  resetCompareState();
  clearReconcileTimer();
  abortActiveGatewayStream();
  reconcilingState.value = "idle";
  reconcileContext.value = null;
  streamingDraft.value = "";
  sending.value = false;
  cancelling.value = false;
  pendingRequestId.value = null;
  pendingConversationId.value = null;
  currentId.value = null;
  messages.value = [];
  newMessageIds.value = [];
  agentRuns.value = [];
  offlineMemoryAnswers.value = [];
  conversations.value = [];
  error.value = "";
  notice.value = "";
  listError.value = "";
  sourceCitation.value = null;
  loading.value = false;
  turnSending.value = false;
  // 切项目：旧项目的刷新面板作废，回到旧项目时由服务端重新裁决，不留旧面板
  turnRefreshBySlot.value = {};
  turnRefreshSeq += 1;
}

watch(
  () => [route.params.projectId, route.params.id] as const,
  async ([rawProject, rawId], prev) => {
    const projectChanged = String(rawProject ?? "") !== String(prev?.[0] ?? "");
    const id = rawId ? Number(rawId) : null;
    if (projectChanged) {
      // 切项目：旧项目的在途请求全部作废，草稿保留在输入框
      resetForProjectSwitch();
      if (!offline.value) await loadConversations();
    }
    if (id) {
      if (id !== currentId.value) {
        resetCompareState();
        invalidateTurnInFlight();
        // 切会话：旧会话的迟到消息响应不得写入新会话视图（§7.2）
        viewToken += 1;
        currentId.value = id;
        await loadMessages(id);
      }
    } else if (!projectChanged) {
      resetCompareState();
      invalidateTurnInFlight();
      viewToken += 1;
      // 离开会话回到「新会话」：换新的唯一临时槽，不复用上一个新会话的选择
      if (prev?.[1] && projects && projectId.value !== null) projects.beginNewConversation(projectId.value);
      currentId.value = null;
      messages.value = [];
    }
  },
);

/* 草稿按槽保存：项目 / 会话 / 工作区 / 代次变化时，旧槽存当前输入，新槽取回自己的草稿 */
let boundSlot = "";
/** 发送期间创建会话时只换绑槽位，不回填草稿：发送期间新输入的内容必须保留。 */
let holdDraftSlot = false;
watch(
  () =>
    [
      projectId.value,
      currentId.value,
      auth.value?.workspaceId,
      auth.value?.generation,
      projects?.slotEpoch,
    ] as const,
  () => {
    if (!projects || projectId.value === null) {
      if (boundSlot) projects?.setDraftFor(boundSlot, draft.value);
      boundSlot = "";
      return;
    }
    const next = projects.slotKey(projectId.value, currentId.value);
    if (next === boundSlot) return;
    if (holdDraftSlot) {
      boundSlot = next;
      return;
    }
    if (boundSlot) projects.setDraftFor(boundSlot, draft.value);
    boundSlot = next;
    draft.value = projects.draftFor(next);
  },
);

watch(
  () => [auth.value?.workspaceId, auth.value?.generation] as const,
  () => {
    resetCompareState();
    // 工作区或代次变化：逐轮在途、待对账与刷新面板全部作废；旧代次的迟到响应一律丢弃（§7.2）
    turnWorkspaceEpoch += 1;
    turnPendingBySlot.value = {};
    turnRefreshBySlot.value = {};
    turnRefreshSeq += 1;
    keptChoicesByProject.clear();
    keptFixedVersions.clear();
    turnSending.value = false;
    sending.value = false;
    sendToken += 1;
    streamingDraft.value = "";
    messages.value = [];
    newMessageIds.value = [];
    pendingRequestId.value = null;
    pendingConversationId.value = null;
    error.value = "";
    notice.value = "";
  },
);

// 画像代次（切院系/切年级）只影响复问对比：不作废在途逐轮，避免无关操作丢失已提交正文
watch(
  () => auth.value?.profileGen,
  () => {
    resetCompareState();
  },
);

watch(
  () => route.query.citation,
  (value) => {
    if (panel) return;
    sourceCitation.value = normalizeCitationId(firstQueryValue(value)) || null;
  },
);

watch(
  () => isOnlineRef.value,
  (onlineNow, prevOnline) => {
    if (onlineNow && prevOnline === false) {
      error.value = "";
      try {
        ElMessage.info("网络已恢复，可点击发送继续提问");
      } catch {
        /* ignore */
      }
    }
  },
);

onBeforeUnmount(() => {
  unmounted = true;
  viewToken += 1;
  resetCompareState();
  clearReconcileTimer();
  abortActiveGatewayStream();
  unlistenFocusAssistant?.();
  unlistenFocusAssistant = null;
});

onMounted(async () => {
  attachNetworkListeners();
  if (isDesktop.value) {
    unlistenFocusAssistant = await listenFocusAssistant(() => {
      void nextTick(() => composerInputRef.value?.focus());
    });
  }
  if (offline.value) {
    return;
  }
  await Promise.all([loadConversations(), loadDesktopLlmSettings()]);
  if (projects && projectId.value !== null && projects.dataProjectId !== projectId.value) {
    await projects.loadProjectData(projectId.value);
  }
  if (route.params.id) {
    const id = Number(route.params.id);
    currentId.value = id;
    await loadMessages(id);
  }
  if (
    route.query.scope &&
    ["campus", "personal", "study"].includes(String(route.query.scope)) &&
    !(isProjectMode.value && route.query.scope === "study")
  ) {
    scope.value = route.query.scope as Scope;
  }
  if (!panel && route.query.citation) {
    sourceCitation.value = normalizeCitationId(firstQueryValue(route.query.citation)) || null;
  }
  // 问 AI 交接：/assistant?q=… 预填输入框，由学生确认发送
  const handoff = route.query.q;
  if (typeof handoff === "string" && handoff.trim()) {
    draft.value = handoff;
  }
});
</script>

<template>
  <div class="assistant" :class="{ 'is-project': isProjectMode }">
    <div class="assistant__inner" :class="{ 'with-source': sourceCitation }">
      <!-- 会话侧栏 -->
      <aside v-if="!isProjectMode" class="conv-list">
        <button class="btn btn-primary btn-sm new-btn" type="button" @click="newConversation">
          <Plus :size="13" /> 新建会话
        </button>
        <div class="conv-scroll">
          <p v-if="listError" class="fine-print">{{ listError }}</p>
          <p v-if="!conversations.length" class="caption empty-hint">还没有会话记录</p>
          <div
            v-for="item in conversations"
            :key="item.id"
            class="conv-item"
            :class="{ active: item.id === currentId }"
          >
            <button class="conv-main" type="button" @click="openConversation(item)">
              <span class="conv-title">{{ item.title }}</span>
              <span class="conv-meta">
                <span>{{ scopeLabels[item.scope as Scope] }}</span>
                <span>{{ formatDateTime(item.last_message_at) }}</span>
              </span>
            </button>
            <button class="conv-del" type="button" aria-label="删除会话" @click="remove(item)">
              <Trash2 :size="12" />
            </button>
          </div>
        </div>
        <button v-if="currentConversation" class="rename" type="button" @click="rename(currentConversation)">
          重命名当前会话
        </button>
      </aside>

      <!-- 主区 -->
      <section class="workspace" :class="{ 'is-empty': isProjectEmpty }">
        <header class="workspace-head">
          <SlidingSegmented v-model="scopeModel" :options="visibleScopeOptions" label="提问范围" />
          <div class="row wrap">
            <RouterLink
              to="/settings/ai"
              class="tag"
              :class="activeModelBadge.isMock ? 'tag-warning' : 'tag-blue'"
              data-testid="assistant-model-badge"
              title="点击前往模型与密钥设置"
            >
              {{ activeModelBadge.label }}
            </RouterLink>
            <span class="tag" :class="scope === 'study' ? 'tag-warning' : 'tag-blue'">
              {{ scope === "study" ? "草案需确认后写入" : "回答附已发布来源" }}
            </span>
          </div>
        </header>

        <div v-if="offline" class="assistant-offline-banner" role="alert" data-testid="assistant-offline-banner">
          <span v-if="isProjectMode">
            当前已离线：项目按轮发送需要联网，不会进入本地检索或离线队列；草稿与已选资料已保留。
          </span>
          <span v-else-if="isDesktop">
            离线模式：已启用本地 BM25 与仅内存本机模型临时回答（不入同步队列、无云端检索票据）；学习操作需联网。
          </span>
          <span v-else>
            当前已离线，AI 问答需联网使用；未发送草稿已保留，也可前往学习资料离线检索原文。
          </span>
          <RouterLink to="/library" class="assistant-offline-link">离线搜原文</RouterLink>
        </div>

        <div
          v-if="!offline && isDesktopLocalGatewayMode && scope === 'personal'"
          class="assistant-offline-banner"
          role="status"
          data-testid="local-gateway-personal-notice"
        >
          <span>本机网关模式仅支持「校园问答」云端分体检索协议；个人资料请切换 BYOK/演示模型，或前往学习资料本地检索。</span>
          <RouterLink to="/settings/ai" class="assistant-offline-link">切换模型模式</RouterLink>
        </div>

        <div ref="scrollBox" class="conversation" @scroll="scrollToBottom()">
          <div v-if="scope === 'study'" class="agent-area">
            <div class="agent-intro">
              <h1 class="display-md" data-page-title>把目标拆成今天能做的事。</h1>
              <p class="lead">
                描述目标、截止日期与每天可用时间，我会生成计划草案。只有你确认后才会写入计划与任务。
              </p>
              <div class="agent-examples">
                <button type="button" class="chip" @click="draft = '帮我制定一个两周的数据结构复习计划，每天 90 分钟'">
                  两周复习计划
                </button>
                <button type="button" class="chip" @click="draft = '把明天的任务推迟到后天'">调整任务日期</button>
              </div>
            </div>

            <div v-for="(run, index) in agentRuns" :key="index" class="agent-run">
              <div class="agent-reply">
                <p class="role-label">助手</p>
                <p class="reply-text">{{ run.reply }}</p>
                <p class="caption">
                  工具：{{ run.tools.join(" · ") }} · 调用轮次 {{ run.rounds }}/5
                </p>
              </div>
              <AgentPreview
                v-if="run.action || run.clarify"
                :action="run.action"
                :clarify="run.clarify"
                :project-id="run.projectId"
                @resolved="onAgentResolved(run, $event)"
                @cancel="onAgentCancelled(run, $event)"
                @choose="onClarifyChoose(run, $event)"
              />
            </div>

            <p v-if="!agentRuns.length" class="fine-print agent-note">
              学习操作不会读取其他人的计划或资料；首版不支持删除资料、发帖或访问教务系统。
            </p>
          </div>

          <div v-else class="messages">
            <h1 v-if="messages.length || loading" class="sr-only" data-page-title tabindex="-1">
              {{ currentConversation?.title || "助手" }}
            </h1>
            <h1 v-else-if="isProjectMode" class="sr-only" data-page-title tabindex="-1">{{ projectTitle }}</h1>
            <div v-if="!messages.length && !loading && !isProjectMode" class="welcome">
              <p class="eyebrow">{{ scope === "campus" ? "校园公开知识" : "我的学习资料" }}</p>
              <h1 class="display-md" data-page-title>
                {{ scope === "campus" ? "问一条规定，先看依据。" : "围绕自己的资料提问。" }}
              </h1>
              <p class="lead">
                {{
                  scope === "campus"
                    ? "回答只使用管理员审核并发布的校园资料，并附版本、适用范围与原文定位。没有依据时会明确说明。"
                    : "个人资料仅你可检索。若资料里没有依据，我不会根据常识补全。"
                }}
              </p>
              <div v-if="scope === 'campus'" class="service-block">
                <p class="caption">校园办事 · 点一下直接问（依据《校园办事指南》）</p>
                <div class="service-grid">
                  <button
                    v-for="item in servicePrompts"
                    :key="item.label"
                    class="service-chip"
                    type="button"
                    :disabled="offline"
                    :aria-label="`询问${item.label}怎么办理`"
                    @click="askService(item.question)"
                  >
                    <component :is="item.icon" :size="13" />
                    <span>{{ item.label }}</span>
                  </button>
                </div>
              </div>
              <div v-if="scope === 'campus'" class="suggestions">
                <p class="caption">政策问题（基于已发布的演示资料）</p>
                <button v-for="q in suggestions" :key="q" class="suggestion" type="button" @click="draft = q">
                  {{ q }}
                </button>
              </div>
            </div>

            <div v-if="loading" class="stack-sm">
              <div class="skeleton" style="width: 60%" />
              <div class="skeleton" style="height: 90px" />
            </div>

            <article
              v-for="message in messages"
              :key="message.id"
              class="message"
              :class="[message.role, { 'is-new': newMessageIds.includes(message.id) }]"
            >
              <template v-if="message.role === 'user'">
                <p class="user-text">{{ message.content }}</p>
              </template>

              <template v-else>
                <div class="answer-head">
                  <span class="role-label">助手</span>
                  <span v-if="message.answer_status" class="tag" :class="{
                    'tag-success': message.answer_status === 'answered',
                    'tag-warning': message.answer_status === 'clarify' || message.answer_status === 'cancelled',
                    'tag-danger': message.answer_status === 'error',
                  }">
                    {{
                      message.answer_status === "answered"
                        ? "已回答"
                        : message.answer_status === "clarify"
                          ? "需要补充条件"
                          : message.answer_status === "refused"
                            ? "未找到依据"
                            : message.answer_status === "cancelled"
                              ? "已取消"
                              : "回答未完成"
                    }}
                  </span>
                  <span v-if="reasonLabel(message.reason_code)" class="tag" data-testid="reason-tag">{{ reasonLabel(message.reason_code) }}</span>
                </div>

                <p v-if="isMessageMasked(message)" class="compare-masked" data-testid="message-masked-notice">
                  原回答依据已失效
                </p>

                <div
                  v-else-if="!(message.answer_status === 'cancelled' && message.content === '')"
                  class="answer-body"
                  :class="{ muted: message.answer_status === 'refused' }"
                >
                  <template v-for="(block, bi) in renderBlocks(message.content)" :key="bi">
                    <p v-if="block.kind === 'paragraph'" class="ans-p">
                      <template v-for="(part, pi) in block.parts" :key="pi">
                        <button
                          v-if="part.type === 'cite'"
                          class="cite"
                          type="button"
                          :aria-label="`查看引用 ${part.no}`"
                          @click="openCitation(message, part.no)"
                        >
                          {{ part.no }}
                        </button>
                        <span v-else>{{ part.text }}</span>
                      </template>
                    </p>
                    <h4 v-else-if="block.kind === 'heading'" class="ans-h">{{ block.parts.map((p) => (p.type === "text" ? p.text : "")).join("") }}</h4>
                    <ul v-else class="ans-ul">
                      <li v-for="(item, ii) in block.items" :key="ii">
                        <template v-for="(part, pi) in item" :key="pi">
                          <button
                            v-if="part.type === 'cite'"
                            class="cite"
                            type="button"
                            :aria-label="`查看引用 ${part.no}`"
                            @click="openCitation(message, part.no)"
                          >
                            {{ part.no }}
                          </button>
                          <span v-else>{{ part.text }}</span>
                        </template>
                      </li>
                    </ul>
                  </template>
                </div>

                <div v-if="message.citations.length" class="citation-row">
                  <span class="caption">来源</span>
                  <template v-for="citation in message.citations" :key="String(citation.citation_id)">
                    <span
                      v-if="citation.accessible === false"
                      class="citation-chip citation-chip--blocked"
                      data-testid="citation-blocked-chip"
                    >
                      [{{ citation.citation_no }}] {{ citation.title }}{{ citeVersionLabel(citation) }}
                      <span class="citation-chip__invalid" data-testid="citation-invalid-badge">失效</span>
                    </span>
                    <button
                      v-else
                      class="citation-chip"
                      type="button"
                      @click="openSource(citation.citation_id)"
                    >
                      [{{ citation.citation_no }}] {{ citation.title }}
                      <span
                        v-if="isCitationInvalid(citation)"
                        class="citation-chip__invalid"
                        data-testid="citation-invalid-badge"
                      >
                        失效
                      </span>
                    </button>
                  </template>
                </div>

                <div v-if="ddlCluesFor(message).length" class="ddl-clue-bar" data-testid="assistant-ddl-clues">
                  <span class="caption">识别到日期线索（需你确认后才会写入 DDL）：</span>
                  <button
                    v-for="clue in ddlCluesFor(message)"
                    :key="`${clue.scheduledDate}:${clue.dueTime}:${clue.title}`"
                    class="btn btn-quiet btn-xs"
                    type="button"
                    :disabled="confirmedDdlKeys.has(`${clue.scheduledDate}:${clue.dueTime}:${clue.title}`)"
                    data-testid="assistant-ddl-clue-btn"
                    @click="openDdlConfirm(clue)"
                  >
                    {{
                      confirmedDdlKeys.has(`${clue.scheduledDate}:${clue.dueTime}:${clue.title}`)
                        ? `已加入：${clue.scheduledDate} ${clue.title}`
                        : `+ 设为 DDL：${clue.scheduledDate} ${clue.dueTime} · ${clue.title}`
                    }}
                  </button>
                </div>

                <div class="answer-actions">
                  <button
                    class="icon-btn"
                    type="button"
                    aria-label="复制回答"
                    :disabled="!message.content || isMessageMasked(message)"
                    @click="copyMessage(message)"
                  >
                    <Copy :size="14" />
                  </button>
                  <button
                    class="icon-btn"
                    type="button"
                    aria-label="回答有帮助"
                    :class="{ voted: message.feedback?.rating === 'up' }"
                    :disabled="isMessageMasked(message)"
                    @click="rate(message, 'up')"
                  >
                    <ThumbsUp :size="14" />
                  </button>
                  <button
                    class="icon-btn"
                    type="button"
                    aria-label="回答有问题"
                    :class="{ voted: message.feedback?.rating === 'down' }"
                    :disabled="isMessageMasked(message)"
                    @click="rate(message, 'down')"
                  >
                    <ThumbsDown :size="14" />
                  </button>
                  <button
                    v-if="canShowReaskCompare(message)"
                    class="btn btn-quiet btn-xs reask-btn"
                    type="button"
                    :disabled="!canReaskCompare(message)"
                    :data-testid="`reask-compare-btn-${message.id}`"
                    @click="reaskAndCompare(message)"
                  >
                    复问并对比
                  </button>
                  <span v-if="message.feedback" class="caption">反馈已提交</span>
                </div>

                <div v-if="feedbackOpen === message.id" class="feedback-box">
                  <p class="caption">问题类型</p>
                  <select v-model="feedbackType" class="select">
                    <option value="incorrect">内容错误</option>
                    <option value="outdated">资料过期</option>
                    <option value="irrelevant">与问题无关</option>
                    <option value="other">其他</option>
                  </select>
                  <textarea v-model="feedbackComment" class="textarea" rows="2" placeholder="补充说明（可选）" />
                  <div class="row">
                    <button class="btn btn-primary btn-sm" type="button" @click="submitDownFeedback(message)">提交</button>
                    <button class="btn btn-sm" type="button" @click="feedbackOpen = null">取消</button>
                  </div>
                </div>
              </template>
            </article>

            <article
              v-for="item in offlineMemoryAnswers"
              :key="item.id"
              class="message assistant offline-memory-card"
              data-testid="offline-memory-answer"
            >
              <p class="user-text">{{ item.question }}</p>
              <div class="answer-head">
                <span class="role-label">本机临时回答</span>
                <span class="tag tag-warning" data-testid="offline-answer-badge">
                  离线本机回答 · 未同步 · 无云端检索票据
                </span>
              </div>
              <div class="answer-body">
                <p class="ans-p">{{ item.content || (item.streaming ? "本机模型生成中…" : "") }}</p>
              </div>
              <div v-if="item.hits.length" class="citation-row">
                <span class="caption">本地 BM25 命中</span>
                <span v-for="(h, idx) in item.hits" :key="`${h.doc_id}-${h.paragraph_id}`" class="citation-chip">
                  [本地{{ idx + 1 }}] {{ h.doc_title }} · {{ h.locator_text }}
                </span>
              </div>
            </article>

            <article
              v-if="streamingDraft"
              class="message assistant"
              data-testid="local-gateway-streaming-draft"
            >
              <div class="answer-head">
                <span class="role-label">助手</span>
                <span class="tag tag-warning">生成中 · 待云端核验</span>
              </div>
              <div class="answer-body">
                <p class="ans-p">{{ streamingDraft }}</p>
              </div>
            </article>

            <div
              v-if="reconcilingState === 'reconciling'"
              class="pending"
              role="status"
              data-testid="split-reconciling-banner"
            >
              <span class="dot" /> 正在与云端对账确认同步结果（窗口内不会重复生成或提交）…
            </div>

            <div
              v-if="reconcilingState === 'unknown_pending'"
              class="assistant-offline-banner"
              role="alert"
              data-testid="split-unknown-pending-banner"
            >
              <span>未确认同步，可点击重试（将保持同一请求编号，避免重复入库）。</span>
              <div class="row">
                <button
                  type="button"
                  class="btn btn-primary btn-xs"
                  data-testid="split-retry-btn"
                  @click="retryUnknownPending"
                >
                  点击重试
                </button>
                <button
                  type="button"
                  class="btn btn-quiet btn-xs"
                  data-testid="split-abandon-btn"
                  @click="abandonReconcileContext"
                >
                  放弃草稿
                </button>
              </div>
            </div>

            <div
              v-if="turnUnknown"
              class="assistant-offline-banner"
              role="alert"
              data-testid="turn-unknown-banner"
            >
              <span>本轮结果尚未确认。重试会沿用原请求号与原内容对账，不会重复生成。</span>
              <div class="row">
                <button
                  type="button"
                  class="btn btn-primary btn-xs"
                  data-testid="turn-retry-btn"
                  :disabled="sending || offline"
                  @click="retryUnknownTurn"
                >
                  按原请求号对账
                </button>
                <button
                  type="button"
                  class="btn btn-quiet btn-xs"
                  data-testid="turn-abandon-btn"
                  :disabled="sending"
                  @click="abandonUnknownTurn"
                >
                  放弃本轮
                </button>
              </div>
            </div>

            <section
              v-if="turnRefreshPanel"
              class="compare-panel"
              aria-label="确认资料版本"
              data-testid="turn-refresh-panel"
            >
              <header class="compare-panel__head">
                <div>
                  <span class="role-label">资料版本已变化</span>
                  <p class="caption compare-panel__question">
                    {{
                      turnRefreshPanel.code === "SOURCE_UNAVAILABLE"
                        ? "所选资料的版本已变化。请逐项确认如何处理；未确认前不会发送。"
                        : "项目资料已被其他窗口修改。请逐项确认如何处理；未确认前不会发送。"
                    }}
                  </p>
                </div>
              </header>

              <p v-if="turnRefreshPanel.busy" class="caption" data-testid="turn-refresh-loading">
                正在重新读取项目资料与当前候选…
              </p>

              <p
                v-else-if="turnRefreshPanel.error"
                class="compare-alert"
                role="alert"
                data-testid="turn-refresh-error"
              >
                {{ turnRefreshPanel.error }}
              </p>

              <p
                v-else-if="!turnRefreshPanel.items.length"
                class="caption"
                data-testid="turn-refresh-empty"
              >
                没有需要处理的资料；确认后即可继续。
              </p>

              <ul v-else class="turn-refresh-list">
                <li
                  v-for="item in turnRefreshPanel.items"
                  :key="item.key"
                  class="turn-refresh-item"
                  :data-state="item.state"
                  :data-testid="`turn-refresh-item-${item.key}`"
                >
                  <div class="turn-refresh-main">
                    <b>{{ item.title }}</b>
                    <small>
                      {{ refreshStateLabel(item) }} · {{ item.mode === "fixed" ? "固定" : "默认" }} ·
                      {{
                        item.state === "updated"
                          ? `v${item.oldVersion} → v${item.newVersion}`
                          : `v${item.oldVersion}`
                      }}
                    </small>
                  </div>
                  <div class="turn-refresh-choices" role="radiogroup" :aria-label="`${item.title} 的处理方式`">
                    <button
                      v-for="option in refreshChoiceOptions(item)"
                      :key="option.value"
                      type="button"
                      role="radio"
                      class="fo-ctx__seg"
                      :aria-checked="item.choice === option.value"
                      :data-testid="`turn-refresh-choice-${item.key}-${option.value}`"
                      @click="item.choice = option.value"
                    >
                      {{ option.label }}
                    </button>
                  </div>
                </li>
              </ul>

              <div v-if="!turnRefreshPanel.busy" class="row">
                <button
                  type="button"
                  class="btn btn-primary btn-xs"
                  data-testid="turn-refresh-confirm"
                  :disabled="!turnRefreshReady || sending"
                  @click="confirmTurnRefresh(false)"
                >
                  确认并保留草稿
                </button>
                <button
                  type="button"
                  class="btn btn-secondary btn-xs"
                  data-testid="turn-refresh-confirm-send"
                  :disabled="!turnRefreshReady || sending || offline"
                  @click="confirmTurnRefresh(true)"
                >
                  确认并重新发送
                </button>
                <button
                  v-if="turnRefreshPanel.error"
                  type="button"
                  class="btn btn-quiet btn-xs"
                  data-testid="turn-refresh-retry"
                  @click="retryTurnRefresh"
                >
                  重试刷新
                </button>
              </div>
            </section>

            <section
              v-if="compareState"
              class="compare-panel"
              aria-label="复问并对比"
              data-testid="reask-compare-panel"
            >
              <header class="compare-panel__head">
                <div>
                  <span class="role-label">复问对照</span>
                  <p class="caption compare-panel__question">{{ compareState.context.originalQuestion }}</p>
                </div>
                <button
                  type="button"
                  class="btn btn-quiet btn-xs"
                  data-testid="compare-close-btn"
                  @click="resetCompareState"
                >
                  关闭对照
                </button>
              </header>

              <p v-if="compareState.phase === 'sending'" class="caption" data-testid="compare-sending-status">
                正在使用新请求号复问当前问题…
              </p>

              <p v-else-if="compareState.phase === 'refreshing'" class="caption" data-testid="compare-refreshing-status">
                正在重新读取两条回答的最新授权投影…
              </p>

              <div
                v-else-if="compareState.phase === 'reconcile_needed'"
                class="compare-alert"
                role="alert"
                data-testid="compare-reconcile-banner"
              >
                <span>{{ compareState.error }}</span>
                <button
                  type="button"
                  class="btn btn-primary btn-xs"
                  :disabled="sending || reaskBusy"
                  data-testid="compare-reconcile-btn"
                  @click="reconcileReaskCompare"
                >
                  按同号对账
                </button>
              </div>

              <div
                v-else-if="compareState.phase === 'refresh_failed'"
                class="compare-alert"
                role="alert"
                data-testid="compare-refresh-failed"
              >
                <span>{{ compareState.error }}</span>
                <button
                  type="button"
                  class="btn btn-secondary btn-xs"
                  :disabled="reaskBusy"
                  data-testid="compare-reread-btn"
                  @click="refreshCompareMessages(compareState.context)"
                >
                  重新读取
                </button>
              </div>

              <div
                v-else-if="compareState.phase === 'ready' && compareState.oldMessage && compareState.newMessage"
                class="compare-grid"
                data-testid="compare-grid"
              >
                <article
                  v-for="entry in [
                    { key: 'old', title: '原回答', msg: compareState.oldMessage },
                    { key: 'new', title: '复问新回答', msg: compareState.newMessage },
                  ]"
                  :key="entry.key"
                  class="compare-col"
                  :data-testid="`compare-col-${entry.key}`"
                >
                  <header class="compare-col__head">
                    <strong>{{ entry.title }}</strong>
                    <span
                      class="tag"
                      :class="{
                        'tag-success': entry.msg.answer_status === 'answered',
                        'tag-warning': entry.msg.answer_status === 'clarify' || entry.msg.answer_status === 'cancelled',
                        'tag-danger': entry.msg.answer_status === 'error',
                      }"
                      :data-testid="`compare-status-${entry.key}`"
                    >
                      {{ answerStatusLabel(entry.msg.answer_status) }}
                      <template v-if="entry.msg.answer_status"> ({{ entry.msg.answer_status }})</template>
                    </span>
                    <span v-if="entry.msg.reason_code" class="tag" :data-testid="`compare-reason-${entry.key}`">
                      {{ reasonLabel(entry.msg.reason_code) ? `${reasonLabel(entry.msg.reason_code)} · ` : "" }}{{ entry.msg.reason_code }}
                    </span>
                  </header>

                  <p
                    v-if="isMessageMasked(entry.msg)"
                    class="compare-masked"
                    :data-testid="`compare-masked-${entry.key}`"
                  >
                    原回答依据已失效
                  </p>
                  <div
                    v-else-if="(entry.msg.content || '').trim()"
                    class="compare-body"
                    :data-testid="`compare-body-${entry.key}`"
                  >
                    {{ entry.msg.content }}
                  </div>
                  <p v-else class="caption">（无正文）</p>

                  <div class="compare-cites" :data-testid="`compare-citations-${entry.key}`">
                    <p class="caption">引用来源</p>
                    <p
                      v-if="!entry.msg.citations.length"
                      class="caption"
                      :data-testid="`compare-no-citations-${entry.key}`"
                    >
                      无引用
                    </p>
                    <ul v-else class="compare-cite-list">
                      <li
                        v-for="cite in entry.msg.citations"
                        :key="String(cite.citation_id)"
                        class="compare-cite-item"
                        :class="{ 'is-invalid': isCitationInvalid(cite) }"
                        :data-testid="
                          isCitationInvalid(cite)
                            ? `compare-cite-invalid-${entry.key}-${cite.citation_id}`
                            : `compare-cite-valid-${entry.key}-${cite.citation_id}`
                        "
                      >
                        <div class="compare-cite-title">
                          <span>[{{ cite.citation_no }}] {{ cite.title }}{{ citeVersionLabel(cite) }}</span>
                          <span v-if="isCitationInvalid(cite)" class="citation-chip__invalid">
                            {{ citationInvalidSummary(cite) }}
                          </span>
                        </div>
                        <p class="caption compare-cite-meta">
                          <span>{{ citePublisher(cite) }}</span>
                          <span v-if="citePublishedAt(cite)"> · 发布 {{ citePublishedAt(cite) }}</span>
                          <span v-if="citeEffectiveAt(cite)"> · 生效 {{ citeEffectiveAt(cite) }}</span>
                          <span v-if="!isCitationInvalid(cite) && cite.locator_text"> · {{ cite.locator_text }}</span>
                        </p>
                        <button
                          v-if="!isCitationInvalid(cite)"
                          type="button"
                          class="text-link compare-cite-open"
                          :data-testid="`compare-cite-open-${entry.key}-${cite.citation_id}`"
                          @click="openSource(cite.citation_id)"
                        >
                          查看来源
                        </button>
                      </li>
                    </ul>
                  </div>
                </article>
              </div>
            </section>

            <div v-if="sending" class="pending">
              <span class="pending__track" role="progressbar" aria-label="正在生成回答" aria-valuetext="正在生成回答" />
              <span class="dot" /> 正在处理问题…
              <button
                v-if="
                  sending &&
                  !turnSending &&
                  (activeGatewayRequestId !== null ||
                    ((scope as Scope) !== 'study' && pendingRequestId && pendingConversationId !== null))
                "
                type="button"
                class="btn btn-sm pending__cancel"
                data-testid="cancel-send-btn"
                :disabled="cancelling"
                @click="cancelPending"
              >
                {{ cancelling ? "取消中…" : "取消" }}
              </button>
            </div>
          </div>
        </div>

        <div class="composer-dock">
        <p v-if="error" class="composer-error">{{ error }}</p>
        <p v-else-if="notice" class="composer-error is-info" role="status" data-testid="project-turn-notice">{{ notice }}</p>

        <form class="composer" :class="{ 'is-project': isProjectMode }" @submit.prevent="send">
          <textarea
            ref="composerInputRef"
            v-model="draft"
            class="composer-input"
            :placeholder="composerPlaceholder"
            rows="2"
            @keydown="onKeydown"
            @input="onDraftInput"
            @compositionstart="composing = true"
            @compositionend="composing = false"
          />
          <div v-if="isProjectMode" class="composer-foot">
            <ContextPicker
              ref="pickerRef"
              :project-id="pickerProjectId"
              :conversation-id="currentId"
              @pick="onContextPick"
            />
            <button class="send-btn" type="submit" :disabled="!canSend" aria-label="发送">
              <ArrowUp :size="17" />
            </button>
          </div>
          <button v-else class="send-btn" type="submit" :disabled="!canSend" aria-label="发送">
            <ArrowUp :size="17" />
          </button>
        </form>
        <p class="composer-note">
          Enter 发送，Shift + Enter 换行 · 回答基于检索到的已发布片段，相似度不代表答案正确概率
        </p>
        </div>
      </section>

      <Transition name="m-drawer">
        <SourceDrawer
          v-if="sourceCitation !== null"
          :citation-id="sourceCitation"
          :project-id="projectId"
          @close="closeSource"
        />
      </Transition>

      <el-dialog
        :model-value="Boolean(pendingDdlClue)"
        title="确认添加为 DDL"
        width="420px"
        align-center
        @close="pendingDdlClue = null"
      >
        <div v-if="pendingDdlClue" class="stack-sm" data-testid="assistant-ddl-confirm-dialog">
          <p class="caption">请核对从回答中提取的日期线索，确认后才会写入任务表。</p>
          <label class="field">
            <span>DDL 标题</span>
            <input v-model="pendingDdlClue.title" class="input" />
          </label>
          <div class="row">
            <label class="field grow">
              <span>截止日期</span>
              <input v-model="pendingDdlClue.scheduledDate" class="input" type="date" />
            </label>
            <label class="field grow">
              <span>截止时刻</span>
              <input v-model="pendingDdlClue.dueTime" class="input" type="time" />
            </label>
          </div>
        </div>
        <template #footer>
          <button class="btn btn-quiet btn-sm" type="button" @click="pendingDdlClue = null">取消</button>
          <button
            class="btn btn-primary btn-sm"
            type="button"
            :disabled="ddlConfirming"
            data-testid="assistant-ddl-confirm-submit"
            @click="confirmCreateDdl"
          >
            {{ ddlConfirming ? "写入中…" : "确认写入 DDL" }}
          </button>
        </template>
      </el-dialog>
    </div>
  </div>
</template>

<style scoped>
/* ---------- 项目模式（Folio 首页）：会话由壳层左栏展示，这里只留对话与输入区 ---------- */
.composer-dock {
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  width: 100%;
}

.assistant.is-project {
  height: calc(100vh - var(--desktop-titlebar-h, 0px) - 56px);
  min-height: 420px;
  padding: 0;
}

.assistant.is-project .assistant__inner {
  gap: 0;
  padding: 0 clamp(20px, 5vw, 63px);
}

.assistant.is-project .workspace {
  position: relative;
}

.assistant.is-project .workspace-head {
  min-height: 44px;
  padding: 10px 4px 0;
  border-bottom: 0;
}

.assistant.is-project .conversation {
  padding: 12px 4px 0;
}

/* 新会话：输入框居中；有消息后回到正文下方 */
.workspace.is-empty .conversation {
  padding: 0;
}

.workspace.is-empty .composer-dock {
  position: absolute;
  left: 0;
  right: 0;
  top: 50%;
  transform: translateY(-50%);
}

.assistant.is-project .composer {
  width: 100%;
  max-width: 760px;
  flex-direction: column;
  align-items: stretch;
  gap: 10px;
  padding: 14px 13px 11px 16px;
  border: 1px solid var(--fo-border, #d9dce0);
  border-radius: 17px;
  background: var(--fo-base, #fff);
  box-shadow: var(--fo-compose-shadow, 0 4px 15px -5px rgba(25, 32, 53, 0.094), 0 1.2px 3px rgba(16, 20, 41, 0.031));
}

.assistant.is-project .composer:focus-within {
  background: var(--fo-base, #fff);
  border-color: var(--fo-border-focus, #afb7c4);
  box-shadow: var(--fo-compose-shadow, 0 4px 15px -5px rgba(25, 32, 53, 0.094), 0 1.2px 3px rgba(16, 20, 41, 0.031));
}

.assistant.is-project .composer-input {
  min-height: 25px;
  padding: 0 3px;
  font-size: 14px;
  line-height: 24px;
}

.assistant.is-project .composer-foot {
  display: flex;
  align-items: flex-end;
  gap: 8px;
}

.assistant.is-project .composer-foot .fo-ctx {
  flex: 1;
  min-width: 0;
}

.assistant.is-project .composer-foot .send-btn {
  width: 32px;
  height: 32px;
  flex: 0 0 32px;
  background: var(--fo-ink, #1d2024);
  color: var(--fo-base, #fff);
}

.composer-error.is-info {
  color: var(--fo-muted, #696e76);
}

.assistant {
  height: calc(100vh - var(--desktop-titlebar-h, 0px) - var(--nav-height) - 44px);
  min-height: 500px;
  padding: 0;
}

.assistant__inner {
  width: 100%;
  margin: 0 auto;
  height: 100%;
  display: flex;
  gap: 14px;
}

/* ---------- 会话侧栏：Magpie 桌面卡底 + 激活胶囊 ---------- */
.conv-list {
  width: 224px;
  flex: 0 0 224px;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 10px;
  border-radius: var(--r-md);
  background: var(--card);
  border: 1px solid var(--line);
}

.new-btn {
  width: 100%;
}

.conv-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding-right: 2px;
  scrollbar-width: thin;
}

.empty-hint {
  padding: 8px 6px;
}

.conv-item {
  display: flex;
  align-items: stretch;
  border-radius: var(--r-md);
  transition: background-color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.conv-item:not(.active):hover {
  background: var(--card-solid);
}
}

.conv-item.active {
  background: var(--active);
  border: 1px solid transparent;
}

.conv-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 10px 12px;
  border: 0;
  background: transparent;
  text-align: left;
}

.conv-title {
  font-size: 14px;
  font-weight: 550;
  line-height: 1.4;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conv-item.active .conv-title {
  color: var(--accent-deep);
  font-weight: 600;
}

.conv-meta {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: var(--ink-3);
}

.conv-del {
  flex: 0 0 auto;
  width: 28px;
  margin: 8px 6px 8px 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--ink-3);
  opacity: 0;
  transition:
    opacity var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.conv-del:focus-visible {
  opacity: 1;
}

@media (hover: hover) and (pointer: fine) {

.conv-item:hover .conv-del {
  opacity: 1;
}
}

@media (hover: hover) and (pointer: fine) {

.conv-del:hover {
  background: var(--card-solid);
  color: var(--bad);
}
}

.rename {
  align-self: flex-start;
  border: 0;
  background: transparent;
  color: var(--ink-3);
  font-size: 12.5px;
  text-align: left;
  padding: 6px 8px;
  border-radius: var(--r-sm);
}

@media (hover: hover) and (pointer: fine) {

.rename:hover {
  color: var(--accent-deep);
}
}

/* ---------- 主区 ---------- */
.workspace {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.workspace-head {
  flex: 0 0 auto;
  min-height: 52px;
  padding: 6px 4px 12px;
  border-bottom: 1px solid var(--line);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.conversation {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 20px 4px 0;
  scrollbar-width: thin;
}

.messages {
  max-width: var(--reading-max);
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

/* ---------- 欢迎 / 办事入口 ---------- */
.welcome {
  padding: 24px 0 8px;
}

.eyebrow {
  font-size: 12px;
  letter-spacing: 0.06em;
  color: var(--ink-3);
  margin-bottom: 10px;
}

.welcome .lead,
.agent-intro .lead {
  margin-top: 10px;
  max-width: 560px;
}

.service-block {
  margin-top: 24px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.service-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
  max-width: 640px;
}

.service-chip {
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 40px;
  padding: 8px 12px;
  border: 0;
  border-radius: var(--r-sm);
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--line-2);
  font-size: 13px;
  color: var(--ink);
  text-align: left;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.service-chip svg {
  flex: 0 0 auto;
  color: var(--accent);
}

@media (hover: hover) and (pointer: fine) {

.service-chip:hover:not(:disabled) {
  box-shadow: inset 0 0 0 1px var(--accent);
  color: var(--accent-deep);
}
}

.service-chip:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.suggestions {
  margin-top: 24px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
}

.suggestion,
.chip {
  border: 0;
  border-radius: var(--r-pill);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  padding: 8px 14px;
  font-size: 13px;
  color: var(--ink-2);
  text-align: left;
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.suggestion:hover, .chip:hover {
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  color: var(--accent-deep);
}
}

/* ---------- 消息气泡 ---------- */
.message {
  min-width: 0;
}

.message.user {
  align-self: flex-end;
  max-width: 78%;
  padding: 12px 16px;
  border-radius: var(--r-lg);
  border-top-right-radius: var(--r-sm);
  background: var(--btn);
  color: var(--btn-ink);
}

.user-text {
  font-size: 14px;
  line-height: 1.7;
  white-space: pre-wrap;
}

.message.assistant {
  max-width: 100%;
  padding: 14px 18px 12px;
  border-radius: var(--r-lg);
  border-top-left-radius: var(--r-sm);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
}

.answer-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}

.role-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-2);
  letter-spacing: 0.02em;
}

.answer-body {
  font-size: 14px;
  line-height: 1.78;
  color: var(--ink);
}

.answer-body.muted {
  color: var(--ink-2);
}

.ans-p {
  margin: 0 0 10px;
}

.ans-p:last-child {
  margin-bottom: 0;
}

.ans-h {
  font-size: 16px;
  font-weight: 650;
  margin: 14px 0 8px;
}

.ans-ul {
  margin: 0 0 12px;
  padding-left: 20px;
}

.ans-ul li {
  margin-bottom: 6px;
}

/* 行内引用角标：强调浅底 + 强调深色字，hover 只换底色 / 文字色 */
.cite {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 20px;
  height: 20px;
  padding: 0 5px;
  margin: 0 2px;
  border: 0;
  border-radius: 8px;
  background: var(--accent-soft);
  color: var(--accent-deep);
  font-family: var(--num);
  font-size: 11.5px;
  font-weight: 600;
  line-height: 1;
  vertical-align: 2px;
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.cite:hover {
  background: var(--accent);
  color: var(--accent-ink);
}
}

.citation-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}

.citation-chip {
  display: inline-block;
  max-width: 100%;
  padding: 4px 10px;
  border: 0;
  border-radius: var(--r-pill);
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  color: var(--accent-deep);
  font-size: 12px;
  line-height: 1.5;
  vertical-align: middle;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.citation-chip:hover {
  background: color-mix(in srgb, var(--accent) 22%, transparent);
  box-shadow: inset 0 0 0 1px var(--accent);
}
}

.citation-chip__invalid {
  display: inline-block;
  margin-left: 6px;
  padding: 0 6px;
  border-radius: var(--r-pill);
  background: color-mix(in srgb, var(--bad) 14%, transparent);
  color: var(--bad);
  font-size: 11px;
  font-weight: 600;
}

.citation-chip--blocked {
  cursor: default;
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  color: var(--ink-3);
}

.reask-btn {
  margin-left: 4px;
}

.compare-panel {
  padding: 16px 18px;
  border-radius: var(--r-lg);
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--line-2);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.compare-panel__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.compare-panel__question {
  margin-top: 2px;
  color: var(--ink-2);
}

.compare-alert {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--warn) 14%, transparent);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--warn) 28%, transparent);
  font-size: 13px;
  color: var(--ink-2);
}

.turn-refresh-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.turn-refresh-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 10px;
  border-radius: var(--r-md);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
}

.turn-refresh-item[data-state="missing"] {
  color: var(--ink-3);
}

.turn-refresh-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  font-size: 13px;
}

.turn-refresh-main b {
  font-weight: 600;
}

.turn-refresh-main small {
  font-size: 12px;
  color: var(--ink-3);
}

.turn-refresh-choices {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.compare-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.compare-col {
  min-width: 0;
  padding: 12px 14px;
  border-radius: var(--r-md);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.compare-col__head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 13px;
}

.compare-body {
  font-size: 13.5px;
  line-height: 1.7;
  color: var(--ink);
  white-space: pre-wrap;
}

.compare-masked {
  padding: 8px 10px;
  border-radius: var(--r-sm);
  background: color-mix(in srgb, var(--warn) 12%, transparent);
  color: var(--ink-2);
  font-size: 13px;
}

.compare-cites {
  border-top: 1px solid var(--line);
  padding-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.compare-cite-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.compare-cite-item {
  padding: 8px 10px;
  border-radius: var(--r-sm);
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--line);
  font-size: 12.5px;
}

.compare-cite-item.is-invalid {
  background: var(--well);
  color: var(--ink-3);
}

.compare-cite-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-weight: 600;
  color: var(--ink);
}

.compare-cite-item.is-invalid .compare-cite-title {
  color: var(--ink-2);
}

.compare-cite-meta {
  margin-top: 3px;
  line-height: 1.5;
}

.compare-cite-open {
  margin-top: 4px;
  font-size: 12px;
}

.ddl-clue-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}

.answer-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-top: 10px;
}

.icon-btn.voted {
  color: var(--accent-deep);
  background: var(--accent-soft);
}

.feedback-box {
  margin-top: 10px;
  max-width: 340px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border-radius: var(--r-md);
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--line-2);
}

/* 离线 / 本机网关 / 对账提示条 */
.assistant-offline-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin: 0 4px 12px;
  padding: 10px 14px;
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--warn) 14%, transparent);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--warn) 28%, transparent);
  font-size: 13px;
  line-height: 1.6;
  color: var(--ink-2);
}

.assistant-offline-link {
  flex: 0 0 auto;
  font-weight: 600;
  color: var(--accent-deep);
  white-space: nowrap;
}

@media (hover: hover) and (pointer: fine) {

.assistant-offline-link:hover {
  color: var(--accent);
}
}

/* 离线本机临时回答：只留在内存里，用虚线把「提问」和「临时回答」分开 */
.offline-memory-card .user-text {
  padding-bottom: 10px;
  margin-bottom: 12px;
  border-bottom: 1px dashed var(--line-2);
  font-size: 13.5px;
  color: var(--ink-2);
}

/* ---------- 处理中 ---------- */
.pending {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border-radius: var(--r-md);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  font-size: 13px;
  color: var(--ink-2);
}

/* 等待态：只有静态条与阶段文字，不做扫动/假比例循环 */
.pending__track {
  width: 96px;
  height: 4px;
  flex: 0 0 96px;
  border-radius: var(--r-pill);
  background: var(--line-2);
  overflow: hidden;
}

.pending__cancel {
  margin-left: auto;
}

/* ---------- 学习操作（Agent） ---------- */
.agent-area {
  max-width: 760px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.agent-intro {
  padding-top: 12px;
}

.agent-examples {
  display: flex;
  gap: 8px;
  margin-top: 18px;
  flex-wrap: wrap;
}

.agent-run {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.agent-reply {
  padding: 16px 18px 14px;
  border-radius: var(--r-lg);
  border-top-left-radius: var(--r-sm);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
}

.reply-text {
  font-size: 14px;
  line-height: 1.75;
  white-space: pre-wrap;
  margin: 6px 0 8px;
}

.agent-note {
  padding-bottom: 16px;
}

/* ---------- 输入区：圆角凹槽 + 圆形强调发送键 ---------- */
.composer {
  flex: 0 0 auto;
  margin: 0;
  width: calc(100% - 48px);
  max-width: var(--reading-max);
  align-self: center;
  display: flex;
  align-items: flex-end;
  gap: 8px;
  padding: 8px 8px 8px 18px;
  border: 0;
  border-radius: var(--r-lg);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  transition: background-color var(--dur-fast) var(--ease);}

.composer:focus-within {
  background: var(--card-solid);
  box-shadow:
    inset 0 0 0 1.5px var(--accent),
    0 0 0 4px var(--accent-soft);
}

.composer-input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: none;
  resize: none;
  font-family: inherit;
  font-size: 14px;
  line-height: 1.6;
  padding: 9px 0;
  max-height: 180px;
  background: transparent;
  color: var(--ink);
}

.composer-input::placeholder {
  color: var(--ink-3);
}

.send-btn {
  width: 40px;
  height: 40px;
  flex: 0 0 40px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: var(--r-pill);
  background: var(--btn);
  color: var(--btn-ink);
  transition:
    transform var(--dur-fast) var(--ease),
    opacity var(--dur-fast) var(--ease);
}

.send-btn:disabled {
  opacity: 0.35;
  cursor: not-allowed;
  box-shadow: none;
}

.send-btn:active:not(:disabled) {
  transform: scale(var(--press-scale-sm));
}

.composer-note {
  flex: 0 0 auto;
  text-align: center;
  font-size: 12px;
  color: var(--ink-3);
  padding: 8px 24px 14px;
}

.composer-error {
  margin: 0 24px 8px;
  font-size: 12.5px;
  color: var(--bad);
  text-align: center;
}

@media (max-width: 1279px) {
  .conv-list {
    width: 216px;
    flex-basis: 216px;
  }
}

@media (max-width: 1023px) {
  .conv-list {
    display: none;
  }
}

@media (max-width: 734px) {
  .assistant,
  .assistant.is-project {
    height: auto;
    min-height: calc(100vh - 96px);
    padding: 0 12px 12px;
  }
  .assistant.is-project .assistant__inner {
    padding: 0;
  }
  .workspace.is-empty {
    min-height: 62vh;
  }
  .workspace-head {
    padding: 8px 4px 10px;
  }
  .conversation {
    padding: 16px 4px 0;
  }
  .composer {
    width: 100%;
  }
  .message.user {
    max-width: 86%;
  }
  .service-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .compare-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
