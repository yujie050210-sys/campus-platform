<script setup lang="ts">
import { computed } from "vue";
import { useRoute } from "vue-router";
import { useAuth } from "../stores/auth";
import {
  isSubnavTabActive,
  matchesPathPrefix,
  WORKSPACE_SUBNAV_CLUSTERS,
  type SubnavTab,
} from "./nav";

const route = useRoute();
const auth = useAuth();

const activeCluster = computed(() => {
  if (!auth.user || route.meta.immersive) return null;
  return (
    WORKSPACE_SUBNAV_CLUSTERS.find((cluster) =>
      cluster.matchPrefixes.some((prefix) => matchesPathPrefix(route.path, prefix)),
    ) ?? null
  );
});

function isTabActive(tab: SubnavTab): boolean {
  return isSubnavTabActive(tab, route.path);
}
</script>

<template>
  <nav v-if="activeCluster" class="workspace-subnav" aria-label="二级导航" data-testid="workspace-subnav">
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
