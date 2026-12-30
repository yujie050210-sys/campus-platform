<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, provide, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  Check,
  ChevronDown,
  Folder,
  History,
  Menu,
  Moon,
  PanelRight,
  Pin,
  Search,
  SquarePen,
  Sun,
  X,
} from "lucide-vue-next";
import { ApiError } from "../api/client";
import { isTauriRuntime } from "../api/desktop";
import { useAuth } from "../stores/auth";
import { useFocus } from "../stores/focus";
import { useNotifications } from "../stores/notifications";
import { usePreferences } from "../stores/preferences";
import { useProjects } from "../stores/projects";
import { useTheme } from "../stores/theme";
import { useSync } from "../stores/sync";
import { getAuthSessionGen } from "../offline/network";
import { useMotionPreference } from "../composables/useMotionPreference";
import FocusBar from "./FocusBar.vue";
import SourceDrawer from "./SourceDrawer.vue";
import { firstQueryValue, normalizeCitationId } from "../api/citations";
import { FOLIO_PANEL_KEY, type PanelTab } from "./panel";
import CommandPalette from "./CommandPalette.vue";
import NotificationBell from "./NotificationBell.vue";
import NotificationDrawer from "./NotificationDrawer.vue";
import SyncConflictDrawer from "./SyncConflictDrawer.vue";
import WorkspaceSubnav from "./WorkspaceSubnav.vue";
import { useCampusPreferences } from "../campus/preferences";
import { isNavItemActive, MORE_NAV_ITEMS, PRIMARY_RAIL_ITEMS, type NavItem } from "./nav";
import { formatOwnerLabel, KIND_LABELS } from "../api/projects";

const look = useCampusPreferences();
watch(
  () => [look.glass, look.contrast],
  () => {
    const html = document.documentElement;
    html.dataset.contrast = look.contrast ? "high" : "normal";
    html.dataset.glass = look.glass ? "on" : "off";
    html.style.setProperty("--frost", String(look.glass / 100));
  },
  { immediate: true },
);

const auth = useAuth();
const focus = useFocus();
const notifications = useNotifications();
const preferences = usePreferences();
const projects = useProjects();
const theme = useTheme();
const sync = useSync();
sync.init();

const route = useRoute();
const router = useRouter();
const palette = ref<InstanceType<typeof CommandPalette> | null>(null);
const { reduced } = useMotionPreference();

const sidebarOpen = ref(false);
const isNarrow = ref(false);
const isPanelDrawer = ref(false);
const sidebarOpenBtnRef = ref<HTMLButtonElement | null>(null);
const sidebarCloseBtnRef = ref<HTMLButtonElement | null>(null);
const panelToggleRef = ref<HTMLButtonElement | null>(null);
const resettingDemo = ref(false);
const isDesktop = isTauriRuntime();

const FLAT_ROUTES = new Set(["focus", "library-doc", "forbidden", "not-found"]);
const WIDE_ROUTES = new Set([
  "timetable",
  "schedule",
  "library-doc",
  "assistant",
  "assistant-detail",
  "project-home",
  "project-conversation",
  "library-govern",
  "library-quality",
]);
const pageTransition = computed(() => (FLAT_ROUTES.has(String(route.name)) ? "m-page-flat" : "m-page"));
const pageLeaving = ref(false);

const isImmersive = computed(() => Boolean(route.meta.immersive));
/** 今日页把二级导航放进页面头同行右端（Golf §3.1），壳层不再重复渲染。 */
const isTodayRoute = computed(() => route.name === "today");
const isWideRoute = computed(() => WIDE_ROUTES.has(String(route.name || "")));
const isConversationRoute = computed(
  () => route.path.startsWith("/p/") || route.path.startsWith("/assistant"),
);
const canRenderWorkspaceView = computed(
  () => Boolean(auth.user) || Boolean(route.meta.public) || Boolean(route.meta.systemOffline),
);

const weekLabel = computed(() => preferences.weekInfo.label);

/* ---------------- 项目与左栏会话 ---------------- */
const routeProjectId = computed(() => {
  const raw = route.params.projectId;
  const id = Number(Array.isArray(raw) ? raw[0] : raw);
  return Number.isInteger(id) && id > 0 ? id : null;
});
const routeConversationId = computed(() => {
  const raw = route.params.id;
  const id = Number(Array.isArray(raw) ? raw[0] : raw);
  return Number.isInteger(id) && id > 0 ? id : null;
});
const currentProjectId = computed(
  () => routeProjectId.value ?? projects.dataProjectId ?? projects.defaultProject?.id ?? null,
);
const currentProject = computed(() => projects.projectById(currentProjectId.value));
const homePath = computed(() =>
  currentProjectId.value !== null ? `/p/${currentProjectId.value}` : "/assistant",
);

const projectMenuOpen = ref(false);
const newProjectName = ref("");

async function refreshProjects(force = false) {
  if (!auth.user) return;
  await projects.loadProjects(force);
  const pid = routeProjectId.value ?? projects.defaultProject?.id ?? null;
  if (pid !== null && pid !== projects.dataProjectId) await projects.loadProjectData(pid);
}

async function switchProject(id: number) {
  projectMenuOpen.value = false;
  if (id === routeProjectId.value) return;
  await router.push(`/p/${id}`);
}

async function submitNewProject() {
  const name = newProjectName.value.trim();
  if (!name) return;
  const created = await projects.createProject(name);
  if (!created) return;
  newProjectName.value = "";
  projectMenuOpen.value = false;
  await router.push(`/p/${created.id}`);
}

function sessionPath(item: { id: number; projectId: number; context_mode?: string | null }): string {
  return item.context_mode === "per_turn"
    ? `/p/${item.projectId}/c/${item.id}`
    : `/assistant/${item.id}`;
}

function isSessionActive(item: { id: number; context_mode?: string | null }): boolean {
  if (routeConversationId.value !== item.id) return false;
  return item.context_mode === "per_turn" ? route.name === "project-conversation" : true;
}

function startNewChat() {
  sidebarOpen.value = false;
  void router.push(homePath.value).then(() => {
    void nextTick(() => {
      document.querySelector<HTMLElement>("textarea.composer-input")?.focus({ preventScroll: true });
    });
  });
}

/* ---------------- 唯一移动玻璃胶囊 ---------------- */
const railItems = computed<NavItem[]>(() =>
  PRIMARY_RAIL_ITEMS.map((item) =>
    item.to === "/assistant"
      ? { ...item, to: homePath.value, testId: "rail-nav-home" }
      : item,
  ),
);
const activeIndex = computed(() =>
  railItems.value.findIndex((item) => isNavItemActive(item, route.path)),
);
const railRef = ref<HTMLElement | null>(null);
const paneRef = ref<HTMLElement | null>(null);
const pressed = ref(false);
const moving = new WeakMap<Element, Animation>();
let railResize: ResizeObserver | null = null;

function isRailActive(item: NavItem): boolean {
  return isNavItemActive(item, route.path);
}

/**
 * 胶囊持续跟随选中项：先采样当前视觉位置（连点时即半途位置），再改目标并从当前位置转向。
 * 减弱动效时只改目标，不播放位移动画。
 */
function shift(animate: boolean) {
  const rail = railRef.value;
  const pane = paneRef.value;
  if (!rail || !pane || !rail.clientWidth) return;
  const target = rail.querySelectorAll<HTMLElement>(".fo-navitem")[activeIndex.value];
  if (!target) {
    pane.dataset.index = "-1";
    return;
  }
  pane.dataset.index = String(activeIndex.value);
  const box = rail.getBoundingClientRect();
  const before = pane.getBoundingClientRect();
  const x = target.offsetLeft;
  const y = target.offsetTop;
  const ox = before.left - box.left + (before.width - target.offsetWidth) / 2;
  const oy = before.top - box.top + (before.height - target.offsetHeight) / 2;
  pane.style.setProperty("--x", `${x}px`);
  pane.style.setProperty("--y", `${y}px`);
  moving.get(pane)?.cancel();
  if (!animate || reduced.value || typeof pane.animate !== "function") return;
  const d = Math.hypot(y - oy, x - ox);
  const ease = d < 1 ? 0 : Math.min(1, d / 100);
  const across = Math.abs(x - ox) > Math.abs(y - oy);
  const sx = across ? 1 + 0.15 * ease : 0.98 - 0.01 * ease;
  const sy = across ? 0.95 : 1 + 0.23 * ease;
  const frame = (t: number, fx: number, fy: number, offset: number) => ({
    transform: `translate3d(${ox + (x - ox) * t}px,${oy + (y - oy) * t}px,0) scale(${fx},${fy})`,
    offset,
  });
  moving.set(
    pane,
    pane.animate(
      [
        frame(0, 1, 1, 0),
        frame(0.13, 0.987, 0.93, 0.11),
        frame(0.54, sx, sy, 0.35),
        frame(1.018, 1.012, 0.956, 0.69),
        frame(0.997, 0.999, 1.013, 0.87),
        frame(1, 1, 1, 1),
      ],
      {
        duration: d < 1 ? 245 : 355 + Math.min(90, d * 0.32),
        easing: "cubic-bezier(.19,.47,.24,1)",
      },
    ),
  );
}

/** 高光随指针轻移（减弱动效时不动）。 */
function shine(event: PointerEvent) {
  if (reduced.value) return;
  const pane = paneRef.value;
  if (!pane) return;
  const rect = pane.getBoundingClientRect();
  if (rect.width > 0) {
    const pct = ((event.clientX - rect.x) / rect.width) * 100;
    pane.style.setProperty("--shine", `${Math.max(5, Math.min(95, pct))}%`);
  }
}

function resetShine() {
  paneRef.value?.style.setProperty("--shine", "27%");
}

function onRailKeydown(event: KeyboardEvent) {
  const step = event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
  if (!step) return;
  const rail = railRef.value;
  if (!rail) return;
  const nodes = Array.from(rail.querySelectorAll<HTMLElement>(".fo-navitem"));
  if (!nodes.length) return;
  event.preventDefault();
  const next = (nodes.indexOf(document.activeElement as HTMLElement) + step + nodes.length) % nodes.length;
  nodes[next].focus({ preventScroll: true });
  const item = railItems.value[next];
  if (item && item.to !== route.path) void router.push(item.to);
}

watch(activeIndex, () => {
  void nextTick(() => shift(true));
});

/* ---------------- 右侧按需面板 ---------------- */
const PANEL_TABS: { id: PanelTab; label: string }[] = [
  { id: "materials", label: "资料" },
  { id: "sources", label: "来源" },
  { id: "artifacts", label: "成果" },
  { id: "diff", label: "修改对比" },
  { id: "draft", label: "计划草稿" },
];
const PANEL_PLACEHOLDERS: Record<"artifacts" | "diff" | "draft" | "sources", string> = {
  sources: "在回答里点引用编号即可在这里查看来源原文。",
  artifacts: "成果与版本将在后续阶段接入。",
  diff: "修改对比将在后续阶段接入。",
  draft: "计划草稿将在后续阶段接入。",
};
const panelOpen = ref(false);
const panelTab = ref<PanelTab>("materials");
const panelProjectId = computed(() => routeProjectId.value ?? projects.dataProjectId);
const panelItems = computed(() => projects.itemsFor(panelProjectId.value, routeConversationId.value));
/**
 * 引用深链（?citation=）存在时，面板强制打开在「来源」页签。
 * 编号保持字符串：文档引用是正整数，会话引用是 `s-{turn_id}-{citation_no}`，不得统一 Number()。
 */
const panelCitation = computed(() => normalizeCitationId(firstQueryValue(route.query.citation)) || null);
const panelFinalItems = computed(() =>
  panelProjectId.value === null ? [] : projects.finalItems(panelProjectId.value, routeConversationId.value),
);
const panelVisible = computed(
  () => (panelOpen.value || panelCitation.value !== null) && isConversationRoute.value && !isImmersive.value,
);
const activePanelTab = computed<PanelTab>(() => (panelCitation.value !== null ? "sources" : panelTab.value));
const panelPlaceholder = computed(() => {
  const tab = activePanelTab.value;
  return tab === "materials" ? "" : PANEL_PLACEHOLDERS[tab];
});

function clearCitation() {
  const query = { ...route.query };
  delete query.citation;
  void router.replace({ query });
}

function closePanel(restoreFocus = false) {
  const wasVisible = panelVisible.value;
  panelOpen.value = false;
  if (panelCitation.value !== null) clearCitation();
  if (wasVisible && restoreFocus) {
    void nextTick(() => panelToggleRef.value?.focus({ preventScroll: true }));
  }
}

function togglePanel() {
  if (panelVisible.value) closePanel(true);
  else panelOpen.value = true;
}

provide(FOLIO_PANEL_KEY, {
  open(tab: PanelTab) {
    panelTab.value = tab;
    panelOpen.value = true;
  },
});

watch(
  () => isConversationRoute.value,
  (inConversation) => {
    if (!inConversation) panelOpen.value = false;
  },
);

const breadcrumb = computed<{ parent: string; current: string }>(() => {
  const name = String(route.name || "");
  if (name === "project-home" || name === "project-conversation") {
    const conv = projects.sessions.find((c) => c.id === routeConversationId.value);
    return {
      parent: currentProject.value?.name || "项目",
      current: name === "project-conversation" ? conv?.title || "会话" : "新会话",
    };
  }
  const map: Record<string, { parent: string; current: string }> = {
    today: { parent: "学习", current: "今日" },
    onboarding: { parent: "学习", current: "首启引导" },
    plans: { parent: "学习", current: "学习计划" },
    "plan-detail": { parent: "学习 / 计划", current: "计划详情" },
    focus: { parent: "学习", current: "专注模式" },
    timetable: { parent: "学习", current: "课表" },
    schedule: { parent: "学习", current: "本周安排" },
    graduation: { parent: "学习", current: "毕业自查" },
    insights: { parent: "学习", current: "记录" },
    library: { parent: "知识库", current: "资料" },
    "library-doc": { parent: "知识库", current: "文档阅读" },
    "library-govern": { parent: "知识库", current: "治理" },
    "library-quality": { parent: "知识库", current: "质量" },
    "library-eval-report": { parent: "知识库 / 质量", current: "评测报告" },
    assistant: { parent: "项目", current: "新会话" },
    "assistant-detail": { parent: "项目", current: "会话" },
    "settings-root": { parent: "系统", current: "设置" },
    settings: { parent: "系统", current: "设置" },
    privacy: { parent: "系统", current: "隐私与数据" },
    design: { parent: "系统", current: "设计系统" },
    "admin-overview": { parent: "知识库", current: "质量概览" },
    "admin-knowledge-gaps": { parent: "知识库 / 质量", current: "知识缺口" },
    "admin-academic-rules": { parent: "知识库 / 治理", current: "学业规则" },
    "admin-documents": { parent: "知识库 / 治理", current: "文档与版本" },
    "admin-document-new": { parent: "知识库 / 治理", current: "上传文档" },
    "admin-document-detail": { parent: "知识库 / 治理", current: "文档详情" },
    "admin-version-new": { parent: "知识库 / 治理", current: "上传新版本" },
    "admin-version-review": { parent: "知识库 / 治理", current: "版本审核" },
    "admin-tasks": { parent: "知识库 / 治理", current: "构建任务" },
    "admin-messages": { parent: "知识库 / 治理", current: "问答记录" },
    "admin-message-detail": { parent: "知识库 / 治理", current: "问答详情" },
    "admin-feedback": { parent: "知识库 / 质量", current: "用户反馈" },
  };
  return map[name] || { parent: "工作台", current: String(route.meta.title || "校园知识平台") };
});

/* ---------- 窗口滚动位置按历史条目保存与恢复 ---------- */
type ScrollMode = "top" | "restore" | "anchor" | "keep";
const MAX_SAVED_ENTRIES = 60;
const scrollOffsets = new Map<string, number>();
let shownPath = route.path;
let entryKey = "";
let popEntryKey: string | null = null;
let scrollMode: ScrollMode = "keep";
let enterHandled = false;
let stopHistoryListener: (() => void) | null = null;

function historyKey(fullPath: string): string {
  const state = window.history.state as { position?: number } | null;
  return `${typeof state?.position === "number" ? state.position : -1}${fullPath}`;
}

function saveScrollOffset() {
  if (!entryKey) return;
  scrollOffsets.delete(entryKey);
  scrollOffsets.set(entryKey, window.scrollY || 0);
  if (scrollOffsets.size > MAX_SAVED_ENTRIES) {
    const oldest = scrollOffsets.keys().next().value;
    if (oldest !== undefined) scrollOffsets.delete(oldest);
  }
}

function applyScrollMode() {
  if (typeof window === "undefined") return;
  if (scrollMode === "top") {
    window.scrollTo?.(0, 0);
  } else if (scrollMode === "anchor") {
    const anchor = route.hash.slice(1);
    if (anchor) {
      let id = anchor;
      try {
        id = decodeURIComponent(id);
      } catch {
        /* 保留原值 */
      }
      const target = document.getElementById(id);
      if (target) {
        target.scrollIntoView?.({ block: "start" });
        return;
      }
    }
    window.scrollTo?.(0, 0);
  } else if (scrollMode === "restore") {
    const saved = scrollOffsets.get(entryKey);
    window.scrollTo?.(0, saved && saved > 0 ? saved : 0);
  }
}

function onPageEnter() {
  enterHandled = true;
  applyScrollMode();
  if (document.querySelector(".el-overlay")) return;
  const main = document.querySelector<HTMLElement>("main.main");
  if (!main) return;
  const target = main.querySelector<HTMLElement>("h1[data-page-title]") ?? main;
  target.tabIndex = -1;
  target.focus({ preventScroll: true });
}

async function reconnectWorkspace() {
  await auth.bootstrap();
}

async function handleResetDemo() {
  if (!auth.canDemoReset || resettingDemo.value) return;
  try {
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

  resettingDemo.value = true;
  try {
    const res = await auth.resetDemoWorkspace();
    ElMessage.success(
      res.replayed
        ? `示例库重置已完成（幂等回放 · 代次 v${res.generation}）`
        : `示例库已重置（代次 v${res.generation}）`,
    );
    void refreshProjects(true);
  } catch (err) {
    if (err instanceof ApiError && err.code === "WORKSPACE_BUSY") {
      ElMessage.warning("示例库当前有写入或构建任务进行中，请稍后再次点击「重置示例」（将沿用同幂等键重试）");
    } else {
      ElMessage.error(err instanceof Error ? err.message : "重置示例失败，请稍后重试");
    }
  } finally {
    resettingDemo.value = false;
  }
}

watch(
  () => route.fullPath,
  () => {
    const pathChanged = route.path !== shownPath;
    shownPath = route.path;
    if (pathChanged) {
      sidebarOpen.value = false;
      projectMenuOpen.value = false;
    }
    saveScrollOffset();
    const landed = historyKey(route.fullPath);
    scrollMode =
      popEntryKey !== null && popEntryKey === landed
        ? "restore"
        : route.hash
          ? "anchor"
          : pathChanged
            ? "top"
            : "keep";
    popEntryKey = null;
    entryKey = landed;
    enterHandled = false;
    void nextTick(() => {
      if (!enterHandled && !pageLeaving.value) applyScrollMode();
    });
  },
);

watch(
  () => [auth.ready, auth.user?.id, auth.sessionGen, getAuthSessionGen()] as const,
  ([_ready, uid]) => {
    if (uid != null) {
      notifications.startPolling({
        userId: uid,
        role: "student",
        authGen: getAuthSessionGen(),
      });
    } else {
      notifications.stopPolling();
    }
  },
  { immediate: true },
);

watch(
  () => [auth.user?.id, auth.workspaceId, auth.generation] as const,
  () => {
    projects.resetLocal();
    void refreshProjects(true);
  },
);

watch(routeProjectId, (pid) => {
  if (pid !== null && pid !== projects.dataProjectId) void projects.loadProjectData(pid);
});

function openSidebar() {
  sidebarOpen.value = true;
  void nextTick(() => sidebarCloseBtnRef.value?.focus({ preventScroll: true }));
}

function closeSidebar(restoreFocus = false) {
  if (!sidebarOpen.value) return;
  sidebarOpen.value = false;
  if (restoreFocus) {
    void nextTick(() => sidebarOpenBtnRef.value?.focus({ preventScroll: true }));
  }
}

function onGlobalKeydown(event: KeyboardEvent) {
  if (event.key === "Escape") {
    if (sidebarOpen.value) closeSidebar(true);
    else if (panelOpen.value && isPanelDrawer.value) closePanel(true);
    else if (projectMenuOpen.value) projectMenuOpen.value = false;
    return;
  }
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "n") {
    // 浏览器标签页里 Ctrl/⌘+N 无法拦截；桌面端可用
    event.preventDefault();
    startNewChat();
  }
}

let narrowQuery: MediaQueryList | null = null;
let panelQuery: MediaQueryList | null = null;
function onNarrowChange(event: MediaQueryListEvent) {
  isNarrow.value = event.matches;
  if (!event.matches) sidebarOpen.value = false;
}
function onPanelChange(event: MediaQueryListEvent) {
  isPanelDrawer.value = event.matches;
}

onBeforeUnmount(() => {
  notifications.stopPolling();
  stopHistoryListener?.();
  stopHistoryListener = null;
  window.removeEventListener("keydown", onGlobalKeydown);
  narrowQuery?.removeEventListener?.("change", onNarrowChange);
  panelQuery?.removeEventListener?.("change", onPanelChange);
  narrowQuery = null;
  panelQuery = null;
  railResize?.disconnect();
  railResize = null;
});

onMounted(async () => {
  shownPath = route.path;
  entryKey = historyKey(route.fullPath);
  stopHistoryListener = router.options.history.listen((to) => {
    saveScrollOffset();
    popEntryKey = historyKey(to);
  });
  narrowQuery = window.matchMedia?.("(max-width: 860px)") ?? null;
  isNarrow.value = Boolean(narrowQuery?.matches);
  narrowQuery?.addEventListener?.("change", onNarrowChange);
  panelQuery = window.matchMedia?.("(max-width: 1100px)") ?? null;
  isPanelDrawer.value = Boolean(panelQuery?.matches);
  panelQuery?.addEventListener?.("change", onPanelChange);
  window.addEventListener("keydown", onGlobalKeydown);
  if (route.hash) {
    scrollMode = "anchor";
    applyScrollMode();
  }
  if (typeof ResizeObserver !== "undefined" && railRef.value) {
    railResize = new ResizeObserver(() => shift(false));
    railResize.observe(railRef.value);
  }
  void nextTick(() => shift(false));
  if (auth.user) {
    await focus.refresh();
    focus.startTicking();
    void refreshProjects();
  }
});
</script>

<template>
  <div class="shell fo" :class="{ 'shell--immersive': isImmersive }">
    <!-- 窄屏侧栏遮罩 -->
    <div
      v-if="!isImmersive && sidebarOpen"
      class="fo-scrim"
      aria-hidden="true"
      @click="closeSidebar(true)"
    />

    <!-- 左栏：新对话 / 搜索 / 唯一玻璃胶囊导航 / 置顶 / 项目 / 会话 / 历史分组 / 运行状态 -->
    <nav
      v-if="!isImmersive"
      id="app-sidebar-nav"
      class="fo-side"
      :class="{ 'is-open': sidebarOpen }"
      aria-label="主导航"
      :aria-hidden="isNarrow && !sidebarOpen ? 'true' : undefined"
      :inert="isNarrow && !sidebarOpen ? true : undefined"
      data-testid="primary-icon-rail"
    >
      <div class="fo-brand">
        <RouterLink class="fo-brand__link" to="/" aria-label="Folio 首页" @click="sidebarOpen = false">
          <b>Folio</b>
        </RouterLink>
        <button
          ref="sidebarCloseBtnRef"
          type="button"
          class="fo-icon-btn fo-side__close"
          aria-label="收起导航菜单"
          @click="closeSidebar(true)"
        >
          <X :size="16" />
        </button>
      </div>

      <div class="fo-scroll">
        <button type="button" class="fo-tool" data-testid="rail-new-chat" @click="startNewChat">
          <SquarePen :size="17" />新对话<small v-if="isDesktop">⌘ N</small>
        </button>
        <button
          type="button"
          class="fo-tool"
          data-testid="rail-search"
          @click="palette?.openPalette()"
        >
          <Search :size="17" />搜索<small>⌘ K</small>
        </button>
        <div class="fo-hair" />

        <nav
          ref="railRef"
          class="fo-rail"
          aria-label="切换工作区"
          @pointermove="shine"
          @pointerdown="shine"
          @pointerleave="resetShine"
          @pointerup="pressed = false"
          @pointercancel="pressed = false"
          @keydown="onRailKeydown"
        >
          <div
            ref="paneRef"
            class="fo-glasspane"
            :class="{ 'is-pressed': pressed }"
            :data-index="activeIndex"
            aria-hidden="true"
          >
            <div class="fo-glasspane__body" />
          </div>
          <RouterLink
            v-for="item in railItems"
            :key="item.testId || item.to"
            :to="item.to"
            class="fo-navitem"
            :class="{ 'is-active': isRailActive(item) }"
            :aria-current="isRailActive(item) ? 'page' : undefined"
            :data-testid="item.testId || `rail-nav-${item.to.slice(1)}`"
            @click="sidebarOpen = false"
            @pointerdown="pressed = true"
          >
            <component :is="item.icon" :size="17" />
            <span>{{ item.label }}</span>
          </RouterLink>
        </nav>

        <div class="fo-history" data-testid="rail-more">
          <div class="fo-caption">更多</div>
          <RouterLink
            v-for="item in MORE_NAV_ITEMS"
            :key="item.to"
            :to="item.to"
            class="fo-session__main fo-more"
            :class="{ 'is-active': isRailActive(item) }"
            :aria-current="isRailActive(item) ? 'page' : undefined"
            :data-testid="`rail-nav-${item.to.slice(1)}`"
            @click="sidebarOpen = false"
          >
            <component :is="item.icon" :size="15" />
            <span>{{ item.label }}</span>
          </RouterLink>
        </div>

        <div v-if="projects.pinnedSessions.length" class="fo-history" data-testid="rail-pinned">
          <div class="fo-caption">置顶<Pin :size="14" /></div>
          <div
            v-for="item in projects.pinnedSessions"
            :key="`pin-${item.id}`"
            class="fo-session"
            :class="{ 'is-active': isSessionActive(item) }"
          >
            <RouterLink class="fo-session__main" :to="sessionPath(item)" @click="sidebarOpen = false">
              <span>{{ item.title }}</span>
            </RouterLink>
            <button
              type="button"
              class="fo-session__pin"
              aria-pressed="true"
              :aria-label="`取消置顶 ${item.title}`"
              @click="projects.togglePin(item.id, item.projectId)"
            >
              <Pin :size="13" />
            </button>
          </div>
        </div>

        <div class="fo-history" data-testid="rail-projects">
          <div class="fo-caption">项目<Folder :size="14" /></div>
          <div class="fo-project-wrap">
            <button
              type="button"
              class="fo-project"
              :aria-expanded="projectMenuOpen"
              aria-haspopup="listbox"
              data-testid="project-switcher"
              @click="projectMenuOpen = !projectMenuOpen"
            >
              <Folder :size="17" />
              <span>{{ currentProject?.name || "默认项目" }}</span>
              <ChevronDown :size="14" />
            </button>
            <div v-if="projectMenuOpen" class="fo-project-menu">
              <div role="listbox" aria-label="切换项目">
                <button
                  v-for="project in projects.projects"
                  :key="project.id"
                  type="button"
                  role="option"
                  class="fo-project-option"
                  :aria-selected="project.id === currentProjectId"
                  :data-testid="`project-option-${project.id}`"
                  @click="switchProject(project.id)"
                >
                  <span>{{ project.name }}</span>
                  <Check v-if="project.id === currentProjectId" :size="14" />
                </button>
              </div>
              <form class="fo-project-new" @submit.prevent="submitNewProject">
                <input
                  v-model="newProjectName"
                  maxlength="160"
                  placeholder="新建项目名称"
                  aria-label="新建项目名称"
                  data-testid="project-new-input"
                />
                <button
                  type="submit"
                  :disabled="!newProjectName.trim() || projects.creating"
                  data-testid="project-new-submit"
                >
                  新建
                </button>
              </form>
              <p v-if="projects.error" class="fo-empty" role="alert">{{ projects.error }}</p>
            </div>
          </div>
        </div>

        <div class="fo-history" data-testid="rail-sessions">
          <div class="fo-caption">会话<History :size="14" /></div>
          <p v-if="!projects.projectSessions.length" class="fo-empty">这个项目还没有会话</p>
          <div
            v-for="item in projects.projectSessions"
            :key="`s-${item.id}`"
            class="fo-session"
            :class="{ 'is-active': isSessionActive(item) }"
          >
            <RouterLink class="fo-session__main" :to="sessionPath(item)" @click="sidebarOpen = false">
              <span>{{ item.title }}</span>
            </RouterLink>
            <button
              type="button"
              class="fo-session__pin"
              :aria-pressed="projects.isPinned(item.id)"
              :aria-label="`置顶 ${item.title}`"
              @click="projects.togglePin(item.id, item.projectId)"
            >
              <Pin :size="13" />
            </button>
          </div>
        </div>

        <div class="fo-history" data-testid="rail-history">
          <div class="fo-caption">历史分组<History :size="14" /></div>
          <p v-if="projects.dataError" class="fo-empty" role="status">{{ projects.dataError }}</p>
          <p v-else-if="!projects.legacySessions.length" class="fo-empty">暂无旧会话</p>
          <div
            v-for="item in projects.legacySessions"
            :key="`l-${item.id}`"
            class="fo-session"
            :class="{ 'is-active': isSessionActive(item) }"
          >
            <RouterLink class="fo-session__main" :to="sessionPath(item)" @click="sidebarOpen = false">
              <span>{{ item.title }}</span>
            </RouterLink>
            <button
              type="button"
              class="fo-session__pin"
              :aria-pressed="projects.isPinned(item.id)"
              :aria-label="`置顶 ${item.title}`"
              @click="projects.togglePin(item.id, item.projectId)"
            >
              <Pin :size="13" />
            </button>
          </div>
        </div>
      </div>

      <div class="fo-side__footer">
        <button
          v-if="auth.user"
          type="button"
          class="fo-status"
          aria-label="打开同步状态"
          :title="sync.statusLabel"
          data-testid="rail-run-status"
          @click="sync.openDrawer()"
        >
          <span class="sync-dot" :class="`sync-dot--${sync.status}`" />
          <span class="fo-status__text">运行状态 · {{ sync.statusLabel }}</span>
          <span v-if="sync.unreadConflictCount > 0" class="conflict-badge">
            {{ sync.unreadConflictCount }}
          </span>
        </button>
        <span v-if="auth.isDemo" class="fo-demo-note" data-testid="rail-demo-badge">
          示例工作区 · 物理隔离
        </span>
      </div>
    </nav>

    <!-- 右侧主舞台：56px 实底顶栏 + 内容 + 按需面板 -->
    <div class="app-stage" :class="{ 'app-stage--wide': isWideRoute }">
      <header v-if="!isImmersive" class="app-topbar fo-topbar">
        <div class="topbar-inner">
          <div class="topbar-left">
            <button
              ref="sidebarOpenBtnRef"
              type="button"
              class="nav-icon-btn sidebar-open-btn"
              aria-label="打开导航菜单"
              aria-controls="app-sidebar-nav"
              :aria-expanded="sidebarOpen"
              @click="openSidebar"
            >
              <Menu :size="16" />
            </button>

            <nav class="breadcrumb" aria-label="面包屑">
              <span class="breadcrumb__parent">{{ breadcrumb.parent }}</span>
              <span class="breadcrumb__sep" aria-hidden="true">/</span>
              <span class="breadcrumb__current">{{ breadcrumb.current }}</span>
            </nav>

            <span v-if="auth.isDemo" class="demo-chip" data-testid="topbar-demo-badge">示例库</span>
          </div>

          <div class="topbar-right">
            <button
              v-if="auth.canDemoReset"
              type="button"
              class="btn btn-quiet btn-sm nav-demo-reset"
              :disabled="resettingDemo"
              data-testid="demo-reset-btn"
              @click="handleResetDemo"
            >
              {{ resettingDemo ? "重置中…" : "重置示例" }}
            </button>

            <RouterLink v-if="auth.user && !isTodayRoute && preferences.prefs.term_start_monday && weekLabel" to="/settings/term" class="topbar-week">
              {{ weekLabel }}
            </RouterLink>

            <button
              class="topbar-search-pill"
              type="button"
              aria-label="打开命令面板"
              title="搜索页面、资料或速记 (Ctrl K)"
              @click="palette?.openPalette()"
            >
              <Search :size="14" />
              <span class="topbar-search-pill__text">搜索</span>
              <kbd class="topbar-search-pill__kbd">⌘ K</kbd>
            </button>

            <div class="topbar-icon-group">
              <NotificationBell />

              <button
                class="nav-icon-btn"
                type="button"
                :aria-label="theme.resolved.value === 'dark' ? '切换到浅色' : '切换到深色'"
                :title="theme.resolved.value === 'dark' ? '切换到浅色' : '切换到深色'"
                data-testid="theme-toggle-btn"
                @click="theme.toggleTheme()"
              >
                <Sun v-if="theme.resolved.value === 'dark'" :size="16" />
                <Moon v-else :size="16" />
              </button>

              <button
                v-if="isConversationRoute"
                ref="panelToggleRef"
                class="nav-icon-btn"
                type="button"
                aria-controls="folio-side-panel"
                :aria-expanded="panelVisible"
                :aria-label="panelVisible ? '收起侧栏面板' : '展开侧栏面板'"
                data-testid="panel-toggle-btn"
                @click="togglePanel"
              >
                <PanelRight :size="16" />
              </button>
            </div>
          </div>
        </div>
      </header>

      <div class="fo-body">
        <main class="main" :class="{ 'app-main': !isImmersive }">
          <div :class="{ 'app-main__inner': !isImmersive }">
            <div
              v-if="auth.sessionExpired || auth.staleWorkspace"
              class="session-expired-banner"
              role="alert"
              data-testid="workspace-session-banner"
            >
              <span>
                {{
                  auth.error ||
                  (auth.staleWorkspace
                    ? "工作区代次已更新，已暂停同步并保留待传数据，请刷新工作区。"
                    : "本机会话已失效，同步已暂停并保留待传数据，请从启动器重新打开。")
                }}
              </span>
              <button type="button" class="btn btn-secondary btn-sm" @click="reconnectWorkspace">
                重新检测连接
              </button>
            </div>

            <template v-if="canRenderWorkspaceView">
              <WorkspaceSubnav v-if="!isTodayRoute && !isImmersive" />
              <RouterView v-slot="{ Component }">
                <Transition
                  :name="pageTransition"
                  mode="out-in"
                  @before-leave="pageLeaving = true"
                  @after-leave="pageLeaving = false"
                  @enter="onPageEnter"
                >
                  <component :is="Component" />
                </Transition>
              </RouterView>
            </template>
            <div v-else class="session-empty-state" data-testid="workspace-session-empty">
              <p>{{ auth.error || "本机会话未建立或已失效，同步已暂停并保留待传数据，请从启动器重新打开。" }}</p>
              <button type="button" class="btn btn-secondary btn-sm" @click="reconnectWorkspace">
                重新检测连接
              </button>
            </div>
          </div>
        </main>

        <div
          v-if="panelVisible && isPanelDrawer"
          class="fo-panel-scrim"
          aria-hidden="true"
          @click="closePanel(true)"
        />
        <aside
          v-if="panelVisible"
          id="folio-side-panel"
          class="fo-panel"
          aria-label="按需面板"
          data-testid="folio-side-panel"
        >
          <div class="fo-panel__head">
            <div class="fo-panel__tabs" role="tablist" aria-label="面板内容">
              <button
                v-for="tab in PANEL_TABS"
                :key="tab.id"
                type="button"
                role="tab"
                class="fo-panel__tab"
                :aria-selected="activePanelTab === tab.id"
                :data-testid="`panel-tab-${tab.id}`"
                @click="panelTab = tab.id; panelCitation !== null && clearCitation()"
              >
                {{ tab.label }}
              </button>
            </div>
            <button type="button" class="fo-icon-btn" aria-label="关闭面板" @click="closePanel(true)">
              <X :size="16" />
            </button>
          </div>
          <div
            class="fo-panel__body"
            :class="{ 'has-source': activePanelTab === 'sources' && panelCitation !== null }"
            role="tabpanel"
          >
            <template v-if="activePanelTab === 'materials'">
              <p class="fo-panel__hint">
                本轮、会话固定与项目默认的资料分开列出；发送时只提交这里的最终清单。
              </p>
              <template v-if="panelProjectId === null">
                <p class="fo-panel__empty">打开一个项目后，这里显示它已选的资料。</p>
              </template>
              <template v-else-if="!panelItems.length">
                <p class="fo-panel__empty">还没有选资料。在输入框下方点「＋」添加。</p>
              </template>
              <div v-else class="fo-panel__group">
                <h3>已选 {{ panelItems.length }} 项</h3>
                <div v-for="item in panelItems" :key="`${item.kind}:${item.source_id}`" class="fo-panel__item">
                  <div class="fo-panel__item-main">
                    <b>{{ item.title }}</b>
                    <small>{{ KIND_LABELS[item.kind] }} · {{ formatOwnerLabel(item.owner) || "当前项目" }}</small>
                  </div>
                  <button
                    type="button"
                    class="fo-icon-btn"
                    :aria-label="`移除 ${item.title}`"
                    @click="projects.removeItem(panelProjectId, routeConversationId, `${item.kind}:${item.source_id}`)"
                  >
                    <X :size="14" />
                  </button>
                </div>
                <p class="fo-panel__hint">
                  {{ projects.onlySelected(panelProjectId, routeConversationId) ? "已开启「仅用所选资料」" : "未开启「仅用所选资料」" }}
                  · {{ panelItems.filter((i) => i.state === "turn").length }} 本轮 /
                  {{ panelItems.filter((i) => i.state === "session").length }} 会话固定 /
                  {{ panelItems.filter((i) => i.state === "project").length }} 项目默认
                  · 本轮将提交 {{ panelFinalItems.length }} 项
                </p>
              </div>
            </template>
            <template v-else-if="activePanelTab === 'sources'">
              <SourceDrawer
                v-if="panelCitation !== null"
                :citation-id="panelCitation"
                :project-id="routeProjectId"
                @close="clearCitation"
              />
              <p v-else class="fo-panel__placeholder">{{ panelPlaceholder }}</p>
            </template>
            <p v-else class="fo-panel__placeholder">{{ panelPlaceholder }}</p>
          </div>
        </aside>
      </div>

      <!-- P1-1：FocusBar 置于纵向 .app-stage 内部底部，保证全宽贴底不挤压主区 -->
      <FocusBar v-if="auth.user && focus.isActive && !isImmersive" />
    </div>

    <CommandPalette
      ref="palette"
      :can-demo-reset="auth.canDemoReset"
      :on-reset-demo="() => auth.resetDemoWorkspace()"
    />
    <NotificationDrawer />
    <SyncConflictDrawer v-if="auth.user" />
  </div>
</template>
