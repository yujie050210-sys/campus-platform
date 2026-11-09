<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { loadGraduation, type GraduationSummary } from "../mock/features";
import { buildSecondClassSuggestion, type Activity } from "../features/suggestion";
import SegmentGauge from "../components/v3/SegmentGauge.vue";
import CiteChip from "../components/v3/CiteChip.vue";
import StepList from "../components/v3/StepList.vue";
import ComputedSuggestionCard from "../components/v3/ComputedSuggestionCard.vue";
const data = ref<GraduationSummary | null>(null);
onMounted(async () => { data.value = await loadGraduation(); });
const acts: Activity[] = [ { id: "vol", name: "志愿服务", points: 2, month: "2026-11" }, { id: "comp", name: "学科竞赛", points: 1.5, month: "2026-11" } ];
const suggestion = computed(() => data.value ? buildSecondClassSuggestion(data.value.secondClass[0], data.value.secondClass[1], acts) : null);
const pct = computed(() => data.value ? Math.round((data.value.items.filter((i) => i.status === "ok").length / data.value.items.length) * 100) : 0);
const statusColor = (s: string) => s === "ok" ? "var(--v3-ok)" : s === "doing" ? "var(--v3-warn2)" : "var(--v3-muted2)";
const statusText = (s: string) => s === "ok" ? "达标" : s === "doing" ? "进行中" : "待完成";
const flow = [ { name: "自查学分与绩点", det: "", state: "done" as const }, { name: "补齐第二课堂学分", det: "", state: "cur" as const }, { name: "完成毕业设计（论文）", det: "", state: "todo" as const }, { name: "毕业资格预审", det: "", state: "todo" as const }, { name: "领取毕业证与学位证", det: "", state: "todo" as const } ];
</script>
<template>
  <div v-if="data" style="display:flex;flex-direction:column;gap:22px">
    <div class="v3-hero">
      <div style="flex:1;display:flex;flex-direction:column;gap:13px">
        <span style="font-size:10.5px;font-weight:600;color:var(--v3-muted)">毕业进度总览 <span style="color:var(--v3-muted2)">GRADUATION</span></span>
        <span><span class="v3-hero__lead">还差 {{ data.items.filter(i => i.status !== "ok").length }} 项</span><span class="v3-hero__rest"> 达成毕业要求</span></span>
        <span style="display:flex;gap:8px">
          <span class="v3-chip">总学分 <b style="color:var(--v3-warn)">{{ data.credits[0] }}/{{ data.credits[1] }}</b></span>
          <span class="v3-chip">第二课堂 <b style="color:var(--v3-warn)">{{ data.secondClass[0] }}/{{ data.secondClass[1] }}</b></span>
        </span>
      </div>
      <SegmentGauge :value="pct" label="达标进度" :count="`${data.items.filter(i => i.status === 'ok').length} / ${data.items.length} 项达标`" />
    </div>
    <div class="v3-table">
      <div v-for="i in data.items" :key="i.key" class="v3-table__row" :style="{ gridTemplateColumns: '1fr 120px 70px 24px' }">
        <span><span style="display:block;font-size:13.5px;font-weight:600;color:var(--v3-ink)">{{ i.name }}</span><span style="font-size:11.5px;color:var(--v3-muted)">{{ i.detail }}</span></span>
        <span style="font-size:11.5px;color:var(--v3-soft);text-align:right">{{ i.current }}</span>
        <span style="font-size:11.5px;font-weight:600" :style="{ color: statusColor(i.status) }">{{ statusText(i.status) }}</span>
        <span :title="i.sourceRef" style="display:block;max-width:24px;overflow:hidden;white-space:nowrap"><CiteChip :text="i.sourceRef" /></span>
      </div>
    </div>
    <Teleport to="#app-rail">
      <div style="display:flex;flex-direction:column;gap:16px">
        <div class="v3-card"><StepList :steps="flow" /></div>
        <ComputedSuggestionCard v-if="suggestion" :body="suggestion.body" button="生成补齐计划" @action="$router.push('/assistant')" />
      </div>
    </Teleport>
  </div>
</template>