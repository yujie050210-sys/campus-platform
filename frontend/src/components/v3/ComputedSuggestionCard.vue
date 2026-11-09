<script setup lang="ts">
import { Sparkles } from "lucide-vue-next";
defineProps<{ title?: string; body: string; button: string }>();
const emit = defineEmits<{ action: [] }>();
</script>
<template>
  <div class="v3-suggest">
    <span style="display:flex;gap:7px;align-items:center;font-size:12.5px;font-weight:600;color:var(--v3-deep)"><Sparkles :size="13" />{{ title || "AI 建议" }}</span>
    <span style="font-size:12px;color:var(--v3-soft);line-height:1.6">{{ body }}</span>
    <button type="button" style="height:32px;border:0;border-radius:16px;background:var(--v3-btn-ghost-bg);color:var(--v3-accent);font-size:12px;font-weight:600;cursor:pointer" @click="emit('action')">{{ button }}</button>
  </div>
</template>