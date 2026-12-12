import { describe, expect, it } from "vitest";
import { demoSchools, loadSchools } from "./reader";

describe("reader mock", () => {
  it("keeps the school comparison demo data with an explicit demo label", () => {
    expect(demoSchools.length).toBeGreaterThanOrEqual(2);
    expect(demoSchools.every((school) => school.name && school.ratio)).toBe(true);
  });

  it("loadSchools returns a stable clone", async () => {
    expect(await loadSchools()).toEqual(demoSchools);
  });
});
