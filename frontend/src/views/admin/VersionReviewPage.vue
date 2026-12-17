<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { CheckCircle2, RotateCcw, ArchiveX, Info } from "lucide-vue-next";
import PageHeader from "../../components/PageHeader.vue";
import StatusTag from "../../components/StatusTag.vue";
import EmptyState from "../../components/EmptyState.vue";
import { api, ApiError, formatDate } from "../../api/client";
import type { DocumentVersion, LibraryDocument } from "../../api/types";

const route = useRoute();
const router = useRouter();
const versionId = Number(route.params.id);
const fromUpload = route.query.from === "upload";

type Chunk = {
  id: number;
  chunk_index: number;
  content: string;
  heading_path: string;
  locator: Record<string, unknown>;
};

const version = ref<DocumentVersion | null>(null);
const chunks = ref<Chunk[]>([]);
const siblings = ref<DocumentVersion[]>([]);
const loading = ref(true);
const error = ref("");
const flash = ref("");
const busy = ref("");

const meta = ref<{ departments: string[]; grades: string[] }>({ departments: [], grades: [] });

const form = reactive({
  publisher: "",
  source_url: "",
  effective_at: "",
  expires_at: "",
  departments: [] as string[],
  grades: [] as string[],
});

const replaces = ref<number[]>([]);
const withdrawReason = ref("");
const expanded = ref<number | null>(null);

const publishedSiblings = computed(() =>
  siblings.value.filter((item) => item.status === "published" && item.id !== versionId),
);

const locked = computed(() => !version.value || version.value.status === "published" || version.value.status === "deleted");

const canPublish = computed(() => version.value?.status === "ready" && version.value.build_state === "succeeded");

const canWithdraw = computed(() => version.value?.status === "published");


function locatorText(locator: Record<string, unknown>): string {
  const parts: string[] = [];
  if (typeof locator.page === "number") parts.push(`第 ${locator.page} 页`);
  if (typeof locator.paragraph === "number") parts.push(`第 ${locator.paragraph} 段`);
  if (typeof locator.char_start === "number") parts.push(`字符 ${locator.char_start}`);
  return parts.join(" · ") || "无定位信息";
}

function fill(next: DocumentVersion) {
  form.publisher = next.publisher;
  form.source_url = next.source_url;
  form.effective_at = next.effective_at || "";
  form.expires_at = next.expires_at || "";
  form.departments = [...next.departments];
  form.grades = [...next.grades];
}

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const data = await api<{ version: DocumentVersion; chunks: Chunk[] }>(`/admin/versions/${versionId}/preview`);
    version.value = data.version;
    chunks.value = data.chunks;
    fill(data.version);
    const doc = await api<LibraryDocument>(`/admin/documents/${data.version.document_id}`);
    siblings.value = doc.versions;
    // 默认不预选任何已发布旧版，必须逐个显式勾选，避免误撤其他适用范围的版本。
    replaces.value = [];
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    loading.value = false;
  }
}

function toggle(list: "departments" | "grades", value: string) {
  const current = form[list];
  form[list] = current.includes(value) ? current.filter((v) => v !== value) : [...current, value];
}

function toggleReplace(id: number) {
  replaces.value = replaces.value.includes(id) ? replaces.value.filter((v) => v !== id) : [...replaces.value, id];
}

async function save() {
  busy.value = "save";
  error.value = "";
  flash.value = "";
  try {
    const updated = await api<DocumentVersion>(`/admin/versions/${versionId}`, {
      method: "PATCH",
      body: {
        publisher: form.publisher,
        source_url: form.source_url,
        effective_at: form.effective_at || "",
        expires_at: form.expires_at || "",
        departments: form.departments,
        grades: form.grades,
      },
    });
    version.value = updated;
    fill(updated);
    flash.value = "版本信息已保存。";
    await load();
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    busy.value = "";
  }
}

async function publish() {
  busy.value = "publish";
  error.value = "";
  flash.value = "";
  try {
    const data = await api<{ version: DocumentVersion; replaced_ids: number[] }>(
      `/admin/versions/${versionId}/publish`,
      {
        method: "POST",
        body: { replaces_version_ids: [...replaces.value], expected_version: version.value?.version_no },
      },
    );
    version.value = data.version;
    const replaced = Array.isArray(data.replaced_ids) ? data.replaced_ids : [];
    const nextFlash = replaced.length
      ? `已发布 v${data.version.version_no}（是否生效由适用条件决定），同时下架 ${replaced.length} 个旧版本。`
      : `已发布 v${data.version.version_no}（是否生效由适用条件决定）。`;
    await load();
    flash.value = nextFlash;
  } catch (err) {
    const failure = err as ApiError;
    error.value =
      failure.code === "VERSION_CONFLICT" ? "版本状态已变化，请刷新页面后重新确认。" : failure.message;
  } finally {
    busy.value = "";
  }
}

async function withdraw() {
  if (!withdrawReason.value.trim()) {
    error.value = "请填写下架原因";
    return;
  }
  busy.value = "withdraw";
  error.value = "";
  flash.value = "";
  try {
    await api(`/admin/versions/${versionId}/withdraw`, {
      method: "POST",
      body: { reason: withdrawReason.value.trim() },
    });
    await load();
    flash.value = "版本已下架，学生端不再检索到该版本。";
    withdrawReason.value = "";
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    busy.value = "";
  }
}

async function retry() {
  busy.value = "retry";
  error.value = "";
  flash.value = "";
  try {
    // 版本审核页按版本最新构建重试（该版本路由不接收 X-Idempotency-Key；行级重试见 TasksPage）
    await api(`/admin/versions/${versionId}/retry`, { method: "POST" });
    await load();
    flash.value = "已重新触发该版本的最新构建。";
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    busy.value = "";
  }
}

onMounted(async () => {
  try {
    meta.value = await api("/admin/meta");
  } catch {
    /* 忽略：院系年级留空时仍可浏览 */
  }
  await load();
});
</script>

<template>
  <div class="page">
    <div class="container">
      <div v-if="loading" class="skeleton" style="height: 240px" />

      <template v-else-if="version">
        <PageHeader
          eyebrow="Version review"
          :title="version.document_title || '版本审核'"
          :subtitle="`v${version.version_no} · ${version.file_name} · 共 ${version.chunk_count} 个片段`"
        >
          <template #actions>
            <RouterLink class="btn btn-quiet btn-sm" :to="`/admin/documents/${version.document_id}`">
              返回文档
            </RouterLink>
            <StatusTag :status="version.status" />
          </template>
        </PageHeader>

        <p v-if="fromUpload && version.status === 'ready'" class="banner banner-ok">
          <CheckCircle2 :size="16" />
          解析构建成功，共生成 {{ version.chunk_count }} 个可检索片段。确认内容与适用范围后发布。
        </p>
        <p v-if="flash" class="banner banner-ok" data-testid="review-flash">{{ flash }}</p>
        <p v-if="error" class="banner banner-error">{{ error }}</p>

        <p v-if="version.status === 'failed'" class="banner banner-error">
          <span>构建失败：{{ version.error_message || "未知原因" }}</span>
          <button class="btn btn-sm btn-secondary" type="button" :disabled="busy === 'retry'" @click="retry">
            <RotateCcw :size="13" /> 重试该版本最新构建
          </button>
        </p>

        <div class="layout">
          <div class="main stack">
            <section class="card">
              <div class="section-head">
                <h2>片段预览</h2>
                <p class="caption">学生看到的就是这些片段，引用定位使用这里的页码与章节。</p>
              </div>

              <div v-if="chunks.length" class="chunks">
                <article v-for="chunk in chunks" :key="chunk.id" class="chunk">
                  <header class="chunk__head">
                    <span class="tag tag-info num">#{{ chunk.chunk_index + 1 }}</span>
                    <span class="chunk__heading">{{ chunk.heading_path || "正文" }}</span>
                    <span class="caption num">{{ locatorText(chunk.locator) }}</span>
                  </header>
                  <p class="chunk__body" :class="{ clamped: expanded !== chunk.id }">{{ chunk.content }}</p>
                  <button
                    v-if="chunk.content.length > 220"
                    class="text-link"
                    type="button"
                    @click="expanded = expanded === chunk.id ? null : chunk.id"
                  >
                    {{ expanded === chunk.id ? "收起" : "展开" }}
                  </button>
                </article>
              </div>

              <EmptyState
                v-else
                title="还没有可预览片段"
                :description="version.status === 'failed' ? '构建失败，请检查文件后重试。' : '构建仍在进行，稍后刷新查看。'"
                compact
              />
            </section>

            <section v-if="version.status !== 'draft'" class="card">
              <div class="section-head">
                <h2>构建记录</h2>
              </div>
              <dl class="facts">
                <div><dt>构建状态</dt><dd>{{ version.build_state }}</dd></div>
                <div><dt>向量维度</dt><dd class="num">{{ version.embedding_dimension || "—" }}</dd></div>
                <div><dt>需要 OCR</dt><dd>{{ version.needs_ocr ? "是（当前不支持）" : "否" }}</dd></div>
                <div><dt>更新时间</dt><dd class="num">{{ formatDate(version.updated_at || version.created_at) }}</dd></div>
              </dl>
              <p v-if="version.withdraw_reason" class="hint">下架原因：{{ version.withdraw_reason }}</p>
            </section>
          </div>

          <aside class="side stack">
            <section class="card">
              <div class="section-head">
                <h2>元信息</h2>
              </div>
              <p v-if="locked" class="hint locked-hint">
                <Info :size="14" /> 已发布版本正文与元信息不可原地修改，如需调整请上传新版本。
              </p>
              <div class="stack-sm">
                <div class="field">
                  <label>发布单位</label>
                  <input v-model="form.publisher" class="input" :disabled="locked" />
                </div>
                <div class="field">
                  <label>来源链接</label>
                  <input v-model="form.source_url" class="input" :disabled="locked" placeholder="https://" />
                </div>
                <div class="grid-2">
                  <div class="field">
                    <label>生效日期</label>
                    <input v-model="form.effective_at" class="input" type="date" :disabled="locked" />
                  </div>
                  <div class="field">
                    <label>失效日期</label>
                    <input v-model="form.expires_at" class="input" type="date" :disabled="locked" />
                  </div>
                </div>
                <div class="field">
                  <label>适用院系</label>
                  <div class="chips">
                    <button
                      v-for="item in meta.departments"
                      :key="item"
                      class="chip"
                      :class="{ 'is-on': form.departments.includes(item) }"
                      type="button"
                      :disabled="locked"
                      @click="toggle('departments', item)"
                    >
                      {{ item }}
                    </button>
                  </div>
                </div>
                <div class="field">
                  <label>适用年级</label>
                  <div class="chips">
                    <button
                      v-for="item in meta.grades"
                      :key="item"
                      class="chip"
                      :class="{ 'is-on': form.grades.includes(item) }"
                      type="button"
                      :disabled="locked"
                      @click="toggle('grades', item)"
                    >
                      {{ item }}
                    </button>
                  </div>
                </div>
                <button
                  v-if="!locked"
                  class="btn btn-secondary btn-sm btn-block"
                  type="button"
                  :disabled="busy === 'save'"
                  @click="save"
                >
                  {{ busy === "save" ? "保存中…" : "保存元信息" }}
                </button>
              </div>
            </section>

            <section v-if="canPublish" class="card publish-card">
              <div class="section-head">
                <h2>发布</h2>
              </div>
              <p class="hint" style="margin-bottom: 12px">
                发布后该版本状态转为「已发布」，是否生效由适用院系、年级与有效日期条件决定。仅被显式勾选的旧版本会转为已下架，历史引用仍指向旧版本。
              </p>
              <div v-if="publishedSiblings.length" class="replaces">
                <p class="caption">逐个显式勾选要替代下架的已发布版本（默认不选，不选则并行保留）</p>
                <label v-for="item in publishedSiblings" :key="item.id" class="checkline replace-row">
                  <input
                    type="checkbox"
                    :checked="replaces.includes(item.id)"
                    :data-testid="`review-replace-checkbox-${item.id}`"
                    @change="toggleReplace(item.id)"
                  />
                  <span class="num">v{{ item.version_no }}</span>
                  <span class="caption">
                    {{ item.grades.length ? item.grades.join("、") : "全校通用" }}
                  </span>
                </label>
              </div>
              <p v-else class="hint">这是该文档的首个发布版本，无需替代其它版本。</p>
              <button
                class="btn btn-primary btn-block"
                type="button"
                :disabled="busy === 'publish'"
                data-testid="review-publish-btn"
                @click="publish"
              >
                {{ busy === "publish" ? "发布中…" : "确认发布" }}
              </button>
            </section>

            <section v-if="canWithdraw" class="card">
              <div class="section-head">
                <h2>下架</h2>
              </div>
              <p class="hint" style="margin-bottom: 10px">
                下架后学生端立即检索不到该版本。已有回答中的引用会显示为「已下架」，不再展开正文。
              </p>
              <div class="field">
                <label>下架原因</label>
                <input v-model="withdrawReason" class="input" placeholder="如：已被新版替代 / 内容有误" />
              </div>
              <button
                class="btn btn-danger btn-sm btn-block"
                type="button"
                :disabled="busy === 'withdraw'"
                @click="withdraw"
              >
                <ArchiveX :size="14" /> 确认下架
              </button>
            </section>

            <section v-if="version.status === 'processing'" class="card">
              <p class="hint">构建进行中，请稍后刷新。</p>
              <button class="btn btn-quiet btn-sm btn-block" type="button" @click="load">刷新状态</button>
            </section>
          </aside>
        </div>
      </template>

      <EmptyState v-else :title="error || '版本不存在'" description="可能已被删除，或链接中的编号不正确。">
        <button class="btn btn-secondary btn-sm" type="button" @click="router.back()">返回上一页</button>
      </EmptyState>
    </div>
  </div>
</template>

<style scoped>
.layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 340px;
  gap: 20px;
  align-items: start;
}

.side {
  position: sticky;
  top: calc(var(--nav-height) + var(--desktop-titlebar-h, 0px) + 12px);
}

.section-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}

.section-head h2 {
  font-family: var(--font-display);
  font-size: 18px;
  font-weight: 650;
}

.chunks {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.chunk {
  border-radius: var(--r-md);
  padding: 16px;
  background: var(--well);
  border: 1px solid var(--well-line);
}

.chunk__head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.chunk__heading {
  font-size: 13px;
  font-weight: 600;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chunk__body {
  font-size: 14px;
  line-height: 1.8;
  color: var(--ink-2);
  white-space: pre-wrap;
}

.chunk__body.clamped {
  display: -webkit-box;
  -webkit-line-clamp: 4;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.facts {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 20px;
  font-size: 13px;
}

.facts dt {
  color: var(--ink-3);
  font-size: 12.5px;
  margin-bottom: 2px;
}

.facts dd {
  color: var(--ink);
  word-break: break-all;
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.chip {
  background: var(--well);
  border: 1px solid var(--well-line);
  border-radius: var(--r-pill);
  padding: 6px 13px;
  font-size: 12.5px;
  color: var(--ink-2);
  transition:
    background-color var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.chip:hover:not(:disabled) {
  box-shadow: inset 0 0 0 1px var(--line-2);
  color: var(--ink);
}
}

.chip.is-on {
  background: var(--accent);
  box-shadow: none;
  color: var(--accent-ink);
  font-weight: 600;
}

@media (hover: hover) and (pointer: fine) {

.chip.is-on:hover:not(:disabled) {
  background: var(--accent);
  box-shadow: none;
  color: var(--accent-ink);
  font-weight: 600;
}
}

.chip:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.locked-hint {
  display: flex;
  gap: 6px;
  align-items: flex-start;
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  border-radius: var(--r-sm);
  padding: 10px 12px;
  margin-bottom: 14px;
}

.replaces {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 14px;
}

.replace-row {
  font-size: 13px;
  gap: 8px;
}

.banner {
  display: flex;
  align-items: center;
  gap: 10px;
  border-radius: var(--r-md);
  padding: 12px 16px;
  font-size: 13px;
  margin-bottom: 16px;
  flex-wrap: wrap;
}

.banner-ok {
  background: color-mix(in srgb, var(--good) 14%, transparent);
  color: var(--good);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--good) 30%, transparent);
}

.banner-error {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--bad) 30%, transparent);
}

@media (max-width: 1023px) {
  .layout {
    grid-template-columns: minmax(0, 1fr);
  }
  .side {
    position: static;
  }
}
</style>
