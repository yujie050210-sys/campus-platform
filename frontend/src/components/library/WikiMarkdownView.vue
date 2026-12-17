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
  color: var(--ink);
  font-size: 14px;
  line-height: 1.9;
  word-break: break-word;
}

.wiki-md__empty {
  color: var(--ink-3);
  font-size: 13px;
}

.wiki-md__h1 {
  font-size: 20px;
  font-weight: 700;
  line-height: 1.4;
  margin: 8px 0 2px;
}

.wiki-md__h2 {
  font-size: 17px;
  font-weight: 650;
  line-height: 1.45;
  margin: 8px 0 2px;
}

.wiki-md__h3 {
  font-size: 15px;
  font-weight: 650;
  line-height: 1.5;
  margin: 6px 0 2px;
}

.wiki-md__p {
  margin: 0;
  color: var(--ink-2);
}

.wiki-md__list {
  margin: 0;
  padding-left: 20px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  color: var(--ink-2);
}

.wiki-md__quote {
  margin: 0;
  padding: 10px 14px;
  border-radius: var(--r-sm);
  background: var(--well);
  border-left: 3px solid var(--accent);
  color: var(--ink-2);
}

.wiki-md__code-inline {
  font-family: var(--font-mono);
  font-size: 12.5px;
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--well);
  border: 1px solid var(--well-line);
}

.wiki-md__pre {
  margin: 0;
  padding: 12px 14px;
  border-radius: var(--r-sm);
  background: var(--well);
  border: 1px solid var(--well-line);
  overflow-x: auto;
  font-family: var(--font-mono);
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--ink-2);
}

.wiki-md__backlink,
.wiki-md__pageref {
  display: inline-flex;
  align-items: center;
  border-radius: var(--r-pill);
  padding: 1px 8px;
  margin: 0 2px;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.6;
  cursor: pointer;
  background: var(--accent-soft);
  color: var(--accent-deep);
  border: 1px solid var(--accent-line);
  font-family: inherit;
  transition:
    background-color var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
}

@media (hover: hover) and (pointer: fine) {

.wiki-md__backlink:hover, .wiki-md__pageref:hover:not(:disabled) {
  background: color-mix(in srgb, var(--accent) 22%, transparent);
}
}

.wiki-md__pageref {
  background: color-mix(in srgb, var(--good) 14%, transparent);
  color: var(--good);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--good) 30%, transparent);
}

@media (hover: hover) and (pointer: fine) {

.wiki-md__pageref:hover:not(:disabled) {
  background: color-mix(in srgb, var(--good) 24%, transparent);
}
}

.wiki-md__pageref:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.wiki-md__table-wrap {
  overflow-x: auto;
  border-radius: var(--r-sm);
  box-shadow: inset 0 0 0 1px var(--line);
}

.wiki-md__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.wiki-md__table th,
.wiki-md__table td {
  padding: 8px 10px;
  text-align: left;
  border-bottom: 1px solid var(--line);
}

.wiki-md__table th {
  background: var(--well);
  font-weight: 600;
  color: var(--ink-2);
}

.wiki-md__table tbody tr:last-child td {
  border-bottom: 0;
}
</style>
