<script setup lang="ts">
/**
 * 动效演示台：把这次改造的 8 个动效点集中到一个页面，逐个可重播。
 * 目的不是炫技，是让「静态截图看不出差别」这件事有一个当场可验证的地方。
 * 只消费 tokens.css / base.css / motion.css，不新增任何动效实现。
 */
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { ArrowLeft, Check, Moon, Play, RotateCcw, Sun, X } from "lucide-vue-next";
import SlidingSegmented from "../components/SlidingSegmented.vue";
import SlideToConfirm from "../components/SlideToConfirm.vue";
import { useMagnetic } from "../composables/useMagnetic";
import { useTheme } from "../stores/theme";

const theme = useTheme();
const { style: magnetStyle, onPointermove, onPointerleave } = useMagnetic();

const motionOff = ref(false);
const reduced = ref(false);
const panelOpen = ref(false);
const checked = ref(true);
const progress = ref(72);
const segment = ref("week");
const page = ref<"A" | "B">("A");
const blooming = ref(false);
const slideMessage = ref("");
const slideRef = ref<InstanceType<typeof SlideToConfirm> | null>(null);

let checkedTimer = 0;
let progressTimer = 0;
let bloomTimer = 0;

const segmentOptions = [
  { value: "day", label: "今日" },
  { value: "week", label: "本周" },
  { value: "month", label: "本月" },
];

const R = 34;
const CIRC = 2 * Math.PI * R;
const dash = computed(() => {
  const value = Math.max(0.02, Math.min(1, progress.value / 100)) * CIRC;
  return `${value} ${CIRC - value}`;
});

function toggleMotion() {
  motionOff.value = !motionOff.value;
  if (motionOff.value) document.documentElement.dataset.motion = "off";
  else delete document.documentElement.dataset.motion;
}

function replayCheck() {
  window.clearTimeout(checkedTimer);
  checked.value = false;
  checkedTimer = window.setTimeout(() => (checked.value = true), 220);
}

function replayProgress() {
  window.clearTimeout(progressTimer);
  progress.value = 0;
  progressTimer = window.setTimeout(() => (progress.value = 72), 80);
}

function replayBloom() {
  window.clearTimeout(bloomTimer);
  blooming.value = false;
  window.setTimeout(() => {
    blooming.value = true;
    bloomTimer = window.setTimeout(() => (blooming.value = false), 620);
  }, 60);
}

function switchPage() {
  page.value = page.value === "A" ? "B" : "A";
}

function resetSlide() {
  slideMessage.value = "";
  slideRef.value?.reset();
}

onMounted(() => {
  reduced.value = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  motionOff.value = document.documentElement.dataset.motion === "off";
});

onBeforeUnmount(() => {
  window.clearTimeout(checkedTimer);
  window.clearTimeout(progressTimer);
  window.clearTimeout(bloomTimer);
});
</script>

<template>
  <div class="demo-page">
    <header class="demo-nav">
      <RouterLink class="demo-back" to="/today">
        <ArrowLeft :size="14" />
        返回平台
      </RouterLink>
      <div class="demo-nav__right">
        <span class="demo-chip" :class="{ off: motionOff }">
          {{ motionOff ? "动效已关闭 · 对比中" : "动效已开启" }}
        </span>
        <button class="btn btn-sm btn-quiet" type="button" @click="toggleMotion">
          {{ motionOff ? "打开动效" : "关闭动效对比" }}
        </button>
        <button class="demo-icon" type="button" aria-label="切换主题" @click="theme.toggleTheme()">
          <Sun v-if="theme.resolved.value === 'dark'" :size="14" />
          <Moon v-else :size="14" />
        </button>
      </div>
    </header>

    <main class="demo-main">
      <p class="demo-eyebrow">Motion lab · 动效演示台</p>
      <h1 class="demo-title">差别在 0.1–0.5 秒里。</h1>
      <p class="demo-lead">
        这次改造没有加漂浮、彩纸或滚动入场，全部是绑定真实动作的微交互。静态截图看不出来，点下面每一张卡的重播按钮，
        再点右上角「关闭动效对比」看同一动作的差别。
      </p>

      <div class="demo-status">
        <span class="dot" :class="{ paused: reduced }" />
        系统「减少动态效果」：{{ reduced ? "开（动效会被折叠）" : "关" }}
        <span class="demo-status__hint">
          若为“开”，到 Windows 设置 → 辅助功能 → 视觉效果 → 动画效果 打开。
        </span>
      </div>

      <div class="demo-grid">
        <!-- 1. 按压 + 磁吸 -->
        <section class="demo-card demo-card--wide">
          <div class="demo-card__head">
            <span class="demo-index">01</span>
            <div>
              <h2>按压与磁吸</h2>
              <p>按钮按下去有 3% 的收缩；主按钮在 4px 内跟手，离开归零。只在大屏 + 鼠标生效。</p>
            </div>
          </div>
          <div class="demo-stage demo-stage--center">
            <button
              class="btn btn-primary demo-cta"
              type="button"
              :style="magnetStyle"
              @pointermove="onPointermove"
              @pointerleave="onPointerleave"
            >
              开始专注
            </button>
            <span class="demo-note">把鼠标移到按钮上，再按下去</span>
          </div>
        </section>

        <!-- 2. 勾选绘制 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">02</span>
            <div>
              <h2>勾选绘制</h2>
              <p>圆圈 90ms 填充，勾号 140ms 弹簧出现；状态终态是普通 CSS，不依赖动画跑完。</p>
            </div>
          </div>
          <div class="demo-stage">
            <div class="demo-task" :class="{ done: checked }">
              <button
                class="demo-check"
                :class="{ checked }"
                type="button"
                :aria-pressed="checked"
                aria-label="完成演示任务"
                @click="checked = !checked"
              >
                <Check :size="12" />
              </button>
              <span class="demo-task__title">复习二叉树遍历</span>
            </div>
            <button class="btn btn-sm btn-quiet demo-replay" type="button" @click="replayCheck">
              <RotateCcw :size="12" /> 重播
            </button>
          </div>
        </section>

        <!-- 3. 进度刻度 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">03</span>
            <div>
              <h2>进度刻度</h2>
              <p>环走 stroke-dasharray，条走 scaleX，都是 400ms；不动 width / height，不触发布局。</p>
            </div>
          </div>
          <div class="demo-stage demo-progress">
            <div class="demo-ring">
              <svg viewBox="0 0 84 84" aria-hidden="true">
                <circle class="demo-ring__track" cx="42" cy="42" :r="R" />
                <circle class="demo-ring__bar" cx="42" cy="42" :r="R" :stroke-dasharray="dash" />
              </svg>
              <span class="demo-ring__value num">{{ progress }}%</span>
            </div>
            <div class="demo-bars">
              <div class="demo-bar"><span :style="{ transform: `scaleX(${progress / 100})` }" /></div>
              <p class="demo-note">计划进度 · 与双环、记录柱状同一套实现</p>
            </div>
            <button class="btn btn-sm btn-quiet demo-replay" type="button" @click="replayProgress">
              <RotateCcw :size="12" /> 重播
            </button>
          </div>
        </section>

        <!-- 4. 分段指示器 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">04</span>
            <div>
              <h2>液态分段指示器</h2>
              <p>选中态从旧位置滑到新位置，200ms。AI 助手的三个 scope 用的就是它。</p>
            </div>
          </div>
          <div class="demo-stage demo-stage--center">
            <SlidingSegmented v-model="segment" :options="segmentOptions" label="动效演示分段" />
            <span class="demo-note">点「今日 / 本周 / 本月」切换</span>
          </div>
        </section>

        <!-- 5. 唤起面板 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">05</span>
            <div>
              <h2>唤起面板</h2>
              <p>遮罩 160ms 淡入，面板 280ms 下移 8px + 98% 缩放；关闭 180ms 只淡出。</p>
            </div>
          </div>
          <div class="demo-stage demo-panel-stage">
            <button class="btn btn-primary btn-sm" type="button" @click="panelOpen = true">
              唤起面板
            </button>
            <Transition name="m-fade">
              <div v-if="panelOpen" class="demo-scrim" @click="panelOpen = false" />
            </Transition>
            <Transition name="m-panel">
              <div v-if="panelOpen" class="demo-panel-anchor">
                <div class="demo-panel" role="dialog" aria-label="演示面板">
                  <div class="demo-panel__head">
                    <strong>命令面板</strong>
                    <button class="demo-icon" type="button" aria-label="关闭" @click="panelOpen = false">
                      <X :size="13" />
                    </button>
                  </div>
                  <p>这是 ⌘K 面板的同一套进出场：先有遮罩，再有层级方向。</p>
                  <button class="btn btn-sm btn-quiet" type="button" @click="panelOpen = false">关闭</button>
                </div>
              </div>
            </Transition>
          </div>
        </section>

        <!-- 6. 路由接续 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">06</span>
            <div>
              <h2>路由接续</h2>
              <p>旧页 100ms 只淡出，新页 180ms 淡入 + 6px 上浮；`mode="out-in"`，不会两页叠在一起。</p>
            </div>
          </div>
          <div class="demo-stage">
            <Transition name="m-page" mode="out-in">
              <div :key="page" class="demo-pane">
                <p class="demo-pane__label">页面 {{ page }}</p>
                <p>{{ page === "A" ? "今日学习 · 任务与专注" : "学习记录 · 统计与复盘" }}</p>
              </div>
            </Transition>
            <button class="btn btn-sm btn-secondary demo-replay" type="button" @click="switchPage">
              <Play :size="12" /> 切换页面
            </button>
          </div>
        </section>

        <!-- 7. 完成光晕 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">07</span>
            <div>
              <h2>完成光晕</h2>
              <p>只在「全部任务完成」触发一次，520ms，卡内裁切；刷新不重放，暗色用 screen 混合。</p>
            </div>
          </div>
          <div class="demo-stage">
            <div class="demo-bloom" :class="{ 'is-blooming': blooming }">
              <p class="demo-bloom__title">今天的任务都完成了。</p>
              <p class="demo-bloom__text">1 / 1 · 连续 7 天</p>
            </div>
            <button class="btn btn-sm btn-quiet demo-replay" type="button" @click="replayBloom">
              <RotateCcw :size="12" /> 重播
            </button>
          </div>
        </section>

        <!-- 8. 滑动确认 -->
        <section class="demo-card demo-card--wide demo-card--dark">
          <div class="demo-card__head">
            <span class="demo-index">08</span>
            <div>
              <h2>滑动确认</h2>
              <p>
                向右滑到 75% 松手，或连点两次 / 连按两次回车。切窗口、纵向滚动、Esc 都会取消，6 秒后自动复原。
              </p>
            </div>
          </div>
          <div class="demo-stage demo-stage--center">
            <SlideToConfirm ref="slideRef" @confirm="slideMessage = '已确认结束（演示，不会真的结束会话）'" />
            <p v-if="slideMessage" class="demo-success">{{ slideMessage }}</p>
            <button v-if="slideMessage" class="btn btn-sm btn-quiet" type="button" @click="resetSlide">
              复位演示
            </button>
          </div>
        </section>
      </div>

      <footer class="demo-foot">
        <p>
          如果这里也看不出动效：先确认右上角是「动效已开启」，再看上面的「减少动态效果」是否为关。
          另外，桌面安装版加载的是打包时的 dist 快照，改完前端需要重新 build 才会带上这些动效。
        </p>
        <RouterLink class="text-link" to="/design">查看设计系统与动效令牌 →</RouterLink>
      </footer>
    </main>
  </div>
</template>

<style scoped>
.demo-page {
  min-height: 100vh;
  background-color: var(--color-canvas);
  background-image:
    radial-gradient(900px 420px at 18% -8%, var(--ambient-blue), transparent 68%),
    var(--surface-sheen);
  color: var(--color-ink);
}

.demo-nav {
  max-width: 1180px;
  margin: 0 auto;
  height: 56px;
  padding: 0 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.demo-back {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--color-muted-80);
}

.demo-back:hover {
  color: var(--color-ink);
  text-decoration: none;
}

.demo-nav__right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.demo-chip {
  font-size: 11px;
  letter-spacing: 0.02em;
  padding: 3px 8px;
  border-radius: var(--radius-pill);
  background-color: var(--color-success-bg);
  color: var(--color-success);
}

.demo-chip.off {
  background-color: var(--color-warning-bg);
  color: var(--color-warning);
}

.demo-icon {
  width: 30px;
  height: 30px;
  border: 1px solid var(--color-hairline);
  border-radius: 999px;
  background-color: transparent;
  color: var(--color-muted-80);
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.demo-icon:hover {
  background-color: var(--color-parchment);
  color: var(--color-ink);
}

.demo-main {
  max-width: 1180px;
  margin: 0 auto;
  padding: 48px 24px 96px;
}

.demo-eyebrow {
  font-size: 11px;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--color-muted);
}

.demo-title {
  margin-top: 8px;
  font-family: var(--font-display);
  font-size: 48px;
  font-weight: 600;
  line-height: 1.08;
  letter-spacing: -0.8px;
}

.demo-lead {
  margin-top: 14px;
  max-width: 760px;
  font-size: 16px;
  line-height: 1.7;
  color: var(--color-muted-80);
}

.demo-status {
  margin-top: 20px;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--color-muted);
  flex-wrap: wrap;
}

.demo-status .dot.paused {
  background-color: var(--color-warning);
}

.demo-status__hint {
  color: var(--color-muted);
}

.demo-grid {
  margin-top: 36px;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 18px;
}

.demo-card {
  background-color: var(--color-card);
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-lg);
  padding: 22px;
  min-width: 0;
}

.demo-card--wide {
  grid-column: 1 / -1;
}

.demo-card--dark {
  background-color: var(--color-tile);
  border-color: rgba(255, 255, 255, 0.12);
  color: #fff;
}

.demo-card__head {
  display: flex;
  gap: 14px;
  align-items: flex-start;
}

.demo-index {
  flex: 0 0 auto;
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--color-muted);
  padding-top: 3px;
}

.demo-card h2 {
  font-family: var(--font-display);
  font-size: 19px;
  font-weight: 600;
  letter-spacing: -0.2px;
}

.demo-card__head p {
  margin-top: 6px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--color-muted);
}

.demo-card--dark .demo-card__head p {
  color: rgba(255, 255, 255, 0.56);
}

.demo-stage {
  margin-top: 18px;
  min-height: 132px;
  border-radius: var(--radius-md);
  background-color: var(--color-parchment);
  padding: 18px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  position: relative;
  overflow: hidden;
}

.demo-card--dark .demo-stage {
  background-color: rgba(255, 255, 255, 0.04);
}

.demo-stage--center {
  align-items: center;
  justify-content: center;
  text-align: center;
}

.demo-note {
  font-size: 11px;
  color: var(--color-muted);
}

.demo-card--dark .demo-note {
  color: rgba(255, 255, 255, 0.42);
}

.demo-cta {
  font-size: 16px;
  padding: 12px 28px;
}

.demo-task {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 12px 0;
  border-bottom: 1px solid var(--color-divider);
}

.demo-task__title {
  font-size: 15px;
  transition: color var(--dur-base) var(--ease-standard);
}

.demo-task.done .demo-task__title {
  color: var(--color-muted);
  text-decoration: line-through;
}

.demo-check {
  width: 22px;
  height: 22px;
  flex: 0 0 22px;
  border-radius: 999px;
  border: 1.5px solid var(--color-control-border);
  background-color: transparent;
  color: transparent;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition:
    background-color var(--dur-instant) var(--ease-standard),
    border-color var(--dur-instant) var(--ease-standard),
    color var(--dur-instant) var(--ease-standard);
}

.demo-check svg {
  opacity: 0;
  transform: scale(0.6);
  transition:
    transform var(--dur-fast) var(--ease-spring),
    opacity var(--dur-fast) var(--ease-standard);
}

.demo-check.checked {
  background-color: var(--color-primary);
  border-color: var(--color-primary);
  color: #fff;
}

.demo-check.checked svg {
  opacity: 1;
  transform: scale(1);
}

.demo-replay {
  align-self: flex-start;
}

.demo-progress {
  flex-direction: row;
  align-items: center;
  gap: 20px;
}

.demo-ring {
  position: relative;
  width: 84px;
  height: 84px;
  flex: 0 0 84px;
}

.demo-ring svg {
  width: 100%;
  height: 100%;
  transform: rotate(-90deg);
}

.demo-ring__track {
  fill: none;
  stroke: var(--color-divider);
  stroke-width: 7;
}

.demo-ring__bar {
  fill: none;
  stroke: var(--color-primary);
  stroke-width: 7;
  stroke-linecap: round;
  transition: stroke-dasharray var(--dur-deliberate) var(--ease-standard);
}

.demo-ring__value {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  font-size: 16px;
  font-weight: 600;
}

.demo-bars {
  flex: 1;
  min-width: 0;
}

.demo-bar {
  height: 6px;
  border-radius: 999px;
  background-color: var(--color-divider);
  overflow: hidden;
}

.demo-bar span {
  display: block;
  height: 100%;
  width: 100%;
  border-radius: 999px;
  background-color: var(--color-primary);
  transform-origin: left center;
  transition: transform var(--dur-deliberate) var(--ease-standard);
}

.demo-bars .demo-note {
  margin-top: 8px;
}

.demo-panel-stage {
  align-items: center;
  justify-content: center;
  min-height: 180px;
}

.demo-scrim {
  position: absolute;
  inset: 0;
  background-color: rgba(0, 0, 0, 0.28);
  z-index: 1;
}

.demo-panel-anchor {
  position: absolute;
  inset: 0;
  z-index: 2;
  display: grid;
  place-items: center;
  pointer-events: none;
}

.demo-panel {
  position: relative;
  width: min(300px, calc(100% - 32px));
  background-color: var(--color-card);
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-md);
  padding: 16px;
  box-shadow: var(--product-shadow);
  pointer-events: auto;
}

.demo-panel__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}

.demo-panel p {
  font-size: 12px;
  line-height: 1.6;
  color: var(--color-muted);
  margin-bottom: 12px;
}

.demo-pane {
  border-radius: var(--radius-md);
  border: 1px solid var(--color-hairline);
  background-color: var(--color-card);
  padding: 16px;
  font-size: 13px;
  color: var(--color-muted);
}

.demo-pane__label {
  font-family: var(--font-display);
  font-size: 18px;
  font-weight: 600;
  color: var(--color-ink);
  margin-bottom: 4px;
}

.demo-bloom {
  position: relative;
  overflow: hidden;
  border-radius: var(--radius-md);
  border: 1px solid var(--color-hairline);
  background-color: var(--color-card);
  padding: 20px;
}

.demo-bloom::after {
  content: "";
  position: absolute;
  inset: 0;
  z-index: 0;
  opacity: 0;
  pointer-events: none;
  background: radial-gradient(circle at 50% 60%, rgba(41, 151, 255, 0.6), transparent 64%);
}

.demo-bloom.is-blooming::after {
  animation: m-bloom var(--dur-ceiling) var(--ease-enter) 1 both;
}

.demo-bloom > * {
  position: relative;
  z-index: 1;
}

.demo-bloom__title {
  font-family: var(--font-display);
  font-size: 18px;
  font-weight: 600;
}

.demo-bloom__text {
  margin-top: 4px;
  font-size: 12px;
  color: var(--color-muted);
}

.demo-success {
  font-size: 12px;
  color: var(--color-success);
}

.demo-foot {
  margin-top: 40px;
  padding-top: 20px;
  border-top: 1px solid var(--color-hairline);
  display: flex;
  justify-content: space-between;
  gap: 24px;
  flex-wrap: wrap;
}

.demo-foot p {
  max-width: 760px;
  font-size: 12px;
  line-height: 1.7;
  color: var(--color-muted);
}

@media (max-width: 900px) {
  .demo-grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .demo-title {
    font-size: 34px;
  }
  .demo-main {
    padding: 28px 16px 64px;
  }
}
</style>
