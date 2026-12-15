<script setup lang="ts">
/**
 * V4 应用外壳：白蓝柔光舞台 + 玻璃窗口（左学习导航 / 中部工作区 / 右栏）。
 * 右栏由当日页面通过 Teleport 注入 #app-rail，其他页面不显示右栏。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type { Component } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  Bell,
  BookOpen,
  CalendarCheck2,
  ClipboardList,
  Command,
  GraduationCap,
  ListChecks,
  MessagesSquare,
  Moon,
  Search,
  Settings,
  Sparkles,
  Sun,
} from "lucide-vue-next";
import { api } from "../api/client";
import type { Plan, Summary } from "../api/types";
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
import { getPlansLocal, getSummaryLocal } from "../offline/repository";
import FocusBar from "./FocusBar.vue";
import CommandPalette from "./CommandPalette.vue";
import NotificationBell from "./NotificationBell.vue";
import NotificationDrawer from "./NotificationDrawer.vue";
import SyncConflictDrawer from "./SyncConflictDrawer.vue";
import WorkspaceSubnav from "./WorkspaceSubnav.vue";
import { isNavItemActive, studentNavGroups, type NavItem as StudentNavItem } from "./nav";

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
const firstLoad = ref(true);
const now = ref(new Date());
const weekMinutes = ref(0);
const planLines = ref<Plan[]>([]);
const scroller = ref<HTMLElement | null>(null);

interface NavItem {
  label: string;
  to: string;
  icon: Component;
  badge?: number;
}

const adminNav: NavItem[] = [
  { label: "知识库质量", to: "/admin/overview", icon: CalendarCheck2 },
  { label: "知识文档", to: "/admin/documents", icon: BookOpen },
  { label: "构建任务", to: "/admin/tasks", icon: ListChecks },
  { label: "知识缺口", to: "/admin/knowledge-gaps", icon: ClipboardList },
  { label: "问答记录", to: "/admin/messages", icon: MessagesSquare },
  { label: "用户反馈", to: "/admin/feedback", icon: Bell },
  { label: "学业规则", to: "/admin/academic-rules", icon: GraduationCap },
];

const isGovernanceRoute = computed(() => route.path.startsWith("/admin"));

const nav = computed<NavItem[]>(() => {
  if (isGovernanceRoute.value) return adminNav;
  return studentNavGroups.flatMap((g) => g.items).map((item) =>
    item.to === "/plans" ? { ...item, badge: planLines.value.length || undefined } : item,
  );
});

const hasRail = computed(() => Boolean(route.meta.rail) && Boolean(auth.user));
const canRenderWorkspaceView = computed(
  () => Boolean(auth.user) || Boolean(route.meta.public) || Boolean(route.meta.systemOffline),
);

const sectionName = computed(() => {
  const name = String(route.name || "");
  if (name.startsWith("admin-document") || name.startsWith("admin-version")) return "知识文档";
  if (name === "admin-tasks") return "构建任务";
  if (name.startsWith("admin-message")) return "问答记录";
  if (name === "admin-feedback") return "用户反馈";
  if (name === "admin-knowledge-gaps") return "知识缺口";
  if (name === "admin-academic-rules") return "学业规则";
  if (name === "admin-overview") return "知识库质量";
  const map: Record<string, string> = {
    today: "今日学习",
    schedule: "一周安排",
    timetable: "课表",
    design: "设计系统",
    plans: "学习计划",
    "plan-detail": "计划详情",
    focus: "专注模式",
    library: "知识库",
    assistant: "AI 助手",
    "assistant-detail": "AI 助手",
    graduation: "毕业自查",
    insights: "学习记录",
    "settings-root": "设置中心",
    settings: "设置中心",
    "settings-tab": "设置中心",
    privacy: "隐私设置",
    motion: "动效演示",
  };
  return map[name] || String(route.meta.title || "校园知识服务平台");
});

const isImmersive = computed(() => Boolean(route.meta.immersive));

const dateLabel = computed(() => {
  const date = now.value;
  const weekdays = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
  return `${date.getMonth() + 1} 月 ${date.getDate()} 日 · ${weekdays[date.getDay()]}`;
});

const clockLabel = computed(() => {
  const date = now.value;
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`;
});

const weekLabel = computed(() => preferences.weekInfo.label);
const weekTargetMin = computed(() => preferences.weeklyTargetMinutes);
const mileagePct = computed(() =>
  Math.min(100, Math.round((weekMinutes.value / Math.max(1, weekTargetMin.value)) * 100)),
);
const mileageBar = computed(() => Math.max(0.02, mileagePct.value / 100));

const userInitial = computed(() => (auth.user?.display_name || "同").slice(0, 1));
let clockTimer = 0;

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

function lineCode(title: string, index: number): string {
  const head = title.includes("数学")
    ? "M"
    : title.includes("英语")
      ? "E"
      : /数据|计算机|程序|算法/.test(title)
        ? "C"
        : title.includes("物理")
          ? "P"
          : "L";
  return `${head}${String(index + 1).padStart(2, "0")}`;
}

function lineRange(plan: Plan): string {
  return `${plan.task_done} / ${plan.task_total} 项 · ${Math.round((plan.task_done / Math.max(1, plan.task_total)) * 100)}%`;
}

function isActive(to: string): boolean {
  return route.path === to || (to !== "/today" && route.path.startsWith(to));
}

function isStudentItemActive(item: StudentNavItem): boolean {
  return isNavItemActive(item, route.path);
}

function planRouteTarget(plan: Plan): string {
  const ext = plan as Plan & { server_id?: number | null; client_uuid?: string };
  if (ext.server_id != null) return `/plans/${ext.server_id}`;
  if (plan.id < 0 && ext.client_uuid) return `/plans/local:${ext.client_uuid}`;
  return `/plans/${plan.id}`;
}

function go(path: string) {
  router.push(path);
}

async function loadSideData() {
  if (!auth.user) return;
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
      planLines.value = [];
      weekMinutes.value = 0;
      return;
    }
    try {
      const localPlans = await getPlansLocal(db);
      planLines.value = localPlans
        .filter((plan) => plan.status !== "archived" && plan.status !== "completed")
        .slice(0, 3);
      const localSummary = await getSummaryLocal(db, startIso, endIso);
      weekMinutes.value = Math.round(
        localSummary.days.reduce((sum, day) => sum + day.focus_seconds, 0) / 60,
      );
    } catch {
      planLines.value = [];
      weekMinutes.value = 0;
    }
    return;
  }

  try {
    const result = await api<{ items: Plan[] }>("/plans");
    planLines.value = result.items
      .filter((plan) => plan.status !== "archived" && plan.status !== "completed")
      .slice(0, 3);
  } catch (err) {
    if (isNetworkError(err) && db) {
      const localPlans = await getPlansLocal(db);
      planLines.value = localPlans
        .filter((plan) => plan.status !== "archived" && plan.status !== "completed")
        .slice(0, 3);
    } else {
      planLines.value = [];
    }
  }
  try {
    const weekly = await api<Summary>(`/study/summary?start=${startIso}&end=${endIso}`);
    weekMinutes.value = Math.round(weekly.days.reduce((sum, day) => sum + day.focus_seconds, 0) / 60);
  } catch (err) {
    if (isNetworkError(err) && db) {
      const localSummary = await getSummaryLocal(db, startIso, endIso);
      weekMinutes.value = Math.round(
        localSummary.days.reduce((sum, day) => sum + day.focus_seconds, 0) / 60,
      );
    } else {
      weekMinutes.value = 0;
    }
  }
}

async function reconnectWorkspace() {
  await auth.bootstrap();
}

/**
 * 路由接续焦点：必须挂在 Transition @enter。
 * mode="out-in" 下新页要等旧页离场才挂载，afterEach + nextTick 拿到的是旧页 DOM。
 */
function onPageEnter() {
  if (firstLoad.value) {
    firstLoad.value = false;
    return;
  }
  if (document.querySelector(".el-overlay")) return;
  const layer = document.querySelector<HTMLElement>(".palette-layer");
  if (layer && !layer.classList.contains("palette-leave-active")) return;
  const main = document.querySelector<HTMLElement>(".main");
  if (!main) return;
  const target = main.querySelector<HTMLElement>("[data-page-title]") || main;
  target.tabIndex = -1;
  target.focus({ preventScroll: true });
}

watch(
  () => route.path,
  () => {
    if (scroller.value) scroller.value.scrollTop = 0;
    if (auth.user && hasRail.value) void loadSideData();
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
  window.clearInterval(clockTimer);
  notifications.stopPolling();
});

onMounted(async () => {
  firstLoad.value = false;
  clockTimer = window.setInterval(() => (now.value = new Date()), 20000);
  await loadSideData();
  if (auth.user) {
    await focus.refresh();
    focus.startTicking();
  }
});
</script>

<template>
  <div class="shell" :class="{ 'shell--immersive': isImmersive }">
    <div class="app-window">
      <!-- 左：学习导航 -->
      <aside v-if="!isImmersive" class="nav-panel" aria-label="主导航">
        <RouterLink class="brand" to="/today">
          <span class="brand__mark">
            <GraduationCap :size="18" />
          </span>
          <span class="brand__text">
            <span class="brand__name">校园知识</span>
            <span class="brand__sub">学习服务平台</span>
          </span>
        </RouterLink>

        <div class="nav-gap" />

        <p v-if="isGovernanceRoute" class="nav-label">
          治理空间 <span class="nav-label__en">GOVERNANCE</span>
        </p>

        <nav v-if="isGovernanceRoute" class="nav-group">
          <RouterLink v-for="item in nav" :key="item.to" :to="item.to" class="nav-item" :class="{ 'is-active': isActive(item.to) }">
            <span class="nav-item__icon"><component :is="item.icon" :size="16" /></span>
            <span class="nav-item__label">{{ item.label }}</span>
          </RouterLink>
        </nav>
        <template v-else>
          <template v-for="g in studentNavGroups" :key="g.label">
            <p class="nav-label">{{ g.label }} <span class="nav-label__en">{{ g.en }}</span></p>
            <nav class="nav-group">
              <RouterLink
                v-for="item in g.items"
                :key="item.to"
                :to="item.to"
                class="nav-item"
                :class="{
                  'is-active': isStudentItemActive(item),
                }"
              >
                <span class="nav-item__icon"><component :is="item.icon" :size="16" /></span>
                <span class="nav-item__label">{{ item.label }}</span>
                <span class="nav-item__spacer" />
                <span v-if="isStudentItemActive(item)" class="nav-item__dot" />
              </RouterLink>
            </nav>
          </template>
        </template>

        <template v-if="!isGovernanceRoute">
          <div class="nav-gap" />

          <p class="nav-label">
            我的线路 <span class="nav-label__en">LINES</span>
          </p>
          <div class="line-list">
            <RouterLink
              v-for="(plan, index) in planLines"
              :key="plan.id"
              class="line-row"
              :to="planRouteTarget(plan)"
            >
              <span class="line-code">{{ lineCode(plan.title, index) }}</span>
              <span class="line-info">
                <span class="line-name">{{ plan.title }}</span>
                <span class="line-range">{{ lineRange(plan) }}</span>
              </span>
              <span class="line-pct">{{ Math.round((plan.task_done / Math.max(1, plan.task_total)) * 100) }}%</span>
            </RouterLink>
            <p v-if="!planLines.length" class="rail-note">还没有线路，先建一个学习计划。</p>
          </div>

          <div class="nav-spacer" />

          <RouterLink class="mileage" to="/settings/study" style="text-decoration: none; color: inherit;">
            <div class="mileage__head"><span>本周专注目标</span><span class="mileage__pct">{{ weekMinutes }} / {{ weekTargetMin }} 分钟</span></div>
            <div class="mileage__head"><span>待办事项</span><span class="mileage__pct">{{ planLines.length }}</span></div>
            <div class="mileage__head"><span>完成比例</span><span class="mileage__pct">{{ mileagePct }}%</span></div>
            <div class="mileage__track"><span class="mileage__bar" :style="{ transform: `scaleX(${mileageBar})` }" /></div>
          </RouterLink>
        </template>

        <div v-if="isGovernanceRoute" class="nav-spacer" />

        <RouterLink
          class="nav-item nav-quiet"
          :class="{
            'is-active': route.path.startsWith('/settings'),
          }"
          to="/settings"
        >
          <span class="nav-item__icon"><Settings :size="16" /></span>
          <span class="nav-item__label">设置</span>
          <span class="nav-item__spacer" />
        </RouterLink>

        <div class="account">
          <span class="avatar">{{ userInitial }}</span>
          <span class="account__text">
            <span class="account__name">{{ auth.user?.display_name || "本地工作区" }}</span>
            <span class="account__meta">
              {{ auth.user?.department || auth.school }}<template v-if="auth.user?.grade"> · {{ auth.user.grade }}</template>
            </span>
          </span>
        </div>
      </aside>

      <!-- 右：可注入的侧栏（Today 页通过 Teleport 注入；始终保留节点，避免切页瞬间目标丢失） -->
      <aside id="app-rail" class="rail" :class="{ 'rail--off': !hasRail }" aria-label="今日侧栏" />

      <!-- 中：工作区 -->
      <section class="workarea">
        <main class="main">
          <header v-if="!isImmersive" class="topbar">
            <div class="topbar__title">
              <h1 data-page-title tabindex="-1">{{ sectionName }}</h1>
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
                <span v-if="auth.isDemo" class="demo-chip">示例库</span>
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
              <span class="pill">
                <span class="live-dot" />
                <span class="pill__label">LIVE</span>
                <span class="pill__time">{{ clockLabel }}</span>
              </span>
              <button class="searchbox" type="button" aria-label="打开命令面板" @click="palette?.openPalette()">
                <Search :size="13" />
                <span class="searchbox__text">搜索课程、站台或笔记</span>
                <kbd class="kbd">⌘K</kbd>
              </button>
              <button
                class="icon-pill"
                type="button"
                :aria-label="theme.resolved.value === 'dark' ? '切换到浅色' : '切换到深色'"
                @click="theme.toggleTheme()"
              >
                <Sun v-if="theme.resolved.value === 'dark'" :size="14" />
                <Moon v-else :size="14" />
              </button>
              <NotificationBell />
              <button class="icon-pill icon-pill--accent" type="button" aria-label="AI 助手" @click="go('/assistant')">
                <Sparkles :size="15" />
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
                <Transition :name="route.meta.immersive ? 'm-page-flat' : 'm-page'" mode="out-in" @enter="onPageEnter">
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
    </div>

    <CommandPalette ref="palette" />
    <NotificationDrawer />
    <SyncConflictDrawer v-if="auth.user" />
    <Transition name="m-veil">
      <FocusBar v-if="auth.user && focus.isActive && route.name !== 'focus'" />
    </Transition>
  </div>
</template>

<style scoped>
.session-expired-banner {
  margin: 0 20px 10px;
  padding: 10px 14px;
  border-radius: 10px;
  border: 1px solid rgba(245, 158, 11, 0.35);
  background: rgba(245, 158, 11, 0.12);
  color: var(--v4-ink);
  font-size: 12.5px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.demo-chip {
  margin-left: 4px;
  padding: 1px 6px;
  border-radius: 99px;
  border: 1px solid var(--v4-accent-line);
  background: var(--v4-accent-soft);
  color: var(--v4-accent);
  font-size: 8.5px;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.account__out {
  width: 24px;
  height: 24px;
  flex: 0 0 24px;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--v4-ink-muted);
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.account__out:hover {
  background: rgba(255, 255, 255, 0.6);
  color: var(--color-danger);
}

.nav-panel {
  order: 1;
}

.workarea {
  order: 2;
}

.rail {
  order: 3;
}

.shell--immersive {
  padding: 0;
}

.shell--immersive .app-window {
  height: calc(100vh - var(--desktop-titlebar-h, 0px));
  min-height: calc(100vh - var(--desktop-titlebar-h, 0px));
  padding: 0;
  gap: 0;
  border-radius: 0;
  border: 0;
  background: #0b1a29;
  box-shadow: none;
  backdrop-filter: none;
  -webkit-backdrop-filter: none;
}

.shell--immersive .app-window::before {
  display: none;
}

.shell--immersive .workarea,
.shell--immersive .main,
.shell--immersive .main__scroll {
  border-radius: 0;
}

@media (max-width: 900px) {
  .nav-panel {
    order: 0;
  }

  .workarea {
    order: 1;
  }

  .rail {
    order: 2;
  }
}
.session-empty-state {
  margin: 40px auto;
  max-width: 480px;
  padding: 24px 20px;
  border-radius: 12px;
  border: 1px solid var(--color-divider);
  background: var(--v4-surface, rgba(255, 255, 255, 0.72));
  text-align: center;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  font-size: 13.5px;
  color: var(--v4-ink-muted);
}
.sync-pill {
  cursor: pointer;
}
.sync-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #10b981;
}
.sync-dot--offline,
.sync-dot--paused_auth {
  background: #f59e0b;
}
.sync-dot--syncing {
  background: #3b82f6;
}
.sync-dot--error {
  background: #ef4444;
}
.conflict-badge {
  margin-left: 4px;
  min-width: 16px;
  height: 16px;
  padding: 0 4px;
  border-radius: 99px;
  background: #ef4444;
  color: #fff;
  font-size: 10px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
</style>

<style scoped>
:root[data-theme="dark"] .account__out:hover {
  background: rgba(255, 255, 255, 0.06);
  color: #f08b83;
}
</style>
