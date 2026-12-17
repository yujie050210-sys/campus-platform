<script setup lang="ts">
/**
 * 分段选择（R7 §71）：每个选中项自己画实底，没有共享指示器，也不测量尺寸。
 * 选中态直接到位；v-model、role=group 与 aria-pressed 保持不变。
 */
const props = defineProps<{
  modelValue: string;
  options: { value: string; label: string }[];
  /** 分组标签，给读屏用 */
  label?: string;
}>();

const emit = defineEmits<{ (event: "update:modelValue", value: string): void }>();

function select(value: string) {
  if (value !== props.modelValue) emit("update:modelValue", value);
}
</script>

<template>
  <div class="segmented" role="group" :aria-label="label || '分段选择'">
    <button
      v-for="item in options"
      :key="item.value"
      class="segmented__item"
      :class="{ active: item.value === modelValue }"
      type="button"
      :aria-pressed="item.value === modelValue"
      @click="select(item.value)"
    >
      {{ item.label }}
    </button>
  </div>
</template>

<style scoped>
/* 选中底由全局 .segmented button.active 画（实底 + 1px 线）；这里只管墨色过渡。 */
.segmented__item {
  transition: color var(--dur-fast) var(--ease-standard);
}
</style>
