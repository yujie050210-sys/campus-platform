import { describe, expect, it } from "vitest";
import { studentNavGroups } from "./nav";

describe("student nav IA", () => {
  it("has two groups totalling 10 items", () => {
    expect(studentNavGroups.map((g) => g.label)).toEqual(["学习", "我的"]);
    expect(studentNavGroups.flatMap((g) => g.items)).toHaveLength(10);
  });
  it("includes track/services/graduation and no mistake-book", () => {
    const tos = studentNavGroups.flatMap((g) => g.items.map((i) => i.to));
    expect(tos).toContain("/track");
    expect(tos).toContain("/services");
    expect(tos).toContain("/graduation");
    expect(studentNavGroups.flatMap((g) => g.items.map((i) => i.label))).not.toContain("错题");
  });
});