import type { Component } from "vue";
import {
  Map,
  BarChart3,
  BookOpen,
  CalendarCheck2,
  CalendarDays,
  Sparkles,
} from "lucide-vue-next";

export type NavItem = {
  label: string;
  to: string;
  icon: Component;
  matchPrefixes?: string[];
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
 * R9 左侧分组侧栏主导航（6 主项，另在侧栏底部固定「设置」）：
 * 今日 · 校园 · 知识库 · 助手 · 课表 · 记录
 */
export const PRIMARY_RAIL_ITEMS: NavItem[] = [
  {
    label: "今日",
    to: "/today",
    icon: CalendarCheck2,
    matchPrefixes: ["/today", "/plans", "/focus", "/onboarding"],
  },
  { label: "校园", to: "/campus", icon: Map },
  {
    label: "知识库",
    to: "/library",
    icon: BookOpen,
    matchPrefixes: ["/library", "/admin"],
  },
  {
    label: "助手",
    to: "/assistant",
    icon: Sparkles,
    matchPrefixes: ["/assistant"],
  },
  {
    label: "课表",
    to: "/timetable",
    icon: CalendarDays,
    matchPrefixes: ["/timetable", "/schedule", "/graduation"],
  },
  {
    label: "记录",
    to: "/insights",
    icon: BarChart3,
    matchPrefixes: ["/insights"],
  },
];

/** 保留分组导出以兼容外部引用，内容与左图标栏完全一致。 */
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
