import {
  createRouter,
  createWebHistory,
  type LocationQuery,
  type RouteRecordRaw,
} from "vue-router";
import { ElMessage } from "element-plus";
import { useAuth } from "../stores/auth";
import { isEffectiveOnline } from "../offline/network";

const VALID_SETTINGS_TABS = new Set([
  "academic", "general", "map", "library",
  "term",
  "study",
  "ai",
  "appearance",
  "sync",
  "privacy",
  "about",
]);

function normalizeSettingsRedirect(to: { query: LocationQuery; hash: string }) {
  const { tab: rawTab, ...restQuery } = to.query;
  const tab =
    typeof rawTab === "string" && VALID_SETTINGS_TABS.has(rawTab)
      ? rawTab
      : rawTab === "profile" ? "academic" : "general";
  return {
    path: `/settings/${tab}`,
    query: restQuery,
    hash: to.hash,
    replace: true,
  };
}

const initialRoot = typeof window !== 'undefined' && location.pathname === '/'
let firstNavigation = true
const routes: RouteRecordRaw[] = [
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
        meta: { title: "今日", rail: true, offline: true },
      },
      {
        path: "campus", name: "campus",
        component: () => import("../views/TodayPage.vue"),
        meta: { title: "校园地图", offline: true, immersive: true },
      },
      {
        path: "onboarding",
        name: "onboarding",
        component: () => import("../views/OnboardingPage.vue"),
        meta: { title: "首启引导", offline: true },
      },
      {
        path: "schedule",
        name: "schedule",
        component: () => import("../views/SchedulePage.vue"),
        meta: { title: "本周安排", offline: true },
      },
      {
        path: "timetable",
        name: "timetable",
        component: () => import("../views/TimetablePage.vue"),
        meta: { title: "课表", offline: true },
      },
      {
        path: "plans",
        name: "plans",
        component: () => import("../views/PlansPage.vue"),
        meta: { title: "学习计划", offline: true },
      },
      {
        path: "plans/:id",
        name: "plan-detail",
        component: () => import("../views/PlanDetailPage.vue"),
        meta: { title: "计划详情", offline: true },
      },
      {
        path: "focus",
        name: "focus",
        component: () => import("../views/FocusPage.vue"),
        meta: { title: "专注模式", immersive: true, offline: true },
      },
      {
        path: "library",
        name: "library",
        component: () => import("../views/LibraryPage.vue"),
        meta: { title: "知识库", offline: true },
      },
      {
        path: "library/govern",
        name: "library-govern",
        component: () => import("../views/library/LibraryGovernPage.vue"),
        meta: { title: "知识库 · 治理" },
      },
      {
        path: "library/quality",
        name: "library-quality",
        component: () => import("../views/library/LibraryQualityPage.vue"),
        meta: { title: "知识库 · 质量" },
      },
      {
        path: "library/quality/eval-report",
        name: "library-eval-report",
        component: () => import("../views/library/EvalReportPage.vue"),
        meta: { title: "评测报告（只读）", offline: true },
      },
      {
        path: "library/:docId",
        name: "library-doc",
        component: () => import("../views/LibraryReaderPage.vue"),
        meta: { title: "文档阅读", offline: true },
      },
      {
        path: "assistant",
        name: "assistant",
        component: () => import("../views/AssistantPage.vue"),
        meta: { title: "助手", offline: true },
      },
      {
        path: "assistant/:id",
        name: "assistant-detail",
        component: () => import("../views/AssistantPage.vue"),
        meta: { title: "助手", offline: true },
        // 旧深链按归属跳转：有项目归属时 replace 到 /p/:projectId/c/:id（透传 query/hash）；
        // 无项目、离线或读取失败时保持旧深链可用，不跳转。
        beforeEnter: async (to) => {
          const auth = useAuth();
          const id = Number(to.params.id);
          if (!auth.user || !isEffectiveOnline() || !Number.isInteger(id) || id <= 0) return true;
          const { findConversationProject } = await import("../api/projects");
          const projectId = await findConversationProject(id);
          if (projectId !== null) {
            return { path: `/p/${projectId}/c/${id}`, query: to.query, hash: to.hash, replace: true };
          }
          return true;
        },
      },
      {
        path: "p/:projectId",
        name: "project-home",
        component: () => import("../views/AssistantPage.vue"),
        meta: { title: "项目", offline: true },
      },
      {
        path: "p/:projectId/c/:id",
        name: "project-conversation",
        component: () => import("../views/AssistantPage.vue"),
        meta: { title: "项目会话", offline: true },
      },
      {
        path: "insights",
        name: "insights",
        component: () => import("../views/InsightsPage.vue"),
        meta: { title: "记录", offline: true },
      },
      {
        path: "graduation",
        name: "graduation",
        component: () => import("../views/GraduationPage.vue"),
        meta: { title: "毕业自查", rail: true, offline: true },
      },
      // 校园办事已并入助手；保留旧链接重定向，避免书签与旧演示脚本 404
      { path: "services", redirect: "/assistant" },
      {
        path: "design",
        name: "design",
        component: () => import("../views/DesignSystemPage.vue"),
        meta: { title: "设计系统", offline: true, systemOffline: true },
      },
      {
        path: "settings",
        name: "settings-root",
        meta: { title: "设置", offline: true },
        redirect: (to) => normalizeSettingsRedirect(to),
      },
      {
        path: "settings/:tab",
        name: "settings",
        component: () => import("../views/settings/SettingsLayout.vue"),
        meta: { title: "设置", rail: false, offline: true },
      },
      {
        path: "account/privacy",
        name: "privacy",
        component: () => import("../views/PrivacyPage.vue"),
        meta: { title: "隐私与数据" },
        beforeEnter: (to) => ({
          path: "/settings/privacy",
          query: to.query,
          replace: true,
        }),
      },
      // 原独立管理端全部并入「知识库 · 治理 / 质量」；旧 /admin/* 路径保留重定向（透传 query）或直达，不留死链
      {
        path: "admin/overview",
        name: "admin-overview",
        redirect: (to) => ({
          path: "/library/quality",
          query: { ...to.query },
          replace: true,
        }),
      },
      {
        path: "admin/knowledge-gaps",
        name: "admin-knowledge-gaps",
        redirect: (to) => {
          const { tab, ...rest } = to.query;
          return {
            path: "/library/quality",
            query: { ...rest, section: tab === "eval" ? "candidates" : "gaps" },
            replace: true,
          };
        },
      },
      {
        path: "admin/feedback",
        name: "admin-feedback",
        redirect: (to) => ({
          path: "/library/quality",
          query: { ...to.query, section: "feedback" },
          replace: true,
        }),
      },
      {
        path: "admin/documents",
        name: "admin-documents",
        redirect: (to) => ({
          path: "/library/govern",
          query: { ...to.query, section: "documents" },
          replace: true,
        }),
      },
      {
        path: "admin/tasks",
        name: "admin-tasks",
        redirect: (to) => ({
          path: "/library/govern",
          query: { ...to.query, section: "tasks" },
          replace: true,
        }),
      },
      {
        path: "admin/academic-rules",
        name: "admin-academic-rules",
        redirect: (to) => ({
          path: "/library/govern",
          query: { ...to.query, section: "rules" },
          replace: true,
        }),
      },
      {
        path: "admin/documents/new",
        name: "admin-document-new",
        component: () => import("../views/admin/DocumentUploadPage.vue"),
        meta: { title: "上传文档" },
      },
      {
        path: "admin/documents/:id",
        name: "admin-document-detail",
        component: () => import("../views/admin/DocumentDetailPage.vue"),
        meta: { title: "文档详情" },
      },
      {
        path: "admin/documents/:id/versions/new",
        name: "admin-version-new",
        component: () => import("../views/admin/DocumentUploadPage.vue"),
        meta: { title: "上传新版本" },
      },
      {
        path: "admin/versions/:id",
        name: "admin-version-review",
        component: () => import("../views/admin/VersionReviewPage.vue"),
        meta: { title: "版本审核" },
      },
      {
        path: "admin/messages",
        name: "admin-messages",
        component: () => import("../views/admin/AdminMessagesPage.vue"),
        meta: { title: "问答记录" },
      },
      {
        path: "admin/messages/:id",
        name: "admin-message-detail",
        component: () => import("../views/admin/AdminMessageDetailPage.vue"),
        meta: { title: "问答详情" },
      },
      {
        path: "403",
        name: "forbidden",
        component: () => import("../views/ErrorPage.vue"),
        props: { code: "403" },
        meta: { offline: true, systemOffline: true, title: "无权访问" },
      },
    ],
  },
  {
    path: "/:pathMatch(.*)*",
    name: "not-found",
    component: () => import("../views/ErrorPage.vue"),
    props: { code: "404" },
    meta: { offline: true, systemOffline: true, title: "页面不存在" },
  },
];

export const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior(to, _from, saved) {
    if (saved) return saved;
    // R7：锚点立即定位，普通模式也用 auto（不补间滚动）
    if (to.hash) return { el: to.hash, behavior: "auto" };
    return { top: 0 };
  },
});

router.beforeEach(async (to, from) => {
  const auth = useAuth();
  if (!auth.ready && !to.meta.allowAuthed) {
    await auth.bootstrap();
  }

  if (firstNavigation) {
    firstNavigation = false
    if (initialRoot && to.redirectedFrom?.path === "/" && auth.user) {
      const { useCampusPreferences } = await import("../campus/preferences")
      const { start } = useCampusPreferences()
      if (start !== "/today") return { path:start, replace:true }
      // Folio：首次打开落在当前（默认）项目对话；项目接口不可用时回退 /today
      if (isEffectiveOnline()) {
        try {
          const { listProjects } = await import("../api/projects")
          const items = await listProjects()
          const home = items.find((p) => p.is_default) ?? items[0]
          if (home) return { path:`/p/${home.id}`, replace:true }
        } catch {
          /* 旧后端 / 读取失败：回退 /today */
        }
      }
    }
  }
  if (to.name === "settings" && !VALID_SETTINGS_TABS.has(String(to.params.tab))) {
    return { path: to.params.tab === "profile" ? "/settings/academic" : "/settings/general", query:to.query, replace:true }
  }
  if (to.meta.public) {
    return true;
  }

  // 会话失效或未授权：保留工作区外壳以展示「从启动器重新打开」提示，不再跳 /login
  if (!auth.user) {
    if (!auth.sessionExpired) {
      auth.sessionExpired = true;
      if (!auth.error) {
        auth.error = "本机会话未建立或已失效，请从启动器重新打开";
      }
    }
    return true;
  }

  const lastMatched = to.matched[to.matched.length - 1];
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

  return true;
});

router.afterEach((to) => {
  if (typeof document === "undefined") return;
  const title = typeof to.meta?.title === "string" ? to.meta.title : "";
  document.title = title ? `${title} · 校园知识服务平台` : "校园知识服务平台";
});
