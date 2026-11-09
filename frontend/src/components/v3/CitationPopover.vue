<script setup lang="ts">
import { FileText, X } from "lucide-vue-next";
defineProps<{ text: string; source: string; version: string; effectiveAt: string }>();
const emit = defineEmits<{ close: [] }>();
</script>
<template>
  <div class="v3-card" style="background:var(--v3-table);display:flex;flex-direction:column;gap:8px;max-width:320px">
    <span style="display:flex;gap:6px;align-items:center">
      <FileText :size="13" color="var(--v3-accent)" />
      <b style="flex:1;font-size:12px;color:var(--v3-ink)">{{ source }}</b>
      <button type="button" aria-label="关闭引用" style="border:0;background:transparent;cursor:pointer;color:var(--v3-muted)" @click="emit('close')"><X :size="13" /></button>
    </span>
    <span style="font-size:11.5px;color:var(--v3-soft);line-height:1.6">{{ text }}</span>
    <span style="font-size:10px;color:var(--v3-muted2)">{{ version }} · {{ effectiveAt }} 生效</span>
  </div>
</template>