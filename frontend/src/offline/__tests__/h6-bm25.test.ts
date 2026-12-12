import "fake-indexeddb/auto";
import { afterEach, describe, expect, it } from "vitest";
import { clearPrivacyScopesLocal, getRuntimeAuthEpoch, openUserDb } from "../db";
import { SYNONYM_GROUPS } from "../tokenizer";
import {
  cacheDocumentCatalog,
  cacheReaderDocument,
  MAX_CACHED_BYTES,
  MAX_CACHED_CHUNKS,
  MAX_CACHED_DOCS,
  removeCachedDoc,
  searchOfflineBm25,
} from "../bm25";
import type { LibraryDocument, ReaderDocument } from "../../api/types";
import { cleanupOfflineTestEnv, trackTestUserId } from "./testHelpers";

function makeDoc(
  id: number,
  title: string,
  paragraphs: Array<{ sectionId?: string; heading?: string; id: number; text: string; page?: number; locator?: string }>,
  scope: "campus" | "personal" = "campus",
): ReaderDocument {
  return {
    id,
    title,
    category: "教务规定",
    scope,
    is_demo: false,
    applies: true,
    applies_reason: "",
    version: {
      id: id * 100 + 1,
      document_id: id,
      version_no: 2,
      status: "published",
      publisher: "教务处",
      source_url: "",
      file_name: `${id}.pdf`,
      file_type: "pdf",
      published_at: "2026-09-01T00:00:00Z",
      effective_at: "2026-09-01T00:00:00Z",
      expires_at: null,
      departments: [],
      grades: [],
      chunk_count: paragraphs.length,
      embedding_dimension: 0,
      build_state: "done",
      needs_ocr: false,
      error_message: "",
      withdraw_reason: "",
      is_demo: false,
      created_at: "2026-09-01T00:00:00Z",
    },
    versions: [],
    previous_version_no: 1,
    version_changes: [],
    sections: paragraphs.map((p, idx) => ({
      id: p.sectionId ?? `sec-${idx + 1}`,
      heading: p.heading ?? `第${idx + 1}条`,
      paragraphs: [
        {
          id: p.id,
          text: p.text,
          page: p.page ?? idx + 1,
          locator_text: p.locator ?? `第 ${p.page ?? idx + 1} 页`,
          cited: 0,
          hit: false,
        },
      ],
    })),
    paragraph_count: paragraphs.length,
    notice: "",
  };
}

describe("h6: Offline CJK BM25 search, 13 synonym groups, LRU eviction & performance gate", () => {
  afterEach(async () => {
    await cleanupOfflineTestEnv([1]);
  });

  it("covers all 13 campus synonym groups, enforces exact>synonym ranking and returns full locator fields", async () => {
    trackTestUserId(1);
    const db = (await openUserDb(1))!;
    expect(SYNONYM_GROUPS.length).toBe(13);

    // Seed one document containing target synonym phrasing for all 13 groups + one exact-hit comparison doc
    for (let g = 0; g < SYNONYM_GROUPS.length; g += 1) {
      const group = SYNONYM_GROUPS[g];
      const docId = g + 1;
      await cacheReaderDocument(
        db,
        makeDoc(docId, `校规汇编-${g + 1}`, [
          {
            sectionId: `sec-g${g}`,
            heading: `条款${g + 1}`,
            id: docId * 10 + 1,
            page: g + 2,
            locator: `第 ${g + 2} 页 第 ${docId} 条`,
            text: `学校关于${group[group.length - 1]}的相关管理规定说明，请学生按期办理。`,
          },
        ]),
      );
    }

    // Exact hit vs synonym-only hit on group 0 ("挂科" vs "补考")
    await cacheReaderDocument(
      db,
      makeDoc(100, "挂科精确指南", [
        {
          sectionId: "sec-exact",
          heading: "挂科处理",
          id: 1001,
          page: 8,
          locator: "第 8 页 第 3 段",
          text: "挂科后需及时关注学期通知。",
        },
      ]),
    );

    const hitsExactVsSyn = await searchOfflineBm25(db, "挂科");
    expect(hitsExactVsSyn.length).toBeGreaterThanOrEqual(2);
    expect(hitsExactVsSyn[0].doc_id).toBe(100);
    expect(hitsExactVsSyn[0].section_id).toBe("sec-exact");
    expect(hitsExactVsSyn[0].section_heading).toBe("挂科处理");
    expect(hitsExactVsSyn[0].page).toBe(8);
    expect(hitsExactVsSyn[0].locator_text).toBe("第 8 页 第 3 段");
    expect(`/library/${hitsExactVsSyn[0].doc_id}#${hitsExactVsSyn[0].section_id}`).toBe("/library/100#sec-exact");

    // Verify all 13 groups resolve synonym matches when searching with group[0]
    for (let g = 0; g < SYNONYM_GROUPS.length; g += 1) {
      const queryTerm = SYNONYM_GROUPS[g][0];
      const hits = await searchOfflineBm25(db, queryTerm);
      expect(hits.some((h) => h.doc_id === g + 1)).toBe(true);
    }

    // Personal doc deletion clears doc and chunks cleanly via doc_id index
    await cacheReaderDocument(
      db,
      makeDoc(500, "个人复习笔记", [{ id: 5001, text: "专属个人复习资料特殊词汇XYZ99" }], "personal"),
    );
    expect((await searchOfflineBm25(db, "XYZ99")).length).toBe(1);
    await removeCachedDoc(db, 500);
    expect((await searchOfflineBm25(db, "XYZ99")).length).toBe(0);
    expect(await db.cached_search_chunks.where("doc_id").equals(500).count()).toBe(0);
  });

  it("evicts oldest cached_at documents at >50 docs, >2000 chunks, and >5MB bounds cascading chunk deletion", async () => {
    trackTestUserId(1);
    const db = (await openUserDb(1))!;

    // 1. Doc count cap <= 50
    for (let i = 1; i <= 52; i += 1) {
      const ts = new Date(1700000000000 + i * 1000).toISOString();
      await cacheReaderDocument(
        db,
        makeDoc(i, `Doc-${i}`, [{ id: i, text: `正文段落编号 ${i}` }]),
        null,
        ts,
      );
    }
    expect(await db.cached_documents.count()).toBe(50);
    expect(await db.cached_documents.get(1)).toBeUndefined();
    expect(await db.cached_documents.get(2)).toBeUndefined();
    expect(await db.cached_search_chunks.where("doc_id").equals(1).count()).toBe(0);
    expect(await db.cached_documents.get(52)).toBeDefined();

    // Reset & test chunk count cap <= 2000
    await db.cached_documents.clear();
    await db.cached_search_chunks.clear();
    const makeManyChunks = (id: number, count: number) =>
      Array.from({ length: count }, (_, idx) => ({ id: id * 10000 + idx, text: `片段 ${idx}` }));

    await cacheReaderDocument(db, makeDoc(701, "C1", makeManyChunks(701, 900)), null, "2026-11-24T01:00:00Z");
    await cacheReaderDocument(db, makeDoc(702, "C2", makeManyChunks(702, 800)), null, "2026-11-24T02:00:00Z");
    await cacheReaderDocument(db, makeDoc(703, "C3", makeManyChunks(703, 500)), null, "2026-11-24T03:00:00Z");
    expect(await db.cached_search_chunks.count()).toBeLessThanOrEqual(2000);
    expect(await db.cached_documents.get(701)).toBeUndefined();
    expect(await db.cached_search_chunks.where("doc_id").equals(701).count()).toBe(0);

    // Reset & test byte cap <= 5MB
    await db.cached_documents.clear();
    await db.cached_search_chunks.clear();
    const bigText = "A".repeat(2_200_000);
    await cacheReaderDocument(db, makeDoc(801, "B1", [{ id: 1, text: bigText }]), null, "2026-11-24T01:00:00Z");
    await cacheReaderDocument(db, makeDoc(802, "B2", [{ id: 2, text: bigText }]), null, "2026-11-24T02:00:00Z");
    await cacheReaderDocument(db, makeDoc(803, "B3", [{ id: 3, text: "A".repeat(1_200_000) }]), null, "2026-11-24T03:00:00Z");
    expect(await db.cached_documents.get(801)).toBeUndefined();
    expect(await db.cached_documents.get(803)).toBeDefined();
  });

  it("meets performance gate: 1 warmup + 10 runs median < 50ms", async () => {
    trackTestUserId(1);
    const db = (await openUserDb(1))!;
    for (let d = 1; d <= 20; d += 1) {
      const paras = Array.from({ length: 25 }, (_, i) => ({
        id: d * 100 + i,
        text: `重庆文理学院课程考核规定第${i}条：挂科重修、绩点计算、奖学金评定细则与毕业设计答辩要求。`,
      }));
      await cacheReaderDocument(db, makeDoc(d, `手册${d}`, paras));
    }

    // 1 warmup
    await searchOfflineBm25(db, "挂科 绩点 奖学金");

    const timings: number[] = [];
    for (let r = 0; r < 10; r += 1) {
      const t0 = performance.now();
      const hits = await searchOfflineBm25(db, "挂科 毕业设计 奖学金");
      timings.push(performance.now() - t0);
      expect(hits.length).toBeGreaterThan(0);
    }
    const sorted = [...timings].sort((a, b) => a - b);
    const medianMs = (sorted[4] + sorted[5]) / 2;
    console.info(`[h6-bm25] 10-run timings(ms)=${timings.map((t) => t.toFixed(2)).join(",")} median=${medianMs.toFixed(2)}ms`);
    expect(medianMs).toBeLessThan(50);
  });

  it("enforces <=50 doc cap in cacheDocumentCatalog and rejects oversized single-doc full caching (>5MB / >2000 chunks)", async () => {
    trackTestUserId(1);
    const db = (await openUserDb(1))!;

    const catalogDocs: LibraryDocument[] = Array.from({ length: 51 }, (_, idx) => ({
      id: idx + 1,
      title: `目录文档-${idx + 1}`,
      category: "教务规定",
      scope: "campus",
      status: "published",
      is_demo: false,
      created_at: "2026-11-24T00:00:00Z",
      version_count: 1,
      published_count: 1,
      latest_version: null,
      versions: [],
      available_scopes: [],
    }));
    await cacheDocumentCatalog(db, catalogDocs);
    expect(await db.cached_documents.count()).toBeLessThanOrEqual(MAX_CACHED_DOCS);

    const oversizedDoc = makeDoc(100, "超限大文档", [
      { id: 10001, text: "X".repeat(MAX_CACHED_BYTES + 1) },
    ]);
    await cacheReaderDocument(db, oversizedDoc);
    const cached = await db.cached_documents.get(100);
    expect(!cached || (cached.char_count <= MAX_CACHED_BYTES && cached.reader === null)).toBe(true);
    expect(await db.cached_search_chunks.where("doc_id").equals(100).count()).toBe(0);

    const tooManyChunksDoc = makeDoc(
      101,
      "超切片文档",
      Array.from({ length: MAX_CACHED_CHUNKS + 1 }, (_, i) => ({
        id: 20000 + i,
        text: `段落 ${i}`,
      })),
    );
    await cacheReaderDocument(db, tooManyChunksDoc);
    expect(await db.cached_search_chunks.where("doc_id").equals(101).count()).toBe(0);
  });

  it("invalidates in-memory BM25 corpus index immediately after clearPrivacyScopesLocal removes personal_documents", async () => {
    trackTestUserId(1);
    const db = (await openUserDb(1))!;

    await cacheReaderDocument(
      db,
      makeDoc(
        200,
        "个人隐私文档",
        [{ id: 2001, text: "这是个人私有保密暗语QWE99，删后绝不可再命中" }],
        "personal",
      ),
    );
    await cacheReaderDocument(
      db,
      makeDoc(
        201,
        "校园公开制度",
        [{ id: 2011, text: "这是校园公示规章制度RTY88，清除个人资料后仍应保留" }],
        "campus",
      ),
    );

    // Search first to warm in-memory BM25 corpus index
    const hitsBefore = await searchOfflineBm25(db, "私有保密暗语QWE99");
    expect(hitsBefore).toHaveLength(1);

    await clearPrivacyScopesLocal(db, ["personal_documents"], 1, getRuntimeAuthEpoch());
    expect(await db.cached_search_chunks.where("scope").equals("personal").count()).toBe(0);

    // Must return 0 hits even without manual invalidation or DB close
    const hitsAfter = await searchOfflineBm25(db, "私有保密暗语QWE99");
    expect(hitsAfter).toHaveLength(0);

    // Campus doc stays searchable
    const campusHits = await searchOfflineBm25(db, "公示规章制度RTY88");
    expect(campusHits).toHaveLength(1);
  });
});
