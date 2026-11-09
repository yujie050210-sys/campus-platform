import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import KnowledgeGapsPage from "./KnowledgeGapsPage.vue";

describe("KnowledgeGapsPage", () => {
  it("renders gap rows with question and suggestion", async () => {
    const w = mount(KnowledgeGapsPage);
    await new Promise((r) => setTimeout(r, 0));
    expect(w.text()).toContain("第二课堂怎么加分");
    expect(w.findAll(".gap-row")).toHaveLength(3);
  });
});
