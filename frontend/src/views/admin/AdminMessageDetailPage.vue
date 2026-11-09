<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRoute } from "vue-router";
import PageHeader from "../../components/PageHeader.vue";
import StatusTag from "../../components/StatusTag.vue";
import EmptyState from "../../components/EmptyState.vue";
import { api, ApiError, formatDateTime } from "../../api/client";
import { renderBlocks } from "../../utils/render";
import type { AdminMessage } from "../../api/types";

const route = useRoute();
const id = Number(route.params.id);

const conversation = ref<{ id: number; title: string; created_at: string } | null>(null);
const messages = ref<AdminMessage[]>([]);
const loading = ref(true);
const error = ref("");
const showRetrieval = ref<number | null>(null);

const stats = computed(() => {
  const answered = messages.value.filter((m) => m.answer_status === "answered").length;
  const refused = messages.value.filter((m) => m.answer_status === "refused").length;
  const clarify = messages.value.filter((m) => m.answer_status === "clarify").length;
  const failures = messages.value.filter((m) => m.answer_status === "error").length;
  return { answered, refused, clarify, failures };
});

const selectedCount = (message: AdminMessage) => message.retrieval.filter((r) => r.selected).length;

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const data = await api<{ conversation: { id: number; title: string; created_at: string }; messages: AdminMessage[] }>(
      `/admin/messages/${id}`,
    );
    conversation.value = data.conversation;
    messages.value = data.messages;
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    loading.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="page">
    <div class="container">
      <div v-if="loading" class="skeleton" style="height: 240px" />

      <template v-else-if="conversation">
        <PageHeader eyebrow="Campus Q&A" :title="conversation.title || '（未命名会话）'">
          <template #actions>
            <RouterLink class="btn btn-quiet btn-sm" to="/admin/messages">返回列表</RouterLink>
          </template>
        </PageHeader>

        <div class="stat-band card">
          <div class="stat">
            <span class="caption">消息数</span>
            <p class="num stat__value">{{ messages.length }}</p>
          </div>
          <div class="stat">
            <span class="caption">已回答</span>
            <p class="num stat__value">{{ stats.answered }}</p>
          </div>
          <div class="stat">
            <span class="caption">需要补充</span>
            <p class="num stat__value">{{ stats.clarify }}</p>
          </div>
          <div class="stat">
            <span class="caption">未找到依据</span>
            <p class="num stat__value">{{ stats.refused }}</p>
          </div>
          <div class="stat">
            <span class="caption">创建时间</span>
            <p class="num stat__value">{{ formatDateTime(conversation.created_at) }}</p>
          </div>
        </div>

        <section class="thread">
          <article v-for="message in messages" :key="message.id" class="turn" :class="message.role">
            <header class="turn__head">
              <span class="turn__role">{{ message.role === "user" ? "学生提问" : "AI 回答" }}</span>
              <StatusTag v-if="message.role === 'assistant' && message.answer_status" :status="message.answer_status" />
              <span class="caption num">{{ formatDateTime(message.created_at) }}</span>
            </header>

            <div class="turn__body">
              <template v-for="(block, i) in renderBlocks(message.content)" :key="i">
                <p v-if="block.kind === 'paragraph'" class="para">
                  <template v-for="(part, j) in block.parts" :key="j">
                    <span v-if="part.type === 'text'">{{ part.text }}</span>
                    <sup v-else class="cite-mark num">{{ part.no }}</sup>
                  </template>
                </p>
                <p v-else-if="block.kind === 'heading'" class="para para-strong">
                  <template v-for="(part, j) in block.parts" :key="j">
                    <span v-if="part.type === 'text'">{{ part.text }}</span>
                    <sup v-else class="cite-mark num">{{ part.no }}</sup>
                  </template>
                </p>
                <ul v-else class="para-list">
                  <li v-for="(item, k) in block.items" :key="k">
                    <template v-for="(part, j) in item" :key="j">
                      <span v-if="part.type === 'text'">{{ part.text }}</span>
                      <sup v-else class="cite-mark num">{{ part.no }}</sup>
                    </template>
                  </li>
                </ul>
              </template>
            </div>

            <div v-if="message.citations.length" class="cites">
              <p class="caption">引用来源</p>
              <div class="cite-list">
                <div v-for="cite in message.citations" :key="cite.citation_id" class="cite-item">
                  <span class="cite-no num">{{ cite.citation_no }}</span>
                  <div>
                    <p class="cite-title">{{ cite.title }}<span class="num caption"> · v{{ cite.version_no }}</span></p>
                    <p class="caption">{{ cite.publisher }} · {{ cite.locator_text }}</p>
                  </div>
                </div>
              </div>
            </div>

            <div v-if="message.retrieval.length" class="retrieval">
              <button class="text-link" type="button" @click="showRetrieval = showRetrieval === message.id ? null : message.id">
                检索明细（{{ selectedCount(message) }} / {{ message.retrieval.length }} 命中）
                {{ showRetrieval === message.id ? "收起" : "展开" }}
              </button>
              <div v-if="showRetrieval === message.id" class="table-wrap" style="margin-top: 10px">
                <table class="data">
                  <thead>
                    <tr>
                      <th>排名</th>
                      <th>片段 ID</th>
                      <th>距离</th>
                      <th>是否入选</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="row in message.retrieval" :key="row.chunk_id">
                      <td class="num">{{ row.rank }}</td>
                      <td class="num">{{ row.chunk_id }}</td>
                      <td class="num">{{ row.raw_distance.toFixed(4) }}</td>
                      <td>
                        <span class="tag" :class="row.selected ? 'tag-success' : ''">{{ row.selected ? "入选" : "未入选" }}</span>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>

            <p v-if="message.feedback" class="feedback">
              学生反馈：{{ message.feedback.rating === "up" ? "有帮助" : "需改进" }}
              <span v-if="message.feedback.issue_type" class="caption"> · {{ message.feedback.issue_type }}</span>
            </p>
          </article>
        </section>

        <p class="caption boundary">
          数据边界：此处只呈现校园问答的公开内容与引用，不包含学生的学习计划、专注记录与个人上传资料正文。
        </p>
      </template>

      <EmptyState v-else :title="error || '会话不存在'" description="仅校园知识范围的问答可以在此查看。">
        <RouterLink class="btn btn-secondary btn-sm" to="/admin/messages">返回列表</RouterLink>
      </EmptyState>
    </div>
  </div>
</template>

<style scoped>
.stat-band {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 16px;
  padding: 18px 24px;
  margin-bottom: 28px;
}

.stat span {
  display: block;
  margin-bottom: 4px;
}

.stat__value {
  font-size: 18px;
  font-weight: 600;
}

.thread {
  display: flex;
  flex-direction: column;
  gap: 18px;
  max-width: 860px;
}

.turn {
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-lg);
  padding: 18px 20px;
  background: var(--color-canvas);
}

.turn.user {
  background: var(--color-parchment);
  border-color: transparent;
}

.turn__head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}

.turn__role {
  font-size: 13px;
  font-weight: 600;
}

.turn__body {
  font-size: 14px;
  line-height: 1.7;
  color: var(--color-muted-80);
}

.para {
  margin-bottom: 8px;
}

.para:last-child {
  margin-bottom: 0;
}

.para-strong {
  font-weight: 600;
  color: var(--color-ink);
}

.para-list {
  margin: 0 0 8px 18px;
  list-style: disc;
}

.para-list li {
  margin-bottom: 4px;
}

.cite-mark {
  color: var(--color-primary);
  font-size: 10px;
  margin-left: 1px;
  vertical-align: super;
}

.cites {
  margin-top: 14px;
  border-top: 1px solid var(--color-divider);
  padding-top: 12px;
}

.cite-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 8px;
}

.cite-item {
  display: flex;
  gap: 10px;
  align-items: flex-start;
}

.cite-no {
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--color-info-bg);
  color: var(--color-info);
  font-size: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  margin-top: 2px;
}

.cite-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-ink);
}

.retrieval {
  margin-top: 12px;
}

.feedback {
  margin-top: 12px;
  font-size: 12px;
  color: var(--color-muted);
}

.boundary {
  margin-top: 28px;
  max-width: 860px;
  border-top: 1px solid var(--color-divider);
  padding-top: 14px;
}

@media (max-width: 1023px) {
  .stat-band {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
