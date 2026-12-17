<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { FileUp, Info } from "lucide-vue-next";
import PageHeader from "../../components/PageHeader.vue";
import { api, ApiError } from "../../api/client";
import type { LibraryDocument } from "../../api/types";

const route = useRoute();
const router = useRouter();

const documentId = computed(() => (route.params.id ? Number(route.params.id) : null));
const isNewVersion = computed(() => documentId.value !== null);

const meta = ref<{ departments: string[]; grades: string[]; categories: string[]; accept: string[] }>({
  departments: [],
  grades: [],
  categories: ["综合"],
  accept: [".pdf", ".docx", ".md", ".txt"],
});

const existing = ref<LibraryDocument | null>(null);
const file = ref<File | null>(null);
const dragging = ref(false);
const inputRef = ref<HTMLInputElement | null>(null);

const form = ref({
  title: "",
  category: "综合",
  publisher: "重庆文理学院",
  source_url: "",
  published_at: "",
  effective_at: "",
  expires_at: "",
  departments: [] as string[],
  grades: [] as string[],
});

const busy = ref(false);
const uploading = ref(false);
const error = ref("");
const duplicate = ref<{ document_id: number; version_id: number } | null>(null);

const acceptAttr = computed(() => meta.value.accept.join(","));

function pick() {
  inputRef.value?.click();
}

function onSelect(event: Event) {
  const target = event.target as HTMLInputElement;
  if (target.files && target.files[0]) accept(target.files[0]);
}

function onDrop(event: DragEvent) {
  dragging.value = false;
  const dropped = event.dataTransfer?.files?.[0];
  if (dropped) accept(dropped);
}

function accept(next: File) {
  error.value = "";
  duplicate.value = null;
  const lower = next.name.toLowerCase();
  if (!meta.value.accept.some((ext) => lower.endsWith(ext))) {
    error.value = `仅支持 ${meta.value.accept.join(" / ")} 格式`;
    return;
  }
  if (next.size > 25 * 1024 * 1024) {
    error.value = "文件超过 25 MB 上限";
    return;
  }
  file.value = next;
  if (!isNewVersion.value && !form.value.title) {
    form.value.title = next.name.replace(/\.[^.]+$/, "");
  }
}

function toggle(list: "departments" | "grades", value: string) {
  const current = form.value[list];
  form.value[list] = current.includes(value) ? current.filter((v) => v !== value) : [...current, value];
}

function humanSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
}

async function submit() {
  error.value = "";
  duplicate.value = null;
  if (!file.value) {
    error.value = "请先选择要上传的文件";
    return;
  }
  if (!isNewVersion.value && !form.value.title.trim()) {
    error.value = "请填写文档标题";
    return;
  }
  if (form.value.effective_at && form.value.expires_at && form.value.effective_at > form.value.expires_at) {
    error.value = "生效日期不能晚于失效日期";
    return;
  }

  const body = new FormData();
  body.append("file", file.value);
  if (!isNewVersion.value) {
    body.append("title", form.value.title.trim());
    body.append("category", form.value.category);
  }
  body.append("publisher", form.value.publisher);
  body.append("source_url", form.value.source_url);
  body.append("published_at", form.value.published_at);
  body.append("effective_at", form.value.effective_at);
  body.append("expires_at", form.value.expires_at);
  body.append("departments", JSON.stringify(form.value.departments));
  body.append("grades", JSON.stringify(form.value.grades));

  busy.value = true;
  uploading.value = true;
  try {
    const path = isNewVersion.value ? `/admin/documents/${documentId.value}/versions` : "/admin/documents";
    const data = await api<{ document: LibraryDocument; version: { id: number } }>(path, { method: "POST", form: body });
    uploading.value = false;
    await router.push(`/admin/versions/${data.version.id}?from=upload`);
  } catch (err) {
    const failure = err as ApiError;
    if (failure.code === "DUPLICATE_FILE") {
      duplicate.value = failure.detail as unknown as { document_id: number; version_id: number };
      error.value = "该文件此前已上传过，未重复建库。";
    } else {
      error.value = failure.message;
    }
    busy.value = false;
    uploading.value = false;
  }
}

onMounted(async () => {
  if (!isNewVersion.value) {
    const qTitle = typeof route.query.title === "string" ? route.query.title.trim() : "";
    const qCategory = typeof route.query.category === "string" ? route.query.category.trim() : "";
    if (qTitle) form.value.title = qTitle;
    if (qCategory) form.value.category = qCategory;
  }
  try {
    meta.value = await api("/admin/meta");
  } catch {
    /* 使用默认分类兜底 */
  }
  if (isNewVersion.value) {
    try {
      existing.value = await api<LibraryDocument>(`/admin/documents/${documentId.value}`);
      form.value.publisher = existing.value.latest_version?.publisher || form.value.publisher;
    } catch (err) {
      error.value = (err as ApiError).message;
    }
  }
});
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        :eyebrow="isNewVersion ? 'New version' : 'New document'"
        :title="isNewVersion ? '上传新版本' : '上传校园资料'"
        :subtitle="
          isNewVersion
            ? `为《${existing?.title || '…'}》追加版本。旧版本仍会保留，发布时可选择替代哪一版，毕业年级与在校年级可并存。`
            : '文件会即时解析并构建检索索引；构建成功的版本进入待审核，审核通过后才进入 AI 回答的证据范围。'
        "
      />

      <p v-if="existing" class="notice card">
        <Info :size="16" />
        <span>
          当前共有 {{ existing.version_count }} 个版本，其中 {{ existing.published_count }} 个已发布。
          已发布版本正文不可原地修改，只能追加新版本。
        </span>
      </p>

      <div class="layout">
        <form class="card stack" @submit.prevent="submit">
          <div
            class="dropzone"
            :class="{ 'is-dragging': dragging, 'has-file': !!file }"
            role="button"
            tabindex="0"
            @click="pick"
            @keydown.enter="pick"
            @dragover.prevent="dragging = true"
            @dragleave.prevent="dragging = false"
            @drop.prevent="onDrop"
          >
            <input ref="inputRef" type="file" :accept="acceptAttr" hidden @change="onSelect" />
            <FileUp :size="26" />
            <template v-if="file">
              <p class="dropzone__title">{{ file.name }}</p>
              <p class="caption num">{{ humanSize(file.size) }} · 点击可重新选择</p>
            </template>
            <template v-else>
              <p class="dropzone__title">拖入文件，或点击选择</p>
              <p class="caption">支持 {{ meta.accept.join(" / ") }}，单个文件不超过 25 MB</p>
            </template>
          </div>

          <div v-if="!isNewVersion" class="grid-2">
            <div class="field">
              <label for="title">文档标题</label>
              <input id="title" v-model="form.title" class="input" placeholder="如：重庆文理学院本科生学籍管理规定" />
              <p class="hint">标题会作为引用来源展示给学生，请使用正式全称。</p>
            </div>
            <div class="field">
              <label for="category">分类</label>
              <select id="category" v-model="form.category" class="select">
                <option v-for="item in meta.categories" :key="item" :value="item">{{ item }}</option>
              </select>
            </div>
          </div>

          <div class="grid-2">
            <div class="field">
              <label for="publisher">发布单位</label>
              <input id="publisher" v-model="form.publisher" class="input" />
            </div>
            <div class="field">
              <label for="source_url">来源链接（可选）</label>
              <input id="source_url" v-model="form.source_url" class="input" placeholder="https://" />
            </div>
          </div>

          <div class="grid-3">
            <div class="field">
              <label for="published_at">发布日期</label>
              <input id="published_at" v-model="form.published_at" class="input" type="date" />
            </div>
            <div class="field">
              <label for="effective_at">生效日期</label>
              <input id="effective_at" v-model="form.effective_at" class="input" type="date" />
              <p class="hint">生效日期晚于今天时，学生暂时检索不到。</p>
            </div>
            <div class="field">
              <label for="expires_at">失效日期</label>
              <input id="expires_at" v-model="form.expires_at" class="input" type="date" />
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
                @click="toggle('departments', item)"
              >
                {{ item }}
              </button>
            </div>
            <p class="hint">不选表示全校通用；选了则仅这些院系的学生可以检索到该版本。</p>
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
                @click="toggle('grades', item)"
              >
                {{ item }}
              </button>
            </div>
            <p class="hint">学籍类文件按年级区分时必填，避免新生与毕业生看到相互矛盾的条款。</p>
          </div>

          <p v-if="error" class="error-banner">
            {{ error }}
            <RouterLink v-if="duplicate" class="text-link" :to="`/admin/documents/${duplicate.document_id}`">
              查看已有文档
            </RouterLink>
          </p>

          <div class="row-between actions">
            <RouterLink class="btn btn-quiet" :to="isNewVersion ? `/admin/documents/${documentId}` : '/admin/documents'">
              取消
            </RouterLink>
            <button class="btn btn-primary" type="submit" :disabled="busy">
              {{ uploading ? "解析构建中…" : isNewVersion ? "上传并构建" : "上传并构建" }}
            </button>
          </div>
        </form>

        <aside class="side stack">
          <section class="card card-flat">
            <h2 class="side__title">上传后会发生什么</h2>
            <ol class="steps">
              <li><span class="num">01</span> 解析正文，记录页码与章节锚点</li>
              <li><span class="num">02</span> 切分片段并生成向量，写入检索索引</li>
              <li><span class="num">03</span> 构建成功后进入「待审核」</li>
              <li><span class="num">04</span> 审核发布后才可被 AI 引用</li>
            </ol>
          </section>
          <section class="card card-flat">
            <h2 class="side__title">不会做的事</h2>
            <ul class="facts">
              <li>不覆盖旧版本正文，历史引用仍可追溯到当时那一版</li>
              <li>不自动发布，构建成功不等于上线</li>
              <li>不解析扫描件；无文本层的 PDF 会标记为需要 OCR 并失败</li>
            </ul>
          </section>
        </aside>
      </div>
    </div>
  </div>
</template>

<style scoped>
.layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 320px;
  gap: 20px;
  align-items: start;
}

.notice {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  padding: 14px 18px;
  font-size: 13px;
  color: var(--ink-2);
  margin-bottom: 16px;
}

.dropzone {
  border: 1.5px dashed var(--line-2);
  border-radius: var(--r-lg);
  padding: 36px 24px;
  text-align: center;
  background: var(--well);
  cursor: pointer;
  transition:
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
  color: var(--ink-3);
}

.dropzone.is-dragging {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--ink);
}

@media (hover: hover) and (pointer: fine) {

.dropzone:hover {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--ink);
}
}

.dropzone.has-file {
  border-style: solid;
  border-color: var(--accent-line);
  background: var(--accent-soft);
  color: var(--accent-deep);
}

.dropzone svg {
  color: var(--accent);
}

.dropzone__title {
  margin-top: 10px;
  font-size: 15px;
  font-weight: 600;
  color: var(--ink);
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.chip {
  border: 1px solid var(--well-line);
  background: var(--well);
  border-radius: var(--r-pill);
  padding: 6px 13px;
  font-size: 12.5px;
  color: var(--ink-2);
  transition: border-color var(--dur-fast) var(--ease-standard);
}

@media (hover: hover) and (pointer: fine) {

.chip:hover {
  border-color: var(--ink-3);
  color: var(--ink);
}
}

.chip.is-on {
  background: var(--btn);
  border-color: var(--btn);
  color: var(--btn-ink);
  font-weight: 600;
}

.actions {
  border-top: 1px solid var(--line);
  padding-top: 18px;
}

.side {
  position: sticky;
  top: calc(var(--nav-height) + var(--desktop-titlebar-h, 0px) + 12px);
}

.side__title {
  font-size: 14px;
  font-weight: 650;
  margin-bottom: 12px;
}

.steps {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 10px;
  font-size: 13px;
  color: var(--ink-2);
}

.steps li {
  display: flex;
  gap: 10px;
  align-items: baseline;
}

.steps .num {
  color: var(--accent-deep);
  font-size: 12px;
  font-weight: 600;
}

.facts {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-size: 13px;
  color: var(--ink-3);
}

.facts li::before {
  content: "— ";
  color: var(--ink-4);
}

.error-banner {
  background: var(--color-danger-bg);
  color: var(--color-danger);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--bad) 30%, transparent);
  border-radius: var(--r-md);
  padding: 12px 16px;
  font-size: 13px;
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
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
