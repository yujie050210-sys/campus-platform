import type { Component } from "vue";
import {
  BookOpen,
  CalendarCheck2,
  CalendarDays,
  ListChecks,
  MessagesSquare,
  Sparkles,
  Target,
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
}

export interface SubnavCluster {
  id: "today" | "academic";
  matchPrefixes: string[];
  tabs: SubnavTab[];
}

export const studentNavGroups: { label: string; en: string; items: NavItem[] }[] = [
  {
    label: "学习",
    en: "SPACE",
    items: [
      {
        label: "日程待办",
        to: "/today",
        icon: CalendarCheck2,
        matchPrefixes: ["/today", "/schedule", "/insights", "/focus"],
      },
      { label: "学习计划", to: "/plans", icon: ListChecks, matchPrefixes: ["/plans"] },
      {
        label: "学业中心",
        to: "/timetable",
        icon: CalendarDays,
        matchPrefixes: ["/timetable", "/graduation"],
      },
      { label: "知识库", to: "/library", icon: BookOpen, matchPrefixes: ["/library"] },
      { label: "AI 助手", to: "/assistant", icon: Sparkles, matchPrefixes: ["/assistant"] },
    ],
  },
  {
    label: "我的",
    en: "MINE",
    items: [
      { label: "成长赛道", to: "/track", icon: Target, matchPrefixes: ["/track"] },
      { label: "学习社区", to: "/community", icon: MessagesSquare, matchPrefixes: ["/community"] },
    ],
  },
];

export const WORKSPACE_SUBNAV_CLUSTERS: SubnavCluster[] = [
  {
    id: "today",
    matchPrefixes: ["/today", "/schedule", "/insights"],
    tabs: [
      { label: "今日学习", to: "/today", matchPrefixes: ["/today"] },
      { label: "一周安排", to: "/schedule", matchPrefixes: ["/schedule"] },
      { label: "学习记录", to: "/insights", matchPrefixes: ["/insights"] },
    ],
  },
  {
    id: "academic",
    matchPrefixes: ["/timetable", "/graduation"],
    tabs: [
      { label: "课表", to: "/timetable", matchPrefixes: ["/timetable"] },
      { label: "成绩与毕业自查", to: "/graduation", matchPrefixes: ["/graduation"] },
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
