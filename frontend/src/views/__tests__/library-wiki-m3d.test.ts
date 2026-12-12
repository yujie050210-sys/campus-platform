import "fake-indexeddb/auto";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import ElementPlus from "element-plus";
import { createMemoryHistory, createRouter } from "vue-router";
import type { LibraryDocument, PersonalWikiPage, ReaderDocument } from "../../api/types";
import { cacheReaderDocument, searchOfflineBm25 } from "../../offline/bm25";
import { clearPrivacyScopesLocal, getConflicts, openUserDb } from "../../offline/db";
import {
  clearReadOnlyCachesLocal,
  getReadOnlyCacheStats,
  hydrateWikiPagesFromServerLocal,
  listWikiPagesLocal,
  reconcilePersonalDocCachesLocal,
  saveOfflinePdfBlob,
  upsertWikiPageLocal,
} from "../../offline/repository";
import { startSyncForUser, syncNow } from "../../offline/syncEngine";
import { MockSyncServer } from "../../offline/__tests__/mockSyncServer";
import {
  cleanupOfflineTestEnv,
  freshTestPinia,
  setNavigatorOnline,
  trackTestUserId,
} from "../../offline/__tests__/testHelpers";
import WikiMarkdownView from "../../components/library/WikiMarkdownView.vue";
import WikiWorkspace from "../../components/library/WikiWorkspace.vue";
import LibraryPage from "../LibraryPage.vue";
import SettingsSyncTab from "../settings/SettingsSyncTab.vue";

function makePersonalDoc(id: number, title: string, scope: "personal" | "campus" = "personal"): LibraryDocument {
  return {
    id,
    title,
    category: scope === "personal" ? "课程资料" : "教务规定",
    scope,
    status: "active",
    is_demo: false,
    created_at: "2026-11-30T00:00:00Z",
    version_count: 1,
    published_count: scope === "campus" ? 1 : 0,
    latest_version: {
      id: id * 10 + 1,
      document_id: id,
      version_no: 1,
      status: scope === "personal" ? "ready" : "published",
      publisher: scope === "personal" ? "本人" : "教务处",
      source_url: "",
      file_name: `${id}.pdf`,
      file_type: "pdf",
      published_at: "2026-11-30T00:00:00Z",
      effective_at: null,
      expires_at: null,
      departments: [],
      grades: [],
      chunk_count: 3,
      embedding_dimension: 0,
      build_state: "done",
      needs_ocr: false,
      error_message: "",
      withdraw_reason: "",
      is_demo: false,
      created_at: "2026-11-30T00:00:00Z",
      has_pdf_file: true,
      pdf_page_count: 12,
      pdf_preview_allowed: true,
    },
    versions: [],
    available_scopes: [],
  };
}

function makeReaderDoc(id: number, title: string, text: string, scope: "personal" | "campus" = "personal"): ReaderDocument {
  const base = makePersonalDoc(id, title, scope);
  return {
    id,
    title,
    category: base.category,
    scope,
    is_demo: false,
    applies: true,
    applies_reason: "",
    version: base.latest_version!,
    versions: [],
    previous_version_no: null,
    version_changes: [],
    sections: [
      {
        id: "sec-1",
        heading: "第一章",
        paragraphs: [
          {
            id: id * 100 + 1,
            text,
            page: 1,
            locator_text: "第 1 页",
            cited: 0,
            hit: false,
          },
        ],
      },
    ],
    paragraph_count: 1,
    notice: "",
  };
}

function makeTestRouter(initialPath = "/library") {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/library", component: LibraryPage },
      { path: "/library/:docId", component: { template: "<div />" } },
      { path: "/plans/:id?", component: { template: "<div />" } },
    ],
  });
  void router.push(initialPath);
  return router;
}

/** Poll microtasks + macrotasks until actual DOM/IDB state matches, avoiding flaky fixed flush counts under parallel runs. */
async function waitForCondition(
  predicate: () => boolean | Promise<boolean>,
  description: string,
  timeoutMs = 4000,
): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    await flushPromises();
    if (await predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  await flushPromises();
  if (!(await predicate())) {
    throw new Error(`Timed out after ${timeoutMs}ms waiting for: ${description}`);
  }
}

describe("M3-D Personal LLM-Wiki, Sync Dual-Channel (R3), BM25 Isolation & Agent Plan Preview", () => {
  beforeEach(() => {
    freshTestPinia();
    setNavigatorOnline(true, false);
  });

  afterEach(async () => {
    vi.restoreAllMocks();
    await cleanupOfflineTestEnv([201, 202, 203]);
  });

  it("enforces personal-only compile UI, BYOK-only outbound warning, and 422 LOCAL_GATEWAY_COMPILE_UNSUPPORTED handling", async () => {
    trackTestUserId(201);
    await openUserDb(201);

    let llmMode: "byok" | "mock" | "local_gateway" = "byok";
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/settings/llm")) {
        return new Response(
          JSON.stringify({
            mode: llmMode,
            provider_preset: llmMode === "byok" ? "deepseek" : "ollama",
            base_url: "https://api.example.com/v1",
            model_name: "test-model",
            api_key_mask: "sk-***",
            key_version: 1,
            has_key: llmMode === "byok",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/library?scope=personal")) {
        return new Response(
          JSON.stringify({ items: [makePersonalDoc(10, "操作系统讲义", "personal")] }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/library?scope=campus")) {
        return new Response(
          JSON.stringify({ items: [makePersonalDoc(20, "教务管理条例", "campus")] }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/personal-wiki/compile") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            code: "LOCAL_GATEWAY_COMPILE_UNSUPPORTED",
            message: "本地网关暂不支持服务端编译",
          }),
          { status: 422, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ items: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    const router = makeTestRouter("/library");
    await router.isReady();
    const wrapper = mount(LibraryPage, {
      global: { plugins: [ElementPlus, router] },
    });
    await waitForCondition(
      () =>
        wrapper.find('[data-testid="doc-select-checkbox"]').exists() &&
        wrapper.find('[data-testid="byok-outbound-notice"]').exists(),
      "personal doc checkbox and BYOK notice rendered after IDB/catalog load",
    );

    // Personal tab shows compile bar & BYOK outbound warning
    expect(wrapper.find('[data-testid="wiki-compile-bar"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="byok-outbound-notice"]').exists()).toBe(true);

    // Select personal doc and trigger compile -> receives 422 LOCAL_GATEWAY_COMPILE_UNSUPPORTED
    const checkbox = wrapper.find('[data-testid="doc-select-checkbox"]');
    expect(checkbox.exists()).toBe(true);
    await checkbox.trigger("change");
    await wrapper.find('[data-testid="compile-wiki-btn"]').trigger("click");
    await waitForCondition(
      () => wrapper.find('[data-testid="compile-error-banner"]').exists(),
      "compile 422 error banner rendered",
    );
    expect(wrapper.find('[data-testid="compile-error-banner"]').text()).toContain("local_gateway");

    // Campus tab MUST NOT expose compile bar or checkboxes (D4/D8 domain boundary)
    await wrapper.find('[data-testid="library-tab-campus"]').trigger("click");
    await waitForCondition(
      () =>
        !wrapper.find('[data-testid="wiki-compile-bar"]').exists() &&
        wrapper.text().includes("教务管理条例"),
      "campus document list rendered without compile bar",
    );
    expect(wrapper.find('[data-testid="wiki-compile-bar"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="compile-wiki-btn"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="doc-select-checkbox"]').exists()).toBe(false);

    expect(fetchSpy).toHaveBeenCalled();
    wrapper.unmount();
  });

  it("handles offline Wiki edit -> Outbox -> strict base_version CAS conflict without LWW overwrite", async () => {
    trackTestUserId(202);
    const server = new MockSyncServer();
    server.activeUserId = 202;
    const restoreFetch = server.installOnGlobalFetch();

    try {
      const db = (await openUserDb(202))!;
      await startSyncForUser({
        id: 202,
        username: "u202",
        role: "student",
        display_name: "Student 202",
        department: "CS",
        grade: "2023",
      });

      const seeded = server.seedWiki(202, {
        slug: "os-deadlock",
        title: "死锁与银行家算法",
        body_md: "# 初始版本\n四个必要条件",
        version: 1,
      });

      // Pull initial wiki page onto device
      await syncNow();
      const localBefore = await db.personal_wiki_pages.get(seeded.client_uuid);
      expect(localBefore?.version).toBe(1);

      // Go offline and edit locally
      setNavigatorOnline(false, false);
      await upsertWikiPageLocal(db, {
        client_uuid: seeded.client_uuid,
        slug: seeded.slug,
        title: "死锁与银行家算法",
        body_md: "# 离线本地修改\n我的珍贵手写笔记不可丢失",
      });
      const pendingOps = await db.sync_outbox.where("entity").equals("personal_wiki_page").toArray();
      expect(pendingOps).toHaveLength(1);
      expect(pendingOps[0].base_version).toBe(1);

      // Another device bumps server version to 2
      server.bumpWikiOnOtherDevice(202, seeded.client_uuid, {
        body_md: "# 他机新版本\n服务端版本 2 正文",
      });

      // Reconnect and sync: strict CAS -> conflict_server_won, local draft preserved in sync_meta.conflicts
      setNavigatorOnline(true, false);
      await syncNow();

      const localAfter = await db.personal_wiki_pages.get(seeded.client_uuid);
      expect(localAfter?.version).toBe(2);
      expect(localAfter?.body_md).toContain("服务端版本 2 正文");

      const conflicts = await getConflicts(db);
      const wikiConflict = conflicts.find(
        (c) => c.entity === "personal_wiki_page" && c.client_uuid === seeded.client_uuid,
      );
      expect(wikiConflict).toBeDefined();
      expect(wikiConflict!.reason).toBe("conflict_server_won");
      expect(String(wikiConflict!.local_payload.body_md)).toContain("我的珍贵手写笔记不可丢失");
    } finally {
      restoreFetch();
    }
  });

  it("enforces R3 dual-channel: ordinary Tombstone preserves draft in conflicts, while privacy_purge wipes row, outbox & ALL prior conflicts with ZERO body retention", async () => {
    trackTestUserId(203);
    const server = new MockSyncServer();
    server.activeUserId = 203;
    const restoreFetch = server.installOnGlobalFetch();

    try {
      const db = (await openUserDb(203))!;
      await startSyncForUser({
        id: 203,
        username: "u203",
        role: "student",
        display_name: "Student 203",
        department: "CS",
        grade: "2023",
      });

      const pageA = server.seedWiki(203, {
        slug: "ordinary-del",
        title: "普通删除页",
        body_md: "原始内容 A",
      });
      const pageB = server.seedWiki(203, {
        slug: "privacy-purge-page",
        title: "隐私清除页",
        body_md: "原始内容 B",
      });

      await syncNow();

      // Pre-seed a historical conflict on pageB to verify privacy_purge wipes even prior conflicts!
      setNavigatorOnline(false, false);
      await upsertWikiPageLocal(db, {
        client_uuid: pageB.client_uuid,
        slug: pageB.slug,
        title: pageB.title,
        body_md: "历史冲突草稿 SECRET_OLD_DRAFT",
      });
      server.bumpWikiOnOtherDevice(203, pageB.client_uuid, { body_md: "服务端 B v2" });
      setNavigatorOnline(true, false);
      await syncNow();
      expect(
        (await getConflicts(db)).some((c) => c.client_uuid === pageB.client_uuid),
      ).toBe(true);

      // Now go offline and edit both pageA and pageB
      setNavigatorOnline(false, false);
      await upsertWikiPageLocal(db, {
        client_uuid: pageA.client_uuid,
        slug: pageA.slug,
        title: pageA.title,
        body_md: "普通删除撞离线编辑_DRAFT_KEEP_FOR_COPY",
      });
      await upsertWikiPageLocal(db, {
        client_uuid: pageB.client_uuid,
        slug: pageB.slug,
        title: pageB.title,
        body_md: "隐私清库撞离线编辑_SECRET_MUST_VANISH",
      });

      // Channel A: ordinary doc_delete on pageA
      server.deleteWikiOnOtherDevice(203, pageA.client_uuid, "doc_delete");
      // Channel B: privacy_purge on pageB
      server.deleteWikiOnOtherDevice(203, pageB.client_uuid, "privacy_purge");

      setNavigatorOnline(true, false);
      await syncNow();

      // Both local rows and outbox ops must be gone (no resurrection)
      expect(await db.personal_wiki_pages.get(pageA.client_uuid)).toBeUndefined();
      expect(await db.personal_wiki_pages.get(pageB.client_uuid)).toBeUndefined();
      expect(await db.sync_outbox.where("entity").equals("personal_wiki_page").count()).toBe(0);

      const conflictsAfter = await getConflicts(db);
      // Channel A MUST preserve draft in conflicts for copy
      const conflictA = conflictsAfter.find((c) => c.client_uuid === pageA.client_uuid);
      expect(conflictA).toBeDefined();
      expect(conflictA!.reason).toBe("ENTITY_DELETED");
      expect(String(conflictA!.local_payload.body_md)).toContain("DRAFT_KEEP_FOR_COPY");

      // Channel B MUST wipe all conflicts for pageB and retain ZERO secret text
      expect(conflictsAfter.filter((c) => c.client_uuid === pageB.client_uuid)).toHaveLength(0);
      expect(JSON.stringify(conflictsAfter)).not.toContain("SECRET_OLD_DRAFT");
      expect(JSON.stringify(conflictsAfter)).not.toContain("SECRET_MUST_VANISH");
    } finally {
      restoreFetch();
    }
  });

  it("enforces V12 catalog reconciliation, clearReadOnlyCachesLocal protection, BM25 Wiki search & campus isolation", async () => {
    trackTestUserId(201);
    const db = (await openUserDb(201))!;

    await cacheReaderDocument(
      db,
      makeReaderDoc(301, "个人线代讲义", "特征值分解与正交矩阵 PERSONALDOC901", "personal"),
    );
    await cacheReaderDocument(
      db,
      makeReaderDoc(302, "校园学籍手册", "重修与补考管理规范 CAMPUSDOC902", "campus"),
    );
    await saveOfflinePdfBlob(db, {
      doc_id: 301,
      version_id: 3011,
      scope: "personal",
      title: "个人线代讲义",
      data: new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2d, 0x31, 0x2e, 0x34]),
    });
    await upsertWikiPageLocal(db, {
      slug: "linear-algebra-eigen",
      title: "线代特征值总结",
      body_md: "特征值分解独有口诀 WIKIUNIQUE8801",
    });

    // BM25 hits personal Wiki in personal scope, NEVER leaks into campus scope
    const personalHits = await searchOfflineBm25(db, "WIKIUNIQUE8801", { scope: "personal" });
    expect(personalHits).toHaveLength(1);
    expect(personalHits[0].kind).toBe("wiki");
    expect(personalHits[0].wiki_slug).toBe("linear-algebra-eigen");

    const campusHits = await searchOfflineBm25(db, "WIKIUNIQUE8801", { scope: "campus" });
    expect(campusHits).toHaveLength(0);

    // Online catalog diff reconciliation removes deleted doc 301 + chunks + PDF blob
    const removed = await reconcilePersonalDocCachesLocal(db, []);
    expect(removed).toContain(301);
    expect(await db.cached_documents.get(301)).toBeUndefined();
    expect(await db.offline_pdf_blobs.where("doc_id").equals(301).count()).toBe(0);
    expect(await searchOfflineBm25(db, "PERSONALDOC901", { scope: "personal" })).toHaveLength(0);

    // clearReadOnlyCachesLocal clears read-only caches (including PDF blobs) but NEVER touches personal_wiki_pages or sync_outbox
    await saveOfflinePdfBlob(db, {
      doc_id: 302,
      version_id: 3021,
      scope: "campus",
      title: "校园学籍手册",
      data: new Uint8Array([1, 2, 3, 4]),
    });
    const statsBefore = await getReadOnlyCacheStats(db);
    expect(statsBefore.pdfBlobs).toBe(1);
    expect(statsBefore.pdfBlobBytes).toBe(4);

    await clearReadOnlyCachesLocal(db);
    const statsAfter = await getReadOnlyCacheStats(db);
    expect(statsAfter.docs).toBe(0);
    expect(statsAfter.chunks).toBe(0);
    expect(statsAfter.pdfBlobs).toBe(0);
    expect(await listWikiPagesLocal(db)).toHaveLength(1);
    expect(await db.sync_outbox.where("entity").equals("personal_wiki_page").count()).toBe(1);

    // Privacy purge on personal_documents wipes personal_wiki_pages & outbox completely
    await clearPrivacyScopesLocal(db, ["personal_documents"]);
    expect(await listWikiPagesLocal(db)).toHaveLength(0);
    expect(await db.sync_outbox.where("entity").equals("personal_wiki_page").count()).toBe(0);
  });

  it("renders WikiMarkdownView with zero v-html / zero external images, handles 409 SOURCE_STALE & reuses AgentPreview for plan-preview", async () => {
    // 1. XSS & external image blocking check on WikiMarkdownView
    const mdWrapper = mount(WikiMarkdownView, {
      props: {
        content:
          "# 标题\n<script>alert(1)</script>\n![外链图](https://evil.example/a.png)\n参考 [[dp-notes|动态规划]] 与 [p.5]",
      },
    });
    expect(mdWrapper.find("script").exists()).toBe(false);
    expect(mdWrapper.find("img").exists()).toBe(false);
    expect(mdWrapper.find("iframe").exists()).toBe(false);
    expect(mdWrapper.text()).toContain("[图片已拦截：外链图]");
    expect(mdWrapper.find('[data-testid="wiki-backlink"]').text()).toBe("动态规划");
    expect(mdWrapper.find('[data-testid="wiki-page-ref"]').text()).toBe("[p.5]");
    mdWrapper.unmount();

    // 2. WikiWorkspace candidate 409 SOURCE_STALE & plan-preview reusing AgentPreview
    trackTestUserId(202);
    const db = (await openUserDb(202))!;
    const page: PersonalWikiPage = {
      id: 77,
      client_uuid: "wiki-uuid-77",
      slug: "algo-review",
      title: "算法考前总复习",
      category: "算法",
      body_md: "# 重点\n- 动态规划\n- 图论最短路",
      backlinks_json: [],
      status: "stale",
      has_user_edits: true,
      has_pending_candidate: true,
      compiled_candidate_md: "# 新候选\n更新版动态规划总结",
      source_document_ids: [10],
      version: 3,
      created_at: "2026-11-30T00:00:00Z",
      updated_at: "2026-11-30T00:00:00Z",
    };
    await hydrateWikiPagesFromServerLocal(db, [page]);

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/personal-wiki")) {
        return new Response(JSON.stringify({ items: [page] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/personal-wiki/77")) {
        return new Response(JSON.stringify(page), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/personal-wiki/77/resolve-candidate") && init?.method === "POST") {
        return new Response(
          JSON.stringify({ code: "SOURCE_STALE", message: "源文档已换版" }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/personal-wiki/77/plan-preview") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            run: { id: 901, intent: "wiki_plan", status: "succeeded", reply: "已拆解复习计划预览", tools: [], rounds: 1 },
            action: {
              id: 501,
              run_id: 901,
              action_type: "plan.create",
              status: "pending",
              summary: "算法考前复习计划",
              preview_hash: "hash-501",
              expires_at: new Date(Date.now() + 600_000).toISOString(),
              preview: {
                truncated: true,
                covered_start: "2026-12-01",
                covered_end: "2026-12-14",
                plan: {
                  title: "算法考前复习计划",
                  goal: "掌握核心题型",
                  start_date: "2026-12-01",
                  end_date: "2026-12-14",
                  daily_minutes: 60,
                  tasks: [
                    { title: "复习动态规划", scheduled_date: "2026-12-01", estimated_minutes: 60, priority: "high" },
                  ],
                },
              },
              result: {},
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({}), { status: 200, headers: { "Content-Type": "application/json" } });
    });

    const router = makeTestRouter("/library?tab=wiki");
    await router.isReady();
    const wsWrapper = mount(WikiWorkspace, {
      global: { plugins: [ElementPlus, router] },
    });
    await waitForCondition(
      () => wsWrapper.find('[data-testid="wiki-stale-banner"]').exists(),
      "wiki stale banner rendered after local/server load",
    );

    // Stale banner & candidate 409 SOURCE_STALE handling
    expect(wsWrapper.find('[data-testid="wiki-stale-banner"]').exists()).toBe(true);
    await wsWrapper.find('[data-testid="wiki-stale-banner"] button').trigger("click");
    await waitForCondition(
      () =>
        wsWrapper.find('[data-testid="wiki-candidate-panel"]').exists() &&
        wsWrapper.find('[data-testid="wiki-candidate-panel"]').text().includes("更新版动态规划总结"),
      "wiki candidate diff panel loaded",
    );
    expect(wsWrapper.find('[data-testid="wiki-candidate-panel"]').exists()).toBe(true);
    const acceptBtn = wsWrapper
      .findAll('[data-testid="wiki-candidate-panel"] button')
      .find((b) => b.text().includes("采用候选版本"));
    await acceptBtn!.trigger("click");
    await waitForCondition(
      () => wsWrapper.find('[data-testid="wiki-candidate-panel"]').text().includes("409 SOURCE_STALE"),
      "409 SOURCE_STALE guidance rendered",
    );
    expect(wsWrapper.find('[data-testid="wiki-candidate-panel"]').text()).toContain("409 SOURCE_STALE");

    // Plan preview reuses AgentPreview & displays truncation coverage
    await wsWrapper.find('[data-testid="wiki-to-plan-btn"]').trigger("click");
    const genBtn = wsWrapper
      .findAll('[data-testid="wiki-plan-panel"] button')
      .find((b) => b.text().includes("生成计划预览"));
    await genBtn!.trigger("click");
    await waitForCondition(
      () => wsWrapper.find('[data-testid="wiki-plan-truncated"]').exists(),
      "wiki plan preview truncated banner and AgentPreview rendered",
    );
    expect(wsWrapper.find('[data-testid="wiki-plan-truncated"]').exists()).toBe(true);
    expect(wsWrapper.text()).toContain("复习动态规划");
    wsWrapper.unmount();

    // SettingsSyncTab renders PDF cache stats & privacy domain boundary disclosure
    const settingsWrapper = mount(SettingsSyncTab, {
      global: { plugins: [ElementPlus, router] },
    });
    await waitForCondition(
      () => settingsWrapper.find('[data-testid="settings-pdf-cache-stats"]').exists(),
      "SettingsSyncTab PDF cache stats rendered",
    );
    expect(settingsWrapper.find('[data-testid="settings-pdf-cache-stats"]').exists()).toBe(true);
    expect(settingsWrapper.find('[data-testid="privacy-domain-disclosure"]').text()).toContain("study");
    settingsWrapper.unmount();
  });

  it("P2-4: disables [p.N] jump when multi-source Wiki page is ambiguous and jumps to chosen source once disambiguated", async () => {
    trackTestUserId(201);
    const db = (await openUserDb(201))!;
    const multiSourcePage: PersonalWikiPage = {
      id: 88,
      client_uuid: "wiki-uuid-88",
      slug: "multi-src-notes",
      title: "多来源综合笔记",
      category: "综合",
      body_md: "参考原理推导 [p.5]",
      backlinks_json: [],
      status: "fresh",
      has_user_edits: false,
      has_pending_candidate: false,
      source_document_ids: [10, 20],
      sources: [
        { document_id: 10, version_id: 101, document_title: "操作系统讲义" },
        { document_id: 20, version_id: 201, document_title: "编译原理讲义" },
      ],
      version: 1,
      created_at: "2026-11-30T00:00:00Z",
      updated_at: "2026-11-30T00:00:00Z",
    };
    await hydrateWikiPagesFromServerLocal(db, [multiSourcePage]);

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/personal-wiki")) {
        return new Response(JSON.stringify({ items: [multiSourcePage] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    const router = makeTestRouter("/library?tab=wiki");
    await router.isReady();
    const wrapper = mount(WikiWorkspace, {
      global: { plugins: [ElementPlus, router] },
    });

    await waitForCondition(
      () =>
        wrapper.find('[data-testid="wiki-source-selector"]').exists() &&
        wrapper.find('[data-testid="wiki-page-ref"]').exists(),
      "multi-source selector and [p.5] button rendered",
    );

    // Ambiguous state: [p.5] is disabled, disambiguation hint is shown, and clicking MUST NOT jump to sources[0]
    const pageRefBtn = wrapper.find('[data-testid="wiki-page-ref"]');
    expect(pageRefBtn.attributes("disabled")).toBeDefined();
    expect(wrapper.find('[data-testid="wiki-pageref-disambiguate-hint"]').exists()).toBe(true);
    await pageRefBtn.trigger("click");
    expect(wrapper.emitted("open-doc-page")).toBeUndefined();

    // After user selects document 20, [p.5] becomes enabled and jumps to document 20 (NOT first source 10)
    const select = wrapper.find('[data-testid="wiki-source-select"]');
    await select.setValue("20");
    await waitForCondition(
      () => wrapper.find('[data-testid="wiki-page-ref"]').attributes("disabled") === undefined,
      "[p.5] button enabled after source disambiguation",
    );
    await wrapper.find('[data-testid="wiki-page-ref"]').trigger("click");
    expect(wrapper.emitted("open-doc-page")).toEqual([[{ docId: 20, versionId: 201, page: 5 }]]);
    wrapper.unmount();
  });

  it("P2-5: clears old candidate UI and preserves unsynced local body when resolving candidate on a local_pending Wiki row", async () => {
    trackTestUserId(202);
    const db = (await openUserDb(202))!;

    const baseServerPage: PersonalWikiPage = {
      id: 91,
      client_uuid: "wiki-uuid-91",
      slug: "pending-cand-page",
      title: "带待同步修改的候选页",
      category: "算法",
      body_md: "服务端旧正文",
      backlinks_json: [],
      status: "stale",
      has_user_edits: true,
      has_pending_candidate: true,
      compiled_candidate_md: "# 服务端编译候选稿",
      source_document_ids: [10],
      version: 3,
      created_at: "2026-11-30T00:00:00Z",
      updated_at: "2026-11-30T00:00:00Z",
    };
    await hydrateWikiPagesFromServerLocal(db, [baseServerPage]);

    // User makes an offline/pending edit locally, while server still has a pending candidate
    await upsertWikiPageLocal(db, {
      client_uuid: "wiki-uuid-91",
      slug: "pending-cand-page",
      title: "带待同步修改的候选页",
      body_md: "我的本地未同步草稿_MUST_KEEP",
    });
    // Simulate server refresh noticing a pending candidate while local row still has local_pending = 1
    await hydrateWikiPagesFromServerLocal(db, [baseServerPage]);

    const resolvedServerPage: PersonalWikiPage = {
      ...baseServerPage,
      has_pending_candidate: false,
      compiled_candidate_md: null,
      status: "edited",
      version: 4,
    };

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/personal-wiki")) {
        return new Response(JSON.stringify({ items: [baseServerPage] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/personal-wiki/91")) {
        return new Response(JSON.stringify(baseServerPage), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/personal-wiki/91/resolve-candidate") && init?.method === "POST") {
        return new Response(JSON.stringify(resolvedServerPage), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    const router = makeTestRouter("/library?tab=wiki");
    await router.isReady();
    const wrapper = mount(WikiWorkspace, {
      global: { plugins: [ElementPlus, router] },
    });

    await waitForCondition(
      () => wrapper.find('[data-testid="wiki-stale-banner"]').exists(),
      "stale candidate banner visible before resolution",
    );
    await wrapper.find('[data-testid="wiki-stale-banner"] button').trigger("click");
    await waitForCondition(
      () => wrapper.find('[data-testid="wiki-candidate-panel"]').exists(),
      "candidate modal opened",
    );

    const keepBtn = wrapper
      .findAll('[data-testid="wiki-candidate-panel"] button')
      .find((b) => b.text().includes("保留我的版本"));
    await keepBtn!.trigger("click");

    await waitForCondition(
      () =>
        !wrapper.find('[data-testid="wiki-stale-banner"]').exists() &&
        wrapper.find('[data-testid="wiki-pending-override-notice"]').exists(),
      "old candidate UI cleared and pending override notice rendered",
    );

    const stored = await db.personal_wiki_pages.get("wiki-uuid-91");
    expect(stored?.has_pending_candidate).toBe(false);
    expect(stored?.version).toBe(4);
    expect(stored?.local_pending).toBe(1);
    expect(stored?.body_md).toBe("我的本地未同步草稿_MUST_KEEP");
    expect((wrapper.find('[data-testid="wiki-editor-textarea"]').element as HTMLTextAreaElement).value).toBe(
      "我的本地未同步草稿_MUST_KEEP",
    );
    wrapper.unmount();
  });
});
