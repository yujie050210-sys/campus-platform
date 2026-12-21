import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import { ElMessageBox } from "element-plus";
import { createMemoryHistory, createRouter } from "vue-router";
import { useAuth } from "../../../stores/auth";
import { usePreferences } from "../../../stores/preferences";
import { openUserDb } from "../../../offline/db";
import { cleanupOfflineTestEnv, freshTestPinia, setNavigatorOnline } from "../../../offline/__tests__/testHelpers";
import { useCampusPreferences } from "../../../campus/preferences";
import SettingsGeneralTab from "../SettingsGeneralTab.vue";
import SettingsMapTab from "../SettingsMapTab.vue";
import SettingsTermTab from "../SettingsTermTab.vue";
import SettingsAppearanceTab from "../SettingsAppearanceTab.vue";
import SettingsLibraryTab from "../SettingsLibraryTab.vue";

function boot(workspaceId = "test-preferences", generation = 1) {
  const pinia = freshTestPinia();
  const auth = useAuth();
  auth.workspaceId = workspaceId;
  auth.generation = generation;
  auth.ready = true;
  auth.user = { id: 36, username: "synthetic", role: "student", display_name: "Synthetic", department: "", grade: "" };
  return pinia;
}

const router = createRouter({
  history: createMemoryHistory(),
  routes: [{ path: "/:pathMatch(.*)*", component: SettingsGeneralTab }],
});

afterEach(async () => {
  vi.restoreAllMocks();
  delete document.documentElement.dataset.motion;
  delete document.documentElement.dataset.transparency;
  await cleanupOfflineTestEnv([36]);
});

describe("工作区偏好与导入入口", () => {
  it("重建 Pinia 后恢复偏好，切换工作区或代次不会读取旧偏好", async () => {
    const pinia = boot();
    const general = mount(SettingsGeneralTab, { global: { plugins: [pinia, router] } });
    const links = general.findAll("a").map(a => a.attributes("href"));
    expect(links).toEqual(expect.arrayContaining([
      "/timetable?import=schedule", "/timetable?import=grades", "/library?upload=1",
    ]));
    await general.get("select").setValue("/campus");
    await general.findAll("input")[1].setValue(false);
    general.unmount();
    const map = mount(SettingsMapTab, { global: { plugins: [pinia, router] } });
    await map.get("select").setValue("X");
    await map.findAll("select")[1].setValue("low");
    await map.findAll("select")[2].setValue("high");
    await map.findAll("input[role=switch]")[1].setValue(true);
    await map.findAll(".campus-layers input")[0].setValue(false);
    map.unmount();

    boot();
    const saved = useCampusPreferences();
    expect(saved.start).toBe("/campus");
    expect(saved.modules).not.toContain("待办");
    expect(saved.layers).not.toContain("教学");
    expect(saved).toMatchObject({ zone: "X", top: true, density: "low", quality: "high" });
    const auth = useAuth();
    auth.workspaceId = "test-demo";
    expect(saved.start).toBe("/today");
    expect(saved.modules).toContain("待办");
    auth.workspaceId = "test-preferences";
    expect(saved.zone).toBe("X");
    auth.generation++;
    expect(saved.zone).toBe("A");
    expect(saved.layers).toContain("教学");
  });

  it("取消和确认恢复默认均保留学期、学习资料、阅读记录与地点收藏", async () => {
    const pinia = boot();
    const db = await openUserDb(36);
    setNavigatorOnline(false);
    const preferences = usePreferences();
    const campus = useCampusPreferences();
    const applicationData = {
      favorites: ["地点一"], recent: ["地点二"], materials: { "course:测试": [2, 4] }, reading: [4],
    };
    Object.assign(campus, applicationData, { zone: "X", start: "/library" });
    const appearance = mount(SettingsAppearanceTab, { global: { plugins: [pinia, router] } });
    await appearance.get('input[type="range"]').setValue(39);
    await appearance.findAll("input[role=switch]")[1].setValue(true);
    await appearance.findAll("input[role=switch]")[3].setValue(true);
    expect(localStorage.getItem("motion")).toBe("off");
    expect(document.documentElement.dataset.transparency).toBe("off");
    expect(campus.glass).toBe(39);
    appearance.unmount();
    const term = mount(SettingsTermTab, { global: { plugins: [pinia, router] } });
    await term.get("input[list]").setValue("2026-2027-1");
    await term.get('input[type="date"]').setValue("2026-09-01");
    await term.get("form").trigger("submit");
    await flushPromises();
    expect(await db!.user_preferences.count()).toBe(0);
    await term.get('input[type="date"]').setValue("2026-09-07");
    await term.get("form").trigger("submit");
    await vi.waitFor(() => expect(preferences.prefs.current_term).toBe("2026-2027-1"));
    term.unmount();
    const general = mount(SettingsGeneralTab, { global: { plugins: [pinia, router] } });
    const confirm = vi.spyOn(ElMessageBox, "confirm").mockRejectedValueOnce("cancel").mockResolvedValueOnce("confirm" as never);
    await general.get("button").trigger("click");
    await flushPromises();
    expect(campus.start).toBe("/library");
    expect(localStorage.getItem("motion")).toBe("off");
    await general.get("button").trigger("click");
    await vi.waitFor(() => expect(campus.start).toBe("/today"));
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(campus).toMatchObject(applicationData);
    expect(campus.zone).toBe("A");
    expect(localStorage.getItem("motion")).toBeNull();
    expect(document.documentElement.dataset.transparency).toBeUndefined();
    expect(await db!.user_preferences.get("singleton")).toMatchObject({
      current_term: "2026-2027-1", term_start_monday: "2026-09-07",
    });
    general.unmount();
  });

  it("离线知识包说明与资料、Wiki、审核入口可独立读取", async () => {
    const pinia = boot();
    setNavigatorOnline(false);
    const library = mount(SettingsLibraryTab, { global: { plugins: [pinia, router] } });
    expect(library.text()).toContain("package import campus.zip --dry-run");
    expect(library.findAll("a").map(a => a.attributes("href"))).toEqual([
      "/library?upload=1", "/library", "/library?tab=wiki", "/library/govern",
    ]);
    library.unmount();
  });
});
