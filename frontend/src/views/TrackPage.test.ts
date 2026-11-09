import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import { createRouter, createMemoryHistory } from "vue-router";
import TrackPage from "./TrackPage.vue";

const router = createRouter({
  history: createMemoryHistory(),
  routes: [
    { path: "/track", name: "track", component: TrackPage },
    { path: "/track/compare", name: "track-compare", component: { template: "<div />" } },
  ],
});

describe("TrackPage hub", () => {
  it("defaults to kaoyan and switches to cert via query", async () => {
    router.push("/track"); await router.isReady();
    const w = mount(TrackPage, { global: { plugins: [router], stubs: { Teleport: true } } });
    await new Promise((r) => setTimeout(r, 0));
    expect(w.text()).toContain("考研");
    await router.push("/track?tab=cert"); await new Promise((r) => setTimeout(r, 0));
    expect(w.text()).toContain("CET-6");
  });
});