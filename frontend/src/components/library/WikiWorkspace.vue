<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { ApiError } from "../../api/client";
import type { AgentAction, PersonalWikiPage, WikiPageStatus } from "../../api/types";
import {
  createPersonalWiki,
  deletePersonalWiki,
  getPersonalWiki,
  listPersonalWiki,
  patchPersonalWiki,
  previewWikiReviewPlan,
  resolvePersonalWikiCandidate,
} from "../../api/wiki";
import { getActiveLocalDb } from "../../offline/db";
import { isEffectiveOnline } from "../../offline/network";
import {
  applyCandidateResolutionLocal,
  deleteWikiPageLocal,
  hydrateWikiPagesFromServerLocal,
  listWikiPagesLocal,
  slugifyWikiTitle,
  upsertWikiPageLocal,
} from "../../offline/repository";
import { triggerPushDebounced } from "../../offline/syncEngine";
import type { LocalPersonalWikiPage } from "../../offline/types";
import { useSync } from "../../stores/sync";
import { extractBacklinkSlugs } from "../../utils/wikiMarkdown";
import AgentPreview from "../AgentPreview.vue";
import WikiMarkdownView from "./WikiMarkdownView.vue";

const props = withDefaults(
  defineProps<{
    activeSlug?: string;
    filterDocId?: number | null;
    compact?: boolean;
  }>(),
  {
    activeSlug: "",
    filterDocId: null,
    compact: false,
  },
);

const emit = defineEmits<{
  (e: "select-slug", slug: string): void;
  (e: "open-doc-page", payload: { docId: number; versionId?: number | null; page: number }): void;
}>();

const sync = useSync();

const loading = ref(false);
const saving = ref(false);
const resolvingCandidate = ref(false);
const planningBusy = ref(false);

const pages = ref<LocalPersonalWikiPage[]>([]);
const serverDetailCache = ref<Record<number, PersonalWikiPage>>({});
const selectedUuid = ref<string>("");
const searchKeyword = ref("");
const statusFilter = ref<"all" | WikiPageStatus>("all");
const viewMode = ref<"split" | "edit" | "preview">("split");

const draftTitle = ref("");
const draftCategory = ref("");
const draftSlug = ref("");
const draftBody = ref("");
const isCreatingNew = ref(false);

const candidateModalOpen = ref(false);
const candidateMarkdown = ref<string | null>(null);
const candidateError = ref("");
const pendingOverrideNotice = ref("");
const selectedSourceDocId = ref<number | null>(null);
const pageRefNotice = ref("");

const planModalOpen = ref(false);
const planExamDate = ref(defaultExamDateISO());
const planDailyMinutes = ref(60);
const planPreviewAction = ref<AgentAction | null>(null);
const planPreviewReply = ref("");
const planError = ref("");

function defaultExamDateISO(): string {
  const dt = new Date(Date.now() + 14 * 86400_000);
  return dt.toISOString().slice(0, 10);
}

const filteredPages = computed(() => {
  const kw = searchKeyword.value.trim().toLowerCase();
  return pages.value.filter((page) => {
    if (
      props.filterDocId != null &&
      page.source_document_ids.length > 0 &&
      !page.source_document_ids.includes(props.filterDocId)
    ) {
      return false;
    }
    if (statusFilter.value !== "all" && page.status !== statusFilter.value) {
      return false;
    }
    if (!kw) return true;
    return (
      page.title.toLowerCase().includes(kw) ||
      page.slug.toLowerCase().includes(kw) ||
      page.category.toLowerCase().includes(kw) ||
      page.body_md.toLowerCase().includes(kw)
    );
  });
});

const activePage = computed<LocalPersonalWikiPage | null>(
  () => pages.value.find((p) => p.client_uuid === selectedUuid.value) ?? null,
);

const activeServerDetail = computed<PersonalWikiPage | null>(() => {
  const sid = activePage.value?.server_id;
  if (sid == null) return null;
  return serverDetailCache.value[sid] ?? null;
});

/** P2-4：汇总当前 Wiki 页关联的全部去重源文档，用于 [p.N] 多来源消歧。 */
const candidateSources = computed<Array<{ document_id: number; version_id: number | null; title: string }>>(() => {
  const map = new Map<number, { document_id: number; version_id: number | null; title: string }>();
  for (const src of activeServerDetail.value?.sources ?? []) {
    if (typeof src.document_id === "number" && Number.isFinite(src.document_id)) {
      if (!map.has(src.document_id)) {
        map.set(src.document_id, {
          document_id: src.document_id,
          version_id: src.version_id ?? null,
          title: src.document_title?.trim() || `文档 #${src.document_id}`,
        });
      }
    }
  }
  for (const docId of activePage.value?.source_document_ids ?? []) {
    if (typeof docId === "number" && Number.isFinite(docId) && !map.has(docId)) {
      map.set(docId, {
        document_id: docId,
        version_id: null,
        title: `文档 #${docId}`,
      });
    }
  }
  return Array.from(map.values());
});

const isMultiSourceAmbiguous = computed(
  () =>
    props.filterDocId == null &&
    candidateSources.value.length > 1 &&
    selectedSourceDocId.value == null,
);

function populateEditor(page: LocalPersonalWikiPage | null) {
  if (!page) {
    draftTitle.value = "";
    draftCategory.value = "";
    draftSlug.value = "";
    draftBody.value = "";
    return;
  }
  isCreatingNew.value = false;
  draftTitle.value = page.title;
  draftCategory.value = page.category;
  draftSlug.value = page.slug;
  draftBody.value = page.body_md;
}

function selectPage(page: LocalPersonalWikiPage) {
  selectedUuid.value = page.client_uuid;
  populateEditor(page);
  candidateModalOpen.value = false;
  candidateError.value = "";
  pendingOverrideNotice.value = "";
  selectedSourceDocId.value = null;
  pageRefNotice.value = "";
  planPreviewAction.value = null;
  planError.value = "";
  emit("select-slug", page.slug);
}

function startCreateNew() {
  isCreatingNew.value = true;
  selectedUuid.value = "";
  draftTitle.value = "";
  draftCategory.value = "";
  draftSlug.value = "";
  draftBody.value = "";
  viewMode.value = "edit";
}

function statusBadgeLabel(status: WikiPageStatus): string {
  if (status === "edited") return "已人工编辑";
  if (status === "stale") return "待审核/已过期";
  return "最新";
}

function mapServerToLocal(page: PersonalWikiPage): LocalPersonalWikiPage {
  return {
    client_uuid: page.client_uuid,
    server_id: page.id,
    local_id: page.id,
    slug: page.slug,
    title: page.title,
    category: page.category ?? "",
    body_md: page.body_md ?? "",
    backlinks_json: Array.isArray(page.backlinks_json) ? page.backlinks_json : [],
    status: page.status,
    has_user_edits: Boolean(page.has_user_edits),
    has_pending_candidate: Boolean(page.has_pending_candidate),
    source_document_ids: Array.isArray(page.source_document_ids) ? page.source_document_ids : [],
    version: page.version,
    sync_seq: page.sync_seq ?? 0,
    deleted_at: null,
    delete_reason: null,
    created_at: page.created_at,
    updated_at: page.updated_at,
    local_pending: 0,
  };
}

async function loadPages() {
  loading.value = true;
  const db = getActiveLocalDb();
  try {
    if (db) {
      pages.value = await listWikiPagesLocal(db);
      if (!selectedUuid.value && !isCreatingNew.value && filteredPages.value.length > 0) {
        const preferred = props.activeSlug
          ? pages.value.find((p) => p.slug === props.activeSlug)
          : filteredPages.value[0];
        if (preferred) selectPage(preferred);
      }
    }

    if (isEffectiveOnline()) {
      try {
        const res = await listPersonalWiki(
          props.filterDocId != null ? { document_id: props.filterDocId } : undefined,
        );
        const serverItems = Array.isArray(res.items) ? res.items : [];
        for (const item of serverItems) {
          serverDetailCache.value[item.id] = item;
        }
        if (db) {
          await hydrateWikiPagesFromServerLocal(db, serverItems, {
            pruneMissing: props.filterDocId == null,
          });
          pages.value = await listWikiPagesLocal(db);
        } else {
          pages.value = serverItems.map(mapServerToLocal);
        }
      } catch {
        // 离线或短暂失败时继续保留本地 Dexie 视图
      }
    }

    if (props.activeSlug) {
      const bySlug = pages.value.find((p) => p.slug === props.activeSlug);
      if (bySlug) {
        selectPage(bySlug);
        return;
      }
    }
    if (selectedUuid.value) {
      const still = pages.value.find((p) => p.client_uuid === selectedUuid.value);
      if (still) {
        populateEditor(still);
        return;
      }
    }
    if (filteredPages.value.length > 0 && !isCreatingNew.value) {
      selectPage(filteredPages.value[0]);
    }
  } finally {
    loading.value = false;
  }
}

async function saveCurrentPage() {
  const title = draftTitle.value.trim();
  if (!title) {
    ElMessage.warning("请先填写 Wiki 页面标题");
    return;
  }
  const backlinks = extractBacklinkSlugs(draftBody.value);
  const slug = draftSlug.value.trim() || slugifyWikiTitle(title);

  saving.value = true;
  const db = getActiveLocalDb();
  try {
    if (db) {
      const saved = await upsertWikiPageLocal(db, {
        client_uuid: isCreatingNew.value ? undefined : activePage.value?.client_uuid,
        slug,
        title,
        category: draftCategory.value.trim(),
        body_md: draftBody.value,
        backlinks_json: backlinks,
      });
      pages.value = await listWikiPagesLocal(db);
      selectPage(saved);
      await sync.refresh();
      triggerPushDebounced();
      ElMessage.success(isEffectiveOnline() ? "已保存并排队同步" : "已离线保存至本地队列");
    } else if (isCreatingNew.value || !activePage.value?.server_id) {
      const created = await createPersonalWiki({
        slug,
        title,
        category: draftCategory.value.trim(),
        body_md: draftBody.value,
        backlinks_json: backlinks,
      });
      const local = mapServerToLocal(created);
      pages.value = [local, ...pages.value.filter((p) => p.client_uuid !== local.client_uuid)];
      selectPage(local);
      ElMessage.success("Wiki 页面已创建");
    } else {
      const updated = await patchPersonalWiki(activePage.value.server_id, {
        expected_version: activePage.value.version ?? 1,
        slug,
        title,
        category: draftCategory.value.trim(),
        body_md: draftBody.value,
        backlinks_json: backlinks,
      });
      const local = mapServerToLocal(updated);
      pages.value = pages.value.map((p) => (p.client_uuid === local.client_uuid ? local : p));
      selectPage(local);
      ElMessage.success("Wiki 页面已保存");
    }
  } catch (error) {
    const err = error as ApiError;
    ElMessage.error(err.message || "保存 Wiki 失败");
  } finally {
    saving.value = false;
  }
}

async function removeCurrentPage() {
  const page = activePage.value;
  if (!page) return;
  const db = getActiveLocalDb();
  try {
    if (db) {
      await deleteWikiPageLocal(db, page.client_uuid);
      pages.value = await listWikiPagesLocal(db);
      await sync.refresh();
      triggerPushDebounced();
    } else if (page.server_id != null) {
      await deletePersonalWiki(page.server_id, page.version ?? undefined);
      pages.value = pages.value.filter((p) => p.client_uuid !== page.client_uuid);
    }
    selectedUuid.value = "";
    populateEditor(null);
    if (filteredPages.value.length > 0) {
      selectPage(filteredPages.value[0]);
    }
    ElMessage.success("已删除 Wiki 页面");
  } catch (error) {
    const err = error as ApiError;
    ElMessage.error(err.message || "删除 Wiki 失败");
  }
}

async function openCandidateReview() {
  const page = activePage.value;
  if (!page?.server_id) return;
  candidateError.value = "";
  candidateModalOpen.value = true;
  if (!isEffectiveOnline()) {
    candidateError.value = "离线模式无法查看或裁决服务端编译候选，请联网后重试。";
    return;
  }
  try {
    const detail = await getPersonalWiki(page.server_id);
    serverDetailCache.value[detail.id] = detail;
    candidateMarkdown.value = detail.compiled_candidate_md ?? null;
  } catch (error) {
    const err = error as ApiError;
    candidateError.value = err.message || "加载编译候选内容失败";
  }
}

async function resolveCandidate(
  resolution: "keep_mine" | "accept_candidate",
  appendMine = false,
) {
  const page = activePage.value;
  if (!page?.server_id) return;
  resolvingCandidate.value = true;
  candidateError.value = "";
  try {
    const updated = await resolvePersonalWikiCandidate(page.server_id, {
      expected_version: page.version ?? 1,
      resolution,
      append_mine: appendMine,
    });
    serverDetailCache.value[updated.id] = updated;
    const db = getActiveLocalDb();
    let hadLocalPending = false;
    if (db) {
      const res = await applyCandidateResolutionLocal(db, updated);
      hadLocalPending = res.hadLocalPending;
      pages.value = await listWikiPagesLocal(db);
    } else {
      const local = mapServerToLocal(updated);
      pages.value = pages.value.map((p) => (p.client_uuid === local.client_uuid ? local : p));
    }
    const refreshed = pages.value.find(
      (p) => p.client_uuid === updated.client_uuid || p.server_id === updated.id,
    );
    if (refreshed) selectPage(refreshed);
    candidateModalOpen.value = false;
    candidateMarkdown.value = null;
    if (hadLocalPending) {
      pendingOverrideNotice.value = `候选裁决已在服务端生效（v${updated.version}），已保留你的本机未同步正文；联网同步时将以服务端版本为准并在冲突中心保留草稿供比对。`;
    }
    ElMessage.success(resolution === "keep_mine" ? "已保留你的版本并清空候选" : "已采用编译候选版本");
  } catch (error) {
    const err = error as ApiError;
    if (err.code === "SOURCE_STALE") {
      candidateError.value = "候选对应的源文档版本或解析版本已变更（409 SOURCE_STALE），请重新编译后再采用。";
    } else if (err.code === "SOURCE_UNAVAILABLE") {
      candidateError.value = "原引用源文档已被删除，候选已失效。";
    } else if (err.code === "BODY_TOO_LARGE") {
      candidateError.value = "合并后的内容超过 65,536 字符上限，请改为直接采用候选或手动精简。";
    } else {
      candidateError.value = err.message || "候选处理失败";
    }
  } finally {
    resolvingCandidate.value = false;
  }
}

function openPlanModal() {
  planError.value = "";
  planPreviewAction.value = null;
  planPreviewReply.value = "";
  planModalOpen.value = true;
}

async function generatePlanPreview() {
  const page = activePage.value;
  if (!page?.server_id) {
    planError.value = "请先同步该 Wiki 页面到服务端，再生成复习计划预览。";
    return;
  }
  if (!isEffectiveOnline()) {
    planError.value = "离线模式不支持生成复习计划预览，请联网后重试。";
    return;
  }
  planningBusy.value = true;
  planError.value = "";
  try {
    const res = await previewWikiReviewPlan(page.server_id, {
      exam_date: planExamDate.value,
      daily_minutes: Number(planDailyMinutes.value) || 60,
    });
    planPreviewReply.value = res.run?.reply || "";
    planPreviewAction.value = res.action;
    if (!res.action) {
      planError.value = "未生成可确认的计划预览，请检查 Wiki 内容是否完整。";
    }
  } catch (error) {
    const err = error as ApiError;
    planError.value = err.message || "生成考前复习计划预览失败";
  } finally {
    planningBusy.value = false;
  }
}

function onPlanResolved(action: AgentAction) {
  planPreviewAction.value = action;
}

function handleOpenBacklink(slug: string) {
  const target = pages.value.find((p) => p.slug === slug);
  if (target) {
    selectPage(target);
  } else {
    ElMessage.info(`尚未找到页面 [[${slug}]]`);
  }
}

function handleOpenPageRef(pageNum: number) {
  pageRefNotice.value = "";
  if (props.filterDocId != null) {
    const matched = candidateSources.value.find((s) => s.document_id === props.filterDocId);
    emit("open-doc-page", {
      docId: props.filterDocId,
      versionId: matched?.version_id ?? null,
      page: pageNum,
    });
    return;
  }
  const sources = candidateSources.value;
  if (sources.length === 1) {
    emit("open-doc-page", {
      docId: sources[0].document_id,
      versionId: sources[0].version_id,
      page: pageNum,
    });
    return;
  }
  if (sources.length > 1) {
    if (selectedSourceDocId.value != null) {
      const chosen = sources.find((s) => s.document_id === selectedSourceDocId.value);
      if (chosen) {
        emit("open-doc-page", {
          docId: chosen.document_id,
          versionId: chosen.version_id,
          page: pageNum,
        });
        return;
      }
    }
    // P2-4：多来源无法消歧时禁用跳转并提示选择目标源文档，严禁固定跳转首源
    pageRefNotice.value = `该 Wiki 页面关联了 ${sources.length} 篇源文档，请先选择目标源文档后再点击 [p.${pageNum}] 跳转。`;
    ElMessage.warning(pageRefNotice.value);
    return;
  }
  pageRefNotice.value = `未关联可跳转的源 PDF 文档（第 ${pageNum} 页）`;
  ElMessage.info(pageRefNotice.value);
}

watch(
  () => props.activeSlug,
  (slug) => {
    if (!slug) return;
    const found = pages.value.find((p) => p.slug === slug);
    if (found && found.client_uuid !== selectedUuid.value) {
      selectPage(found);
    }
  },
);

watch(
  () => props.filterDocId,
  () => {
    void loadPages();
  },
);

onMounted(() => {
  void loadPages();
});

defineExpose({
  refresh: loadPages,
});
</script>

<template>
  <section class="wiki-ws" :class="{ 'wiki-ws--compact': compact }">
    <aside class="wiki-ws__sidebar">
      <div class="wiki-ws__side-head">
        <input
          v-model="searchKeyword"
          type="search"
          class="wiki-ws__search"
          placeholder="筛选个人 Wiki 标题或正文…"
          aria-label="筛选个人 Wiki"
        />
        <div class="wiki-ws__filters">
          <select v-model="statusFilter" class="wiki-ws__select" aria-label="按状态筛选">
            <option value="all">全部状态</option>
            <option value="fresh">最新</option>
            <option value="edited">已人工编辑</option>
            <option value="stale">待审核/过期</option>
          </select>
          <button type="button" class="btn btn-primary" @click="startCreateNew">
            新建页
          </button>
        </div>
      </div>

      <div v-if="loading && pages.length === 0" class="wiki-ws__empty">正在加载个人 Wiki…</div>
      <div v-else-if="filteredPages.length === 0" class="wiki-ws__empty">
        暂无个人 Wiki 页面，可在个人资料区勾选文档编译，或直接点击“新建页”。
      </div>

      <ul v-else class="wiki-ws__list" data-testid="wiki-list">
        <li
          v-for="page in filteredPages"
          :key="page.client_uuid"
          class="wiki-ws__item"
          :class="{ 'is-active': page.client_uuid === selectedUuid && !isCreatingNew }"
        >
          <button type="button" class="wiki-ws__item-btn" @click="selectPage(page)">
            <span class="wiki-ws__item-title">{{ page.title }}</span>
            <span class="wiki-ws__item-meta">
              <span class="wiki-badge" :class="`wiki-badge--${page.status}`">
                {{ statusBadgeLabel(page.status) }}
              </span>
              <span v-if="page.local_pending > 0" class="wiki-badge wiki-badge--pending">待同步</span>
              <span v-if="page.has_pending_candidate" class="wiki-badge wiki-badge--candidate">
                新编译候选
              </span>
            </span>
          </button>
        </li>
      </ul>
    </aside>

    <div class="wiki-ws__main">
      <div
        v-if="activePage && !isCreatingNew && (activePage.status === 'stale' || activePage.has_pending_candidate)"
        class="wiki-ws__stale"
        data-testid="wiki-stale-banner"
      >
        <div>
          <strong>
            {{ activePage.has_pending_candidate ? "检测到新编译候选稿（人工编辑已保护）" : "源文档已变更，该 Wiki 页面待审核" }}
          </strong>
          <p>
            {{
              activePage.has_pending_candidate
                ? "系统不会自动覆盖你手动编辑的正文，你可以对比后选择保留原稿、采用候选或追加合并。"
                : "对应源文档已有更新或移除，建议核对内容后保存或重新编译。"
            }}
          </p>
        </div>
        <button
          v-if="activePage.has_pending_candidate"
          type="button"
          class="btn btn-quiet btn-sm"
          @click="openCandidateReview"
        >
          查看并处理候选
        </button>
      </div>

      <p
        v-if="pendingOverrideNotice"
        class="wiki-ws__notice"
        data-testid="wiki-pending-override-notice"
      >
        {{ pendingOverrideNotice }}
      </p>

      <div v-if="activePage || isCreatingNew" class="wiki-ws__editor-shell">
        <div class="wiki-ws__toolbar">
          <div class="wiki-ws__meta-inputs">
            <input
              v-model="draftTitle"
              type="text"
              class="wiki-ws__title-input"
              placeholder="输入 Wiki 标题…"
              maxlength="160"
            />
            <input
              v-model="draftCategory"
              type="text"
              class="wiki-ws__cat-input"
              placeholder="分类（可选）"
              maxlength="80"
            />
          </div>

          <div class="wiki-ws__actions">
            <div class="wiki-ws__mode-group" role="tablist" aria-label="编辑视图模式">
              <button
                type="button"
                class="btn btn-quiet btn-sm"
                :class="{ 'is-selected': viewMode === 'edit' }"
                @click="viewMode = 'edit'"
              >
                编辑
              </button>
              <button
                type="button"
                class="btn btn-quiet btn-sm"
                :class="{ 'is-selected': viewMode === 'split' }"
                @click="viewMode = 'split'"
              >
                分栏
              </button>
              <button
                type="button"
                class="btn btn-quiet btn-sm"
                :class="{ 'is-selected': viewMode === 'preview' }"
                @click="viewMode = 'preview'"
              >
                预览
              </button>
            </div>

            <button
              type="button"
              class="btn btn-primary btn-sm"
              data-testid="wiki-save-btn"
              :disabled="saving"
              @click="saveCurrentPage"
            >
              {{ saving ? "保存中…" : "保存" }}
            </button>

            <button
              v-if="activePage && !isCreatingNew"
              type="button"
              class="btn btn-quiet btn-sm"
              data-testid="wiki-to-plan-btn"
              :disabled="activePage.server_id == null"
              @click="openPlanModal"
            >
              生成考前复习计划
            </button>

            <button
              v-if="activePage && !isCreatingNew"
              type="button"
              class="btn btn-quiet btn-sm"
              @click="removeCurrentPage"
            >
              删除
            </button>
          </div>
        </div>

        <div class="wiki-ws__panes" :class="`wiki-ws__panes--${viewMode}`">
          <textarea
            v-if="viewMode === 'edit' || viewMode === 'split'"
            v-model="draftBody"
            class="wiki-ws__textarea"
            data-testid="wiki-editor-textarea"
            placeholder="使用 Markdown 编写笔记，支持 [[双向链接]] 与 [p.页码] 跳转…"
            rows="14"
          />
          <div v-if="viewMode === 'preview' || viewMode === 'split'" class="wiki-ws__preview">
            <div
              v-if="props.filterDocId == null && candidateSources.length > 1"
              class="wiki-ws__source-picker"
              data-testid="wiki-source-selector"
            >
              <label class="wiki-ws__source-label">
                <span>多来源 [p.N] 目标文档：</span>
                <select
                  v-model="selectedSourceDocId"
                  class="wiki-ws__select"
                  data-testid="wiki-source-select"
                  aria-label="选择页码引用跳转目标源文档"
                  @change="pageRefNotice = ''"
                >
                  <option :value="null">请先选择目标源文档（未选择前禁用 [p.N] 跳转）</option>
                  <option
                    v-for="src in candidateSources"
                    :key="src.document_id"
                    :value="src.document_id"
                  >
                    {{ src.title }}
                  </option>
                </select>
              </label>
              <p
                v-if="isMultiSourceAmbiguous"
                class="wiki-ws__hint"
                data-testid="wiki-pageref-disambiguate-hint"
              >
                该页关联 {{ candidateSources.length }} 篇源文档，请先选择来源后再点击 [p.N] 跳转。
              </p>
            </div>
            <p v-if="pageRefNotice" class="wiki-ws__notice" data-testid="wiki-pageref-notice">
              {{ pageRefNotice }}
            </p>
            <WikiMarkdownView
              :content="draftBody"
              :page-ref-disabled="isMultiSourceAmbiguous"
              @open-backlink="handleOpenBacklink"
              @open-page-ref="handleOpenPageRef"
            />
          </div>
        </div>

        <section v-if="candidateModalOpen" class="wiki-ws__panel" data-testid="wiki-candidate-panel">
          <header class="wiki-ws__panel-head">
            <strong>新编译候选稿对比</strong>
            <button type="button" class="btn btn-quiet btn-sm" @click="candidateModalOpen = false">关闭</button>
          </header>
          <p v-if="candidateError" class="wiki-ws__err">{{ candidateError }}</p>
          <div v-else-if="candidateMarkdown !== null" class="wiki-ws__diff">
            <div>
              <div class="wiki-ws__diff-label">我的当前正文</div>
              <pre class="wiki-ws__diff-box">{{ draftBody }}</pre>
            </div>
            <div>
              <div class="wiki-ws__diff-label">新编译候选</div>
              <pre class="wiki-ws__diff-box">{{ candidateMarkdown }}</pre>
            </div>
          </div>
          <div class="wiki-ws__panel-actions">
            <button
              type="button"
              class="btn btn-quiet btn-sm"
              :disabled="resolvingCandidate"
              @click="resolveCandidate('keep_mine', false)"
            >
              保留我的版本
            </button>
            <button
              type="button"
              class="btn btn-primary btn-sm"
              :disabled="resolvingCandidate"
              @click="resolveCandidate('accept_candidate', false)"
            >
              采用候选版本
            </button>
            <button
              type="button"
              class="btn btn-quiet btn-sm"
              :disabled="resolvingCandidate"
              @click="resolveCandidate('accept_candidate', true)"
            >
              采用候选并追加原稿
            </button>
          </div>
        </section>

        <section v-if="planModalOpen" class="wiki-ws__panel" data-testid="wiki-plan-panel">
          <header class="wiki-ws__panel-head">
            <strong>从个人 Wiki 生成考前复习计划（先预览再确认）</strong>
            <button type="button" class="btn btn-quiet btn-sm" @click="planModalOpen = false">关闭</button>
          </header>
          <p class="wiki-ws__hint">
            确认写入后，学习计划将归属「学习计划（study）」隐私域管理；在“个人文档”域清理时不会自动删除已确认计划。
          </p>
          <div class="wiki-ws__plan-form">
            <label>
              考试日期
              <input v-model="planExamDate" type="date" />
            </label>
            <label>
              每日学习分钟数
              <input v-model.number="planDailyMinutes" type="number" min="15" max="480" />
            </label>
            <button
              type="button"
              class="btn btn-primary btn-sm"
              :disabled="planningBusy"
              @click="generatePlanPreview"
            >
              {{ planningBusy ? "生成预览中…" : "生成计划预览" }}
            </button>
          </div>
          <p v-if="planError" class="wiki-ws__err">{{ planError }}</p>
          <p v-if="planPreviewReply" class="wiki-ws__hint">{{ planPreviewReply }}</p>
          <p
            v-if="planPreviewAction?.preview?.truncated"
            class="wiki-ws__notice"
            data-testid="wiki-plan-truncated"
          >
            任务总数已按 60 条上限截断，当前覆盖区间：{{ planPreviewAction.preview.covered_start }} 至
            {{ planPreviewAction.preview.covered_end }}。
          </p>
          <AgentPreview
            v-if="planPreviewAction"
            :action="planPreviewAction"
            @resolved="onPlanResolved"
            @cancel="planModalOpen = false"
          />
        </section>
      </div>
    </div>
  </section>
</template>

<style scoped>
.wiki-ws {
  display: grid;
  grid-template-columns: 260px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

.wiki-ws--compact {
  grid-template-columns: 220px minmax(0, 1fr);
}

.wiki-ws__sidebar {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
  border-radius: var(--r-lg);
  background: var(--card);
  box-shadow: var(--shadow), inset 0 0 0 1px var(--card-edge), inset 0 1px 0 var(--card-line);
}

.wiki-ws__side-head {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.wiki-ws__search,
.wiki-ws__select,
.wiki-ws__title-input,
.wiki-ws__cat-input,
.wiki-ws__plan-form input {
  width: 100%;
  border: 0;
  border-radius: 14px;
  padding: 9px 13px;
  font-family: inherit;
  font-size: 13.5px;
  line-height: 1.45;
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--line-2);
  color: var(--ink);
  transition:
    box-shadow var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.wiki-ws__search::placeholder,
.wiki-ws__title-input::placeholder,
.wiki-ws__cat-input::placeholder {
  color: var(--ink-3);
}

.wiki-ws__search:focus,
.wiki-ws__select:focus,
.wiki-ws__title-input:focus,
.wiki-ws__cat-input:focus,
.wiki-ws__plan-form input:focus {
  outline: none;
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1.5px var(--accent), 0 0 0 4px var(--accent-soft);
}

.wiki-ws__filters {
  display: flex;
  align-items: center;
  gap: 8px;
}

.wiki-ws__filters .wiki-ws__select {
  flex: 1;
  min-width: 0;
}

.wiki-ws__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.wiki-ws__item-btn {
  width: 100%;
  text-align: left;
  border: 0;
  border-radius: var(--r-sm);
  padding: 10px 12px;
  background: transparent;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 6px;
  transition:
    background-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.wiki-ws__item-btn:hover {
  background: var(--well);
}

.wiki-ws__item.is-active .wiki-ws__item-btn {
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
}

.wiki-ws__item-title {
  font-size: 14px;
  font-weight: 600;
  line-height: 1.45;
  color: var(--ink);
}

.wiki-ws__item-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.wiki-badge {
  font-size: 11.5px;
  padding: 2px 8px;
  border-radius: var(--r-pill);
  background: var(--well);
  color: var(--ink-2);
  box-shadow: inset 0 0 0 1px var(--well-line);
  white-space: nowrap;
}

.wiki-badge--fresh {
  background: color-mix(in srgb, var(--good) 14%, transparent);
  color: var(--good);
  box-shadow: none;
}

.wiki-badge--edited {
  background: var(--accent-soft);
  color: var(--accent-deep);
  box-shadow: inset 0 0 0 1px var(--accent-line);
}

.wiki-badge--stale,
.wiki-badge--candidate {
  background: var(--color-warning-bg);
  color: var(--color-warning);
  box-shadow: none;
}

.wiki-badge--pending {
  background: var(--color-info-bg);
  color: var(--color-info);
  box-shadow: none;
}

.wiki-ws__main {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.wiki-ws__stale {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 16px;
  border-radius: var(--r-md);
  background: var(--color-warning-bg);
  color: var(--color-warning);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--warn) 30%, transparent);
  font-size: 13px;
  line-height: 1.6;
}

.wiki-ws__stale p {
  margin: 4px 0 0;
  font-size: 12.5px;
}

.wiki-ws__editor-shell {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 16px;
  border-radius: var(--r-lg);
  background: var(--card);
  box-shadow: var(--shadow), inset 0 0 0 1px var(--card-edge), inset 0 1px 0 var(--card-line);
}

.wiki-ws__toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
}

.wiki-ws__meta-inputs {
  display: flex;
  flex: 1 1 280px;
  gap: 8px;
}

.wiki-ws__title-input {
  font-size: 15px;
  font-weight: 600;
}

.wiki-ws__cat-input {
  max-width: 160px;
}

.wiki-ws__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

.wiki-ws__mode-group {
  display: inline-flex;
  gap: 4px;
}

.wiki-ws__mode-group .btn.is-selected,
.wiki-ws__mode-group .btn.is-selected:hover {
  background: var(--accent);
  color: var(--accent-ink);
  box-shadow: none;
}

.wiki-ws__panes {
  display: grid;
  gap: 12px;
}

.wiki-ws__panes--split {
  grid-template-columns: 1fr 1fr;
}

.wiki-ws__textarea {
  width: 100%;
  min-height: 280px;
  border: 0;
  border-radius: var(--r-md);
  padding: 14px 16px;
  font-family: var(--font-mono);
  font-size: 13px;
  line-height: 1.7;
  resize: vertical;
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--line-2);
  color: var(--ink);
  transition:
    box-shadow var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.wiki-ws__textarea:focus {
  outline: none;
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1.5px var(--accent), 0 0 0 4px var(--accent-soft);
}

.wiki-ws__preview {
  min-height: 280px;
  padding: 18px 20px;
  border-radius: var(--r-md);
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--card-edge);
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.wiki-ws__source-picker {
  padding: 10px 12px;
  border-radius: var(--r-sm);
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.wiki-ws__source-label {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ink-2);
}

.wiki-ws__source-label .wiki-ws__select {
  flex: 1 1 220px;
}

.wiki-ws__panel {
  border-radius: var(--r-md);
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--card-edge);
}

.wiki-ws__panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 14px;
  color: var(--ink);
}

.wiki-ws__diff {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.wiki-ws__diff-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-3);
  margin-bottom: 6px;
}

.wiki-ws__diff-box {
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--r-sm);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  font-family: var(--font-mono);
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--ink-2);
  max-height: 220px;
  overflow: auto;
  white-space: pre-wrap;
}

.wiki-ws__panel-actions,
.wiki-ws__plan-form {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
}

.wiki-ws__plan-form label {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ink-2);
}

.wiki-ws__hint,
.wiki-ws__empty {
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--ink-3);
  margin: 0;
}

.wiki-ws__empty {
  padding: 20px 12px;
  text-align: center;
  border-radius: var(--r-md);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
}

.wiki-ws__err {
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--color-danger);
  margin: 0;
}

.wiki-ws__notice {
  font-size: 12.5px;
  line-height: 1.6;
  padding: 10px 12px;
  border-radius: var(--r-sm);
  background: var(--color-warning-bg);
  color: var(--color-warning);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--warn) 30%, transparent);
  margin: 0;
}

@media (max-width: 900px) {
  .wiki-ws,
  .wiki-ws__panes--split,
  .wiki-ws__diff {
    grid-template-columns: 1fr;
  }
}
</style>
