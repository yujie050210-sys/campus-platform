<script setup lang="ts">
import { computed } from "vue";
import { RouterView } from "vue-router";
import DesktopTitleBar from "./components/DesktopTitleBar.vue";
import { isTauriRuntime } from "./api/desktop";
import { useAuth } from "./stores/auth";

const auth = useAuth();
const isDesktop = computed(() => isTauriRuntime());
const viewKey = computed(() => `${auth.sessionGen}-${auth.profileGen}`);
</script>

<template>
  <div class="app-root" :class="{ 'is-desktop': isDesktop }">
    <DesktopTitleBar />
    <RouterView :key="viewKey" />
  </div>
</template>
