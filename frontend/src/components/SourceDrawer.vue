<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { routerKey } from "vue-router";
import { X } from "lucide-vue-next";
import { api, ApiError } from "../api/client";
import type { SourceDetail, SourceRef } from "../api/types";

const BLOCK_REASON_LABELS: Record<NonNullable<SourceRef["block_reason"]>, string> = {
  source_withdrawn: "来源已下架",
  source_expired: "来源已过期",
  source_not_effective: "来源尚未生效",
  source_deleted: "来源已删除",
  source_unlinked: "来源未关联",
};

function blockReasonLabel(reason: SourceRef["block_reason"]): string {
  if (!reason) return "来源不可用";
  return Object.prototype.hasOwnProperty.call(BLOCK_REASON_LABELS, reason)
    ? BLOCK_REASON_LABELS[reason]
    : "来源不可用";
}

const props = defineProps<{ citationId: number | null }>();
const emit = defineEmits<{ (e: "close"): void }>();
const router = inject(routerKey, null);

const source = ref<SourceDetail | null>(null);
const loading = ref(false);
const error = ref("");
const closeBtn = ref<HTMLButtonElement | null>(null);
/** 请求序号：换源后晚到的旧响应必须丢弃（Golf §49） */
let loadSeq = 0;

const readerTarget = computed(() => {
  const s = source.value;
  if (!s || !s.accessible || s.document_id == null || !Number.isFinite(s.document_id)) {
    return null;
  }
  const query: Record<string, string> = { view: "pdf" };
  if (s.version_id != null && Number.isFinite(s.version_id) && s.version_id > 0) {
    query.version = String(s.version_id);
  }
  const loc = (s.locator || {}) as Record<string, unknown>;
  if (typeof loc.page === "number" && Number.isInteger(loc.page) && loc.page >= 1) {
    query.page = String(loc.page);
  }
  if (
    Array.isArray(loc.bbox) &&
    loc.bbox.length === 4 &&
    loc.bbox.every((v) => typeof v === "number" && Number.isFinite(v))
  ) {
    query.bbox = (loc.bbox as number[]).join(",");
  }
  return {
    path: `/library/${s.document_id}`,
    query,
  };
});

async function openInReader() {
  if (!readerTarget.value) return;
  if (router) {
    await router.push(readerTarget.value);
  }
  emit("close");
}

async function load(id: number) {
  const seq = ++loadSeq;
  loading.value = true;
  error.value = "";
  // 换源先清旧编号与旧原文，加载期间显示占位
  source.value = null;
  try {
    const detail = await api<SourceDetail>(`/sources/${id}`);
    if (seq !== loadSeq) return; // 晚到响应：已被新引用替换，丢弃
    source.value = detail;
  } catch (err) {
    if (seq !== loadSeq) return;
    error.value = (err as ApiError).message || "来源加载失败";
    source.value = null;
  } finally {
    if (seq === loadSeq) loading.value = false;
  }
}

watch(
  () => props.citationId,
  (id, prev) => {
    if (id) {
      void load(id);
      if (!prev) {
        // 打开面板：焦点送到关闭键（换源复用面板，不重新抢焦点）
        void nextTick(() => closeBtn.value?.focus({ preventScroll: true }));
      }
    } else {
      loadSeq++;
      loading.value = false;
      error.value = "";
      source.value = null;
    }
  },
  { immediate: true },
);

function onKeydown(event: KeyboardEvent) {
  if (event.key === "Escape" && props.citationId) {
    event.preventDefault();
    emit("close");
  }
}

onMounted(() => window.addEventListener("keydown", onKeydown));
onBeforeUnmount(() => window.removeEventListener("keydown", onKeydown));
</script>

<template>
  <aside v-if="citationId" class="source-panel" aria-label="来源详情">
    <header class="source-head">
      <div>
        <p class="source-eyebrow">来源核验</p>
        <p class="source-no">引用 [{{ source?.citation_no ?? "…" }}]</p>
      </div>
      <button ref="closeBtn" class="icon-btn" type="button" aria-label="关闭来源" @click="emit('close')">
        <X :size="16" />
      </button>
    </header>

    <div class="source-body">
      <div v-if="loading" class="stack-sm">
        <div class="skeleton" style="width: 70%" />
        <div class="skeleton" style="width: 45%" />
        <div class="skeleton" style="height: 88px" />
      </div>

      <p v-else-if="error" class="error-text">{{ error }}</p>

      <template v-else-if="source">
        <div
          v-if="source.source_ref?.usable === false"
          class="alert"
          :class="
            source.source_ref.block_reason === 'source_deleted' ||
            source.source_ref.block_reason === 'source_unlinked'
              ? 'alert--muted'
              : 'alert--warning'
          "
          data-testid="source-alert"
        >
          <strong>{{ blockReasonLabel(source.source_ref.block_reason) }}</strong>
          <p v-if="source.source_ref.block_reason === 'source_withdrawn' && source.withdrawn_reason">
            {{ source.withdrawn_reason }}
          </p>
        </div>

        <div v-else-if="!source.accessible" class="alert alert--muted" data-testid="source-alert">
          <strong>来源已删除或不可访问</strong>
          <p>该资料已被移除，回答中的原文不再展示。你仍可以继续阅读其余会话内容。</p>
        </div>

        <div v-else-if="source.state === 'withdrawn'" class="alert alert--warning" data-testid="source-alert">
          <strong>来源已下架，本回答使用的是历史版本</strong>
          <p>{{ source.withdrawn_reason || "管理员已撤回该版本，新提问不会再使用。" }}</p>
        </div>

        <div v-if="source.is_demo" class="demo-note">演示资料，不代表学校真实政策</div>

        <h2 class="source-title">{{ source.title }}</h2>
        <dl class="meta">
          <div>
            <dt>版本</dt>
            <dd>v{{ source.version_no }}</dd>
          </div>
          <div>
            <dt>发布单位</dt>
            <dd>{{ source.publisher }}</dd>
          </div>
          <div>
            <dt>定位</dt>
            <dd>{{ source.locator_text }}</dd>
          </div>
          <div>
            <dt>适用范围</dt>
            <dd>
              {{ source.departments.length ? source.departments.join("、") : "不限院系" }} ·
              {{ source.grades.length ? source.grades.join("、") : "不限年级" }}
            </dd>
          </div>
        </dl>

        <section v-if="source.accessible" class="quote-block">
          <p class="quote-label">对应原文</p>
          <blockquote class="quote">{{ source.quote }}</blockquote>
          <button
            v-if="readerTarget"
            type="button"
            class="btn btn-sm source-open-reader"
            data-testid="source-open-reader-btn"
            @click="openInReader"
          >
            在阅读器定位原件
          </button>
        </section>

        <p class="fine-print footnote">
          编号与颜色只表示引用与原文的对应关系，不代表答案已被自动判定为正确。
        </p>
      </template>
    </div>
  </aside>
</template>

<style scoped>
.source-panel {
  width: 360px;
  flex: 0 0 360px;
  /* 抽屉本体：实底卡面 + A 版抽屉阴影；磨砂由壳层统一加，这里不写 backdrop-filter。 */
  background: var(--card-solid);
  border-radius: var(--r-xl);
  border: 1px solid var(--card-edge);
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.source-head {
  height: 60px;
  flex: 0 0 60px;
  padding: 0 8px 0 20px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--line);
}

.source-eyebrow {
  font-size: 11px;
  letter-spacing: 0.08em;
  color: var(--ink-3);
}

.source-no {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
}

.source-body {
  padding: 20px;
  overflow-y: auto;
  min-height: 0;
}

.source-title {
  font-family: var(--font-display);
  font-size: 20px;
  font-weight: 650;
  line-height: 1.3;
  margin: 12px 0 16px;
  letter-spacing: -0.01em;
  color: var(--ink);
}

.meta {
  display: grid;
  gap: 10px;
  margin: 0 0 20px;
  padding-bottom: 18px;
  border-bottom: 1px solid var(--line);
}

.meta div {
  display: grid;
  grid-template-columns: 64px 1fr;
  gap: 10px;
  font-size: 13px;
}

.meta dt {
  color: var(--ink-3);
}

.meta dd {
  margin: 0;
  color: var(--ink);
}

.quote-block {
  background: var(--well);
  border-radius: var(--r-md);
  padding: 16px;
  border-left: 3px solid var(--accent);
  border: 1px solid var(--well-line);
}

.quote-label {
  font-size: 11.5px;
  letter-spacing: 0.06em;
  color: var(--ink-3);
  margin-bottom: 8px;
}

.quote {
  margin: 0;
  font-size: 14px;
  line-height: 1.75;
  color: var(--ink);
  white-space: pre-wrap;
}

.source-open-reader {
  margin-top: 12px;
}

.alert {
  border-radius: var(--r-md);
  padding: 12px 14px;
  font-size: 13px;
  margin-bottom: 16px;
}

.alert strong {
  display: block;
  margin-bottom: 4px;
}

.alert p {
  margin: 0;
  line-height: 1.6;
}

.alert--warning {
  background: color-mix(in srgb, var(--warn) 14%, transparent);
  color: var(--warn);
  border: 1px solid color-mix(in srgb, var(--warn) 30%, transparent);
}

.alert--muted {
  background: var(--well);
  color: var(--ink-2);
  border: 1px solid var(--well-line);
}

.demo-note {
  display: inline-block;
  font-size: 11.5px;
  color: var(--warn);
  background: color-mix(in srgb, var(--warn) 14%, transparent);
  padding: 3px 9px;
  border-radius: var(--r-pill);
  margin-bottom: 8px;
}

.footnote {
  margin-top: 20px;
  line-height: 1.6;
}

.error-text {
  color: var(--bad);
  font-size: 13px;
}

@media (max-width: 1279px) {
  .source-panel {
    position: fixed;
    top: 96px;
    right: 0;
    bottom: 0;
    z-index: 45;
    width: min(440px, 92vw);
    flex: none;
    border-radius: var(--r-xl) 0 0 var(--r-xl);
    border-left: 1px solid var(--line);
    box-shadow: var(--shadow);
  }
}

@media (max-width: 640px) {
  .source-panel {
    top: 96px;
    width: 100vw;
    border-radius: 0;
  }
}
</style>
