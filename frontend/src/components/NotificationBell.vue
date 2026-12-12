<script setup lang="ts">
import { computed } from "vue";
import { Bell } from "lucide-vue-next";
import { useNotifications } from "../stores/notifications";

const notifications = useNotifications();
const badgeText = computed(() => {
  const count = notifications.totalUnreadCount;
  if (count <= 0) return "";
  return count > 99 ? "99+" : String(count);
});
</script>

<template>
  <button
    class="icon-pill notif-bell"
    type="button"
    aria-label="消息通知"
    @click="notifications.openDrawer()"
  >
    <Bell :size="14" />
    <span v-if="badgeText" class="notif-bell__badge">{{ badgeText }}</span>
  </button>
</template>
