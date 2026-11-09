import { describe, expect, it } from "vitest";
import { buildSecondClassSuggestion, computeGap, pickActivities, type Activity } from "./suggestion";

const acts: Activity[] = [
  { id: "vol", name: "志愿服务", points: 2, month: "2026-11" },
  { id: "comp", name: "学科竞赛", points: 1.5, month: "2026-11" },
  { id: "lec", name: "讲座", points: 0.5, month: "2026-11" },
];

describe("suggestion rule engine (zero token)", () => {
  it("computeGap subtracts and clamps at 0", () => {
    expect(computeGap(6.5, 10)).toBe(3.5);
    expect(computeGap(12, 10)).toBe(0);
  });
  it("pickActivities greedily covers the gap with fewest picks", () => {
    expect(pickActivities(3.5, acts).map((a) => a.id)).toEqual(["vol", "comp"]);
    expect(pickActivities(0, acts)).toEqual([]);
  });
  it("buildSecondClassSuggestion composes deterministic body", () => {
    const s = buildSecondClassSuggestion(6.5, 10, acts);
    expect(s.gap).toBe(3.5);
    expect(s.body).toContain("3.5");
    expect(s.body).toContain("志愿服务");
    expect(s.picks).toHaveLength(2);
  });
});