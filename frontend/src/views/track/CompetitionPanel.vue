<script setup lang="ts">
import { onMounted, ref } from "vue";
import { loadCompetition } from "../../mock/features";
import { fetchOverview, type TrackOverview } from "../../api/tracks";
import SegmentGauge from "../../components/v3/SegmentGauge.vue";
import StepList from "../../components/v3/StepList.vue";
const d = ref<Awaited<ReturnType<typeof loadCompetition>> | null>(null);
const ov = ref<TrackOverview | null>(null);
onMounted(async () => {
  d.value = await loadCompetition();
  try { ov.value = await fetchOverview(); } catch { ov.value = null; }
});
const road = [ { name: "报名与组队", det: "完成省赛报名，确认参赛组别", state: "done" as const }, { name: "基础算法刷题", det: "枚举 / 排序 / 搜索 / 动态规划，每日 2 题", state: "cur" as const }, { name: "历年真题模拟", det: "近 5 年省赛真题，限时 4 小时套卷", state: "todo" as const }, { name: "赛前冲刺", det: "错题回看 + 模板整理 + 模拟赛", state: "todo" as const } ];
</script>
<template>
  <div v-if="d" style="display:flex;flex-direction:column;gap:18px">
    <div class="v3-hero">
      <div style="flex:1">
        <span class="v3-hero__lead">{{ d.days }} 天</span><span class="v3-hero__rest"> 后蓝桥杯省赛</span>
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
        <div v-for="c in d.competitions" :key="c.name" class="v3-card">
          <span style="display:flex;gap:8px;align-items:center"><span style="flex:1;font-size:13.5px;font-weight:600;color:var(--v3-ink)">{{ c.name }}</span><span class="v3-chip" style="height:20px;font-size:8px">{{ c.level }}</span></span>
          <span style="display:block;font-size:11.5px;color:var(--v3-muted);margin-top:6px">{{ c.meta }}</span>
          <span style="display:block;font-size:11.5px;color:var(--v3-soft);margin-top:6px">匹配度 {{ c.match }}% · {{ c.ddl }}</span>
          <span style="display:block;margin-top:6px;font-size:11px;font-weight:600" :style="{ color: c.joined ? 'var(--v3-ok)' : 'var(--v3-accent)' }">{{ c.joined ? "已加入" : "加入赛道" }}</span>
        </div>
      </div>
    </div>
    <div class="v3-card" style="display:flex;flex-direction:column;gap:8px">
      <span class="v3-chip" data-demo-scope="static" style="align-self:flex-start;height:20px;font-size:9px">演示示例</span>
      <StepList :steps="road" />
    </div>
  </div>
</template>
