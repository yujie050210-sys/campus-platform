import { createRouter, createWebHistory } from "vue-router";
import { useAuth } from "../stores/auth";

const routes = [
  { path: "/login", name: "login", component: () => import("../views/LoginPage.vue"), meta: { public: true } },
  {
    path: "/motion",
    name: "motion",
    component: () => import("../views/MotionDemoPage.vue"),
    meta: { public: true, allowAuthed: true, title: "动效演示" },
  },
  {
    path: "/",
    component: () => import("../components/AppShell.vue"),
    children: [
      { path: "", redirect: "/today" },
      {
        path: "today",
        name: "today",
        component: () => import("../views/TodayPage.vue"),
        meta: { role: "student", title: "今日学习", rail: true },
      },
      { path: "schedule", name: "schedule", component: () => import("../views/SchedulePage.vue"), meta: { role: "student", title: "本周安排" } },
      { path: "plans", name: "plans", component: () => import("../views/PlansPage.vue"), meta: { role: "student", title: "学习计划" } },
      { path: "plans/:id", name: "plan-detail", component: () => import("../views/PlanDetailPage.vue"), meta: { role: "student", title: "计划详情" } },
      { path: "focus", name: "focus", component: () => import("../views/FocusPage.vue"), meta: { role: "student", title: "专注模式", immersive: true } },
      { path: "library", name: "library", component: () => import("../views/LibraryPage.vue"), meta: { role: "student", title: "学习资料" } },
      { path: "library/:docId", name: "library-doc", component: () => import("../views/LibraryReaderPage.vue"), meta: { role: "student", title: "文档阅读" } },
      { path: "assistant", name: "assistant", component: () => import("../views/AssistantPage.vue"), meta: { role: "student", title: "AI 助手" } },
      { path: "assistant/:id", name: "assistant-detail", component: () => import("../views/AssistantPage.vue"), meta: { role: "student", title: "AI 助手" } },
      { path: "community", name: "community", component: () => import("../views/CommunityPage.vue"), meta: { role: "student", title: "学习交流" } },
      { path: "insights", name: "insights", component: () => import("../views/InsightsPage.vue"), meta: { role: "student", title: "学习记录" } },
      { path: "graduation", name: "graduation", component: () => import("../views/GraduationPage.vue"), meta: { role: "student", title: "毕业自查", rail: true } },
      { path: "track", name: "track", component: () => import("../views/TrackPage.vue"), meta: { role: "student", title: "成长赛道", rail: false } },
      { path: "track/compare", name: "track-compare", component: () => import("../views/TrackComparePage.vue"), meta: { role: "student", title: "选校对比" } },
      { path: "services", name: "services", component: () => import("../views/ServicesPage.vue"), meta: { role: "student", title: "校园办事", rail: false } },
      { path: "design", name: "design", component: () => import("../views/DesignSystemPage.vue"), meta: { title: "设计系统" } },
      { path: "account/password", name: "password", component: () => import("../views/PasswordPage.vue"), meta: { title: "设置" } },
      { path: "account/privacy", name: "privacy", component: () => import("../views/PrivacyPage.vue"), meta: { role: "student", title: "隐私设置" } },
      { path: "admin/overview", name: "admin-overview", component: () => import("../views/admin/OverviewPage.vue"), meta: { role: "admin", title: "管理概览" } },
      { path: "admin/knowledge-gaps", name: "admin-knowledge-gaps", component: () => import("../views/admin/KnowledgeGapsPage.vue"), meta: { role: "admin", title: "知识缺口" } },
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
      { path: "403", name: "forbidden", component: () => import("../views/ErrorPage.vue"), props: { code: "403" } },
    ],
  },
  { path: "/:pathMatch(.*)*", name: "not-found", component: () => import("../views/ErrorPage.vue"), props: { code: "404" } },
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

router.beforeEach(async (to) => {
  const auth = useAuth();
  // /motion 是无需登录的演示台：跳过 fetchMe，避免 401 在路由解析前把页面踢去登录
  if (!auth.ready && !to.meta.allowAuthed) await auth.fetchMe();

  if (to.meta.public) {
    // /motion 是公开的演示台，已登录用户也允许停留，不要弹回首页
    if (auth.user && !to.meta.allowAuthed) return auth.user.role === "admin" ? "/admin/overview" : "/today";
    return true;
  }
  if (!auth.user) {
    return { path: "/login", query: to.fullPath !== "/" ? { redirect: to.fullPath } : {} };
  }
  const role = to.meta.role as string | undefined;
  if (role === "admin" && auth.user.role !== "admin") return "/403";
  if (role === "student" && auth.user.role !== "student") return "/admin/overview";
  return true;
});
