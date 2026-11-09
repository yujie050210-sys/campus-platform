<script setup lang="ts">
defineProps<{ oldVersion: string; newVersion: string; changes: { field: string; old: string; new: string }[] }>();
</script>
<template>
  <div class="v3-card">
    <span style="font-size:12.5px;font-weight:600;color:var(--v3-ink)">版本差异 {{ oldVersion }} → {{ newVersion }}</span>
    <div v-for="c in changes" :key="c.field" style="display:flex;gap:8px;align-items:center;margin-top:8px;font-size:11.5px">
      <span style="flex:1;color:var(--v3-muted)">{{ c.field }}</span>
      <span style="color:var(--v3-faint);text-decoration:line-through">{{ c.old }}</span>
      <span style="color:var(--v3-accent);font-weight:600">{{ c.new }}</span>
    </div>
  </div>
</template>