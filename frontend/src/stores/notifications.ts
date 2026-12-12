import { computed, ref } from "vue";
import { defineStore } from "pinia";
import {
  fetchNotifications,
  fetchUnreadCount,
  markAllNotificationsRead,
  markNotificationRead,
} from "../api/notifications";
import {
  clearDesktopRemindersOnShell,
  syncDesktopRemindersFromLocal,
} from "../desktop/reminders";
import type { NotificationItem, NotificationKind } from "../api/types";
import {
  getActiveLocalDb,
  getActiveOfflineUserId,
  getRuntimeAuthEpoch,
} from "../offline/db";
import {
  getAuthSessionGen,
  isEffectiveOnline,
  isSessionStaleError,
} from "../offline/network";
import { getSnapshot, saveSnapshot } from "../offline/repository";
import { useSync } from "./sync";

const POLL_INTERVAL_MS = 60_000;
const NOTIF_SNAPSHOT_KEY = "notifications:recent";
const NOTIF_SNAPSHOT_LIMIT = 50;

interface NotificationSnapshotPayload {
  items: NotificationItem[];
  unread_count: number;
}

let globalPollTimer: ReturnType<typeof setInterval> | null = null;

function emptyKindCounts(): Record<NotificationKind, number> {
  return {
    ddl_due: 0,
    class_soon: 0,
    community_reply: 0,
    campus_doc: 0,
    system: 0,
  };
}

/** Strict internal path validator: rejects protocol-relative (//), backslash (/\, \\), scheme URLs. */
export function isSafeInternalPath(path: string | null | undefined): path is string {
  if (typeof path !== "string") return false;
  const trimmed = path.trim();
  if (!trimmed.startsWith("/")) return false;
  if (trimmed.startsWith("//") || trimmed.startsWith("/\\") || trimmed.startsWith("\\\\")) {
    return false;
  }
  if (/^\/[\s]*[a-zA-Z][a-zA-Z0-9+.-]*:/.test(trimmed)) {
    return false;
  }
  return true;
}

export const useNotifications = defineStore("notifications", () => {
  const items = ref<NotificationItem[]>([]);
  const remoteUnreadCount = ref(0);
  const byKind = ref<Record<NotificationKind, number>>(emptyKindCounts());
  const nextCursor = ref<number | null>(null);
  const hasMore = ref(false);
  const activeKind = ref<"all" | NotificationKind>("all");
  const unreadOnly = ref(false);
  const drawerOpen = ref(false);
  const loading = ref(false);
  const loadingMore = ref(false);
  const pollingActive = ref(false);
  const offlineCached = ref(false);

  const activeUserId = ref<number | null>(null);
  const activeRole = ref<"student" | "admin" | null>(null);
  const activeAuthGen = ref<number | null>(null);

  let listenersAttached = false;
  let listRequestId = 0;

  const totalUnreadCount = computed<number>(() => {
    const syncUnread =
      activeRole.value === "student"
        ? useSync().unreadConflictCount + useSync().failedCount
        : 0;
    return remoteUnreadCount.value + syncUnread;
  });

  function isContextCurrent(capturedGen: number, capturedUserId: number | null): boolean {
    return (
      capturedUserId != null &&
      activeUserId.value === capturedUserId &&
      activeAuthGen.value === capturedGen &&
      getAuthSessionGen() === capturedGen
    );
  }

  function isPageVisible(): boolean {
    if (typeof document === "undefined") return true;
    return document.visibilityState === "visible";
  }

  function stopPolling(): void {
    if (globalPollTimer !== null) {
      clearInterval(globalPollTimer);
      globalPollTimer = null;
    }
    pollingActive.value = false;
  }

  function scheduleInterval(): void {
    if (globalPollTimer !== null) {
      clearInterval(globalPollTimer);
      globalPollTimer = null;
    }
    if (
      activeUserId.value == null ||
      activeAuthGen.value == null ||
      !isEffectiveOnline() ||
      !isPageVisible()
    ) {
      pollingActive.value = false;
      return;
    }
    pollingActive.value = true;
    const expectedGen = activeAuthGen.value;
    const expectedUid = activeUserId.value;
    globalPollTimer = setInterval(() => {
      if (
        !isContextCurrent(expectedGen, expectedUid) ||
        !isEffectiveOnline() ||
        !isPageVisible()
      ) {
        stopPolling();
        return;
      }
      void fetchUnread(expectedGen);
    }, POLL_INTERVAL_MS);
  }

  function handleEnvironmentChange(): void {
    if (
      activeUserId.value != null &&
      activeAuthGen.value != null &&
      getAuthSessionGen() === activeAuthGen.value &&
      isEffectiveOnline() &&
      isPageVisible()
    ) {
      scheduleInterval();
      void fetchUnread(activeAuthGen.value);
    } else {
      stopPolling();
    }
  }

  function attachListeners(): void {
    if (listenersAttached) return;
    listenersAttached = true;
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", handleEnvironmentChange);
    }
    if (typeof window !== "undefined") {
      window.addEventListener("online", handleEnvironmentChange);
      window.addEventListener("offline", handleEnvironmentChange);
    }
  }

  function detachListeners(): void {
    if (!listenersAttached) return;
    listenersAttached = false;
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", handleEnvironmentChange);
    }
    if (typeof window !== "undefined") {
      window.removeEventListener("online", handleEnvironmentChange);
      window.removeEventListener("offline", handleEnvironmentChange);
    }
  }

  async function persistRecentSnapshot(
    capturedDb: ReturnType<typeof getActiveLocalDb>,
    capturedUid: number,
    capturedEpoch: number,
    capturedGen: number,
    requestIsCurrent: () => boolean = () => true,
  ): Promise<void> {
    if (activeRole.value !== "student" || !capturedDb) return;
    if (!isContextCurrent(capturedGen, capturedUid) || !requestIsCurrent()) return;
    if (
      getActiveLocalDb() !== capturedDb ||
      getActiveOfflineUserId() !== capturedUid ||
      getRuntimeAuthEpoch() !== capturedEpoch
    ) {
      return;
    }
    const payload: NotificationSnapshotPayload = {
      items: items.value.slice(0, NOTIF_SNAPSHOT_LIMIT),
      unread_count: remoteUnreadCount.value,
    };
    await capturedDb.transaction("rw", [capturedDb.cached_snapshots, capturedDb.sync_meta], async () => {
      // Check again after waiting for a previous snapshot transaction.
      if (!requestIsCurrent() || !isContextCurrent(capturedGen, capturedUid)) return;
      await saveSnapshot(capturedDb, NOTIF_SNAPSHOT_KEY, payload, capturedUid, capturedEpoch);
    }).catch(() => {});
  }

  async function hydrateOfflineCache(ctx: {
    userId: number;
    role: "student" | "admin";
    authGen: number;
  }, requestIsCurrent: () => boolean = () => true): Promise<void> {
    const hydrateRequestId = listRequestId;
    const hydrateIsCurrent = () => hydrateRequestId === listRequestId && requestIsCurrent();
    if (ctx.role !== "student" || !hydrateIsCurrent()) return;
    if (getAuthSessionGen() !== ctx.authGen) return;
    activeUserId.value = ctx.userId;
    activeRole.value = ctx.role;
    activeAuthGen.value = ctx.authGen;

    const db = getActiveLocalDb();
    if (!db || getActiveOfflineUserId() !== ctx.userId) return;
    const snap = await getSnapshot<NotificationSnapshotPayload>(db, NOTIF_SNAPSHOT_KEY).catch(
      () => null,
    );
    if (!hydrateIsCurrent() || !isContextCurrent(ctx.authGen, ctx.userId) || getActiveLocalDb() !== db) {
      return;
    }
    if (snap?.data && Array.isArray(snap.data.items)) {
      items.value = snap.data.items.slice(0, NOTIF_SNAPSHOT_LIMIT);
      if (typeof snap.data.unread_count === "number") {
        remoteUnreadCount.value = snap.data.unread_count;
      }
      hasMore.value = false;
      nextCursor.value = null;
      offlineCached.value = true;
    }
  }

  async function fetchUnread(expectedGenArg?: number): Promise<void> {
    const uid = activeUserId.value;
    const gen = expectedGenArg ?? activeAuthGen.value ?? getAuthSessionGen();
    if (uid == null || !isEffectiveOnline() || !isPageVisible()) return;
    if (!isContextCurrent(gen, uid)) return;

    try {
      const data = await fetchUnreadCount();
      if (!isContextCurrent(gen, uid)) return;
      if (typeof data?.unread_count === "number") {
        remoteUnreadCount.value = data.unread_count;
      }
      if (data?.by_kind) {
        byKind.value = { ...emptyKindCounts(), ...data.by_kind };
      }
    } catch (err) {
      if (isSessionStaleError(err) || !isContextCurrent(gen, uid)) {
        return;
      }
      const status = (err as { status?: number })?.status;
      if (status === 401 || status === 403) {
        stopPolling();
      }
    }
  }

  async function fetchList(opts?: {
    reset?: boolean;
    kind?: "all" | NotificationKind;
    unreadOnly?: boolean;
  }): Promise<void> {
    const uid = activeUserId.value;
    const role = activeRole.value;
    const gen = activeAuthGen.value ?? getAuthSessionGen();
    if (opts?.kind !== undefined) activeKind.value = opts.kind;
    if (opts?.unreadOnly !== undefined) unreadOnly.value = opts.unreadOnly;
    const resetList = opts?.reset !== false;
    const requestId = ++listRequestId;
    const filter = { kind: activeKind.value, unreadOnly: unreadOnly.value, reset: resetList };
    const requestIsCurrent = () => requestId === listRequestId &&
      isContextCurrent(gen, uid) && activeKind.value === filter.kind &&
      unreadOnly.value === filter.unreadOnly;

    if (uid == null) return;
    if (!isEffectiveOnline()) {
      if (role === "student") {
        await hydrateOfflineCache({ userId: uid, role: "student", authGen: gen }, requestIsCurrent);
      }
      return;
    }

    const capturedDb = role === "student" ? getActiveLocalDb() : null;
    const capturedEpoch = getRuntimeAuthEpoch();

    loading.value = filter.reset;
    loadingMore.value = !filter.reset;

    try {
      const res = await fetchNotifications({
        cursor: filter.reset ? null : nextCursor.value,
        limit: 20,
        kind: filter.kind === "all" ? null : filter.kind,
        unread_only: filter.unreadOnly,
      });
      if (!requestIsCurrent()) return;
      if (!res || !Array.isArray(res.items)) return;

      items.value = filter.reset ? res.items : [...items.value, ...res.items];
      if (typeof res.unread_count === "number") {
        remoteUnreadCount.value = res.unread_count;
      }
      nextCursor.value = res.next_cursor ?? null;
      hasMore.value = Boolean(res.has_more);
      offlineCached.value = false;

      if (requestIsCurrent() && role === "student" && filter.kind === "all" && !filter.unreadOnly) {
        await persistRecentSnapshot(capturedDb, uid, capturedEpoch, gen, requestIsCurrent);
      }
    } catch {
      /* retain previous list if transient failure occurs */
    } finally {
      if (requestIsCurrent()) {
        loading.value = false;
        loadingMore.value = false;
      }
    }
  }

  async function markRead(id: number): Promise<void> {
    const uid = activeUserId.value;
    const role = activeRole.value;
    const gen = activeAuthGen.value ?? getAuthSessionGen();
    if (uid == null || !isEffectiveOnline()) return;

    const capturedDb = role === "student" ? getActiveLocalDb() : null;
    const capturedEpoch = getRuntimeAuthEpoch();

    try {
      const res = await markNotificationRead(id);
      if (!isContextCurrent(gen, uid)) return;
      remoteUnreadCount.value = res.unread_count;
      const item = items.value.find((i) => i.id === id);
      if (item) {
        item.is_read = true;
        item.read_at = item.read_at ?? new Date().toISOString();
      }
      if (unreadOnly.value) {
        items.value = items.value.filter((i) => i.id !== id);
      }
      if (role === "student" && activeKind.value === "all" && !unreadOnly.value) {
        await persistRecentSnapshot(capturedDb, uid, capturedEpoch, gen);
      }
    } catch {
      /* ignore transient error */
    }
  }

  async function markAllRead(kind?: NotificationKind): Promise<void> {
    const uid = activeUserId.value;
    const role = activeRole.value;
    const gen = activeAuthGen.value ?? getAuthSessionGen();

    const capturedDb = role === "student" ? getActiveLocalDb() : null;
    const capturedEpoch = getRuntimeAuthEpoch();

    if (uid != null && isEffectiveOnline()) {
      try {
        const res = await markAllNotificationsRead(kind);
        if (!isContextCurrent(gen, uid)) return;
        remoteUnreadCount.value = res.unread_count;
        const nowIso = new Date().toISOString();
        items.value = items.value
          .map((item) =>
            !kind || item.kind === kind
              ? { ...item, is_read: true, read_at: item.read_at ?? nowIso }
              : item,
          )
          .filter((item) => (!unreadOnly.value ? true : !item.is_read));
        if (role === "student" && activeKind.value === "all" && !unreadOnly.value) {
          await persistRecentSnapshot(capturedDb, uid, capturedEpoch, gen);
        }
      } catch {
        /* continue clearing local sync unread below if student */
      }
    }

    if (!kind && role === "student" && isContextCurrent(gen, uid)) {
      await useSync().markAllRead().catch(() => {});
    }
  }

  function openDrawer(): void {
    drawerOpen.value = true;
    if (activeUserId.value == null) return;
    if (isEffectiveOnline()) {
      void fetchList({ reset: true });
    } else if (activeRole.value === "student") {
      const requestId = listRequestId;
      void hydrateOfflineCache({
        userId: activeUserId.value,
        role: "student",
        authGen: activeAuthGen.value ?? getAuthSessionGen(),
      }, () => requestId === listRequestId);
    }
  }

  function closeDrawer(): void {
    drawerOpen.value = false;
  }

  function startPolling(ctx: {
    userId: number;
    role: "student" | "admin";
    authGen: number;
  }): void {
    if (getAuthSessionGen() !== ctx.authGen) return;
    const sameContext =
      activeUserId.value === ctx.userId &&
      activeRole.value === ctx.role &&
      activeAuthGen.value === ctx.authGen;
    if (sameContext && listenersAttached && (pollingActive.value || !isEffectiveOnline() || !isPageVisible())) {
      return;
    }

    stopPolling();
    if (!sameContext) {
      loading.value = false;
      loadingMore.value = false;
      offlineCached.value = false;
    }
    activeUserId.value = ctx.userId;
    activeRole.value = ctx.role;
    activeAuthGen.value = ctx.authGen;
    attachListeners();
    if (isEffectiveOnline() && isPageVisible()) {
      scheduleInterval();
      void fetchUnread(ctx.authGen);
    } else if (!isEffectiveOnline() && ctx.role === "student") {
      const requestId = listRequestId;
      void hydrateOfflineCache(ctx, () => requestId === listRequestId);
    }
    if (ctx.role === "student") {
      void syncDesktopRemindersFromLocal({ userId: ctx.userId, authGen: ctx.authGen });
    }
  }

  function reset(): void {
    listRequestId += 1;
    stopPolling();
    detachListeners();
    void clearDesktopRemindersOnShell();
    items.value = [];
    remoteUnreadCount.value = 0;
    byKind.value = emptyKindCounts();
    nextCursor.value = null;
    hasMore.value = false;
    activeKind.value = "all";
    unreadOnly.value = false;
    drawerOpen.value = false;
    loading.value = false;
    loadingMore.value = false;
    offlineCached.value = false;
    activeUserId.value = null;
    activeRole.value = null;
    activeAuthGen.value = null;
  }

  return {
    items,
    remoteUnreadCount,
    totalUnreadCount,
    byKind,
    nextCursor,
    hasMore,
    activeKind,
    unreadOnly,
    drawerOpen,
    loading,
    loadingMore,
    pollingActive,
    offlineCached,
    hydrateOfflineCache,
    fetchUnread,
    fetchList,
    markRead,
    markAllRead,
    openDrawer,
    closeDrawer,
    startPolling,
    stopPolling,
    reset,
  };
});
