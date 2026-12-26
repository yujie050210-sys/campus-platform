import type { Component } from "vue";
import {
  Map,
  BarChart3,
  BookOpen,
  CalendarCheck2,
  CalendarDays,
  ListChecks,
  MessageSquare,
  Settings,
} from "lucide-vue-next";

export type NavItem = {
  label: string;
  to: string;
  icon: Component;
  matchPrefixes?: string[];
  /** 壳层里覆盖 data-testid（对话项随项目改写 to）。 */
  testId?: string;
};

export interface SubnavTab {
  label: string;
  to: string;
  matchPrefixes?: string[];
  excludePrefixes?: string[];
}

export interface SubnavCluster {
  id: "today" | "library" | "timetable";
  matchPrefixes: string[];
  tabs: SubnavTab[];
}

/**
 * F02-02 左栏 IA（Folio 轻玻璃壳层）：
 * - 胶囊导航（次级入口）：对话 · 知识库 · 任务 · 校园 · 设置
 * - 「更多」保留既有功能页：今日 · 课表 · 记录（不删功能）
 * 路由本身不变；对话项的 to 在壳层里按当前项目改写为 /p/:projectId。
 */
export const PRIMARY_RAIL_ITEMS: NavItem[] = [
  {
    label: "对话",
    to: "/assistant",
    icon: MessageSquare,
    matchPrefixes: ["/assistant", "/p"],
  },
  {
    label: "知识库",
    to: "/library",
    icon: BookOpen,
    matchPrefixes: ["/library", "/admin"],
  },
  { label: "任务", to: "/plans", icon: ListChecks, matchPrefixes: ["/plans"] },
  { label: "校园", to: "/campus", icon: Map },
  {
    label: "设置",
    to: "/settings",
    icon: Settings,
    matchPrefixes: ["/settings", "/account/privacy"],
  },
];

/** 既有功能页入口（不带胶囊）：今日 · 课表 · 记录。 */
export const MORE_NAV_ITEMS: NavItem[] = [
  {
    label: "今日",
    to: "/today",
    icon: CalendarCheck2,
    matchPrefixes: ["/today", "/focus", "/onboarding"],
  },
  {
    label: "课表",
    to: "/timetable",
    icon: CalendarDays,
    matchPrefixes: ["/timetable", "/schedule", "/graduation"],
  },
  { label: "记录", to: "/insights", icon: BarChart3, matchPrefixes: ["/insights"] },
];

/** 兼容旧引用：分组内容与胶囊导航一致。 */
export const studentNavGroups: { label: string; en: string; items: NavItem[] }[] = [
  {
    label: "工作台",
    en: "WORKSPACE",
    items: PRIMARY_RAIL_ITEMS,
  },
];

export const WORKSPACE_SUBNAV_CLUSTERS: SubnavCluster[] = [
  {
    id: "today",
    matchPrefixes: ["/today", "/plans"],
    tabs: [
      { label: "今日", to: "/today", matchPrefixes: ["/today"] },
      { label: "学习计划", to: "/plans", matchPrefixes: ["/plans"] },
      { label: "专注模式", to: "/focus", matchPrefixes: ["/focus"] },
    ],
  },
  {
    id: "library",
    matchPrefixes: ["/library", "/admin"],
    tabs: [
      {
        label: "资料",
        to: "/library",
        matchPrefixes: ["/library"],
        excludePrefixes: ["/library/govern", "/library/quality"],
      },
      {
        label: "治理",
        to: "/library/govern",
        matchPrefixes: [
          "/library/govern",
          "/admin/documents",
          "/admin/versions",
          "/admin/tasks",
          "/admin/academic-rules",
          "/admin/messages",
        ],
      },
      {
        label: "质量",
        to: "/library/quality",
        matchPrefixes: [
          "/library/quality",
          "/admin/overview",
          "/admin/knowledge-gaps",
          "/admin/feedback",
        ],
      },
    ],
  },
  {
    id: "timetable",
    matchPrefixes: ["/timetable", "/schedule", "/graduation"],
    tabs: [
      { label: "课表", to: "/timetable", matchPrefixes: ["/timetable"] },
      { label: "本周安排", to: "/schedule", matchPrefixes: ["/schedule"] },
      { label: "毕业自查", to: "/graduation", matchPrefixes: ["/graduation"] },
    ],
  },
];

export function matchesPathPrefix(path: string, prefix: string): boolean {
  return path === prefix || path.startsWith(`${prefix}/`);
}

export function isNavItemActive(item: NavItem, currentPath: string): boolean {
  const prefixes = item.matchPrefixes && item.matchPrefixes.length > 0 ? item.matchPrefixes : [item.to];
  return prefixes.some((prefix) => matchesPathPrefix(currentPath, prefix));
}

export function isSubnavTabActive(tab: SubnavTab, currentPath: string): boolean {
  if (tab.excludePrefixes?.some((prefix) => matchesPathPrefix(currentPath, prefix))) {
    return false;
  }
  const prefixes = tab.matchPrefixes && tab.matchPrefixes.length > 0 ? tab.matchPrefixes : [tab.to];
  return prefixes.some((prefix) => matchesPathPrefix(currentPath, prefix));
}
