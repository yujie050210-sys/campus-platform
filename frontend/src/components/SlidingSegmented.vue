<script setup lang="ts">
/**
 * Sliding Indicator 液态分段指示器（docs/动效设计规范.md §2-2）
 *
 * 为什么要有它：三段是页面的主状态，原来只是「背景色瞬移」，看不出选中态从哪滑来。
 * 实现：共享指示器绝对定位层，只做 translateX + width（指示器本身无文字，
 * ≤4 项、≤200px 范围内，200ms 实测无掉帧；这是规范里唯一允许 width 过渡的地方）。
 */
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";

const props = defineProps<{
  modelValue: string;
  options: { value: string; label: string }[];
  /** 分组标签，给读屏用 */
  label?: string;
}>();

const emit = defineEmits<{ (event: "update:modelValue", value: string): void }>();

const root = ref<HTMLElement | null>(null);
const x = ref(0);
const width = ref(0);
const ready = ref(false);

function measure() {
  const el = root.value;
  if (!el) return;
  const index = props.options.findIndex((item) => item.value === props.modelValue);
  const buttons = el.querySelectorAll<HTMLElement>("button");
  const target = buttons[index] ?? buttons[0];
  if (!target) return;
  const host = el.getBoundingClientRect();
  const rect = target.getBoundingClientRect();
  x.value = rect.left - host.left - el.clientLeft;
  width.value = rect.width;
  ready.value = true;
}

function select(value: string) {
  if (value !== props.modelValue) emit("update:modelValue", value);
}

watch(
  () => props.modelValue,
  () => void nextTick(measure),
);

watch(
  () => props.options.length,
  () => void nextTick(measure),
);

onMounted(() => {
  void nextTick(measure);
  window.addEventListener("resize", measure);
  // 字体替换（PingFang / 雅黑回退）会改变按钮宽度，指示器要重新量一次
  if (typeof document !== "undefined" && document.fonts) {
    void document.fonts.ready.then(() => measure());
  }
});

onBeforeUnmount(() => window.removeEventListener("resize", measure));
</script>

<template>
  <div ref="root" class="segmented is-sliding" role="group" :aria-label="label || '分段选择'">
    <span
      class="segmented__indicator"
      :class="{ 'is-ready': ready }"
      :style="{ transform: `translateX(${x}px)`, width: `${width}px` }"
      aria-hidden="true"
    />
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
.segmented.is-sliding {
  position: relative;
  /* 交给基类 .segmented 的 padding / 底色，这里只加一层指示器 */
}

.segmented__indicator {
  position: absolute;
  top: 3px;
  left: 0;
  height: calc(100% - 6px);
  border-radius: var(--radius-pill);
  background-color: var(--color-card);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.06);
  opacity: 0;
  pointer-events: none;
  /* 规范允许的唯一 width 过渡：≤4 项、指示器内无文字 */
  transition:
    transform var(--dur-base) var(--ease-standard),
    width var(--dur-base) var(--ease-standard),
    opacity var(--dur-fast) var(--ease-standard);
}

.segmented__indicator.is-ready {
  opacity: 1;
}

/* 指示器已经承担了「选中」的视觉，按钮本身不再画背景（基类的 .active 只保留排版） */
.segmented.is-sliding button.active {
  background-color: transparent;
  box-shadow: none;
}

.segmented__item {
  position: relative;
  z-index: 1;
  transition: color var(--dur-fast) var(--ease-standard);
}

@media (prefers-reduced-motion: reduce) {
  .segmented__indicator {
    transition: opacity var(--dur-fast) var(--ease-standard);
  }
}
</style>
