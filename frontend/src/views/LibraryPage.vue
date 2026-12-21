<script setup lang="ts">
import {useCampusPreferences} from '../campus/preferences'
import {getActivePinia} from 'pinia'
const campusPrefs=getActivePinia()?useCampusPreferences():null
import { computed, inject, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { routeLocationKey, routerKey } from "vue-router";
import { ElMessage } from "element-plus";
import { FileText, RefreshCw, Trash2, Upload, BookOpen, Download, Search, Sparkles } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import EmptyState from "../components/EmptyState.vue";
import StatusTag from "../components/StatusTag.vue";
import WikiWorkspace from "../components/library/WikiWorkspace.vue";
import { usePersonalUploadTask, type PersonalUploadPhase } from "../composables/usePersonalUploadTask";
import { api, apiBlob, ApiError, formatDate, newIdempotencyKey } from "../api/client";
import type {
  LibraryDocument,
  LlmMode,
  LlmSettings,
  OfflineSearchHit,
  ReaderDocument,
  WikiCompileTask,
} from "../api/types";
import { compilePersonalWiki, getWikiCompileTask } from "../api/wiki";
import {
  getActiveLocalDb,
  getActiveOfflineUserId,
  getRuntimeAuthEpoch,
  WriteGateError,
} from "../offline/db";
import {
  getAuthSessionGen,
  isBrowserOnline,
  isNetworkError,
  isOnlineRef,
  isSessionStaleError,
} from "../offline/network";
import {
  cacheDocumentCatalog,
  cacheReaderDocument,
  searchOfflineBm25,
} from "../offline/bm25";
import {
  listOfflinePdfBlobDocIds,
  reconcilePersonalDocCachesLocal,
  removeDocumentLocalCaches,
  removeOfflinePdfBlob,
  saveOfflinePdfBlob,
} from "../offline/repository";
import { triggerPushDebounced } from "../offline/syncEngine";

type LibraryTab = "personal" | "campus" | "wiki";

const route = inject(routeLocationKey, null);
const router = inject(routerKey, null);

const scope = ref<LibraryTab>("personal");
const activeWikiSlug = ref("");
const items = ref<LibraryDocument[]>([]);
const loading = ref(false);
const error = ref("");
const fileInput = ref<HTMLInputElement | null>(null);
const pickedFile = ref<File | null>(null);
const title = ref("");
const busyId = ref<number | null>(null);

const uploadTracker = usePersonalUploadTask({
  onSucceeded: async () => {
    ElMessage.success("资料已上传并完成解析");
    triggerPushDebounced();
    if (scope.value === "personal") {
      await load();
    }
  },
  onManualListRefresh: async () => {
    if (scope.value === "personal") {
      await load();
    }
  },
});

const uploading = computed(() => uploadTracker.state.phase === "uploading");

function uploadPhaseStatus(phase: PersonalUploadPhase): string {
  const map: Record<PersonalUploadPhase, string> = {
    idle: "",
    uploading: "processing",
    queued: "queued",
    running: "processing",
    succeeded: "succeeded",
    failed: "failed",
    canceled: "canceled",
    unconfirmed: "pending",
  };
  return map[phase];
}

function uploadPhaseLabel(phase: PersonalUploadPhase): string {
  const map: Record<PersonalUploadPhase, string> = {
    idle: "",
    uploading: "上传中",
    queued: "排队中",
    running: "解析中",
    succeeded: "解析完成",
    failed: "解析失败",
    canceled: "已取消",
    unconfirmed: "状态待确认",
  };
  return map[phase];
}
const cachedDocIds = ref<Set<number>>(new Set());
const cachedPdfDocIds = ref<Set<number>>(new Set());
const cachingId = ref<number | null>(null);
const cachingPdfId = ref<number | null>(null);
const searchQuery = ref("");
const searchHits = ref<OfflineSearchHit[]>([]);
const searchedOnce = ref(false);

const selectedDocIds = ref<number[]>([]);
const llmMode = ref<LlmMode | null>(null);
const llmSettingsLoaded = ref(false);
const compiling = ref(false);
const compileTask = ref<WikiCompileTask | null>(null);
const compileError = ref("");
let pollTimer: ReturnType<typeof setTimeout> | null = null;

const accepts = ".pdf,.docx,.md,.txt";

const selectedCount = computed(() => selectedDocIds.value.length);

function clearPollTimer() {
  if (pollTimer) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}

function truncate(name: string, limit = 18): string {
  return name.length > limit ? `${name.slice(0, limit - 1)}…` : name;
}

function isDocCompilable(doc: LibraryDocument): boolean {
  return (
    doc.scope === "personal" &&
    doc.latest_version != null &&
    (doc.latest_version.status === "ready" || doc.latest_version.status === "published") &&
    doc.latest_version.chunk_count > 0
  );
}

function isPdfDownloadable(doc: LibraryDocument): boolean {
  return (
    doc.latest_version != null &&
    doc.latest_version.file_type?.toLowerCase() === "pdf" &&
    doc.latest_version.pdf_preview_allowed !== false
  );
}

function toggleDocSelection(docId: number) {
  if (selectedDocIds.value.includes(docId)) {
    selectedDocIds.value = selectedDocIds.value.filter((id) => id !== docId);
  } else {
    selectedDocIds.value = [...selectedDocIds.value, docId];
  }
}

async function ensureLlmModeLoaded() {
  if (llmSettingsLoaded.value || !isBrowserOnline()) return;
  llmSettingsLoaded.value = true;
  try {
    const res = await api<LlmSettings>("/settings/llm");
    llmMode.value = res.mode;
  } catch {
    llmMode.value = null;
  }
}

async function refreshCachedFlags() {
  const db = getActiveLocalDb();
  if (!db) {
    cachedDocIds.value = new Set();
    cachedPdfDocIds.value = new Set();
    return;
  }
  const [docs, pdfIds] = await Promise.all([
    db.cached_documents.toArray(),
    listOfflinePdfBlobDocIds(db),
  ]);
  cachedDocIds.value = new Set(docs.filter((d) => Boolean(d.reader)).map((d) => d.doc_id));
  cachedPdfDocIds.value = pdfIds;
}

async function loadFromCache(
  db: NonNullable<ReturnType<typeof getActiveLocalDb>>,
  docScope: "personal" | "campus",
) {
  const docs = await db.cached_documents.where("scope").equals(docScope).toArray();
  items.value = docs.map((d) => {
    if (d.meta) return d.meta;
    return {
      id: d.doc_id,
      title: d.title,
      category: d.category,
      scope: d.scope,
      status: "published",
      is_demo: false,
      created_at: d.updated_at,
      version_count: 1,
      published_count: 1,
      latest_version: d.reader?.version ?? null,
      versions: d.reader?.version ? [d.reader.version] : [],
      available_scopes: [],
    };
  });
  await refreshCachedFlags();
}

async function load() {
  if (scope.value === "wiki") {
    loading.value = false;
    await refreshCachedFlags();
    return;
  }
  const docScope: "personal" | "campus" = scope.value;
  loading.value = true;
  error.value = "";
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
  if (!isBrowserOnline()) {
    if (db) {
      try {
        await loadFromCache(db, docScope);
      } catch {
        error.value = "读取本地文档缓存失败";
      }
    } else {
      items.value = [];
    }
    loading.value = false;
    return;
  }
  if (docScope === "personal") {
    void ensureLlmModeLoaded();
  }
  try {
    const data = await api<{ items: LibraryDocument[] }>(`/library?scope=${docScope}`);
    if (isStale()) {
      return;
    }
    items.value = data.items;
    if (docScope === "personal") {
      const validIds = new Set(data.items.map((d) => d.id));
      selectedDocIds.value = selectedDocIds.value.filter((id) => validIds.has(id));
    }
    if (db && capturedUserId != null) {
      try {
        // D6 跨设备撤销：联网拉取个人资料列表时同步执行目录差集对账，清除已删文档/切片/离线 PDF
        if (docScope === "personal") {
          await reconcilePersonalDocCachesLocal(
            db,
            data.items.map((d) => d.id),
            capturedUserId,
            capturedEpoch,
          );
        }
        await cacheDocumentCatalog(db, data.items, capturedUserId, capturedEpoch);
        await refreshCachedFlags();
      } catch (cacheErr) {
        if (!(cacheErr instanceof WriteGateError)) {
          throw cacheErr;
        }
      }
    }
  } catch (err) {
    if (isSessionStaleError(err) || isStale()) {
      return;
    }
    if (isNetworkError(err) && db) {
      await loadFromCache(db, docScope);
    } else {
      error.value = (err as ApiError).message;
    }
  } finally {
    loading.value = false;
  }
}

async function cacheOffline(doc: LibraryDocument) {
  const db = getActiveLocalDb();
  const capturedUserId = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  const capturedAuthGen = getAuthSessionGen();
  if (!db || capturedUserId == null || !isBrowserOnline()) return;
  cachingId.value = doc.id;
  try {
    const reader = await api<ReaderDocument>(`/library/${doc.id}`);
    if (
      capturedAuthGen !== getAuthSessionGen() ||
      getActiveLocalDb() !== db ||
      getActiveOfflineUserId() !== capturedUserId ||
      getRuntimeAuthEpoch() !== capturedEpoch
    ) {
      return;
    }
    await cacheReaderDocument(db, reader, doc, undefined, capturedUserId, capturedEpoch);
    await refreshCachedFlags();
    ElMessage.success(`《${doc.title}》已缓存离线阅读与检索`);
  } catch (err) {
    if (err instanceof WriteGateError || isSessionStaleError(err)) {
      return;
    }
    ElMessage.error((err as ApiError).message || "缓存失败");
  } finally {
    cachingId.value = null;
  }
}

async function toggleOfflinePdf(doc: LibraryDocument) {
  const db = getActiveLocalDb();
  const capturedUserId = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  const capturedAuthGen = getAuthSessionGen();
  if (!db || capturedUserId == null || !doc.latest_version) return;

  if (cachedPdfDocIds.value.has(doc.id)) {
    cachingPdfId.value = doc.id;
    try {
      await removeOfflinePdfBlob(db, doc.id, undefined, capturedUserId, capturedEpoch);
      await refreshCachedFlags();
      ElMessage.success(`已移除《${doc.title}》的离线 PDF 原件缓存`);
    } catch (err) {
      if (!(err instanceof WriteGateError)) {
        ElMessage.error(err instanceof Error ? err.message : "移除离线 PDF 失败");
      }
    } finally {
      cachingPdfId.value = null;
    }
    return;
  }

  if (!isBrowserOnline()) {
    ElMessage.warning("离线状态下无法下载新的 PDF 原件");
    return;
  }
  cachingPdfId.value = doc.id;
  try {
    const { blob, etag } = await apiBlob(
      `/library/${doc.id}/file?version=${doc.latest_version.id}`,
    );
    if (
      capturedAuthGen !== getAuthSessionGen() ||
      getActiveLocalDb() !== db ||
      getActiveOfflineUserId() !== capturedUserId ||
      getRuntimeAuthEpoch() !== capturedEpoch
    ) {
      return;
    }
    await saveOfflinePdfBlob(
      db,
      {
        doc_id: doc.id,
        version_id: doc.latest_version.id,
        scope: doc.scope === "personal" ? "personal" : "campus",
        title: doc.title,
        etag,
        data: blob,
      },
      capturedUserId,
      capturedEpoch,
    );
    await refreshCachedFlags();
    ElMessage.success(`《${doc.title}》原件 PDF 已保存至本机离线缓存`);
  } catch (err) {
    if (err instanceof WriteGateError || isSessionStaleError(err)) {
      return;
    }
    ElMessage.error((err as ApiError).message || "保存离线 PDF 失败");
  } finally {
    cachingPdfId.value = null;
  }
}

async function triggerWikiCompile() {
  if (scope.value !== "personal" || selectedDocIds.value.length === 0) return;
  if (!isBrowserOnline()) {
    ElMessage.warning("离线模式下无法编译个人 Wiki");
    return;
  }
  compiling.value = true;
  compileError.value = "";
  clearPollTimer();
  try {
    const res = await compilePersonalWiki({
      document_ids: [...selectedDocIds.value],
      mode: "incremental",
    });
    compileTask.value = res.task;
    if (res.task.status === "queued" || res.task.status === "running") {
      scheduleCompilePoll(res.task.id);
    } else if (res.task.status === "succeeded") {
      ElMessage.success("个人 Wiki 编译已完成");
      triggerPushDebounced();
    } else if (res.task.error_summary) {
      compileError.value = res.task.error_summary;
    }
  } catch (err) {
    const apiErr = err as ApiError;
    if (apiErr.code === "LOCAL_GATEWAY_COMPILE_UNSUPPORTED") {
      compileError.value =
        "当前版本暂不支持本地网关（local_gateway）服务端编译，请在设置页切换为 BYOK 模型或等待桌面端桥接支持。";
    } else {
      compileError.value = apiErr.message || "触发 Wiki 编译失败";
    }
  } finally {
    compiling.value = false;
  }
}

function scheduleCompilePoll(taskId: number) {
  clearPollTimer();
  pollTimer = setTimeout(async () => {
    try {
      const task = await getWikiCompileTask(taskId);
      compileTask.value = task;
      if (task.status === "queued" || task.status === "running") {
        scheduleCompilePoll(taskId);
      } else if (task.status === "succeeded") {
        ElMessage.success("个人 Wiki 编译完成，可前往“个人 Wiki”空间查看");
        triggerPushDebounced();
      } else {
        compileError.value = task.error_summary || `编译任务结束（${task.status}）`;
      }
    } catch {
      clearPollTimer();
    }
  }, 1500);
}

async function runOfflineSearch() {
  const db = getActiveLocalDb();
  searchedOnce.value = true;
  if (!db) {
    searchHits.value = [];
    return;
  }
  const searchScope: "personal" | "campus" = scope.value === "campus" ? "campus" : "personal";
  searchHits.value = await searchOfflineBm25(db, searchQuery.value, {
    scope: searchScope,
    limit: 10,
  });
}

function switchScope(next: LibraryTab, slug?: string) {
  if (next !== "personal") {
    uploadTracker.cancel("reset");
  }
  scope.value = next;
  if (next === "wiki") {
    if (slug !== undefined) activeWikiSlug.value = slug;
    if (router) {
      const nextQuery: Record<string, string> = { tab: "wiki" };
      if (activeWikiSlug.value) nextQuery.slug = activeWikiSlug.value;
      void router.replace({ path: "/library", query: nextQuery });
    }
  } else {
    selectedDocIds.value = [];
    if (router && route?.query?.tab) {
      void router.replace({ path: "/library", query: {} });
    }
  }
  void load();
}

function onSelectWikiSlug(slug: string) {
  activeWikiSlug.value = slug;
  if (router && scope.value === "wiki") {
    void router.replace({ path: "/library", query: slug ? { tab: "wiki", slug } : { tab: "wiki" } });
  }
}

function onOpenWikiDocPage(payload: { docId: number; versionId?: number | null; page: number }) {
  if (!router) return;
  void router.push({
    path: `/library/${payload.docId}`,
    query: {
      ...(payload.versionId ? { version: String(payload.versionId) } : {}),
      view: "pdf",
      page: String(payload.page),
    },
  });
}

function onPick(event: Event) {
  const target = event.target as HTMLInputElement;
  const file = target.files?.[0] || null;
  pickedFile.value = file;
  if (file && !title.value) title.value = file.name.replace(/\.[^.]+$/, "");
}

async function upload() {
  if (!pickedFile.value) {
    ElMessage.warning("请选择文件");
    return;
  }
  const fallbackTitle = title.value.trim() || pickedFile.value.name;
  const form = new FormData();
  form.append("file", pickedFile.value);
  form.append("title", fallbackTitle);
  form.append("category", "课程资料");
  const phase = await uploadTracker.submitUpload(form, fallbackTitle);
  // 文件一旦被服务端接收（含 200/202 排队、成功、派发失败或待确认），即清空文件选择防止重复上传
  if (phase !== "idle" && !(phase === "failed" && uploadTracker.state.taskId == null)) {
    pickedFile.value = null;
    title.value = "";
    if (fileInput.value) fileInput.value.value = "";
  }
  if (phase === "failed" && uploadTracker.state.error) {
    ElMessage.error(uploadTracker.state.error);
  }
}

async function remove(doc: LibraryDocument) {
  if (!window.confirm(`删除《${doc.title}》？删除后历史回答中的原文与关联编译引用将立即失效。`)) return;
  if (uploadTracker.state.documentId === doc.id) {
    uploadTracker.cancel("reset");
  }
  busyId.value = doc.id;
  const capturedDb = getActiveLocalDb();
  const capturedUserId = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  const capturedAuthGen = getAuthSessionGen();
  const isStale = () =>
    capturedAuthGen !== getAuthSessionGen() ||
    (capturedDb != null &&
      (getActiveLocalDb() !== capturedDb ||
        getActiveOfflineUserId() !== capturedUserId ||
        getRuntimeAuthEpoch() !== capturedEpoch));
  try {
    await api(`/personal-documents/${doc.id}`, {
      method: "DELETE",
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    if (isStale()) {
      return;
    }
    selectedDocIds.value = selectedDocIds.value.filter((id) => id !== doc.id);
    if (capturedDb && capturedUserId != null) {
      try {
        await removeDocumentLocalCaches(capturedDb, doc.id, capturedUserId, capturedEpoch);
        await refreshCachedFlags();
      } catch (cacheErr) {
        if (cacheErr instanceof WriteGateError) {
          return;
        }
        throw cacheErr;
      }
    }
    triggerPushDebounced();
    ElMessage.success("资料已删除，本地缓存与检索立即失效");
    await load();
  } catch (err) {
    if (isSessionStaleError(err) || isStale()) {
      return;
    }
    ElMessage.error((err as ApiError).message);
  } finally {
    busyId.value = null;
  }
}

const forCourse=computed(()=>typeof route?.query?.course==='string'? route.query.course:'')
const linked=(id:number)=>campusPrefs?.materials['course:'+forCourse.value]?.includes(id)
function link(id:number){
  if (!campusPrefs||!forCourse.value) return
  const key='course:'+forCourse.value
  const ids=campusPrefs.materials[key]||[]
  campusPrefs.materials[key]=linked(id)?ids.filter(i=>i!==id):[...ids,id]
}
function syncTabFromRoute() {
  if (!route) return;
  const rawTab = Array.isArray(route.query.tab) ? route.query.tab[0] : route.query.tab;
  const rawSlug = Array.isArray(route.query.slug) ? route.query.slug[0] : route.query.slug;
  if (route.query.upload || route.query.course) scope.value="personal";
  if (rawTab === "wiki") {
    scope.value = "wiki";
    activeWikiSlug.value = typeof rawSlug === "string" ? rawSlug : "";
  } else if (rawTab === "campus") {
    scope.value = "campus";
  }
}

if (route) {
  watch(
    () => [route.query.tab, route.query.slug],
    () => {
      syncTabFromRoute();
    },
  );
}

watch(scope, (next) => {
  if (next !== "personal") {
    uploadTracker.cancel("reset");
  }
});

onMounted(() => {
  syncTabFromRoute();
  void load();
});

onBeforeUnmount(() => {
  clearPollTimer();
});
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        eyebrow="知识库"
        title="学习资料"
        subtitle="个人资料、校园资料与个人 Wiki 严格隔离：仅个人资料可编译为个人 Wiki，支持离线编辑与原件 PDF 高亮。"
      >
        <template #actions>
          <div class="segmented" role="tablist" aria-label="资料空间切换">
            <button
              type="button"
              role="tab"
              :aria-selected="scope === 'personal'"
              :class="{ active: scope === 'personal' }"
              data-testid="library-tab-personal"
              @click="switchScope('personal')"
            >
              我的资料
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="scope === 'campus'"
              :class="{ active: scope === 'campus' }"
              data-testid="library-tab-campus"
              @click="switchScope('campus')"
            >
              校园资料
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="scope === 'wiki'"
              :class="{ active: scope === 'wiki' }"
              data-testid="library-tab-wiki"
              @click="switchScope('wiki')"
            >
              个人 Wiki
            </button>
          </div>
        </template>
      </PageHeader>

      <p v-if="!isOnlineRef" class="offline-banner" data-testid="library-offline-banner">
        当前处于离线状态：仅展示本机已缓存副本；跨设备删除或撤回将在恢复联网对账后自动核销。
      </p>

      <p v-if="error" class="error-banner">{{ error }}</p>

      <section class="upload-card card offline-search-card">
        <div class="upload-controls">
          <input
            v-model="searchQuery"
            class="input"
            type="search"
            placeholder="在已缓存原文与个人 Wiki 中检索关键词（支持离线 BM25 与校园同义词）"
            @keyup.enter="runOfflineSearch"
          />
          <button class="btn btn-secondary btn-sm" type="button" @click="runOfflineSearch">
            <Search :size="13" /> 本地检索
          </button>
        </div>
        <div v-if="searchedOnce" class="offline-search-results">
          <p v-if="!searchHits.length" class="caption">未在已缓存内容中命中相关片段。</p>
          <ul v-else class="plain-list">
            <li
              v-for="hit in searchHits"
              :key="`${hit.kind ?? 'chunk'}-${hit.doc_id}-${hit.wiki_slug ?? ''}-${hit.section_id}-${hit.paragraph_id}`"
            >
              <button
                v-if="hit.kind === 'wiki'"
                type="button"
                class="hit-link hit-link--btn"
                @click="switchScope('wiki', hit.wiki_slug || '')"
              >
                <strong>[个人 Wiki] {{ hit.doc_title }}</strong> · {{ hit.section_heading }}
                <div class="caption">{{ hit.locator_text }} — {{ hit.snippet }}</div>
              </button>
              <RouterLink v-else :to="`/library/${hit.doc_id}#${hit.section_id}`" class="hit-link">
                <strong>{{ hit.doc_title }}</strong> · {{ hit.section_heading }}
                <span v-if="hit.page">（第 {{ hit.page }} 页）</span>
                <div class="caption">{{ hit.locator_text }} — {{ hit.snippet }}</div>
              </RouterLink>
            </li>
          </ul>
        </div>
      </section>

      <WikiWorkspace
        v-if="scope === 'wiki'"
        :active-slug="activeWikiSlug"
        @select-slug="onSelectWikiSlug"
        @open-doc-page="onOpenWikiDocPage"
      />

      <template v-else>
        <section v-if="scope === 'personal'" class="upload-card card">
          <div class="upload-copy">
            <p v-if="forCourse">为「{{ forCourse }}」添加资料，或在下方选择关联。</p>
            <h2 class="tagline">上传学习资料</h2>
            <p class="caption">支持文本 PDF、DOCX、Markdown、TXT，单文件不超过 25 MB。扫描件需要 OCR，当前版本不支持。</p>
          </div>
          <div class="upload-controls">
            <input ref="fileInput" type="file" :accept="accepts" hidden @change="onPick" />
            <button
              class="btn btn-secondary btn-sm pick"
              type="button"
              :disabled="!isOnlineRef"
              @click="fileInput?.click()"
            >
              <FileText :size="13" />
              {{ pickedFile ? truncate(pickedFile.name) : "选择文件" }}
            </button>
            <input v-model="title" class="input" :disabled="!isOnlineRef" placeholder="资料标题（可选）" />
            <button
              class="btn btn-primary btn-sm"
              type="button"
              :disabled="uploading || !isOnlineRef"
              data-testid="library-upload-btn"
              @click="upload"
            >
              <Upload :size="13" /> {{ !isOnlineRef ? "离线不可上传" : uploading ? "上传中…" : "上传并解析" }}
            </button>
          </div>
          <div
            v-if="uploadTracker.state.phase !== 'idle'"
            class="upload-task-status"
            role="status"
            aria-live="polite"
            data-testid="personal-upload-status"
          >
            <StatusTag
              :status="uploadPhaseStatus(uploadTracker.state.phase)"
              :label="uploadPhaseLabel(uploadTracker.state.phase)"
            />
            <span class="upload-task-status__msg">{{ uploadTracker.state.message }}</span>
            <button
              v-if="
                uploadTracker.state.phase === 'unconfirmed' ||
                uploadTracker.state.phase === 'queued' ||
                uploadTracker.state.phase === 'running'
              "
              type="button"
              class="btn btn-secondary btn-xs"
              :disabled="uploadTracker.state.refreshing"
              data-testid="personal-upload-refresh-btn"
              @click="uploadTracker.manualRefresh()"
            >
              <RefreshCw :size="11" /> {{ uploadTracker.state.refreshing ? "查询中…" : "手动刷新状态" }}
            </button>
          </div>
          <p class="fine-print">你应当只上传自己有权使用的材料。个人资料不会自动公开，也不会进入校园知识库。</p>
        </section>

        <section v-if="scope === 'personal'" class="compile-bar card" data-testid="wiki-compile-bar">
          <div class="compile-bar__row">
            <div>
              <strong>编译为个人 Wiki</strong>
              <span class="caption">（已选 {{ selectedCount }} 篇就绪个人资料；校园资料不可参与编译）</span>
            </div>
            <button
              type="button"
              class="btn btn-primary btn-sm"
              data-testid="compile-wiki-btn"
              :disabled="compiling || selectedCount === 0 || !isOnlineRef"
              @click="triggerWikiCompile"
            >
              <Sparkles :size="13" /> {{ compiling ? "提交编译中…" : "编译为个人 Wiki" }}
            </button>
          </div>
          <p v-if="llmMode === 'byok'" class="compile-bar__notice" data-testid="byok-outbound-notice">
            外发提示：当前模型为外部 BYOK 模式，编译个人 Wiki 会将所选个人文档摘要片段发送至你配置的第三方模型服务商。
          </p>
          <p v-if="compileError" class="error-text" data-testid="compile-error-banner">
            {{ compileError }}
          </p>
          <div v-if="compileTask" class="compile-bar__status" data-testid="compile-task-status">
            <span>
              编译任务 #{{ compileTask.id }}：状态 <strong>{{ compileTask.status }}</strong>
              <template v-if="compileTask.status === 'succeeded'">
                （自动发布 {{ compileTask.result_summary?.published_pages?.length ?? 0 }} 篇，待审核候选
                {{ compileTask.result_summary?.pending_candidates?.length ?? 0 }} 篇）
              </template>
            </span>
            <button
              v-if="compileTask.status === 'succeeded'"
              type="button"
              class="btn btn-sm btn-secondary"
              @click="switchScope('wiki')"
            >
              前往个人 Wiki 查看
            </button>
          </div>
        </section>

        <div v-if="loading" class="stack">
          <div class="skeleton" style="height: 72px" />
          <div class="skeleton" style="height: 72px" />
        </div>

        <template v-else>
          <EmptyState
            v-if="!items.length && scope === 'personal'"
            title="还没有个人资料"
            description="上传课程讲义或复习提纲后，可以在 AI 助手中选择“个人资料”范围提问，或编译为个人 Wiki。"
          />
          <EmptyState
            v-else-if="!items.length"
            title="还没有已发布的校园资料"
            description="管理员上传并发布后，这里会出现带版本与适用范围的公开资料。"
          />

          <div v-else class="doc-list">
            <article v-for="doc in items" :key="doc.id" class="doc-card card">
              <input
                v-if="scope === 'personal'"
                type="checkbox"
                class="doc-select-checkbox"
                data-testid="doc-select-checkbox"
                :checked="selectedDocIds.includes(doc.id)"
                :disabled="!isDocCompilable(doc)"
                :aria-label="`选择《${doc.title}》参与个人 Wiki 编译`"
                @change="toggleDocSelection(doc.id)"
              />
              <div class="doc-icon"><FileText :size="18" /></div>
              <div class="grow">
                <div class="doc-title-row">
                  <h3>{{ doc.title }}</h3>
                  <button v-if="forCourse && campusPrefs" type="button" class="btn btn-sm btn-secondary" :aria-pressed="!!linked(doc.id)" @click="link(doc.id)">{{ linked(doc.id) ? '取消关联' : '关联课程' }}</button>
                  <span v-if="doc.is_demo" class="tag tag-warning">演示资料</span>
                  <StatusTag
                    v-if="doc.latest_version"
                    :status="doc.latest_version.status"
                    :label="doc.latest_version.status === 'ready' ? (doc.scope === 'personal' ? '已就绪' : '待审核') : undefined"
                  />
                </div>
                <p class="caption">
                  {{ doc.category }} ·
                  {{ doc.scope === "campus" ? "校园公开" : "仅本人可见" }} ·
                  更新于 {{ formatDate(doc.latest_version?.created_at || doc.created_at) }}
                </p>
                <div v-if="doc.scope === 'campus'" class="scope-row">
                  <span v-for="(item, index) in doc.available_scopes" :key="index" class="tag">
                    v{{ item.version_no }} · {{ item.grades.length ? item.grades.join("、") : "不限年级" }}
                  </span>
                </div>
                <p v-if="doc.latest_version?.error_message" class="error-text">
                  {{ doc.latest_version.error_message }}
                </p>
              </div>
              <div class="doc-actions">
                <span v-if="doc.latest_version" class="caption num">{{ doc.latest_version.chunk_count }} 个片段</span>
                <span v-if="cachedDocIds.has(doc.id)" class="tag tag-blue">已离线可用</span>
                <button
                  v-if="isOnlineRef && !cachedDocIds.has(doc.id)"
                  class="btn btn-sm btn-quiet"
                  type="button"
                  :disabled="cachingId === doc.id"
                  @click="cacheOffline(doc)"
                >
                  <Download :size="12" /> {{ cachingId === doc.id ? "缓存中…" : "缓存离线" }}
                </button>
                <button
                  v-if="isPdfDownloadable(doc)"
                  class="btn btn-sm btn-quiet"
                  type="button"
                  :disabled="cachingPdfId === doc.id || (!cachedPdfDocIds.has(doc.id) && !isOnlineRef)"
                  @click="toggleOfflinePdf(doc)"
                >
                  {{
                    cachingPdfId === doc.id
                      ? "处理中…"
                      : cachedPdfDocIds.has(doc.id)
                        ? "移除离线 PDF"
                        : "保存离线 PDF"
                  }}
                </button>
                <RouterLink
                  v-if="(cachedDocIds.has(doc.id)) || (doc.latest_version && (doc.scope === 'campus' ? doc.published_count > 0 : doc.latest_version.chunk_count > 0))"
                  class="btn btn-sm"
                  :to="`/library/${doc.id}`"
                  :aria-label="`查看《${doc.title}》原文`"
                >
                  <BookOpen :size="12" /> 查看原文
                </RouterLink>
                <button
                  v-if="doc.scope === 'personal'"
                  class="btn btn-sm btn-danger"
                  type="button"
                  :disabled="busyId === doc.id || !isOnlineRef"
                  @click="remove(doc)"
                >
                  <Trash2 :size="12" /> 删除
                </button>
              </div>
            </article>
          </div>
        </template>
      </template>
    </div>
  </div>
</template>

<style scoped>
/* ---- 顶部提示条 ---- */
.offline-banner,
.error-banner {
  margin-bottom: 16px;
  padding: 12px 16px;
  border-radius: var(--r-sm);
  font-size: 13px;
  line-height: 1.6;
}

.offline-banner,
.compile-bar__notice {
  background: var(--color-warning-bg);
  color: var(--color-warning);
}

.error-banner {
  background: var(--color-danger-bg);
  color: var(--color-danger);
}

/* ---- 检索 / 上传 / 编译卡（输入框留在 --well 上） ---- */
.compile-bar {
  margin-bottom: 20px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.upload-card {
  margin-bottom: 20px;
}

/* 上传卡：标题与说明在左，控件在右 */
.upload-card {
  display: flex;
  flex-direction: row;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px 20px;
}

.upload-copy {
  flex: 1 1 280px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.upload-copy .tagline {
  color: var(--ink);
}

.upload-card > .fine-print {
  flex: 1 0 100%;
  margin-top: 0;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}

.upload-task-status {
  flex: 1 0 100%;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 10px;
  padding: 10px 12px;
  border-radius: var(--r-md);
  background: var(--bg2);
  border: 1px solid var(--line);
}

.upload-task-status__msg {
  flex: 1 1 200px;
  font-size: 13px;
  color: var(--ink);
  min-width: 0;
}

.upload-controls {
  flex: 1 1 420px;
  min-width: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.upload-controls .input {
  flex: 1 1 220px;
  min-width: 0;
}

.pick {
  flex: 0 0 auto;
  max-width: 100%;
  overflow: hidden;
  white-space: nowrap;
}

.offline-search-results {
  padding-top: 12px;
  border-top: 1px solid var(--line);
}

.plain-list {
  list-style: none;
  margin: 8px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.hit-link {
  display: block;
  width: 100%;
  padding: 10px 12px;
  border: 0;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--ink-2);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.hit-link:hover {
  background: var(--well);
  color: var(--ink);
}
}

.hit-link strong {
  color: var(--ink);
  font-weight: 600;
}

.hit-link .caption {
  margin-top: 3px;
}

.compile-bar__row,
.compile-bar__status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 16px;
}

.compile-bar__row strong {
  font-size: 14.5px;
  font-weight: 650;
  color: var(--ink);
}

.compile-bar__notice {
  padding: 10px 14px;
  border-radius: var(--r-sm);
  font-size: 12.5px;
  line-height: 1.6;
}

.compile-bar__status {
  font-size: 12.5px;
  color: var(--ink-2);
}

.compile-bar__status strong {
  color: var(--ink);
}

/* ---- 文档卡（A 版 .doc：书脊色条 + 标题 / 元信息 / 标签 + 底部操作行） ---- */
.doc-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.doc-card {
  --c: var(--c1);
  position: relative;
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: 12px 14px;
  padding: 18px 20px 14px 22px;
  overflow: hidden;
}

/* 书脊：只用 --c1…--c8 的纯色，按卡片顺序循环取色 */
.doc-card::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 0;
  width: 4px;
  background: var(--c);
}

.doc-card:nth-child(8n + 1) { --c: var(--c1); }
.doc-card:nth-child(8n + 2) { --c: var(--c2); }
.doc-card:nth-child(8n + 3) { --c: var(--c3); }
.doc-card:nth-child(8n + 4) { --c: var(--c4); }
.doc-card:nth-child(8n + 5) { --c: var(--c5); }
.doc-card:nth-child(8n + 6) { --c: var(--c6); }
.doc-card:nth-child(8n + 7) { --c: var(--c7); }
.doc-card:nth-child(8n + 8) { --c: var(--c8); }

.doc-select-checkbox {
  flex: 0 0 auto;
  width: 16px;
  height: 16px;
  margin-top: 4px;
  accent-color: var(--accent);
  cursor: pointer;
}

.doc-select-checkbox:disabled {
  cursor: not-allowed;
}

.doc-icon {
  flex: 0 0 44px;
  width: 44px;
  height: 44px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--r-sm);
  background: color-mix(in srgb, var(--c) 16%, var(--card-solid));
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--c) 22%, transparent);
  color: var(--c);
}

.doc-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.doc-title-row h3 {
  font-size: 15px;
  font-weight: 650;
  line-height: 1.45;
  color: var(--ink);
}

.doc-card .caption {
  margin-top: 4px;
}

.scope-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.doc-actions {
  flex: 1 0 100%;
  min-width: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}

.doc-actions > .caption {
  margin-right: auto;
  font-variant-numeric: tabular-nums;
}

.error-text {
  margin-top: 6px;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--color-danger);
}

@media (max-width: 833px) {
  .upload-card {
    flex-direction: column;
    align-items: stretch;
  }

  .upload-copy,
  .upload-controls {
    flex: 1 1 auto;
  }

  .doc-card {
    padding: 16px 16px 12px 18px;
  }

  .doc-actions > .caption {
    margin-right: 0;
    flex: 1 0 100%;
  }
}
</style>
