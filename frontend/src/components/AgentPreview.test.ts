import { describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("../api/client", () => ({
  api: vi.fn(),
  ApiError: class ApiError extends Error {
    code = "";
    status = 0;
  },
  newIdempotencyKey: () => "test-idempotency-key",
}));

import AgentPreview from "./AgentPreview.vue";

const clarify = {
  reason: "匹配到多个可调整的待办任务，请指定要调整的任务标题",
  candidates: [
    { id: 1, title: "线性代数作业", scheduled_date: "2026-11-17" },
    { id: 2, title: "概率论作业", scheduled_date: "2026-11-18" },
  ],
};

describe("AgentPreview clarify", () => {
  it("lists every candidate without preselecting or offering a write action", () => {
    const wrapper = mount(AgentPreview, { props: { action: null, clarify } });

    expect(wrapper.findAll(".clarify-item")).toHaveLength(2);
    expect(wrapper.text()).toContain("线性代数作业");
    expect(wrapper.text()).toContain("概率论作业");
    expect(wrapper.text()).toContain(clarify.reason);
    // 候选只能点选：没有确认写入按钮，也没有任何默认选中态。
    expect(wrapper.find(".btn-primary").exists()).toBe(false);
    expect(wrapper.findAll("button")).toHaveLength(2);
    expect(wrapper.emitted("choose")).toBeUndefined();
    expect(wrapper.emitted("resolved")).toBeUndefined();
  });

  it("emits choose only for the candidate the user clicks", async () => {
    const wrapper = mount(AgentPreview, { props: { action: null, clarify } });

    await wrapper.findAll(".clarify-item button")[1].trigger("click");

    const emitted = wrapper.emitted("choose");
    expect(emitted).toHaveLength(1);
    expect(emitted?.[0][0]).toEqual(clarify.candidates[1]);
  });
});
