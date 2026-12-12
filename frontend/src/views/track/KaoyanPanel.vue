<script setup lang="ts">
import { onMounted, ref } from "vue";
import { loadKaoyan } from "../../mock/features";
import { fetchOverview, type TrackOverview } from "../../api/tracks";
import SegmentGauge from "../../components/v3/SegmentGauge.vue";
import StepList from "../../components/v3/StepList.vue";
const d = ref<Awaited<ReturnType<typeof loadKaoyan>> | null>(null);
const ov = ref<TrackOverview | null>(null);
onMounted(async () => {
  d.value = await loadKaoyan();
  try { ov.value = await fetchOverview(); } catch { ov.value = null; }
});
const road = [ { name: "基础阶段", det: "教材过一遍 + 基础笔记", state: "done" as const }, { name: "强化阶段", det: "专题突破 + 习题册", state: "done" as const }, { name: "真题阶段", det: "近 15 年真题套卷 + 错题归因", state: "cur" as const }, { name: "冲刺阶段", det: "模拟卷 + 背诵押题", state: "todo" as const } ];
</script>
<template>
  <div v-if="d" style="display:flex;flex-direction:column;gap:18px">
    <div class="v3-hero">
      <div style="flex:1">
        <span class="v3-hero__lead">{{ d.days }} 天</span><span class="v3-hero__rest"> 后初试 · {{ d.school }}</span>
        <span class="v3-chip" data-demo-scope="static" style="margin-left:8px;height:20px;font-size:9px">演示示例</span>
      </div>
      <div style="display:flex;flex-direction:column;align-items:flex-end;gap:4px">
        <SegmentGauge :value="ov ? ov.progress : d.progress" label="学习总进度" :count="ov ? `${ov.done} / ${ov.total} 任务完成` : `${d.done} / ${d.total} 任务完成`" />
        <span v-if="!ov" class="v3-chip" data-demo-scope="live" style="height:20px;font-size:9px">演示示例</span>
      </div>
    </div>
    <RouterLink to="/track/compare" style="display:inline-flex;align-items:center;align-self:flex-start;height:30px;padding:0 12px;border-radius:99px;background:var(--v3-cite-bg);color:var(--v3-accent);font-size:11.5px;text-decoration:none;white-space:nowrap">选校对比：复试线 / 报录比 / 专业课</RouterLink>
    <div style="display:flex;flex-direction:column;gap:8px">
      <span class="v3-chip" data-demo-scope="static" style="align-self:flex-start;height:20px;font-size:9px">演示示例</span>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
        <div v-for="s in d.subjects" :key="s.code" class="v3-card">
          <span style="display:flex;gap:8px;align-items:center"><b style="padding:0 7px;height:20px;border-radius:6px;background:#2f72c81f;color:var(--v3-accent);font-size:9px">{{ s.code }}</b><span style="font-size:13.5px;font-weight:600;color:var(--v3-ink)">{{ s.name }}</span></span>
          <span style="display:block;font-size:11.5px;color:var(--v3-muted);margin-top:6px">{{ s.scope }}</span>
          <span style="display:block;font-size:11.5px;color:var(--v3-soft);margin-top:6px">{{ s.progress }}% · {{ s.source }}</span>
        </div>
      </div>
    </div>
    <div class="v3-card" style="display:flex;flex-direction:column;gap:8px">
      <span class="v3-chip" data-demo-scope="static" style="align-self:flex-start;height:20px;font-size:9px">演示示例</span>
      <StepList :steps="road" />
    </div>
  </div>
</template>
