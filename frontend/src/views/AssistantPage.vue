<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { ArrowUp, Copy, Plus, ThumbsDown, ThumbsUp, Trash2 } from "lucide-vue-next";
import SourceDrawer from "../components/SourceDrawer.vue";
import AgentPreview from "../components/AgentPreview.vue";
import SlidingSegmented from "../components/SlidingSegmented.vue";
import { api, ApiError, formatDateTime, newRequestId } from "../api/client";
import type { AgentAction, Conversation, Message } from "../api/types";
import { renderBlocks } from "../utils/render";

type Scope = "campus" | "personal" | "study";

const route = useRoute();
const router = useRouter();

const scope = ref<Scope>("campus");
const conversations = ref<Conversation[]>([]);
const messages = ref<Message[]>([]);
const currentId = ref<number | null>(null);
const loading = ref(false);
const sending = ref(false);
const error = ref("");
const draft = ref("");
const composing = ref(false);
const listError = ref("");
const sourceCitation = ref<number | null>(null);

const agentRuns = ref<{ reply: string; tools: string[]; rounds: number; action: AgentAction | null }[]>([]);
const feedbackOpen = ref<number | null>(null);
const feedbackType = ref("incorrect");
const feedbackComment = ref("");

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

const canSend = computed(() => draft.value.trim().length > 0 && !sending.value);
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

async function send() {
  const text = draft.value.trim();
  if (!text || sending.value) return;

  if (scope.value === "study") {
    await runAgent(text);
    return;
  }

  const targetScope = scope.value;
  sending.value = true;
  error.value = "";
  const requestId = newRequestId("msg");
  const optimistic: Message = {
    id: -Date.now(),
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
    const data = await api<{ assistant: Message }>(`/conversations/${convId}/messages`, {
      method: "POST",
      body: { content: text, client_request_id: requestId },
    });
    if (currentId.value === convId) {
      messages.value = messages.value.filter((m) => m.id !== optimistic.id);
      messages.value.push(data.assistant);
      newMessageIds.value = [data.assistant.id];
      await nextTick();
      scrollToBottom();
    }
    void loadConversations();
  } catch (err) {
    messages.value = messages.value.filter((m) => m.id !== optimistic.id);
    draft.value = text;
    error.value = (err as ApiError).message;
  } finally {
    sending.value = false;
  }
}

async function runAgent(text: string) {
  sending.value = true;
  error.value = "";
  draft.value = "";
  try {
    const data = await api<{
      run: { id: number; reply: string; tools: string[]; rounds: number };
      action: AgentAction | null;
    }>("/agent/runs", { method: "POST", body: { message: text } });
    agentRuns.value.push({
      reply: data.run.reply,
      tools: data.run.tools,
      rounds: data.run.rounds,
      action: data.action,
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

function onAgentResolved(action: AgentAction) {
  const last = agentRuns.value[agentRuns.value.length - 1];
  if (last) last.action = action;
  void loadConversations();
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

onMounted(async () => {
  await loadConversations();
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
          <span class="tag" :class="scope === 'study' ? 'tag-warning' : 'tag-blue'">
            {{ scope === "study" ? "草案需确认后写入" : "回答附已发布来源" }}
          </span>
        </header>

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
              <AgentPreview v-if="run.action" :action="run.action" @resolved="onAgentResolved" />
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
              <div v-if="scope === 'campus'" class="suggestions">
                <p class="caption">示例问题（基于已发布的演示资料）</p>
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
                    'tag-warning': message.answer_status === 'clarify',
                    'tag-danger': message.answer_status === 'error',
                  }">
                    {{
                      message.answer_status === "answered"
                        ? "已回答"
                        : message.answer_status === "clarify"
                          ? "需要补充条件"
                          : message.answer_status === "refused"
                            ? "未找到依据"
                            : "回答未完成"
                    }}
                  </span>
                  <span v-if="message.reason_code === 'STUDY_SUMMARY'" class="tag">数据来自学习记录</span>
                </div>

                <div class="answer-body" :class="{ muted: message.answer_status === 'refused' }">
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

            <div v-if="sending" class="pending">
              <span class="pending__track" role="progressbar" aria-label="正在生成回答" aria-valuetext="正在生成回答">
                <i class="pending__fill m-indeterminate" />
              </span>
              <span class="dot" /> 正在处理问题…
            </div>
          </div>
        </div>

        <p v-if="error" class="composer-error">{{ error }}</p>

        <form class="composer" @submit.prevent="send">
          <textarea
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
    </div>
  </div>
</template>

<style scoped>
.assistant {
  height: 100%;
  min-height: 0;
  padding: 0 22px 16px;
  background: transparent;
}

.assistant__inner {
  max-width: 1440px;
  margin: 0 auto;
  height: 100%;
  display: flex;
  gap: 14px;
}

.conv-list {
  width: 226px;
  flex: 0 0 226px;
  background: var(--v4-glass-weak);
  border: 1px solid var(--v4-glass-stroke);
  border-radius: 16px;
  box-shadow: 0 8px 20px rgba(43, 82, 117, 0.06);
  display: flex;
  flex-direction: column;
  padding: 12px 10px;
  gap: 10px;
  min-height: 0;
}

.new-btn {
  width: 100%;
}

.conv-scroll {
  flex: 1;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-height: 0;
}

.empty-hint {
  padding: 8px 6px;
}

.conv-item {
  display: flex;
  align-items: stretch;
  border-radius: var(--radius-sm);
}

.conv-item:hover {
  background: rgba(0, 0, 0, 0.04);
}

.conv-item.active {
  background: var(--color-canvas);
  box-shadow: inset 0 0 0 1px var(--color-hairline);
}

.conv-main {
  flex: 1;
  min-width: 0;
  text-align: left;
  border: 0;
  background: transparent;
  padding: 9px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.conv-title {
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conv-meta {
  display: flex;
  justify-content: space-between;
  gap: 6px;
  font-size: 11px;
  color: var(--color-muted);
}

.conv-del {
  border: 0;
  background: transparent;
  color: var(--color-muted);
  padding: 0 8px;
  opacity: 0;
}

.conv-item:hover .conv-del {
  opacity: 1;
}

.conv-del:hover {
  color: var(--color-danger);
}

.rename {
  border: 0;
  background: transparent;
  color: var(--color-muted);
  font-size: 11px;
  text-align: left;
  padding: 6px;
}

.workspace {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: transparent;
}

.workspace-head {
  height: 52px;
  flex: 0 0 52px;
  padding: 0 4px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.55);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.conversation {
  flex: 1;
  overflow-y: auto;
  padding: 24px 4px 0;
  min-height: 0;
}

.messages {
  max-width: var(--reading-max);
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 28px;
}

.welcome {
  padding: 40px 0 8px;
}

.eyebrow {
  font-size: 11px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--color-muted);
  margin-bottom: 12px;
}

.welcome h1,
.agent-intro h1 {
  font-size: 34px;
  line-height: 1.2;
}

.welcome .lead,
.agent-intro .lead {
  margin-top: 12px;
  font-size: 16px;
  color: var(--color-muted);
  max-width: 560px;
}

.suggestions {
  margin-top: 28px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
}

.suggestion {
  border: 1px solid var(--color-hairline);
  background: var(--color-canvas);
  border-radius: var(--radius-pill);
  padding: 8px 14px;
  font-size: 13px;
  color: var(--color-ink);
}

.suggestion:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.message.user {
  align-self: flex-end;
  max-width: 78%;
  background: var(--color-parchment);
  border-radius: var(--radius-lg);
  padding: 12px 18px;
}

.user-text {
  font-size: 15px;
  line-height: 1.6;
  white-space: pre-wrap;
}

.message.assistant {
  max-width: 100%;
}

.answer-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}

.role-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--color-muted);
  letter-spacing: 0.04em;
}

.answer-body {
  font-size: 16px;
  line-height: 1.8;
}

.answer-body.muted {
  color: var(--color-muted-80);
}

.ans-p {
  margin: 0 0 10px;
}

.ans-h {
  font-size: 16px;
  margin: 14px 0 8px;
}

.ans-ul {
  margin: 0 0 12px;
  padding-left: 18px;
}

.ans-ul li {
  margin-bottom: 6px;
}

.cite {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 17px;
  height: 17px;
  padding: 0 4px;
  margin: 0 2px;
  border: 1px solid rgba(0, 102, 204, 0.28);
  border-radius: 4px;
  background: rgba(0, 102, 204, 0.06);
  color: var(--color-primary);
  font-size: 10px;
  vertical-align: super;
  line-height: 1;
}

.cite:hover {
  background: var(--color-primary);
  color: #fff;
}

.citation-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--color-divider);
}

.citation-chip {
  border: 1px solid var(--color-hairline);
  background: var(--color-pearl);
  border-radius: var(--radius-pill);
  padding: 4px 10px;
  font-size: 11px;
  color: var(--color-muted-80);
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.citation-chip:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.answer-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  margin-top: 8px;
}

.icon-btn.voted {
  color: var(--color-primary);
  background: rgba(0, 102, 204, 0.08);
}

.feedback-box {
  margin-top: 10px;
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-md);
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-width: 340px;
}

.pending {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--color-muted);
}

/* 不确定进度条：白名单内唯一允许的循环，且必须能被读屏识别 */
.pending__track {
  width: 96px;
  height: 2px;
  flex: 0 0 96px;
  border-radius: 999px;
  background-color: var(--color-divider);
  overflow: hidden;
}

.pending__fill {
  display: block;
  width: 30%;
  height: 100%;
  border-radius: 999px;
  background-color: var(--color-primary);
}

/* 新消息入场：只对新追加的那一条，180ms，历史消息不动。
   用 animation（不做 fill）而不是靠终态：动画被跳过时消息依然是可见的。 */
.message.is-new {
  animation: m-rise 180ms var(--ease-enter);
}

.agent-area {
  max-width: 760px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 28px;
}

.agent-intro {
  padding-top: 16px;
}

.agent-examples {
  display: flex;
  gap: 8px;
  margin-top: 20px;
  flex-wrap: wrap;
}

.chip {
  border: 1px solid var(--color-hairline);
  background: var(--color-canvas);
  border-radius: var(--radius-pill);
  padding: 7px 13px;
  font-size: 12px;
  color: var(--color-muted-80);
}

.chip:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.agent-run {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.agent-reply {
  background: var(--color-pearl);
  border-radius: var(--radius-lg);
  padding: 18px 20px;
}

.reply-text {
  font-size: 15px;
  line-height: 1.75;
  white-space: pre-wrap;
  margin: 6px 0 8px;
}

.agent-note {
  padding-bottom: 16px;
}

.composer {
  flex: 0 0 auto;
  margin: 0;
  background: rgba(255, 255, 255, 0.52);
  border: 1px solid var(--v4-glass-stroke);
  box-shadow: 0 8px 20px rgba(43, 82, 117, 0.08);
  border-radius: 14px;
  padding: 8px 8px 8px 16px;
  display: flex;
  align-items: flex-end;
  gap: 8px;
  background: var(--color-canvas);
  max-width: var(--reading-max);
  width: calc(100% - 48px);
  align-self: center;
}

.composer:focus-within {
  border-color: var(--color-primary-focus);
  box-shadow: 0 0 0 3px rgba(0, 113, 227, 0.12);
}

.composer-input {
  flex: 1;
  border: 0;
  outline: none;
  resize: none;
  font-family: inherit;
  font-size: 15px;
  line-height: 1.6;
  padding: 6px 0;
  max-height: 180px;
  background: transparent;
  color: var(--color-ink);
}

.send-btn {
  width: 32px;
  height: 32px;
  flex: 0 0 32px;
  border: 0;
  border-radius: 999px;
  background: var(--color-primary);
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: transform 140ms var(--ease), opacity 140ms var(--ease);
}

.send-btn:disabled {
  opacity: 0.32;
}

.send-btn:active:not(:disabled) {
  transform: scale(0.95);
}

.composer-note {
  flex: 0 0 auto;
  text-align: center;
  font-size: 11px;
  color: var(--color-muted);
  padding: 8px 24px 14px;
}

.composer-error {
  margin: 0 24px 8px;
  font-size: 12px;
  color: var(--color-danger);
  text-align: center;
}

@media (max-width: 1279px) {
  .conv-list {
    width: 208px;
    flex-basis: 208px;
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
  }
  .workspace-head {
    padding: 0 16px;
    flex-wrap: wrap;
    height: auto;
    padding-top: 10px;
    padding-bottom: 10px;
  }
  .conversation {
    padding: 20px 16px;
  }
  .composer {
    margin: 0 12px;
    width: calc(100% - 24px);
  }
  .welcome h1,
  .agent-intro h1 {
    font-size: 26px;
  }
}
</style>

<style scoped>
/* 深色场景：输入区与侧栏不能保留浅色玻璃 */
:root[data-theme="dark"] .conv-list {
  background: rgba(255, 255, 255, 0.02);
  border-color: rgba(255, 255, 255, 0.16);
  box-shadow: 0 10px 28px rgba(0, 0, 0, 0.40);
}

:root[data-theme="dark"] .workspace-head {
  border-bottom-color: rgba(255, 255, 255, 0.07);
}

:root[data-theme="dark"] .composer {
  background: rgba(255, 255, 255, 0.03);
  border-color: rgba(255, 255, 255, 0.16);
  box-shadow: 0 8px 20px rgba(0, 0, 0, 0.40);
}

:root[data-theme="dark"] .composer-input {
  color: var(--v4-ink);
}

:root[data-theme="dark"] .composer-input::placeholder {
  color: var(--v4-ink-faint);
}
</style>
