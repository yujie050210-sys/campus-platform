<script setup lang="ts">
import { ref, watch } from "vue";
import { X } from "lucide-vue-next";
import { api, ApiError } from "../api/client";
import type { SourceDetail } from "../api/types";

const props = defineProps<{ citationId: number | null }>();
const emit = defineEmits<{ (e: "close"): void }>();

const source = ref<SourceDetail | null>(null);
const loading = ref(false);
const error = ref("");

async function load(id: number) {
  loading.value = true;
  error.value = "";
  try {
    source.value = await api<SourceDetail>(`/sources/${id}`);
  } catch (err) {
    error.value = (err as ApiError).message || "来源加载失败";
    source.value = null;
  } finally {
    loading.value = false;
  }
}

watch(
  () => props.citationId,
  (id) => {
    if (id) load(id);
    else source.value = null;
  },
  { immediate: true },
);
</script>

<template>
  <aside v-if="citationId" class="source-panel" aria-label="来源详情">
    <header class="source-head">
      <div>
        <p class="source-eyebrow">来源核验</p>
        <p class="source-no">引用 [{{ source?.citation_no ?? "…" }}]</p>
      </div>
      <button class="icon-btn" type="button" aria-label="关闭来源" @click="emit('close')">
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
        <div v-if="!source.accessible" class="alert alert--muted">
          <strong>来源已删除或不可访问</strong>
          <p>该资料已被移除，回答中的原文不再展示。你仍可以继续阅读其余会话内容。</p>
        </div>

        <div v-else-if="source.state === 'withdrawn'" class="alert alert--warning">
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
  border-left: 1px solid var(--color-hairline);
  background: var(--color-canvas);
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
  border-bottom: 1px solid var(--color-divider);
}

.source-eyebrow {
  font-size: 11px;
  letter-spacing: 0.08em;
  color: var(--color-muted);
}

.source-no {
  font-size: 13px;
  font-weight: 600;
}

.source-body {
  padding: 20px;
  overflow-y: auto;
  min-height: 0;
}

.source-title {
  font-family: var(--font-display);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.3;
  margin: 12px 0 16px;
  letter-spacing: -0.2px;
}

.meta {
  display: grid;
  gap: 10px;
  margin: 0 0 20px;
  padding-bottom: 18px;
  border-bottom: 1px solid var(--color-divider);
}

.meta div {
  display: grid;
  grid-template-columns: 64px 1fr;
  gap: 10px;
  font-size: 13px;
}

.meta dt {
  color: var(--color-muted);
}

.meta dd {
  margin: 0;
  color: var(--color-ink);
}

.quote-block {
  background: var(--color-parchment);
  border-radius: var(--radius-md);
  padding: 16px;
}

.quote-label {
  font-size: 11px;
  letter-spacing: 0.08em;
  color: var(--color-muted);
  margin-bottom: 8px;
}

.quote {
  margin: 0;
  font-size: 14px;
  line-height: 1.75;
  color: var(--color-ink);
  white-space: pre-wrap;
}

.alert {
  border-radius: var(--radius-md);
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
  background: var(--color-warning-bg);
  color: var(--color-warning);
}

.alert--muted {
  background: var(--color-parchment);
  color: var(--color-muted-80);
}

.demo-note {
  display: inline-block;
  font-size: 11px;
  color: var(--color-warning);
  background: var(--color-warning-bg);
  padding: 3px 8px;
  border-radius: 4px;
  margin-bottom: 8px;
}

.footnote {
  margin-top: 20px;
  line-height: 1.6;
}

.error-text {
  color: var(--color-danger);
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
    border-left: 1px solid var(--color-hairline);
    box-shadow: -12px 0 40px rgba(0, 0, 0, 0.12);
  }
}

@media (max-width: 640px) {
  .source-panel {
    top: 96px;
    width: 100vw;
  }
}
</style>
