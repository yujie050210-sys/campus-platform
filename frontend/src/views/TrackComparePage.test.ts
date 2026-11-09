import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import TrackComparePage from "./TrackComparePage.vue";

describe("TrackComparePage", () => {
  it("renders all schools side by side", async () => {
    const w = mount(TrackComparePage);
    await new Promise((r) => setTimeout(r, 0));
    expect(w.text()).toContain("重庆大学");
    expect(w.text()).toContain("西南大学");
    expect(w.findAll(".cmp-col")).toHaveLength(3);
    expect(w.text()).toContain("演示模型");
  });
});
