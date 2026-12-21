<script setup lang="ts">
/**
 * 动效演示台：只手动重播 R7 裁决（tmp/redo/golf-r7-motion.md 第 4 节）允许的例子。
 * 目的不是炫技，是让「静态截图看不出差别」这件事有一个当场可验证的地方。
 * 时间与曲线只取 tokens.css；过渡类来自 motion.css，侧栏抽屉按 04 的两层结构就地写出（遮罩随根淡入 + 面板靠近）。
 * 没有定时器：每次重播就是一次状态切换，所以「取最后一次」「减弱动效打开立即结束」不依赖任何计时。
 */
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { ArrowLeft, Check, Moon, Play, Sun, X } from "lucide-vue-next";
import { useTheme } from "../stores/theme";

const theme = useTheme();

let media: MediaQueryList | null = null;
let observer: MutationObserver | null = null;

/** 系统「减少动态效果」（媒体查询） */
const systemReduced = ref(false);
/** 手动关闭：html[data-motion="off"]，与 main.ts、设置页和本页开关共用同一个属性 */
const motionOff = ref(false);
/** R7 §5.3：运行时取系统与手动两者的并集 */
const still = computed(() => systemReduced.value || motionOff.value);

const panelOpen = ref(false);
const sourceOpen = ref(false);
const veilOn = ref(true);
const railOpen = ref(false);
const checked = ref(true);
const loading = ref(false);
const stage = ref<"setup" | "running">("setup");
const page = ref<"A" | "B">("A");
const segment = ref("week");

const segmentOptions = [
  { value: "day", label: "今日" },
  { value: "week", label: "本周" },
  { value: "month", label: "本月" },
];

/** 进度只在同一个对象的几个已知值之间补间，不从零长起 */
const PROGRESS_STEPS = [0.35, 0.72, 1];
const progressStep = ref(0);
const progress = computed(() => PROGRESS_STEPS[progressStep.value] ?? 0);
const progressLabel = computed(() => `${Math.round(progress.value * 100)}%`);

function stepProgress() {
  progressStep.value = (progressStep.value + 1) % PROGRESS_STEPS.length;
}

function switchPage() {
  page.value = page.value === "A" ? "B" : "A";
}

function switchStage() {
  stage.value = stage.value === "setup" ? "running" : "setup";
}

function syncMotion() {
  systemReduced.value = media?.matches ?? false;
  motionOff.value = document.documentElement.dataset.motion === "off";
}

function toggleMotion() {
  if (document.documentElement.dataset.motion === "off") delete document.documentElement.dataset.motion;
  else document.documentElement.dataset.motion = "off";
  syncMotion();
}

onMounted(() => {
  if (typeof window.matchMedia === "function") {
    media = window.matchMedia("(prefers-reduced-motion: reduce)");
    media.addEventListener?.("change", syncMotion);
  }
  if (typeof MutationObserver !== "undefined") {
    observer = new MutationObserver(syncMotion);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-motion"] });
  }
  syncMotion();
});

onBeforeUnmount(() => {
  media?.removeEventListener?.("change", syncMotion);
  observer?.disconnect();
  media = null;
  observer = null;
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
        <span class="demo-chip" :class="{ off: still }">
          {{ still ? "动效已关闭 · 对比中" : "动效已开启" }}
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
      <h1 class="demo-title display-hero">差别在 0.09–0.2 秒里。</h1>
      <p class="demo-lead lead">
        这里只有 R7 裁决允许的例子：四个时长、三条曲线，位移不超过 4px。静态截图看不出来，
        逐张点下面的按钮触发，再用右上角「关闭动效对比」看同一动作的差别。
      </p>

      <div class="demo-status">
        <p class="demo-status__row">
          <span class="dot" :class="{ paused: systemReduced }" />
          系统「减少动态效果」：{{ systemReduced ? "开（不做补间，直接显示终态）" : "关" }}
        </p>
        <p class="demo-status__row">
          <span class="dot" :class="{ paused: motionOff }" />
          手动关闭：{{ motionOff ? "开" : "关" }}
        </p>
        <p class="demo-status__hint">
          若系统为“开”，到 Windows 设置 → 辅助功能 → 视觉效果 → 动画效果 打开。
        </p>
      </div>

      <div class="demo-grid">
        <!-- 1. 按压 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">01</span>
            <div>
              <h2>按压 · m-press</h2>
              <p>独立文字按钮按下下移 1px（90ms），松手从当前值回位；只位移，不缩放。</p>
            </div>
          </div>
          <div class="demo-stage demo-stage--center">
            <button class="btn btn-primary m-press" type="button">开始专注</button>
            <span class="demo-note">按住按钮再松开</span>
          </div>
        </section>

        <!-- 2. 图标按压 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">02</span>
            <div>
              <h2>图标按压 · m-press-sm</h2>
              <p>无文字的小图标按下中心缩到 .98（90ms），不与位移叠加；键盘按下与焦点环零缩放。</p>
            </div>
          </div>
          <div class="demo-stage demo-stage--center">
            <button class="icon-btn m-press-sm" type="button" aria-label="播放示例">
              <Play :size="15" />
            </button>
            <span class="demo-note">按住图标再松开</span>
          </div>
        </section>

        <!-- 3. 勾号 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">03</span>
            <div>
              <h2>勾号 · 90ms</h2>
              <p>勾号挂载时只做 opacity 0→1（90ms）；文字直接到位，终态是普通 CSS，不依赖动画跑完。</p>
            </div>
          </div>
          <div class="demo-stage">
            <div class="demo-task">
              <button
                class="demo-check"
                type="button"
                :aria-pressed="checked"
                aria-label="完成演示任务"
                @click="checked = !checked"
              >
                <span v-if="checked" class="demo-check__mark"><Check :size="10" /></span>
              </button>
              <span class="demo-task__title" :class="{ done: checked }">复习二叉树遍历</span>
            </div>
            <span class="demo-note">点圆圈切换完成 / 撤销</span>
          </div>
        </section>

        <!-- 4. 进度填充 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">04</span>
            <div>
              <h2>进度填充 · scaleX 200ms</h2>
              <p>定宽轨道、左端原点，按真实比例 scaleX；只在同一对象的两个已知值之间补间，不从零长起。</p>
            </div>
          </div>
          <div class="demo-stage">
            <div class="demo-bar"><span :style="{ transform: `scaleX(${progress})` }" /></div>
            <div class="demo-progress-meta">
              <span class="demo-note">计划进度</span>
              <span class="num demo-progress__value">{{ progressLabel }}</span>
            </div>
            <button class="btn btn-sm btn-secondary demo-replay" type="button" @click="stepProgress">
              <Play :size="12" /> 推进到下一档
            </button>
          </div>
        </section>

        <!-- 5. 换页 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">05</span>
            <div>
              <h2>换页 · m-page</h2>
              <p>旧页直接卸下，新页只淡入内容根（.94→1，140ms）；没有退场时长。</p>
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

        <!-- 6. 内容到位 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">06</span>
            <div>
              <h2>内容到位 · m-fade</h2>
              <p>首次拿到一个区域的内容时整块淡入一次（.94→1，140ms）；已经在读的内容直接更新，不重播。</p>
            </div>
          </div>
          <div class="demo-stage">
            <Transition name="m-fade" mode="out-in">
              <div v-if="loading" key="skeleton" class="demo-pane">
                <div class="skeleton" style="height: 14px; width: 60%" />
                <div class="skeleton" style="height: 14px; width: 85%" />
              </div>
              <div v-else key="content" class="demo-pane">
                <p class="demo-pane__label">本周专注</p>
                <p>6 天 · 420 分钟</p>
              </div>
            </Transition>
            <button class="btn btn-sm btn-secondary demo-replay" type="button" @click="loading = !loading">
              <Play :size="12" /> {{ loading ? "内容到位" : "重新取数" }}
            </button>
          </div>
        </section>

        <!-- 7. 阶段切换 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">07</span>
            <div>
              <h2>阶段切换 · m-stage</h2>
              <p>专注阶段 setup → 计时区切换时淡入新阶段（140ms），退场 0；暂停 / 继续复用原节点。</p>
            </div>
          </div>
          <div class="demo-stage">
            <Transition name="m-stage" mode="out-in">
              <div v-if="stage === 'setup'" key="setup" class="demo-pane">
                <p class="demo-pane__label">选择预设</p>
                <p>25 分钟 · 复习二叉树遍历</p>
              </div>
              <div v-else key="running" class="demo-pane">
                <p class="demo-pane__label">专注中 · 24:59</p>
                <p>已暂停 / 继续只换文字与图标</p>
              </div>
            </Transition>
            <button class="btn btn-sm btn-secondary demo-replay" type="button" @click="switchStage">
              <Play :size="12" /> {{ stage === "setup" ? "开始专注" : "回到选择" }}
            </button>
          </div>
        </section>

        <!-- 8. 面板 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">08</span>
            <div>
              <h2>面板 · m-panel</h2>
              <p>200ms 入：opacity 0→1，并从上方靠近 4px；140ms 出只淡出。</p>
            </div>
          </div>
          <div class="demo-stage demo-panel-stage">
            <button class="btn btn-primary btn-sm" type="button" @click="panelOpen = true">
              唤起面板
            </button>
            <div class="demo-panel-anchor">
              <Transition name="m-panel">
                <div v-if="panelOpen" class="demo-panel" role="dialog" aria-label="演示面板">
                  <div class="demo-panel__head">
                    <strong>命令面板</strong>
                    <button class="demo-icon" type="button" aria-label="关闭" @click="panelOpen = false">
                      <X :size="13" />
                    </button>
                  </div>
                  <p>面板里是静态内容：进场只动面板本身，文字与按钮不位移。</p>
                  <button class="btn btn-sm btn-quiet" type="button" @click="panelOpen = false">关闭</button>
                </div>
              </Transition>
            </div>
          </div>
        </section>

        <!-- 9. 来源抽屉 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">09</span>
            <div>
              <h2>来源抽屉 · m-drawer</h2>
              <p>只淡入（200ms 入、140ms 出），零位移；换来源只更新内容，不重开。</p>
            </div>
          </div>
          <div class="demo-stage demo-panel-stage">
            <button class="btn btn-secondary btn-sm" type="button" @click="sourceOpen = true">
              打开来源
            </button>
            <Transition name="m-drawer">
              <div v-if="sourceOpen" class="demo-source" role="dialog" aria-label="演示来源">
                <div class="demo-panel__head">
                  <strong>[2] 学生手册 · v3</strong>
                  <button class="demo-icon" type="button" aria-label="关闭来源" @click="sourceOpen = false">
                    <X :size="13" />
                  </button>
                </div>
                <p>第三条 学生应当按时参加教学计划规定的各项活动。</p>
              </div>
            </Transition>
          </div>
        </section>

        <!-- 10. 专注条 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">10</span>
            <div>
              <h2>专注条 · m-veil</h2>
              <p>独立恢复会话时 140ms 入、90ms 出，只变 opacity；随路由进出直接切换。</p>
            </div>
          </div>
          <div class="demo-stage demo-panel-stage">
            <button class="btn btn-secondary btn-sm" type="button" @click="veilOn = !veilOn">
              {{ veilOn ? "移除专注条" : "恢复专注条" }}
            </button>
            <Transition name="m-veil">
              <div v-if="veilOn" class="demo-veil">
                <span class="num">24:59</span>
                <span>专注中 · 结束后回到今日</span>
              </div>
            </Transition>
          </div>
        </section>

        <!-- 11. 侧栏抽屉 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">11</span>
            <div>
              <h2>侧栏抽屉 · 遮罩 + 面板</h2>
              <p>遮罩随根淡入，只有面板从右靠近 4px（200ms）；140ms 出只淡出，面板不单独淡入。</p>
            </div>
          </div>
          <div class="demo-stage demo-panel-stage">
            <button class="btn btn-secondary btn-sm" type="button" @click="railOpen = true">
              打开侧栏
            </button>
            <Transition name="demo-rail">
              <div v-if="railOpen" class="demo-rail-backdrop" @click.self="railOpen = false">
                <div class="demo-rail-sheet" role="dialog" aria-label="演示侧栏">
                  <div class="demo-panel__head">
                    <strong>工作台侧栏</strong>
                    <button class="demo-icon" type="button" aria-label="关闭侧栏" @click="railOpen = false">
                      <X :size="13" />
                    </button>
                  </div>
                  <p>下节课 · 14:00 数据结构</p>
                </div>
              </div>
            </Transition>
          </div>
        </section>

        <!-- 12. 分段选择 -->
        <section class="demo-card">
          <div class="demo-card__head">
            <span class="demo-index">12</span>
            <div>
              <h2>分段选择</h2>
              <p>每项自己画实底，选中底色 140ms；没有共享滑块，不量宽度。</p>
            </div>
          </div>
          <div class="demo-stage demo-stage--center">
            <div class="segmented demo-seg" role="group" aria-label="动效演示分段">
              <button
                v-for="item in segmentOptions"
                :key="item.value"
                type="button"
                :class="{ active: segment === item.value }"
                :aria-pressed="segment === item.value"
                @click="segment = item.value"
              >
                {{ item.label }}
              </button>
            </div>
            <span class="demo-note">点「今日 / 本周 / 本月」切换</span>
          </div>
        </section>

        <!-- 13. 主题切换 -->
        <section class="demo-card demo-card--wide">
          <div class="demo-card__head">
            <span class="demo-index">13</span>
            <div>
              <h2>主题切换 · 0ms</h2>
              <p>底色、文字、图标同帧互换；不做整屏交叉淡化、圆形扩散或逐区换色。</p>
            </div>
          </div>
          <div class="demo-stage demo-stage--row">
            <div class="demo-theme">
              <span class="demo-theme__label">当前：{{ theme.resolved.value === "dark" ? "深色" : "浅色" }}</span>
              <span class="demo-theme__sample">今日 14:00 · 数据结构</span>
            </div>
            <button class="btn btn-sm btn-secondary" type="button" @click="theme.toggleTheme()">
              切换主题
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
  background: var(--bg);
  color: var(--ink);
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
  color: var(--ink-2);
  transition: color var(--dur-fast) var(--ease-standard);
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
  border-radius: var(--r-pill);
  border: 1px solid var(--line);
  background: var(--card);
  color: var(--ink-2);
}

.demo-chip.off {
  border-color: var(--warn);
  color: var(--warn);
}

.demo-icon {
  width: 30px;
  height: 30px;
  flex: 0 0 auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: transparent;
  color: var(--ink-2);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: background-color var(--dur-fast) var(--ease-standard);
}

.demo-main {
  max-width: 1180px;
  margin: 0 auto;
  padding: 48px 24px 96px;
}

.demo-eyebrow {
  font-size: 13px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--ink-3);
}

.demo-title {
  margin-top: 8px;
}

.demo-lead {
  margin-top: 14px;
}

.demo-status {
  margin-top: 20px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
  color: var(--ink-2);
}

.demo-status__row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.demo-status .dot.paused {
  background: var(--warn);
}

.demo-status__hint {
  color: var(--ink-3);
}

.demo-grid {
  margin-top: 36px;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 18px;
}

.demo-card {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: var(--r-lg);
  padding: 22px;
  min-width: 0;
}

.demo-card--wide {
  grid-column: 1 / -1;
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
  color: var(--ink-3);
  padding-top: 3px;
}

.demo-card h2 {
  font-family: var(--font-display);
  font-size: 18px;
  font-weight: 650;
  letter-spacing: -0.01em;
}

.demo-card__head p {
  margin-top: 6px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--ink-3);
}

.demo-stage {
  margin-top: 18px;
  min-height: 132px;
  border-radius: var(--r-md);
  background: var(--bg2);
  padding: 18px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  position: relative;
  overflow: hidden;
}

.demo-stage--center {
  align-items: center;
  justify-content: center;
  text-align: center;
}

.demo-stage--row {
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.demo-note {
  font-size: 11px;
  color: var(--ink-3);
}

/* 03 勾号：圆圈只换底色（hover），勾号挂载时 opacity 0→1 一次 */
.demo-task {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 12px 0;
  border-bottom: 1px solid var(--line);
}

.demo-task__title {
  font-size: 15px;
}

.demo-task__title.done {
  color: var(--ink-3);
  text-decoration: line-through;
}

.demo-check {
  width: 22px;
  height: 22px;
  flex: 0 0 22px;
  border-radius: var(--r-pill);
  border: 1.5px solid var(--ink-3);
  background: transparent;
  color: transparent;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: background-color var(--dur-fast) var(--ease-standard);
}

.demo-check__mark {
  width: 16px;
  height: 16px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--btn);
  color: var(--btn-ink);
  animation: m-mark var(--dur-instant) var(--ease-standard);
}

/* 04 进度：定宽轨道 + 左端原点 + 真实比例 scaleX */
.demo-bar {
  height: 6px;
  border-radius: var(--r-pill);
  background: var(--line);
  overflow: hidden;
}

.demo-bar span {
  display: block;
  height: 100%;
  width: 100%;
  border-radius: var(--r-pill);
  background: var(--ink);
  transform-origin: left center;
  transition: transform var(--dur-base) var(--ease-standard);
}

.demo-progress-meta {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}

.demo-progress__value {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}

.demo-replay {
  align-self: flex-start;
}

.demo-pane {
  border-radius: var(--r-md);
  border: 1px solid var(--line);
  background: var(--card);
  padding: 16px;
  font-size: 13px;
  color: var(--ink-2);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.demo-pane__label {
  font-family: var(--font-display);
  font-size: 18px;
  font-weight: 650;
  color: var(--ink);
}

.demo-panel-stage {
  min-height: 240px;
  align-items: flex-start;
}

/* 面板靠舞台底部居中：不遮住上方的触发按钮 */
.demo-panel-anchor {
  position: absolute;
  inset: 12px;
  display: grid;
  place-items: end center;
  pointer-events: none;
}

.demo-panel {
  position: relative;
  width: min(300px, calc(100% - 32px));
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: var(--r-md);
  padding: 16px;
  box-shadow: var(--shadow);
  pointer-events: auto;
}

.demo-panel__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}

.demo-panel p,
.demo-source p,
.demo-rail-sheet p {
  font-size: 12px;
  line-height: 1.6;
  color: var(--ink-3);
}

.demo-panel p {
  margin-bottom: 12px;
}

/* 09 来源抽屉：只淡入，零位移 */
.demo-source {
  position: absolute;
  top: 0;
  right: 0;
  bottom: 0;
  width: min(240px, 72%);
  background: var(--card);
  border-left: 1px solid var(--line);
  padding: 14px;
}

/* 10 专注条：只变 opacity */
.demo-veil {
  position: absolute;
  left: 12px;
  right: 12px;
  bottom: 12px;
  height: 40px;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 14px;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: var(--r-pill);
  font-size: 13px;
  color: var(--ink-2);
}

.demo-veil .num {
  font-weight: 600;
  color: var(--ink);
}

/* 11 侧栏抽屉：遮罩随根淡入（200 入 / 140 出），只有面板从右靠近 4px；面板不单独淡入 */
.demo-rail-backdrop {
  position: absolute;
  inset: 0;
  background: var(--scrim);
  display: flex;
  justify-content: flex-end;
}

.demo-rail-sheet {
  width: min(220px, 72%);
  height: 100%;
  background: var(--card);
  border-left: 1px solid var(--line);
  padding: 14px;
  transition: none;
}

.demo-rail-enter-active {
  transition: opacity var(--dur-base) var(--ease-enter);
}

.demo-rail-enter-active .demo-rail-sheet {
  transition: transform var(--dur-base) var(--ease-enter);
}

.demo-rail-enter-from {
  opacity: 0;
}

.demo-rail-enter-from .demo-rail-sheet {
  transform: translateX(var(--shift-sm));
}

.demo-rail-leave-active {
  transition: opacity var(--dur-fast) var(--ease-exit);
}

.demo-rail-leave-to {
  opacity: 0;
}

/* 12 分段选择：每项自己画实底；只有选中底色过渡 140ms，文字与选中线直接到位 */
.demo-seg button {
  transition: background-color var(--dur-fast) var(--ease-standard);
}

/* 13 主题切换：没有任何过渡，底色与文字同帧互换 */
.demo-theme {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 14px;
  border: 1px solid var(--line);
  border-radius: var(--r-md);
  background: var(--bg);
  color: var(--ink);
}

.demo-theme__label {
  font-size: 11px;
  color: var(--ink-3);
}

.demo-theme__sample {
  font-size: 15px;
  font-weight: 650;
}

.demo-foot {
  margin-top: 40px;
  padding-top: 20px;
  border-top: 1px solid var(--line);
  display: flex;
  justify-content: space-between;
  gap: 24px;
  flex-wrap: wrap;
}

.demo-foot p {
  max-width: 760px;
  font-size: 12px;
  line-height: 1.7;
  color: var(--ink-3);
}

@media (hover: hover) and (pointer: fine) {
  .demo-back:hover {
    color: var(--ink);
  }

  .demo-icon:hover {
    background-color: var(--bg2);
    color: var(--ink);
  }

  .demo-check:hover {
    background-color: var(--bg2);
  }
}

/* ≤760px 与粗指针：面板的自动位移收掉（只影响动效，不重定布局断点） */
@media (max-width: 760px), (pointer: coarse) {
  .demo-rail-enter-from .demo-rail-sheet {
    transform: none;
  }
}

/* 减弱动效：可见节点直接处于可读终态（与 motion.css 的降级同一口径） */
@media (prefers-reduced-motion: reduce) {
  .demo-rail-enter-from,
  .demo-rail-leave-to {
    opacity: 1;
  }

  .demo-rail-enter-from .demo-rail-sheet {
    transform: none;
  }
}

html[data-motion="off"] .demo-rail-enter-from,
html[data-motion="off"] .demo-rail-leave-to {
  opacity: 1;
}

html[data-motion="off"] .demo-rail-enter-from .demo-rail-sheet {
  transform: none;
}

@media (max-width: 900px) {
  .demo-grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .demo-main {
    padding: 28px 16px 64px;
  }
}
</style>
