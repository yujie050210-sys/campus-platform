<script setup lang="ts">
import { computed } from "vue";
const props = defineProps<{ value: number; label: string; count: string; note?: string }>();
const filled = computed(() => Math.round((Math.min(100, Math.max(0, props.value)) / 100) * 8));
</script>
<template>
  <div class="v3-gauge">
    <span style="font-size:10.5px;color:var(--v3-muted)">{{ label }}</span>
    <span class="v3-gauge__num">{{ value }}<small style="font-size:17px;color:var(--v3-muted)">%</small></span>
    <div class="v3-gauge__segs"><span v-for="i in 8" :key="i" class="v3-gauge__seg" :class="{ 'is-on': i <= filled }" /></div>
    <span style="font-size:12.5px;font-weight:600;color:var(--v3-ink)">{{ count }}</span>
    <span v-if="note" style="font-size:10.5px;color:var(--v3-muted2)">{{ note }}</span>
  </div>
</template>