import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import VersionDiffCard from "./VersionDiffCard.vue";
import CitationPopover from "./CitationPopover.vue";

describe("citation & version components", () => {
  it("VersionDiffCard lists changed fields old→new", () => {
    const w = mount(VersionDiffCard, { props: { oldVersion: "v0", newVersion: "v1", changes: [{ field: "总学分", old: "150", new: "160" }] } });
    expect(w.text()).toContain("总学分");
    expect(w.text()).toContain("150");
    expect(w.text()).toContain("160");
  });
  it("CitationPopover shows source and emits close", async () => {
    const w = mount(CitationPopover, { props: { text: "毕业要求总学分不低于 160", source: "学籍管理规定", version: "v1", effectiveAt: "2023-09-01" } });
    expect(w.text()).toContain("学籍管理规定");
    expect(w.text()).toContain("2023-09-01");
    await w.find("button").trigger("click");
    expect(w.emitted("close")).toHaveLength(1);
  });
});