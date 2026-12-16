<script setup lang="ts">
/**
 * A 版暖屿悬浮壳：左图标栏（今日 / 知识库 / 助手 / 课表 / 记录 + 底部设置）
 * + 中部主工作区 + 右栏（本地画像 / 下节课或最近阅读 / 专注环 / 资料更新，窄屏收进抽屉）。
 * 液态玻璃只放在壳层（磨砂板 + 指针描边 + 边缘折射带 + 指针光斑），正文与课表保持实底。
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
import { usePointerGlow } from "../composables/usePointerGlow";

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
const windowEl = ref<HTMLElement | null>(null);
const rimEl = ref<HTMLElement | null>(null);
const glowEl = ref<HTMLElement | null>(null);
const railNavEl = ref<HTMLElement | null>(null);
const railLensEl = ref<HTMLElement | null>(null);
/**
 * /focus 是 100vh 的暗色页（6px 位移会在底边露出页面底色），阅读页窄屏有 position: fixed 的底部面板
 * （页面根做 transform 时它会以页面为参照定位）：这两页只做 opacity。
 */
const pageTransition = computed(() =>
  route.name === "focus" || route.name === "library-doc" ? "m-page-flat" : "m-page",
);
/** 旧页是否正在淡出：淡出期间不回顶（否则旧页会先跳到顶部再消失），等新页进场再回顶。 */
const pageLeaving = ref(false);

usePointerGlow(windowEl, rimEl, glowEl);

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
 * 左栏滑块：位置取自当前激活项（只过渡 translate，200ms --ease-standard）。
 * 设置项在底部，不在主导航里：主导航无激活项时滑块隐藏。
 * 尺寸不参与过渡，只在数值变化时直接写一次。
 */
let lensW = 0;
let lensH = 0;
function placeRailLens() {
  const nav = railNavEl.value;
  const lens = railLensEl.value;
  if (!nav || !lens) return;
  const active = nav.querySelector<HTMLElement>(".icon-rail__item.is-active");
  if (!active) {
    lens.style.opacity = "0";
    return;
  }
  const navRect = nav.getBoundingClientRect();
  const rect = active.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  lens.style.opacity = "1";
  if (rect.width !== lensW || rect.height !== lensH) {
    lensW = rect.width;
    lensH = rect.height;
    lens.style.width = `${lensW}px`;
    lens.style.height = `${lensH}px`;
  }
  lens.style.transform = `translate(${Math.round(rect.left - navRect.left)}px, ${Math.round(rect.top - navRect.top)}px)`;
}

/** 新页进场：先把滚动条回顶，再把焦点交给新页标题。 */
function onPageEnter() {
  if (scroller.value) scroller.value.scrollTop = 0;
  if (document.querySelector(".el-overlay")) return;
  const main = document.querySelector<HTMLElement>(".main");
  if (!main) return;
  const target = main.querySelector<HTMLElement>("h1[data-page-title]") ?? main;
  target.tabIndex = -1;
  target.focus({ preventScroll: true });
}

function go(path: string) {
  railDrawerOpen.value = false;
  void router.push(path);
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
  () => route.path,
  () => {
    railDrawerOpen.value = false;
    // 换页时旧页正在淡出，等新页进场再回顶；同组件换参数（没有转场）时直接回顶。
    void nextTick(() => {
      if (!pageLeaving.value && scroller.value) scroller.value.scrollTop = 0;
    });
    if (auth.user && !isImmersive.value) void loadSideData();
  },
);

watch(
  () => [route.path, isImmersive.value] as const,
  () => {
    void nextTick(placeRailLens);
  },
  { immediate: true },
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
  window.clearInterval(clockTimer);
  notifications.stopPolling();
});

onMounted(async () => {
  clockTimer = window.setInterval(() => (now.value = new Date()), 20000);
  // 首次定位不滑：先关掉过渡，放到位置后再打开。
  const lens = railLensEl.value;
  if (lens) lens.style.transition = "none";
  placeRailLens();
  void nextTick(() => {
    if (lens) lens.style.transition = "";
  });
  await loadSideData();
  if (auth.user) {
    await focus.refresh();
    focus.startTicking();
  }
});
</script>

<template>
  <div class="shell" :class="{ 'shell--immersive': isImmersive }">
    <div
      ref="windowEl"
      class="app-window"
      :class="{ 'app-window--no-rail': !showRightRail }"
    >
      <!-- 液态玻璃的三个无子节点叶子：指针描边 / 边缘折射带 / 指针光斑（样式在 v4.css） -->
      <div v-if="!isImmersive" ref="rimEl" class="app-window__rim" aria-hidden="true" />
      <div v-if="!isImmersive" class="app-window__edge" aria-hidden="true" />
      <div v-if="!isImmersive" ref="glowEl" class="app-window__glow" aria-hidden="true" />

      <!-- 左图标栏：今日 / 知识库 / 助手 / 课表 / 记录 + 底部设置 -->
      <aside v-if="!isImmersive" class="icon-rail" aria-label="主导航" data-testid="primary-icon-rail">
        <RouterLink class="icon-rail__logo" to="/today" aria-label="返回今日">
          <GraduationCap :size="22" />
        </RouterLink>

        <nav ref="railNavEl" class="icon-rail__nav">
          <span ref="railLensEl" class="icon-rail__lens" aria-hidden="true" />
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
            class="icon-rail__focus"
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
                class="icon-pill rail-drawer-toggle"
                type="button"
                aria-label="打开右侧工作栏"
                data-testid="mobile-rail-toggle"
                @click="railDrawerOpen = true"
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

          <div ref="scroller" class="main__scroll">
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

    <!-- 窄屏右栏抽屉：遮罩自带一层磨砂（无子节点的 ::before），面板实底 -->
    <Teleport to="body">
      <Transition name="rail-veil">
        <div
          v-if="railDrawerOpen && showRightRail"
          class="rail-drawer-backdrop glass-overlay"
          data-testid="right-rail-drawer"
          @click.self="railDrawerOpen = false"
        >
          <div class="rail-drawer-sheet" role="dialog" aria-modal="true" aria-label="侧栏抽屉">
          <div class="rail-drawer-sheet__head">
            <strong>工作台侧栏</strong>
            <button
              type="button"
              class="rail-drawer-sheet__close"
              aria-label="关闭侧栏抽屉"
              @click="railDrawerOpen = false"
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
              railDrawerOpen = false;
              profileOpen = true;
            "
            @navigate="railDrawerOpen = false"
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
/* 左图标栏（A 版 84px 暖色凹槽） */
.icon-rail {
  position: relative;
  z-index: 2;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 14px 0 12px;
  border-radius: 32px;
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  min-height: 0;
}

.icon-rail__logo {
  width: 48px;
  height: 48px;
  border-radius: 16px;
  display: grid;
  place-items: center;
  background: var(--accent-grad);
  color: var(--accent-ink);
  box-shadow: 0 10px 22px -10px var(--accent-glow), inset 0 1px 0 rgba(255, 255, 255, 0.5);
  flex: none;
}

.icon-rail__nav {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  margin-top: 10px;
}

.icon-rail__item {
  position: relative;
  z-index: 1;
  width: 60px;
  height: 56px;
  border-radius: 20px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  color: var(--ink-3);
  font-size: 12px;
  font-weight: 500;
  transition: color var(--dur-base) var(--ease);
}

.icon-rail__item:hover {
  color: var(--ink);
}

.icon-rail__item.is-active {
  color: var(--accent-deep);
  font-weight: 650;
}

/* 滑块：只过渡 transform（200ms --ease-standard）与 opacity。
   尺寸不做过渡（附录 B：transition width/height 直接打回）：主导航各项等尺寸，直接赋值即可。 */
.icon-rail__lens {
  position: absolute;
  left: 0;
  top: 0;
  z-index: 0;
  width: 60px;
  height: 56px;
  border-radius: 20px;
  background: var(--lens);
  box-shadow: inset 0 1px 0 var(--card-line), inset 0 0 0 1px var(--card-edge), var(--shadow);
  opacity: 0;
  pointer-events: none;
  transition:
    transform var(--dur-base) var(--ease-standard),
    opacity var(--dur-fast) var(--ease);
}

.icon-rail__lens::before {
  content: "";
  position: absolute;
  left: 50%;
  top: -5px;
  width: 18px;
  height: 3px;
  margin-left: -9px;
  border-radius: 3px;
  background: var(--accent);
  box-shadow: 0 0 12px var(--accent-glow);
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
  border-radius: 18px;
  display: grid;
  place-items: center;
  border: 0;
  color: var(--accent-ink);
  background: var(--accent-grad);
  box-shadow: 0 12px 24px -10px var(--accent-glow), inset 0 1px 0 rgba(255, 255, 255, 0.45);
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
  border: 1px solid var(--accent-line);
  background: var(--accent-soft);
  color: var(--accent-deep);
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
  color: var(--accent-deep);
}

/* 遮罩的磨砂在无子节点的 ::before 上（v4.css 的 .glass-overlay::before）。
   实测：祖先 opacity < 1 时后代的磨砂整块消失，所以根节点只过渡 background-color，
   淡入淡出写在 ::before（磨砂板）和面板上。 */
.rail-drawer-backdrop {
  position: fixed;
  inset: 0;
  z-index: 75;
  background: var(--scrim);
  display: flex;
  justify-content: flex-end;
  transition: background-color var(--dur-veil) var(--ease);
}

.rail-drawer-backdrop::before {
  transition: opacity var(--dur-veil) var(--ease);
}

.rail-drawer-sheet {
  position: relative;
  width: min(320px, 90vw);
  height: 100%;
  background: var(--shell-solid);
  border-left: 1px solid var(--line-2);
  box-shadow: var(--shell-shadow);
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  transition:
    opacity var(--dur-slow) var(--ease-enter),
    transform var(--dur-slow) var(--ease-enter);
}

.rail-veil-enter-from {
  background-color: transparent;
}

.rail-veil-enter-from::before {
  opacity: 0;
}

.rail-veil-enter-from .rail-drawer-sheet {
  opacity: 0;
  transform: translateX(var(--shift-ceiling));
}

.rail-veil-leave-active {
  transition: background-color var(--dur-page) var(--ease-exit);
}

.rail-veil-leave-active::before {
  transition: opacity var(--dur-page) var(--ease-exit);
}

.rail-veil-leave-active .rail-drawer-sheet {
  transition:
    opacity var(--dur-page) var(--ease-exit),
    transform var(--dur-page) var(--ease-exit);
}

.rail-veil-leave-to {
  background-color: transparent;
}

.rail-veil-leave-to::before {
  opacity: 0;
}

.rail-veil-leave-to .rail-drawer-sheet {
  opacity: 0;
  transform: translateX(var(--shift-ceiling));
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
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--card-solid);
  color: var(--ink-2);
  display: grid;
  place-items: center;
}

.session-expired-banner {
  margin: 0 20px 10px;
  padding: 10px 14px;
  border-radius: 14px;
  box-shadow: inset 0 0 0 1px var(--line-2);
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
  box-shadow: inset 0 0 0 1px var(--line-2);
  background: var(--card-solid);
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

.sync-dot--offline,
.sync-dot--paused_auth {
  background: var(--warn);
}

.sync-dot--syncing {
  background: var(--c3);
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
  color: #fff;
  font-size: 11px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.shell--immersive {
  padding: 0;
}

.shell--immersive .app-window {
  display: flex;
  height: calc(100vh - var(--desktop-titlebar-h, 0px));
  min-height: calc(100vh - var(--desktop-titlebar-h, 0px));
  padding: 0;
  gap: 0;
  border-radius: 0;
  border: 0;
  background: var(--color-tile);
  box-shadow: none;
}

.shell--immersive .app-window::before {
  display: none;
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
    border-radius: 18px;
    overflow-x: auto;
  }
  .icon-rail__logo {
    width: 36px;
    height: 36px;
    border-radius: 12px;
  }
  .icon-rail__nav {
    flex-direction: row;
    margin-top: 0;
  }
  .icon-rail__item {
    width: 54px;
    height: 44px;
    border-radius: 12px;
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
    border-radius: 12px;
  }
  .icon-rail__settings {
    height: 44px;
  }
}
</style>
