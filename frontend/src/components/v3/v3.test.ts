import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import SegmentGauge from "./SegmentGauge.vue";
import ComputedSuggestionCard from "./ComputedSuggestionCard.vue";

describe("v3 primitives", () => {
  it("SegmentGauge renders 8 segments with filled count", () => {
    const w = mount(SegmentGauge, { props: { value: 38, label: "复习进度", count: "14 / 36" } });
    expect(w.findAll(".v3-gauge__seg")).toHaveLength(8);
    expect(w.findAll(".v3-gauge__seg.is-on")).toHaveLength(3);
    expect(w.text()).toContain("38");
  });
  it("ComputedSuggestionCard shows body and emits action on button", async () => {
    const w = mount(ComputedSuggestionCard, { props: { body: "还差 3.5 分", button: "生成补齐计划" } });
    expect(w.text()).toContain("还差 3.5 分");
    await w.find("button").trigger("click");
    expect(w.emitted("action")).toHaveLength(1);
  });
});