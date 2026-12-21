<script setup lang="ts">
/**
 * 设计系统预览：改版时对着这一页调令牌与组件，比逐页翻更快。
 * 色板、圆角、字体栈与时间表都从运行时读取 tokens.css 的实际取值，切深浅色后数值同步更新。
 */
import { computed, onMounted, ref, watch } from "vue";
import { Check, Plus, Search, Trash2 } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import StatusTag from "../components/StatusTag.vue";
import EmptyState from "../components/EmptyState.vue";
import { useTheme } from "../stores/theme";

const theme = useTheme();

/** 时间表：四个时长、三条曲线（--ease-standard 是 --ease 的别名）；位移与按压各一个值 */
const durations = [
  { token: "--dur-none", usage: "需要数值的立即切换" },
  { token: "--dur-instant", usage: "按下、小标记、短退出" },
  { token: "--dur-fast", usage: "hover、局部反馈、内容到位、抽屉退出" },
  { token: "--dur-base", usage: "面板进入、单个确定进度条（单次上限）" },
];

const curves = [
  { token: "--ease", usage: "基础曲线；可反向的状态变化" },
  { token: "--ease-standard", usage: "= --ease，表中「标准」" },
  { token: "--ease-enter", usage: "表中「入」：起步快、收尾稳" },
  { token: "--ease-exit", usage: "表中「出」：加速离开" },
];

const shifts = [
  { token: "--shift-press", usage: "指针按下：独立文字按钮下移" },
  { token: "--shift-sm", usage: "有方向的面板：靠近 4px" },
  { token: "--press-scale-sm", usage: "仅无文字的小图标按下" },
];

/** 三个可点 demo（按压 / 勾选 / 进度），用来当场演示规范 */
const demoChecked = ref(false);
const demoProgress = ref(0.35);
function stepProgress() {
  demoProgress.value = demoProgress.value >= 0.99 ? 0.05 : Math.min(1, demoProgress.value + 0.32);
}

/** 颜色：Magpie 单色语义（亮 / 深各一套，这里显示当前主题的实际取值） */
const swatchTokens = [
  { token: "--bg", usage: "页面底色" },
  { token: "--bg2", usage: "弱底：内嵌区、分段底" },
  { token: "--card", usage: "卡片与面板表面" },
  { token: "--ink", usage: "标题与正文" },
  { token: "--ink2", usage: "次级正文" },
  { token: "--ink3", usage: "辅助文字（重要状态配文字）" },
  { token: "--line", usage: "1px 细线与分割" },
  { token: "--btn", usage: "主按钮底、选中、当前" },
  { token: "--btn-ink", usage: "主按钮文字" },
  { token: "--code", usage: "代码块底" },
  { token: "--good", usage: "完成 / 通过" },
  { token: "--warn", usage: "待审核 / 逾期" },
  { token: "--bad", usage: "失败 / 删除" },
];

const fontTokens = [
  { token: "--font", usage: "正文与标题：系统字体栈，中文回退在栈尾" },
  { token: "--font-mono", usage: "代码、快捷键与数字（tabular-nums）" },
];

const radii = ["--r-shell", "--r-xl", "--r-lg", "--r-md", "--r-sm", "--r-pill"];
const spaces = ["--space-xxs", "--space-xs", "--space-sm", "--space-md", "--space-lg", "--space-xl", "--space-xxl"];

const values = ref<Record<string, string>>({});

/** 读取根上的实际取值；别名（var(--x)）逐层解析到最终值 */
function readValue(style: CSSStyleDeclaration, token: string): string {
  let value = style.getPropertyValue(token).trim();
  for (let depth = 0; depth < 4 && /^var\(--[\w-]+\)$/.test(value); depth += 1) {
    value = style.getPropertyValue(value.slice(4, -1).trim()).trim();
  }
  return value;
}

function readTokens() {
  if (typeof document === "undefined") return;
  const style = getComputedStyle(document.documentElement);
  const next: Record<string, string> = {};
  for (const item of [...swatchTokens, ...durations, ...curves, ...shifts, ...fontTokens]) {
    next[item.token] = readValue(style, item.token);
  }
  for (const token of radii) next[token] = readValue(style, token);
  values.value = next;
}

const typeScale = [
  { cls: "display-hero", label: "clamp(40px, 6vw, 64px) / 1.04 / 700", sample: "问一条规定，先看依据。" },
  { cls: "display-lg", label: "clamp(30px, 4vw, 42px) / 1.1 / 680", sample: "今天，先开始一件事。" },
  { cls: "display-md", label: "22px / 1.24 / 650", sample: "把目标拆成今天能做的事。" },
  { cls: "tagline", label: "15px / 1.35 / 650", sample: "进行中的计划" },
  { cls: "lead", label: "18px / 1.6 / 400 / ink2", sample: "引用来自已发布版本，回答不覆盖资料以外的内容。" },
  { cls: "caption", label: "12.5px / 1.5 / ink3", sample: "预计 45 分钟 · 完成后单独结算" },
];

const modeLabel = computed(() => {
  const map: Record<string, string> = { light: "浅色", dark: "深色", system: "跟随系统" };
  return map[theme.mode.value];
});

// 主题切换（页面按钮、顶栏按钮、系统变化）后重新读取，保证显示的是当前主题的取值
watch(() => theme.resolved.value, readTokens);

onMounted(readTokens);
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        eyebrow="Design system"
        title="设计系统"
        subtitle="所有页面只消费这里的令牌。改颜色、改圆角、改字号，改一处即可全站生效——改版时先在这一页对齐，再回到页面收尾。"
      >
        <template #actions>
          <div class="segmented">
            <button type="button" :class="{ active: theme.mode.value === 'light' }" @click="theme.setTheme('light'); readTokens()">浅色</button>
            <button type="button" :class="{ active: theme.mode.value === 'dark' }" @click="theme.setTheme('dark'); readTokens()">深色</button>
            <button type="button" :class="{ active: theme.mode.value === 'system' }" @click="theme.setTheme('system'); readTokens()">跟随系统</button>
          </div>
        </template>
      </PageHeader>

      <p class="hint current-mode">当前模式：{{ modeLabel }} · 生效为 <code>{{ theme.resolved.value }}</code></p>

      <section class="block">
        <h2 class="block__title">颜色</h2>
        <div class="swatches">
          <div v-for="item in swatchTokens" :key="item.token" class="swatch">
            <span class="swatch__chip" :style="{ background: `var(${item.token})` }" />
            <div class="swatch__meta">
              <p class="swatch__name">{{ item.token }}</p>
              <p class="swatch__value num">{{ values[item.token] || "—" }}</p>
              <p class="caption">{{ item.usage }}</p>
            </div>
          </div>
        </div>
        <p class="hint type-note">
          色板显示当前主题的实际取值，亮色 / 深色各一套，用上方的按钮切换对照。
          选中、当前与主按钮一律黑白反相；状态色只作辅助，重要状态配文字。
        </p>
      </section>

      <section class="block">
        <h2 class="block__title">字体阶梯</h2>
        <div class="type-list">
          <div v-for="item in typeScale" :key="item.cls" class="type-row">
            <span class="type-row__spec num">{{ item.label }}</span>
            <p :class="item.cls">{{ item.sample }}</p>
          </div>
        </div>
        <ul class="token-list font-list">
          <li v-for="item in fontTokens" :key="item.token">
            <code>{{ item.token }}</code>
            <span class="num">{{ values[item.token] || "—" }}</span>
            <span class="caption">{{ item.usage }}</span>
          </li>
        </ul>
        <p class="hint type-note">
          标题、字距、字重、行高全部静止。中文不使用苹果英文那套强负字距：汉字等宽，字距压到 -0.3px 以下会粘连笔画，标题用 -0.01em。
        </p>
      </section>

      <div class="grid-2">
        <section class="block">
          <h2 class="block__title">圆角</h2>
          <div class="radius-list">
            <div v-for="token in radii" :key="token" class="radius-item">
              <span class="radius-box" :style="{ borderRadius: `var(${token})` }" />
              <span class="caption num">{{ token.replace("--r-", "") }}</span>
              <span class="caption num">{{ values[token] || "—" }}</span>
            </div>
          </div>
        </section>

        <section class="block">
          <h2 class="block__title">间距刻度</h2>
          <div class="space-list">
            <div v-for="token in spaces" :key="token" class="space-item">
              <span class="space-bar" :style="{ width: `var(${token})` }" />
              <span class="caption num">{{ token.replace("--space-", "") }}</span>
            </div>
          </div>
        </section>
      </div>

      <section class="block">
        <h2 class="block__title">按钮</h2>
        <div class="row demo-row">
          <button class="btn btn-primary" type="button">主操作</button>
          <button class="btn btn-secondary" type="button">次操作</button>
          <button class="btn btn-quiet" type="button">弱操作</button>
          <button class="btn btn-danger" type="button"><Trash2 :size="14" /> 危险</button>
          <button class="btn btn-primary" type="button" disabled>不可用</button>
          <button class="btn btn-primary btn-sm" type="button"><Plus :size="13" /> 小号</button>
          <button class="btn btn-block btn-secondary" type="button" style="max-width: 220px">块级按钮</button>
          <button class="icon-btn" type="button" aria-label="搜索"><Search :size="15" /></button>
        </div>
        <p class="hint">主按钮黑白反相，悬停降到 88% 不透明度；次按钮悬停只深化边线；禁用降到 45% 不透明度。</p>
      </section>

      <section class="block">
        <h2 class="block__title">标签与状态</h2>
        <div class="row demo-row">
          <span class="tag">默认</span>
          <span class="tag tag-success">已完成</span>
          <span class="tag tag-warning">待审核</span>
          <span class="tag tag-danger">处理失败</span>
          <span class="tag tag-info">处理中</span>
          <span class="tag tag-blue">进行中</span>
          <span class="demo-dark"><span class="tag tag-dark">暗底</span></span>
          <StatusTag status="published" />
          <StatusTag status="refused" />
          <StatusTag status="pending" />
        </div>
      </section>

      <div class="grid-2">
        <section class="block">
          <h2 class="block__title">表单</h2>
          <div class="stack-sm">
            <div class="field">
              <label for="demo-input">任务标题</label>
              <input id="demo-input" class="input" placeholder="例如：复习二叉树遍历" />
              <p class="hint">默认态</p>
            </div>
            <div class="field">
              <label for="demo-select">优先级</label>
              <select id="demo-select" class="select">
                <option>普通</option>
                <option>优先</option>
              </select>
            </div>
            <div class="field">
              <label for="demo-area">说明</label>
              <textarea id="demo-area" class="textarea" rows="2" placeholder="补充一点背景" />
            </div>
            <label class="checkline"><input type="checkbox" checked /> 完成后自动结算</label>
            <p class="field-error">这是一条字段错误提示。</p>
          </div>
        </section>

        <section class="block">
          <h2 class="block__title">表格</h2>
          <div class="table-wrap">
            <table class="data">
              <thead>
                <tr>
                  <th>文档</th>
                  <th>版本</th>
                  <th>状态</th>
                  <th>片段</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>本科生学籍管理规定</td>
                  <td class="num">v1</td>
                  <td><StatusTag status="published" /></td>
                  <td class="num">10</td>
                </tr>
                <tr>
                  <td>国家奖学金评审办法</td>
                  <td class="num">v1</td>
                  <td><StatusTag status="ready" /></td>
                  <td class="num">7</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>

      <section class="block">
        <h2 class="block__title">容器</h2>
        <div class="grid-3">
          <article class="card">
            <h3 class="tagline">卡片</h3>
            <p class="caption">用于重复条目与浮层，页面分区靠留白与细线。</p>
          </article>
          <article class="card card-flat">
            <h3 class="tagline">扁平卡</h3>
            <p class="caption">白底 + 1px 细线，用于内嵌说明与次级区块。</p>
          </article>
          <article class="tile-dark">
            <h3 class="tagline">暗色瓦片</h3>
            <p class="caption">沉浸区块，标题与进度常放这里。</p>
            <p class="row tile-dark__note">
              <Check :size="13" /> 对比度按暗底重算
            </p>
          </article>
        </div>
      </section>

      <section class="block">
        <h2 class="block__title">动效</h2>

        <div class="motion-grid">
          <div>
            <p class="motion-sub">时长阶梯</p>
            <ul class="token-list">
              <li v-for="item in durations" :key="item.token">
                <code>{{ item.token }}</code>
                <span class="num">{{ values[item.token] || "—" }}</span>
                <span class="caption">{{ item.usage }}</span>
              </li>
            </ul>
          </div>
          <div>
            <p class="motion-sub">曲线</p>
            <ul class="token-list">
              <li v-for="item in curves" :key="item.token">
                <code>{{ item.token }}</code>
                <span class="caption">{{ item.usage }}</span>
                <span class="num curve">{{ values[item.token] || "—" }}</span>
              </li>
            </ul>
          </div>
          <div class="motion-grid__full">
            <p class="motion-sub">位移与按压</p>
            <ul class="token-list">
              <li v-for="item in shifts" :key="item.token">
                <code>{{ item.token }}</code>
                <span class="num">{{ values[item.token] || "—" }}</span>
                <span class="caption">{{ item.usage }}</span>
              </li>
            </ul>
          </div>
        </div>

        <div class="motion-demos">
          <div class="motion-demo">
            <p class="caption">按压 · 独立文字按钮下移 1px</p>
            <!-- .m-press：独立文字按钮的按压反馈，下移 1px，不缩放 -->
            <button class="btn btn-primary m-press" type="button">按住看反馈</button>
          </div>
          <div class="motion-demo">
            <p class="caption">勾选 · 勾号 opacity 90ms</p>
            <button
              class="demo-check"
              type="button"
              :aria-pressed="demoChecked"
              aria-label="勾选演示"
              @click="demoChecked = !demoChecked"
            >
              <span v-if="demoChecked" class="demo-check__mark"><Check :size="10" /></span>
            </button>
          </div>
          <div class="motion-demo">
            <p class="caption">进度 · scaleX 200ms</p>
            <div class="demo-progress">
              <span :style="{ transform: `scaleX(${demoProgress})` }" />
            </div>
            <button class="btn btn-quiet btn-sm" type="button" @click="stepProgress">推进</button>
          </div>
        </div>

        <p class="motion-more">
          <RouterLink class="text-link" to="/motion">打开动效演示台，逐个重播 →</RouterLink>
        </p>

        <p class="hint">
          红线：颜色快（90–140ms）/ 面板与确定进度 200ms；面板位移 ≤4px，按压位移 1px；勾号与「已打卡」的终态是普通 CSS，
          不依赖动画跑完；<code>prefers-reduced-motion</code> 或手动关闭动效时不做任何补间，直接显示终态。
        </p>
      </section>

      <div class="grid-2">
        <section class="block">
          <h2 class="block__title">空态</h2>
          <EmptyState title="这段时间还没有专注记录" description="完成一次专注后，这里按天显示真实时长。" compact>
            <button class="btn btn-primary btn-sm" type="button">开始专注</button>
          </EmptyState>
        </section>

        <section class="block">
          <h2 class="block__title">加载</h2>
          <div class="stack-sm">
            <div class="skeleton" style="height: 14px; width: 60%" />
            <div class="skeleton" style="height: 14px; width: 85%" />
            <div class="skeleton" style="height: 48px" />
            <div class="skeleton" style="height: 14px; width: 40%" />
          </div>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped>
.current-mode {
  margin-bottom: 20px;
}

.current-mode code,
.hint code {
  font-family: var(--font-mono);
  font-size: 12px;
  background: var(--well);
  padding: 1px 6px;
  border-radius: var(--r-sm);
}

.block {
  margin-bottom: 40px;
}

.block__title {
  font-family: var(--font-display);
  font-size: 16px;
  font-weight: 650;
  letter-spacing: 0;
  color: var(--ink);
  margin-bottom: 14px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--line);
}

.swatches {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: 12px;
}

.swatch {
  display: flex;
  gap: 12px;
  align-items: center;
  padding: 12px;
  border-radius: var(--r-md);
  background: var(--card);
  border: 1px solid var(--card-edge);
}

.swatch__chip {
  width: 40px;
  height: 40px;
  border-radius: var(--r-sm);
  border: 1px solid var(--line-2);
  flex-shrink: 0;
}

.swatch__name {
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-weight: 600;
}

.swatch__value {
  font-size: 12px;
  color: var(--ink-3);
}

.swatch .caption {
  font-size: 12px;
}

.type-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.type-row {
  display: grid;
  grid-template-columns: 150px minmax(0, 1fr);
  gap: 18px;
  align-items: baseline;
  padding-bottom: 10px;
  border-bottom: 1px dashed var(--line-2);
}

.type-row__spec {
  font-size: 12px;
  color: var(--ink-3);
}

.type-note {
  margin-top: 12px;
  max-width: 720px;
}

.radius-list {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
}

.radius-item {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}

.radius-box {
  width: 54px;
  height: 54px;
  background: var(--well);
  border: 1px solid var(--line-2);
}

.space-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.space-item {
  display: flex;
  align-items: center;
  gap: 10px;
}

.space-bar {
  height: 10px;
  background: var(--accent);
  opacity: 0.3;
  border-radius: var(--r-pill);
  min-width: 2px;
}

.demo-row {
  gap: 10px;
  flex-wrap: wrap;
  align-items: center;
}

/* 暗底标签的字色是深色瓦片墨色：给它一块深色面，才看得出实际效果 */
.demo-dark {
  display: inline-flex;
  padding: 4px 6px;
  border-radius: var(--r-pill);
  background: var(--tile);
}

/* ---------- 动效区块 ---------- */
.motion-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 24px;
  margin-bottom: 24px;
}

.motion-grid__full {
  grid-column: 1 / -1;
}

.motion-sub {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-2);
  margin-bottom: 8px;
}

.font-list {
  margin-top: 14px;
}

.token-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.token-list li {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 6px 0;
  border-top: 1px solid var(--line);
  font-size: 13px;
}

.token-list li:first-child {
  border-top: 0;
}

.token-list code {
  font-family: var(--font-mono);
  font-size: 12px;
  background-color: var(--well);
  padding: 1px 6px;
  border-radius: var(--r-sm);
  white-space: nowrap;
}

.token-list .num {
  font-size: 12px;
  color: var(--ink-3);
  white-space: nowrap;
}

.token-list .curve {
  margin-left: auto;
}

/* 字体栈是一整行取值：令牌、取值、说明竖排 */
.token-list.font-list li {
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}

.token-list.font-list .num {
  white-space: normal;
  overflow-wrap: anywhere;
}

.motion-demos {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 24px;
  padding: 20px;
  border-radius: var(--r-lg);
  background: var(--card);
  border: 1px solid var(--card-edge);
  margin-bottom: 12px;
}

.motion-demo {
  display: flex;
  flex-direction: column;
  gap: 10px;
  align-items: flex-start;
}

.motion-more {
  margin-top: 10px;
  font-size: 13px;
}

/* 暗色瓦片内的说明：底色由 .tile-dark 决定（两套主题下都是深色），字色取深色瓦片自己的墨色 */
.tile-dark .caption {
  color: var(--tile-ink3);
}

.tile-dark__note {
  margin-top: 10px;
  font-size: 13px;
  color: var(--tile-ink2);
}

/* demo 用的勾选框与生产页同一套规则（终态是普通 CSS，不是 keyframes）：圆圈静止，勾号挂载时 opacity 0→1 一次 */
.demo-check {
  width: 22px;
  height: 22px;
  border-radius: var(--r-pill);
  border: 1.5px solid var(--color-control-border);
  background-color: transparent;
  color: transparent;
  display: inline-flex;
  align-items: center;
  justify-content: center;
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

.demo-progress {
  width: 100%;
  height: 6px;
  border-radius: var(--r-pill);
  background-color: var(--well);
  overflow: hidden;
}

.demo-progress span {
  display: block;
  width: 100%;
  height: 100%;
  border-radius: var(--r-pill);
  background-color: var(--accent);
  transform-origin: left center;
  transition: transform var(--dur-base) var(--ease-standard);
}

@media (hover: hover) and (pointer: fine) {
  .demo-check:hover {
    background-color: var(--bg2);
  }
}

@media (max-width: 734px) {
  .motion-grid,
  .motion-demos {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
