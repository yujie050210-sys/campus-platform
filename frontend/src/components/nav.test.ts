import { describe, expect, it } from "vitest";
import {
  isNavItemActive,
  isSubnavTabActive,
  MORE_NAV_ITEMS,
  PRIMARY_RAIL_ITEMS,
  studentNavGroups,
  WORKSPACE_SUBNAV_CLUSTERS,
} from "./nav";

describe("A-edition workspace nav IA", () => {
  it("F02-02: capsule rail is 对话 / 知识库 / 任务 / 校园 / 设置; 更多 keeps 今日 / 课表 / 记录 and no retired entries", () => {
    expect(PRIMARY_RAIL_ITEMS.map((i) => ({ label: i.label, to: i.to }))).toEqual([
      { label: "对话", to: "/assistant" },
      { label: "知识库", to: "/library" },
      { label: "任务", to: "/plans" },
      { label: "校园", to: "/campus" },
      { label: "设置", to: "/settings" },
    ]);
    // 既有功能页不删：今日 / 课表 / 记录 退到「更多」入口
    expect(MORE_NAV_ITEMS.map((i) => ({ label: i.label, to: i.to }))).toEqual([
      { label: "今日", to: "/today" },
      { label: "课表", to: "/timetable" },
      { label: "记录", to: "/insights" },
    ]);

    const allItems = studentNavGroups.flatMap((g) => g.items);
    expect(allItems).toHaveLength(5);

    const chatItem = PRIMARY_RAIL_ITEMS.find((i) => i.to === "/assistant")!;
    expect(isNavItemActive(chatItem, "/assistant")).toBe(true);
    expect(isNavItemActive(chatItem, "/assistant/12")).toBe(true);
    expect(isNavItemActive(chatItem, "/p/3")).toBe(true);
    expect(isNavItemActive(chatItem, "/p/3/c/12")).toBe(true);
    expect(isNavItemActive(chatItem, "/library")).toBe(false);

    const planItem = PRIMARY_RAIL_ITEMS.find((i) => i.to === "/plans")!;
    expect(isNavItemActive(planItem, "/plans")).toBe(true);
    expect(isNavItemActive(planItem, "/plans/12")).toBe(true);

    const todayItem = MORE_NAV_ITEMS.find((i) => i.to === "/today")!;
    expect(isNavItemActive(todayItem, "/today")).toBe(true);
    // 任务已升为一级入口，不再归到「今日」
    expect(isNavItemActive(todayItem, "/plans")).toBe(false);
    expect(isNavItemActive(todayItem, "/focus")).toBe(true);
    expect(isNavItemActive(todayItem, "/onboarding")).toBe(true);

    const libItem = PRIMARY_RAIL_ITEMS.find((i) => i.to === "/library")!;
    expect(isNavItemActive(libItem, "/library")).toBe(true);
    expect(isNavItemActive(libItem, "/library/1")).toBe(true);
    expect(isNavItemActive(libItem, "/library/govern")).toBe(true);
    expect(isNavItemActive(libItem, "/library/quality")).toBe(true);
    expect(isNavItemActive(libItem, "/library/quality/eval-report")).toBe(true);
    expect(isNavItemActive(libItem, "/admin/messages")).toBe(true);

    const ttItem = MORE_NAV_ITEMS.find((i) => i.to === "/timetable")!;
    expect(isNavItemActive(ttItem, "/timetable")).toBe(true);
    expect(isNavItemActive(ttItem, "/schedule")).toBe(true);
    expect(isNavItemActive(ttItem, "/graduation")).toBe(true);
  });

  it("includes today / library / timetable subnav clusters with exclusive library tab matching", () => {
    const tos = [...PRIMARY_RAIL_ITEMS, ...MORE_NAV_ITEMS].map((i) => i.to);
    expect(tos).not.toContain("/track");
    expect(tos).not.toContain("/community");
    expect(tos).not.toContain("/services");

    expect(WORKSPACE_SUBNAV_CLUSTERS.map((c) => c.id)).toEqual(["today", "library", "timetable"]);

    const libraryCluster = WORKSPACE_SUBNAV_CLUSTERS.find((c) => c.id === "library")!;
    expect(libraryCluster.tabs.map((t) => ({ label: t.label, to: t.to }))).toEqual([
      { label: "资料", to: "/library" },
      { label: "治理", to: "/library/govern" },
      { label: "质量", to: "/library/quality" },
    ]);

    const [docsTab, governTab, qualityTab] = libraryCluster.tabs;
    expect(isSubnavTabActive(docsTab, "/library")).toBe(true);
    expect(isSubnavTabActive(docsTab, "/library/42")).toBe(true);
    expect(isSubnavTabActive(docsTab, "/library/govern")).toBe(false);
    expect(isSubnavTabActive(docsTab, "/library/quality")).toBe(false);

    expect(isSubnavTabActive(governTab, "/library/govern")).toBe(true);
    expect(isSubnavTabActive(governTab, "/admin/messages")).toBe(true);
    expect(isSubnavTabActive(governTab, "/admin/versions/9")).toBe(true);

    expect(isSubnavTabActive(qualityTab, "/library/quality")).toBe(true);
    expect(isSubnavTabActive(qualityTab, "/library/quality/eval-report")).toBe(true);

    const ttCluster = WORKSPACE_SUBNAV_CLUSTERS.find((c) => c.id === "timetable")!;
    expect(ttCluster.tabs.map((t) => t.to)).toEqual(["/timetable", "/schedule", "/graduation"]);
  });
});
