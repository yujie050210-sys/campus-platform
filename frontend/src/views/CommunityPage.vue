<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { Flag, Reply, Send, Share2, Undo2 } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import {
  api,
  ApiError,
  getDesktopBearerToken,
  isDesktopApiConfigured,
  isDesktopTransportActive,
  newRequestId,
  waitForSessionHydration,
  wsBaseUrl,
} from "../api/client";
import { registerSessionCleanupHook } from "../api/desktop";
import type {
  ChatMessage,
  Checkin,
  CommunityFeedScope,
  CommunityRestriction,
  CommunityRoom,
  CommunityRoomKind,
  CommunityRoomsResponse,
  FeedCheckinRetractResponse,
  FeedCheckinShareResponse,
  RoomEventPayload,
  RoomEventsResponse,
} from "../api/types";
import { getAuthSessionGen, markLastUserExpiredIfExists } from "../offline/network";
import { useAuth } from "../stores/auth";
import { useFocus } from "../stores/focus";

const auth = useAuth();
const focusStore = useFocus();
const router = useRouter();

type Status = "connecting" | "syncing" | "online" | "reconnecting" | "closed";
type RoomMessage = ChatMessage & { pending?: boolean; failed?: boolean };

const GAP_FILL_DEBOUNCE_MS = 300;
const RESYNC_RECONNECT_DELAY_MS = 500;
const MAX_REST_EVENT_PAGES = 200;

const rooms = ref<CommunityRoom[]>([]);
const room = ref<CommunityRoom | null>(null);
const messages = ref<RoomMessage[]>([]);
const status = ref<Status>("connecting");
const online = ref(0);
const focusOnline = ref<number | null>(null);
const focusScope = ref<string | null>(null);
const degraded = ref(false);
const draft = ref("");
const replyTo = ref<ChatMessage | null>(null);
const restriction = ref<CommunityRestriction | null>(null);
const unread = ref(0);
const loading = ref(true);
const error = ref("");
const scrollBox = ref<HTMLElement | null>(null);
const lastSeq = ref(0);

// 显式打卡动态分享面板状态（绝不自动读取或公开历史 share_note）
const sharePanelOpen = ref(false);
const shareLoadingCheckin = ref(false);
const shareSubmitting = ref(false);
const todayCheckin = ref<Checkin | null>(null);
const shareScope = ref<CommunityFeedScope>("campus");
const shareText = ref("");
const shareAnonymous = ref(false);
const retractingIds = ref<Record<number, boolean>>({});

let roomsOverviewFocusOnline: number | null = null;
let roomsOverviewFocusScope: string | null = null;
let roomsOverviewDegraded = false;

let socket: WebSocket | null = null;
let retry = 0;
let retryTimer: ReturnType<typeof setTimeout> | null = null;
let heartbeat: ReturnType<typeof setInterval> | null = null;
let gapFillTimer: ReturnType<typeof setTimeout> | null = null;
let resyncTimer: ReturnType<typeof setTimeout> | null = null;
let pendingGapAfterSeq: number | null = null;
let gapFillInFlight = false;
let eventsPagingInFlight = false;
let manualClose = false;
let unmounted = false;
let unregisterCleanup: (() => void) | null = null;
let connectedSessionGen = getAuthSessionGen();
let roomSwitchEpoch = 0;

function inferRoomKind(target: CommunityRoom): CommunityRoomKind {
  if (target.room_kind) return target.room_kind;
  if (target.school_id === null) return "national";
  return "campus";
}

function isFeedRoom(target: CommunityRoom | null): boolean {
  if (!target) return false;
  const kind = inferRoomKind(target);
  return kind === "campus_feed" || kind === "national_feed";
}

function zoneOfRoom(target: CommunityRoom): CommunityFeedScope {
  const kind = inferRoomKind(target);
  return kind === "national" || kind === "national_feed" ? "national" : "campus";
}

const activeZone = computed<CommunityFeedScope>(() =>
  room.value ? zoneOfRoom(room.value) : "campus",
);
const activeIsFeed = computed(() => isFeedRoom(room.value));

const campusRooms = computed(() => rooms.value.filter((item) => zoneOfRoom(item) === "campus"));
const nationalRooms = computed(() => rooms.value.filter((item) => zoneOfRoom(item) === "national"));
const showZoneSwitcher = computed(
  () => campusRooms.value.length > 0 && nationalRooms.value.length > 0,
);
const currentZoneRooms = computed(() =>
  activeZone.value === "national" ? nationalRooms.value : campusRooms.value,
);
const currentZoneChatRoom = computed(
  () => currentZoneRooms.value.find((item) => !isFeedRoom(item)) || null,
);
const currentZoneFeedRoom = computed(
  () => currentZoneRooms.value.find((item) => isFeedRoom(item)) || null,
);
const showModeSwitcher = computed(
  () => Boolean(currentZoneChatRoom.value && currentZoneFeedRoom.value),
);

const focusScopeLabel = computed(() => {
  const scope = focusScope.value || activeZone.value;
  return scope === "national" ? "全国专注人数" : "本校专注人数";
});

const focusOnlineDisplay = computed(() => {
  if (degraded.value || typeof focusOnline.value !== "number" || !Number.isFinite(focusOnline.value)) {
    return "暂不可用";
  }
  return `${focusOnline.value} 人正在专注自习`;
});

const visibleMessages = computed(() => {
  if (activeIsFeed.value) {
    // 动态流中被作者撤回或管理员隐藏的旧动态不可见，避免二次暴露
    return messages.value.filter((item) => !item.hidden);
  }
  return messages.value;
});

function isCurrentEpoch(expectedEpoch: number, expectedGen: number, expectedRoomId?: number): boolean {
  if (unmounted) return false;
  if (expectedEpoch !== roomSwitchEpoch) return false;
  if (getAuthSessionGen() !== expectedGen) return false;
  if (expectedRoomId !== undefined && room.value?.id !== expectedRoomId) return false;
  return true;
}

function stopHeartbeat() {
  if (heartbeat) {
    clearInterval(heartbeat);
    heartbeat = null;
  }
}

function clearTimers() {
  if (retryTimer) {
    clearTimeout(retryTimer);
    retryTimer = null;
  }
  if (gapFillTimer) {
    clearTimeout(gapFillTimer);
    gapFillTimer = null;
  }
  if (resyncTimer) {
    clearTimeout(resyncTimer);
    resyncTimer = null;
  }
  stopHeartbeat();
}

function startHeartbeat(targetSocket: WebSocket, expectedEpoch: number, expectedGen: number) {
  stopHeartbeat();
  heartbeat = setInterval(() => {
    if (
      socket === targetSocket &&
      socket?.readyState === WebSocket.OPEN &&
      expectedEpoch === roomSwitchEpoch &&
      getAuthSessionGen() === expectedGen &&
      !unmounted
    ) {
      socket.send(JSON.stringify({ type: "ping" }));
    }
  }, 25000);
}

function teardownSocket(markManual = true) {
  manualClose = markManual;
  clearTimers();
  pendingGapAfterSeq = null;
  gapFillInFlight = false;
  eventsPagingInFlight = false;
  const s = socket;
  socket = null;
  if (s) {
    try {
      s.close();
    } catch {
      /* ignore close errors */
    }
  }
}

function wsUrl(targetRoomId: number) {
  // 统一走 wsBaseUrl()，严禁在 URL query 中携带任何 Token（§3.2 / V6），无房绝不回落 room_id=1。
  return `${wsBaseUrl()}/ws?room_id=${targetRoomId}&last_event_seq=${lastSeq.value}`;
}

function pickInitialRoom(list: CommunityRoom[]): CommunityRoom | null {
  if (list.length === 0) return null;
  const campusChat = list.find((item) => inferRoomKind(item) === "campus");
  if (campusChat) return campusChat;
  const anyChat = list.find((item) => !isFeedRoom(item));
  return anyChat || list[0];
}

function syncFocusOverviewForRoom(target: CommunityRoom | null) {
  if (!target) {
    focusOnline.value = null;
    focusScope.value = null;
    degraded.value = roomsOverviewDegraded;
    return;
  }
  const roomVal = typeof target.focus_online === "number" ? target.focus_online : null;
  focusOnline.value = roomVal ?? roomsOverviewFocusOnline;
  focusScope.value = target.focus_scope ?? roomsOverviewFocusScope ?? zoneOfRoom(target);
  degraded.value = Boolean(target.degraded ?? roomsOverviewDegraded);
}

async function loadRoom(expectedEpoch: number, capturedGen: number) {
  const data = await api<CommunityRoomsResponse>("/rooms");
  if (!isCurrentEpoch(expectedEpoch, capturedGen)) return;
  const openRooms = (data.items || []).filter(
    (item) => item.room_kind !== "archived_orphan",
  );
  rooms.value = openRooms;
  restriction.value = data.restriction ?? null;
  roomsOverviewFocusOnline = typeof data.focus_online === "number" ? data.focus_online : null;
  roomsOverviewFocusScope = typeof data.focus_scope === "string" ? data.focus_scope : null;
  roomsOverviewDegraded = Boolean(data.degraded);
  room.value = pickInitialRoom(openRooms);
  syncFocusOverviewForRoom(room.value);
  if (!room.value) {
    loading.value = false;
    status.value = "closed";
  }
}

async function loadHistory(expectedEpoch: number, capturedGen: number) {
  const targetRoom = room.value;
  if (!targetRoom) {
    loading.value = false;
    return;
  }
  const targetRoomId = targetRoom.id;
  const data = await api<{ items: ChatMessage[] }>(`/rooms/${targetRoomId}/messages?limit=30`);
  if (!isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)) return;
  const filtered = (data.items || []).filter((m) => m.room_id === targetRoomId);
  messages.value = filtered;
  lastSeq.value = filtered.reduce((max, m) => Math.max(max, m.room_seq || 0), 0);
  loading.value = false;
  await nextTick();
  if (!isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)) return;
  scrollToBottom(true);
}

function upsert(message: ChatMessage, expectedRoomId?: number) {
  const activeId = room.value?.id;
  if (activeId == null || message.room_id !== activeId) return;
  if (expectedRoomId !== undefined && message.room_id !== expectedRoomId) return;

  const index = messages.value.findIndex(
    (item) =>
      item.id === message.id ||
      (item.client_message_id === message.client_message_id && item.id < 0),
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

function applyRoomEvent(ev: RoomEventPayload, expectedRoomId: number) {
  if (!room.value || room.value.id !== expectedRoomId) return;
  if (ev.type === "message.created" && ev.message) {
    upsert(ev.message, expectedRoomId);
  } else if (ev.type === "message.hidden" && ev.message) {
    if (ev.message.room_id !== expectedRoomId) return;
    const target = messages.value.find((m) => m.id === ev.message!.id);
    if (target) {
      Object.assign(target, ev.message);
    } else if (!isFeedRoom(room.value)) {
      upsert(ev.message, expectedRoomId);
    }
  }
  lastSeq.value = Math.max(lastSeq.value, ev.seq || 0);
}

async function fetchEventsUntilCaughtUp(
  expectedEpoch: number,
  capturedGen: number,
  targetRoomId: number,
  startAfterSeq: number,
) {
  let cursor = Math.max(0, startAfterSeq);
  for (let page = 0; page < MAX_REST_EVENT_PAGES; page += 1) {
    if (!isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)) return;
    const res = await api<RoomEventsResponse>(
      `/rooms/${targetRoomId}/events?after_seq=${cursor}&limit=500`,
    );
    if (!isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)) return;
    const items = Array.isArray(res.items) ? res.items : [];
    for (const ev of items) {
      applyRoomEvent(ev, targetRoomId);
    }
    const nextCursor = Math.max(cursor, Number(res.through_seq) || 0);
    lastSeq.value = Math.max(lastSeq.value, nextCursor);
    if (!res.has_more || (nextCursor <= cursor && items.length === 0)) {
      break;
    }
    cursor = nextCursor;
  }
}

async function drainEventsViaRest(
  expectedEpoch: number,
  capturedGen: number,
  targetRoomId: number,
  startAfterSeq: number,
) {
  if (eventsPagingInFlight) return;
  eventsPagingInFlight = true;
  try {
    await fetchEventsUntilCaughtUp(expectedEpoch, capturedGen, targetRoomId, startAfterSeq);
    if (isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)) {
      status.value = "online";
      loading.value = false;
    }
  } catch {
    if (isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)) {
      loading.value = false;
      status.value = socket?.readyState === WebSocket.OPEN ? "online" : "reconnecting";
    }
  } finally {
    if (isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)) {
      eventsPagingInFlight = false;
    }
  }
}

async function runGapFill(expectedEpoch: number, capturedGen: number, targetRoomId: number) {
  if (gapFillInFlight || pendingGapAfterSeq === null) return;
  const startSeq = pendingGapAfterSeq;
  pendingGapAfterSeq = null;
  gapFillInFlight = true;
  try {
    await fetchEventsUntilCaughtUp(expectedEpoch, capturedGen, targetRoomId, startSeq);
  } catch {
    /* 补洞失败静默容错，待后续事件或重连补齐 */
  } finally {
    if (isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)) {
      gapFillInFlight = false;
      if (pendingGapAfterSeq !== null) {
        void runGapFill(expectedEpoch, capturedGen, targetRoomId);
      }
    }
  }
}

function scheduleGapFill(
  expectedEpoch: number,
  capturedGen: number,
  targetRoomId: number,
  afterSeq: number,
) {
  pendingGapAfterSeq =
    pendingGapAfterSeq === null ? afterSeq : Math.min(pendingGapAfterSeq, afterSeq);
  if (gapFillTimer) {
    clearTimeout(gapFillTimer);
  }
  gapFillTimer = setTimeout(() => {
    gapFillTimer = null;
    if (!isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)) return;
    void runGapFill(expectedEpoch, capturedGen, targetRoomId);
  }, GAP_FILL_DEBOUNCE_MS);
}

async function connect(expectedEpoch: number, capturedGen: number) {
  const targetRoom = room.value;
  if (!targetRoom || manualClose || !isCurrentEpoch(expectedEpoch, capturedGen)) return;
  const targetRoomId = targetRoom.id;
  const desktop = isDesktopTransportActive();
  connectedSessionGen = capturedGen;
  if (desktop) {
    try {
      await waitForSessionHydration();
    } catch {
      return;
    }
    if (
      manualClose ||
      !isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId) ||
      !isDesktopApiConfigured()
    ) {
      return;
    }
  }
  status.value = retry === 0 ? "connecting" : "reconnecting";
  const currentSocket = new WebSocket(wsUrl(targetRoomId));
  socket = currentSocket;

  currentSocket.onopen = () => {
    if (
      socket !== currentSocket ||
      manualClose ||
      !isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)
    ) {
      currentSocket.close();
      return;
    }
    retry = 0;
    status.value = "syncing";
    if (desktop) {
      const token = getDesktopBearerToken();
      if (!token) {
        manualClose = true;
        status.value = "closed";
        currentSocket.close();
        return;
      }
      // 桌面端首帧显式认证，待 sync.begin / sync.end 后再启动心跳（§3.2 / V6）。
      currentSocket.send(JSON.stringify({ type: "auth", token }));
    } else {
      startHeartbeat(currentSocket, expectedEpoch, capturedGen);
    }
  };

  currentSocket.onmessage = (event) => {
    if (
      socket !== currentSocket ||
      !isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)
    ) {
      return;
    }
    const data = JSON.parse(event.data);
    if (data.type === "sync.begin") {
      if (typeof data.room_id === "number" && data.room_id !== targetRoomId) return;
      status.value = "syncing";
      if (typeof data.degraded === "boolean") {
        degraded.value = data.degraded;
      }
      if (data.cursor_clamped === true) {
        // 超前游标被服务端回落至 cursor=0：先清本地陈旧缓存再接收全量重同步
        messages.value = [];
        lastSeq.value = 0;
        unread.value = 0;
        replyTo.value = null;
        pendingGapAfterSeq = null;
      }
      if (desktop && !heartbeat) startHeartbeat(currentSocket, expectedEpoch, capturedGen);
      return;
    }
    if (data.type === "sync.end") {
      if (typeof data.through_seq === "number") {
        lastSeq.value = Math.max(lastSeq.value, data.through_seq);
      }
      if (desktop && !heartbeat) startHeartbeat(currentSocket, expectedEpoch, capturedGen);
      if (data.has_more === true) {
        status.value = "syncing";
        void drainEventsViaRest(expectedEpoch, capturedGen, targetRoomId, lastSeq.value);
      } else {
        status.value = "online";
        loading.value = false;
      }
      return;
    }
    if (data.type === "sync.resync_required") {
      // 服务端背压或状态漂移触发 500ms 延迟重连
      teardownSocket(false);
      if (!isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)) return;
      status.value = "reconnecting";
      resyncTimer = setTimeout(() => {
        resyncTimer = null;
        if (!manualClose && isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)) {
          void connect(expectedEpoch, capturedGen);
        }
      }, RESYNC_RECONNECT_DELAY_MS);
      return;
    }
    if (data.type === "presence") {
      if (typeof data.online === "number") {
        online.value = data.online;
      }
      if ("focus_online" in data) {
        focusOnline.value = typeof data.focus_online === "number" ? data.focus_online : null;
      }
      if (typeof data.focus_scope === "string") {
        focusScope.value = data.focus_scope;
      }
      if (typeof data.degraded === "boolean") {
        degraded.value = data.degraded;
      }
      return;
    }
    if (data.type === "event" && data.event) {
      const ev: RoomEventPayload = data.event;
      const evSeq = Number(data.seq ?? ev.seq ?? 0);
      const prevSeq = lastSeq.value;
      applyRoomEvent(ev, targetRoomId);
      if (status.value === "online" && evSeq > prevSeq + 1) {
        scheduleGapFill(expectedEpoch, capturedGen, targetRoomId, prevSeq);
      }
      if (evSeq > 0) {
        lastSeq.value = Math.max(lastSeq.value, evSeq);
      }
      return;
    }
    if (data.type === "message.ack" && data.message) {
      upsert(data.message, targetRoomId);
      return;
    }
    if (data.type === "error") {
      if (data.client_message_id) {
        const target = messages.value.find((m) => m.client_message_id === data.client_message_id);
        if (target) {
          target.failed = true;
          target.pending = false;
        }
      }
      if (data.code === "FORBIDDEN") {
        restriction.value = { reason: data.message || "你已被限制发言", until: null };
      }
      ElMessage.error(data.message || "消息发送失败");
    }
  };

  currentSocket.onclose = (closeEvent) => {
    if (socket === currentSocket) {
      stopHeartbeat();
      socket = null;
    } else {
      // 旧 socket 关闭回调，严禁影响已切换的新房或新连接
      return;
    }
    if (manualClose || !isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)) return;
    const closeCode = closeEvent?.code;
    if (closeCode === 4001) {
      // 认证失败/过期：停止重连，经 CAS 清理桌面凭据并回到登录页（§3.2 / V6）
      manualClose = true;
      status.value = "closed";
      markLastUserExpiredIfExists();
      auth.reset({ clearDesktopCredential: true });
      void router.replace({ path: "/login", query: { redirect: "/community", reason: "expired" } });
      return;
    }
    if (closeCode === 4003 || closeCode === 4004) {
      // 无权限或房间不存在：停止重连
      manualClose = true;
      status.value = "closed";
      error.value = closeCode === 4003 ? "无权限访问该讨论室，已停止重连" : "讨论室不存在，已停止重连";
      return;
    }
    status.value = "reconnecting";
    retry += 1;
    const delay = Math.min(15000, 800 * 2 ** Math.min(retry, 4));
    retryTimer = setTimeout(() => {
      retryTimer = null;
      if (!manualClose && isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)) {
        void connect(expectedEpoch, capturedGen);
      }
    }, delay);
  };

  currentSocket.onerror = () => {
    if (
      socket === currentSocket &&
      !manualClose &&
      isCurrentEpoch(expectedEpoch, capturedGen, targetRoomId)
    ) {
      status.value = "reconnecting";
    }
  };
}

async function switchRoom(nextRoom: CommunityRoom) {
  if (room.value?.id === nextRoom.id) return;
  roomSwitchEpoch += 1;
  const myEpoch = roomSwitchEpoch;
  const capturedGen = getAuthSessionGen();

  teardownSocket(true);
  room.value = nextRoom;
  messages.value = [];
  lastSeq.value = 0;
  unread.value = 0;
  replyTo.value = null;
  error.value = "";
  online.value = 0;
  retry = 0;
  manualClose = false;
  loading.value = true;
  status.value = "connecting";
  sharePanelOpen.value = false;
  syncFocusOverviewForRoom(nextRoom);

  try {
    await loadHistory(myEpoch, capturedGen);
    if (!isCurrentEpoch(myEpoch, capturedGen, nextRoom.id)) return;
    await connect(myEpoch, capturedGen);
  } catch (err) {
    if (!isCurrentEpoch(myEpoch, capturedGen, nextRoom.id)) return;
    error.value = (err as ApiError).message;
    loading.value = false;
  }
}

function selectZone(zone: CommunityFeedScope) {
  const candidates = zone === "national" ? nationalRooms.value : campusRooms.value;
  if (candidates.length === 0) return;
  const preferFeed = activeIsFeed.value;
  const match =
    candidates.find((item) => isFeedRoom(item) === preferFeed) ||
    candidates.find((item) => !isFeedRoom(item)) ||
    candidates[0];
  void switchRoom(match);
}

function selectMode(mode: "chat" | "feed") {
  const target = mode === "feed" ? currentZoneFeedRoom.value : currentZoneChatRoom.value;
  if (target) {
    void switchRoom(target);
  }
}

async function reloadAllRoomsForCurrentSession() {
  roomSwitchEpoch += 1;
  const myEpoch = roomSwitchEpoch;
  const capturedGen = getAuthSessionGen();
  teardownSocket(true);
  room.value = null;
  rooms.value = [];
  messages.value = [];
  lastSeq.value = 0;
  unread.value = 0;
  replyTo.value = null;
  error.value = "";
  online.value = 0;
  retry = 0;
  manualClose = false;
  loading.value = true;
  status.value = "connecting";
  sharePanelOpen.value = false;

  try {
    await loadRoom(myEpoch, capturedGen);
    if (!isCurrentEpoch(myEpoch, capturedGen) || !room.value) return;
    await loadHistory(myEpoch, capturedGen);
    if (!isCurrentEpoch(myEpoch, capturedGen) || !room.value) return;
    await connect(myEpoch, capturedGen);
  } catch (err) {
    if (!isCurrentEpoch(myEpoch, capturedGen)) return;
    error.value = (err as ApiError).message;
    loading.value = false;
  }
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
  if (!room.value) {
    ElMessage.warning("当前暂无可发言的讨论室");
    return;
  }
  if (isFeedRoom(room.value)) {
    ElMessage.warning("打卡动态仅支持通过「分享今日打卡到社区」发布");
    return;
  }
  if (restriction.value) {
    ElMessage.warning("你已被限制在讨论室发言");
    return;
  }
  const targetRoomId = room.value.id;
  const capturedEpoch = roomSwitchEpoch;
  const capturedGen = getAuthSessionGen();
  const clientId = newRequestId("c");
  const optimistic: RoomMessage = {
    id: -Date.now(),
    room_id: targetRoomId,
    room_seq: 0,
    sender: {
      id: auth.user?.id || 0,
      name: auth.user?.display_name || "我",
      department: auth.user?.department || "",
    },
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
      JSON.stringify({
        type: "message.create",
        client_message_id: clientId,
        text,
        reply_to: optimistic.reply_to?.id,
      }),
    );
  } else {
    // 断线时走 HTTP 补偿，保持同一个客户端消息 ID 以去重
    void api(`/rooms/${targetRoomId}/messages`, {
      method: "POST",
      body: { text, client_message_id: clientId, reply_to: optimistic.reply_to?.id },
    })
      .then((data: unknown) => {
        if (!isCurrentEpoch(capturedEpoch, capturedGen, targetRoomId)) return;
        const payload = data as { message: ChatMessage };
        upsert(payload.message, targetRoomId);
      })
      .catch((err: ApiError) => {
        if (!isCurrentEpoch(capturedEpoch, capturedGen, targetRoomId)) return;
        const target = messages.value.find((m) => m.client_message_id === clientId);
        if (target) {
          target.failed = true;
          target.pending = false;
        }
        ElMessage.error(err.message);
      });
  }
}

function retryMessage(message: RoomMessage) {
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

async function openShareCheckinPanel() {
  if (restriction.value) {
    ElMessage.warning("你已被限制在讨论室发言");
    return;
  }
  shareScope.value = activeZone.value;
  shareAnonymous.value = false;
  shareText.value = "";
  sharePanelOpen.value = true;
  shareLoadingCheckin.value = true;
  const capturedEpoch = roomSwitchEpoch;
  const capturedGen = getAuthSessionGen();
  try {
    const res = await api<{ checkin: Checkin | null; streak?: number }>("/checkins/today");
    if (!isCurrentEpoch(capturedEpoch, capturedGen)) return;
    // 只用于获取今日 checkin_id；绝不因历史 share_note=true 自动公开或自动提交
    todayCheckin.value = res.checkin ?? null;
  } catch (err) {
    if (!isCurrentEpoch(capturedEpoch, capturedGen)) return;
    todayCheckin.value = null;
    ElMessage.error((err as ApiError).message || "读取今日打卡状态失败");
  } finally {
    if (isCurrentEpoch(capturedEpoch, capturedGen)) {
      shareLoadingCheckin.value = false;
    }
  }
}

async function submitShareCheckin() {
  if (!todayCheckin.value) {
    ElMessage.warning("今日尚未打卡，请先完成今日打卡后再分享");
    return;
  }
  if (restriction.value) {
    ElMessage.warning("你已被限制发言");
    return;
  }
  const cleanText = shareText.value.trim().slice(0, 300);
  const capturedEpoch = roomSwitchEpoch;
  const capturedGen = getAuthSessionGen();
  const capturedRoomId = room.value?.id;
  shareSubmitting.value = true;
  try {
    // 严格仅发送显式 4 字段，绝不附带任务明细、成绩或课程表
    const res = await api<FeedCheckinShareResponse>("/community/feed/checkins", {
      method: "POST",
      body: {
        checkin_id: todayCheckin.value.id,
        scope: shareScope.value,
        share_text: cleanText || null,
        anonymous: shareAnonymous.value,
      },
    });
    if (!isCurrentEpoch(capturedEpoch, capturedGen)) return;
    if (res.message && capturedRoomId != null && res.message.room_id === capturedRoomId) {
      upsert(res.message, capturedRoomId);
    }
    sharePanelOpen.value = false;
    shareText.value = "";
    ElMessage.success("已分享今日打卡到社区动态");
  } catch (err) {
    if (!isCurrentEpoch(capturedEpoch, capturedGen)) return;
    const apiErr = err as ApiError;
    if (apiErr.code === "FORBIDDEN") {
      restriction.value = { reason: apiErr.message || "你已被限制发言", until: null };
    }
    ElMessage.error(apiErr.message || "分享打卡动态失败");
  } finally {
    if (isCurrentEpoch(capturedEpoch, capturedGen)) {
      shareSubmitting.value = false;
    }
  }
}

function canRetractFeedMessage(message: ChatMessage): boolean {
  if (!activeIsFeed.value || message.hidden || message.id <= 0) return false;
  if (typeof message.checkin_id !== "number" || message.checkin_id <= 0) return false;
  if (message.is_self === true) return true;
  return Boolean(auth.user?.id && message.sender.id === auth.user.id);
}

async function retractFeedMessage(message: ChatMessage) {
  if (!canRetractFeedMessage(message) || !room.value || typeof message.checkin_id !== "number") return;
  const capturedEpoch = roomSwitchEpoch;
  const capturedGen = getAuthSessionGen();
  const targetRoomId = room.value.id;
  const scope: CommunityFeedScope = message.scope ?? activeZone.value;
  retractingIds.value = { ...retractingIds.value, [message.id]: true };
  try {
    await api<FeedCheckinRetractResponse>("/community/feed/checkins", {
      method: "DELETE",
      body: {
        checkin_id: message.checkin_id,
        scope,
      },
    });
    if (!isCurrentEpoch(capturedEpoch, capturedGen, targetRoomId)) return;
    const target = messages.value.find((item) => item.id === message.id);
    if (target) {
      target.hidden = true;
      target.hidden_reason = "author_retracted";
    }
    ElMessage.success("已撤回该条打卡动态");
  } catch (err) {
    if (!isCurrentEpoch(capturedEpoch, capturedGen, targetRoomId)) return;
    ElMessage.error((err as ApiError).message || "撤回打卡动态失败");
  } finally {
    if (isCurrentEpoch(capturedEpoch, capturedGen)) {
      const next = { ...retractingIds.value };
      delete next[message.id];
      retractingIds.value = next;
    }
  }
}

async function report(message: ChatMessage) {
  const reason = window.prompt("举报原因（会提交给管理员）", "不当内容");
  if (!reason) return;
  const capturedGen = getAuthSessionGen();
  await api(`/chat/messages/${message.id}/report`, { method: "POST", body: { reason } });
  if (unmounted || getAuthSessionGen() !== capturedGen) return;
  ElMessage.success("举报已提交，管理员会处理");
}

function timeLabel(value: string) {
  const date = new Date(value);
  return date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}

watch(
  () => auth.sessionGen,
  (nextGen) => {
    if (nextGen !== connectedSessionGen) {
      roomSwitchEpoch += 1;
      teardownSocket(true);
    }
  },
);

watch(
  () => auth.school,
  (nextSchool, prevSchool) => {
    if (prevSchool !== undefined && nextSchool !== prevSchool) {
      void reloadAllRoomsForCurrentSession();
    }
  },
);

onMounted(async () => {
  unregisterCleanup = registerSessionCleanupHook(() => {
    roomSwitchEpoch += 1;
    teardownSocket(true);
  });
  const myEpoch = roomSwitchEpoch;
  const capturedGen = getAuthSessionGen();
  try {
    await loadRoom(myEpoch, capturedGen);
    if (!isCurrentEpoch(myEpoch, capturedGen) || !room.value) return;
    await loadHistory(myEpoch, capturedGen);
    if (!isCurrentEpoch(myEpoch, capturedGen) || !room.value) return;
    await connect(myEpoch, capturedGen);
  } catch (err) {
    if (!isCurrentEpoch(myEpoch, capturedGen)) return;
    error.value = (err as ApiError).message;
    loading.value = false;
  }
});

onBeforeUnmount(() => {
  unmounted = true;
  roomSwitchEpoch += 1;
  unregisterCleanup?.();
  unregisterCleanup = null;
  teardownSocket(true);
});
</script>

<template>
  <div class="community">
    <div class="community__head container">
      <PageHeader
        :title="room?.name || '学习交流室'"
        :subtitle="room?.description || '已登录学生可以收发消息，历史记录按游标补齐。'"
      />
      <div class="presence">
        <span class="dot" :class="{ warn: status !== 'online' }" />
        <span v-if="status === 'online'">{{ online }} 人在线</span>
        <span v-else-if="status === 'syncing'">正在补齐历史…</span>
        <span v-else-if="status === 'reconnecting'">连接中断，正在重连…</span>
        <span v-else>连接中…</span>
      </div>
    </div>

    <div class="community__toolbar container">
      <div class="focus-presence-bar" data-testid="focus-presence-bar">
        <span class="focus-presence-label">{{ focusScopeLabel }}</span>
        <span class="focus-presence-value num" data-testid="focus-online-value">{{ focusOnlineDisplay }}</span>
        <span v-if="degraded" class="tag tag-warning" data-testid="presence-degraded-tag">降级模式</span>
        <button
          v-if="focusStore.session?.status === 'running'"
          type="button"
          class="focus-self-badge"
          data-testid="self-focus-link"
          @click="router.push('/focus')"
        >
          你正在专注中
        </button>
      </div>

      <div class="community__switchers">
        <div v-if="showZoneSwitcher" class="segmented" role="tablist" aria-label="社区分区" data-testid="zone-switcher">
          <button
            type="button"
            role="tab"
            class="seg-btn"
            :class="{ active: activeZone === 'campus' }"
            :aria-selected="activeZone === 'campus'"
            data-testid="zone-campus"
            @click="selectZone('campus')"
          >
            本校区
          </button>
          <button
            type="button"
            role="tab"
            class="seg-btn"
            :class="{ active: activeZone === 'national' }"
            :aria-selected="activeZone === 'national'"
            data-testid="zone-national"
            @click="selectZone('national')"
          >
            全国公共区
          </button>
        </div>

        <div v-if="showModeSwitcher" class="segmented" role="tablist" aria-label="社区频道" data-testid="mode-switcher">
          <button
            type="button"
            role="tab"
            class="seg-btn"
            :class="{ active: !activeIsFeed }"
            :aria-selected="!activeIsFeed"
            data-testid="mode-chat"
            @click="selectMode('chat')"
          >
            实时交流
          </button>
          <button
            type="button"
            role="tab"
            class="seg-btn"
            :class="{ active: activeIsFeed }"
            :aria-selected="activeIsFeed"
            data-testid="mode-feed"
            @click="selectMode('feed')"
          >
            打卡动态
          </button>
        </div>
      </div>
    </div>

    <div class="chat-shell container">
      <div ref="scrollBox" class="chat-scroll" @scroll="onScroll">
        <div v-if="loading" class="stack-sm">
          <div class="skeleton" style="height: 64px" />
          <div class="skeleton" style="height: 64px" />
        </div>
        <p v-if="error" class="error-banner">{{ error }}</p>
        <p v-if="!loading && !room && !error" class="empty-room" data-testid="no-room-empty">
          当前暂无可加入的学习讨论室。
        </p>

        <div
          v-for="message in visibleMessages"
          :key="`${message.id}-${message.client_message_id}`"
          class="chat-row"
        >
          <div class="avatar">{{ message.sender.name.slice(0, 1) }}</div>
          <div class="chat-main">
            <div class="chat-meta">
              <span class="name">{{ message.sender.name }}</span>
              <span v-if="message.sender.department" class="dept">{{ message.sender.department }}</span>
              <span v-if="message.anonymous || (activeIsFeed && message.sender.id === 0)" class="tag" data-testid="anonymous-tag">匿名</span>
              <span class="time num">{{ timeLabel(message.created_at) }}</span>
              <span v-if="message.pending" class="tag">发送中</span>
              <span v-if="message.failed" class="tag tag-danger">发送失败</span>
            </div>

            <div v-if="message.reply_to" class="reply-quote">
              <span class="reply-name">{{ message.reply_to.name }}</span>
              <span>{{ message.reply_to.hidden ? "该消息已被隐藏" : message.reply_to.content }}</span>
            </div>

            <p v-if="message.hidden" class="hidden-msg">
              该消息已被管理员隐藏：{{ message.hidden_reason || "违反讨论室规范" }}
            </p>
            <p v-else class="chat-text">{{ message.content }}</p>

            <div class="chat-actions">
              <button v-if="!activeIsFeed" class="mini" type="button" @click="replyTo = message">
                <Reply :size="12" /> 引用
              </button>
              <button
                v-if="canRetractFeedMessage(message)"
                class="mini"
                type="button"
                :disabled="Boolean(retractingIds[message.id])"
                data-testid="retract-feed-btn"
                @click="retractFeedMessage(message)"
              >
                <Undo2 :size="12" /> 撤回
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

      <div v-else-if="activeIsFeed" class="composer feed-composer" data-testid="feed-composer">
        <div class="feed-bar">
          <p class="fine-print">
            打卡动态默认不公开，历史打卡不会自动同步；仅在主动分享时发布你填写的一句话心得，不含任务明细、成绩或课程表。
          </p>
          <button
            class="btn btn-primary btn-sm share-btn"
            type="button"
            data-testid="open-share-checkin-btn"
            @click="openShareCheckinPanel"
          >
            <Share2 :size="14" /> 分享到社区
          </button>
        </div>

        <div v-if="sharePanelOpen" class="share-panel" data-testid="share-checkin-panel">
          <p v-if="shareLoadingCheckin" class="fine-print">正在读取今日打卡状态…</p>
          <div v-else-if="!todayCheckin" class="share-empty" data-testid="share-no-checkin">
            <span>今日尚未完成打卡，请先在「今日学习」打卡后再分享到社区。</span>
            <button class="mini-link" type="button" @click="router.push('/today')">去今日学习</button>
            <button class="mini" type="button" @click="sharePanelOpen = false">关闭</button>
          </div>
          <form v-else class="share-form" @submit.prevent="submitShareCheckin">
            <div class="share-row">
              <label class="share-field">
                <span>发布分区</span>
                <select v-model="shareScope" class="select" data-testid="share-scope-select">
                  <option value="campus">本校区打卡动态</option>
                  <option value="national">全国公共区打卡动态</option>
                </select>
              </label>
              <label class="share-anon">
                <input
                  v-model="shareAnonymous"
                  type="checkbox"
                  data-testid="share-checkin-anonymous"
                />
                <span>匿名发布（对外显示「某位自习同学」，不展示姓名与院系）</span>
              </label>
            </div>
            <textarea
              v-model="shareText"
              class="composer-input share-textarea"
              rows="2"
              maxlength="300"
              data-testid="share-checkin-text"
              placeholder="写一句今日学习心得（最多 300 字；不会附带任务明细、成绩或课程表）"
            />
            <div class="share-actions">
              <span class="fine-print">仅发送本次显式确认的打卡摘要，随时可撤回。</span>
              <div class="share-btns">
                <button class="btn btn-quiet btn-sm" type="button" @click="sharePanelOpen = false">取消</button>
                <button
                  class="btn btn-primary btn-sm"
                  type="submit"
                  :disabled="shareSubmitting"
                  data-testid="submit-share-checkin-btn"
                >
                  {{ shareSubmitting ? "发布中…" : "确认分享" }}
                </button>
              </div>
            </div>
          </form>
        </div>
      </div>

      <div v-else-if="room" class="composer">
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

.community__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 12px;
}

.focus-presence-bar {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 6px 12px;
  border-radius: var(--radius-md);
  border: 1px solid var(--color-hairline);
  background: var(--color-pearl);
  font-size: 12px;
  color: var(--color-muted);
}

.focus-presence-label {
  font-weight: 500;
}

.focus-presence-value {
  color: var(--color-ink);
  font-weight: 600;
}

.focus-self-badge {
  font-size: 11px;
  color: var(--color-primary);
  text-decoration: none;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--color-canvas);
  border: 1px solid var(--color-hairline);
}

.community__switchers {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.segmented {
  display: inline-flex;
  padding: 2px;
  border-radius: var(--radius-md);
  border: 1px solid var(--color-hairline);
  background: var(--color-pearl);
}

.seg-btn {
  border: 0;
  background: transparent;
  color: var(--color-muted);
  font-size: 12px;
  padding: 5px 12px;
  border-radius: calc(var(--radius-md) - 2px);
  cursor: pointer;
}

.seg-btn.active {
  background: var(--color-canvas);
  color: var(--color-ink);
  font-weight: 600;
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
  max-height: calc(100vh - 280px);
}

.chat-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 24px;
  min-height: 320px;
}

.empty-room {
  text-align: center;
  color: var(--color-muted);
  font-size: 13px;
  padding: 36px 12px;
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

.chat-row:hover .chat-actions,
.chat-row:focus-within .chat-actions {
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
  cursor: pointer;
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

.feed-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.share-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
}

.share-panel {
  margin-top: 10px;
  padding: 12px;
  border-radius: var(--radius-md);
  border: 1px solid var(--color-hairline);
  background: var(--color-canvas);
}

.share-empty {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--color-muted);
}

.mini-link {
  border: 0;
  background: transparent;
  color: var(--color-primary);
  font-size: 12px;
  cursor: pointer;
  padding: 0;
}

.share-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.share-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.share-field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--color-muted);
}

.share-anon {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--color-ink);
  cursor: pointer;
}

.share-textarea {
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-sm);
  padding: 8px 10px;
  background: var(--color-pearl);
}

.share-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.share-btns {
  display: inline-flex;
  align-items: center;
  gap: 8px;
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
    max-height: calc(100vh - 260px);
  }
  .community__head,
  .community__toolbar {
    padding: 0 16px;
  }
  .community__head {
    flex-direction: column;
    gap: 0;
  }
  .presence {
    padding-top: 0;
    padding-bottom: 8px;
  }
}
</style>
