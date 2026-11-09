import type { Component } from "vue";
import { CalendarCheck2, CalendarRange, ListChecks, BookOpen, Sparkles, GraduationCap, Target, Stamp, MessagesSquare, LineChart } from "lucide-vue-next";
export type NavItem = { label: string; to: string; icon: Component };
export const studentNavGroups: { label: string; en: string; items: NavItem[] }[] = [
  { label: "学习", en: "SPACE", items: [
    { label: "今日学习", to: "/today", icon: CalendarCheck2 },
    { label: "一周安排", to: "/schedule", icon: CalendarRange },
    { label: "学习计划", to: "/plans", icon: ListChecks },
    { label: "知识库", to: "/library", icon: BookOpen },
    { label: "AI 助手", to: "/assistant", icon: Sparkles },
  ] },
  { label: "我的", en: "MINE", items: [
    { label: "毕业自查", to: "/graduation", icon: GraduationCap },
    { label: "成长赛道", to: "/track", icon: Target },
    { label: "校园办事", to: "/services", icon: Stamp },
    { label: "学习社区", to: "/community", icon: MessagesSquare },
    { label: "学习记录", to: "/insights", icon: LineChart },
  ] },
];