import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import GraduationPage from "./GraduationPage.vue";

describe("GraduationPage", () => {
  it("renders headline, 8 requirement rows and suggestion", async () => {
    const w = mount(GraduationPage, { global: { stubs: { Teleport: true, RouterLink: true } } });
    await new Promise((r) => setTimeout(r, 0));
    expect(w.text()).toContain("毕业");
    expect(w.findAll(".v3-table__row")).toHaveLength(8);
    expect(w.text()).toContain("3.5");
  });
});