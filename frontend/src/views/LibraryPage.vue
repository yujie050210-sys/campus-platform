<script setup lang="ts">
import { onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { FileText, Trash2, Upload } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import EmptyState from "../components/EmptyState.vue";
import StatusTag from "../components/StatusTag.vue";
import { api, ApiError, formatDate, newIdempotencyKey } from "../api/client";
import type { LibraryDocument } from "../api/types";

const scope = ref<"personal" | "campus">("personal");
const items = ref<LibraryDocument[]>([]);
const loading = ref(false);
const error = ref("");
const uploading = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);
const pickedFile = ref<File | null>(null);
const title = ref("");
const busyId = ref<number | null>(null);

const accepts = ".pdf,.docx,.md,.txt";

function truncate(name: string, limit = 18): string {
  return name.length > limit ? `${name.slice(0, limit - 1)}…` : name;
}


async function load() {
  loading.value = true;
  error.value = "";
  try {
    const data = await api<{ items: LibraryDocument[] }>(`/library?scope=${scope.value}`);
    items.value = data.items;
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    loading.value = false;
  }
}

function switchScope(next: "personal" | "campus") {
  scope.value = next;
  load();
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
  const form = new FormData();
  form.append("file", pickedFile.value);
  form.append("title", title.value || pickedFile.value.name);
  form.append("category", "课程资料");
  uploading.value = true;
  try {
    await api("/personal-documents", { method: "POST", form });
    ElMessage.success("资料已上传并完成解析");
    pickedFile.value = null;
    title.value = "";
    if (fileInput.value) fileInput.value.value = "";
    await load();
  } catch (err) {
    ElMessage.error((err as ApiError).message);
  } finally {
    uploading.value = false;
  }
}

async function remove(doc: LibraryDocument) {
  if (!window.confirm(`删除《${doc.title}》？删除后历史回答中的原文将不再展示。`)) return;
  busyId.value = doc.id;
  try {
    await api(`/personal-documents/${doc.id}`, {
      method: "DELETE",
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    ElMessage.success("资料已删除，检索立即失效");
    await load();
  } catch (err) {
    ElMessage.error((err as ApiError).message);
  } finally {
    busyId.value = null;
  }
}

onMounted(load);
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        title="学习资料"
        subtitle="两个知识空间分开维护：校园资料经管理员审核发布，个人资料只有你能检索。"
      >
        <template #actions>
          <div class="segmented">
            <button type="button" :class="{ active: scope === 'personal' }" @click="switchScope('personal')">我的资料</button>
            <button type="button" :class="{ active: scope === 'campus' }" @click="switchScope('campus')">校园资料</button>
          </div>
        </template>
      </PageHeader>

      <p v-if="error" class="error-banner">{{ error }}</p>

      <section v-if="scope === 'personal'" class="upload-card card">
        <div class="upload-copy">
          <h2 class="tagline">上传学习资料</h2>
          <p class="caption">支持文本 PDF、DOCX、Markdown、TXT，单文件不超过 25 MB。扫描件需要 OCR，当前版本不支持。</p>
        </div>
        <div class="upload-controls">
          <input ref="fileInput" type="file" :accept="accepts" hidden @change="onPick" />
          <button class="btn btn-secondary btn-sm pick" type="button" @click="fileInput?.click()">
            <FileText :size="13" />
            {{ pickedFile ? truncate(pickedFile.name) : "选择文件" }}
          </button>
          <input v-model="title" class="input" placeholder="资料标题（可选）" />
          <button class="btn btn-primary btn-sm" type="button" :disabled="uploading" @click="upload">
            <Upload :size="13" /> {{ uploading ? "解析中…" : "上传并解析" }}
          </button>
        </div>
        <p class="fine-print">你应当只上传自己有权使用的材料。个人资料不会自动公开，也不会进入校园知识库。</p>
      </section>

      <div v-if="loading" class="stack">
        <div class="skeleton" style="height: 72px" />
        <div class="skeleton" style="height: 72px" />
      </div>

      <template v-else>
        <EmptyState
          v-if="!items.length && scope === 'personal'"
          title="还没有个人资料"
          description="上传课程讲义或复习提纲后，可以在 AI 助手中选择“个人资料”范围提问。"
        />
        <EmptyState
          v-else-if="!items.length"
          title="还没有已发布的校园资料"
          description="管理员上传并发布后，这里会出现带版本与适用范围的公开资料。"
        />

        <div v-else class="doc-list">
          <article v-for="doc in items" :key="doc.id" class="doc-card card">
            <div class="doc-icon"><FileText :size="18" /></div>
            <div class="grow">
              <div class="doc-title-row">
                <h3>{{ doc.title }}</h3>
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
              <button
                v-if="doc.scope === 'personal'"
                class="btn btn-sm btn-danger"
                type="button"
                :disabled="busyId === doc.id"
                @click="remove(doc)"
              >
                <Trash2 :size="12" /> 删除
              </button>
            </div>
          </article>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.upload-card {
  margin-bottom: 24px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.upload-controls {
  display: grid;
  grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr) auto;
  gap: 10px;
  align-items: center;
}

.pick {
  justify-self: start;
  justify-content: flex-start;
  max-width: 100%;
  overflow: hidden;
  white-space: nowrap;
}

.doc-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.doc-card {
  display: flex;
  gap: 16px;
  align-items: flex-start;
  padding: 20px;
}

.doc-icon {
  width: 36px;
  height: 36px;
  flex: 0 0 36px;
  border-radius: var(--radius-sm);
  background: var(--color-parchment);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--color-muted-80);
}

.doc-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.doc-title-row h3 {
  font-size: 15px;
  font-weight: 600;
}

.doc-card .caption {
  margin-top: 5px;
}

.scope-row {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 8px;
}

.doc-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex: 0 0 auto;
}

.error-text {
  margin-top: 8px;
  font-size: 12px;
  color: var(--color-danger);
}

.error-banner {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  border-radius: var(--radius-md);
  padding: 12px 16px;
  font-size: 13px;
  margin-bottom: 16px;
}

@media (max-width: 833px) {
  .upload-controls {
    grid-template-columns: minmax(0, 1fr);
  }
  .doc-card {
    flex-wrap: wrap;
  }
}
</style>
