import { computed, ref } from "vue";
import { defineStore } from "pinia";
import type { ConflictRecord } from "../api/types";
import { isNetworkDegradedRef, isOnlineRef } from "../offline/network";
import {
  discardFailedOp,
  dismissConflict,
  getSyncSnapshot,
  markAllConflictsRead,
  subscribeSyncState,
  syncNow,
  type SyncSnapshot,
  type SyncStatus,
} from "../offline/syncEngine";
import type { OutboxOp } from "../offline/types";

let subscribed = false;

export const useSync = defineStore("sync", () => {
  const status = ref<SyncStatus>("idle");
  const pendingCount = ref(0);
  const failedCount = ref(0);
  const reconcilingCount = ref(0);
  const failedOps = ref<OutboxOp[]>([]);
  const conflicts = ref<ConflictRecord[]>([]);
  const lastSyncedAt = ref<string | null>(null);
  const lastError = ref<string | null>(null);
  const drawerOpen = ref(false);

  const online = computed(() => isOnlineRef.value && !isNetworkDegradedRef.value);
  const unreadConflictCount = computed(
    () => conflicts.value.filter((c) => c.unread).length,
  );
  const statusLabel = computed(() => {
    if (!online.value || status.value === "offline") {
      return pendingCount.value > 0
        ? `离线 · 待同步 ${pendingCount.value}`
        : "离线模式";
    }
    if (status.value === "paused_auth") return "需重新登录";
    if (status.value === "syncing") return "同步中…";
    if (failedCount.value > 0) return `校验失败 ${failedCount.value}`;
    if (pendingCount.value > 0) return `待同步 ${pendingCount.value}`;
    if (status.value === "error") return "同步待重试";
    return "已同步";
  });

  function applySnapshot(snap: SyncSnapshot) {
    status.value = snap.status;
    pendingCount.value = snap.pendingCount;
    failedCount.value = snap.failedCount;
    reconcilingCount.value = snap.reconcilingCount;
    failedOps.value = snap.failedOps;
    conflicts.value = snap.conflicts;
    lastSyncedAt.value = snap.lastSyncedAt;
    lastError.value = snap.lastError;
  }

  function init() {
    if (subscribed) return;
    subscribed = true;
    subscribeSyncState(applySnapshot);
    void getSyncSnapshot().then(applySnapshot);
  }

  function openDrawer() {
    init();
    drawerOpen.value = true;
  }

  function closeDrawer() {
    drawerOpen.value = false;
  }

  async function refresh() {
    applySnapshot(await getSyncSnapshot());
  }

  async function runSyncNow() {
    await syncNow();
    await refresh();
  }

  async function markAllRead() {
    await markAllConflictsRead();
    await refresh();
  }

  async function removeConflict(id: string) {
    await dismissConflict(id);
    await refresh();
  }

  async function discardFailed(seq: number) {
    await discardFailedOp(seq);
    await refresh();
  }

  return {
    online,
    status,
    pendingCount,
    failedCount,
    reconcilingCount,
    failedOps,
    conflicts,
    lastSyncedAt,
    lastError,
    drawerOpen,
    unreadConflictCount,
    statusLabel,
    init,
    openDrawer,
    closeDrawer,
    refresh,
    syncNow: runSyncNow,
    markAllRead,
    dismissConflict: removeConflict,
    discardFailedOp: discardFailed,
  };
});
