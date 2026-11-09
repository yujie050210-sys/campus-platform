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
  CalendarRange,
  ClipboardList,
  Command,
  GraduationCap,
  Languages,
  LineChart,
  ListChecks,
  LogOut,
  MessagesSquare,
  Moon,
  NotebookPen,
  Search,
  Settings,
  Sparkles,
  Sun,
} from "lucide-vue-next";
import { api } from "../api/client";
import type { Plan, Summary } from "../api/types";
import { useAuth } from "../stores/auth";
import { useFocus } from "../stores/focus";
import { useTheme } from "../stores/theme";
import FocusBar from "./FocusBar.vue";
import CommandPalette from "./CommandPalette.vue";
import { studentNavGroups } from "./nav";

const auth = useAuth();
const focus = useFocus();
const theme = useTheme();
const route = useRoute();
const router = useRouter();
const palette = ref<InstanceType<typeof CommandPalette> | null>(null);
const firstLoad = ref(true);
const now = ref(new Date());
const weekMinutes = ref(0);
const planLines = ref<Plan[]>([]);
const scroller = ref<HTMLElement | null>(null);

const WEEK_TARGET_MIN = 150;

interface NavItem {
  label: string;
  to: string;
  icon: Component;
  badge?: number;
}

const adminNav: NavItem[] = [
  { label: "管理概览", to: "/admin/overview", icon: CalendarCheck2 },
  { label: "知识文档", to: "/admin/documents", icon: BookOpen },
  { label: "构建任务", to: "/admin/tasks", icon: ListChecks },
  { label: "知识缺口", to: "/admin/knowledge-gaps", icon: ClipboardList },
  { label: "问答记录", to: "/admin/messages", icon: MessagesSquare },
  { label: "用户反馈", to: "/admin/feedback", icon: Bell },
  { label: "聊天治理", to: "/admin/chat-reports", icon: LineChart },
];

const quickActions = [
  { label: "笔记", to: "/library", icon: NotebookPen },
  { label: "词典", to: "/assistant", icon: Languages },
  { label: "课表", to: "/schedule", icon: CalendarRange },
];

const nav = computed<NavItem[]>(() => {
  if (auth.isAdmin) return adminNav;
  return studentNavGroups.flatMap((g) => g.items).map((item) =>
    item.to === "/plans" ? { ...item, badge: planLines.value.length || undefined } : item,
  );
});

const hasRail = computed(() => Boolean(route.meta.rail) && auth.isStudent);

const sectionName = computed(() => {
  const name = String(route.name || "");
  if (auth.isAdmin) {
    if (name.startsWith("admin-document") || name.startsWith("admin-version")) return "知识文档";
    if (name === "admin-tasks") return "构建任务";
    if (name.startsWith("admin-message")) return "问答记录";
    if (name === "admin-feedback") return "用户反馈";
    if (name.startsWith("admin-chat")) return "聊天治理";
    if (name === "admin-knowledge-gaps") return "知识缺口";
    if (name === "password") return "设置";
    return "管理概览";
  }
  const map: Record<string, string> = {
    today: "今日学习",
    schedule: "一周安排",
    design: "设计系统",
    plans: "学习计划",
    "plan-detail": "计划详情",
    focus: "专注模式",
    library: "知识库",
    assistant: "AI 助手",
    "assistant-detail": "AI 助手",
    community: "学习社区",
    insights: "学习记录",
    password: "设置",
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

const weekLabel = computed(() => {
  const date = now.value;
  const year = date.getMonth() >= 7 ? date.getFullYear() : date.getFullYear() - 1;
  const start = new Date(year, 8, 1);
  const weeks = Math.floor((date.getTime() - start.getTime()) / 604800000) + 1;
  return `第 ${Math.max(1, weeks)} 周`;
});

const mileagePct = computed(() => Math.min(100, Math.round((weekMinutes.value / WEEK_TARGET_MIN) * 100)));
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

function go(path: string) {
  router.push(path);
}

async function loadSideData() {
  if (!auth.isStudent) return;
  try {
    const result = await api<{ items: Plan[] }>("/plans");
    planLines.value = result.items
      .filter((plan) => plan.status !== "archived" && plan.status !== "completed")
      .slice(0, 3);
  } catch {
    planLines.value = [];
  }
  try {
    const now = new Date();
    const shift = (now.getDay() + 6) % 7;
    const monday = new Date(now);
    monday.setDate(now.getDate() - shift);
    const sunday = new Date(monday);
    sunday.setDate(monday.getDate() + 6);
    const iso = (date: Date) => {
      const offset = date.getTimezoneOffset() * 60000;
      return new Date(date.getTime() - offset).toISOString().slice(0, 10);
    };
    const weekly = await api<Summary>(`/study/summary?start=${iso(monday)}&end=${iso(sunday)}`);
    weekMinutes.value = Math.round(weekly.days.reduce((sum, day) => sum + day.focus_seconds, 0) / 60);
  } catch {
    weekMinutes.value = 0;
  }
}

async function logout() {
  await auth.logout();
  router.push("/login");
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
    if (auth.isStudent && hasRail.value) void loadSideData();
  },
);

onBeforeUnmount(() => window.clearInterval(clockTimer));

onMounted(async () => {
  firstLoad.value = false;
  clockTimer = window.setInterval(() => (now.value = new Date()), 20000);
  await loadSideData();
  if (auth.isStudent) {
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
        <RouterLink class="brand" :to="auth.isAdmin ? '/admin/overview' : '/today'">
          <span class="brand__mark">
            <GraduationCap :size="18" />
          </span>
          <span class="brand__text">
            <span class="brand__name">校园知识</span>
            <span class="brand__sub">学习服务平台</span>
          </span>
        </RouterLink>

        <div class="nav-gap" />

        <p v-if="auth.isAdmin" class="nav-label">
          治理空间 <span class="nav-label__en">GOVERNANCE</span>
        </p>

        <nav v-if="auth.isAdmin" class="nav-group">
          <RouterLink v-for="item in nav" :key="item.to" :to="item.to" class="nav-item" :class="{ 'is-active': isActive(item.to) }">
            <span class="nav-item__icon"><component :is="item.icon" :size="16" /></span>
            <span class="nav-item__label">{{ item.label }}</span>
          </RouterLink>
        </nav>
        <template v-else>
          <template v-for="g in studentNavGroups" :key="g.label">
            <p class="nav-label">{{ g.label }} <span class="nav-label__en">{{ g.en }}</span></p>
            <nav class="nav-group">
              <RouterLink v-for="item in g.items" :key="item.to" :to="item.to" class="nav-item" :class="{ 'is-active': isActive(item.to) }">
                <span class="nav-item__icon"><component :is="item.icon" :size="16" /></span>
                <span class="nav-item__label">{{ item.label }}</span>
                <span class="nav-item__spacer" />
                <span v-if="isActive(item.to)" class="nav-item__dot" />
              </RouterLink>
            </nav>
          </template>
        </template>

        <template v-if="!auth.isAdmin">
          <div class="quick-grid">
            <button
              v-for="action in quickActions"
              :key="action.label"
              class="quick-btn"
              type="button"
              @click="go(action.to)"
            >
              <span class="quick-btn__box"><component :is="action.icon" :size="14" /></span>
              {{ action.label }}
            </button>
          </div>

          <div class="nav-gap" />

          <p class="nav-label">
            我的线路 <span class="nav-label__en">LINES</span>
          </p>
          <div class="line-list">
            <RouterLink
              v-for="(plan, index) in planLines"
              :key="plan.id"
              class="line-row"
              :to="`/plans/${plan.id}`"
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

          <div class="mileage">
            <div class="mileage__head"><span>本周专注</span><span class="mileage__pct">{{ weekMinutes }} min</span></div>
            <div class="mileage__head"><span>待办事项</span><span class="mileage__pct">{{ planLines.length }}</span></div>
            <div class="mileage__head"><span>学期进度</span><span class="mileage__pct">{{ mileagePct }}%</span></div>
            <div class="mileage__track"><span class="mileage__bar" :style="{ transform: `scaleX(${mileageBar})` }" /></div>
          </div>
        </template>

        <div v-if="auth.isAdmin" class="nav-spacer" />

        <RouterLink class="nav-item nav-quiet" to="/account/password">
          <span class="nav-item__icon"><Settings :size="16" /></span>
          <span class="nav-item__label">设置与帮助</span>
        </RouterLink>

        <div class="account">
          <span class="avatar">{{ userInitial }}</span>
          <span class="account__text">
            <span class="account__name">{{ auth.user?.display_name || "未登录" }}</span>
            <span class="account__meta">
              {{ auth.user?.department || "" }} · {{ auth.user?.grade || auth.user?.role }}
            </span>
          </span>
          <button class="account__out" type="button" aria-label="退出登录" @click="logout">
            <LogOut :size="13" />
          </button>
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
                <strong>{{ weekLabel }}</strong>
                <span v-if="auth.demoMode" class="demo-chip">演示模型</span>
              </div>
            </div>
            <div class="topbar__tools">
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
              <button class="icon-pill" type="button" aria-label="消息通知" @click="go('/community')">
                <Bell :size="14" />
              </button>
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

          <div ref="scroller" class="main__scroll">
            <RouterView v-slot="{ Component }">
              <Transition :name="route.meta.immersive ? 'm-page-flat' : 'm-page'" mode="out-in" @enter="onPageEnter">
                <component :is="Component" />
              </Transition>
            </RouterView>
          </div>
        </main>
      </section>
    </div>

    <CommandPalette ref="palette" />
    <Transition name="m-veil">
      <FocusBar v-if="auth.isStudent && focus.isActive && route.name !== 'focus'" />
    </Transition>
  </div>
</template>

<style scoped>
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
  height: 100vh;
  min-height: 100vh;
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
</style>

<style scoped>
:root[data-theme="dark"] .account__out:hover {
  background: rgba(255, 255, 255, 0.06);
  color: #f08b83;
}
</style>
