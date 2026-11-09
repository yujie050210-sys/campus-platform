<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { Flag, Reply, Send } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import { api, ApiError, newRequestId } from "../api/client";
import type { ChatMessage } from "../api/types";
import { useAuth } from "../stores/auth";

const auth = useAuth();

type Status = "connecting" | "syncing" | "online" | "reconnecting" | "closed";

const room = ref<{ id: number; name: string; description: string; online: number } | null>(null);
const messages = ref<(ChatMessage & { pending?: boolean; failed?: boolean })[]>([]);
const status = ref<Status>("connecting");
const online = ref(0);
const draft = ref("");
const replyTo = ref<ChatMessage | null>(null);
const restriction = ref<{ reason: string; until: string | null } | null>(null);
const unread = ref(0);
const loading = ref(true);
const error = ref("");
const scrollBox = ref<HTMLElement | null>(null);
const lastSeq = ref(0);

let socket: WebSocket | null = null;
let retry = 0;
let retryTimer: ReturnType<typeof setTimeout> | null = null;
let heartbeat: ReturnType<typeof setInterval> | null = null;
let manualClose = false;

function wsUrl() {
  const protocol = location.protocol === "https:" ? "wss" : "ws";
  return `${protocol}://${location.host}/ws?room_id=${room.value?.id || 1}&last_event_seq=${lastSeq.value}`;
}

async function loadRoom() {
  const data = await api<{ items: { id: number; name: string; description: string; online: number }[]; restriction: { reason: string; until: string | null } | null }>("/rooms");
  room.value = data.items[0] || null;
  restriction.value = data.restriction;
}

async function loadHistory() {
  if (!room.value) return;
  const data = await api<{ items: ChatMessage[] }>(`/rooms/${room.value.id}/messages?limit=30`);
  messages.value = data.items;
  lastSeq.value = data.items.reduce((max, m) => Math.max(max, m.room_seq), 0);
  loading.value = false;
  await nextTick();
  scrollToBottom(true);
}

function upsert(message: ChatMessage) {
  const index = messages.value.findIndex(
    (item) => item.id === message.id || (item.client_message_id === message.client_message_id && item.id < 0),
  );
  if (index >= 0) {
    messages.value[index] = message;
  } else {
    messages.value.push(message);
    messages.value.sort((a, b) => a.room_seq - b.room_seq || a.id - b.id);
    const box = scrollBox.value;
    if (box && box.scrollHeight - box.scrollTop - box.clientHeight > 160) {
      unread.value += 1;
    }
  }
  lastSeq.value = Math.max(lastSeq.value, message.room_seq || 0);
}

function connect() {
  if (!room.value) return;
  status.value = retry === 0 ? "connecting" : "reconnecting";
  socket = new WebSocket(wsUrl());

  socket.onopen = () => {
    retry = 0;
    status.value = "syncing";
    heartbeat = setInterval(() => {
      if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "ping" }));
    }, 25000);
  };

  socket.onmessage = (event) => {
    const data = JSON.parse(event.data);
    if (data.type === "sync.begin") {
      status.value = "syncing";
      return;
    }
    if (data.type === "sync.end") {
      status.value = "online";
      loading.value = false;
      return;
    }
    if (data.type === "presence") {
      online.value = data.online;
      return;
    }
    if (data.type === "event" && data.event) {
      if (data.event.type === "message.created" && data.event.message) {
        upsert(data.event.message);
      }
      if (data.event.type === "message.hidden" && data.event.message) {
        const target = messages.value.find((m) => m.id === data.event.message.id);
        if (target) Object.assign(target, data.event.message);
      }
      lastSeq.value = Math.max(lastSeq.value, data.event.seq || 0);
      return;
    }
    if (data.type === "message.ack" && data.message) {
      upsert(data.message);
      return;
    }
    if (data.type === "error") {
      if (data.client_message_id) {
        const target = messages.value.find((m) => m.client_message_id === data.client_message_id);
        if (target) target.failed = true;
      }
      if (data.code === "FORBIDDEN") {
        restriction.value = { reason: data.message || "你已被限制发言", until: null };
      }
      ElMessage.error(data.message || "消息发送失败");
    }
  };

  socket.onclose = () => {
    if (heartbeat) clearInterval(heartbeat);
    if (manualClose) return;
    status.value = "reconnecting";
    retry += 1;
    const delay = Math.min(15000, 800 * 2 ** Math.min(retry, 4));
    retryTimer = setTimeout(connect, delay);
  };

  socket.onerror = () => {
    status.value = "reconnecting";
  };
}

function scrollToBottom(force = false) {
  const box = scrollBox.value;
  if (!box) return;
  if (force) {
    box.scrollTop = box.scrollHeight;
    unread.value = 0;
  }
}

function onScroll() {
  const box = scrollBox.value;
  if (!box) return;
  if (box.scrollHeight - box.scrollTop - box.clientHeight < 80) unread.value = 0;
}

function send() {
  const text = draft.value.trim();
  if (!text) return;
  if (restriction.value) {
    ElMessage.warning("你已被限制在讨论室发言");
    return;
  }
  const clientId = newRequestId("c");
  const optimistic: ChatMessage & { pending?: boolean; failed?: boolean } = {
    id: -Date.now(),
    room_id: room.value?.id || 1,
    room_seq: 0,
    sender: { id: auth.user?.id || 0, name: auth.user?.display_name || "我", department: auth.user?.department || "" },
    content: text,
    hidden: false,
    hidden_reason: "",
    reply_to: replyTo.value
      ? {
          id: replyTo.value.id,
          name: replyTo.value.sender.name,
          content: replyTo.value.content.slice(0, 80),
          hidden: replyTo.value.hidden,
        }
      : null,
    created_at: new Date().toISOString(),
    client_message_id: clientId,
    pending: true,
  };
  messages.value.push(optimistic);
  draft.value = "";
  replyTo.value = null;
  nextTick(() => scrollToBottom(true));

  if (socket?.readyState === WebSocket.OPEN) {
    socket.send(
      JSON.stringify({ type: "message.create", client_message_id: clientId, text, reply_to: optimistic.reply_to?.id }),
    );
  } else {
    // 断线时走 HTTP 补偿，保持同一个客户端消息 ID 以去重
    void api(`/rooms/${room.value?.id || 1}/messages`, {
      method: "POST",
      body: { text, client_message_id: clientId, reply_to: optimistic.reply_to?.id },
    })
      .then((data: unknown) => {
        const payload = data as { message: ChatMessage };
        upsert(payload.message);
      })
      .catch((err: ApiError) => {
        optimistic.failed = true;
        ElMessage.error(err.message);
      });
  }
}

function retryMessage(message: ChatMessage & { failed?: boolean; pending?: boolean }) {
  if (socket?.readyState !== WebSocket.OPEN) {
    ElMessage.warning("连接尚未恢复，请稍后再试");
    return;
  }
  message.failed = false;
  message.pending = true;
  socket.send(
    JSON.stringify({
      type: "message.create",
      client_message_id: message.client_message_id,
      text: message.content,
      reply_to: message.reply_to?.id,
    }),
  );
}

async function report(message: ChatMessage) {
  const reason = window.prompt("举报原因（会提交给管理员）", "不当内容");
  if (!reason) return;
  await api(`/chat/messages/${message.id}/report`, { method: "POST", body: { reason } });
  ElMessage.success("举报已提交，管理员会处理");
}

function timeLabel(value: string) {
  const date = new Date(value);
  return date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}

onMounted(async () => {
  try {
    await loadRoom();
    await loadHistory();
    connect();
  } catch (err) {
    error.value = (err as ApiError).message;
    loading.value = false;
  }
});

onBeforeUnmount(() => {
  manualClose = true;
  if (retryTimer) clearTimeout(retryTimer);
  if (heartbeat) clearInterval(heartbeat);
  socket?.close();
});
</script>

<template>
  <div class="community">
    <div class="community__head container">
      <PageHeader :title="room?.name || '学习交流室'" :subtitle="room?.description || '已登录学生可以收发消息，历史记录按游标补齐。'" />
      <div class="presence">
        <span class="dot" :class="{ warn: status !== 'online' }" />
        <span v-if="status === 'online'">{{ online }} 人在线</span>
        <span v-else-if="status === 'syncing'">正在补齐历史…</span>
        <span v-else-if="status === 'reconnecting'">连接中断，正在重连…</span>
        <span v-else>连接中…</span>
      </div>
    </div>

    <div class="chat-shell container">
      <div ref="scrollBox" class="chat-scroll" @scroll="onScroll">
        <div v-if="loading" class="stack-sm">
          <div class="skeleton" style="height: 64px" />
          <div class="skeleton" style="height: 64px" />
        </div>
        <p v-if="error" class="error-banner">{{ error }}</p>

        <div v-for="message in messages" :key="`${message.id}-${message.client_message_id}`" class="chat-row">
          <div class="avatar">{{ message.sender.name.slice(0, 1) }}</div>
          <div class="chat-main">
            <div class="chat-meta">
              <span class="name">{{ message.sender.name }}</span>
              <span v-if="message.sender.department" class="dept">{{ message.sender.department }}</span>
              <span class="time num">{{ timeLabel(message.created_at) }}</span>
              <span v-if="message.pending" class="tag">发送中</span>
              <span v-if="message.failed" class="tag tag-danger">发送失败</span>
            </div>

            <div v-if="message.reply_to" class="reply-quote">
              <span class="reply-name">{{ message.reply_to.name }}</span>
              <span>{{ message.reply_to.hidden ? "该消息已被隐藏" : message.reply_to.content }}</span>
            </div>

            <p v-if="message.hidden" class="hidden-msg">该消息已被管理员隐藏：{{ message.hidden_reason || "违反讨论室规范" }}</p>
            <p v-else class="chat-text">{{ message.content }}</p>

            <div class="chat-actions">
              <button class="mini" type="button" @click="replyTo = message">
                <Reply :size="12" /> 引用
              </button>
              <button v-if="message.id > 0 && !message.hidden" class="mini" type="button" @click="report(message)">
                <Flag :size="12" /> 举报
              </button>
              <button v-if="message.failed" class="mini retry" type="button" @click="retryMessage(message)">重试</button>
            </div>
          </div>
        </div>

        <button v-if="unread" class="new-msg" type="button" @click="scrollToBottom(true)">
          {{ unread }} 条新消息，查看最新
        </button>
      </div>

      <div v-if="restriction" class="restricted">
        你已被限制发言：{{ restriction.reason }}<span v-if="restriction.until">（至 {{ restriction.until }}）</span>
      </div>

      <div v-else class="composer">
        <div v-if="replyTo" class="reply-bar">
          <span>引用 {{ replyTo.sender.name }}：{{ replyTo.content.slice(0, 40) }}</span>
          <button type="button" @click="replyTo = null">取消</button>
        </div>
        <form class="composer-row" @submit.prevent="send">
          <textarea
            v-model="draft"
            class="composer-input"
            rows="1"
            maxlength="2000"
            placeholder="在学习交流室发言（纯文本，最多 2000 字）"
            @keydown.enter.exact.prevent="send"
          />
          <button class="send-btn" type="submit" aria-label="发送消息">
            <Send :size="15" />
          </button>
        </form>
        <p class="fine-print">
          发送后以服务端确认标记为已发送；断线重连会按游标补齐。讨论室消息不会打断专注计时。
        </p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.community {
  min-height: calc(100vh - 96px);
  display: flex;
  flex-direction: column;
}

.community__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 24px;
  position: relative;
}

.presence {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  color: var(--color-muted);
  padding-top: 18px;
  white-space: nowrap;
}

.dot.warn {
  background: var(--color-warning);
}

.chat-shell {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-lg);
  overflow: hidden;
  background: var(--color-canvas);
  margin-bottom: 32px;
  max-height: calc(100vh - 260px);
}

.chat-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 24px;
  min-height: 320px;
}

.chat-row {
  display: flex;
  gap: 12px;
  padding: 12px 0;
}

.avatar {
  width: 30px;
  height: 30px;
  flex: 0 0 30px;
  border-radius: 999px;
  background: var(--color-parchment);
  color: var(--color-muted-80);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 12px;
  font-weight: 600;
}

.chat-main {
  flex: 1;
  min-width: 0;
}

.chat-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.name {
  font-size: 13px;
  font-weight: 600;
}

.dept {
  font-size: 11px;
  color: var(--color-muted);
}

.time {
  font-size: 11px;
  color: var(--color-muted);
}

.reply-quote {
  margin-top: 6px;
  border-left: 2px solid var(--color-hairline);
  padding: 4px 10px;
  font-size: 12px;
  color: var(--color-muted);
  display: flex;
  gap: 6px;
  background: var(--color-pearl);
  border-radius: 0 6px 6px 0;
}

.reply-name {
  color: var(--color-primary);
}

.chat-text {
  margin-top: 6px;
  font-size: 14px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

.hidden-msg {
  margin-top: 6px;
  font-size: 12px;
  color: var(--color-muted);
  background: var(--color-parchment);
  border-radius: 6px;
  padding: 6px 10px;
  font-style: italic;
}

.chat-actions {
  display: flex;
  gap: 8px;
  margin-top: 2px;
  opacity: 0;
  transition: opacity 140ms var(--ease);
}

.chat-row:hover .chat-actions {
  opacity: 1;
}

.mini {
  border: 0;
  background: transparent;
  color: var(--color-muted);
  font-size: 11px;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 0;
}

.mini:hover {
  color: var(--color-primary);
}

.retry {
  color: var(--color-danger);
}

.new-msg {
  position: sticky;
  bottom: 8px;
  left: 50%;
  transform: translateX(-50%);
  border: 0;
  background: var(--color-primary);
  color: #fff;
  border-radius: 999px;
  padding: 6px 14px;
  font-size: 12px;
}

.restricted {
  padding: 14px 20px;
  background: var(--color-warning-bg);
  color: var(--color-warning);
  font-size: 13px;
  border-top: 1px solid var(--color-hairline);
}

.composer {
  border-top: 1px solid var(--color-hairline);
  padding: 12px 16px 10px;
  background: var(--color-pearl);
}

.reply-bar {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  font-size: 12px;
  color: var(--color-muted);
  background: var(--color-canvas);
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-sm);
  padding: 6px 10px;
  margin-bottom: 8px;
}

.reply-bar button {
  border: 0;
  background: transparent;
  color: var(--color-primary);
  font-size: 12px;
}

.composer-row {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  background: var(--color-canvas);
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-lg);
  padding: 6px 8px 6px 14px;
}

.composer-row:focus-within {
  border-color: var(--color-primary-focus);
}

.composer-input {
  flex: 1;
  border: 0;
  outline: none;
  resize: none;
  font-family: inherit;
  font-size: 14px;
  line-height: 1.6;
  max-height: 120px;
  padding: 6px 0;
  background: transparent;
}

.send-btn {
  width: 30px;
  height: 30px;
  border: 0;
  border-radius: 999px;
  background: var(--color-primary);
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.composer .fine-print {
  margin-top: 6px;
}

.error-banner {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  border-radius: var(--radius-md);
  padding: 12px 16px;
  font-size: 13px;
}

@media (max-width: 734px) {
  .chat-shell {
    margin: 0 16px 24px;
    max-height: calc(100vh - 240px);
  }
  .community__head {
    padding: 0 16px;
    flex-direction: column;
    gap: 0;
  }
  .presence {
    padding-top: 0;
    padding-bottom: 8px;
  }
}
</style>
