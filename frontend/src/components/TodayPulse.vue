<script setup lang="ts">
/**
 * 今日节奏：下一步行动 + 两个环形进度 + 12 周热力图。
 * 数据来自真实 /today，热力图历史部分由本地演示数据补足（后端只回 7 天）。
 */
import { computed, onMounted, ref } from "vue";
import { ArrowRight, Flame, Play } from "lucide-vue-next";
import { buildHeatmap } from "../mock/demo";
import { weekdayLabel } from "../mock/store";

const props = defineProps<{
  nextTask: { id: number; title: string; minutes: number } | null;
  todoCount: number;
  doneCount: number;
  focusMinutes: number;
  targetMinutes: number;
  streak: number;
  today: string;
  /** 一次性信号：只在「用户勾完最后一个任务」那一次为 true，刷新页面不会重放 */
  bloom?: boolean;
}>();

const emit = defineEmits<{ (event: "start", taskId: number): void }>();

const total = computed(() => props.todoCount + props.doneCount);
const taskRate = computed(() => (total.value ? props.doneCount / total.value : 0));
const focusRate = computed(() => Math.min(1, props.focusMinutes / Math.max(1, props.targetMinutes)));

const R = 34;
const CIRC = 2 * Math.PI * R;

/** 首帧从 0 起步，数据到达后 400ms 长到目标值（stroke-dasharray 是 SVG 属性，不触发 reflow） */
const ready = ref(false);
onMounted(() => {
  window.requestAnimationFrame(() => (ready.value = true));
});

function dash(rate: number): string {
  const ratio = ready.value ? Math.max(0.02, Math.min(1, rate)) : 0;
  const value = ratio * CIRC;
  return `${value} ${CIRC - value}`;
}

const weeks = computed(() => {
  const grid = buildHeatmap(new Date(`${props.today}T12:00:00`));
  // 用真实今日专注覆盖最后一格，避免与上方统计对不上
  const last = grid[grid.length - 1];
  const cell = last.find((item) => item.date === props.today);
  if (cell) {
    cell.minutes = props.focusMinutes;
    cell.level = props.focusMinutes <= 0 ? 0 : props.focusMinutes < 25 ? 1 : props.focusMinutes < 60 ? 2 : props.focusMinutes < 110 ? 3 : 4;
  }
  return grid;
});

const heatTotal = computed(() => weeks.value.flat().reduce((sum, cell) => sum + cell.minutes, 0));

const heatWeeks = computed(() => weeks.value.length);
</script>

<template>
  <section class="pulse">
    <article class="pulse__next">
      <p class="eyebrow">下一步</p>
      <template v-if="nextTask">
        <h2 class="pulse__title">{{ nextTask.title }}</h2>
        <p class="caption">
          预计 {{ nextTask.minutes }} 分钟 · 完成后任务与专注分别记账
        </p>
        <div class="row">
          <button class="btn btn-primary btn-sm" type="button" @click="emit('start', nextTask.id)">
            <Play :size="13" /> 现在开始
          </button>
          <RouterLink class="btn btn-quiet btn-sm" to="/schedule">
            本周安排 <ArrowRight :size="12" />
          </RouterLink>
        </div>
      </template>
      <template v-else-if="total > 0">
        <h2 class="pulse__title">今天的任务都完成了。</h2>
        <p class="caption">要接着做明天的，还是先记一笔？</p>
        <div class="row">
          <RouterLink class="btn btn-secondary btn-sm" to="/schedule">看本周安排</RouterLink>
          <RouterLink class="btn btn-quiet btn-sm" to="/insights">看学习记录</RouterLink>
        </div>
      </template>
      <template v-else>
        <h2 class="pulse__title">今天还没有安排。</h2>
        <p class="caption">按 ⌘K 可以用一句话记一件事，例如「明天 19:00 复习线代 45 分钟」。</p>
        <RouterLink class="btn btn-primary btn-sm" to="/plans">去建计划</RouterLink>
      </template>
    </article>

    <article class="pulse__rings" :class="{ 'is-complete': bloom }">
      <div class="ring">
        <svg viewBox="0 0 84 84" aria-hidden="true">
          <circle class="ring__track" cx="42" cy="42" :r="R" />
          <circle class="ring__bar" cx="42" cy="42" :r="R" :stroke-dasharray="dash(taskRate)" />
        </svg>
        <div class="ring__text">
          <span class="ring__value num">{{ doneCount }}<i>/{{ total }}</i></span>
          <span class="caption">任务</span>
        </div>
      </div>
      <div class="ring">
        <svg viewBox="0 0 84 84" aria-hidden="true">
          <circle class="ring__track" cx="42" cy="42" :r="R" />
          <circle class="ring__bar ring__bar--focus" cx="42" cy="42" :r="R" :stroke-dasharray="dash(focusRate)" />
        </svg>
        <div class="ring__text">
          <span class="ring__value num">{{ focusMinutes }}<i>/{{ targetMinutes }}</i></span>
          <span class="caption">分钟专注</span>
        </div>
      </div>
      <div class="streak">
        <Flame :size="15" />
        <span class="num">{{ streak }}</span>
        <span class="caption">天连续</span>
      </div>
    </article>

    <article class="pulse__heat">
      <header class="row-between">
        <h2 class="tagline">最近 {{ heatWeeks }} 周</h2>
        <span class="caption num">{{ Math.round(heatTotal / 60) }} 小时</span>
      </header>
      <div class="heat" role="img" aria-label="最近十二周每日专注热力图">
        <div v-for="(week, wi) in weeks" :key="wi" class="heat__col">
          <span
            v-for="cell in week"
            :key="cell.date"
            class="heat__cell"
            :class="[`lv-${cell.level}`, { today: cell.date === today }]"
            :title="`${cell.date} ${weekdayLabel(cell.date)} · ${cell.minutes} 分钟`"
          />
        </div>
      </div>
      <footer class="heat__legend">
        <span class="caption">少</span>
        <i class="heat__cell lv-0" />
        <i class="heat__cell lv-1" />
        <i class="heat__cell lv-2" />
        <i class="heat__cell lv-3" />
        <i class="heat__cell lv-4" />
        <span class="caption">多</span>
      </footer>
    </article>
  </section>
</template>

<style scoped>
.pulse {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) auto minmax(0, 1.05fr);
  gap: 18px;
  margin-bottom: 24px;
  align-items: stretch;
}

.pulse__next,
.pulse__rings,
.pulse__heat {
  background: var(--color-card);
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-lg);
  padding: 20px;
}

.pulse__next {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.eyebrow {
  font-size: 11px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--color-muted);
}

.pulse__title {
  font-family: var(--font-display);
  font-size: 21px;
  font-weight: 600;
  letter-spacing: -0.3px;
  line-height: 1.3;
}

.pulse__next .row {
  margin-top: auto;
  padding-top: 8px;
}

.pulse__rings {
  position: relative;
  display: flex;
  align-items: center;
  gap: 18px;
  padding: 20px 22px;
  /* 光晕必须被裁在本卡内：否则 1.12 的 scale 会糊到左右两张卡上 */
  overflow: hidden;
}

/* Completion Bloom：一次性 L3 光晕。inset 0 + scale ≤1.12，
   z-index:0 且内容层 z-index:1 —— 否则光晕会盖在环内数字与「天连续」文字上。 */
.pulse__rings.is-complete::after {
  content: "";
  position: absolute;
  inset: 0;
  z-index: 0;
  border-radius: inherit;
  background-image: radial-gradient(closest-side, var(--color-primary), transparent 72%);
  /* 兜底 opacity: 0：动画被跳过（reduced-motion / data-motion=off / CSS 加载失败）时
     装饰层必须不可见，不能糊成一块实心蓝斑 */
  opacity: 0;
  animation: m-bloom var(--dur-ceiling) var(--ease-enter) 1 both;
  pointer-events: none;
}

.ring,
.streak {
  position: relative;
  z-index: 1;
}

/* 暗色只用提亮，不糊字（浅色保持 normal） */
:root[data-theme="dark"] .pulse__rings.is-complete::after {
  mix-blend-mode: screen;
}

.ring {
  position: relative;
  width: 84px;
  height: 84px;
}

.ring svg {
  width: 100%;
  height: 100%;
  transform: rotate(-90deg);
}

.ring__track {
  fill: none;
  stroke: var(--color-divider);
  stroke-width: 7;
}

.ring__bar {
  fill: none;
  stroke: var(--color-primary);
  stroke-width: 7;
  stroke-linecap: round;
  transition: stroke-dasharray var(--dur-deliberate) var(--ease-standard);
}

.ring__bar--focus {
  stroke: var(--color-success);
}

.ring__text {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 1px;
}

.ring__value {
  font-size: 17px;
  font-weight: 600;
  color: var(--color-ink);
  line-height: 1;
}

.ring__value i {
  font-style: normal;
  font-size: 11px;
  color: var(--color-muted);
}

.streak {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
  color: var(--color-warning);
  margin-left: 4px;
}

.streak .num {
  font-size: 17px;
  font-weight: 600;
  color: var(--color-ink);
}

.heat {
  display: flex;
  gap: 3px;
  margin-top: 12px;
}

.heat__col {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.heat__cell {
  width: 11px;
  height: 11px;
  border-radius: 2px;
  background: var(--color-parchment);
  display: block;
}

.heat__cell.lv-1 {
  background: var(--color-primary);
  opacity: 0.24;
}

.heat__cell.lv-2 {
  background: var(--color-primary);
  opacity: 0.44;
}

.heat__cell.lv-3 {
  background: var(--color-primary);
  opacity: 0.68;
}

.heat__cell.lv-4 {
  background: var(--color-primary);
  opacity: 1;
}

.heat__cell.today {
  outline: 1.5px solid var(--color-ink);
  outline-offset: 1px;
}

/* 暗色阶梯必须比浅色高一档：.18 起步会让 lv-1 与空格在 #17171a 卡上几乎同色，
   热力图网格直接消失（数据可读性问题，不是偏好）。空格补发丝线，网格边界才立得住。 */
:root[data-theme="dark"] .heat__cell.lv-0 {
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.05);
}

:root[data-theme="dark"] .heat__cell.lv-1 {
  opacity: 0.34;
}

:root[data-theme="dark"] .heat__cell.lv-2 {
  opacity: 0.52;
}

:root[data-theme="dark"] .heat__cell.lv-3 {
  opacity: 0.72;
}

/* P2：hover 只放大单格，不改布局 */
@media (hover: hover) and (pointer: fine) {
  .heat__cell {
    transition: transform var(--dur-instant) var(--ease-standard);
  }
  .heat__cell:hover {
    position: relative;
    z-index: 1;
    transform: scale(1.3);
  }
}

.heat__legend {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 3px;
  margin-top: 10px;
}

.heat__legend .caption {
  margin: 0 4px;
}

@media (max-width: 1023px) {
  .pulse {
    grid-template-columns: minmax(0, 1fr);
  }
  .pulse__rings {
    justify-content: space-around;
  }
}

@media (max-width: 734px) {
  .heat__cell {
    width: 9px;
    height: 9px;
  }
}
</style>
