<script setup lang="ts">
/**
 * R7 壳层：左图标栏（今日 / 知识库 / 助手 / 课表 / 记录 + 底部设置）
 * + 中部主工作区 + 右栏（本地画像 / 下节课或最近阅读 / 专注环 / 资料更新，窄屏收进抽屉）。
 * 全部实底 + 1px 细线：没有磨砂、渐变、光斑；选中项就地画实底。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  Command,
  GraduationCap,
  Moon,
  PanelRight,
  Search,
  Settings,
  Sun,
  Timer,
  X,
} from "lucide-vue-next";
import { api } from "../api/client";
import { fetchAcademicTimetable } from "../api/academics";
import type { AcademicTimetableResponse, LibraryDocument, Summary } from "../api/types";
import { useAuth } from "../stores/auth";
import { useFocus } from "../stores/focus";
import { useNotifications } from "../stores/notifications";
import { usePreferences } from "../stores/preferences";
import { useTheme } from "../stores/theme";
import { useSync } from "../stores/sync";
import { getActiveLocalDb } from "../offline/db";
import {
  getAuthSessionGen,
  isBrowserOnline,
  isNetworkError,
} from "../offline/network";
import { getSnapshot, getSummaryLocal } from "../offline/repository";
import { getDailyCourses, toBizDateISO, type TimelineCourseBlock } from "../utils/timeline";
import FocusBar from "./FocusBar.vue";
import CommandPalette from "./CommandPalette.vue";
import NotificationBell from "./NotificationBell.vue";
import NotificationDrawer from "./NotificationDrawer.vue";
import SyncConflictDrawer from "./SyncConflictDrawer.vue";
import WorkspaceSubnav from "./WorkspaceSubnav.vue";
import RightRailPanel from "./RightRailPanel.vue";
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
const now = ref(new Date());
const weekMinutes = ref(0);
const recentDocs = ref<LibraryDocument[]>([]);
const timetable = ref<AcademicTimetableResponse | null>(null);
const scroller = ref<HTMLElement | null>(null);
const profileOpen = ref(false);
const railDrawerOpen = ref(false);
/**
 * R7 §01：换页只淡入内容根（m-page，140ms）；旧页直接卸下，没有退场时长。
 * /focus、阅读页与错误页静切（m-page-flat）：专注页整页与壳同帧切换，错误路由跳过淡入。
 */
const FLAT_ROUTES = new Set(["focus", "library-doc", "forbidden", "not-found"]);
const pageTransition = computed(() => (FLAT_ROUTES.has(String(route.name)) ? "m-page-flat" : "m-page"));
/** 旧页是否正在退场：退场期间不定位滚动条（否则旧页会先跳到顶部再消失），等新页进场再处理。 */
const pageLeaving = ref(false);
const railToggleEl = ref<HTMLButtonElement | null>(null);
const railSheetEl = ref<HTMLElement | null>(null);
const railCloseEl = ref<HTMLButtonElement | null>(null);

const isImmersive = computed(() => Boolean(route.meta.immersive));
const showRightRail = computed(() => Boolean(auth.user) && !isImmersive.value);
const canRenderWorkspaceView = computed(
  () => Boolean(auth.user) || Boolean(route.meta.public) || Boolean(route.meta.systemOffline),
);

const sectionName = computed(() => {
  const name = String(route.name || "");
  const map: Record<string, string> = {
    today: "今日",
    onboarding: "首启引导",
    plans: "学习计划",
    "plan-detail": "计划详情",
    focus: "专注模式",
    library: "知识库",
    "library-doc": "文档阅读",
    "library-govern": "知识库 · 治理",
    "library-quality": "知识库 · 质量",
    "library-eval-report": "评测报告",
    assistant: "助手",
    "assistant-detail": "助手",
    timetable: "课表",
    schedule: "本周安排",
    graduation: "毕业自查",
    insights: "记录",
    "settings-root": "设置",
    settings: "设置",
    privacy: "隐私与数据",
    design: "设计系统",
    "admin-overview": "知识库 · 质量",
    "admin-knowledge-gaps": "知识缺口",
    "admin-academic-rules": "学业规则",
    "admin-documents": "文档与版本",
    "admin-document-new": "上传文档",
    "admin-document-detail": "文档详情",
    "admin-version-new": "上传新版本",
    "admin-version-review": "版本审核",
    "admin-tasks": "构建任务",
    "admin-messages": "问答记录",
    "admin-message-detail": "问答详情",
    "admin-feedback": "用户反馈",
  };
  return map[name] || String(route.meta.title || "校园知识工作台");
});

const dateLabel = computed(() => {
  const date = now.value;
  const weekdays = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
  return `${date.getMonth() + 1} 月 ${date.getDate()} 日 · ${weekdays[date.getDay()]}`;
});

const weekLabel = computed(() => preferences.weekInfo.label);
const userInitial = computed(() => (auth.user?.display_name || "同").slice(0, 1));

const nextCourse = computed<TimelineCourseBlock | null>(() => {
  if (!timetable.value) return null;
  const courses = getDailyCourses({
    date: toBizDateISO(),
    timetable: timetable.value,
    termStartMonday: preferences.prefs.term_start_monday,
    calendar: preferences.calendar,
    customPeriods: preferences.prefs.custom_period_times_json,
  });
  if (!courses.length) return null;
  const nowMin = now.value.getHours() * 60 + now.value.getMinutes();
  const upcoming = courses.find((c) => c.endMinutes == null || c.endMinutes > nowMin);
  return upcoming ?? courses[0];
});

let clockTimer = 0;

function isRailActive(item: NavItem): boolean {
  return isNavItemActive(item, route.path);
}

/**
 * R7 §02 / §5.1.4：`.main__scroll` 的滚动按历史条目处理——
 * 新路由回顶；后退 / 前进恢复该条目的位置；锚点立即定位；同页 query 不动。
 * 窗口本身不滚动（壳层占满视口），router 的 scrollBehavior 管不到这里，由壳层负责。
 */
type ScrollMode = "top" | "restore" | "anchor" | "keep";
/** 恢复位置 / 锚点的最长等待：内容到位后补上，超时即放弃。 */
const SETTLE_WINDOW_MS = 3000;
const MAX_SAVED_ENTRIES = 60;
const scrollOffsets = new Map<string, number>();
let shownPath = route.path;
let entryKey = "";
let popEntryKey: string | null = null;
let scrollMode: ScrollMode = "keep";
let enterHandled = false;
/** 尚未到位的定位：恢复偏移或锚点 id；null 表示没有待办。 */
let pending: { offset: number } | { anchor: string } | null = null;
let appliedTop = 0;
let settleTimer = 0;
let settleObserver: ResizeObserver | null = null;
let stopHistoryListener: (() => void) | null = null;

/** 历史条目的键 = vue-router 写入 history.state 的 position + fullPath。 */
function historyKey(fullPath: string): string {
  const state = window.history.state as { position?: number } | null;
  return `${typeof state?.position === "number" ? state.position : -1}${fullPath}`;
}

function saveScrollOffset() {
  const box = scroller.value;
  if (!box || !entryKey) return;
  // 重新写入即移到末尾；超过上限时丢掉最久没用到的条目。
  scrollOffsets.delete(entryKey);
  scrollOffsets.set(entryKey, box.scrollTop);
  if (scrollOffsets.size > MAX_SAVED_ENTRIES) {
    const oldest = scrollOffsets.keys().next().value;
    if (oldest !== undefined) scrollOffsets.delete(oldest);
  }
}

function endSettle() {
  pending = null;
  settleObserver?.disconnect();
  settleObserver = null;
  window.clearTimeout(settleTimer);
}

/** 把待办的定位贴一次：恢复位置被内容高度夹住、或锚点还没出现时，等下一次内容变化。 */
function trySettle() {
  const box = scroller.value;
  if (!box || !pending) return;
  let top: number | null = null;
  if ("anchor" in pending) {
    let id = pending.anchor;
    try {
      id = decodeURIComponent(id);
    } catch {
      /* 保留原值 */
    }
    const target = document.getElementById(id);
    if (target && box.contains(target)) {
      top = box.scrollTop + target.getBoundingClientRect().top - box.getBoundingClientRect().top;
    }
  } else {
    top = pending.offset;
  }
  if (top == null) return;
  box.scrollTop = top;
  appliedTop = box.scrollTop;
  // 恢复位置被夹住说明内容还没长够，继续等；锚点已出现即完成。
  if ("anchor" in pending || appliedTop === top) endSettle();
}

function startSettle(next: { offset: number } | { anchor: string }) {
  const box = scroller.value;
  endSettle();
  if (!box) return;
  pending = next;
  trySettle();
  if (!pending) return;
  if (typeof ResizeObserver !== "function") {
    endSettle();
    return;
  }
  // 新页进场时多半只有骨架：内容长高时由 ResizeObserver 补一次。
  settleObserver = new ResizeObserver(() => trySettle());
  for (const child of Array.from(box.children)) settleObserver.observe(child);
  settleTimer = window.setTimeout(endSettle, SETTLE_WINDOW_MS);
}

/** 用户或页面自己把滚动条挪走了：不再补位置。 */
function onScrollerScroll() {
  const box = scroller.value;
  if (!box || !pending) return;
  if (box.scrollTop !== appliedTop) endSettle();
}

function applyScrollMode() {
  const box = scroller.value;
  if (!box) return;
  endSettle();
  if (scrollMode === "top") {
    box.scrollTop = 0;
  } else if (scrollMode === "anchor") {
    box.scrollTop = 0;
    const anchor = route.hash.slice(1);
    if (anchor) startSettle({ anchor });
  } else if (scrollMode === "restore") {
    const saved = scrollOffsets.get(entryKey);
    if (saved == null || saved <= 0) box.scrollTop = 0;
    else startSettle({ offset: saved });
  }
}

/** 新页进场：先按模式定位滚动条，再把焦点交给新页标题。 */
function onPageEnter() {
  enterHandled = true;
  applyScrollMode();
  if (document.querySelector(".el-overlay")) return;
  const main = document.querySelector<HTMLElement>(".main");
  if (!main) return;
  const target = main.querySelector<HTMLElement>("h1[data-page-title]") ?? main;
  target.tabIndex = -1;
  target.focus({ preventScroll: true });
}

function go(path: string) {
  dismissRailDrawer();
  void router.push(path);
}

/** 窄屏右栏抽屉：打开后焦点入栏；关闭时归还给打开它的控件（已移除则落回页面标题）。 */
let railTrigger: HTMLElement | null = null;

function openRailDrawer() {
  railTrigger =
    document.activeElement instanceof HTMLElement ? document.activeElement : railToggleEl.value;
  railDrawerOpen.value = true;
  void nextTick(() => railCloseEl.value?.focus({ preventScroll: true }));
}

/** 不归还焦点的收起：换页、转画像、跨断点时由新目标接管焦点。 */
function dismissRailDrawer() {
  railTrigger = null;
  railDrawerOpen.value = false;
}

function closeRailDrawer() {
  if (!railDrawerOpen.value) return;
  const active = document.activeElement;
  // 用户已把焦点移到别处时尊重当前焦点；焦点在抽屉里或丢了才归还。
  const shouldReturn =
    !active || active === document.body || railSheetEl.value?.contains(active) === true;
  const trigger = railTrigger;
  railTrigger = null;
  railDrawerOpen.value = false;
  if (!shouldReturn) return;
  void nextTick(() => {
    if (trigger?.isConnected) trigger.focus({ preventScroll: true });
    else document.querySelector<HTMLElement>(".topbar h1[data-page-title]")?.focus({ preventScroll: true });
  });
}

async function loadSideData() {
  if (!auth.user) return;
  const capturedGen = getAuthSessionGen();
  const db = getActiveLocalDb();
  const nowDate = new Date();
  const shift = (nowDate.getDay() + 6) % 7;
  const monday = new Date(nowDate);
  monday.setDate(nowDate.getDate() - shift);
  const sunday = new Date(monday);
  sunday.setDate(monday.getDate() + 6);
  const iso = (date: Date) => {
    const offset = date.getTimezoneOffset() * 60000;
    return new Date(date.getTime() - offset).toISOString().slice(0, 10);
  };
  const startIso = iso(monday);
  const endIso = iso(sunday);

  if (!isBrowserOnline()) {
    if (!db) {
      weekMinutes.value = 0;
      recentDocs.value = [];
      timetable.value = null;
      return;
    }
    try {
      const localSummary = await getSummaryLocal(db, startIso, endIso);
      if (getAuthSessionGen() !== capturedGen) return;
      weekMinutes.value = Math.round(
        localSummary.days.reduce((sum, day) => sum + day.focus_seconds, 0) / 60,
      );
      const cachedDocs = await db.cached_documents.toArray();
      if (getAuthSessionGen() !== capturedGen) return;
      recentDocs.value = cachedDocs
        .map((d) => d.meta)
        .filter((m): m is LibraryDocument => Boolean(m))
        .slice(0, 4);
      const term = preferences.prefs.current_term?.trim();
      if (term) {
        const snap = await getSnapshot<AcademicTimetableResponse>(db, `timetable:${term}`).catch(() => null);
        if (getAuthSessionGen() === capturedGen && snap?.data) {
          timetable.value = snap.data;
        }
      }
    } catch {
      weekMinutes.value = 0;
    }
    return;
  }

  try {
    const weekly = await api<Summary>(`/study/summary?start=${startIso}&end=${endIso}`);
    if (getAuthSessionGen() !== capturedGen) return;
    weekMinutes.value = Math.round(weekly.days.reduce((sum, day) => sum + day.focus_seconds, 0) / 60);
  } catch (err) {
    if (isNetworkError(err) && db) {
      const localSummary = await getSummaryLocal(db, startIso, endIso).catch(() => null);
      if (localSummary && getAuthSessionGen() === capturedGen) {
        weekMinutes.value = Math.round(
          localSummary.days.reduce((sum, day) => sum + day.focus_seconds, 0) / 60,
        );
      }
    } else {
      weekMinutes.value = 0;
    }
  }

  try {
    const [campusRes, personalRes] = await Promise.all([
      api<{ items: LibraryDocument[] }>("/library?scope=campus").catch(() => ({ items: [] })),
      api<{ items: LibraryDocument[] }>("/library?scope=personal").catch(() => ({ items: [] })),
    ]);
    if (getAuthSessionGen() !== capturedGen) return;
    const merged = [...personalRes.items, ...campusRes.items].sort((a, b) =>
      String(b.latest_version?.created_at || b.created_at).localeCompare(
        String(a.latest_version?.created_at || a.created_at),
      ),
    );
    recentDocs.value = merged.slice(0, 4);
  } catch {
    /* ignore */
  }

  const term = preferences.prefs.current_term?.trim();
  if (term) {
    try {
      const tt = await fetchAcademicTimetable(term);
      if (getAuthSessionGen() === capturedGen) {
        timetable.value = tt;
      }
    } catch {
      /* ignore optional timetable */
    }
  }
}

async function reconnectWorkspace() {
  await auth.bootstrap();
}

watch(
  () => route.fullPath,
  () => {
    const pathChanged = route.path !== shownPath;
    shownPath = route.path;
    if (pathChanged) dismissRailDrawer();
    // 旧条目（此刻仍在前台）的位置先存下来，之后后退 / 前进可以恢复。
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
    // 同组件换参没有转场：等 DOM 更新后直接处理；换组件由 onPageEnter 处理。
    void nextTick(() => {
      if (!enterHandled && !pageLeaving.value) applyScrollMode();
    });
    if (pathChanged && auth.user && !isImmersive.value) void loadSideData();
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

/** 04：跨 1240px 断点时侧栏回到常驻，抽屉直接收起。 */
let railQuery: MediaQueryList | null = null;
function onRailBreakpoint(event: MediaQueryListEvent) {
  if (!event.matches) dismissRailDrawer();
}

onBeforeUnmount(() => {
  window.clearInterval(clockTimer);
  notifications.stopPolling();
  stopHistoryListener?.();
  stopHistoryListener = null;
  endSettle();
  railQuery?.removeEventListener?.("change", onRailBreakpoint);
  railQuery = null;
});

onMounted(async () => {
  clockTimer = window.setInterval(() => (now.value = new Date()), 20000);
  shownPath = route.path;
  entryKey = historyKey(route.fullPath);
  // history.listen 只在 popstate（后退 / 前进）时触发：存下离开条目的位置，记下目标条目。
  stopHistoryListener = router.options.history.listen((to) => {
    saveScrollOffset();
    popEntryKey = historyKey(to);
  });
  railQuery = window.matchMedia?.("(max-width: 1240px)") ?? null;
  railQuery?.addEventListener?.("change", onRailBreakpoint);
  if (route.hash) {
    scrollMode = "anchor";
    applyScrollMode();
  }
  await loadSideData();
  if (auth.user) {
    await focus.refresh();
    focus.startTicking();
  }
});
</script>

<template>
  <div class="shell" :class="{ 'shell--immersive': isImmersive }">
    <div class="app-window" :class="{ 'app-window--no-rail': !showRightRail }">
      <!-- 左图标栏：今日 / 知识库 / 助手 / 课表 / 记录 + 底部设置 -->
      <aside v-if="!isImmersive" class="icon-rail" aria-label="主导航" data-testid="primary-icon-rail">
        <RouterLink class="icon-rail__logo" to="/today" aria-label="返回今日">
          <GraduationCap :size="22" />
        </RouterLink>

        <nav class="icon-rail__nav">
          <RouterLink
            v-for="item in PRIMARY_RAIL_ITEMS"
            :key="item.to"
            :to="item.to"
            class="icon-rail__item"
            :class="{ 'is-active': isRailActive(item) }"
            :aria-current="isRailActive(item) ? 'page' : undefined"
            :data-testid="`rail-nav-${item.to.slice(1)}`"
          >
            <component :is="item.icon" :size="20" class="icon-rail__ico" />
            <span class="icon-rail__label">{{ item.label }}</span>
          </RouterLink>
        </nav>

        <div class="icon-rail__foot">
          <button
            type="button"
            class="icon-rail__focus m-press-sm"
            aria-label="进入专注模式"
            title="专注模式"
            @click="go('/focus')"
          >
            <Timer :size="19" />
          </button>
          <RouterLink
            class="icon-rail__item icon-rail__settings"
            :class="{ 'is-active': route.path.startsWith('/settings') }"
            to="/settings"
            data-testid="rail-nav-settings"
          >
            <Settings :size="20" class="icon-rail__ico" />
            <span class="icon-rail__label">设置</span>
          </RouterLink>
        </div>
      </aside>

      <!-- 中部主工作区 -->
      <section class="workarea">
        <main class="main">
          <header v-if="!isImmersive" class="topbar">
            <div class="topbar__title">
              <div class="topbar__heading-row">
                <h1 data-page-title tabindex="-1">{{ sectionName }}</h1>
                <span v-if="auth.isDemo" class="demo-chip" data-testid="topbar-demo-badge">示例库</span>
              </div>
              <div class="topbar__meta">
                <span>{{ dateLabel }}</span>
                <span class="dot-sep" />
                <RouterLink
                  v-if="auth.user"
                  to="/settings/term"
                  class="topbar__week-link"
                  style="color: inherit; text-decoration: none;"
                >
                  <strong>{{ weekLabel }}</strong>
                </RouterLink>
                <strong v-else>{{ weekLabel }}</strong>
              </div>
            </div>

            <div class="topbar__tools">
              <button
                v-if="auth.user"
                type="button"
                class="pill sync-pill"
                aria-label="打开同步状态"
                @click="sync.openDrawer()"
              >
                <span class="sync-dot" :class="`sync-dot--${sync.status}`" />
                <span class="pill__label">{{ sync.statusLabel }}</span>
                <span v-if="sync.unreadConflictCount > 0" class="conflict-badge">
                  {{ sync.unreadConflictCount }}
                </span>
              </button>

              <button
                class="searchbox"
                type="button"
                aria-label="打开命令面板"
                @click="palette?.openPalette()"
              >
                <Search :size="13" />
                <span class="searchbox__text">搜索页面、资料或速记</span>
                <kbd class="kbd">⌘K</kbd>
              </button>

              <button
                class="icon-pill"
                type="button"
                :aria-label="theme.resolved.value === 'dark' ? '切换到浅色' : '切换到深色'"
                data-testid="theme-toggle-btn"
                @click="theme.toggleTheme()"
              >
                <Sun v-if="theme.resolved.value === 'dark'" :size="15" />
                <Moon v-else :size="15" />
              </button>

              <NotificationBell />

              <button
                v-if="showRightRail"
                ref="railToggleEl"
                class="icon-pill rail-drawer-toggle"
                type="button"
                aria-label="打开右侧工作栏"
                data-testid="mobile-rail-toggle"
                @click="openRailDrawer"
              >
                <PanelRight :size="15" />
              </button>

              <button
                v-if="auth.user"
                class="icon-pill rail-avatar-toggle"
                type="button"
                aria-label="打开本地画像"
                @click="profileOpen = true"
              >
                <span class="mini-av">{{ userInitial }}</span>
              </button>

              <button
                class="icon-pill menu-toggle"
                type="button"
                aria-label="打开命令面板"
                @click="palette?.openPalette()"
              >
                <Command :size="14" />
              </button>
            </div>
          </header>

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

          <div ref="scroller" class="main__scroll" @scroll="onScrollerScroll">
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
          </div>
        </main>
      </section>

      <!-- 右栏（宽屏常驻，窄屏收进抽屉） -->
      <aside v-if="showRightRail" class="shell-side" aria-label="右侧信息栏">
        <RightRailPanel
          :next-course="nextCourse"
          :recent-docs="recentDocs"
          :week-minutes="weekMinutes"
          @open-profile="profileOpen = true"
        />
      </aside>
    </div>

    <!-- 窄屏右栏抽屉：纯色遮罩 + 实底面板；面板从右靠近 4px（200ms 入，140ms 出只淡出） -->
    <Teleport to="body">
      <Transition name="rail-veil">
        <div
          v-if="railDrawerOpen && showRightRail"
          class="rail-drawer-backdrop"
          data-testid="right-rail-drawer"
          @click.self="closeRailDrawer"
        >
          <div ref="railSheetEl" class="rail-drawer-sheet" role="dialog" aria-modal="true" aria-label="侧栏抽屉">
          <div class="rail-drawer-sheet__head">
            <strong>工作台侧栏</strong>
            <button
              ref="railCloseEl"
              type="button"
              class="rail-drawer-sheet__close"
              aria-label="关闭侧栏抽屉"
              @click="closeRailDrawer"
            >
              <X :size="16" />
            </button>
          </div>
          <RightRailPanel
            :next-course="nextCourse"
            :recent-docs="recentDocs"
            :week-minutes="weekMinutes"
            in-drawer
            @open-profile="
              dismissRailDrawer();
              profileOpen = true;
            "
            @navigate="dismissRailDrawer"
          />
          </div>
        </div>
      </Transition>
    </Teleport>

    <!-- 本地画像编辑抽屉 -->
    <ProfileDrawer
      :open="profileOpen"
      @close="profileOpen = false"
      @saved="loadSideData()"
    />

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

<style scoped>
/* 左图标栏：实底凹槽 + 右侧细线；选中项就地画实底 */
.icon-rail {
  position: relative;
  z-index: 2;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 14px 0 12px;
  background: var(--well);
  border-right: 1px solid var(--line);
  min-height: 0;
}

.icon-rail__logo {
  width: 48px;
  height: 48px;
  border-radius: var(--r-md);
  display: grid;
  place-items: center;
  background: var(--btn);
  color: var(--btn-ink);
  flex: none;
}

.icon-rail__nav {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  margin-top: 10px;
}

.icon-rail__item {
  position: relative;
  width: 60px;
  height: 56px;
  border: 1px solid transparent;
  border-radius: var(--r-sm);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  color: var(--ink-3);
  font-size: 12px;
  font-weight: 500;
  transition: color var(--dur-fast) var(--ease-standard);
}

@media (hover: hover) and (pointer: fine) {
  .icon-rail__item:hover {
    color: var(--ink);
  }
}

/* 03：新主项的底 90ms；旧项失去 .is-active 时没有 transition，直接换回。
   字重不变：选中只换底与墨色，文字坐标不动。 */
.icon-rail__item.is-active {
  background: var(--card);
  border-color: var(--line);
  color: var(--ink);
  transition: background-color var(--dur-instant) var(--ease-standard);
}

.icon-rail__label {
  line-height: 1.1;
}

.icon-rail__foot {
  margin-top: auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}

.icon-rail__focus {
  width: 52px;
  height: 52px;
  border-radius: var(--r-md);
  display: grid;
  place-items: center;
  border: 1px solid var(--line);
  background: var(--card);
  color: var(--ink);
  /* 悬停只过渡边线，按下只过渡缩放（.m-press-sm 提供 :active 与粗指针归零）。 */
  transition:
    border-color var(--dur-fast) var(--ease-standard),
    transform var(--dur-instant) var(--ease-standard);
}

@media (hover: hover) and (pointer: fine) {
  .icon-rail__focus:hover {
    border-color: var(--ink-3);
  }
}

.icon-rail__settings {
  height: 52px;
}

.topbar__heading-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.demo-chip {
  padding: 2px 9px;
  border-radius: var(--r-pill);
  border: 1px solid var(--line);
  background: var(--bg2);
  color: var(--ink-2);
  font-size: 11px;
  font-weight: 650;
}

.shell-side {
  min-height: 0;
  overflow: hidden;
}

.rail-drawer-toggle,
.rail-avatar-toggle {
  display: none;
}

.mini-av {
  font-size: 12px;
  font-weight: 700;
  color: var(--ink);
}

/* 04：遮罩随根淡入（200ms），面板从右靠近 4px；出只淡出（140ms），不做位移。 */
.rail-drawer-backdrop {
  position: fixed;
  inset: 0;
  z-index: 75;
  background: var(--scrim);
  display: flex;
  justify-content: flex-end;
}

.rail-drawer-sheet {
  position: relative;
  width: min(320px, 90vw);
  height: 100%;
  background: var(--card);
  border-left: 1px solid var(--line);
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.rail-veil-enter-active {
  transition: opacity var(--dur-base) var(--ease-enter);
}

.rail-veil-enter-active .rail-drawer-sheet {
  transition: transform var(--dur-base) var(--ease-enter);
}

.rail-veil-enter-from {
  opacity: 0;
}

.rail-veil-enter-from .rail-drawer-sheet {
  transform: translateX(var(--shift-sm));
}

.rail-veil-leave-active {
  transition: opacity var(--dur-fast) var(--ease-exit);
}

.rail-veil-leave-to {
  opacity: 0;
}

.rail-drawer-sheet__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 14px;
  color: var(--ink);
}

.rail-drawer-sheet__close {
  width: 30px;
  height: 30px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--card);
  color: var(--ink-2);
  display: grid;
  place-items: center;
  transition: border-color var(--dur-fast) var(--ease-standard);
}

@media (hover: hover) and (pointer: fine) {
  .rail-drawer-sheet__close:hover {
    border-color: var(--ink-3);
  }
}

.session-expired-banner {
  margin: 0 20px 10px;
  padding: 10px 14px;
  border-radius: var(--r-md);
  border: 1px solid var(--line-2);
  background: var(--color-warning-bg);
  color: var(--ink);
  font-size: 12.5px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.session-empty-state {
  margin: 40px auto;
  max-width: 480px;
  padding: 24px 20px;
  border-radius: var(--r-lg);
  border: 1px solid var(--line);
  background: var(--card);
  text-align: center;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  font-size: 13.5px;
  color: var(--ink-2);
}

.sync-pill {
  cursor: pointer;
}

.sync-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--good);
}

.sync-dot--syncing {
  background: var(--ink-3);
}

.sync-dot--offline,
.sync-dot--paused_auth {
  background: var(--warn);
}

.sync-dot--error {
  background: var(--bad);
}

.conflict-badge {
  margin-left: 4px;
  min-width: 16px;
  height: 16px;
  padding: 0 4px;
  border-radius: var(--r-pill);
  background: var(--bad);
  color: var(--btn-ink);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

@media (max-width: 1240px) {
  .shell-side {
    display: none;
  }
  .rail-drawer-toggle,
  .rail-avatar-toggle {
    display: inline-flex;
  }
}

@media (max-width: 760px) {
  .icon-rail {
    flex-direction: row;
    padding: 6px 8px;
    border-right: 0;
    border-bottom: 1px solid var(--line);
    overflow-x: auto;
  }
  .icon-rail__logo {
    width: 36px;
    height: 36px;
    border-radius: 8px;
  }
  .icon-rail__nav {
    flex-direction: row;
    margin-top: 0;
  }
  .icon-rail__item {
    width: 54px;
    height: 44px;
    flex: none;
  }
  .icon-rail__foot {
    margin-top: 0;
    margin-left: auto;
    flex-direction: row;
  }
  .icon-rail__focus {
    width: 38px;
    height: 38px;
    border-radius: 8px;
  }
  .icon-rail__settings {
    height: 44px;
  }
}
</style>
