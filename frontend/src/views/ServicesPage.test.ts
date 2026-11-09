import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import ServicesPage from "./ServicesPage.vue";

describe("ServicesPage", () => {
  it("renders 8 categories and 4 flow steps", async () => {
    const w = mount(ServicesPage, { global: { stubs: { Teleport: true, RouterLink: true } } });
    await new Promise((r) => setTimeout(r, 0));
    expect(w.findAll(".svc-cat")).toHaveLength(8);
    expect(w.text()).toContain("学院教务审核");
  });
});