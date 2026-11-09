<script setup lang="ts">
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";
import KaoyanPanel from "./track/KaoyanPanel.vue";
import CompetitionPanel from "./track/CompetitionPanel.vue";
import CertPanel from "./track/CertPanel.vue";
const route = useRoute(); const router = useRouter();
const tab = computed(() => (["kaoyan", "competition", "cert"].includes(String(route.query.tab)) ? String(route.query.tab) : "kaoyan"));
const tabs = [ { key: "kaoyan", label: "考研" }, { key: "competition", label: "竞赛" }, { key: "cert", label: "考证" } ];
</script>
<template>
  <div style="display:flex;flex-direction:column;gap:18px">
    <div style="display:flex;gap:4px;padding:4px;border-radius:14px;background:var(--v3-tab-bg);width:max-content">
      <button v-for="t in tabs" :key="t.key" type="button" @click="router.push({ query: { tab: t.key } })"
        :style="{ height: '32px', padding: '0 14px', border: 0, borderRadius: '10px', fontSize: '12px', cursor: 'pointer', background: tab === t.key ? 'var(--v3-primary)' : 'transparent', color: tab === t.key ? '#fff' : 'var(--v3-soft)', fontWeight: tab === t.key ? 600 : 400 }">{{ t.label }}</button>
      <button type="button" disabled style="height:32px;padding:0 14px;border:0;background:transparent;color:var(--v3-faint);font-size:12px">保研 · 待开放</button>
      <button type="button" disabled style="height:32px;padding:0 14px;border:0;background:transparent;color:var(--v3-faint);font-size:12px">就业 · 待开放</button>
    </div>
    <KaoyanPanel v-if="tab === 'kaoyan'" />
    <CompetitionPanel v-else-if="tab === 'competition'" />
    <CertPanel v-else />
  </div>
</template>