<script setup lang="ts">
/**
 * M4-A 全局无边框自绘标题栏（§6 / P2-12）。
 *
 * 硬性安全约束：
 * - 模板严禁出现 `data-tauri-drag-region`（避免 Tauri 2 内置 drag.js 双击触发未授权的 internal_toggle_maximize）；
 * - 拖拽由显式 `@mousedown`（左键单击 `e.detail === 1` 且排除交互子元素）调用 `startWindowDrag()`；
 * - 双击由显式 `@dblclick` 调用 `toggleMaximizeWindow()`；
 * - 仅使用 5 项已授权前端窗口控制（start-dragging / minimize / toggle-maximize / close / is-maximized）；
 * - 监听 `desktop://external-link-blocked` 提供脱敏外链拦截提示与一键复制；
 * - Web 浏览器环境下完全不渲染。
 */
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { Copy, GraduationCap, Minus, Square, X } from "lucide-vue-next";
import {
  closeWindow,
  isTauriRuntime,
  isWindowMaximized,
  listenExternalLinkBlocked,
  listenWindowResize,
  minimizeWindow,
  startWindowDrag,
  toggleMaximizeWindow,
} from "../api/desktop";
import { useAuth } from "../stores/auth";

const auth = useAuth();
const isDesktop = computed(() => isTauriRuntime());
const maximized = ref(false);
const blockedUrl = ref("");
const copied = ref(false);

let unlistenResize: (() => void) | null = null;
let unlistenBlocked: (() => void) | null = null;
let blockedTimer: ReturnType<typeof setTimeout> | null = null;

function isInteractiveTarget(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  return Boolean(
    target.closest("button, a, input, select, textarea, [role='button'], [data-no-drag]"),
  );
}

async function syncMaximizedState() {
  if (!isDesktop.value) return;
  maximized.value = await isWindowMaximized();
}

function onDragMouseDown(event: MouseEvent) {
  if (!isDesktop.value) return;
  if (event.button !== 0 || event.detail !== 1) return;
  if (isInteractiveTarget(event.target)) return;
  void startWindowDrag().catch(() => {});
}

async function onToggleMaximize() {
  if (!isDesktop.value) return;
  try {
    await toggleMaximizeWindow();
    await syncMaximizedState();
  } catch {
    /* ignore */
  }
}

function onDragDoubleClick(event: MouseEvent) {
  if (!isDesktop.value) return;
  if (isInteractiveTarget(event.target)) return;
  void onToggleMaximize();
}

function onMinimize() {
  if (!isDesktop.value) return;
  void minimizeWindow().catch(() => {});
}

function onClose() {
  if (!isDesktop.value) return;
  void closeWindow().catch(() => {});
}

async function copyBlockedUrl() {
  if (!blockedUrl.value) return;
  try {
    await navigator.clipboard.writeText(blockedUrl.value);
    copied.value = true;
    setTimeout(() => {
      copied.value = false;
    }, 1800);
  } catch {
    /* ignore clipboard restriction */
  }
}

function dismissBlockedNotice() {
  if (blockedTimer) {
    clearTimeout(blockedTimer);
    blockedTimer = null;
  }
  blockedUrl.value = "";
  copied.value = false;
}

onMounted(async () => {
  if (!isDesktop.value) return;
  await syncMaximizedState();
  unlistenResize = await listenWindowResize(() => {
    void syncMaximizedState();
  });
  unlistenBlocked = await listenExternalLinkBlocked(({ url }) => {
    blockedUrl.value = url;
    copied.value = false;
    if (blockedTimer) clearTimeout(blockedTimer);
    blockedTimer = setTimeout(() => {
      blockedUrl.value = "";
      blockedTimer = null;
    }, 10_000);
  });
});

onBeforeUnmount(() => {
  if (blockedTimer) {
    clearTimeout(blockedTimer);
    blockedTimer = null;
  }
  unlistenResize?.();
  unlistenBlocked?.();
  unlistenResize = null;
  unlistenBlocked = null;
});
</script>

<template>
  <header
    v-if="isDesktop"
    class="desktop-titlebar"
    role="banner"
    data-testid="desktop-titlebar"
    @mousedown="onDragMouseDown"
    @dblclick="onDragDoubleClick"
  >
    <div class="desktop-titlebar__brand">
      <span class="desktop-titlebar__icon" aria-hidden="true">
        <GraduationCap :size="14" />
      </span>
      <span class="desktop-titlebar__title">{{ auth.appName || "校园知识服务平台" }}</span>
      <span
        v-if="auth.desktopRuntimeConfig?.acceptance_build"
        class="desktop-titlebar__badge"
        data-testid="desktop-acceptance-badge"
      >
        本地验收构建
      </span>
      <span
        v-else-if="auth.desktopApiStatus === 'unconfigured' || auth.desktopApiStatus === 'origin_mismatch'"
        class="desktop-titlebar__badge desktop-titlebar__badge--warn"
        data-testid="desktop-unconfigured-badge"
      >
        {{ auth.desktopApiStatus === "origin_mismatch" ? "地址不一致" : "离线/未配置" }}
      </span>
    </div>

    <div
      v-if="blockedUrl"
      class="desktop-titlebar__blocked"
      role="status"
      data-no-drag
      data-testid="external-link-blocked-bar"
    >
      <span class="desktop-titlebar__blocked-text">外链已拦截：{{ blockedUrl }}</span>
      <button
        type="button"
        class="desktop-titlebar__blocked-btn"
        data-testid="copy-blocked-link-btn"
        @click="copyBlockedUrl"
      >
        <Copy :size="11" /> {{ copied ? "已复制" : "复制链接" }}
      </button>
      <button
        type="button"
        class="desktop-titlebar__blocked-btn"
        aria-label="关闭提示"
        @click="dismissBlockedNotice"
      >
        ×
      </button>
    </div>

    <div class="desktop-titlebar__controls" data-no-drag>
      <button
        type="button"
        class="desktop-titlebar__ctrl"
        aria-label="最小化窗口"
        data-testid="titlebar-minimize"
        @click="onMinimize"
      >
        <Minus :size="13" />
      </button>
      <button
        type="button"
        class="desktop-titlebar__ctrl"
        :aria-label="maximized ? '还原窗口' : '最大化窗口'"
        data-testid="titlebar-maximize"
        @click="onToggleMaximize"
      >
        <Square :size="11" />
      </button>
      <button
        type="button"
        class="desktop-titlebar__ctrl desktop-titlebar__ctrl--close"
        aria-label="最小化到托盘"
        data-testid="titlebar-close"
        @click="onClose"
      >
        <X :size="13" />
      </button>
    </div>
  </header>
</template>

<style scoped>
.desktop-titlebar {
  position: relative;
  z-index: 1200;
  height: var(--desktop-titlebar-h, 36px);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 0 4px 0 12px;
  user-select: none;
  background: rgba(244, 248, 253, 0.88);
  border-bottom: 1px solid rgba(47, 114, 200, 0.12);
  color: var(--v4-ink, #102438);
  font-size: 12px;
}

:root[data-theme="dark"] .desktop-titlebar {
  background: rgba(12, 22, 34, 0.92);
  border-bottom-color: rgba(255, 255, 255, 0.08);
  color: #e6eef7;
}

.desktop-titlebar__brand {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  pointer-events: none;
}

.desktop-titlebar__icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--v4-accent, #2f72c8);
}

.desktop-titlebar__title {
  font-weight: 600;
  letter-spacing: 0.01em;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.desktop-titlebar__badge {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 99px;
  background: rgba(47, 114, 200, 0.14);
  color: var(--v4-accent, #2f72c8);
  white-space: nowrap;
}

.desktop-titlebar__badge--warn {
  background: rgba(217, 119, 6, 0.16);
  color: #b45309;
}

:root[data-theme="dark"] .desktop-titlebar__badge--warn {
  color: #fbbf24;
}

.desktop-titlebar__blocked {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 48%;
  padding: 2px 8px;
  border-radius: 6px;
  background: rgba(245, 158, 11, 0.14);
  color: #92400e;
  font-size: 11px;
}

:root[data-theme="dark"] .desktop-titlebar__blocked {
  color: #fde68a;
}

.desktop-titlebar__blocked-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.desktop-titlebar__blocked-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  border: 0;
  background: rgba(255, 255, 255, 0.65);
  color: inherit;
  border-radius: 4px;
  padding: 1px 6px;
  font-size: 10.5px;
  cursor: pointer;
  white-space: nowrap;
}

:root[data-theme="dark"] .desktop-titlebar__blocked-btn {
  background: rgba(255, 255, 255, 0.12);
}

.desktop-titlebar__controls {
  display: inline-flex;
  align-items: center;
  height: 100%;
  flex-shrink: 0;
}

.desktop-titlebar__ctrl {
  width: 40px;
  height: 100%;
  border: 0;
  background: transparent;
  color: inherit;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: background-color 0.12s ease, color 0.12s ease;
}

.desktop-titlebar__ctrl:hover {
  background: rgba(15, 23, 42, 0.08);
}

:root[data-theme="dark"] .desktop-titlebar__ctrl:hover {
  background: rgba(255, 255, 255, 0.1);
}

.desktop-titlebar__ctrl--close:hover {
  background: #dc2626;
  color: #fff;
}
</style>
