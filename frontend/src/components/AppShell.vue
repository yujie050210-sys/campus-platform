<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  ChevronRight,
  GraduationCap,
  Menu,
  Moon,
  Search,
  Settings,
  Sun,
  Timer,
  X,
} from "lucide-vue-next";
import { ApiError } from "../api/client";
import { useAuth } from "../stores/auth";
import { useFocus } from "../stores/focus";
import { useNotifications } from "../stores/notifications";
import { usePreferences } from "../stores/preferences";
import { useTheme } from "../stores/theme";
import { useSync } from "../stores/sync";
import { getAuthSessionGen } from "../offline/network";
import FocusBar from "./FocusBar.vue";
import CommandPalette from "./CommandPalette.vue";
import NotificationBell from "./NotificationBell.vue";
import NotificationDrawer from "./NotificationDrawer.vue";
import SyncConflictDrawer from "./SyncConflictDrawer.vue";
import WorkspaceSubnav from "./WorkspaceSubnav.vue";
import { useCampusPreferences } from "../campus/preferences";
import { vLens } from "../campus/lens";
const look = useCampusPreferences()
watch(()=>[look.glass,look.contrast],()=>{
  const html=document.documentElement
  html.dataset.contrast=look.contrast?'high':'normal'
  html.dataset.glass=look.glass?'on':'off'
  html.style.setProperty('--frost', String(look.glass/100))
},{ immediate:true })
import { isNavItemActive, PRIMARY_RAIL_ITEMS, type NavItem } from "./nav";

const auth = useAuth();
const focus = useFocus();
const notifications = useNotifications();
const preferences = usePreferences();
const theme = useTheme();
const sync = useSync();
sync.init();

const route = useRoute();
const router = useRouter();
const palette = ref<InstanceType<typeof CommandPalette> | null>(null);

const sidebarOpen = ref(false);
const isNarrow = ref(false);
const sidebarOpenBtnRef = ref<HTMLButtonElement | null>(null);
const sidebarCloseBtnRef = ref<HTMLButtonElement | null>(null);
const resettingDemo = ref(false);

const FLAT_ROUTES = new Set(["focus", "library-doc", "forbidden", "not-found"]);
const WIDE_ROUTES = new Set([
  "timetable",
  "schedule",
  "library-doc",
  "assistant",
  "assistant-detail",
  "library-govern",
  "library-quality",
]);
const pageTransition = computed(() => (FLAT_ROUTES.has(String(route.name)) ? "m-page-flat" : "m-page"));
const pageLeaving = ref(false);

const isImmersive = computed(() => Boolean(route.meta.immersive));
/** 今日页把二级导航放进页面头同行右端（Golf §3.1），壳层不再重复渲染。 */
const isTodayRoute = computed(() => route.name === "today");
const isWideRoute = computed(() => WIDE_ROUTES.has(String(route.name || "")));
const canRenderWorkspaceView = computed(
  () => Boolean(auth.user) || Boolean(route.meta.public) || Boolean(route.meta.systemOffline),
);

const weekLabel = computed(() => preferences.weekInfo.label);


const navByPath = Object.fromEntries(PRIMARY_RAIL_ITEMS.map((item) => [item.to, item])) as Record<string, NavItem>;

const sidebarGroups = computed<Array<{ title: string; items: NavItem[] }>>(() => [
  {
    title: "学习",
    items: [navByPath["/today"], navByPath["/timetable"], navByPath["/campus"], navByPath["/insights"]].filter(Boolean),
  },
  {
    title: "知识与问答",
    items: [navByPath["/library"], navByPath["/assistant"]].filter(Boolean),
  },
]);

const breadcrumb = computed<{ parent: string; current: string }>(() => {
  const name = String(route.name || "");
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
    assistant: { parent: "知识与问答", current: "助手" },
    "assistant-detail": { parent: "知识与问答", current: "助手会话" },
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

function isRailActive(item: NavItem): boolean {
  return isNavItemActive(item, route.path);
}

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
    if (pathChanged) sidebarOpen.value = false;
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
  if (event.key === "Escape" && sidebarOpen.value) {
    closeSidebar(true);
  }
}

let narrowQuery: MediaQueryList | null = null;
function onNarrowChange(event: MediaQueryListEvent) {
  isNarrow.value = event.matches;
  if (!event.matches) sidebarOpen.value = false;
}

onBeforeUnmount(() => {
  notifications.stopPolling();
  stopHistoryListener?.();
  stopHistoryListener = null;
  window.removeEventListener("keydown", onGlobalKeydown);
  narrowQuery?.removeEventListener?.("change", onNarrowChange);
  narrowQuery = null;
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
  window.addEventListener("keydown", onGlobalKeydown);
  if (route.hash) {
    scrollMode = "anchor";
    applyScrollMode();
  }
  if (auth.user) {
    await focus.refresh();
    focus.startTicking();
  }
});
</script>

<template>
  <div class="shell" :class="{ 'with-campus': isTodayRoute, 'shell--immersive': isImmersive }">
    <!-- R10 边缘静态彩色 mesh（位于可见壳层之下，不覆盖中心内容阅读区，无自动循环动效） -->
    <div v-if="!isImmersive" class="shell-mesh" aria-hidden="true" />

    <!-- 窄屏侧栏遮罩 -->
    <div
      v-if="!isImmersive && sidebarOpen"
      class="sidebar-scrim"
      aria-hidden="true"
      @click="closeSidebar(true)"
    />

    <!-- 左侧分组侧栏（Magpie 桌面应用：208px，分组小字 11px + 条目 14px + 底部设置/同步状态） -->
    <nav
      v-if="!isImmersive"
      id="app-sidebar-nav"
      class="app-sidebar" v-lens
      :class="{ 'is-open': sidebarOpen }"
      aria-label="主导航"
      :aria-hidden="isNarrow && !sidebarOpen ? 'true' : undefined"
      :inert="isNarrow && !sidebarOpen ? true : undefined"
      data-testid="primary-icon-rail"
    >
      <div class="sidebar-brand">
        <RouterLink class="sidebar-brand__link" to="/today" aria-label="返回今日" @click="closeSidebar(false)">
          <span class="sidebar-brand__icon" aria-hidden="true">
            <GraduationCap :size="15" />
          </span>
          <span class="sidebar-brand__name">文理校园</span>
        </RouterLink>
        <button
          ref="sidebarCloseBtnRef"
          type="button"
          class="nav-icon-btn sidebar-close-btn"
          aria-label="收起导航菜单"
          @click="closeSidebar(true)"
        >
          <X :size="15" />
        </button>
      </div>

      <div class="sidebar-scroll">
        <div v-for="group in sidebarGroups" :key="group.title" class="sidebar-group">
          <p class="sidebar-group__title">{{ group.title }}</p>
          <RouterLink
            v-for="item in group.items"
            :key="item.to"
            :to="item.to"
            class="sidebar-item"
            :class="{ 'is-active': isRailActive(item) }"
            :aria-current="isRailActive(item) ? 'page' : undefined"
            :data-testid="`rail-nav-${item.to.slice(1)}`"
            @click="sidebarOpen = false"
          >
            <component :is="item.icon" :size="16" class="sidebar-item__ico" />
            <span class="sidebar-item__label">{{ item.label }}</span>
            <ChevronRight :size="13" class="sidebar-item__chev" aria-hidden="true" />
          </RouterLink>
        </div>

        <div class="sidebar-group">
          <p class="sidebar-group__title">工具</p>
          <RouterLink
            to="/focus"
            class="sidebar-item"
            :class="{ 'is-active': route.path.startsWith('/focus') }"
            @click="sidebarOpen = false"
          >
            <Timer :size="16" class="sidebar-item__ico" />
            <span class="sidebar-item__label">专注模式</span>
            <ChevronRight :size="13" class="sidebar-item__chev" aria-hidden="true" />
          </RouterLink>
        </div>
      </div>

      <div class="sidebar-footer">
        <RouterLink
          class="sidebar-item"
          :class="{ 'is-active': route.path.startsWith('/settings') }"
          :aria-current="route.path.startsWith('/settings') ? 'page' : undefined"
          to="/settings"
          data-testid="rail-nav-settings"
          @click="sidebarOpen = false"
        >
          <Settings :size="16" class="sidebar-item__ico" />
          <span class="sidebar-item__label">设置</span>
        </RouterLink>

        <button
          v-if="auth.user"
          type="button"
          class="sidebar-status"
          aria-label="打开同步状态"
          :title="sync.statusLabel"
          @click="sync.openDrawer()"
        >
          <span class="sync-dot" :class="`sync-dot--${sync.status}`" />
          <span class="sidebar-status__text">{{ sync.statusLabel }}</span>
          <span v-if="sync.unreadConflictCount > 0" class="conflict-badge">
            {{ sync.unreadConflictCount }}
          </span>
        </button>

        <span v-if="auth.isDemo" class="sidebar-demo-note" data-testid="rail-demo-badge">
          示例工作区 · 物理隔离
        </span>
      </div>
    </nav>

    <!-- 右侧主舞台：64px 玻璃顶栏 + 40px 子导航 + 1120px 内容列（宽页满宽） -->
    <div class="app-stage" :class="{ 'app-stage--wide': isWideRoute }">
      <header v-if="!isImmersive" class="app-topbar">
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
              <Menu :size="15" />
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
              <kbd class="topbar-search-pill__kbd">Ctrl K</kbd>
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
              <Sun v-if="theme.resolved.value === 'dark'" :size="15" />
              <Moon v-else :size="15" />
            </button>


            </div>
          </div>
        </div>
      </header>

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
