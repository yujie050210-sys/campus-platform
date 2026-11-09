import { describe, expect, it } from "vitest";
import { demoReaderDoc, loadReaderDoc, demoGaps, demoSchools, demoVersionChanges } from "./reader";

describe("reader mock", () => {
  it("reader doc has sections and at least one hit paragraph", () => {
    expect(demoReaderDoc.sections.length).toBeGreaterThan(0);
    expect(demoReaderDoc.sections.some((s) => s.paragraphs.some((p) => p.hit))).toBe(true);
  });
  it("loadReaderDoc returns stable clone", async () => {
    expect(await loadReaderDoc(1)).toEqual(demoReaderDoc);
  });
  it("gaps/schools/versionChanges shapes", () => {
    expect(demoGaps.length).toBeGreaterThan(0);
    expect(demoSchools.length).toBeGreaterThanOrEqual(2);
    expect(demoVersionChanges.every((c) => c.field && c.old !== undefined && c.new !== undefined)).toBe(true);
  });
});