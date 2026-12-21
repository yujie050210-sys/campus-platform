<script setup lang="ts">
/**
 * 全局命令面板：⌘K / Ctrl+K 唤起。
 * 两种用途：
 * 1. 跳转与动作（页面导航、开始专注、切换主题、重置演示数据）；
 * 2. 一句话速记 —— 输入里带日期/时间/时长就解析成待办，直接 POST /tasks。
 *    旧版本地草稿不自动导入，只在面板里提供人工确认入口。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import {
  BookOpen,
  CalendarDays,
  CornerDownLeft,
  GraduationCap,
  LayoutGrid,
  Library,
  Moon,
  Plus,
  RotateCcw,
  Search,
  Settings,
  Shield,
  Sparkles,
  Sun,
  Timer,
} from "lucide-vue-next";
import { api, ApiError, newIdempotencyKey } from "../api/client";
import type { Task } from "../api/types";
import { demoState, parseCapture, removeCapture, weekdayLabel } from "../mock/store";
import { useTheme } from "../stores/theme";

const props = defineProps<{
  canDemoReset?: boolean;
  onResetDemo?: () => Promise<{ generation: number }>;
}>();

const router = useRouter();
const theme = useTheme();

const open = ref(false);
const query = ref("");
const active = ref(0);
const inputRef = ref<HTMLInputElement | null>(null);
const panelRef = ref<HTMLElement | null>(null);
const savedTip = ref("");
/** 速记提交失败 / 草稿导入失败的可见提示。 */
const captureError = ref("");
const captureBusy = ref(false);
const importing = ref(false);
/** 打开前的焦点元素：关闭后归还，避免焦点掉到 body */
let lastActive: HTMLElement | null = null;
/** 选中条目切页时置 true：这一路不归还焦点（焦点由新页标题接管） */
let skipRestore = false;
/** 失败重试复用同一 key：同一份解析结果不会重复建任务。 */
let captureKey: string | null = null;
let captureSignature = "";

type Item = {
  id: string;
  label: string;
  hint: string;
  icon: typeof Search;
  run: () => void | Promise<void>;
};

const parsed = computed(() => parseCapture(query.value));

function signatureOf(): string {
  const p = parsed.value;
  return JSON.stringify([p.title, p.date, p.minutes, p.clock]);
}

function clearTipLater(ms = 2400) {
  window.setTimeout(() => (savedTip.value = ""), ms);
}

/** 速记 → POST /tasks；成功后立即离开本地草稿路径。 */
async function submitCapture() {
  if (captureBusy.value) return;
  const p = parsed.value;
  if (!p.matched) return;

  const signature = signatureOf();
  if (!captureKey || signature !== captureSignature) {
    captureKey = newIdempotencyKey();
    captureSignature = signature;
  }
  const key = captureKey;

  const body: Record<string, unknown> = {
    title: p.title,
    scheduled_date: p.date,
    estimated_minutes: p.minutes,
  };
  // 解析不出时间时不传字段（不是 null）：让后端保持 planned_start_time 为空。
  if (p.clock) body.planned_start_time = p.clock;

  captureBusy.value = true;
  captureError.value = "";
  try {
    await api<Task>("/tasks", {
      method: "POST",
      body,
      headers: { "X-Idempotency-Key": key },
    });
    captureKey = null;
    captureSignature = "";
    savedTip.value = `已加入待办：${p.date} · ${p.minutes} 分钟`;
    query.value = "";
    clearTipLater();
  } catch (err) {
    captureError.value = `速记提交失败：${(err as ApiError).message || "请重试"}`;
  } finally {
    captureBusy.value = false;
  }
}

/** 旧本地草稿：只有用户点击才逐条提交；失败即停，剩余草稿保留。 */
async function importDrafts() {
  if (importing.value || !demoState.captures.length) return;
  importing.value = true;
  captureError.value = "";
  let imported = 0;
  try {
    for (const draft of [...demoState.captures]) {
      const body: Record<string, unknown> = {
        title: draft.title,
        scheduled_date: draft.date,
        estimated_minutes: draft.minutes,
      };
      if (draft.clock) body.planned_start_time = draft.clock;
      await api<Task>("/tasks", {
        method: "POST",
        body,
        headers: { "X-Idempotency-Key": newIdempotencyKey() },
      });
      removeCapture(draft.id);
      imported += 1;
    }
    savedTip.value = `已导入 ${imported} 条本地草稿`;
    clearTipLater();
  } catch (err) {
    captureError.value = `导入中断：${(err as ApiError).message || "请重试"}；剩余草稿仍保留在本地`;
  } finally {
    importing.value = false;
  }
}

const navigations: Item[] = [
  { id: "today", label: "今日", hint: "任务、打卡、专注", icon: LayoutGrid, run: () => go("/today") },
  { id: "library", label: "知识库 · 资料", hint: "个人资料、校园制度与个人 Wiki", icon: Library, run: () => go("/library") },
  { id: "govern", label: "知识库 · 治理", hint: "文档版本、构建任务、学业规则、问答记录", icon: BookOpen, run: () => go("/library/govern") },
  { id: "quality", label: "知识库 · 质量", hint: "指标概览、知识缺口、反馈、评测候选", icon: Shield, run: () => go("/library/quality") },
  { id: "eval-report", label: "评测报告（只读）", hint: "36 题检索与门控消融报告", icon: Shield, run: () => go("/library/quality/eval-report") },
  { id: "assistant", label: "助手", hint: "带原文引用的校园问答", icon: Sparkles, run: () => go("/assistant") },
  { id: "timetable", label: "课表", hint: "课表与导入", icon: CalendarDays, run: () => go("/timetable") },
  { id: "schedule", label: "本周安排", hint: "周视图 · 拖拽改期", icon: CalendarDays, run: () => go("/schedule") },
  { id: "plans", label: "学习计划", hint: "计划与进度", icon: BookOpen, run: () => go("/plans") },
  { id: "insights", label: "记录", hint: "学习统计与复盘", icon: Timer, run: () => go("/insights") },
  { id: "graduation", label: "毕业自查", hint: "学分与学位自查", icon: GraduationCap, run: () => go("/graduation") },
  { id: "onboarding", label: "首启引导", hint: "配置院系年级与首份资料", icon: Sparkles, run: () => go("/onboarding") },
  { id: "campus", label:"校园地图", hint:"楼栋、校区和收藏", icon: GraduationCap, run:()=>go("/campus") },
  { id: "settings", label: "设置", hint: "学期、地图、模型、同步与隐私", icon: Settings, run: () => go("/settings") },
  { id: "settings-ai", label: "AI 模型设置", hint: "BYOK / 本机模型 / Mock", icon: Sparkles, run: () => go("/settings/ai") },
  { id: "settings-privacy", label: "隐私与数据", hint: "导出与按范围清理", icon: Shield, run: () => go("/settings/privacy") },
];

const actions = computed<Item[]>(() => {
  const list: Item[] = [
    {
      id: "theme",
      label: theme.resolved.value === "dark" ? "切换到浅色" : "切换到深色",
      hint: "浅灰白 / 炭黑",
      icon: theme.resolved.value === "dark" ? Sun : Moon,
      run: () => {
        theme.toggleTheme();
        close();
      },
    },
    {
      id: "focus",
      label: "开始 25 分钟专注",
      hint: "全屏浮层",
      icon: Timer,
      run: () => go("/focus?minutes=25"),
    },
  ];
  if (props.canDemoReset && props.onResetDemo) {
    list.push({
      id: "reset-demo-workspace",
      label: "重置示例工作区",
      hint: "仅示例库可用",
      icon: RotateCcw,
      run: async () => {
        try {
          const { ElMessageBox } = await import("element-plus");
          await ElMessageBox.confirm(
            "重置示例库将清除当前示例修改、推进工作区代次并恢复初始合成语料与学习记录（不会影响个人库）。是否继续？",
            "重置示例工作区",
            {
              confirmButtonText: "确认重置",
              cancelButtonText: "取消",
              type: "warning",
            },
          );
        } catch {
          return;
        }
        captureError.value = "";
        try {
          const res = await props.onResetDemo!();
          savedTip.value = `示例库已重置（代次 v${res.generation}）`;
          clearTipLater();
        } catch (err) {
          captureError.value = err instanceof Error ? err.message : "重置示例失败";
        }
      },
    });
  }
  return list;
});

const items = computed<Item[]>(() => {
  const keyword = query.value.trim();
  const drafts: Item[] = demoState.captures.length
    ? [
        {
          id: "import-drafts",
          label: `${demoState.captures.length} 条本地草稿待导入`,
          hint: importing.value ? "导入中…" : "逐条加入待办，成功后移出本地",
          icon: RotateCcw,
          run: () => importDrafts(),
        },
      ]
    : [];
  const pool = [...drafts, ...navigations, ...actions.value];
  const matched = keyword ? pool.filter((item) => item.label.includes(keyword) || item.hint.includes(keyword)) : pool;
  if (keyword && parsed.value.matched) {
    const capture: Item = {
      id: "capture",
      label: `记录「${parsed.value.title}」`,
      hint: `${parsed.value.date} ${weekdayLabel(parsed.value.date)}${parsed.value.clock ? ` ${parsed.value.clock}` : ""} · ${parsed.value.minutes} 分钟`,
      icon: Plus,
      run: () => submitCapture(),
    };
    return [capture, ...matched];
  }
  return matched;
});

watch(query, () => {
  active.value = 0;
});

function go(path: string) {
  // 选中条目会切页：这一路不要归还焦点，焦点归新页标题（见 AppShell.onPageEnter）
  skipRestore = true;
  close();
  void router.push(path);
}

function openPalette() {
  if (!open.value) lastActive = document.activeElement as HTMLElement | null;
  skipRestore = false;
  open.value = true;
  query.value = "";
  active.value = 0;
  captureError.value = "";
  void nextTick(() => inputRef.value?.focus());
}

function close() {
  open.value = false;
  // 退场被打断（0ms、减弱动效、快速重开）时 @after-leave 不会来：这里补还一次焦点。
  void nextTick(() => {
    if (!open.value && lastActive) restoreFocus();
  });
}

/** 焦点归还：面板离场后把焦点还给打开它的控件；已移除则落回稳定的页面标题。只归还一次。 */
function restoreFocus() {
  if (skipRestore) {
    skipRestore = false;
    lastActive = null;
    return;
  }
  const target = lastActive;
  lastActive = null;
  if (!target) return; // 已在 nextTick 路径归还过（退场被打断 / 0ms / 快速重开）
  if (document.contains(target)) {
    target.focus({ preventScroll: true });
    return;
  }
  document.querySelector<HTMLElement>("h1[data-page-title]")?.focus({ preventScroll: true });
}

/** 面板内 Tab / Shift+Tab 循环（3 行逻辑，不引依赖；只取 DOM 更新后的可见节点） */
function onPanelKeydown(event: KeyboardEvent) {
  if (event.key !== "Tab") return;
  const panel = panelRef.value;
  if (!panel) return;
  const nodes = Array.from(
    panel.querySelectorAll<HTMLElement>(
      'button:not([disabled]), a[href], input, select, textarea, [tabindex]:not([tabindex="-1"])',
    ),
  ).filter((node) => node.getClientRects().length > 0);
  if (!nodes.length) return;
  const first = nodes[0];
  const last = nodes[nodes.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

function submit() {
  const item = items.value[active.value];
  if (item) item.run();
}

function move(step: number) {
  if (!items.value.length) return;
  active.value = (active.value + step + items.value.length) % items.value.length;
}

function onKeydown(event: KeyboardEvent) {
  if(event.defaultPrevented) return;
  const isCombo = (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k";
  if (isCombo) {
    event.preventDefault();
    open.value ? close() : openPalette();
    return;
  }
  if (!open.value) return;
  if (event.key === "Escape") close();
  if (event.key === "ArrowDown") {
    event.preventDefault();
    move(1);
  }
  if (event.key === "ArrowUp") {
    event.preventDefault();
    move(-1);
  }
  if (event.key === "Enter") {
    event.preventDefault();
    submit();
  }
}

onMounted(() => window.addEventListener("keydown", onKeydown));
onBeforeUnmount(() => window.removeEventListener("keydown", onKeydown));

defineExpose({ openPalette });
</script>

<template>
  <Teleport to="body">
    <Transition name="palette" @after-leave="restoreFocus">
      <div v-if="open" class="palette-layer" @click.self="close">
        <div
          ref="panelRef"
          class="palette"
          role="dialog"
          aria-modal="true"
          aria-label="命令面板"
          @keydown="onPanelKeydown"
        >
          <div class="palette__input">
            <Search :size="17" class="palette__icon" />
            <input
              ref="inputRef"
              v-model="query"
              type="text"
              placeholder="跳转、执行动作，或写「明天 19:00 复习线代 45 分钟」"
              spellcheck="false"
            />
            <kbd>ESC</kbd>
          </div>

          <p v-if="savedTip" class="palette__tip">{{ savedTip }}</p>
          <p v-if="captureError" class="palette__tip palette__tip--error" role="alert">{{ captureError }}</p>

          <ul class="palette__list">
            <li v-for="(item, index) in items" :key="item.id">
              <button
                type="button"
                class="row"
                :class="{ active: index === active }"
                @mouseenter="active = index"
                @click="item.run()"
              >
                <component :is="item.icon" :size="15" class="row__icon" />
                <span class="row__label">{{ item.label }}</span>
                <span class="row__hint">{{ item.hint }}</span>
                <CornerDownLeft v-if="index === active" :size="13" class="row__enter" />
              </button>
            </li>
            <li v-if="!items.length" class="palette__empty">
              没有匹配项。试着输入「明天」「45 分钟」这类关键词。
            </li>
          </ul>

          <footer class="palette__foot">
            <span><kbd>↑</kbd><kbd>↓</kbd> 选择</span>
            <span><kbd>↵</kbd> 执行</span>
            <span class="grow" />
            <span class="muted">速记直接加入待办，失败重试不会重复创建</span>
          </footer>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
/* 67：单一纯色遮罩，根负责淡入（200ms）；面板从上方靠近 4px，不单独淡入。 */
.palette-layer {
  position: fixed;
  inset: 0;
  z-index: 90;
  background-color: var(--scrim);
  display: flex;
  justify-content: center;
  align-items: flex-start;
  padding: 12vh 16px 16px;
}

.palette {
  position: relative;
  width: min(640px, 100%);
  border-radius: var(--r-lg);
  overflow: hidden;
  background: var(--card);
  border: 1px solid var(--line);
  box-shadow: var(--shadow);
}

.palette__input {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 14px 18px;
  border-bottom: 1px solid var(--color-divider);
}

.palette__icon {
  color: var(--color-muted);
  flex-shrink: 0;
}

.palette__input input {
  flex: 1;
  border: 0;
  outline: none;
  background: transparent;
  font-size: 16px;
  color: var(--color-ink);
}

.palette__input input::placeholder {
  color: var(--color-muted);
}

kbd {
  font-family: var(--font-mono);
  font-size: 10px;
  line-height: 1;
  padding: 3px 5px;
  border-radius: 5px;
  background: var(--color-parchment);
  color: var(--color-muted);
  border: 1px solid var(--color-hairline);
}

.palette__tip {
  margin: 10px 18px 0;
  font-size: 12px;
  color: var(--color-success);
  background: var(--color-success-bg);
  border-radius: 8px;
  padding: 7px 10px;
}

.palette__tip--error {
  color: var(--color-danger);
  background: var(--color-danger-bg);
}

.palette__list {
  list-style: none;
  margin: 0;
  padding: 8px;
  max-height: 46vh;
  overflow-y: auto;
}

.row {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  border: 0;
  background: transparent;
  border-radius: var(--r-sm);
  padding: 10px 12px;
  text-align: left;
  color: var(--color-body);
  transition: background-color var(--dur-fast) var(--ease-standard);
}

.row.active {
  background-color: var(--color-parchment);
}

.row__icon {
  color: var(--color-muted);
  flex-shrink: 0;
}

.row__label {
  font-size: 14px;
  color: var(--color-ink);
}

.row__hint {
  margin-left: auto;
  font-size: 12px;
  color: var(--color-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 46%;
}

.row__enter {
  color: var(--color-primary);
  flex-shrink: 0;
}

.palette__empty {
  padding: 18px 14px;
  font-size: 13px;
  color: var(--color-muted);
  list-style: none;
}

.palette__foot {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 10px 18px;
  border-top: 1px solid var(--color-divider);
  font-size: 11px;
  color: var(--color-muted);
  background: var(--color-pearl);
}

.palette__foot span {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.palette__foot .grow {
  flex: 1;
}

/* 进：根淡入 + 面板从上方靠近 4px（200ms）；出：只淡出（140ms）。 */
.palette-enter-active {
  transition: opacity var(--dur-base) var(--ease-enter);
}

.palette-enter-active .palette {
  transition: transform var(--dur-base) var(--ease-enter);
}

.palette-enter-from {
  opacity: 0;
}

.palette-enter-from .palette {
  transform: translateY(calc(-1 * var(--shift-sm)));
}

.palette-leave-active {
  transition: opacity var(--dur-fast) var(--ease-exit);
}

.palette-leave-to {
  opacity: 0;
}

@media (max-width: 734px) {
  .palette-layer {
    padding-top: 8vh;
  }
  .row__hint {
    display: none;
  }
}
</style>
