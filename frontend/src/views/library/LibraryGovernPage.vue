<script setup lang="ts">
import { computed, onMounted, provide, reactive, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import {
  ArchiveX,
  CheckCircle2,
  ExternalLink,
  FileUp,
  RefreshCw,
  RotateCcw,
  Upload,
} from "lucide-vue-next";
import PageHeader, { PAGE_HEADER_EMBEDDED } from "../../components/PageHeader.vue";
import EmptyState from "../../components/EmptyState.vue";
import StatusTag from "../../components/StatusTag.vue";
import TasksPage from "../admin/TasksPage.vue";
import AcademicRulesPage from "../admin/AcademicRulesPage.vue";
import AdminMessagesPage from "../admin/AdminMessagesPage.vue";
import { api, ApiError, formatDate } from "../../api/client";
import type { DocumentVersion, LibraryDocument } from "../../api/types";

type GovernSection = "documents" | "tasks" | "rules" | "messages";

const VALID_SECTIONS = new Set<GovernSection>(["documents", "tasks", "rules", "messages"]);

const route = useRoute();
const router = useRouter();
provide(PAGE_HEADER_EMBEDDED, true);

function resolveSection(): GovernSection {
  const raw = Array.isArray(route.query.section) ? route.query.section[0] : route.query.section;
  if (typeof raw === "string" && VALID_SECTIONS.has(raw as GovernSection)) {
    return raw as GovernSection;
  }
  return "documents";
}

const section = ref<GovernSection>(resolveSection());

// ---- 文档与版本同一页流水线状态 ----
const docs = ref<LibraryDocument[]>([]);
const total = ref(0);
const loadingDocs = ref(true);
const docsError = ref("");
const filterQ = ref("");
const filterStatus = ref("");
const meta = ref<{ departments: string[]; grades: string[]; categories: string[]; accept: string[] }>({
  departments: [],
  grades: [],
  categories: ["教务制度", "学籍管理", "奖助学金", "培养方案", "毕业设计", "课程资料", "综合"],
  accept: [".pdf", ".docx", ".md", ".txt"],
});

// 上传面板（支持新建文档或为选中文档追加新版本）
const uploadOpen = ref(false);
const uploadTargetDoc = ref<LibraryDocument | null>(null);
const uploadFile = ref<File | null>(null);
const uploadInputRef = ref<HTMLInputElement | null>(null);
const uploading = ref(false);
const uploadForm = reactive({
  title: "",
  category: "教务制度",
  publisher: "重庆文理学院",
  source_url: "",
  effective_at: "",
  expires_at: "",
  departments: [] as string[],
  grades: [] as string[],
});

// 选中文档与版本审核面板（同一页完成 审核 / 发布 / 替代 / 撤回 / 重试）
const selectedDocId = ref<number | null>(null);
const selectedDoc = ref<LibraryDocument | null>(null);
const loadingDocDetail = ref(false);
const activeVersionId = ref<number | null>(null);
const previewChunks = ref<Array<{ id: number; chunk_index: number; heading_path: string; content: string }>>([]);
const loadingPreview = ref(false);
const actionBusy = ref("");
const flashMsg = ref("");
const panelError = ref("");
const replaceIds = ref<number[]>([]);
const withdrawReason = ref("");

const activeVersion = computed<DocumentVersion | null>(
  () => selectedDoc.value?.versions.find((v) => v.id === activeVersionId.value) ?? null,
);

const publishedSiblings = computed<DocumentVersion[]>(() =>
  (selectedDoc.value?.versions ?? []).filter(
    (v) => v.status === "published" && v.id !== activeVersionId.value,
  ),
);

function switchSection(next: GovernSection) {
  if (section.value === next) return;
  section.value = next;
  const nextQuery: Record<string, string> = { section: next };
  void router.replace({ path: "/library/govern", query: nextQuery });
  if (next === "documents" && !docs.value.length && !loadingDocs.value) {
    void loadDocs();
  }
}

async function loadMeta() {
  try {
    const res = await api<Partial<typeof meta.value>>("/admin/meta");
    if (res && typeof res === "object") {
      meta.value = {
        departments: Array.isArray(res.departments) ? res.departments : meta.value.departments,
        grades: Array.isArray(res.grades) ? res.grades : meta.value.grades,
        categories:
          Array.isArray(res.categories) && res.categories.length
            ? res.categories
            : meta.value.categories,
        accept: Array.isArray(res.accept) && res.accept.length ? res.accept : meta.value.accept,
      };
    }
  } catch {
    /* keep defaults */
  }
}

async function loadDocs(options?: { preserveFlash?: boolean; skipAutoSelect?: boolean }) {
  loadingDocs.value = true;
  docsError.value = "";
  try {
    const params = new URLSearchParams({ page: "1", page_size: "30" });
    if (filterQ.value.trim()) params.set("q", filterQ.value.trim());
    if (filterStatus.value) params.set("status", filterStatus.value);
    const res = await api<{ items: LibraryDocument[]; total: number }>(`/admin/documents?${params}`);
    docs.value = res.items;
    total.value = res.total;
    if (!options?.skipAutoSelect) {
      if (selectedDocId.value != null) {
        const stillExists = res.items.some((d) => d.id === selectedDocId.value);
        if (stillExists) {
          await selectDoc(selectedDocId.value, { preserveFlash: options?.preserveFlash });
        }
      } else if (res.items.length) {
        await selectDoc(res.items[0].id, { preserveFlash: options?.preserveFlash });
      }
    }
  } catch (err) {
    docsError.value = err instanceof ApiError ? err.message : "加载文档列表失败";
  } finally {
    loadingDocs.value = false;
  }
}

async function selectDoc(
  docId: number,
  options?: { preserveFlash?: boolean; preferredVersionId?: number },
) {
  selectedDocId.value = docId;
  loadingDocDetail.value = true;
  panelError.value = "";
  if (!options?.preserveFlash) {
    flashMsg.value = "";
  }
  try {
    const detail = await api<LibraryDocument>(`/admin/documents/${docId}`);
    selectedDoc.value = detail;
    const preferred =
      options?.preferredVersionId != null
        ? detail.versions.find((v) => v.id === options.preferredVersionId) ?? null
        : null;
    const target = preferred ?? detail.versions[0] ?? null;
    if (target) {
      await selectVersion(target.id);
    } else {
      activeVersionId.value = null;
      previewChunks.value = [];
      replaceIds.value = [];
    }
  } catch (err) {
    panelError.value = err instanceof ApiError ? err.message : "加载文档版本失败";
  } finally {
    loadingDocDetail.value = false;
  }
}

async function selectVersion(versionId: number) {
  activeVersionId.value = versionId;
  loadingPreview.value = true;
  panelError.value = "";
  withdrawReason.value = "";
  // 默认不预选任何已发布旧版，必须由管理员逐个显式勾选要下架的版本，避免误撤其他适用范围的版本。
  replaceIds.value = [];
  const current = selectedDoc.value?.versions.find((v) => v.id === versionId) ?? null;
  if (current && !["ready", "published", "withdrawn"].includes(current.status)) {
    previewChunks.value = [];
    loadingPreview.value = false;
    return;
  }
  try {
    const data = await api<{
      version: DocumentVersion;
      chunks: Array<{ id: number; chunk_index: number; heading_path: string; content: string }>;
    }>(`/admin/versions/${versionId}/preview`);
    previewChunks.value = data.chunks || [];
  } catch (err) {
    previewChunks.value = [];
    panelError.value = err instanceof ApiError ? err.message : "加载版本预览失败";
  } finally {
    loadingPreview.value = false;
  }
}

function openUploadPanel(targetDoc: LibraryDocument | null = null, prefillTitle = "") {
  uploadTargetDoc.value = targetDoc;
  uploadFile.value = null;
  if (uploadInputRef.value) uploadInputRef.value.value = "";
  const baseVersion = targetDoc
    ? targetDoc.id === selectedDocId.value && activeVersion.value
      ? activeVersion.value
      : targetDoc.latest_version ?? targetDoc.versions[0] ?? null
    : null;
  uploadForm.title = targetDoc ? targetDoc.title : prefillTitle;
  uploadForm.publisher = baseVersion?.publisher || "重庆文理学院";
  uploadForm.source_url = baseVersion?.source_url || "";
  // 追加新版本时预填待修订版本的适用院系与年级；日期置空让用户重新核对。
  uploadForm.departments = baseVersion ? [...(baseVersion.departments || [])] : [];
  uploadForm.grades = baseVersion ? [...(baseVersion.grades || [])] : [];
  uploadForm.effective_at = "";
  uploadForm.expires_at = "";
  uploadOpen.value = true;
}

function onPickFile(event: Event) {
  const f = (event.target as HTMLInputElement).files?.[0] ?? null;
  uploadFile.value = f;
  if (f && !uploadTargetDoc.value && !uploadForm.title) {
    uploadForm.title = f.name.replace(/\.[^.]+$/, "");
  }
}

function toggleUploadList(key: "departments" | "grades", value: string) {
  const list = uploadForm[key];
  uploadForm[key] = list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
}

function toggleReplace(versionId: number) {
  replaceIds.value = replaceIds.value.includes(versionId)
    ? replaceIds.value.filter((id) => id !== versionId)
    : [...replaceIds.value, versionId];
}

async function submitUpload() {
  if (!uploadFile.value) {
    ElMessage.warning("请先选择上传文件");
    return;
  }
  if (!uploadTargetDoc.value && !uploadForm.title.trim()) {
    ElMessage.warning("请填写文档标题");
    return;
  }
  if (uploadForm.effective_at && uploadForm.expires_at && uploadForm.effective_at > uploadForm.expires_at) {
    ElMessage.warning("生效日期不能晚于失效日期");
    return;
  }
  uploading.value = true;
  panelError.value = "";
  flashMsg.value = "";
  try {
    const form = new FormData();
    form.append("file", uploadFile.value);
    if (!uploadTargetDoc.value) {
      form.append("title", uploadForm.title.trim());
      form.append("category", uploadForm.category);
    }
    form.append("publisher", uploadForm.publisher.trim() || "重庆文理学院");
    form.append("source_url", uploadForm.source_url.trim());
    form.append("effective_at", uploadForm.effective_at);
    form.append("expires_at", uploadForm.expires_at);
    form.append("departments", JSON.stringify(uploadForm.departments));
    form.append("grades", JSON.stringify(uploadForm.grades));

    const path = uploadTargetDoc.value
      ? `/admin/documents/${uploadTargetDoc.value.id}/versions`
      : "/admin/documents";
    const created = await api<{
      document: LibraryDocument;
      version: Partial<DocumentVersion> & { id: number };
    }>(path, {
      method: "POST",
      form,
    });
    uploadOpen.value = false;
    uploadFile.value = null;
    const vStatus = created.version?.status;
    const vBuild = created.version?.build_state;
    const isParsed = vStatus === "ready" && vBuild === "succeeded";
    const isFailed = vStatus === "failed" || vBuild === "failed";
    const nextFlash = isParsed
      ? "文档已上传并完成解析，可直接在本页审核并发布。"
      : isFailed
        ? "文档已上传，但构建失败，请检查错误信息后重试。"
        : "文档已上传，当前待构建，构建完成后可在本页审核并发布。";
    await loadDocs({ skipAutoSelect: true });
    if (created.document?.id) {
      await selectDoc(created.document.id, {
        preserveFlash: true,
        preferredVersionId: created.version?.id,
      });
    }
    flashMsg.value = nextFlash;
  } catch (err) {
    panelError.value = err instanceof ApiError ? err.message : "上传失败";
  } finally {
    uploading.value = false;
  }
}

async function publishActiveVersion() {
  if (!activeVersion.value) return;
  const targetVersion = activeVersion.value;
  actionBusy.value = "publish";
  panelError.value = "";
  flashMsg.value = "";
  try {
    const data = await api<{ version: DocumentVersion; replaced_ids?: number[] }>(
      `/admin/versions/${targetVersion.id}/publish`,
      {
        method: "POST",
        body: {
          replaces_version_ids: [...replaceIds.value],
          expected_version: targetVersion.version_no,
        },
      },
    );
    const replaced = Array.isArray(data?.replaced_ids) ? data.replaced_ids : [];
    const verNo = data?.version?.version_no ?? targetVersion.version_no;
    const nextFlash = replaced.length
      ? `v${verNo} 已发布（是否生效由适用条件决定），同时下架 ${replaced.length} 个旧版本。`
      : `v${verNo} 已发布（是否生效由适用条件决定）。`;
    await loadDocs({ skipAutoSelect: true });
    if (selectedDocId.value != null) {
      await selectDoc(selectedDocId.value, {
        preserveFlash: true,
        preferredVersionId: data?.version?.id ?? targetVersion.id,
      });
    }
    flashMsg.value = nextFlash;
  } catch (err) {
    const failure = err as ApiError;
    panelError.value =
      failure instanceof ApiError && failure.code === "VERSION_CONFLICT"
        ? "版本状态已变化，请刷新页面后重新确认。"
        : err instanceof ApiError
          ? err.message
          : "发布失败";
  } finally {
    actionBusy.value = "";
  }
}

async function withdrawActiveVersion() {
  if (!activeVersion.value) return;
  const targetVersion = activeVersion.value;
  const reason = withdrawReason.value.trim() || "内容已过期或由新版本替代";
  actionBusy.value = "withdraw";
  panelError.value = "";
  flashMsg.value = "";
  try {
    await api(`/admin/versions/${targetVersion.id}/withdraw`, {
      method: "POST",
      body: { reason },
    });
    const nextFlash = `v${targetVersion.version_no} 已撤回，不再进入检索证据。`;
    withdrawReason.value = "";
    await loadDocs({ skipAutoSelect: true });
    if (selectedDocId.value != null) {
      await selectDoc(selectedDocId.value, {
        preserveFlash: true,
        preferredVersionId: targetVersion.id,
      });
    }
    flashMsg.value = nextFlash;
  } catch (err) {
    panelError.value = err instanceof ApiError ? err.message : "撤回失败";
  } finally {
    actionBusy.value = "";
  }
}

async function retryActiveVersion() {
  if (!activeVersion.value) return;
  const targetVersion = activeVersion.value;
  actionBusy.value = "retry";
  panelError.value = "";
  flashMsg.value = "";
  try {
    // 版本治理面板按版本最新构建重试（版本路由不接收 X-Idempotency-Key；单任务行级重试见「构建任务」页）
    await api(`/admin/versions/${targetVersion.id}/retry`, { method: "POST" });
    const nextFlash = `已重新触发 v${targetVersion.version_no} 的最新解析构建。`;
    await loadDocs({ skipAutoSelect: true });
    if (selectedDocId.value != null) {
      await selectDoc(selectedDocId.value, {
        preserveFlash: true,
        preferredVersionId: targetVersion.id,
      });
    }
    flashMsg.value = nextFlash;
  } catch (err) {
    panelError.value = err instanceof ApiError ? err.message : "重试构建失败";
  } finally {
    actionBusy.value = "";
  }
}

watch(
  () => [route.query.section, route.query.action, route.query.title],
  () => {
    section.value = resolveSection();
    if (route.query.action === "upload") {
      const qTitle = typeof route.query.title === "string" ? route.query.title : "";
      openUploadPanel(null, qTitle);
    }
  },
);

onMounted(async () => {
  void loadMeta();
  if (route.query.action === "upload") {
    const qTitle = typeof route.query.title === "string" ? route.query.title : "";
    openUploadPanel(null, qTitle);
  }
  if (section.value === "documents") {
    await loadDocs();
  } else {
    loadingDocs.value = false;
  }
});
</script>

<template>
  <div class="page" data-testid="library-govern-page">
    <div class="container">
      <PageHeader
        eyebrow="知识库"
        title="知识库 · 治理"
        subtitle="在同一工作区完成文档上传、构建、版本审核、发布/替代/撤回/重试，以及构建任务、学业规则与问答排障。"
        :embedded="false"
      >
        <template #actions>
          <button
            v-if="section === 'documents'"
            type="button"
            class="btn btn-primary btn-sm"
            data-testid="govern-upload-toggle-btn"
            @click="openUploadPanel(null)"
          >
            <Upload :size="13" /> 上传校园文档
          </button>
        </template>
      </PageHeader>

      <div class="gov-tabs" role="tablist" aria-label="治理分区切换">
        <div class="segmented">
          <button
            type="button"
            role="tab"
            :aria-selected="section === 'documents'"
            :class="{ active: section === 'documents' }"
            data-testid="govern-tab-documents"
            @click="switchSection('documents')"
          >
            文档与版本
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="section === 'tasks'"
            :class="{ active: section === 'tasks' }"
            data-testid="govern-tab-tasks"
            @click="switchSection('tasks')"
          >
            构建任务
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="section === 'rules'"
            :class="{ active: section === 'rules' }"
            data-testid="govern-tab-rules"
            @click="switchSection('rules')"
          >
            学业规则
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="section === 'messages'"
            :class="{ active: section === 'messages' }"
            data-testid="govern-tab-messages"
            @click="switchSection('messages')"
          >
            问答记录
          </button>
        </div>
      </div>

      <!-- 1. 文档与版本（上传 → 构建 → 审核 → 发布/替代/撤回/重试 同一页） -->
      <section v-if="section === 'documents'" class="gov-docs" data-testid="govern-documents-workbench">
        <div class="gov-pipeline card">
          <span class="gov-stage">1. 上传原件</span>
          <span class="gov-arrow">→</span>
          <span class="gov-stage">2. 解析构建</span>
          <span class="gov-arrow">→</span>
          <span class="gov-stage">3. 片段审核</span>
          <span class="gov-arrow">→</span>
          <span class="gov-stage">4. 发布 / 替代 / 撤回 / 重试</span>
          <RouterLink class="text-link" style="margin-left: auto" to="/admin/documents/new">
            独立上传页 <ExternalLink :size="12" />
          </RouterLink>
        </div>

        <!-- 内联上传表单 -->
        <form v-if="uploadOpen" class="card gov-upload" data-testid="govern-upload-form" @submit.prevent="submitUpload">
          <header class="row-between">
            <strong>
              <FileUp :size="15" style="vertical-align: -2px; margin-right: 5px" />
              {{ uploadTargetDoc ? `为《${uploadTargetDoc.title}》上传新版本` : "上传新校园文档" }}
            </strong>
            <button type="button" class="btn btn-quiet btn-sm" @click="uploadOpen = false">收起</button>
          </header>

          <div class="gov-upload__grid">
            <label v-if="!uploadTargetDoc" class="field">
              <span>文档标题</span>
              <input v-model="uploadForm.title" class="input" placeholder="例如：学分修读管理办法" data-testid="govern-upload-title" />
            </label>
            <label v-if="!uploadTargetDoc" class="field">
              <span>分类</span>
              <select v-model="uploadForm.category" class="select">
                <option v-for="c in meta.categories" :key="c" :value="c">{{ c }}</option>
              </select>
            </label>
            <label class="field">
              <span>发布单位</span>
              <input v-model="uploadForm.publisher" class="input" placeholder="例如：教务处" />
            </label>
            <label class="field">
              <span>来源链接（可选）</span>
              <input
                v-model="uploadForm.source_url"
                class="input"
                type="url"
                placeholder="https://..."
                data-testid="govern-upload-source-url"
              />
            </label>
            <label class="field">
              <span>生效日期（可选）</span>
              <input
                v-model="uploadForm.effective_at"
                class="input"
                type="date"
                data-testid="govern-upload-effective-at"
              />
            </label>
            <label class="field">
              <span>失效日期（可选）</span>
              <input
                v-model="uploadForm.expires_at"
                class="input"
                type="date"
                data-testid="govern-upload-expires-at"
              />
            </label>
            <label class="field">
              <span>选择文件（{{ meta.accept.join(" / ") }}）</span>
              <div class="row">
                <input ref="uploadInputRef" type="file" :accept="meta.accept.join(',')" hidden @change="onPickFile" />
                <button type="button" class="btn btn-secondary btn-sm" @click="uploadInputRef?.click()">
                  {{ uploadFile ? uploadFile.name : "选择文件" }}
                </button>
              </div>
            </label>
          </div>

          <div v-if="meta.departments.length" class="row wrap" data-testid="govern-upload-departments">
            <span class="caption">适用院系：</span>
            <button
              v-for="d in meta.departments"
              :key="d"
              type="button"
              class="tag-chip"
              :class="{ 'is-on': uploadForm.departments.includes(d) }"
              @click="toggleUploadList('departments', d)"
            >
              {{ d }}
            </button>
          </div>

          <div v-if="meta.grades.length" class="row wrap" data-testid="govern-upload-grades">
            <span class="caption">适用年级：</span>
            <button
              v-for="g in meta.grades"
              :key="g"
              type="button"
              class="tag-chip"
              :class="{ 'is-on': uploadForm.grades.includes(g) }"
              @click="toggleUploadList('grades', g)"
            >
              {{ g }}
            </button>
          </div>

          <div class="row">
            <button type="submit" class="btn btn-primary btn-sm" :disabled="uploading" data-testid="govern-upload-submit">
              {{ uploading ? "上传中…" : "确认上传并构建" }}
            </button>
          </div>
        </form>

        <p v-if="flashMsg" class="gov-flash" data-testid="govern-flash">{{ flashMsg }}</p>
        <p v-if="docsError || panelError" class="gov-error" role="alert">{{ docsError || panelError }}</p>

        <div class="gov-split">
          <!-- 左：文档列表 -->
          <div class="card gov-list-panel">
            <div class="gov-filter">
              <input v-model="filterQ" class="input" placeholder="搜索文档标题" @keyup.enter="loadDocs()" />
              <select v-model="filterStatus" class="select" @change="loadDocs()">
                <option value="">全部状态</option>
                <option value="published">已发布</option>
                <option value="ready">待审核</option>
                <option value="failed">失败</option>
                <option value="withdrawn">已撤回</option>
              </select>
              <button type="button" class="btn btn-quiet btn-sm" @click="loadDocs()">
                <RefreshCw :size="12" />
              </button>
            </div>

            <div v-if="loadingDocs" class="skeleton" style="height: 160px" />
            <EmptyState
              v-else-if="!docs.length"
              title="暂无校园治理文档"
              description="点击右上角「上传校园文档」开始构建第一份带版本与适用范围的校园制度。"
              compact
            />
            <ul v-else class="gov-doc-list">
              <li v-for="doc in docs" :key="doc.id">
                <button
                  type="button"
                  class="gov-doc-item"
                  :class="{ 'is-active': selectedDocId === doc.id }"
                  @click="selectDoc(doc.id)"
                >
                  <div class="row-between">
                    <strong class="gov-doc-item__title">{{ doc.title }}</strong>
                    <StatusTag v-if="doc.latest_version" :status="doc.latest_version.status" />
                  </div>
                  <div class="caption">
                    {{ doc.category }} · {{ doc.version_count }} 版 ·
                    {{ formatDate(doc.latest_version?.created_at || doc.created_at) }}
                  </div>
                </button>
              </li>
            </ul>
          </div>

          <!-- 右：版本列表 + 审核/发布/替代/撤回/重试 -->
          <div class="card gov-detail-panel">
            <div v-if="loadingDocDetail" class="skeleton" style="height: 200px" />
            <EmptyState
              v-else-if="!selectedDoc"
              title="选择一份文档查看版本流水线"
              description="选中左侧文档后，可在此直接预览片段、审核发布、替代旧版、撤回或重试失败构建。"
              compact
            />
            <template v-else>
              <header class="row-between wrap">
                <div>
                  <h3 class="tagline">{{ selectedDoc.title }}</h3>
                  <p class="caption">
                    {{ selectedDoc.category }} · 共 {{ selectedDoc.version_count }} 个版本，{{ selectedDoc.published_count }} 个已发布
                  </p>
                </div>
                <div class="row">
                  <button
                    type="button"
                    class="btn btn-secondary btn-sm"
                    data-testid="govern-append-version-btn"
                    @click="openUploadPanel(selectedDoc)"
                  >
                    <Upload :size="12" /> 追加新版本
                  </button>
                  <RouterLink class="btn btn-quiet btn-sm" :to="`/admin/documents/${selectedDoc.id}`">
                    完整详情
                  </RouterLink>
                </div>
              </header>

              <div class="gov-versions">
                <button
                  v-for="ver in selectedDoc.versions"
                  :key="ver.id"
                  type="button"
                  class="gov-ver-pill"
                  :class="{ 'is-active': activeVersionId === ver.id }"
                  @click="selectVersion(ver.id)"
                >
                  <span class="num">v{{ ver.version_no }}</span>
                  <StatusTag :status="ver.status" />
                </button>
              </div>

              <template v-if="activeVersion">
                <div class="gov-ver-meta">
                  <span>发布单位：<strong>{{ activeVersion.publisher }}</strong></span>
                  <span>片段数：<strong class="num">{{ activeVersion.chunk_count }}</strong></span>
                  <span>适用年级：<strong>{{ activeVersion.grades.length ? activeVersion.grades.join("、") : "全年级" }}</strong></span>
                  <RouterLink class="text-link" :to="`/admin/versions/${activeVersion.id}`">
                    独立审核页 <ExternalLink :size="11" />
                  </RouterLink>
                </div>

                <!-- 生命周期操作区：发布/替代、撤回、重试 -->
                <div class="gov-ver-actions">
                  <template v-if="activeVersion.status === 'ready' && activeVersion.build_state === 'succeeded'">
                    <div v-if="publishedSiblings.length" class="gov-replace">
                      <span class="caption">发布时替代以下已发布旧版（默认不选，请逐个显式勾选要下架的版本；不选则并行保留，是否生效由适用条件决定）：</span>
                      <label v-for="sib in publishedSiblings" :key="sib.id" class="gov-replace__item">
                        <input
                          type="checkbox"
                          :checked="replaceIds.includes(sib.id)"
                          :data-testid="`govern-replace-checkbox-${sib.id}`"
                          @change="toggleReplace(sib.id)"
                        />
                        <span>v{{ sib.version_no }} ({{ sib.grades.join("、") || "通用" }})</span>
                      </label>
                    </div>
                    <button
                      type="button"
                      class="btn btn-primary btn-sm"
                      :disabled="actionBusy === 'publish'"
                      data-testid="govern-publish-btn"
                      @click="publishActiveVersion"
                    >
                      <CheckCircle2 :size="13" /> {{ actionBusy === "publish" ? "发布中…" : "审核通过并发布" }}
                    </button>
                  </template>

                  <template v-if="activeVersion.status === 'published'">
                    <div class="row wrap">
                      <input
                        v-model="withdrawReason"
                        class="input"
                        style="max-width: 260px"
                        placeholder="撤回原因（可选）"
                      />
                      <button
                        type="button"
                        class="btn btn-quiet btn-sm"
                        :disabled="actionBusy === 'withdraw'"
                        data-testid="govern-withdraw-btn"
                        @click="withdrawActiveVersion"
                      >
                        <ArchiveX :size="13" /> {{ actionBusy === "withdraw" ? "撤回中…" : "撤回该版本" }}
                      </button>
                    </div>
                  </template>

                  <button
                    v-if="activeVersion.status === 'failed' || activeVersion.build_state === 'failed' || activeVersion.build_state === 'dead_letter'"
                    type="button"
                    class="btn btn-secondary btn-sm"
                    :disabled="actionBusy === 'retry'"
                    data-testid="govern-retry-btn"
                    @click="retryActiveVersion"
                  >
                    <RotateCcw :size="13" /> {{ actionBusy === "retry" ? "重试中…" : "重试该版本最新构建" }}
                  </button>
                </div>

                <!-- 解析片段预览 -->
                <div class="gov-chunks">
                  <p class="caption">片段预览（前 {{ Math.min(5, previewChunks.length) }} / {{ previewChunks.length }} 条）</p>
                  <div v-if="loadingPreview" class="skeleton" style="height: 80px" />
                  <ul v-else-if="previewChunks.length" class="gov-chunk-list">
                    <li v-for="ck in previewChunks.slice(0, 5)" :key="ck.id" class="gov-chunk">
                      <strong class="caption">{{ ck.heading_path || `片段 #${ck.chunk_index + 1}` }}</strong>
                      <p>{{ ck.content.slice(0, 220) }}{{ ck.content.length > 220 ? "…" : "" }}</p>
                    </li>
                  </ul>
                  <p v-else class="caption">暂无可预览片段。</p>
                </div>
              </template>
            </template>
          </div>
        </div>
      </section>

      <!-- 2. 构建任务 -->
      <TasksPage v-else-if="section === 'tasks'" />

      <!-- 3. 学业规则 -->
      <AcademicRulesPage v-else-if="section === 'rules'" />

      <!-- 4. 问答记录（排障入口） -->
      <AdminMessagesPage v-else-if="section === 'messages'" />
    </div>
  </div>
</template>

<style scoped>
.gov-tabs {
  margin-bottom: 16px;
}

.gov-docs {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

/* ---- 流水线 ---- */
.gov-pipeline {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 14px 18px;
  font-size: 12.5px;
  color: var(--ink-3);
}

.gov-stage {
  height: 28px;
  display: inline-flex;
  align-items: center;
  padding: 0 12px;
  border-radius: var(--r-pill);
  background: var(--accent-soft);
  border: 1px solid var(--accent-line);
  color: var(--accent-deep);
  font-weight: 600;
}

.gov-arrow {
  color: var(--line-strong);
}

/* ---- 内联上传表单 ---- */
.gov-upload {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.gov-upload__grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 14px;
}

.tag-chip {
  height: 30px;
  padding: 0 13px;
  border-radius: var(--r-pill);
  background: var(--well);
  border: 1px solid var(--well-line);
  color: var(--ink-2);
  font-size: 12.5px;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.tag-chip:hover {
  color: var(--ink);
  box-shadow: inset 0 0 0 1px var(--line-2);
}
}

.tag-chip.is-on {
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  color: var(--accent-deep);
  font-weight: 600;
}

.gov-flash,
.gov-error {
  padding: 12px 16px;
  border-radius: var(--r-sm);
  font-size: 13px;
  line-height: 1.6;
}

.gov-flash {
  background: var(--color-success-bg);
  color: var(--color-success);
}

.gov-error {
  background: var(--color-danger-bg);
  color: var(--color-danger);
}

/* ---- 左右分栏 ---- */
.gov-split {
  display: grid;
  grid-template-columns: minmax(260px, 0.95fr) minmax(0, 1.45fr);
  gap: 16px;
  align-items: start;
}

.gov-list-panel,
.gov-detail-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.gov-filter {
  display: flex;
  gap: 8px;
}

.gov-filter .input {
  flex: 1;
  min-width: 0;
}

.gov-filter .select {
  flex: 0 0 116px;
}

.gov-doc-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.gov-doc-item {
  width: 100%;
  min-height: 56px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border: 0;
  border-radius: var(--r-sm);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  color: var(--ink);
  text-align: left;
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease);}

@media (hover: hover) and (pointer: fine) {

.gov-doc-item:hover {
  box-shadow: inset 0 0 0 1px var(--line-2);
}
}

.gov-doc-item.is-active {
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
}

.gov-doc-item__title {
  font-size: 14px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--ink);
}

.gov-versions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.gov-ver-pill {
  height: 30px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--r-pill);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  color: var(--ink-2);
  font-size: 12.5px;
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease);}

@media (hover: hover) and (pointer: fine) {

.gov-ver-pill:hover {
  box-shadow: inset 0 0 0 1px var(--line-2);
}
}

.gov-ver-pill.is-active {
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
}

.gov-ver-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 16px;
  padding: 12px 14px;
  border-radius: var(--r-sm);
  background: var(--well);
  font-size: 12.5px;
  color: var(--ink-2);
}

.gov-ver-meta strong {
  color: var(--ink);
  font-weight: 600;
}

.gov-ver-actions {
  display: flex;
  flex-direction: column;
  gap: 10px;
  align-items: flex-start;
}

.gov-replace {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  font-size: 12.5px;
}

.gov-replace__item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--ink-2);
}

.gov-replace__item input {
  accent-color: var(--accent);
}

.gov-chunks {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
}

.gov-chunk-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.gov-chunk {
  padding: 12px 14px;
  border-radius: var(--r-sm);
  background: var(--well);
  font-size: 13px;
  line-height: 1.7;
  color: var(--ink-2);
}

.gov-chunk strong {
  display: block;
  margin-bottom: 4px;
  color: var(--ink);
  font-weight: 600;
}

@media (max-width: 960px) {
  .gov-split,
  .gov-upload__grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .gov-filter {
    flex-wrap: wrap;
  }

  .gov-filter .select {
    flex: 1 1 140px;
  }
}
</style>
