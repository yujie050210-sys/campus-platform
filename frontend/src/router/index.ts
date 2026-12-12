import {
  createRouter,
  createWebHistory,
  type LocationQuery,
  type RouteRecordRaw,
} from "vue-router";
import { ElMessage } from "element-plus";
import { isDesktopTransportActive } from "../api/client";
import { useAuth } from "../stores/auth";
import { useNotifications } from "../stores/notifications";
import { usePreferences } from "../stores/preferences";
import { hasIndexedDB, openUserDb } from "../offline/db";
import {
  getAuthSessionGen,
  isBrowserOnline,
  isEffectiveOnline,
  readLastUser,
} from "../offline/network";

const VALID_SETTINGS_TABS = new Set([
  "profile",
  "term",
  "study",
  "ai",
  "appearance",
  "sync",
  "security",
  "about",
]);

function normalizeSettingsRedirect(to: { query: LocationQuery; hash: string }) {
  const { tab: rawTab, ...restQuery } = to.query;
  const tab =
    typeof rawTab === "string" && VALID_SETTINGS_TABS.has(rawTab)
      ? rawTab
      : "profile";
  return {
    path: `/settings/${tab}`,
    query: restQuery,
    hash: to.hash,
    replace: true,
  };
}

const routes: RouteRecordRaw[] = [
  { path: "/login", name: "login", component: () => import("../views/LoginPage.vue"), meta: { public: true, offline: true } },
  {
    path: "/motion",
    name: "motion",
    component: () => import("../views/MotionDemoPage.vue"),
    meta: { public: true, allowAuthed: true, title: "动效演示", offline: true },
  },
  {
    path: "/",
    component: () => import("../components/AppShell.vue"),
    children: [
      { path: "", redirect: "/today", meta: { offline: true } },
      {
        path: "today",
        name: "today",
        component: () => import("../views/TodayPage.vue"),
        meta: { role: "student", title: "今日学习", rail: true, offline: true },
      },
      { path: "schedule", name: "schedule", component: () => import("../views/SchedulePage.vue"), meta: { role: "student", title: "本周安排", offline: true } },
      { path: "timetable", name: "timetable", component: () => import("../views/TimetablePage.vue"), meta: { role: "student", title: "课表", offline: true } },
      { path: "plans", name: "plans", component: () => import("../views/PlansPage.vue"), meta: { role: "student", title: "学习计划", offline: true } },
      { path: "plans/:id", name: "plan-detail", component: () => import("../views/PlanDetailPage.vue"), meta: { role: "student", title: "计划详情", offline: true } },
      { path: "focus", name: "focus", component: () => import("../views/FocusPage.vue"), meta: { role: "student", title: "专注模式", immersive: true, offline: true } },
      { path: "library", name: "library", component: () => import("../views/LibraryPage.vue"), meta: { role: "student", title: "学习资料", offline: true } },
      { path: "library/:docId", name: "library-doc", component: () => import("../views/LibraryReaderPage.vue"), meta: { role: "student", title: "文档阅读", offline: true } },
      { path: "assistant", name: "assistant", component: () => import("../views/AssistantPage.vue"), meta: { role: "student", title: "AI 助手", offline: true } },
      { path: "assistant/:id", name: "assistant-detail", component: () => import("../views/AssistantPage.vue"), meta: { role: "student", title: "AI 助手", offline: true } },
      { path: "community", name: "community", component: () => import("../views/CommunityPage.vue"), meta: { role: "student", title: "学习交流" } },
      { path: "insights", name: "insights", component: () => import("../views/InsightsPage.vue"), meta: { role: "student", title: "学习记录", offline: true } },
      { path: "graduation", name: "graduation", component: () => import("../views/GraduationPage.vue"), meta: { role: "student", title: "毕业自查", rail: true, offline: true } },
      { path: "track", name: "track", component: () => import("../views/TrackPage.vue"), meta: { role: "student", title: "成长赛道", rail: false } },
      { path: "track/compare", name: "track-compare", component: () => import("../views/TrackComparePage.vue"), meta: { role: "student", title: "选校对比" } },
      // 校园办事已并入 AI 助手；保留旧链接重定向，避免书签与旧演示脚本 404
      { path: "services", redirect: "/assistant" },
      { path: "design", name: "design", component: () => import("../views/DesignSystemPage.vue"), meta: { title: "设计系统", offline: true, systemOffline: true } },
      {
        path: "settings",
        name: "settings-root",
        meta: { title: "设置中心", offline: true },
        redirect: (to) => normalizeSettingsRedirect(to),
      },
      {
        path: "settings/:tab",
        name: "settings",
        component: () => import("../views/settings/SettingsLayout.vue"),
        meta: { title: "设置中心", rail: false, offline: true },
      },
      {
        path: "account/password",
        name: "password",
        component: () => import("../views/PasswordPage.vue"),
        meta: { title: "设置" },
        beforeEnter: (to) => ({
          path: "/settings/security",
          query: { ...to.query, section: "password" },
          replace: true,
        }),
      },
      {
        path: "account/privacy",
        name: "privacy",
        component: () => import("../views/PrivacyPage.vue"),
        meta: { role: "student", title: "隐私设置" },
        beforeEnter: (to) => ({
          path: "/settings/security",
          query: { ...to.query, section: "privacy" },
          replace: true,
        }),
      },
      { path: "admin/overview", name: "admin-overview", component: () => import("../views/admin/OverviewPage.vue"), meta: { role: "admin", title: "管理概览" } },
      { path: "admin/knowledge-gaps", name: "admin-knowledge-gaps", component: () => import("../views/admin/KnowledgeGapsPage.vue"), meta: { role: "admin", title: "知识缺口" } },
      { path: "admin/academic-rules", name: "admin-academic-rules", component: () => import("../views/admin/AcademicRulesPage.vue"), meta: { role: "admin", title: "学业规则" } },
      { path: "admin/documents", name: "admin-documents", component: () => import("../views/admin/DocumentsPage.vue"), meta: { role: "admin", title: "知识文档" } },
      { path: "admin/documents/new", name: "admin-document-new", component: () => import("../views/admin/DocumentUploadPage.vue"), meta: { role: "admin", title: "上传文档" } },
      { path: "admin/documents/:id", name: "admin-document-detail", component: () => import("../views/admin/DocumentDetailPage.vue"), meta: { role: "admin", title: "文档详情" } },
      { path: "admin/documents/:id/versions/new", name: "admin-version-new", component: () => import("../views/admin/DocumentUploadPage.vue"), meta: { role: "admin", title: "上传新版本" } },
      { path: "admin/versions/:id", name: "admin-version-review", component: () => import("../views/admin/VersionReviewPage.vue"), meta: { role: "admin", title: "版本审核" } },
      { path: "admin/tasks", name: "admin-tasks", component: () => import("../views/admin/TasksPage.vue"), meta: { role: "admin", title: "构建任务" } },
      { path: "admin/messages", name: "admin-messages", component: () => import("../views/admin/AdminMessagesPage.vue"), meta: { role: "admin", title: "问答记录" } },
      { path: "admin/messages/:id", name: "admin-message-detail", component: () => import("../views/admin/AdminMessageDetailPage.vue"), meta: { role: "admin", title: "问答详情" } },
      { path: "admin/feedback", name: "admin-feedback", component: () => import("../views/admin/FeedbackPage.vue"), meta: { role: "admin", title: "用户反馈" } },
      { path: "admin/chat-reports", name: "admin-chat-reports", component: () => import("../views/admin/ChatGovernancePage.vue"), meta: { role: "admin", title: "聊天举报", mode: "reports" } },
      { path: "admin/chat-restrictions", name: "admin-chat-restrictions", component: () => import("../views/admin/ChatGovernancePage.vue"), meta: { role: "admin", title: "聊天限制", mode: "restrictions" } },
      { path: "403", name: "forbidden", component: () => import("../views/ErrorPage.vue"), props: { code: "403" }, meta: { offline: true, systemOffline: true } },
    ],
  },
  { path: "/:pathMatch(.*)*", name: "not-found", component: () => import("../views/ErrorPage.vue"), props: { code: "404" }, meta: { offline: true, systemOffline: true } },
];

export const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior(to, _from, saved) {
    if (saved) return saved;
    if (to.hash) return { el: to.hash, behavior: "smooth" };
    return { top: 0 };
  },
});

router.beforeEach(async (to, from) => {
  const auth = useAuth();
  // /motion 是无需登录的演示台：跳过 fetchMe，避免 401 在路由解析前把页面踢去登录
  if (!auth.ready && !to.meta.allowAuthed) {
    if (isDesktopTransportActive()) {
      // M4-A 桌面端：先执行纯本地凭据指纹水合（<10ms，零网络阻塞、零指纹前打开 Dexie），
      // 后台再以 2s 短超时并行验证 /auth/me 与 /auth/config（P0-03 / P1-01）。
      await auth.hydrateDesktopSession();
    } else if (!isBrowserOnline()) {
      const last = readLastUser();
      if (last && !last.expired) {
        auth.user = {
          id: last.id,
          username: last.username,
          role: last.role,
          display_name: last.display_name,
          department: last.department,
          grade: last.grade,
        };
        auth.offlineSession = true;
        if (last.role === "student" && hasIndexedDB()) {
          await openUserDb(last.id);
          const gen = getAuthSessionGen();
          void usePreferences().hydrate({
            userId: last.id,
            role: last.role,
            authGen: gen,
            offlineOnly: true,
          });
          void useNotifications().hydrateOfflineCache({
            userId: last.id,
            role: last.role,
            authGen: gen,
          });
        }
      }
      auth.ready = true;
    } else {
      // 公开配置与身份并行获取：未登录时 fetchMe 得到 401，/auth/config 仍返回
      // demo_mode，让非演示模式的首屏不展示演示账号区（B06-02 F2）。
      await Promise.all([auth.fetchMe(), auth.fetchConfig()]);
    }
  }

  if (to.meta.public) {
    if ((auth.offlineSession || !isEffectiveOnline()) && auth.user?.role === "admin" && to.name === "login") {
      return true;
    }
    // /motion 是公开的演示台，已登录用户也允许停留，不要弹回首页
    if (auth.user && !to.meta.allowAuthed) return auth.user.role === "admin" ? "/admin/overview" : "/today";
    return true;
  }
  if (!auth.user) {
    return { path: "/login", query: to.fullPath !== "/" ? { redirect: to.fullPath } : {} };
  }

  const lastMatched = to.matched[to.matched.length - 1];
  const isSystemOffline = lastMatched?.meta?.systemOffline === true;
  if (!isEffectiveOnline() && auth.user.role === "admin" && !isSystemOffline) {
    try {
      ElMessage.warning("管理端需要联网使用，请联网后重新登录");
    } catch {
      /* ignore */
    }
    return { path: "/login", query: { reason: "admin_offline" } };
  }

  const allowsOffline = lastMatched?.meta?.offline === true;
  if (!isEffectiveOnline() && !allowsOffline) {
    const title = String(to.meta.title || to.path);
    try {
      ElMessage.warning(`「${title}」需要联网使用，当前为离线模式`);
    } catch {
      /* ignore */
    }
    if (from.matched.length > 0) return false;
    return { path: "/today", query: { offline_blocked: title } };
  }

  const role = to.meta.role as string | undefined;
  if (role === "admin" && auth.user.role !== "admin") return "/403";
  if (role === "student" && auth.user.role !== "student") return "/admin/overview";
  return true;
});
