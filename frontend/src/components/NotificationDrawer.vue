<script setup lang="ts">
import { computed } from "vue";
import { useRouter } from "vue-router";
import type { NotificationItem, NotificationKind } from "../api/types";
import { isOnlineRef } from "../offline/network";
import { useAuth } from "../stores/auth";
import { isSafeInternalPath, useNotifications } from "../stores/notifications";
import { useSync } from "../stores/sync";

const router = useRouter();
const auth = useAuth();
const sync = useSync();
const notifications = useNotifications();

const online = computed(() => isOnlineRef.value);

const kindTabs: { key: "all" | NotificationKind; label: string }[] = [
  { key: "all", label: "全部" },
  { key: "ddl_due", label: "DDL 提醒" },
  { key: "class_soon", label: "课前提醒" },
  { key: "community_reply", label: "社区回复" },
  { key: "campus_doc", label: "校园资料" },
  { key: "system", label: "系统" },
];

const kindLabels: Record<NotificationKind, string> = {
  ddl_due: "DDL 提醒",
  class_soon: "课前提醒",
  community_reply: "社区回复",
  campus_doc: "校园资料",
  system: "系统通知",
};

const hasLocalSyncAlerts = computed(
  () => auth.isStudent && (sync.unreadConflictCount > 0 || sync.failedCount > 0),
);

function formatTime(iso: string): string {
  if (!iso) return "";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return iso.slice(0, 16);
  const d = new Date(ts);
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  return `${mm}-${dd} ${hh}:${mi}`;
}

function selectKind(kind: "all" | NotificationKind) {
  void notifications.fetchList({ reset: true, kind });
}

function toggleUnreadOnly() {
  void notifications.fetchList({
    reset: true,
    unreadOnly: !notifications.unreadOnly,
  });
}

function openSyncCenter() {
  notifications.closeDrawer();
  sync.openDrawer();
}

async function handleItemClick(item: NotificationItem) {
  if (!online.value) return;
  if (!item.is_read) {
    await notifications.markRead(item.id);
  }
  if (isSafeInternalPath(item.link_path)) {
    notifications.closeDrawer();
    await router.push(item.link_path);
  }
}

const canMarkAllRead = computed(() => {
  if (online.value) return notifications.totalUnreadCount > 0;
  return auth.isStudent && (sync.unreadConflictCount > 0 || sync.failedCount > 0);
});
</script>

<template>
  <el-drawer
    v-model="notifications.drawerOpen"
    title="通知中心"
    size="420px"
    append-to-body
    class="notif-drawer"
  >
    <div class="notif-drawer__toolbar">
      <div class="notif-tabs" role="tablist" aria-label="通知分类">
        <button
          v-for="tab in kindTabs"
          :key="tab.key"
          type="button"
          class="notif-tab"
          :class="{ 'is-active': notifications.activeKind === tab.key }"
          @click="selectKind(tab.key)"
        >
          {{ tab.label }}
        </button>
      </div>
      <div class="notif-toolbar__actions">
        <label class="checkline">
          <input
            type="checkbox"
            :checked="notifications.unreadOnly"
            @change="toggleUnreadOnly"
          />
          仅看未读
        </label>
        <button
          type="button"
          class="btn btn-quiet btn-sm"
          :disabled="!canMarkAllRead"
          @click="notifications.markAllRead()"
        >
          全部已读
        </button>
      </div>
    </div>

    <p v-if="!online" class="notif-banner" role="status">
      离线模式：远端缓存通知仅供只读查看（已读置灰），本机同步冲突仍可正常处理。
    </p>

    <section v-if="hasLocalSyncAlerts" class="notif-section">
      <div class="notif-section__title">本机同步提醒</div>
      <button
        type="button"
        class="notif-card notif-card--sync"
        @click="openSyncCenter"
      >
        <div class="notif-card__head">
          <span>本地同步冲突 / 失败</span>
          <span>{{ sync.unreadConflictCount + sync.failedCount }} 项待查看</span>
        </div>
        <div class="notif-card__body">
          未读冲突 {{ sync.unreadConflictCount }} 条，永久失败 {{ sync.failedCount }} 条。点击打开同步中心处理。
        </div>
      </button>
    </section>

    <section class="notif-section">
      <div class="notif-section__title">站内通知</div>
      <p v-if="notifications.loading" class="caption">加载中…</p>
      <p
        v-else-if="notifications.items.length === 0 && !hasLocalSyncAlerts"
        class="caption"
      >
        暂无通知消息。
      </p>
      <button
        v-for="item in notifications.items"
        :key="item.id"
        type="button"
        class="notif-card"
        :class="{ 'is-unread': !item.is_read && online, 'is-readonly': !online || item.is_read }"
        :disabled="!online"
        @click="handleItemClick(item)"
      >
        <div class="notif-card__head">
          <span>{{ item.title }}</span>
          <span class="tag tag-blue">{{ kindLabels[item.kind] || item.kind }}</span>
        </div>
        <div class="notif-card__body">{{ item.body }}</div>
        <div class="notif-card__meta">
          <span>{{ item.is_read ? "已读" : "未读" }}</span>
          <span>{{ formatTime(item.created_at) }}</span>
        </div>
      </button>

      <button
        v-if="notifications.hasMore && online"
        type="button"
        class="btn btn-secondary btn-sm"
        :disabled="notifications.loadingMore"
        @click="notifications.fetchList({ reset: false })"
      >
        {{ notifications.loadingMore ? "加载中…" : "加载更多" }}
      </button>
    </section>
  </el-drawer>
</template>
