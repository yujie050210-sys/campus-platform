<script setup lang="ts">
/**
 * 设计系统预览：改版时对着这一页调令牌与组件，比逐页翻更快。
 * 色板直接从运行时读取 CSS 变量，切深浅色后数值同步更新。
 */
import { computed, onMounted, ref } from "vue";
import { Check, Plus, Search, Trash2 } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import StatusTag from "../components/StatusTag.vue";
import EmptyState from "../components/EmptyState.vue";
import { useTheme } from "../stores/theme";

const theme = useTheme();

const durations = [
  { token: "--dur-instant", usage: "按压起始、勾选填充、hover 颜色" },
  { token: "--dur-fast", usage: "按钮 hover、边框、细小图标" },
  { token: "--dur-base", usage: "状态互换、就地确认、指示器滑动" },
  { token: "--dur-slow", usage: "面板 / 抽屉 / 浮层进场" },
  { token: "--dur-deliberate", usage: "进度环 / 柱 / 条的形状增长" },
  { token: "--dur-ceiling", usage: "硬上限，光晕等一次性动效" },
];

const curves = [
  { token: "--ease-standard", usage: "双向对称：状态互换、颜色、进度" },
  { token: "--ease-enter", usage: "起步快收尾稳：进场" },
  { token: "--ease-exit", usage: "加速离开：退场" },
  { token: "--ease-spring", usage: "过冲 ≤4%：勾号、碰吸、落座" },
];

/** 三个可点 demo（按压 / 勾选 / 进度），用来当场演示规范 */
const demoChecked = ref(false);
const demoProgress = ref(0.35);
function stepProgress() {
  demoProgress.value = demoProgress.value >= 0.99 ? 0.05 : Math.min(1, demoProgress.value + 0.32);
}

const swatchTokens = [
  { name: "primary", token: "--color-primary", usage: "主操作 / 链接" },
  { name: "primary-hover", token: "--color-primary-hover", usage: "主按钮悬停" },
  { name: "ink", token: "--color-ink", usage: "标题与正文" },
  { name: "body", token: "--color-body", usage: "长文正文" },
  { name: "muted", token: "--color-muted", usage: "次要说明" },
  { name: "canvas", token: "--color-canvas", usage: "页面底色" },
  { name: "card", token: "--color-card", usage: "卡片表面" },
  { name: "parchment", token: "--color-parchment", usage: "内嵌区块" },
  { name: "pearl", token: "--color-pearl", usage: "表头 / 行悬停" },
  { name: "hairline", token: "--color-hairline", usage: "描边与分割" },
  { name: "tile", token: "--color-tile", usage: "暗色沉浸区" },
  { name: "success", token: "--color-success", usage: "完成 / 通过" },
  { name: "warning", token: "--color-warning", usage: "待审核 / 逾期" },
  { name: "danger", token: "--color-danger", usage: "失败 / 删除" },
  { name: "info", token: "--color-info", usage: "处理中 / 提示" },
];

const values = ref<Record<string, string>>({});

function readTokens() {
  const style = getComputedStyle(document.documentElement);
  const next: Record<string, string> = {};
  for (const item of swatchTokens) next[item.token] = style.getPropertyValue(item.token).trim();
  for (const item of durations) next[item.token] = style.getPropertyValue(item.token).trim();
  for (const item of curves) next[item.token] = style.getPropertyValue(item.token).trim();
  values.value = next;
}

const typeScale = [
  { cls: "display-hero", label: "56 / 1.07 / -0.6px", sample: "问一条规定，先看依据。" },
  { cls: "display-lg", label: "40 / 1.1 / -0.5px", sample: "今天，先开始一件事。" },
  { cls: "display-md", label: "28 / 1.2 / -0.3px", sample: "把目标拆成今天能做的事。" },
  { cls: "tagline", label: "21 / 1.3 / 600", sample: "进行中的计划" },
  { cls: "lead", label: "17 / 1.6 / muted", sample: "引用来自已发布版本，回答不覆盖资料以外的内容。" },
  { cls: "caption", label: "12 / 1.4 / muted", sample: "预计 45 分钟 · 完成后单独结算" },
];

const radii = ["--radius-xs", "--radius-sm", "--radius-md", "--radius-lg", "--radius-pill"];
const spaces = ["--space-xxs", "--space-xs", "--space-sm", "--space-md", "--space-lg", "--space-xl", "--space-xxl"];

const modeLabel = computed(() => {
  const map: Record<string, string> = { light: "浅色", dark: "深色", system: "跟随系统" };
  return map[theme.mode.value];
});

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
              <p class="swatch__name">{{ item.name }}</p>
              <p class="swatch__value num">{{ values[item.token] || "—" }}</p>
              <p class="caption">{{ item.usage }}</p>
            </div>
          </div>
        </div>
      </section>

      <section class="block">
        <h2 class="block__title">字体阶梯</h2>
        <div class="type-list">
          <div v-for="item in typeScale" :key="item.cls" class="type-row">
            <span class="type-row__spec num">{{ item.label }}</span>
            <p :class="item.cls">{{ item.sample }}</p>
          </div>
        </div>
        <p class="hint type-note">
          中文不使用苹果英文那套强负字距：汉字等宽，字距压到 -0.3px 以下会粘连笔画，正文统一 -0.01em。
        </p>
      </section>

      <div class="grid-2">
        <section class="block">
          <h2 class="block__title">圆角</h2>
          <div class="radius-list">
            <div v-for="token in radii" :key="token" class="radius-item">
              <span class="radius-box" :style="{ borderRadius: `var(${token})` }" />
              <span class="caption num">{{ token.replace("--radius-", "") }}</span>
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
        <p class="hint">按压统一 <code>scale(0.95)</code>，禁用降到 42% 不透明度，是这套界面唯一的“物理反馈”。</p>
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
          <span class="tag tag-dark">暗底</span>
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
            <p class="caption">浅底无描边，用于内嵌说明。</p>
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
        </div>

        <div class="motion-demos">
          <div class="motion-demo">
            <p class="caption">按压 · 与全站按钮同一档</p>
            <!-- 不加 .m-press：全站按钮走的是 .btn:active 的 scale(0.95)，
                 演示必须和真按钮一致，否则这一页就成了「演示一套、页面另一套」 -->
            <button class="btn btn-primary" type="button">按住看反馈</button>
          </div>
          <div class="motion-demo">
            <p class="caption">勾选 · 90ms 填充 + 140ms 弹簧勾号</p>
            <button
              class="demo-check"
              :class="{ checked: demoChecked }"
              type="button"
              :aria-pressed="demoChecked"
              @click="demoChecked = !demoChecked"
            >
              <Check :size="12" />
            </button>
          </div>
          <div class="motion-demo">
            <p class="caption">进度 · scaleX 400ms</p>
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
          红线：颜色快（90–140ms）/ 位置慢（200–280ms）；位移 ≤16px；勾号与「已打卡」必须是普通 CSS 终态，
          不依赖 keyframes；<code>prefers-reduced-motion</code> 下位移归零但状态依然可见。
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
  box-shadow: var(--shadow), inset 0 0 0 1px var(--card-edge), inset 0 1px 0 var(--card-line);
}

.swatch__chip {
  width: 40px;
  height: 40px;
  border-radius: var(--r-sm);
  box-shadow: inset 0 0 0 1px var(--line-2);
  flex-shrink: 0;
}

.swatch__name {
  font-size: 13px;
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
  box-shadow: inset 0 0 0 1px var(--line-2);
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

/* ---------- 动效区块 ---------- */
.motion-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 24px;
  margin-bottom: 24px;
}

.motion-sub {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-2);
  margin-bottom: 8px;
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

.motion-demos {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 24px;
  padding: 20px;
  border-radius: var(--r-lg);
  background: var(--card);
  box-shadow: var(--shadow), inset 0 0 0 1px var(--card-edge), inset 0 1px 0 var(--card-line);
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

/* 暗色瓦片内的说明：底色由 .tile-dark 决定，这里只给暗底上读得清的字色 */
.tile-dark .caption {
  color: var(--color-body-muted);
}

.tile-dark__note {
  margin-top: 10px;
  font-size: 13px;
  color: var(--accent-light);
}

/* demo 用的勾选框与生产页同一套规则（终态是普通 CSS，不是 keyframes） */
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
  background-color: var(--accent);
  border-color: var(--accent);
  color: var(--accent-ink);
}

.demo-check.checked svg {
  opacity: 1;
  transform: scale(1);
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
  transition: transform var(--dur-deliberate) var(--ease-standard);
}

@media (max-width: 734px) {
  .motion-grid,
  .motion-demos {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
