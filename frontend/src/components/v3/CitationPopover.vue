<script setup lang="ts">
import { onMounted, ref } from "vue";
import { FileText, X } from "lucide-vue-next";
defineProps<{ text: string; source: string; version: string; effectiveAt: string }>();
const emit = defineEmits<{ close: [] }>();

const closeButton = ref<HTMLButtonElement | null>(null);

// 打开即把焦点移入浮层，Esc 可关闭；关闭后的焦点归还由使用方负责。
onMounted(() => closeButton.value?.focus());

function onKeydown(event: KeyboardEvent) {
  if (event.key === "Escape") {
    event.stopPropagation();
    emit("close");
  }
}
</script>
<template>
  <div
    class="v3-card citation-popover"
    role="dialog"
    aria-label="引用详情"
    tabindex="-1"
    style="display: flex; flex-direction: column; gap: 8px"
    @keydown="onKeydown"
  >
    <span style="display: flex; gap: 6px; align-items: center">
      <FileText :size="13" color="var(--v3-accent)" />
      <b style="flex: 1; font-size: 12px; color: var(--v3-ink)">{{ source }}</b>
      <button
        ref="closeButton"
        type="button"
        aria-label="关闭引用"
        style="border: 0; background: transparent; cursor: pointer; color: var(--v3-muted)"
        @click="emit('close')"
      >
        <X :size="13" />
      </button>
    </span>
    <span style="font-size: 11.5px; color: var(--v3-soft); line-height: 1.6">{{ text }}</span>
    <span style="font-size: 10px; color: var(--v3-muted2)">{{ version }} · {{ effectiveAt }} 生效</span>
  </div>
</template>

<style scoped>
.citation-popover {
  max-width: 320px;
  background: var(--v3-table);
}
</style>
