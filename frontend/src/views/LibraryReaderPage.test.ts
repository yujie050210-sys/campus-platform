import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import { createRouter, createMemoryHistory } from "vue-router";
import LibraryReaderPage from "./LibraryReaderPage.vue";
import CitationPopover from "../components/v3/CitationPopover.vue";
import VersionDiffCard from "../components/v3/VersionDiffCard.vue";

const router = createRouter({ history: createMemoryHistory(), routes: [{ path: "/library/:docId", name: "library-doc", component: LibraryReaderPage }] });

describe("LibraryReaderPage", () => {
  it("renders doc and opens citation on hit paragraph click", async () => {
    router.push("/library/1"); await router.isReady();
    const w = mount(LibraryReaderPage, { global: { plugins: [router], stubs: { Teleport: true } } });
    await new Promise((r) => setTimeout(r, 0));
    expect(w.text()).toContain("学籍管理规定");
    expect(w.text()).toContain("目录");
    expect(w.findAll('a[href^="#"]')).toHaveLength(2);
    await w.find("[data-hit]").trigger("click");
    expect(w.text()).toContain("生效");

    // CiteChip already renders "生效" before the click, so the line above is not proof
    // the popover mounted: assert the popover itself and its fields.
    expect(w.find('[aria-label="关闭引用"]').exists()).toBe(true);
    const popover = w.findComponent(CitationPopover);
    expect(popover.exists()).toBe(true);
    expect(popover.text()).toContain("重庆文理学院本科生学籍管理规定");
    expect(popover.text()).toContain("v1 · 2023-09-01 生效");

    await w.find('[aria-label="关闭引用"]').trigger("click");
    expect(w.find('[aria-label="关闭引用"]').exists()).toBe(false);
    expect(w.findComponent(CitationPopover).exists()).toBe(false);
  });

  it("toggles the version diff card", async () => {
    router.push("/library/1"); await router.isReady();
    const w = mount(LibraryReaderPage, { global: { plugins: [router], stubs: { Teleport: true } } });
    await new Promise((r) => setTimeout(r, 0));
    const toggle = w.findAll("button").find((b) => b.text() === "版本差异");
    expect(toggle).toBeDefined();
    expect(toggle!.attributes("style")).toContain("var(--v3-cite-bg)");
    expect(w.findComponent(VersionDiffCard).exists()).toBe(false);
    await toggle!.trigger("click");
    const diff = w.findComponent(VersionDiffCard);
    expect(diff.exists()).toBe(true);
    expect(diff.text()).toContain("版本差异 v0 → v1");
    await toggle!.trigger("click");
    expect(w.findComponent(VersionDiffCard).exists()).toBe(false);
  });
});
