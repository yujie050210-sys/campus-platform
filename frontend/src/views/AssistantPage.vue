<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { ArrowUp, Award, CalendarDays, Copy, CreditCard, FileText, MapPin, Plus, Printer, Receipt, ThumbsDown, ThumbsUp, Trash2, Wrench } from "lucide-vue-next";
import SourceDrawer from "../components/SourceDrawer.vue";
import AgentPreview from "../components/AgentPreview.vue";
import SlidingSegmented from "../components/SlidingSegmented.vue";
import { api, ApiError, formatDateTime, newIdempotencyKey, newRequestId } from "../api/client";
import { listenFocusAssistant } from "../api/desktop";
import {
  cancelDesktopLocalGatewayStream,
  isTauriRuntime,
  LOCAL_GATEWAY_PRESETS,
  LocalGatewayError,
  resolveDesktopGatewayTarget,
  streamLocalGatewayChat,
} from "../api/localGateway";
import type {
  AgentAction,
  AgentClarify,
  AgentClarifyCandidate,
  CommitLocalAnswerResponse,
  Conversation,
  LlmLocalPreset,
  LlmSettings,
  Message,
  OfflineSearchHit,
  PrepareRetrievalResponse,
} from "../api/types";
import { searchOfflineBm25 } from "../offline/bm25";
import { getActiveLocalDb } from "../offline/db";
import { attachNetworkListeners, isBrowserOnline, isNetworkError, isOnlineRef } from "../offline/network";
import { createTaskLocal } from "../offline/repository";
import { triggerPushDebounced } from "../offline/syncEngine";
import { getActivePinia } from "pinia";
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

const scope = ref<Scope>("campus");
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
const sourceCitation = ref<number | null>(null);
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

const canSend = computed(() => {
  if (draft.value.trim().length === 0 || sending.value) return false;
  if (reconcilingState.value === "reconciling") return false;
  if (!offline.value) return true;
  // D6：桌面端离线支持校园/个人资料本地 BM25 + 仅内存本机回答；study Agent 离线禁写
  return isDesktop.value && scope.value !== "study";
});
const currentConversation = computed(() => conversations.value.find((item) => item.id === currentId.value) || null);

async function loadConversations() {
  try {
    const data = await api<{ items: Conversation[] }>("/conversations");
    conversations.value = data.items;
  } catch (err) {
    listError.value = (err as ApiError).message;
  }
}

async function loadMessages(id: number) {
  loading.value = true;
  error.value = "";
  try {
    const data = await api<{ items: Message[] }>(`/conversations/${id}/messages`);
    messages.value = data.items;
    newMessageIds.value = [];
    const conv = conversations.value.find((item) => item.id === id);
    if (conv) scope.value = conv.scope as Scope;
    await nextTick();
    scrollToBottom(true);
  } catch (err) {
    error.value = (err as ApiError).message;
    messages.value = [];
  } finally {
    loading.value = false;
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
  scope.value = next;
  if (next === "study") {
    currentId.value = null;
    router.replace("/assistant");
    return;
  }
  if (currentConversation.value && currentConversation.value.scope === next) return;
  currentId.value = null;
  messages.value = [];
  router.replace("/assistant");
}

function newConversation() {
  currentId.value = null;
  messages.value = [];
  newMessageIds.value = [];
  agentRuns.value = [];
  draft.value = "";
  sourceCitation.value = null;
  router.replace("/assistant");
}

async function openConversation(item: Conversation) {
  currentId.value = item.id;
  scope.value = item.scope as Scope;
  await router.replace(`/assistant/${item.id}`);
  await loadMessages(item.id);
}

async function ensureConversation(target: Scope): Promise<number> {
  if (currentId.value) return currentId.value;
  const conv = await api<Conversation>("/conversations", { method: "POST", body: { scope: target } });
  conversations.value.unshift(conv);
  currentId.value = conv.id;
  await router.replace(`/assistant/${conv.id}`);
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
        `/conversations/${ctx.convId}/prepare-retrieval`,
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
      `/conversations/${convId}/commit-local-answer`,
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

async function send() {
  const text = draft.value.trim();
  if (!text || sending.value) return;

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
    const data = await api<{ user: Message | null; assistant: Message }>(`/conversations/${convId}/messages`, {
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
      `/conversations/${cancelConvId}/messages/cancel`,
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
  try {
    const data = await api<{
      run: { id: number | null; reply: string; tools: string[]; rounds: number };
      action: AgentAction | null;
      clarify?: AgentClarify | null;
    }>("/agent/runs", { method: "POST", body: { message: text } });
    agentRuns.value.push({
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
    void router.replace("/assistant");
  }
  draft.value = question;
  void send();
}

async function openSource(citationId: number) {
  sourceCitation.value = citationId;
  await router.replace({ query: { ...route.query, citation: String(citationId) } });
}

async function closeSource() {
  sourceCitation.value = null;
  const query = { ...route.query };
  delete query.citation;
  await router.replace({ query });
}

async function copyMessage(message: Message) {
  await navigator.clipboard.writeText(message.content);
  ElMessage.success("已复制回答");
}

async function rate(message: Message, rating: "up" | "down") {
  if (rating === "down") {
    feedbackOpen.value = message.id;
    return;
  }
  try {
    await api(`/messages/${message.id}/feedback`, { method: "POST", body: { rating } });
    message.feedback = { rating, issue_type: "", status: "pending" };
    ElMessage.success("反馈已提交");
  } catch (err) {
    ElMessage.error((err as ApiError).message);
  }
}

async function submitDownFeedback(message: Message) {
  try {
    await api(`/messages/${message.id}/feedback`, {
      method: "POST",
      body: { rating: "down", issue_type: feedbackType.value, comment: feedbackComment.value },
    });
    message.feedback = { rating: "down", issue_type: feedbackType.value, status: "pending" };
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
  await api(`/conversations/${item.id}`, { method: "PATCH", body: { title: next } });
  item.title = next;
}

async function remove(item: Conversation) {
  if (!window.confirm(`删除会话「${item.title}」？`)) return;
  await api(`/conversations/${item.id}`, { method: "DELETE" });
  conversations.value = conversations.value.filter((c) => c.id !== item.id);
  if (currentId.value === item.id) newConversation();
}

function onAgentResolved(run: AgentRunView, action: AgentAction) {
  run.action = action;
  run.clarify = null;
  void loadConversations();
}

/** 候选只在用户点选后才生效：不预先选中，也不用默认项。 */
function onClarifyChoose(run: AgentRunView, candidate: AgentClarifyCandidate) {
  if (sending.value) return;
  run.clarify = null; // 收起旧候选，避免同一张卡片被重复点选
  void runAgent(`${run.message} ${candidate.title}`);
}

watch(
  () => route.params.id,
  async (value) => {
    if (value) {
      const id = Number(value);
      if (id !== currentId.value) {
        currentId.value = id;
        await loadMessages(id);
      }
    } else {
      currentId.value = null;
      messages.value = [];
    }
  },
);

watch(
  () => route.query.citation,
  (value) => {
    sourceCitation.value = value ? Number(value) : null;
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
  if (route.params.id) {
    const id = Number(route.params.id);
    currentId.value = id;
    await loadMessages(id);
  }
  if (route.query.scope && ["campus", "personal", "study"].includes(String(route.query.scope))) {
    scope.value = route.query.scope as Scope;
  }
  if (route.query.citation) sourceCitation.value = Number(route.query.citation);
  // 问 AI 交接：/assistant?q=… 预填输入框并走既有 send 路径自动提问一次
  const handoff = route.query.q;
  if (typeof handoff === "string" && handoff.trim()) {
    draft.value = handoff;
    void send();
  }
});
</script>

<template>
  <div class="assistant">
    <div class="assistant__inner" :class="{ 'with-source': sourceCitation }">
      <!-- 会话侧栏 -->
      <aside class="conv-list">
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
      <section class="workspace">
        <header class="workspace-head">
          <SlidingSegmented v-model="scopeModel" :options="scopeOptions" label="提问范围" />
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
          <span v-if="isDesktop">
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
                @resolved="onAgentResolved(run, $event)"
                @choose="onClarifyChoose(run, $event)"
              />
            </div>

            <p v-if="!agentRuns.length" class="fine-print agent-note">
              学习操作不会读取其他人的计划或资料；首版不支持删除资料、发帖或访问教务系统。
            </p>
          </div>

          <div v-else class="messages">
            <div v-if="!messages.length && !loading" class="welcome">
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

                <div
                  v-if="!(message.answer_status === 'cancelled' && message.content === '')"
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
                          @click="openSource(message.citations.find((c) => c.citation_no === part.no)?.citation_id || 0)"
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
                            @click="openSource(message.citations.find((c) => c.citation_no === part.no)?.citation_id || 0)"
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
                  <button
                    v-for="citation in message.citations"
                    :key="citation.citation_id"
                    class="citation-chip"
                    type="button"
                    @click="openSource(citation.citation_id)"
                  >
                    [{{ citation.citation_no }}] {{ citation.title }}
                    <span
                      v-if="citation.source_ref?.usable === false"
                      class="citation-chip__invalid"
                      data-testid="citation-invalid-badge"
                    >
                      失效
                    </span>
                  </button>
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
                  <button class="icon-btn" type="button" aria-label="复制回答" @click="copyMessage(message)">
                    <Copy :size="14" />
                  </button>
                  <button
                    class="icon-btn"
                    type="button"
                    aria-label="回答有帮助"
                    :class="{ voted: message.feedback?.rating === 'up' }"
                    @click="rate(message, 'up')"
                  >
                    <ThumbsUp :size="14" />
                  </button>
                  <button
                    class="icon-btn"
                    type="button"
                    aria-label="回答有问题"
                    :class="{ voted: message.feedback?.rating === 'down' }"
                    @click="rate(message, 'down')"
                  >
                    <ThumbsDown :size="14" />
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

            <div v-if="sending" class="pending">
              <span class="pending__track" role="progressbar" aria-label="正在生成回答" aria-valuetext="正在生成回答">
                <i class="pending__fill m-indeterminate" />
              </span>
              <span class="dot" /> 正在处理问题…
              <button
                v-if="
                  sending &&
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

        <p v-if="error" class="composer-error">{{ error }}</p>

        <form class="composer" @submit.prevent="send">
          <textarea
            ref="composerInputRef"
            v-model="draft"
            class="composer-input"
            :placeholder="
              scope === 'study'
                ? '例如：帮我制定一个两周的复习计划，每天 90 分钟'
                : scope === 'campus'
                  ? '输入你想了解的校园问题'
                  : '针对你的资料提问'
            "
            rows="2"
            @keydown="onKeydown"
            @compositionstart="composing = true"
            @compositionend="composing = false"
          />
          <button class="send-btn" type="submit" :disabled="!canSend" aria-label="发送">
            <ArrowUp :size="17" />
          </button>
        </form>
        <p class="composer-note">
          Enter 发送，Shift + Enter 换行 · 回答基于检索到的已发布片段，相似度不代表答案正确概率
        </p>
      </section>

      <Transition name="m-drawer">
        <SourceDrawer v-if="sourceCitation" :citation-id="sourceCitation" @close="closeSource" />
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
.assistant {
  height: 100%;
  min-height: 0;
  padding: 0 20px 16px;
}

.assistant__inner {
  max-width: 1440px;
  margin: 0 auto;
  height: 100%;
  display: flex;
  gap: 16px;
}

/* ---------- 会话侧栏：凹槽面（--well），选中项用强调浅底 + 强调内描边 ---------- */
.conv-list {
  width: 244px;
  flex: 0 0 244px;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 12px;
  border-radius: var(--r-lg);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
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
  transition:
    background-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.conv-item:not(.active):hover {
  background: var(--card-solid);
}

.conv-item.active {
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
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

.conv-item:hover .conv-del,
.conv-del:focus-visible {
  opacity: 1;
}

.conv-del:hover {
  background: var(--card-solid);
  color: var(--bad);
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

.rename:hover {
  color: var(--accent-deep);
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
    box-shadow var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.service-chip svg {
  flex: 0 0 auto;
  color: var(--accent);
}

.service-chip:hover:not(:disabled) {
  box-shadow: inset 0 0 0 1px var(--accent);
  color: var(--accent-deep);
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
    box-shadow var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

.suggestion:hover,
.chip:hover {
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  color: var(--accent-deep);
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
  background: var(--accent-grad);
  color: var(--accent-ink);
  box-shadow: 0 10px 24px -12px var(--accent-glow);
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

.cite:hover {
  background: var(--accent);
  color: var(--accent-ink);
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
    box-shadow var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

.citation-chip:hover {
  background: color-mix(in srgb, var(--accent) 22%, transparent);
  box-shadow: inset 0 0 0 1px var(--accent);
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

.assistant-offline-link:hover {
  color: var(--accent);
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

/* 不确定进度条：白名单内唯一允许的循环，且必须能被读屏识别 */
.pending__track {
  width: 96px;
  height: 4px;
  flex: 0 0 96px;
  border-radius: var(--r-pill);
  background: var(--line-2);
  overflow: hidden;
}

.pending__fill {
  display: block;
  width: 30%;
  height: 100%;
  border-radius: var(--r-pill);
  background: var(--accent);
}

.pending__cancel {
  margin-left: auto;
}

/* 新消息入场：只对新追加的那一条，历史消息不动。
   用 animation（不做 fill）而不是靠终态：动画被跳过时消息依然是可见的。 */
.message.is-new {
  animation: m-rise var(--dur-base) var(--ease);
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
  transition:
    background-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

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
  background: var(--accent-grad);
  color: var(--accent-ink);
  box-shadow: 0 10px 22px -12px var(--accent-glow);
  transition:
    transform var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease),
    opacity var(--dur-fast) var(--ease);
}

.send-btn:hover:not(:disabled) {
  box-shadow: 0 16px 28px -12px var(--accent-glow);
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
  .assistant {
    height: auto;
    min-height: calc(100vh - 96px);
    padding: 0 12px 12px;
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
}
</style>
