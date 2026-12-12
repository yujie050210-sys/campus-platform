<script setup lang="ts">
import { onMounted, ref } from "vue";
import { fetchSchools, type TrackSchoolItem } from "../api/tracks";

const loading = ref(true);
const failed = ref(false);
const items = ref<TrackSchoolItem[]>([]);

onMounted(async () => {
  try {
    items.value = (await fetchSchools()).items;
  } catch {
    failed.value = true;
  } finally {
    loading.value = false;
  }
});

const lineText = (s: TrackSchoolItem) =>
  s.retest_line === null ? "未公布" : String(s.retest_line);

const ratioText = (s: TrackSchoolItem) =>
  s.admission_ratio === null || !s.admission_ratio.trim() ? "未公布" : s.admission_ratio.trim();

const subjectText = (s: TrackSchoolItem) =>
  s.exam_subject.trim() ? s.exam_subject.trim() : "未公布";

const sourceLabel = (s: TrackSchoolItem): string | null => {
  const label = (s.source_ref as { label?: unknown } | null | undefined)?.label;
  return typeof label === "string" && label.trim() ? label.trim() : null;
};

const reasonText = (s: TrackSchoolItem): string | null => {
  if (s.status !== "unknown") return null;
  if (s.reason_code === "source_missing") return "来源缺失，数值未公布";
  if (s.reason_code === "source_blocked") return "来源不可用，数值未公布";
  if (s.reason_code === "field_unpublished") return "原件未公布该字段";
  return null;
};
</script>
<template>
  <div style="display:flex;flex-direction:column;gap:10px">
    <div v-if="loading" style="font-size:12px;color:var(--v3-muted)">加载中…</div>
    <div v-else-if="failed" style="font-size:12px;color:var(--v3-muted)">选校数据加载失败，请稍后重试</div>
    <div v-else-if="items.length === 0" style="font-size:12px;color:var(--v3-muted)">暂无选校规则，请联系管理员维护</div>
    <div v-else class="cmp-grid">
      <div v-for="s in items" :key="s.id" class="v3-card cmp-col">
        <b style="font-size:13.5px;color:var(--v3-ink)">{{ s.school_name }}</b>
        <div style="margin-top:4px;font-size:12px;color:var(--v3-muted)">{{ s.major_name }}</div>
        <div style="margin-top:10px;display:flex;flex-direction:column;gap:6px;font-size:11.5px">
          <span style="display:flex;justify-content:space-between"><span style="color:var(--v3-muted)">复试线</span><b data-testid="school-line" style="color:var(--v3-ink)">{{ lineText(s) }}</b></span>
          <span style="display:flex;justify-content:space-between"><span style="color:var(--v3-muted)">报录比</span><b data-testid="school-ratio" style="color:var(--v3-ink)">{{ ratioText(s) }}</b></span>
          <span style="display:flex;justify-content:space-between"><span style="color:var(--v3-muted)">专业课</span><b data-testid="school-subject" style="color:var(--v3-ink)">{{ subjectText(s) }}</b></span>
        </div>
        <div v-if="reasonText(s)" data-testid="school-reason" style="margin-top:8px;font-size:10.5px;color:var(--v3-muted2)">{{ reasonText(s) }}</div>
        <div v-if="sourceLabel(s)" data-testid="school-source" style="margin-top:6px;font-size:10.5px;color:var(--v3-muted)">来源：{{ sourceLabel(s) }}</div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.cmp-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
}

.cmp-col {
  flex: 1 1 180px;
  min-width: 0;
}
</style>
