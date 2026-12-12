import { describe, expect, it } from "vitest";
import { isNavItemActive, studentNavGroups, WORKSPACE_SUBNAV_CLUSTERS } from "./nav";

describe("student nav IA", () => {
  it("has two groups totalling 7 items matching Freeze v3 §2.1", () => {
    expect(studentNavGroups.map((g) => g.label)).toEqual(["学习", "我的"]);
    const allItems = studentNavGroups.flatMap((g) => g.items);
    expect(allItems).toHaveLength(7);
    expect(allItems.map((i) => ({ label: i.label, to: i.to }))).toEqual([
      { label: "日程待办", to: "/today" },
      { label: "学习计划", to: "/plans" },
      { label: "学业中心", to: "/timetable" },
      { label: "知识库", to: "/library" },
      { label: "AI 助手", to: "/assistant" },
      { label: "成长赛道", to: "/track" },
      { label: "学习社区", to: "/community" },
    ]);

    const todayItem = allItems.find((i) => i.to === "/today")!;
    expect(isNavItemActive(todayItem, "/today")).toBe(true);
    expect(isNavItemActive(todayItem, "/schedule")).toBe(true);
    expect(isNavItemActive(todayItem, "/insights")).toBe(true);
    expect(isNavItemActive(todayItem, "/focus")).toBe(true);

    const acadItem = allItems.find((i) => i.to === "/timetable")!;
    expect(isNavItemActive(acadItem, "/timetable")).toBe(true);
    expect(isNavItemActive(acadItem, "/graduation")).toBe(true);

    const trackItem = allItems.find((i) => i.to === "/track")!;
    expect(isNavItemActive(trackItem, "/track")).toBe(true);
    expect(isNavItemActive(trackItem, "/graduation")).toBe(false);
    expect(isNavItemActive(trackItem, "/insights")).toBe(false);
  });

  it("includes exact 2 subnav clusters and no retired services entry", () => {
    const tos = studentNavGroups.flatMap((g) => g.items.map((i) => i.to));
    expect(tos).toContain("/timetable");
    expect(tos).toContain("/track");
    expect(tos).not.toContain("/services");
    expect(studentNavGroups.flatMap((g) => g.items.map((i) => i.label))).not.toContain("错题");

    expect(WORKSPACE_SUBNAV_CLUSTERS.map((c) => c.id)).toEqual(["today", "academic"]);
    expect(WORKSPACE_SUBNAV_CLUSTERS[0].tabs.map((t) => t.to)).toEqual([
      "/today",
      "/schedule",
      "/insights",
    ]);
    expect(WORKSPACE_SUBNAV_CLUSTERS[1].tabs.map((t) => t.to)).toEqual([
      "/timetable",
      "/graduation",
    ]);
  });
});
