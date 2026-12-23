import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h, nextTick } from "vue";
import Dexie from "dexie";
import { createPinia, setActivePinia } from "pinia";
import { mount, flushPromises } from "@vue/test-utils";
import ElementPlus, { ElMessage } from "element-plus";
import { createMemoryHistory, createRouter, RouterView } from "vue-router";
import type { ReaderDocument, LibraryDocument } from "../../api/types";
import { addBizDays, toBizDateISO } from "../../utils/timeline";
import { MockSyncServer } from "./mockSyncServer";
import { cleanupOfflineTestEnv, setNavigatorOnline, trackTestUserId } from "./testHelpers";

const user1 = {
  id: 1,
  username: "e2e_student",
  role: "student" as const,
  display_name: "E2E Stu",
  department: "计算机学院",
  grade: "2023",
};

function offsetDateISO(days: number): string {
  return addBizDays(toBizDateISO(), days);
}

async function waitForCondition(pred: () => boolean, timeoutMs = 2000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    await flushPromises();
    await nextTick();
    if (pred()) return;
    await new Promise((r) => setTimeout(r, 15));
  }
  await flushPromises();
  await nextTick();
}

describe("h8: 4-Pillar Real-Component E2E Offline -> Cold Restart -> Lossless Sync -> 6 Missing-Response Replays", () => {
  afterEach(async () => {
    vi.restoreAllMocks();
    document.getElementById("app-rail")?.remove();
    await cleanupOfflineTestEnv([1]);
  });

  it("Pillars 1-3: completes 5 offline operations across real components, survives vi.resetModules() + external IDB probe [IDB直读], 0 offline errors/non-GET fetches, and syncs field-identical on reconnect", async () => {
    trackTestUserId(1);
    const todayStr = offsetDateISO(0);
    const tomorrowStr = offsetDateISO(1);

    const server = new MockSyncServer();
    const prePlan = server.seedPlan(1, {
      title: "高数二轮复习",
      start_date: todayStr,
      end_date: offsetDateISO(7),
    });
    const preTaskToday = server.seedTask(1, {
      title: "原定今日高数练习",
      plan_id: prePlan.id,
      scheduled_date: todayStr,
    });
    const preTaskMove = server.seedTask(1, {
      title: "待拖拽改期任务",
      plan_id: prePlan.id,
      scheduled_date: todayStr,
    });

    const sampleReader: ReaderDocument = {
      id: 301,
      title: "校园学籍管理规定",
      category: "教务规定",
      scope: "campus",
      is_demo: false,
      applies: true,
      applies_reason: "",
      version: {
        id: 3011,
        document_id: 301,
        version_no: 1,
        status: "published",
        publisher: "教务处",
        source_url: "",
        file_name: "rules.pdf",
        file_type: "pdf",
        published_at: "2026-09-01T00:00:00Z",
        effective_at: "2026-09-01T00:00:00Z",
        expires_at: null,
        departments: [],
        grades: [],
        chunk_count: 1,
        embedding_dimension: 0,
        build_state: "done",
        needs_ocr: false,
        error_message: "",
        withdraw_reason: "",
        is_demo: false,
        created_at: "2026-09-01T00:00:00Z",
      },
      versions: [],
      previous_version_no: null,
      version_changes: [],
      sections: [
        {
          id: "sec-retake",
          heading: "课程重修与补考",
          paragraphs: [
            {
              id: 30101,
              text: "课程考核不及格者，可按教务通知参加补考或申请重修。",
              page: 5,
              locator_text: "第 5 页 第 12 条",
              cited: 1,
              hit: true,
            },
          ],
        },
      ],
      paragraph_count: 1,
      notice: "",
    };
    const sampleLibDoc: LibraryDocument = {
      id: 301,
      title: "校园学籍管理规定",
      category: "教务规定",
      scope: "campus",
      status: "published",
      is_demo: false,
      created_at: "2026-09-01T00:00:00Z",
      version_count: 1,
      published_count: 1,
      latest_version: sampleReader.version,
      versions: [sampleReader.version],
      available_scopes: [],
    };
    server.libraryCatalog.set("campus", [sampleLibDoc]);
    server.readerDocs.set(301, sampleReader);

    const restoreFetch = server.installOnGlobalFetch();
    setActivePinia(createPinia());
    setNavigatorOnline(true);

    const { startSyncForUser, syncNow } = await import("../syncEngine");
    const { cacheReaderDocument } = await import("../bm25");
    const dbOnline = (await startSyncForUser(user1))!;
    await syncNow();
    await cacheReaderDocument(dbOnline, sampleReader, sampleLibDoc);

    // Prepare telemetry & disconnect network
    let consoleErrorCount = 0;
    let unhandledCount = 0;
    let elMsgErrorCount = 0;
    let offlineNonGetCount = 0;
    vi.spyOn(console, "error").mockImplementation(() => {
      consoleErrorCount += 1;
    });
    const onRejection = () => {
      unhandledCount += 1;
    };
    window.addEventListener("unhandledrejection", onRejection);
    vi.spyOn(ElMessage, "error").mockImplementation((() => {
      elMsgErrorCount += 1;
    }) as never);

    setNavigatorOnline(false, true);
    const prevOnlineFetch = globalThis.fetch;
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const m = (init?.method || "GET").toUpperCase();
      if (m !== "GET") offlineNonGetCount += 1;
      throw new TypeError(`Offline fetch blocked: ${m} ${String(input)}`);
    }) as never;

    const PlansPage = (await import("../../views/PlansPage.vue")).default;
    const PlanDetailPage = (await import("../../views/PlanDetailPage.vue")).default;
    const TodayPage = (await import("../../views/TodayPage.vue")).default;
    const SchedulePage = (await import("../../views/SchedulePage.vue")).default;
    const FocusPage = (await import("../../views/FocusPage.vue")).default;
    const LibraryPage = (await import("../../views/LibraryPage.vue")).default;
    const LibraryReaderPage = (await import("../../views/LibraryReaderPage.vue")).default;

    const appRouter = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/today", component: TodayPage },
        { path: "/schedule", component: SchedulePage },
        { path: "/plans", component: PlansPage },
        { path: "/plans/:id", component: PlanDetailPage },
        { path: "/focus", component: FocusPage },
        { path: "/library", component: LibraryPage },
        { path: "/library/:docId", component: LibraryReaderPage },
      ],
    });

    if (!document.getElementById("app-rail")) {
      const rail = document.createElement("div");
      rail.id = "app-rail";
      document.body.appendChild(rail);
    }
    const RouterHost = defineComponent({
      name: "TestRouterHost",
      render: () => h(RouterView),
    });

    // 1. Offline Plan + Child Task via PlansPage -> PlanDetailPage (/plans/local:<uuid>)
    await appRouter.push("/plans");
    await appRouter.isReady();
    const hostWrap = mount(RouterHost, {
      attachTo: document.body,
      global: { plugins: [appRouter, ElementPlus] },
    });
    await waitForCondition(() => hostWrap.findComponent(PlansPage).exists());
    const plansWrap = hostWrap.findComponent(PlansPage);
    await flushPromises();
    await plansWrap.find("button.btn-primary").trigger("click");
    await flushPromises();
    await nextTick();
    const plansVm = plansWrap.vm as unknown as {
      form: { title: string; tasksText: string };
      createPlan: () => Promise<void>;
    };
    plansVm.form.title = "数据结构离线攻坚";
    plansVm.form.tasksText = "离线树与图专题";
    await nextTick();
    await plansVm.createPlan();
    await waitForCondition(() => /^\/plans\/local:/.test(appRouter.currentRoute.value.path));
    expect(appRouter.currentRoute.value.path).toMatch(/^\/plans\/local:/);
    const localPlanRoute = appRouter.currentRoute.value.path;

    await waitForCondition(() => {
      const comp = hostWrap.findComponent(PlanDetailPage);
      return comp.exists() && comp.text().includes("数据结构离线攻坚");
    });
    const detailWrap = hostWrap.findComponent(PlanDetailPage);
    expect(detailWrap.text()).toContain("数据结构离线攻坚");
    await detailWrap.find('.add-row input[placeholder*="添加"]').setValue("离线最小生成树");
    await detailWrap.find(".add-row button.btn-primary").trigger("click");
    await waitForCondition(() => detailWrap.text().includes("离线最小生成树"));

    // 2. Offline TodayPage: create task + toggle pre-synced task + submit checkin
    await appRouter.push("/today");
    await waitForCondition(() => {
      const comp = hostWrap.findComponent(TodayPage);
      return comp.exists() && comp.find(`[data-task-id="${preTaskToday.id}"]`).exists();
    });
    const todayWrap = hostWrap.findComponent(TodayPage);
    const vmToday = todayWrap.vm as unknown as {
      draftTitle: string;
      openCreateDialog: () => void;
      createTask: () => Promise<void>;
      checkinNote: string;
      checkinShare: boolean;
      submitCheckin: () => Promise<void>;
    };
    vmToday.openCreateDialog();
    vmToday.draftTitle = "今日新增离线背词";
    await vmToday.createTask();
    await waitForCondition(() => todayWrap.text().includes("今日新增离线背词"));
    const toggleBtn = todayWrap.find(`[data-task-id="${preTaskToday.id}"]`);
    expect(toggleBtn.exists()).toBe(true);
    await toggleBtn.trigger("click");
    await new Promise((r) => setTimeout(r, 200));
    await flushPromises();
    vmToday.checkinNote = "今日离线稳扎稳打";
    vmToday.checkinShare = true;
    await vmToday.submitCheckin();
    await flushPromises();

    // 3. Offline SchedulePage: HTML5 drag & drop reschedule preTaskMove -> tomorrowStr
    await appRouter.push("/schedule");
    await waitForCondition(() => {
      const comp = hostWrap.findComponent(SchedulePage);
      return comp.exists() && comp.findAll("article.task").length > 0;
    });
    const schedWrap = hostWrap.findComponent(SchedulePage);
    const draggableTaskEl = schedWrap
      .findAll("article.task")
      .find((a) => a.text().includes("待拖拽改期任务"));
    expect(draggableTaskEl).toBeDefined();
    await draggableTaskEl!.trigger("dragstart");
    const targetDayNum = String(Number(tomorrowStr.slice(8, 10)));
    const findTomorrowCol = () =>
      schedWrap.findAll("section.col").find((c) => {
        const headEl = c.find(".col__day");
        const dayTxt = headEl.exists() ? headEl.text().trim() : "";
        return (
          dayTxt === targetDayNum ||
          dayTxt.endsWith(`/${targetDayNum}`) ||
          dayTxt.endsWith(`-${targetDayNum}`) ||
          dayTxt.endsWith(`/${tomorrowStr.slice(8, 10)}`) ||
          dayTxt.includes(`${targetDayNum}日`)
        );
      });
    let tomorrowCol = findTomorrowCol();
    if (!tomorrowCol) {
      const nextWeekBtn = schedWrap
        .findAll("button")
        .find((b) => b.text().includes("下一周"));
      expect(nextWeekBtn).toBeDefined();
      await nextWeekBtn!.trigger("click");
      await waitForCondition(() => Boolean(findTomorrowCol()), 5000);
      tomorrowCol = findTomorrowCol();
    }
    expect(tomorrowCol).toBeDefined();
    await tomorrowCol!.trigger("drop");
    await flushPromises();

    // 4. Offline FocusPage: start -> pause -> resume -> finish
    await appRouter.push("/focus");
    await waitForCondition(() => {
      const comp = hostWrap.findComponent(FocusPage);
      return comp.exists() && comp.findAll("option").length > 1;
    });
    const focusWrap = hostWrap.findComponent(FocusPage);
    const vmFocus = focusWrap.vm as unknown as {
      selectedTask: number | null;
      start: () => Promise<void>;
      toggle: () => Promise<void>;
      finish: () => Promise<void>;
    };
    vmFocus.selectedTask = preTaskToday.id;
    await vmFocus.start();
    await flushPromises();
    await vmFocus.toggle(); // pause
    await flushPromises();
    await vmFocus.toggle(); // resume
    await flushPromises();
    await vmFocus.finish(); // finish
    await flushPromises();

    // 5. Offline LibraryPage BM25 search -> navigate to LibraryReaderPage
    await appRouter.push("/library");
    await waitForCondition(() => {
      const comp = hostWrap.findComponent(LibraryPage);
      return comp.exists() && comp.text().length > 0;
    });
    const libWrap = hostWrap.findComponent(LibraryPage);
    await flushPromises();
    const vmLib = libWrap.vm as unknown as {
      scope: "personal" | "campus";
      switchScope: (s: "personal" | "campus") => void;
      searchQuery: string;
      runOfflineSearch: () => Promise<void>;
    };
    vmLib.switchScope("campus");
    await waitForCondition(() => libWrap.text().includes("校园学籍管理规定"));
    vmLib.searchQuery = "不及格";
    await vmLib.runOfflineSearch();
    await waitForCondition(() => libWrap.find('a.hit-link[href*="/library/301#sec-retake"]').exists());
    const hitLink = libWrap.find('a.hit-link[href*="/library/301#sec-retake"]');
    expect(hitLink.exists()).toBe(true);

    await appRouter.push("/library/301#sec-retake");
    await waitForCondition(() => {
      const comp = hostWrap.findComponent(LibraryReaderPage);
      return comp.exists() && comp.text().includes("课程重修与补考");
    });
    const readerWrap = hostWrap.findComponent(LibraryReaderPage);
    expect(readerWrap.text()).toContain("课程重修与补考");
    expect(readerWrap.text()).toContain("参加补考或申请重修");
    hostWrap.unmount();

    // Verify ZERO offline errors or non-GET fetch calls so far
    expect(consoleErrorCount).toBe(0);
    expect(unhandledCount).toBe(0);
    expect(elMsgErrorCount).toBe(0);
    expect(offlineNonGetCount).toBe(0);

    // ---- Cold Restart: close DB, destroy Pinia, vi.resetModules(), dynamic re-import ----
    await (await import("../db")).closeActiveUserDb();
    setActivePinia(undefined as never);
    vi.resetModules();
    // Note: keep consoleError/unhandled spies clean while reloading modules
    globalThis.fetch = prevOnlineFetch;

    // External independent new Dexie("campus_local_u1") verification (zero app code used)
    const ext = new Dexie("campus_local_u1");
    ext.version(1).stores({
      study_plans: "client_uuid, server_id, status, sync_seq, deleted_at, updated_at",
      study_tasks:
        "client_uuid, server_id, plan_client_uuid, plan_server_id, scheduled_date, status, [scheduled_date+status], sync_seq, deleted_at",
      focus_sessions: "client_uuid, server_id, task_client_uuid, status, started_at, sync_seq",
      daily_checkins: "local_date, client_uuid, server_id, sync_seq",
      user_preferences: "key, server_id, sync_seq",
      sync_outbox: "++seq, &op_id, status, [status+next_retry_at], entity, client_uuid, created_at",
      sync_meta: "key",
      cached_documents: "doc_id, scope, updated_at, cached_at",
      cached_search_chunks: "chunk_key, doc_id, version_id, scope",
      cached_snapshots: "cache_key, updated_at",
    });
    await ext.open();
    expect(await ext.table("study_plans").count()).toBeGreaterThanOrEqual(2);
    expect(await ext.table("study_tasks").count()).toBeGreaterThanOrEqual(4);
    expect(await ext.table("focus_sessions").count()).toBe(1);
    expect(await ext.table("daily_checkins").count()).toBe(1);
    expect(await ext.table("sync_outbox").count()).toBeGreaterThanOrEqual(5);
    expect(await ext.table("cached_search_chunks").count()).toBe(1);

    // Anti-cheat DOM mutation probe: mutate task directly inside external IDB -> verify remounted fresh UI renders [IDB直读]
    const allTasksExt = (await ext.table("study_tasks").toArray()) as Array<{
      client_uuid: string;
      title: string;
    }>;
    const probeTask = allTasksExt.find((t) => t.title === "今日新增离线背词");
    expect(probeTask).toBeDefined();
    if (!probeTask) throw new Error("probeTask not found in external IDB");
    await ext.table("study_tasks").update(probeTask.client_uuid, {
      title: "今日新增离线背词 [IDB直读]",
    });

    // Dynamically import fresh app modules AFTER vi.resetModules()
    const freshHelpers = await import("./testHelpers");
    freshHelpers.freshTestPinia();
    freshHelpers.setNavigatorOnline(false);
    const { openUserDb: openFreshDb } = await import("../db");
    const { attachNetworkListeners: attachFreshListeners } = await import("../network");
    const FreshTodayPage = (await import("../../views/TodayPage.vue")).default;
    const FreshEl = (await import("element-plus")).default;
    const { createRouter: makeR, createMemoryHistory: makeHist } = await import("vue-router");

    await openFreshDb(1);
    const freshRouter = makeR({
      history: makeHist(),
      routes: [
        { path: "/today", component: FreshTodayPage },
        { path: "/schedule", component: { template: "<div/>" } },
        { path: "/plans", component: { template: "<div/>" } },
        { path: "/plans/:id", component: { template: "<div/>" } },
        { path: "/focus", component: { template: "<div/>" } },
        { path: "/library", component: { template: "<div/>" } },
        { path: "/library/:docId", component: { template: "<div/>" } },
      ],
    });
    await freshRouter.push("/today");
    await freshRouter.isReady();
    const probeWrap = mount(FreshTodayPage, { global: { plugins: [freshRouter, FreshEl] } });
    await waitForCondition(() => probeWrap.text().includes("今日新增离线背词 [IDB直读]"));
    expect(probeWrap.text()).toContain("今日新增离线背词 [IDB直读]");
    probeWrap.unmount();

    // Restore original title in IDB before reconnect sync
    await ext.table("study_tasks").update(probeTask.client_uuid, {
      title: "今日新增离线背词",
    });

    // Reconnect: restore mockSyncServer on globalThis.fetch, bind online listener & dispatch "online"
    restoreFetch();
    const restore2 = server.installOnGlobalFetch();
    const { syncNow: syncFresh } = await import("../syncEngine");
    attachFreshListeners({ onOnline: () => void syncFresh() });
    freshHelpers.setNavigatorOnline(true, true);
    await syncFresh();

    // Verify Pillar 3 lossless field-level parity on server
    const serverPlans = server.plans.get(1)!;
    const offlinePlanSrv = serverPlans.find((p) => p.title === "数据结构离线攻坚");
    expect(offlinePlanSrv).toBeDefined();
    const serverTasks = server.tasks.get(1)!;
    const child1 = serverTasks.find((t) => t.title === "离线树与图专题");
    const child2 = serverTasks.find((t) => t.title === "离线最小生成树");
    expect(child1?.plan_id).toBe(offlinePlanSrv!.id);
    expect(child2?.plan_id).toBe(offlinePlanSrv!.id);

    const movedSrv = serverTasks.find((t) => t.client_uuid === preTaskMove.client_uuid);
    expect(movedSrv?.scheduled_date).toBe(tomorrowStr);

    const toggledSrv = serverTasks.find((t) => t.client_uuid === preTaskToday.client_uuid);
    expect(toggledSrv?.status).toBe("done");

    const focusSrv = server.focuses.get(1)![0];
    expect(focusSrv.task_id).toBe(preTaskToday.id);
    // M3-C: early manual finish before target cap settles as cancelled
    expect(focusSrv.status).toBe("cancelled");
    expect(focusSrv.intervals.length).toBeGreaterThanOrEqual(2);

    const checkinSrv = server.checkins.get(1)!.find((c) => c.local_date === todayStr);
    expect(checkinSrv?.note).toBe("今日离线稳扎稳打");

    // External IDB confirms sync_outbox empty (pending === 0)
    expect(
      await ext.table("sync_outbox").where("status").equals("pending").count(),
    ).toBe(0);
    ext.close();
    window.removeEventListener("unhandledrejection", onRejection);
    restore2();
    expect(localPlanRoute).toMatch(/^\/plans\/local:/);
  });

  it("Pillar 4: covers all 6 missing-response replay scenarios with non-silent conflict safety & trace output", async () => {
    trackTestUserId(1);
    setActivePinia(createPinia());
    setNavigatorOnline(true);

    const { startSyncForUser, syncNow, subscribeSyncState } = await import("../syncEngine");
    const { getConflicts } = await import("../db");
    const {
      createTaskLocal,
      updateTaskLocal,
      checkinTodayLocal,
      deletePlanLocal,
    } = await import("../repository");

    const server = new MockSyncServer();
    server.installOnGlobalFetch();
    const warnSpy = vi.spyOn(ElMessage, "warning").mockImplementation((() => {}) as never);
    const errSpy = vi.spyOn(ElMessage, "error").mockImplementation((() => {}) as never);
    let drawerSignalOpened = false;
    subscribeSyncState((snap) => {
      if (snap.conflicts.some((c) => c.unread)) drawerSignalOpened = true;
    });

    const db = (await startSyncForUser(user1))!;
    await syncNow();

    // ① create replay (server committed, response dropped -> retry -> server_id backfilled, 0 duplicate, 0 conflicts, 0 warnings)
    warnSpy.mockClear();
    server.dropNextPushResponseAfterCommit = true;
    const tCreate = await createTaskLocal(db, { title: "Create Replay Silent", scheduled_date: offsetDateISO(0) });
    await syncNow(); // 1st push drops HTTP after commit
    expect((await db.sync_outbox.toArray()).length).toBe(1);
    const opsS1 = await db.sync_outbox.toArray();
    await db.sync_outbox.update(opsS1[0].seq!, { next_retry_at: 0 });
    await syncNow(); // 2nd push gets replayed & reconciles silently
    expect(server.tasks.get(1)!.filter((t) => t.client_uuid === tCreate.client_uuid)).toHaveLength(1);
    expect((await db.study_tasks.get(tCreate.client_uuid!))?.server_id).toBeGreaterThan(0);
    expect((await getConflicts(db)).length).toBe(0);
    expect(warnSpy).not.toHaveBeenCalled();
    expect(drawerSignalOpened).toBe(false);

    // ② conflict_server_won replay (other device bumped v2 -> client stale edit drops response -> replayed -> reconciling -> pull -> overwrite + warning + conflict + 0 new overwrite op)
    server.bumpTaskOnOtherDevice(1, tCreate.client_uuid!, { title: "Server Device Title v2" });

    await db.study_tasks.update(tCreate.client_uuid!, { version: 1 });
    server.dropNextPushResponseAfterCommit = true;
    await updateTaskLocal(db, tCreate.client_uuid!, { title: "Client Stale Edit LostResp" });
    await syncNow(); // drops after server returns conflict_server_won
    const opsS2 = await db.sync_outbox.toArray();
    await db.sync_outbox.update(opsS2[0].seq!, { next_retry_at: 0 });
    await syncNow(); // replay -> reconciling -> pull -> detects mismatch -> overwrites local + conflict
    expect((await db.study_tasks.get(tCreate.client_uuid!))?.title).toBe("Server Device Title v2");
    expect((await getConflicts(db)).some((c) => c.reason === "conflict_server_won_replay")).toBe(true);
    expect(warnSpy).toHaveBeenCalled();
    expect(await db.sync_outbox.count()).toBe(0); // ZERO auto overwrite op!
    expect(server.tasks.get(1)!.find((t) => t.client_uuid === tCreate.client_uuid!)?.title).toBe("Server Device Title v2");

    // ③ rejected(ENTITY_DELETED) & rejected(PAYLOAD_FIELD_FORBIDDEN) replay
    server.bumpTaskOnOtherDevice(1, tCreate.client_uuid!, { deleted_at: "2026-11-24T12:00:00Z" });
    server.dropNextPushResponseAfterCommit = true;
    await updateTaskLocal(db, tCreate.client_uuid!, { title: "Edit Deleted Replay" });
    await syncNow();
    const opsS3a = await db.sync_outbox.toArray();
    await db.sync_outbox.update(opsS3a[0].seq!, { next_retry_at: 0 });
    await syncNow(); // replay(code="ENTITY_DELETED") -> tombstone + conflict + warning
    expect((await db.study_tasks.get(tCreate.client_uuid!))?.deleted_at).toBeTruthy();
    expect((await getConflicts(db)).some((c) => c.reason === "ENTITY_DELETED")).toBe(true);

    // injected PAYLOAD_FIELD_FORBIDDEN replay via raw outbox entry
    const badOpId = "019ab123-0000-7000-8000-000000000003";
    server.opLogs.set(`1:${badOpId}`, { status: "rejected", code: "PAYLOAD_FIELD_FORBIDDEN" });
    await db.sync_outbox.add({
      op_id: badOpId,
      entity: "study_task",
      client_uuid: tCreate.client_uuid!,
      action: "upsert",
      client_updated_at: "2026-11-24T12:00:00Z",
      payload: { title: "BadField" },
      status: "pending",
      attempt_count: 1,
      retry_count: 0,
      next_retry_at: 0,
      last_error: null,
      created_at: "2026-11-24T12:00:00Z",
      entity_title: "BadField",
      reconcile_sync_seq: null,
    });
    await syncNow();
    const permOps = await db.sync_outbox.where("op_id").equals(badOpId).toArray();
    expect(permOps[0].status).toBe("failed_permanent");
    expect(errSpy).toHaveBeenCalled();
    await db.sync_outbox.clear();

    // ④ daily_checkin merged replay (recovers server_client_uuid with 0 duplicates)
    const todayIso = offsetDateISO(0);
    server.seedCheckin(1, {
      client_uuid: "srv-checkin-uuid-909",
      local_date: todayIso,
      note: "服务端打卡记录",
      share_note: false,
    });
    server.dropNextPushResponseAfterCommit = true;
    await checkinTodayLocal(db, { note: "", share_note: true });
    await syncNow();
    const opsS4 = await db.sync_outbox.toArray();
    await db.sync_outbox.update(opsS4[0].seq!, { next_retry_at: 0 });
    await syncNow();
    const ck = await db.daily_checkins.get(todayIso);
    expect(ck?.client_uuid).toBe("srv-checkin-uuid-909");
    expect(await db.daily_checkins.count()).toBe(1);

    // ⑤ delete replay: success state & conflict restore state
    const planDelOk = server.seedPlan(1, { title: "PlanDelSuccess" });
    await syncNow();
    server.dropNextPushResponseAfterCommit = true;
    await deletePlanLocal(db, planDelOk.client_uuid);
    await syncNow();
    const opsS5a = await db.sync_outbox.toArray();
    await db.sync_outbox.update(opsS5a[0].seq!, { next_retry_at: 0 });
    await syncNow();
    expect((await db.study_plans.get(planDelOk.client_uuid))?.deleted_at).toBeTruthy();

    const planDelConflict = server.seedPlan(1, { title: "PlanDelConflictV1" });
    await syncNow();
    // Concurrent server bump to v2
    server.bumpPlanOnOtherDevice(1, planDelConflict.client_uuid, { title: "PlanUpdatedOnOtherDevice" });
    server.dropNextPushResponseAfterCommit = true;
    await deletePlanLocal(db, planDelConflict.client_uuid);
    await syncNow();
    const opsS5b = await db.sync_outbox.toArray();
    await db.sync_outbox.update(opsS5b[0].seq!, { next_retry_at: 0 });
    await syncNow();
    const restoredPlan = await db.study_plans.get(planDelConflict.client_uuid);
    expect(restoredPlan?.deleted_at).toBeNull();
    expect(restoredPlan?.title).toBe("PlanUpdatedOnOtherDevice");

    // ⑥ purged replay
    const purgeTask = await createTaskLocal(db, { title: "PurgeTarget", scheduled_date: todayIso });
    const purgeOp = (await db.sync_outbox.toArray())[0];
    server.seedPurgedOp(1, purgeOp.op_id, purgeOp.client_uuid);
    await syncNow();
    expect(await db.study_tasks.get(purgeTask.client_uuid!)).toBeUndefined();
    expect((await getConflicts(db)).some((c) => c.reason === "purged")).toBe(true);

    // Print full server trace log for delivery report verification
    for (const ev of server.trace) {
      console.info(`[h8-replay-trace] type=${ev.type} at=${ev.at} ${ev.detail}`);
    }
    expect(server.trace.filter((e) => e.type === "response_dropped").length).toBeGreaterThanOrEqual(5);
  });
});
