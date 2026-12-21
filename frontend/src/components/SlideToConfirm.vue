<script setup lang="ts">
/**
 * Slide to Confirm —— 结束专注（docs/动效设计规范.md §11.6 / v1.1.1）
 *
 * 这个组件有三条铁律，每条都对应一个真实踩过的坑，改之前先读完：
 *
 * ① 只有一个「激活出口」。
 *    鼠标点击 / 触屏 tap / 读屏双击 / 键盘回车，全部落到 activate()。
 *    pointerup 只做拖拽判定，tap 直接 return；keydown 只 preventDefault 后调 activate()。
 *    任何「两个出口」的写法都会让一次点击/一次回车走两遍 armed→confirm，一点就结束会话。
 *
 * ② 磨砂/手势/状态同进同退。
 *    纵向滚动、pointercancel、blur、Esc、6s 超时 → 都走 disarm()：
 *    清 armed + 清计时 + 播报「滑动已取消，会话继续」。只复位其中一半，就会出现
 *    「thumb 回位了但仍是 armed」→ 下一次单击把防护等级从两次静默降成一次。
 *
 * ③ role="button"，不是 slider。
 *    一次性动作没有「值」可调；ARIA slider 契约要求方向键调值，读屏用户会听到「滑块 0」，
 *    按方向键没反应，再按一次回车就把会话结束了。文本可见度只由状态决定，
 *    拖拽进度变量只碰 transform（一个变量承担两件事，加第三种状态必然再踩）。
 */
import { computed, nextTick, onBeforeUnmount, ref } from "vue";
import { Square } from "lucide-vue-next";

const props = withDefaults(
  defineProps<{
    hint?: string;
    disabled?: boolean;
  }>(),
  { hint: "向右滑动；或连点两次 / 连按两次回车", disabled: false },
);

const emit = defineEmits<{ (event: "confirm"): void }>();

const HINT_ID = "slide-confirm-hint";
const PAD = 4;
const THUMB = 44;
/** 硬阈值：只认 75%，不做释放速度补偿（那会削弱本组件唯一的防误触价值） */
const THRESHOLD = 0.75;
/** 50%–75% 松手要给反馈，否则用户判定「滑不动」 */
const NUDGE_MIN = 0.5;
const AXIS_LOCK = 8;
/** 6s：3s 同时落在「注意力漂移」和「二次激活耗时」两个窗口之外 */
const ARM_TIMEOUT = 6000;
const NUDGE_MS = 1200;

const track = ref<HTMLElement | null>(null);
const offset = ref(0);
const maxOffset = ref(0);
const dragging = ref(false);
const locked = ref(false);
const armed = ref(false);
const nudge = ref(false);
const announce = ref("");

let pressing = false;
let axis: "none" | "x" | "y" = "none";
let startX = 0;
let startY = 0;
let startOffset = 0;
let pointerId: number | null = null;
/** 全程最大横向位移：tap 判定只能用它，不能用末位移（拖出去再拖回来末值≈0） */
let dragMaxDx = 0;
/**
 * 拖拽结束后浏览器仍会派发一次原生 click，必须吞掉。
 * 复位点有三层（缺任一层都有洞）：
 *   1) onDown 首行 —— 指针用户的下一次手势
 *   2) activate() 先读后清 —— 读屏/AT 激活不产生 pointerdown，只有这层能兜
 *   3) 300ms 兜底 —— 某些引擎在移动幅度大时不派发尾随 click，
 *      不清就会「对读屏用户永久失效」（不报错、不可复现）。
 *      窗口不能放大到 800ms：尾随 click 紧随 pointerup，300ms 足够，
 *      更长会把「拖回后立刻用读屏激活」也一起吞掉。
 */
let suppressClick = false;
let armTimer = 0;
let nudgeTimer = 0;

/** 拖拽进度：只用于 thumb 位移与「拖拽中」的文案淡化，armed/locked 下不参与 */
const progress = computed(() => (maxOffset.value ? offset.value / maxOffset.value : 0));

const label = computed(() => {
  if (locked.value) return "已结束";
  if (nudge.value) return "再滑远一点，到 75% 结束";
  if (armed.value) return "再按一次确认结束";
  return "向右滑动结束";
});

/** 同一句连续播报不会被重读：先置空，下一 tick 再写入 */
function say(text: string) {
  announce.value = "";
  void nextTick(() => {
    announce.value = text;
  });
}

function measure() {
  const el = track.value;
  if (el) maxOffset.value = Math.max(0, el.clientWidth - THUMB - PAD * 2);
}

function clearArmTimer() {
  window.clearTimeout(armTimer);
  armTimer = 0;
}

function clearNudgeTimer() {
  window.clearTimeout(nudgeTimer);
  nudgeTimer = 0;
}

function clearNudge() {
  clearNudgeTimer();
  nudge.value = false;
}

function armTimerStart() {
  clearArmTimer();
  armTimer = window.setTimeout(() => disarm("timeout"), ARM_TIMEOUT);
}

function arm() {
  measure();
  clearNudge();
  armed.value = true;
  offset.value = maxOffset.value;
  armTimerStart();
  say("已就绪，再点一次结束专注");
}

/**
 * 唯一的取消入口。三条路径（超时 / Esc / 失焦）+ 手势中止都走这里，
 * 状态、计时、播报一次收敛。
 * `_reason` 只用于调用点可读性（"gesture" 表示用户没有取消意图）。
 */
function disarm(_reason?: "timeout" | "escape" | "blur" | "gesture") {
  const wasArmed = armed.value;
  clearArmTimer();
  armed.value = false;
  if (!locked.value) offset.value = 0;
  if (wasArmed) say("滑动已取消，会话继续");
}

function flashNudge() {
  offset.value = 0;
  nudge.value = true;
  say("再滑远一点，到 75% 结束");
  clearNudgeTimer();
  nudgeTimer = window.setTimeout(() => (nudge.value = false), NUDGE_MS);
}

function confirm() {
  if (locked.value || props.disabled) return;
  clearArmTimer();
  clearNudge();
  armed.value = false;
  locked.value = true;
  offset.value = maxOffset.value;
  emit("confirm");
}

/** 父组件请求失败时调用：把控件恢复到可用状态 */
function reset() {
  clearArmTimer();
  clearNudge();
  locked.value = false;
  armed.value = false;
  dragging.value = false;
  pressing = false;
  axis = "none";
  offset.value = 0;
  suppressClick = false;
}

function endPress(restore: boolean) {
  if (restore) offset.value = 0;
  dragging.value = false;
  pressing = false;
  axis = "none";
  if (pointerId !== null && track.value?.hasPointerCapture(pointerId)) {
    track.value.releasePointerCapture(pointerId);
  }
  pointerId = null;
}

function onDown(event: PointerEvent) {
  if (props.disabled || locked.value) return;
  if (event.pointerType === "mouse" && event.button !== 0) return;
  suppressClick = false;
  measure();
  clearNudge();
  // armed 状态下再按一次：刷新 6s 窗口（否则发呆 5s 再按只剩 1s）
  if (armed.value) armTimerStart();
  pressing = true;
  axis = "none";
  dragMaxDx = 0;
  startX = event.clientX;
  startY = event.clientY;
  startOffset = offset.value;
  pointerId = event.pointerId;
  (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
}

function onMove(event: PointerEvent) {
  if (!pressing) return;
  const dx = event.clientX - startX;
  const dy = event.clientY - startY;

  if (axis === "none") {
    if (Math.abs(dx) < AXIS_LOCK && Math.abs(dy) < AXIS_LOCK) return;
    if (Math.abs(dx) <= Math.abs(dy)) {
      // 纵向手势：交还页面滚动，同时把 armed 一并复位（同进同退）
      axis = "y";
      if (armed.value) disarm("gesture");
      endPress(true);
      return;
    }
    axis = "x";
    dragging.value = true;
    // 从 armed 态开始拖：先撤掉 armed，再从 0 处跟手，避免 thumb 跳一下
    if (armed.value) {
      disarm("gesture");
      startOffset = 0;
    }
  }
  if (axis !== "x") return;

  dragMaxDx = Math.max(dragMaxDx, Math.abs(dx));
  offset.value = Math.min(maxOffset.value, Math.max(0, startOffset + dx));
}

function onUp() {
  if (!pressing) return;
  const ratio = maxOffset.value ? offset.value / maxOffset.value : 0;
  endPress(false);

  // tap：什么都不做，交给唯一的 click 出口（在这里 arm 会变成「点一下=结束」）
  if (dragMaxDx < AXIS_LOCK) return;

  suppressClick = true;
  // 尾随 click 紧随 pointerup，300ms 足够；不能再长，否则会吞掉拖回后的读屏激活
  window.setTimeout(() => (suppressClick = false), 300);

  if (ratio >= THRESHOLD) {
    confirm();
    return;
  }
  if (ratio >= NUDGE_MIN) {
    flashNudge();
    return;
  }
  offset.value = 0;
}

/** 系统取消指针（切窗口 / 来电 / 手势被接管）：无条件复位，绝不 confirm */
function onCancel() {
  suppressClick = false;
  disarm("gesture");
  endPress(false);
}

/**
 * 唯一的激活出口：鼠标点击、触屏 tap、读屏双击（都派发 click）、键盘回车（keydown 转调）。
 */
function activate() {
  const skip = suppressClick;
  suppressClick = false; // 无条件先清，再判分支：任何「不清就退出」的分支都会留脏标志
  if (skip) return;
  if (props.disabled || locked.value) return;
  if (armed.value) confirm();
  else arm();
}

function onKeydown(event: KeyboardEvent) {
  if (props.disabled || locked.value) return;
  if (event.key === "Enter" || event.key === " " || event.key === "Spacebar") {
    event.preventDefault();
    activate();
    return;
  }
  if (event.key === "Escape" && armed.value) {
    event.preventDefault();
    disarm("escape");
  }
}

function onBlur() {
  disarm("blur");
}

onBeforeUnmount(() => {
  clearArmTimer();
  clearNudgeTimer();
});

defineExpose({ reset });
</script>

<template>
  <div class="slide-wrap">
    <div
      ref="track"
      class="slide-confirm"
      :class="{ 'is-dragging': dragging, 'is-armed': armed, 'is-locked': locked }"
      :style="{ '--p': String(Number(progress.toFixed(3))) }"
      role="button"
      tabindex="0"
      aria-label="结束专注"
      :aria-describedby="HINT_ID"
      :aria-disabled="disabled ? 'true' : undefined"
      @pointerdown="onDown"
      @pointermove="onMove"
      @pointerup="onUp"
      @pointercancel="onCancel"
      @click="activate"
      @keydown="onKeydown"
      @blur="onBlur"
    >
      <span class="slide-confirm__label">{{ label }}</span>
      <span class="slide-confirm__thumb" :style="{ transform: `translateX(${offset}px)` }">
        <Square :size="14" />
      </span>
    </div>

    <p :id="HINT_ID" class="slide-hint">{{ hint }}</p>

    <!-- 独立的播报通道：aria-label 恒定「结束专注」（name 变化读屏大多不播报），
         armed / 取消 / 滑不够 的状态全部走这里 -->
    <p class="sr-only" role="status">{{ announce }}</p>
  </div>
</template>

<style scoped>
.slide-wrap {
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}

.slide-confirm {
  position: relative;
  width: 100%;
  max-width: 320px;
  height: 52px;
  border-radius: var(--r-pill);
  /* 两个使用点（FocusPage / MotionDemoPage）都是暗色瓦片底：
     轨道用暗底上读得清的面，不写字面色；白色透明度是固定深色面上的例外 */
  background-color: color-mix(in srgb, var(--on-dark) 8%, transparent);
  border: 1px solid color-mix(in srgb, var(--on-dark) 18%, transparent);
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  /* 纵向手势交还页面：绝不用 touch-action: none */
  touch-action: pan-y;
  user-select: none;
  -webkit-user-select: none;
  cursor: grab;
}

.slide-confirm:focus-visible {
  outline: 2px solid var(--accent-light);
  outline-offset: 3px;
}

.slide-confirm[aria-disabled="true"] {
  opacity: 0.5;
  cursor: not-allowed;
}

.slide-confirm__label {
  font-size: 13.5px;
  font-weight: 550;
  color: color-mix(in srgb, var(--on-dark) 82%, transparent);
  pointer-events: none;
  /* 默认 1；只有「真实拖拽中」按进度淡出。
     armed 是程序置位、没有拖拽进度，若也用 --p 驱动文案会淡到看不见 —— 所以下面强制回 1。 */
  opacity: 1;
  transition:
    opacity var(--dur-fast) var(--ease-standard),
    color var(--dur-fast) var(--ease-standard);
}

.slide-confirm.is-dragging .slide-confirm__label {
  opacity: calc(1 - var(--p, 0) * 0.6);
}

.slide-confirm.is-armed .slide-confirm__label,
.slide-confirm.is-locked .slide-confirm__label {
  opacity: 1;
  color: var(--on-dark);
}

.slide-confirm__thumb {
  position: absolute;
  left: 4px;
  top: 4px;
  width: 44px;
  height: 44px;
  border-radius: 50%;
  background-color: var(--on-dark);
  color: var(--color-tile);
  display: grid;
  place-items: center;
  /* 29 / 30：位置瞬置（跟手与归位都不补间），只有状态色换底。 */
  transition:
    background-color var(--dur-instant) var(--ease-standard),
    color var(--dur-instant) var(--ease-standard);
}

.slide-confirm.is-dragging .slide-confirm__thumb {
  cursor: grabbing;
}

.slide-confirm.is-armed .slide-confirm__thumb {
  background-color: var(--accent-light);
}

.slide-confirm.is-locked .slide-confirm__thumb {
  background-color: var(--accent);
  color: var(--accent-ink);
}

.slide-hint {
  font-size: 12px;
  color: color-mix(in srgb, var(--on-dark) 46%, transparent);
}
</style>
