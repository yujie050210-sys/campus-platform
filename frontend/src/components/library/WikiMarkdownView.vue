<script setup lang="ts">
import { computed } from "vue";
import { parseWikiMarkdown, type WikiBlockNode } from "../../utils/wikiMarkdown";

const props = withDefaults(
  defineProps<{
    content: string;
    pageRefDisabled?: boolean;
  }>(),
  {
    pageRefDisabled: false,
  },
);

const emit = defineEmits<{
  (e: "open-backlink", slug: string): void;
  (e: "open-page-ref", page: number): void;
}>();

const blocks = computed<WikiBlockNode[]>(() => parseWikiMarkdown(props.content || ""));
</script>

<template>
  <article class="wiki-md" data-testid="wiki-markdown-view">
    <p v-if="blocks.length === 0" class="wiki-md__empty">暂无内容，点击编辑开始记录个人知识笔记。</p>
    <template v-for="(block, bIdx) in blocks" :key="bIdx">
      <h1 v-if="block.type === 'heading' && block.level === 1" class="wiki-md__h1">
        <template v-for="(node, nIdx) in block.inlines" :key="nIdx">
          <strong v-if="node.type === 'strong'">{{ node.text }}</strong>
          <em v-else-if="node.type === 'em'">{{ node.text }}</em>
          <code v-else-if="node.type === 'code'" class="wiki-md__code-inline">{{ node.text }}</code>
          <button
            v-else-if="node.type === 'backlink'"
            type="button"
            class="wiki-md__backlink"
            data-testid="wiki-backlink"
            @click="emit('open-backlink', node.slug)"
          >
            {{ node.label }}
          </button>
          <button
            v-else-if="node.type === 'page_ref'"
            type="button"
            class="wiki-md__pageref"
            data-testid="wiki-page-ref"
            :disabled="pageRefDisabled"
            :title="pageRefDisabled ? '该页关联多篇源文档，请先选择目标源文档后再跳转' : undefined"
            @click="!pageRefDisabled && emit('open-page-ref', node.page)"
          >
            [{{ node.label }}]
          </button>
          <template v-else>{{ node.text }}</template>
        </template>
      </h1>

      <h2 v-else-if="block.type === 'heading' && block.level === 2" class="wiki-md__h2">
        <template v-for="(node, nIdx) in block.inlines" :key="nIdx">
          <strong v-if="node.type === 'strong'">{{ node.text }}</strong>
          <em v-else-if="node.type === 'em'">{{ node.text }}</em>
          <code v-else-if="node.type === 'code'" class="wiki-md__code-inline">{{ node.text }}</code>
          <button
            v-else-if="node.type === 'backlink'"
            type="button"
            class="wiki-md__backlink"
            data-testid="wiki-backlink"
            @click="emit('open-backlink', node.slug)"
          >
            {{ node.label }}
          </button>
          <button
            v-else-if="node.type === 'page_ref'"
            type="button"
            class="wiki-md__pageref"
            data-testid="wiki-page-ref"
            :disabled="pageRefDisabled"
            :title="pageRefDisabled ? '该页关联多篇源文档，请先选择目标源文档后再跳转' : undefined"
            @click="!pageRefDisabled && emit('open-page-ref', node.page)"
          >
            [{{ node.label }}]
          </button>
          <template v-else>{{ node.text }}</template>
        </template>
      </h2>

      <h3 v-else-if="block.type === 'heading' && block.level === 3" class="wiki-md__h3">
        <template v-for="(node, nIdx) in block.inlines" :key="nIdx">
          <strong v-if="node.type === 'strong'">{{ node.text }}</strong>
          <em v-else-if="node.type === 'em'">{{ node.text }}</em>
          <code v-else-if="node.type === 'code'" class="wiki-md__code-inline">{{ node.text }}</code>
          <button
            v-else-if="node.type === 'backlink'"
            type="button"
            class="wiki-md__backlink"
            data-testid="wiki-backlink"
            @click="emit('open-backlink', node.slug)"
          >
            {{ node.label }}
          </button>
          <button
            v-else-if="node.type === 'page_ref'"
            type="button"
            class="wiki-md__pageref"
            data-testid="wiki-page-ref"
            :disabled="pageRefDisabled"
            :title="pageRefDisabled ? '该页关联多篇源文档，请先选择目标源文档后再跳转' : undefined"
            @click="!pageRefDisabled && emit('open-page-ref', node.page)"
          >
            [{{ node.label }}]
          </button>
          <template v-else>{{ node.text }}</template>
        </template>
      </h3>

      <p v-else-if="block.type === 'paragraph'" class="wiki-md__p">
        <template v-for="(node, nIdx) in block.inlines" :key="nIdx">
          <strong v-if="node.type === 'strong'">{{ node.text }}</strong>
          <em v-else-if="node.type === 'em'">{{ node.text }}</em>
          <code v-else-if="node.type === 'code'" class="wiki-md__code-inline">{{ node.text }}</code>
          <button
            v-else-if="node.type === 'backlink'"
            type="button"
            class="wiki-md__backlink"
            data-testid="wiki-backlink"
            @click="emit('open-backlink', node.slug)"
          >
            {{ node.label }}
          </button>
          <button
            v-else-if="node.type === 'page_ref'"
            type="button"
            class="wiki-md__pageref"
            data-testid="wiki-page-ref"
            :disabled="pageRefDisabled"
            :title="pageRefDisabled ? '该页关联多篇源文档，请先选择目标源文档后再跳转' : undefined"
            @click="!pageRefDisabled && emit('open-page-ref', node.page)"
          >
            [{{ node.label }}]
          </button>
          <template v-else>{{ node.text }}</template>
        </template>
      </p>

      <ul v-else-if="block.type === 'ul'" class="wiki-md__list">
        <li v-for="(item, iIdx) in block.items" :key="iIdx">
          <template v-for="(node, nIdx) in item" :key="nIdx">
            <strong v-if="node.type === 'strong'">{{ node.text }}</strong>
            <em v-else-if="node.type === 'em'">{{ node.text }}</em>
            <code v-else-if="node.type === 'code'" class="wiki-md__code-inline">{{ node.text }}</code>
            <button
              v-else-if="node.type === 'backlink'"
              type="button"
              class="wiki-md__backlink"
              data-testid="wiki-backlink"
              @click="emit('open-backlink', node.slug)"
            >
              {{ node.label }}
            </button>
            <button
              v-else-if="node.type === 'page_ref'"
              type="button"
              class="wiki-md__pageref"
              data-testid="wiki-page-ref"
              :disabled="pageRefDisabled"
              :title="pageRefDisabled ? '该页关联多篇源文档，请先选择目标源文档后再跳转' : undefined"
              @click="!pageRefDisabled && emit('open-page-ref', node.page)"
            >
              [{{ node.label }}]
            </button>
            <template v-else>{{ node.text }}</template>
          </template>
        </li>
      </ul>

      <ol v-else-if="block.type === 'ol'" class="wiki-md__list wiki-md__list--ordered">
        <li v-for="(item, iIdx) in block.items" :key="iIdx">
          <template v-for="(node, nIdx) in item" :key="nIdx">
            <strong v-if="node.type === 'strong'">{{ node.text }}</strong>
            <em v-else-if="node.type === 'em'">{{ node.text }}</em>
            <code v-else-if="node.type === 'code'" class="wiki-md__code-inline">{{ node.text }}</code>
            <button
              v-else-if="node.type === 'backlink'"
              type="button"
              class="wiki-md__backlink"
              data-testid="wiki-backlink"
              @click="emit('open-backlink', node.slug)"
            >
              {{ node.label }}
            </button>
            <button
              v-else-if="node.type === 'page_ref'"
              type="button"
              class="wiki-md__pageref"
              data-testid="wiki-page-ref"
              :disabled="pageRefDisabled"
              :title="pageRefDisabled ? '该页关联多篇源文档，请先选择目标源文档后再跳转' : undefined"
              @click="!pageRefDisabled && emit('open-page-ref', node.page)"
            >
              [{{ node.label }}]
            </button>
            <template v-else>{{ node.text }}</template>
          </template>
        </li>
      </ol>

      <blockquote v-else-if="block.type === 'blockquote'" class="wiki-md__quote">
        <template v-for="(node, nIdx) in block.inlines" :key="nIdx">
          <strong v-if="node.type === 'strong'">{{ node.text }}</strong>
          <em v-else-if="node.type === 'em'">{{ node.text }}</em>
          <code v-else-if="node.type === 'code'" class="wiki-md__code-inline">{{ node.text }}</code>
          <button
            v-else-if="node.type === 'backlink'"
            type="button"
            class="wiki-md__backlink"
            data-testid="wiki-backlink"
            @click="emit('open-backlink', node.slug)"
          >
            {{ node.label }}
          </button>
          <button
            v-else-if="node.type === 'page_ref'"
            type="button"
            class="wiki-md__pageref"
            data-testid="wiki-page-ref"
            :disabled="pageRefDisabled"
            :title="pageRefDisabled ? '该页关联多篇源文档，请先选择目标源文档后再跳转' : undefined"
            @click="!pageRefDisabled && emit('open-page-ref', node.page)"
          >
            [{{ node.label }}]
          </button>
          <template v-else>{{ node.text }}</template>
        </template>
      </blockquote>

      <pre v-else-if="block.type === 'code'" class="wiki-md__pre"><code>{{ block.code }}</code></pre>

      <div v-else-if="block.type === 'table'" class="wiki-md__table-wrap">
        <table class="wiki-md__table">
          <thead>
            <tr>
              <th v-for="(cell, cIdx) in block.headers" :key="cIdx">
                <template v-for="(node, nIdx) in cell" :key="nIdx">
                  <strong v-if="node.type === 'strong'">{{ node.text }}</strong>
                  <code v-else-if="node.type === 'code'" class="wiki-md__code-inline">{{ node.text }}</code>
                  <template v-else-if="node.type === 'backlink'">{{ node.label }}</template>
                  <template v-else-if="node.type === 'page_ref'">[{{ node.label }}]</template>
                  <template v-else>{{ node.text }}</template>
                </template>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(row, rIdx) in block.rows" :key="rIdx">
              <td v-for="(cell, cIdx) in row" :key="cIdx">
                <template v-for="(node, nIdx) in cell" :key="nIdx">
                  <strong v-if="node.type === 'strong'">{{ node.text }}</strong>
                  <em v-else-if="node.type === 'em'">{{ node.text }}</em>
                  <code v-else-if="node.type === 'code'" class="wiki-md__code-inline">{{ node.text }}</code>
                  <button
                    v-else-if="node.type === 'backlink'"
                    type="button"
                    class="wiki-md__backlink"
                    data-testid="wiki-backlink"
                    @click="emit('open-backlink', node.slug)"
                  >
                    {{ node.label }}
                  </button>
                  <button
                    v-else-if="node.type === 'page_ref'"
                    type="button"
                    class="wiki-md__pageref"
                    data-testid="wiki-page-ref"
                    :disabled="pageRefDisabled"
                    :title="pageRefDisabled ? '该页关联多篇源文档，请先选择目标源文档后再跳转' : undefined"
                    @click="!pageRefDisabled && emit('open-page-ref', node.page)"
                  >
                    [{{ node.label }}]
                  </button>
                  <template v-else>{{ node.text }}</template>
                </template>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </article>
</template>

<style scoped>
.wiki-md {
  display: flex;
  flex-direction: column;
  gap: 10px;
  color: var(--v3-ink, #0f172a);
  font-size: 13.5px;
  line-height: 1.8;
  word-break: break-word;
}

.wiki-md__empty {
  color: var(--v3-muted2, #64748b);
  font-size: 12.5px;
}

.wiki-md__h1 {
  font-size: 18px;
  font-weight: 700;
  margin: 6px 0 2px;
}

.wiki-md__h2 {
  font-size: 15px;
  font-weight: 650;
  margin: 6px 0 2px;
}

.wiki-md__h3 {
  font-size: 13.5px;
  font-weight: 650;
  margin: 4px 0 2px;
}

.wiki-md__p {
  margin: 0;
  color: var(--v3-soft, #334155);
}

.wiki-md__list {
  margin: 0;
  padding-left: 20px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  color: var(--v3-soft, #334155);
}

.wiki-md__quote {
  margin: 0;
  padding: 8px 12px;
  border-left: 3px solid var(--v3-accent, #2563eb);
  background: var(--v3-cite-bg, rgba(37, 99, 235, 0.06));
  border-radius: 6px;
  color: var(--v3-soft, #334155);
}

.wiki-md__code-inline {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(148, 163, 184, 0.18);
}

.wiki-md__pre {
  margin: 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: rgba(15, 23, 42, 0.06);
  overflow-x: auto;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
  line-height: 1.6;
}

.wiki-md__backlink,
.wiki-md__pageref {
  display: inline-flex;
  align-items: center;
  border: 0;
  border-radius: 99px;
  padding: 1px 7px;
  margin: 0 2px;
  font-size: 11.5px;
  cursor: pointer;
  background: var(--v3-cite-bg, rgba(37, 99, 235, 0.1));
  color: var(--v3-accent, #2563eb);
  font-family: inherit;
}

.wiki-md__pageref {
  background: rgba(16, 185, 129, 0.12);
  color: #047857;
}

.wiki-md__pageref:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.wiki-md__table-wrap {
  overflow-x: auto;
}

.wiki-md__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}

.wiki-md__table th,
.wiki-md__table td {
  border: 1px solid var(--color-hairline, #e2e8f0);
  padding: 6px 8px;
  text-align: left;
}

.wiki-md__table th {
  background: rgba(148, 163, 184, 0.12);
  font-weight: 600;
}
</style>
