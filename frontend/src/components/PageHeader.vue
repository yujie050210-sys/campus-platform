<script lang="ts">
import type { InjectionKey } from "vue";

/** 父级页面已提供顶层 h1 时，子页嵌入的 PageHeader 自动降级为二级章节头，避免重复 h1。 */
export const PAGE_HEADER_EMBEDDED: InjectionKey<boolean> = Symbol("page-header-embedded");
</script>

<script setup lang="ts">
/**
 * Magpie 页面头：eyebrow / h1(clamp(30px,4vw,42px) 680 lh1.1) / sub(17-18px ink2) / actions。
 * 全站唯一 h1[data-page-title] 由此组件输出；嵌入子页时通过 PAGE_HEADER_EMBEDDED 自动渲染 h2。
 */
import { computed, inject } from "vue";

const props = withDefaults(
  defineProps<{
    eyebrow?: string;
    title: string;
    subtitle?: string;
    embedded?: boolean;
  }>(),
  { embedded: undefined },
);

const inheritedEmbedded = inject(PAGE_HEADER_EMBEDDED, false);
const isEmbedded = computed(() =>
  props.embedded !== undefined ? props.embedded : inheritedEmbedded,
);
</script>

<template>
  <header class="page-head" :class="{ 'page-head--embedded': isEmbedded }">
    <div class="page-head__body">
      <p v-if="eyebrow" class="eyebrow">{{ eyebrow }}</p>
      <h2 v-if="isEmbedded" class="page-head__section-title">{{ title }}</h2>
      <h1 v-else class="page-head__title" data-page-title tabindex="-1">{{ title }}</h1>
      <p v-if="subtitle" class="page-head__sub">{{ subtitle }}</p>
    </div>
    <div v-if="$slots.actions" class="cta page-head__actions">
      <slot name="actions" />
    </div>
  </header>
</template>
