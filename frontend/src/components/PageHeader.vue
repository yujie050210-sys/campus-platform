<script setup lang="ts">
/**
 * 页面引题：V4 的标题在窗口顶栏，页面内只保留说明与操作。
 * 保留 title 作为无障碍标题（视觉隐藏），避免出现第二个 h1。
 */
defineProps<{
  eyebrow?: string;
  title: string;
  subtitle?: string;
}>();
</script>

<template>
  <header v-if="subtitle || eyebrow || $slots.actions" class="page-intro">
    <div class="page-intro__text">
      <h2 class="sr-only">{{ title }}</h2>
      <p v-if="eyebrow" class="page-intro__eyebrow">{{ eyebrow }}</p>
      <p v-if="subtitle" class="page-intro__sub">{{ subtitle }}</p>
    </div>
    <div v-if="$slots.actions" class="page-intro__actions">
      <slot name="actions" />
    </div>
  </header>
</template>
