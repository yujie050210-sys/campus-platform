<script setup lang="ts">
import { getActivePinia } from "pinia";
import { useCampusPreferences } from "../campus/preferences";

import { computed, nextTick, ref, watch } from "vue";
import { RouterLink, useRoute, useRouter } from "vue-router";
import { ArrowLeft, RefreshCw } from "lucide-vue-next";
import { api, ApiError, formatDate, libraryFileUrl } from "../api/client";
import type { ReaderDocument, ReaderParagraph } from "../api/types";
import { cacheReaderDocument } from "../offline/bm25";
import {
  getActiveLocalDb,
  getActiveOfflineUserId,
  getRuntimeAuthEpoch,
} from "../offline/db";
import {
  getAuthSessionGen,
  isBrowserOnline,
  isNetworkError,
  isSessionStaleError,
} from "../offline/network";
import {
  getOfflinePdfBlob,
  removeDocumentLocalCaches,
} from "../offline/repository";
import CitationPopover from "../components/v3/CitationPopover.vue";
import VersionDiffCard from "../components/v3/VersionDiffCard.vue";
import CiteChip from "../components/v3/CiteChip.vue";
import EmptyState from "../components/EmptyState.vue";
import PdfHighlightViewer from "../components/library/PdfHighlightViewer.vue";
import WikiWorkspace from "../components/library/WikiWorkspace.vue";

const route = useRoute();
const router = useRouter();

const doc = ref<ReaderDocument | null>(null);
const loading = ref(true);
const error = ref("");
const activeCite = ref<ReaderParagraph | null>(null);
const showDiff = ref(false);
const triggerEl = ref<HTMLElement | null>(null);

const activeTab = ref<"chunks" | "pdf" | "wiki">("chunks");
const pdfPage = ref<number>(1);
const pdfBbox = ref<[number, number, number, number] | null>(null);
const pdfPageWidth = ref<number | null>(null);
const pdfPageHeight = ref<number | null>(null);
const offlinePdfData = ref<ArrayBuffer | null>(null);
const offlinePdfVersionId = ref<number | null>(null);
const offlineReadOnlyNotice = ref(false);
const pdfFallbackNotice = ref("");

const docId = computed(() => Number(route.params.docId));
const campusPrefs=getActivePinia()?useCampusPreferences():null
watch(doc,value=>{
  if(campusPrefs && value && docId.value)campusPrefs.reading=[docId.value,...campusPrefs.reading.filter(n=>n!==docId.value)].slice(0,15)
})
const selectedVersionId = computed(() => {
  const raw = Array.isArray(route.query.version) ? route.query.version[0] : route.query.version;
  const parsed = Number(raw);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
});

const isPdfDocument = computed(
  () => doc.value?.version?.file_type?.toLowerCase() === "pdf",
);

/** P1-6 硬门控：仅当服务端真实页数预检明确允许（1 <= pdf_page_count <= 500）时才允许挂载 PDF 阅读器调用 getDocument()。 */
const canPreviewPdf = computed(
  () => Boolean(isPdfDocument.value && doc.value?.version?.pdf_preview_allowed === true),
);

const pdfBlockedReason = computed(() => {
  if (!doc.value || !isPdfDocument.value) return "";
  if (doc.value.version.pdf_preview_allowed === true) return "";
  if (doc.value.version.pdf_preview_allowed === false) {
    const count = doc.value.version.pdf_page_count;
    if (typeof count === "number" && count > 500) {
      return `该 PDF 实际共 ${count} 页，超过 500 页在线预览上限，已在解析前自动回退至切片视图。`;
    }
    return "该 PDF 原件元数据不可读或超出安全预览门控，已自动回退至切片视图。";
  }
  return "";
});

const pdfFileUrl = computed(() => {
  if (!doc.value) return "";
  return libraryFileUrl(doc.value.id, doc.value.version?.id);
});

function parseBboxQuery(raw: unknown): [number, number, number, number] | null {
  const str = Array.isArray(raw) ? raw[0] : raw;
  if (typeof str !== "string" || !str.trim()) return null;
  const parts = str.split(",").map((s) => Number(s.trim()));
  if (parts.length !== 4 || parts.some((n) => !Number.isFinite(n))) return null;
  return [parts[0], parts[1], parts[2], parts[3]];
}

function lookupPageDimensions(pageNum: number): { width: number | null; height: number | null } {
  for (const sec of doc.value?.sections ?? []) {
    for (const para of sec.paragraphs ?? []) {
      const p = para.locator?.page ?? para.page;
      if (p === pageNum && para.locator?.page_width && para.locator?.page_height) {
        return {
          width: para.locator.page_width,
          height: para.locator.page_height,
        };
      }
    }
  }
  return { width: null, height: null };
}

function syncPdfStateFromQuery() {
  const rawView = Array.isArray(route.query.view) ? route.query.view[0] : route.query.view;
  const rawPage = Array.isArray(route.query.page) ? route.query.page[0] : route.query.page;
  const parsedPage = Number(rawPage);
  if (Number.isInteger(parsedPage) && parsedPage >= 1) {
    pdfPage.value = parsedPage;
  } else {
    pdfPage.value = 1;
  }
  const parsedBbox = parseBboxQuery(route.query.bbox);
  pdfBbox.value = parsedBbox;
  const dims = lookupPageDimensions(pdfPage.value);
  pdfPageWidth.value = dims.width;
  pdfPageHeight.value = dims.height;

  if (rawView === "pdf") {
    if (canPreviewPdf.value) {
      activeTab.value = "pdf";
    } else {
      activeTab.value = "chunks";
    }
  } else if (rawView === "wiki" && doc.value?.scope === "personal") {
    activeTab.value = "wiki";
  } else {
    activeTab.value = "chunks";
  }
}

async function hydrateOfflinePdfBlob() {
  offlinePdfData.value = null;
  offlinePdfVersionId.value = null;
  const db = getActiveLocalDb();
  if (!db || !doc.value || !isPdfDocument.value) return;
  const targetVersionId = doc.value.version?.id;
  if (targetVersionId == null || !Number.isFinite(targetVersionId) || targetVersionId <= 0) {
    return;
  }
  try {
    const blobRow = await getOfflinePdfBlob(db, doc.value.id, targetVersionId);
    // P1-1：严格校验同文档同版本，绝不跨版使用其他版本的离线 PDF
    if (blobRow && blobRow.doc_id === doc.value.id && blobRow.version_id === targetVersionId) {
      offlinePdfData.value = blobRow.data;
      offlinePdfVersionId.value = blobRow.version_id;
    }
  } catch {
    offlinePdfData.value = null;
    offlinePdfVersionId.value = null;
  }
}

async function applyOfflineCachedReader(
  cached: { reader: ReaderDocument | null } | undefined,
): Promise<boolean> {
  if (!cached?.reader) {
    doc.value = null;
    offlinePdfData.value = null;
    offlinePdfVersionId.value = null;
    error.value = "该文档尚未缓存离线阅读";
    return false;
  }
  // P1-1：离线模式下若显式请求了 selectedVersionId 且与本地缓存版本不一致，禁止渲染旧版本
  if (
    selectedVersionId.value != null &&
    cached.reader.version?.id !== selectedVersionId.value
  ) {
    doc.value = null;
    offlinePdfData.value = null;
    offlinePdfVersionId.value = null;
    const cachedNo = cached.reader.version?.version_no;
    error.value = `所请求的版本（#${selectedVersionId.value}）未离线缓存${
      cachedNo ? `（当前仅缓存了 v${cachedNo}）` : ""
    }，请联网后查看。`;
    return false;
  }
  doc.value = cached.reader;
  offlineReadOnlyNotice.value = true;
  await hydrateOfflinePdfBlob();
  syncPdfStateFromQuery();
  return true;
}

const versionLabel = computed(() => {
  const version = doc.value?.version;
  if (!version) return "";
  const publisher = version.publisher || "发布单位未标注";
  const effective = version.effective_at ? `${formatDate(version.effective_at)} 生效` : "未标注生效日期";
  return `v${version.version_no} · ${publisher} · ${effective}`;
});

const diffOldLabel = computed(() =>
  doc.value?.previous_version_no ? `v${doc.value.previous_version_no}` : "—",
);

async function load() {
  loading.value = true;
  error.value = "";
  activeCite.value = null;
  showDiff.value = false;
  offlinePdfData.value = null;
  offlinePdfVersionId.value = null;
  offlineReadOnlyNotice.value = false;
  pdfFallbackNotice.value = "";
  const db = getActiveLocalDb();
  const capturedUserId = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  const capturedAuthGen = getAuthSessionGen();
  const isStale = () =>
    capturedAuthGen !== getAuthSessionGen() ||
    (db != null &&
      (getActiveLocalDb() !== db ||
        getActiveOfflineUserId() !== capturedUserId ||
        getRuntimeAuthEpoch() !== capturedEpoch));
  if (!isBrowserOnline() && db) {
    try {
      const cached = await db.cached_documents.get(docId.value);
      if (isStale()) return;
      await applyOfflineCachedReader(cached);
    } catch {
      doc.value = null;
      error.value = "读取离线文档失败";
    } finally {
      loading.value = false;
    }
    return;
  }
  try {
    const query = selectedVersionId.value ? `?version=${selectedVersionId.value}` : "";
    const loadedDoc = await api<ReaderDocument>(`/library/${docId.value}${query}`);
    if (isStale()) {
      return;
    }
    doc.value = loadedDoc;
    await hydrateOfflinePdfBlob();
    syncPdfStateFromQuery();
    if (db && capturedUserId != null && doc.value) {
      void cacheReaderDocument(
        db,
        doc.value,
        null,
        undefined,
        capturedUserId,
        capturedEpoch,
      ).catch(() => {});
    }
  } catch (err) {
    if (isSessionStaleError(err) || isStale()) {
      return;
    }
    // D6 跨设备撤销：在线打开遇 404 时立即清除本地残留文档、切片与离线 PDF Blob 并失效 BM25
    if (err instanceof ApiError && err.status === 404 && db && capturedUserId != null) {
      void removeDocumentLocalCaches(db, docId.value, capturedUserId, capturedEpoch).catch(() => {});
    }
    if (isNetworkError(err) && db) {
      const cached = await db.cached_documents.get(docId.value);
      if (isStale()) return;
      await applyOfflineCachedReader(cached);
      return;
    }
    doc.value = null;
    error.value = err instanceof ApiError ? err.message : "文档加载失败，请稍后重试";
  } finally {
    loading.value = false;
  }
}

function selectVersion(versionId: number) {
  if (doc.value?.version.id === versionId) return;
  // 切换版本时清空旧高亮框、页码与离线 PDF 引用，避免跨版坐标或内容错位
  pdfBbox.value = null;
  pdfPage.value = 1;
  offlinePdfData.value = null;
  offlinePdfVersionId.value = null;
  const nextQuery: Record<string, unknown> = { ...route.query, version: String(versionId) };
  delete nextQuery.bbox;
  delete nextQuery.page;
  router.replace({ query: nextQuery as Record<string, string> });
}

function switchTab(tab: "chunks" | "pdf" | "wiki") {
  if (tab === "pdf" && !canPreviewPdf.value) {
    pdfFallbackNotice.value = pdfBlockedReason.value || "当前文档不支持 PDF 原件预览，已保持切片视图。";
    activeTab.value = "chunks";
    return;
  }
  activeTab.value = tab;
}

function jumpToParagraphPdf(paragraph: ReaderParagraph) {
  if (!canPreviewPdf.value) return;
  const pageNum = paragraph.locator?.page ?? paragraph.page ?? 1;
  pdfPage.value = pageNum;
  pdfBbox.value = paragraph.locator?.bbox ?? paragraph.bbox ?? null;
  pdfPageWidth.value = paragraph.locator?.page_width ?? null;
  pdfPageHeight.value = paragraph.locator?.page_height ?? null;
  activeTab.value = "pdf";
}

function handlePdfFallback(reason: string) {
  pdfFallbackNotice.value = reason;
  activeTab.value = "chunks";
}

function handleWikiOpenDocPage(payload: { docId: number; versionId?: number | null; page: number }) {
  if (payload.docId === doc.value?.id && canPreviewPdf.value) {
    pdfPage.value = payload.page;
    pdfBbox.value = null;
    activeTab.value = "pdf";
    return;
  }
  router.push({
    path: `/library/${payload.docId}`,
    query: {
      ...(payload.versionId ? { version: String(payload.versionId) } : {}),
      view: "pdf",
      page: String(payload.page),
    },
  });
}

async function openCite(paragraph: ReaderParagraph, event: Event) {
  triggerEl.value = event.currentTarget as HTMLElement | null;
  activeCite.value = paragraph;
  await nextTick();
}

async function closeCite() {
  activeCite.value = null;
  await nextTick();
  triggerEl.value?.focus();
}

function onParagraphKey(event: KeyboardEvent, paragraph: ReaderParagraph) {
  if (!paragraph.hit) return;
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    openCite(paragraph, event);
  }
}

watch([docId, selectedVersionId], load, { immediate: true });
watch(
  () => [route.query.view, route.query.page, route.query.bbox],
  () => {
    if (doc.value) {
      syncPdfStateFromQuery();
    }
  },
);
</script>

<template>
  <div class="reader">
    <div class="reader__main">
      <div class="reader__bar">
        <RouterLink to="/library" class="reader__back">
          <ArrowLeft :size="13" /> 学习资料
        </RouterLink>
        <div v-if="doc" class="reader__bar-actions">
          <span v-if="doc.is_demo" class="tag tag-warning">演示资料</span>
          <button
            type="button"
            class="reader__diff-toggle"
            :aria-expanded="showDiff"
            aria-controls="reader-version-diff"
            @click="showDiff = !showDiff"
          >
            版本差异
          </button>
        </div>
      </div>

      <div v-if="loading" class="reader__skeleton" aria-busy="true" aria-label="正在加载文档">
        <div class="skeleton" style="height: 30px; width: 52%" />
        <div class="skeleton" style="height: 16px; width: 72%" />
        <div class="skeleton" style="height: 150px" />
        <div class="skeleton" style="height: 150px" />
      </div>

      <div v-else-if="error" class="reader__error" role="alert">
        <p>{{ error }}</p>
        <button type="button" class="btn btn-sm" @click="load">
          <RefreshCw :size="13" /> 重试
        </button>
      </div>

      <template v-else-if="doc">
        <header class="reader__head">
          <h1 data-page-title tabindex="-1">{{ doc.title }}</h1>
          <div class="reader__meta">
            <CiteChip :text="versionLabel" />
            <span class="reader__category">{{ doc.category }}</span>
            <span class="reader__count">{{ doc.paragraph_count }} 个可检索片段</span>
          </div>
          <p v-if="!doc.applies" class="reader__notice">
            {{ doc.applies_reason }}。正文仍可查阅，引用前请核对适用版本。
          </p>
          <p v-else-if="doc.notice" class="reader__notice">{{ doc.notice }}</p>
          <p v-if="offlineReadOnlyNotice" class="reader__notice">
            当前正在阅读本机离线缓存副本；若该文档已在其他设备删除或撤回，恢复联网后将自动核销。
          </p>
          <p
            v-if="pdfBlockedReason || pdfFallbackNotice"
            class="reader__notice"
            data-testid="pdf-preview-blocked-banner"
          >
            {{ pdfFallbackNotice || pdfBlockedReason }}
          </p>
        </header>

        <div class="reader__tabs" role="tablist" aria-label="阅读视图切换">
          <button
            type="button"
            role="tab"
            class="reader__tab"
            :class="{ 'is-active': activeTab === 'chunks' }"
            :aria-selected="activeTab === 'chunks'"
            data-testid="reader-tab-chunks"
            @click="switchTab('chunks')"
          >
            解析切片
          </button>
          <button
            v-if="isPdfDocument"
            type="button"
            role="tab"
            class="reader__tab"
            :class="{ 'is-active': activeTab === 'pdf' }"
            :aria-selected="activeTab === 'pdf'"
            :disabled="!canPreviewPdf"
            data-testid="reader-tab-pdf"
            @click="switchTab('pdf')"
          >
            原件 PDF
          </button>
          <button
            v-if="doc.scope === 'personal'"
            type="button"
            role="tab"
            class="reader__tab"
            :class="{ 'is-active': activeTab === 'wiki' }"
            :aria-selected="activeTab === 'wiki'"
            data-testid="reader-tab-wiki"
            @click="switchTab('wiki')"
          >
            关联个人 Wiki
          </button>
        </div>

        <div v-if="doc.versions.length > 1" class="reader__versions" role="group" aria-label="选择文档版本">
          <span class="reader__versions-label">版本</span>
          <button
            v-for="item in doc.versions"
            :key="item.id"
            type="button"
            class="reader__version"
            :class="{ 'is-active': item.id === doc.version.id }"
            :aria-pressed="item.id === doc.version.id"
            @click="selectVersion(item.id)"
          >
            v{{ item.version_no }}<span v-if="item.grades.length"> · {{ item.grades.join("、") }}</span>
          </button>
        </div>

        <VersionDiffCard
          v-if="showDiff && doc.version_changes.length"
          id="reader-version-diff"
          :old-version="diffOldLabel"
          :new-version="`v${doc.version.version_no}`"
          :changes="doc.version_changes"
        />
        <p v-else-if="showDiff" id="reader-version-diff" class="reader__diff-empty">
          该版本是首个版本，或前后版本的结构化字段没有变化。
        </p>

        <PdfHighlightViewer
          v-if="activeTab === 'pdf' && canPreviewPdf"
          :doc-id="doc.id"
          :version-id="doc.version.id"
          :file-url="pdfFileUrl"
          :offline-data="offlinePdfData"
          :offline-data-version-id="offlinePdfVersionId"
          :initial-page="pdfPage"
          :highlight-bbox="pdfBbox"
          :highlight-page-width="pdfPageWidth"
          :highlight-page-height="pdfPageHeight"
          :offline="!isBrowserOnline()"
          @fallback-chunks="handlePdfFallback"
        />

        <WikiWorkspace
          v-else-if="activeTab === 'wiki' && doc.scope === 'personal'"
          :filter-doc-id="doc.id"
          compact
          @open-doc-page="handleWikiOpenDocPage"
        />

        <template v-else>
          <nav class="reader__toc" aria-label="文档目录">
            <b class="reader__toc-title">目录</b>
            <a v-for="section in doc.sections" :key="section.id" :href="`#${section.id}`">
              {{ section.heading }}
            </a>
          </nav>

          <EmptyState
            v-if="!doc.sections.length"
            title="暂无可阅读正文"
            :description="doc.notice || '该版本还在解析构建中，稍后再试。'"
            compact
          />

          <article v-else class="reader__body">
            <section v-for="section in doc.sections" :id="section.id" :key="section.id" class="reader__section">
              <h2>{{ section.heading }}</h2>
              <p
                v-for="paragraph in section.paragraphs"
                :key="paragraph.id"
                class="reader__para"
                :class="{ 'is-hit': paragraph.hit }"
                :role="paragraph.hit ? 'button' : undefined"
                :tabindex="paragraph.hit ? 0 : undefined"
                :aria-expanded="paragraph.hit ? activeCite?.id === paragraph.id : undefined"
                :aria-label="paragraph.hit ? `查看引用：${paragraph.text.slice(0, 24)}` : undefined"
                @click="paragraph.hit ? openCite(paragraph, $event) : undefined"
                @keydown="onParagraphKey($event, paragraph)"
              >
                {{ paragraph.text }}
                <span v-if="paragraph.hit" class="reader__hit">被引用 {{ paragraph.cited }} 次</span>
                <button
                  v-if="canPreviewPdf && (paragraph.locator?.page ?? paragraph.page)"
                  type="button"
                  class="reader__jump-pdf"
                  @click.stop="jumpToParagraphPdf(paragraph)"
                >
                  原件 p.{{ paragraph.locator?.page ?? paragraph.page }}
                </button>
              </p>
            </section>
          </article>
        </template>
      </template>
    </div>

    <aside v-if="activeCite" class="reader__side">
      <CitationPopover
        :text="activeCite.text"
        :source="doc?.title || ''"
        :version="`v${doc?.version.version_no}`"
        :effective-at="doc?.version.effective_at ? formatDate(doc.version.effective_at) : '未标注'"
        @close="closeCite"
      />
    </aside>
  </div>
</template>

<style scoped>
/* 外层：正文列 + 引用浮层列（浮层只在打开引用时出现）。 */
.reader {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 18px;
  align-items: start;
  padding: 4px 6px 30px;
}

.reader:has(> .reader__side) {
  grid-template-columns: minmax(0, 1fr) 320px;
}

/* 内层：目录 214px + 正文卡；其余块（抬头 / 标签 / 版本 / 差异 / PDF / Wiki）整行。 */
.reader__main {
  min-width: 0;
  display: grid;
  grid-template-columns: 214px minmax(0, 1fr);
  column-gap: 18px;
  row-gap: 14px;
  align-items: start;
}

.reader__main > * {
  grid-column: 1 / -1;
}

/* 只有「目录 + 正文（空态时是 EmptyState）」这一行开两列 */
.reader__main > .reader__toc {
  grid-column: 1;
}

.reader__main > .reader__body,
.reader__main > .empty {
  grid-column: 2;
}

.reader__side {
  position: sticky;
  top: calc(var(--nav-height) + var(--desktop-titlebar-h, 0px) + 12px);
}

.reader__bar {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 28px;
}

.reader__back {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  font-weight: 550;
  color: var(--accent-deep);
}

@media (hover: hover) and (pointer: fine) {

.reader__back:hover {
  color: var(--accent);
}
}

.reader__bar-actions {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
}

.reader__diff-toggle {
  height: 30px;
  padding: 0 13px;
  border: 0;
  border-radius: var(--r-pill);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  color: var(--ink-2);
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.reader__diff-toggle:hover {
  color: var(--ink);
}
}

.reader__diff-toggle[aria-expanded="true"] {
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  color: var(--accent-deep);
}

/* ---- 文档抬头 ---- */
.reader__head {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.reader__head h1 {
  font-family: var(--font-display);
  font-size: clamp(24px, 2.2vw, 30px);
  font-weight: 660;
  line-height: 1.2;
  letter-spacing: -0.02em;
  color: var(--ink);
  outline: none;
}

.reader__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  font-size: 12.5px;
  color: var(--ink-3);
}

/* CiteChip 的 .v3-cite 是 9.5px，在本页提到说明文字尺度 */
.reader__meta :deep(.v3-cite) {
  padding: 3px 10px;
  font-size: 12px;
}

.reader__notice {
  padding: 10px 14px;
  border-radius: var(--r-sm);
  background: var(--color-warning-bg);
  color: var(--color-warning);
  font-size: 12.5px;
  line-height: 1.6;
}

/* ---- 视图切换（与全局 .segmented 同形） ---- */
.reader__tabs {
  display: inline-flex;
  flex-wrap: wrap;
  align-self: flex-start;
  gap: 2px;
  padding: 3px;
  border-radius: var(--r-pill);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
}

.reader__tab {
  height: 30px;
  padding: 0 14px;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--ink-3);
  font-size: 13px;
  font-weight: 550;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.reader__tab:hover {
  color: var(--ink);
}
}

.reader__tab.is-active {
  background: var(--card-solid);
  color: var(--ink);
  font-weight: 600;
  border: 1px solid var(--line);
}

.reader__tab:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.reader__versions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.reader__versions-label {
  margin-right: 2px;
  font-size: 12px;
  color: var(--ink-3);
}

.reader__version {
  height: 28px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--r-pill);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  color: var(--ink-2);
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.reader__version:hover {
  color: var(--ink);
}
}

.reader__version.is-active {
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  color: var(--accent-deep);
  font-weight: 600;
}

.reader__diff-empty {
  padding: 12px 16px;
  border-radius: var(--r-sm);
  background: var(--well);
  color: var(--ink-3);
  font-size: 12.5px;
}

/* ---- 阅读区：目录侧栏 + 实底正文卡 ---- */
.reader__toc {
  position: sticky;
  top: calc(var(--nav-height) + var(--desktop-titlebar-h, 0px) + 14px);
  max-height: calc(100vh - var(--nav-height) - var(--desktop-titlebar-h, 0px) - 36px);
  overflow-y: auto;
  scrollbar-width: thin;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px;
  border-radius: var(--r-md);
  background: var(--card);
  border: 1px solid var(--line);
}

.reader__toc-title {
  margin: 4px 8px 6px;
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--ink-3);
}

.reader__toc a {
  padding: 8px 10px;
  border-radius: var(--r-sm);
  font-size: 13.5px;
  line-height: 1.4;
  color: var(--ink-2);
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.reader__toc a:hover {
  background: var(--well);
  color: var(--accent-deep);
}
}

.reader__body {
  min-width: 0;
  max-width: var(--reading-max);
  padding: 20px 26px 24px;
  border-radius: var(--r-md);
  background: var(--card-solid);
  border: 1px solid var(--line);
}

.reader__section {
  scroll-margin-top: 14px;
}

.reader__section + .reader__section {
  margin-top: 22px;
  padding-top: 20px;
  border-top: 1px solid var(--line);
}

.reader__section h2 {
  margin-bottom: 10px;
  font-size: 17px;
  font-weight: 650;
  line-height: 1.4;
  color: var(--ink);
  scroll-margin-top: 14px;
}

.reader__para {
  margin: 0 -10px;
  padding: 6px 10px;
  border-radius: var(--r-sm);
  font-size: 14px;
  line-height: 1.9;
  color: var(--ink-2);
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

.reader__para.is-hit {
  background: var(--accent-soft);
  box-shadow: inset 3px 0 0 var(--accent);
  color: var(--ink);
  cursor: pointer;
}

@media (hover: hover) and (pointer: fine) {

.reader__para.is-hit:hover {
  background: color-mix(in srgb, var(--accent) 20%, transparent);
}
}

.reader__para.is-hit:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 1px;
}

.reader__hit {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 8px;
  border-radius: var(--r-pill);
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  color: var(--accent-deep);
  font-size: 11px;
  line-height: 1.5;
  vertical-align: 1px;
  white-space: nowrap;
}

.reader__jump-pdf {
  margin-left: 6px;
  padding: 1px 8px;
  border: 0;
  border-radius: var(--r-pill);
  background: color-mix(in srgb, var(--good) 14%, transparent);
  color: var(--good);
  font-size: 11px;
  line-height: 1.5;
  cursor: pointer;
}

@media (hover: hover) and (pointer: fine) {

.reader__jump-pdf:hover {
  background: color-mix(in srgb, var(--good) 22%, transparent);
}
}

.reader__skeleton {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.reader__error {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 10px;
  padding: 18px 20px;
  border-radius: var(--r-md);
  background: var(--color-danger-bg);
  color: var(--color-danger);
  font-size: 13px;
}

@media (max-width: 1080px) {
  .reader,
  .reader:has(> .reader__side),
  .reader__main {
    grid-template-columns: minmax(0, 1fr);
  }

  .reader__main > .reader__toc,
  .reader__main > .reader__body,
  .reader__main > .empty {
    grid-column: 1 / -1;
  }

  .reader__side {
    position: fixed;
    top: auto;
    left: 12px;
    right: 12px;
    bottom: 12px;
    z-index: 40;
  }

  /* 浮层在窄屏是实底底部面板：玻璃预算只留给壳层 */
  .reader__side :deep(.v3-card) {
    max-width: none;
    padding: 16px;
    border-radius: var(--r-lg);
    background: var(--card-solid);
    border: 0;
    box-shadow: var(--shadow-hover), inset 0 0 0 1px var(--card-edge);
  }

  .reader__side :deep(.citation-popover) {
    max-width: none;
  }
}

@media (max-width: 833px) {
  .reader {
    padding: 4px 2px 22px;
  }

  .reader__head h1 {
    font-size: 20px;
  }

  .reader__toc {
    position: static;
    max-height: none;
    flex-direction: row;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    padding: 10px 12px;
  }

  .reader__toc-title {
    margin: 0 4px 0 0;
  }

  .reader__toc a {
    padding: 4px 10px;
    border-radius: var(--r-pill);
    background: var(--well);
    font-size: 12.5px;
  }

  .reader__body {
    padding: 18px 16px 20px;
    border-radius: var(--r-md);
  }

  .reader__para {
    font-size: 13.5px;
  }
}
</style>
