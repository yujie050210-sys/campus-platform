<script setup lang="ts">
import { computed } from "vue";
import { useRoute } from "vue-router";
import { useAuth } from "../stores/auth";
import { matchesPathPrefix, WORKSPACE_SUBNAV_CLUSTERS, type SubnavTab } from "./nav";

const route = useRoute();
const auth = useAuth();

const activeCluster = computed(() => {
  if (!auth.isStudent || route.meta.immersive) return null;
  return (
    WORKSPACE_SUBNAV_CLUSTERS.find((cluster) =>
      cluster.matchPrefixes.some((prefix) => matchesPathPrefix(route.path, prefix)),
    ) ?? null
  );
});

function isTabActive(tab: SubnavTab): boolean {
  const prefixes = tab.matchPrefixes && tab.matchPrefixes.length > 0 ? tab.matchPrefixes : [tab.to];
  return prefixes.some((prefix) => matchesPathPrefix(route.path, prefix));
}
</script>

<template>
  <nav v-if="activeCluster" class="workspace-subnav" aria-label="二级导航">
    <RouterLink
      v-for="tab in activeCluster.tabs"
      :key="tab.to"
      :to="tab.to"
      class="workspace-subnav__tab"
      :class="{ 'is-active': isTabActive(tab) }"
    >
      {{ tab.label }}
    </RouterLink>
  </nav>
</template>
