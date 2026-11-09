<script setup lang="ts">
import { onMounted, ref } from "vue";
import { loadGaps } from "../../mock/reader";
import type { GapRow } from "../../mock/demo";
const gaps = ref<GapRow[]>([]);
onMounted(async () => { gaps.value = await loadGaps(); });
</script>
<template>
  <div class="v3-table">
    <div style="display:grid;grid-template-columns:1fr 60px 60px 90px 1fr;gap:12px;align-items:center;height:32px;padding:0 16px;font-size:10.5px;color:var(--v3-muted2);border-bottom:1px solid var(--v3-track)">
      <span>问题</span>
      <span style="text-align:right">被问</span>
      <span style="text-align:right">拒答</span>
      <span style="text-align:right">最近</span>
      <span>建议</span>
    </div>
    <div v-for="g in gaps" :key="g.question" class="v3-table__row gap-row" style="grid-template-columns:1fr 60px 60px 90px 1fr">
      <span style="font-size:12.5px;font-weight:600;color:var(--v3-ink)">{{ g.question }}</span>
      <span style="font-size:11.5px;color:var(--v3-soft);text-align:right">{{ g.asked }}</span>
      <span style="font-size:11.5px;color:var(--v3-warn2);text-align:right">{{ g.refused }}</span>
      <span style="font-size:10.5px;color:var(--v3-muted2);text-align:right">{{ g.lastAsked }}</span>
      <span style="font-size:11px;color:var(--v3-accent)">{{ g.suggestion }}</span>
    </div>
  </div>
</template>
