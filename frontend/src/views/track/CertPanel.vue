<script setup lang="ts">
import { onMounted, ref } from "vue";
import { Check } from "lucide-vue-next";
import { loadCert } from "../../mock/features";
import { fetchOverview, type TrackOverview } from "../../api/tracks";
import SegmentGauge from "../../components/v3/SegmentGauge.vue";
const d = ref<Awaited<ReturnType<typeof loadCert>> | null>(null);
const ov = ref<TrackOverview | null>(null);
onMounted(async () => {
  d.value = await loadCert();
  try { ov.value = await fetchOverview(); } catch { ov.value = null; }
});
const heatColor = (l: number) => l === 3 ? "var(--v3-accent)" : l === 2 ? "#2f72c880" : "#2f72c840";
</script>
<template>
  <div v-if="d" style="display:flex;flex-direction:column;gap:18px">
    <div class="v3-hero">
      <div style="flex:1">
        <span class="v3-hero__lead">{{ d.days }} 天</span><span class="v3-hero__rest"> 后 CET-6 笔试</span>
        <span class="v3-chip" data-demo-scope="static" style="margin-left:8px;height:20px;font-size:9px">演示示例</span>
      </div>
      <div style="display:flex;flex-direction:column;align-items:flex-end;gap:4px">
        <SegmentGauge :value="ov ? ov.progress : d.progress" label="学习总进度" :count="ov ? `${ov.done} / ${ov.total} 任务完成` : `${d.done} / ${d.total} 任务完成`" />
        <span v-if="!ov" class="v3-chip" data-demo-scope="live" style="height:20px;font-size:9px">演示示例</span>
      </div>
    </div>
    <div style="display:flex;flex-direction:column;gap:8px">
      <span class="v3-chip" data-demo-scope="static" style="align-self:flex-start;height:20px;font-size:9px">演示示例</span>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
        <div v-for="t in d.targets" :key="t.name" class="v3-card">
          <span style="display:flex;gap:8px;align-items:center"><span style="flex:1;font-size:13.5px;font-weight:600;color:var(--v3-ink)">{{ t.name }}</span><span class="v3-chip" style="height:20px;font-size:8px">{{ t.tag }}</span></span>
          <span style="display:block;font-size:11.5px;color:var(--v3-muted);margin-top:6px">{{ t.scope }}</span>
          <span style="display:block;font-size:11.5px;color:var(--v3-soft);margin-top:6px">{{ t.progress > 0 ? t.progress + "%" : "未开始" }} · {{ t.ddl }}</span>
        </div>
      </div>
    </div>
    <div class="v3-card" style="display:flex;flex-direction:column">
      <div>
        <span class="v3-chip" data-demo-scope="static" style="height:20px;font-size:9px;margin-bottom:4px">演示示例</span>
        <div v-for="c in d.checks" :key="c.name" style="display:flex;gap:11px;align-items:center;height:40px;border-bottom:1px solid #ffffff8c">
          <span style="width:18px;height:18px;border-radius:6px;display:flex;align-items:center;justify-content:center" :style="{ background: c.done ? 'var(--v3-ok)' : '#ffffff99' }"><Check v-if="c.done" :size="11" style="color:var(--v3-ok-ink)" /></span>
          <span style="flex:1;font-size:12px" :style="{ color: c.done ? 'var(--v3-faint)' : 'var(--v3-ink)' }">{{ c.name }}</span>
          <span style="font-size:9.5px;color:var(--v3-faint)">{{ c.meta }}</span>
        </div>
      </div>
      <span v-if="!ov" class="v3-chip" data-demo-scope="live" style="align-self:flex-start;margin-top:10px;height:20px;font-size:9px">演示示例</span>
      <div data-testid="cert-heat-row" style="display:flex;gap:12px;align-items:center;margin-top:10px">
        <span style="font-size:10.5px;color:var(--v3-muted)">近 7 天</span>
        <span style="display:flex;gap:5px;flex:1"><span v-for="(l, i) in (ov ? ov.heat : d.heat)" :key="i" data-testid="cert-heat-cell" style="flex:1;height:22px;border-radius:6px" :style="{ background: heatColor(l) }" /></span>
        <span style="font-size:11px;font-weight:700;color:var(--v3-accent)">连续 {{ ov ? ov.streak : d.streak }} 天</span>
      </div>
    </div>
  </div>
</template>
