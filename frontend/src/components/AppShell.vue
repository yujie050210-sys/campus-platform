<script setup lang="ts">
/**
 * R8 壳层（Magpie 版式）：
 * 全宽页面 + 60px 实底 sticky 顶部导航（1080px 居中 .site-wrap）+ 单列主区 .site-main + 细线页脚。
 * 去掉旧三栏悬浮壳（左图标栏 + 常驻右栏 + topbar 大标题）；右栏内容已并入今日页。
 * 动效遵循 Golf R7：m-page 140ms 淡入，无 backdrop-filter，无循环/弹簧动画。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import { GraduationCap, Menu, Moon, Search, Sun, X } from "lucide-vue-next";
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
import ProfileDrawer from "./ProfileDrawer.vue";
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
const profileOpen = ref(false);
const mobileMenuOpen = ref(false);
const scrolled = ref(false);
const resettingDemo = ref(false);

const FLAT_ROUTES = new Set(["focus", "library-doc", "forbidden", "not-found"]);
const pageTransition = computed(() => (FLAT_ROUTES.has(String(route.name)) ? "m-page-flat" : "m-page"));
const pageLeaving = ref(false);

const isImmersive = computed(() => Boolean(route.meta.immersive));
const canRenderWorkspaceView = computed(
  () => Boolean(auth.user) || Boolean(route.meta.public) || Boolean(route.meta.systemOffline),
);

const weekLabel = computed(() => preferences.weekInfo.label);
const userInitial = computed(() => (auth.user?.display_name || "同").slice(0, 1));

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

function onWindowScroll() {
  scrolled.value = (window.scrollY || 0) > 4;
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
    if (pathChanged) mobileMenuOpen.value = false;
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

onBeforeUnmount(() => {
  window.removeEventListener("scroll", onWindowScroll);
  notifications.stopPolling();
  stopHistoryListener?.();
  stopHistoryListener = null;
});

onMounted(async () => {
  window.addEventListener("scroll", onWindowScroll, { passive: true });
  onWindowScroll();
  shownPath = route.path;
  entryKey = historyKey(route.fullPath);
  stopHistoryListener = router.options.history.listen((to) => {
    saveScrollOffset();
    popEntryKey = historyKey(to);
  });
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
  <div class="shell" :class="{ 'shell--immersive': isImmersive }">
    <!-- 顶部 60px sticky 导航（Magpie 版式，无 backdrop-filter） -->
    <nav
      v-if="!isImmersive"
      class="site-nav"
      :class="{ 'is-scrolled': scrolled, 'is-menu-open': mobileMenuOpen }"
      aria-label="主导航"
      data-testid="primary-icon-rail"
    >
      <div class="site-wrap site-nav__inner">
        <RouterLink class="brand" to="/today" aria-label="返回今日">
          <GraduationCap :size="24" class="brand__icon" />
          <span class="brand__name">校园知识服务平台</span>
        </RouterLink>

        <div id="site-nav-links" class="site-nav__links">
          <RouterLink
            v-for="item in PRIMARY_RAIL_ITEMS"
            :key="item.to"
            :to="item.to"
            class="site-nav__link"
            :class="{ 'is-active': isRailActive(item) }"
            :aria-current="isRailActive(item) ? 'page' : undefined"
            :data-testid="`rail-nav-${item.to.slice(1)}`"
            @click="mobileMenuOpen = false"
          >
            {{ item.label }}
          </RouterLink>
          <RouterLink
            class="site-nav__link"
            :class="{ 'is-active': route.path.startsWith('/settings') }"
            :aria-current="route.path.startsWith('/settings') ? 'page' : undefined"
            to="/settings"
            data-testid="rail-nav-settings"
            @click="mobileMenuOpen = false"
          >
            设置
          </RouterLink>
        </div>

        <div class="site-nav__tools">
          <span v-if="auth.isDemo" class="demo-chip" data-testid="topbar-demo-badge">示例库</span>
          <button
            v-if="auth.canDemoReset"
            type="button"
            class="btn btn-secondary btn-sm nav-demo-reset"
            :disabled="resettingDemo"
            data-testid="demo-reset-btn"
            @click="handleResetDemo"
          >
            {{ resettingDemo ? "重置中…" : "重置示例" }}
          </button>

          <button
            v-if="auth.user"
            type="button"
            class="nav-sync-btn"
            aria-label="打开同步状态"
            :title="sync.statusLabel"
            @click="sync.openDrawer()"
          >
            <span class="sync-dot" :class="`sync-dot--${sync.status}`" />
            <span class="nav-sync-btn__label">{{ sync.statusLabel }}</span>
            <span v-if="sync.unreadConflictCount > 0" class="conflict-badge">
              {{ sync.unreadConflictCount }}
            </span>
          </button>

          <button
            class="nav-icon-btn"
            type="button"
            aria-label="打开命令面板"
            title="搜索页面、资料或速记 (⌘K)"
            @click="palette?.openPalette()"
          >
            <Search :size="15" />
          </button>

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

          <button
            v-if="auth.user"
            class="nav-icon-btn"
            type="button"
            aria-label="打开本地画像编辑"
            :title="auth.user.display_name || '本地画像'"
            data-testid="rail-profile-trigger"
            @click="profileOpen = true"
          >
            <span class="mini-av">{{ userInitial }}</span>
          </button>

          <button
            class="nav-icon-btn nav-menu-btn"
            type="button"
            aria-label="导航菜单"
            :aria-expanded="mobileMenuOpen"
            aria-controls="site-nav-links"
            @click="mobileMenuOpen = !mobileMenuOpen"
          >
            <X v-if="mobileMenuOpen" :size="15" />
            <Menu v-else :size="15" />
          </button>
        </div>
      </div>
    </nav>

    <!-- 主内容（单列 1080px 居中） -->
    <main class="main" :class="{ 'site-main': !isImmersive }">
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
        <WorkspaceSubnav />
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
    </main>

    <!-- Magpie 细线页脚 -->
    <footer v-if="!isImmersive" class="site-footer">
      <div class="site-wrap site-footer__inner">
        <div class="site-footer__links">
          <RouterLink to="/today">今日</RouterLink>
          <RouterLink to="/library">知识库</RouterLink>
          <RouterLink to="/assistant">助手</RouterLink>
          <RouterLink to="/timetable">课表</RouterLink>
          <RouterLink to="/insights">记录</RouterLink>
          <RouterLink to="/focus">专注模式</RouterLink>
          <RouterLink to="/settings">设置</RouterLink>
          <RouterLink to="/settings/privacy">隐私与数据</RouterLink>
        </div>
        <div class="site-footer__meta">
          <span>{{ auth.school }}</span>
          <RouterLink v-if="auth.user" to="/settings/term">{{ weekLabel }}</RouterLink>
          <span v-else>{{ weekLabel }}</span>
          <span v-if="auth.isDemo" data-testid="rail-demo-badge">示例工作区</span>
        </div>
      </div>
    </footer>

    <!-- 本地画像编辑抽屉 -->
    <ProfileDrawer :open="profileOpen" @close="profileOpen = false" />

    <CommandPalette
      ref="palette"
      :can-demo-reset="auth.canDemoReset"
      :on-reset-demo="() => auth.resetDemoWorkspace()"
    />
    <NotificationDrawer />
    <SyncConflictDrawer v-if="auth.user" />
    <FocusBar v-if="auth.user && focus.isActive && route.name !== 'focus'" />
  </div>
</template>
