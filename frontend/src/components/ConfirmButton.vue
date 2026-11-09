<script setup lang="ts">
/**
 * Inline Confirm 就地确认（docs/动效设计规范.md §3.4 + 审查 U3）
 *
 * 为什么不是 window.confirm：打断节奏、与整套语汇冲突。
 * 为什么做成组件而不是 v-if 换按钮：
 *   1. 同一 DOM 节点换文案 → 焦点永不丢失（归档是不可撤销的服务端写入）；
 *   2. 取消途径三条：Esc / 失焦 / 点击外部；
 *   3. 不做 3s 自动回退（WCAG 2.2.1：静默回退会让读屏与运动障碍用户判定「按钮坏了」）。
 *
 * 宽度防抖：用隐藏的测量尺一次量出「两态较宽者」写死 min-width，
 * 而不是切换后再量（切换后量两次都是同一态，等于没量），也不用 width 过渡。
 */
import { onBeforeUnmount, onMounted, ref, watch } from "vue";

const props = withDefaults(
  defineProps<{
    label: string;
    confirmLabel?: string;
    disabled?: boolean;
  }>(),
  { confirmLabel: "确认归档？", disabled: false },
);

const emit = defineEmits<{ (event: "confirm"): void; (event: "cancel"): void }>();

const btn = ref<HTMLButtonElement | null>(null);
const ruler = ref<HTMLElement | null>(null);
const armed = ref(false);
const minWidth = ref(0);

function onPointerDownOutside(event: PointerEvent) {
  if (!armed.value) return;
  const target = event.target as Node | null;
  if (target && btn.value?.contains(target)) return;
  reset();
}

/** 隐藏测量尺里同时渲染两态文案，取较大者 + 按钮左右内边距/边框 */
function measure() {
  const el = btn.value;
  const box = ruler.value;
  if (!el || !box) return;
  const spans = Array.from(box.children) as HTMLElement[];
  if (!spans.length) return;
  const style = window.getComputedStyle(el);
  const chrome =
    parseFloat(style.paddingLeft) +
    parseFloat(style.paddingRight) +
    parseFloat(style.borderLeftWidth) +
    parseFloat(style.borderRightWidth);
  const text = Math.max(...spans.map((span) => span.getBoundingClientRect().width));
  minWidth.value = Math.ceil(text + chrome);
}

function arm() {
  armed.value = true;
  document.addEventListener("pointerdown", onPointerDownOutside, true);
}

function reset() {
  if (!armed.value) return;
  armed.value = false;
  document.removeEventListener("pointerdown", onPointerDownOutside, true);
  emit("cancel");
}

function onClick() {
  if (props.disabled) return;
  if (!armed.value) {
    arm();
    return;
  }
  reset();
  emit("confirm");
}

function onBlur() {
  // 焦点离开按钮即取消：读屏用户 Tab 走后不会留一个「已武装」的不可撤销按钮
  reset();
}

onMounted(measure);
watch(() => [props.label, props.confirmLabel], measure);
onBeforeUnmount(() => document.removeEventListener("pointerdown", onPointerDownOutside, true));
</script>

<template>
  <button
    ref="btn"
    class="confirm-btn"
    :class="{ 'is-armed': armed }"
    type="button"
    :disabled="disabled"
    :style="minWidth ? { minWidth: `${minWidth}px` } : undefined"
    @click="onClick"
    @blur="onBlur"
    @keydown.esc.stop="reset"
  >
    <span class="confirm-btn__label" aria-live="polite" aria-atomic="true">{{
      armed ? confirmLabel : label
    }}</span>
    <span ref="ruler" class="confirm-btn__ruler" aria-hidden="true">
      <span>{{ label }}</span>
      <span>{{ confirmLabel }}</span>
    </span>
  </button>
</template>

<style scoped>
.confirm-btn {
  position: relative;
}

.confirm-btn__label {
  display: inline-block;
  transition: opacity var(--dur-instant) var(--ease-standard);
}

/* 只用于测量，不参与布局、不可见、不响应指针 */
.confirm-btn__ruler {
  position: absolute;
  left: 0;
  top: 0;
  visibility: hidden;
  pointer-events: none;
  white-space: nowrap;
  font: inherit;
}

.confirm-btn__ruler > span {
  display: inline-block;
  white-space: nowrap;
}

.confirm-btn.is-armed {
  color: var(--color-danger);
}

/* 没有 .btn 类时给一个可用的兜底外观；带 .btn 时只补颜色 */
.confirm-btn:not(.btn) {
  border: 0;
  background-color: transparent;
  font-size: 13px;
  padding: 0;
}
</style>
