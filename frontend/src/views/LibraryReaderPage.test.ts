import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import { createRouter, createMemoryHistory } from "vue-router";
import LibraryReaderPage from "./LibraryReaderPage.vue";

const router = createRouter({ history: createMemoryHistory(), routes: [{ path: "/library/:docId", name: "library-doc", component: LibraryReaderPage }] });

describe("LibraryReaderPage", () => {
  it("renders doc and opens citation on hit paragraph click", async () => {
    router.push("/library/1"); await router.isReady();
    const w = mount(LibraryReaderPage, { global: { plugins: [router], stubs: { Teleport: true } } });
    await new Promise((r) => setTimeout(r, 0));
    expect(w.text()).toContain("学籍管理规定");
    await w.find("[data-hit]").trigger("click");
    expect(w.text()).toContain("生效");
  });
});
