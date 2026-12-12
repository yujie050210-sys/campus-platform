import type {
  LibraryDocument,
  OfflineSearchHit,
  ReaderDocument,
} from "../api/types";
import {
  assertWriteGate,
  getRuntimeAuthEpoch,
  registerDbCacheInvalidator,
  type CampusLocalDB,
} from "./db";
import { expandQueryTokens, tokenizeText } from "./tokenizer";
import type { CachedDocument, CachedSearchChunk } from "./types";

export const BM25_K1 = 1.5;
export const BM25_B = 0.75;
export const MAX_CACHED_DOCS = 50;
export const MAX_CACHED_CHUNKS = 2000;
export const MAX_CACHED_BYTES = 5 * 1024 * 1024;

interface IndexedChunk {
  chunk: CachedSearchChunk;
  tf: Map<string, number>;
  dl: number;
  kind?: "chunk" | "wiki";
  wiki_slug?: string | null;
  wiki_client_uuid?: string | null;
}

interface CorpusIndex {
  dbName: string;
  indexedDocs: IndexedChunk[];
  avgdl: number;
  df: Map<string, number>;
  totalDocs: number;
}

let cachedIndex: CorpusIndex | null = null;

export function invalidateBm25Cache(): void {
  cachedIndex = null;
}

registerDbCacheInvalidator(invalidateBm25Cache);

function utf8ByteLength(text: string): number {
  if (typeof TextEncoder !== "undefined") {
    return new TextEncoder().encode(text).byteLength;
  }
  return text.length * 2;
}

function buildSnippet(text: string, query: string): string {
  const clean = text.trim();
  if (clean.length <= 140) return clean;
  const lower = clean.toLowerCase();
  const firstWord = query.trim().toLowerCase().slice(0, 8);
  const idx = firstWord ? lower.indexOf(firstWord) : -1;
  if (idx <= 30) return `${clean.slice(0, 140)}…`;
  const start = Math.max(0, idx - 30);
  const end = Math.min(clean.length, start + 140);
  return `${start > 0 ? "…" : ""}${clean.slice(start, end)}${end < clean.length ? "…" : ""}`;
}

/** Enforce document-level LRU limits (<=50 docs, <=2000 chunks, <=5MB) cascading chunk deletes by doc_id. */
async function enforceLruInTx(
  db: CampusLocalDB,
  keepDocId: number | null,
): Promise<boolean> {
  const docs = await db.cached_documents.orderBy("cached_at").toArray();
  const chunks = await db.cached_search_chunks.toArray();
  const chunkCountByDoc = new Map<number, number>();
  const chunkBytesByDoc = new Map<number, number>();

  let totalChunks = 0;
  for (const c of chunks) {
    const b = utf8ByteLength(c.text) + utf8ByteLength(c.section_heading);
    totalChunks += 1;
    chunkCountByDoc.set(c.doc_id, (chunkCountByDoc.get(c.doc_id) ?? 0) + 1);
    chunkBytesByDoc.set(c.doc_id, (chunkBytesByDoc.get(c.doc_id) ?? 0) + b);
  }
  const docBytes = (d: CachedDocument): number =>
    Math.max(chunkBytesByDoc.get(d.doc_id) ?? 0, d.char_count);

  let totalBytes = 0;
  for (const d of docs) {
    totalBytes += docBytes(d);
  }

  let docCount = docs.length;
  let evicted = false;
  for (const doc of docs) {
    if (
      docCount <= MAX_CACHED_DOCS &&
      totalChunks <= MAX_CACHED_CHUNKS &&
      totalBytes <= MAX_CACHED_BYTES
    ) {
      break;
    }
    if (keepDocId != null && doc.doc_id === keepDocId) continue;
    await db.cached_documents.delete(doc.doc_id);
    await db.cached_search_chunks.where("doc_id").equals(doc.doc_id).delete();
    evicted = true;
    docCount -= 1;
    totalChunks -= chunkCountByDoc.get(doc.doc_id) ?? 0;
    totalBytes -= docBytes(doc);
  }
  return evicted;
}

export async function cacheDocumentCatalog(
  db: CampusLocalDB,
  docs: LibraryDocument[],
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<void> {
  const userId = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, userId, epoch);

  const baseMs = Date.now();
  let evicted = false;
  await db.transaction(
    "rw",
    [db.cached_documents, db.cached_search_chunks, db.sync_meta],
    async () => {
      await assertWriteGate(db, userId, epoch);
      for (let i = 0; i < docs.length; i += 1) {
        const d = docs[i];
        const existing = await db.cached_documents.get(d.id);
        const scope: "personal" | "campus" =
          d.scope === "personal" ? "personal" : "campus";
        await db.cached_documents.put({
          doc_id: d.id,
          scope,
          title: d.title,
          category: d.category,
          updated_at: d.latest_version?.updated_at ?? d.created_at,
          cached_at: existing?.cached_at ?? new Date(baseMs + i).toISOString(),
          char_count: existing?.char_count ?? 0,
          version_id: d.latest_version?.id ?? existing?.version_id ?? null,
          version_no: d.latest_version?.version_no ?? existing?.version_no ?? null,
          meta: d,
          reader: existing?.reader ?? null,
        });
      }
      evicted = await enforceLruInTx(db, null);
    },
  );
  if (evicted) {
    invalidateBm25Cache();
  }
}

export async function cacheReaderDocument(
  db: CampusLocalDB,
  reader: ReaderDocument,
  meta?: LibraryDocument | null,
  cachedAtIso?: string,
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<void> {
  const userId = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, userId, epoch);

  const nowIso = cachedAtIso ?? new Date().toISOString();
  const scope: "personal" | "campus" =
    reader.scope === "personal" ? "personal" : "campus";

  const newChunks: CachedSearchChunk[] = [];
  let charCount = 0;
  let chunkBytes = 0;
  for (const sec of reader.sections ?? []) {
    for (const para of sec.paragraphs ?? []) {
      charCount += para.text.length;
      chunkBytes += utf8ByteLength(para.text) + utf8ByteLength(sec.heading);
      newChunks.push({
        chunk_key: `${reader.id}:${reader.version.id}:${sec.id}:${para.id}`,
        doc_id: reader.id,
        version_id: reader.version.id,
        scope,
        doc_title: reader.title,
        version_no: reader.version.version_no,
        section_id: sec.id,
        section_heading: sec.heading,
        paragraph_id: para.id,
        page: para.page,
        locator_text: para.locator_text,
        text: para.text,
      });
    }
  }

  const docBytes = Math.max(charCount, chunkBytes);
  // Single-document cap guard: never persist oversized full reader body or chunks over 5MB / 2000 chunks.
  if (
    charCount > MAX_CACHED_BYTES ||
    docBytes > MAX_CACHED_BYTES ||
    newChunks.length > MAX_CACHED_CHUNKS
  ) {
    await db.transaction(
      "rw",
      [db.cached_documents, db.cached_search_chunks, db.sync_meta],
      async () => {
        await assertWriteGate(db, userId, epoch);
        await db.cached_search_chunks.where("doc_id").equals(reader.id).delete();
        const existing = await db.cached_documents.get(reader.id);
        if (existing) {
          await db.cached_documents.put({
            ...existing,
            scope,
            title: reader.title,
            category: reader.category,
            updated_at: reader.version.updated_at ?? reader.version.created_at ?? nowIso,
            cached_at: nowIso,
            char_count: 0,
            version_id: reader.version.id,
            version_no: reader.version.version_no,
            meta: meta ?? existing.meta ?? null,
            reader: null,
          });
          await enforceLruInTx(db, null);
        }
      },
    );
    invalidateBm25Cache();
    return;
  }

  await db.transaction(
    "rw",
    [db.cached_documents, db.cached_search_chunks, db.sync_meta],
    async () => {
      await assertWriteGate(db, userId, epoch);
      const existing = await db.cached_documents.get(reader.id);
      const record: CachedDocument = {
        doc_id: reader.id,
        scope,
        title: reader.title,
        category: reader.category,
        updated_at: reader.version.updated_at ?? reader.version.created_at ?? nowIso,
        cached_at: nowIso,
        char_count: charCount,
        version_id: reader.version.id,
        version_no: reader.version.version_no,
        meta: meta ?? existing?.meta ?? null,
        reader,
      };
      await db.cached_documents.put(record);
      await db.cached_search_chunks.where("doc_id").equals(reader.id).delete();
      if (newChunks.length > 0) {
        await db.cached_search_chunks.bulkPut(newChunks);
      }
      await enforceLruInTx(db, reader.id);
    },
  );
  invalidateBm25Cache();
}

export async function removeCachedDoc(
  db: CampusLocalDB,
  docId: number,
  expectedUserId?: number,
  expectedEpoch?: number,
): Promise<void> {
  const userId = expectedUserId ?? db.ownerUserId;
  const epoch = expectedEpoch ?? getRuntimeAuthEpoch();
  await assertWriteGate(db, userId, epoch);

  await db.transaction(
    "rw",
    [db.cached_documents, db.cached_search_chunks, db.sync_meta],
    async () => {
      await assertWriteGate(db, userId, epoch);
      await db.cached_documents.delete(docId);
      await db.cached_search_chunks.where("doc_id").equals(docId).delete();
    },
  );
  invalidateBm25Cache();
}

async function getOrBuildIndex(db: CampusLocalDB): Promise<CorpusIndex> {
  if (cachedIndex && cachedIndex.dbName === db.name) {
    return cachedIndex;
  }
  const allChunks = await db.cached_search_chunks.toArray();
  const indexedDocs: IndexedChunk[] = [];
  const df = new Map<string, number>();
  let totalLength = 0;

  for (const chunk of allChunks) {
    const tokens = tokenizeText(`${chunk.doc_title} ${chunk.section_heading} ${chunk.text}`);
    const tf = new Map<string, number>();
    for (const tok of tokens) {
      tf.set(tok, (tf.get(tok) ?? 0) + 1);
    }
    for (const tok of tf.keys()) {
      df.set(tok, (df.get(tok) ?? 0) + 1);
    }
    totalLength += tokens.length;
    indexedDocs.push({ chunk, tf, dl: tokens.length || 1 });
  }

  // M3-D：合并索引未删除的个人 Wiki 页面（仅属 personal 域，campus 检索严格隔离）
  const wikiRows = db.personal_wiki_pages
    ? await db.personal_wiki_pages.toArray()
    : [];
  for (const page of wikiRows) {
    if (page.deleted_at) continue;
    const text = `${page.title} ${page.category} ${page.body_md}`;
    const tokens = tokenizeText(text);
    const tf = new Map<string, number>();
    for (const tok of tokens) {
      tf.set(tok, (tf.get(tok) ?? 0) + 1);
    }
    for (const tok of tf.keys()) {
      df.set(tok, (df.get(tok) ?? 0) + 1);
    }
    totalLength += tokens.length;
    indexedDocs.push({
      chunk: {
        chunk_key: `wiki:${page.client_uuid}`,
        doc_id: page.server_id ?? page.local_id,
        version_id: page.version ?? 0,
        scope: "personal",
        doc_title: page.title,
        version_no: page.version ?? 1,
        section_id: "wiki",
        section_heading: page.category || "个人 Wiki",
        paragraph_id: 0,
        page: null,
        locator_text: `Wiki · ${page.slug}`,
        text: page.body_md,
      },
      tf,
      dl: tokens.length || 1,
      kind: "wiki",
      wiki_slug: page.slug,
      wiki_client_uuid: page.client_uuid,
    });
  }

  const index: CorpusIndex = {
    dbName: db.name,
    indexedDocs,
    avgdl: indexedDocs.length > 0 ? totalLength / indexedDocs.length : 1,
    df,
    totalDocs: indexedDocs.length,
  };
  cachedIndex = index;
  return index;
}

/** Deterministic offline BM25 search with synonym expansion and score DESC / doc_id ASC / paragraph_id ASC tie-break. */
export async function searchOfflineBm25(
  db: CampusLocalDB,
  query: string,
  options: { scope?: "all" | "personal" | "campus"; limit?: number } = {},
): Promise<OfflineSearchHit[]> {
  const trimmed = query.trim();
  if (!trimmed) return [];
  const queryWeights = expandQueryTokens(trimmed);
  if (queryWeights.size === 0) return [];

  const index = await getOrBuildIndex(db);
  if (index.totalDocs === 0) return [];

  const scopeFilter = options.scope && options.scope !== "all" ? options.scope : null;
  const limit = options.limit ?? 10;
  const N = index.totalDocs;
  const avgdl = index.avgdl || 1;
  const results: OfflineSearchHit[] = [];

  for (const item of index.indexedDocs) {
    if (scopeFilter && item.chunk.scope !== scopeFilter) continue;
    let score = 0;
    for (const [term, qWeight] of queryWeights.entries()) {
      const freq = item.tf.get(term);
      if (!freq) continue;
      const docFreq = index.df.get(term) ?? 0;
      const idf = Math.log(1 + (N - docFreq + 0.5) / (docFreq + 0.5));
      const denom = freq + BM25_K1 * (1 - BM25_B + BM25_B * (item.dl / avgdl));
      const termScore = idf * ((freq * (BM25_K1 + 1)) / denom);
      score += qWeight * termScore;
    }
    if (score > 0) {
      const hit: OfflineSearchHit = {
        doc_id: item.chunk.doc_id,
        doc_title: item.chunk.doc_title,
        scope: item.chunk.scope,
        version_no: item.chunk.version_no,
        section_id: item.chunk.section_id,
        section_heading: item.chunk.section_heading,
        paragraph_id: item.chunk.paragraph_id,
        page: item.chunk.page,
        locator_text: item.chunk.locator_text,
        snippet: buildSnippet(item.chunk.text, trimmed),
        score: Number(score.toFixed(6)),
      };
      if (item.kind === "wiki") {
        hit.kind = "wiki";
        hit.wiki_slug = item.wiki_slug ?? null;
        hit.wiki_client_uuid = item.wiki_client_uuid ?? null;
      }
      results.push(hit);
    }
  }

  results.sort(
    (a, b) =>
      b.score - a.score ||
      a.doc_id - b.doc_id ||
      a.paragraph_id - b.paragraph_id,
  );
  return results.slice(0, limit);
}
