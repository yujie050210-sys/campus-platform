import { beforeEach, describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";
import { createRouter, createMemoryHistory } from "vue-router";
import TrackPage from "./TrackPage.vue";
import { fetchOverview, type TrackOverview } from "../api/tracks";

vi.mock("../api/tracks", () => ({
  fetchSchools: vi.fn(),
  fetchOverview: vi.fn(),
}));

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

// 合成测试数据
const syntheticOverview: TrackOverview = {
  done: 7,
  total: 9,
  progress: 78,
  heat: [0, 1, 2, 3, 0, 1, 2],
  streak: 5,
};

const router = createRouter({
  history: createMemoryHistory(),
  routes: [
    { path: "/track", name: "track", component: TrackPage },
    { path: "/track/compare", name: "track-compare", component: { template: "<div />" } },
  ],
});

describe("TrackPage hub", () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    vi.mocked(fetchOverview).mockResolvedValue(syntheticOverview);
    await router.push("/track");
    await router.isReady();
  });

  it("defaults to kaoyan and switches to cert via query", async () => {
    await router.push("/track"); await router.isReady();
    const w = mount(TrackPage, { global: { plugins: [router], stubs: { Teleport: true } } });
    await tick();
    expect(w.text()).toContain("考研");
    await router.push("/track?tab=cert"); await tick();
    expect(w.text()).toContain("CET-6");
    w.unmount();
  });

  it("overlays real overview metrics across all three panels and counts static/live badges per tab", async () => {
    const w = mount(TrackPage, { global: { plugins: [router], stubs: { Teleport: true } } });

    // Tab 1: kaoyan
    await tick();
    expect(w.text()).toContain("学习总进度");
    expect(w.text()).toContain("7 / 9 任务完成");
    expect(w.text()).toContain("78%");
    expect(w.text()).not.toContain("14 / 36");
    const kaoyanStatic = w.findAll('[data-demo-scope="static"]').length;
    const kaoyanLive = w.findAll('[data-demo-scope="live"]').length;
    expect(kaoyanStatic).toBe(3);
    expect(kaoyanLive).toBe(0);
    expect(w.findAll('.v3-gauge [data-demo-scope]')).toHaveLength(0);

    // Tab 2: competition
    await router.push("/track?tab=competition");
    await tick();
    expect(w.text()).toContain("学习总进度");
    expect(w.text()).toContain("7 / 9 任务完成");
    expect(w.text()).not.toContain("5 / 12");
    const compStatic = w.findAll('[data-demo-scope="static"]').length;
    const compLive = w.findAll('[data-demo-scope="live"]').length;
    expect(compStatic).toBe(3);
    expect(compLive).toBe(0);
    expect(w.findAll('.v3-gauge [data-demo-scope]')).toHaveLength(0);

    // Tab 3: cert
    await router.push("/track?tab=cert");
    await tick();
    expect(w.text()).toContain("学习总进度");
    expect(w.text()).toContain("7 / 9 任务完成");
    expect(w.text()).not.toContain("18 / 30");
    expect(w.text()).not.toContain("天计划");
    expect(w.text()).toContain("连续 5 天");
    expect(w.findAll('[data-testid="cert-heat-cell"]')).toHaveLength(7);
    const certStatic = w.findAll('[data-demo-scope="static"]').length;
    const certLive = w.findAll('[data-demo-scope="live"]').length;
    expect(certStatic).toBe(3);
    expect(certLive).toBe(0);
    expect(w.findAll('.v3-gauge [data-demo-scope]')).toHaveLength(0);
    expect(w.findAll('[data-testid="cert-heat-row"] [data-demo-scope]')).toHaveLength(0);

    // 三 tab 合计校验
    expect(kaoyanStatic + compStatic + certStatic).toBe(9);
    expect(kaoyanLive + compLive + certLive).toBe(0);

    w.unmount();
  });

  it("falls back to mock metrics with live demo badges when overview fails or is loading", async () => {
    // 失败降级
    vi.mocked(fetchOverview).mockRejectedValue(new Error("overview unavailable"));
    const w = mount(TrackPage, { global: { plugins: [router], stubs: { Teleport: true } } });

    await tick();
    expect(w.text()).toContain("14 / 36 任务完成");
    const kStatic = w.findAll('[data-demo-scope="static"]').length;
    const kLive = w.findAll('[data-demo-scope="live"]').length;
    expect(kStatic).toBe(3);
    expect(kLive).toBe(1);
    expect(w.findAll('.v3-gauge [data-demo-scope]')).toHaveLength(0);

    await router.push("/track?tab=competition");
    await tick();
    expect(w.text()).toContain("5 / 12 任务完成");
    const cStatic = w.findAll('[data-demo-scope="static"]').length;
    const cLive = w.findAll('[data-demo-scope="live"]').length;
    expect(cStatic).toBe(3);
    expect(cLive).toBe(1);
    expect(w.findAll('.v3-gauge [data-demo-scope]')).toHaveLength(0);

    await router.push("/track?tab=cert");
    await tick();
    expect(w.text()).toContain("18 / 30 任务完成");
    expect(w.text()).toContain("连续 12 天");
    expect(w.text()).not.toContain("天计划");
    const certStatic = w.findAll('[data-demo-scope="static"]').length;
    const certLive = w.findAll('[data-demo-scope="live"]').length;
    expect(certStatic).toBe(3);
    expect(certLive).toBe(2);
    expect(w.findAll('.v3-gauge [data-demo-scope]')).toHaveLength(0);
    expect(w.findAll('[data-testid="cert-heat-row"] [data-demo-scope]')).toHaveLength(0);
    expect(kStatic + cStatic + certStatic).toBe(9);
    expect(kLive + cLive + certLive).toBe(4);
    w.unmount();
  });

  it("shows live demo badges while overview is loading and hides them upon resolution", async () => {
    // 加载中（ov === null）：先显示 live=2，resolve 后切为 live=0
    let resolvePending!: (value: TrackOverview) => void;
    vi.mocked(fetchOverview).mockImplementationOnce(
      () => new Promise((resolve) => { resolvePending = resolve; }),
    );
    await router.push("/track?tab=cert");
    const wPending = mount(TrackPage, { global: { plugins: [router], stubs: { Teleport: true } } });
    await tick();
    expect(wPending.findAll('[data-demo-scope="static"]')).toHaveLength(3);
    expect(wPending.findAll('[data-demo-scope="live"]')).toHaveLength(2);
    expect(wPending.text()).toContain("18 / 30 任务完成");
    expect(wPending.findAll('.v3-gauge [data-demo-scope]')).toHaveLength(0);
    expect(wPending.findAll('[data-testid="cert-heat-row"] [data-demo-scope]')).toHaveLength(0);

    resolvePending(syntheticOverview);
    await tick();
    expect(wPending.findAll('[data-demo-scope="static"]')).toHaveLength(3);
    expect(wPending.findAll('[data-demo-scope="live"]')).toHaveLength(0);
    expect(wPending.text()).toContain("7 / 9 任务完成");
    expect(wPending.text()).toContain("连续 5 天");
    wPending.unmount();
  });
});
