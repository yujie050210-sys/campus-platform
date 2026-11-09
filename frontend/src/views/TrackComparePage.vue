<script setup lang="ts">
import { onMounted, ref } from "vue";
import { loadSchools } from "../mock/reader";
const schools = ref<Awaited<ReturnType<typeof loadSchools>>>([]);
onMounted(async () => { schools.value = await loadSchools(); });
</script>
<template>
  <div style="display:flex;flex-direction:column;gap:10px">
    <div style="display:flex;align-items:center;gap:8px">
      <b style="font-size:13.5px;color:var(--v3-ink)">选校对比</b>
      <span style="padding:1px 8px;border-radius:99px;background:var(--v3-cite-bg);font-size:10px;color:var(--v3-ink)">演示模型</span>
      <span style="font-size:10.5px;color:var(--v3-muted2)">复试线/报录比为虚构数据，仅作功能演示</span>
    </div>
    <div style="display:flex;gap:12px">
      <div v-for="s in schools" :key="s.name" class="v3-card cmp-col" style="flex:1">
        <b style="font-size:13.5px;color:var(--v3-ink)">{{ s.name }}</b>
        <div style="margin-top:10px;display:flex;flex-direction:column;gap:6px;font-size:11.5px">
          <span style="display:flex;justify-content:space-between"><span style="color:var(--v3-muted)">复试线</span><b style="color:var(--v3-ink)">{{ s.line }}</b></span>
          <span style="display:flex;justify-content:space-between"><span style="color:var(--v3-muted)">报录比</span><b style="color:var(--v3-ink)">{{ s.ratio }}</b></span>
          <span style="display:flex;justify-content:space-between"><span style="color:var(--v3-muted)">专业课</span><b style="color:var(--v3-ink)">{{ s.subject }}</b></span>
        </div>
      </div>
    </div>
  </div>
</template>
