<script setup lang="ts">
import { Check } from "lucide-vue-next";
defineProps<{ steps: { name: string; det: string; meta?: string; state: "done" | "cur" | "todo" }[] }>();
</script>
<template>
  <div style="display:flex;flex-direction:column;gap:14px">
    <div v-for="(s, i) in steps" :key="s.name" style="display:flex;gap:12px;align-items:flex-start">
      <span class="v3-stepnum" :class="s.state"><Check v-if="s.state === 'done'" :size="11" /><template v-else>{{ i + 1 }}</template></span>
      <span style="flex:1;display:flex;flex-direction:column;gap:2px">
        <span style="font-size:12.5px;font-weight:600" :style="{ color: s.state === 'cur' ? 'var(--v3-ink)' : 'var(--v3-soft)' }">{{ s.name }}</span>
        <span style="font-size:11.5px;color:var(--v3-muted)">{{ s.det }}</span>
        <span v-if="s.meta" style="font-size:10px;color:var(--v3-muted2)">{{ s.meta }}</span>
      </span>
    </div>
  </div>
</template>