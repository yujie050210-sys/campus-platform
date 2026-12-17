<script lang="ts">
import type { InjectionKey } from "vue";

/** 父级页面已提供顶层 h1 时，子页嵌入的 PageHeader 自动降级为二级章节头，避免重复 h1。 */
export const PAGE_HEADER_EMBEDDED: InjectionKey<boolean> = Symbol("page-header-embedded");
</script>

<script setup lang="ts">
/**
 * R9 压平页面头（Magpie 桌面应用刻度）：
 * h1 24–30px（保留全站唯一 data-page-title），eyebrow 与 subtitle 收成一行 12px 弱说明，
 * 右侧放紧凑 28–30px 操作区。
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
      <div class="page-head__title-row">
        <h2 v-if="isEmbedded" class="page-head__section-title">{{ title }}</h2>
        <h1 v-else class="page-head__title" data-page-title tabindex="-1">{{ title }}</h1>
        <slot name="title-extra" />
      </div>
      <p v-if="eyebrow || subtitle" class="page-head__meta">
        <span v-if="eyebrow" class="page-head__eyebrow">{{ eyebrow }}</span>
        <span v-if="eyebrow && subtitle" class="page-head__sep" aria-hidden="true">·</span>
        <span v-if="subtitle">{{ subtitle }}</span>
      </p>
    </div>
    <div v-if="$slots.actions" class="cta page-head__actions">
      <slot name="actions" />
    </div>
  </header>
</template>
