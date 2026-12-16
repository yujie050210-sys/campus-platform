<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRoute } from "vue-router";
import { Upload } from "lucide-vue-next";
import PageHeader from "../../components/PageHeader.vue";
import StatusTag from "../../components/StatusTag.vue";
import EmptyState from "../../components/EmptyState.vue";
import { api, ApiError, formatDate } from "../../api/client";
import type { LibraryDocument } from "../../api/types";

const route = useRoute();
const id = Number(route.params.id);

const doc = ref<LibraryDocument | null>(null);
const loading = ref(true);
const error = ref("");

const published = computed(() => (doc.value?.versions || []).filter((v) => v.status === "published"));
const others = computed(() => (doc.value?.versions || []).filter((v) => v.status !== "published"));

async function load() {
  loading.value = true;
  error.value = "";
  try {
    doc.value = await api<LibraryDocument>(`/admin/documents/${id}`);
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    loading.value = false;
  }
}

function scopeLabel(departments: string[], grades: string[]): string {
  const parts: string[] = [];
  if (grades.length) parts.push(grades.join("、"));
  if (departments.length) parts.push(departments.join("、"));
  return parts.length ? parts.join(" · ") : "全校通用";
}

onMounted(load);
</script>

<template>
  <div class="page">
    <div class="container">
      <div v-if="loading" class="skeleton" style="height: 220px; margin-bottom: 20px" />

      <template v-else-if="doc">
        <PageHeader :eyebrow="doc.category" :title="doc.title">
          <template #actions>
            <RouterLink class="btn btn-quiet btn-sm" to="/admin/documents">返回列表</RouterLink>
            <RouterLink class="btn btn-primary btn-sm" :to="`/admin/documents/${doc.id}/versions/new`">
              <Upload :size="14" /> 上传新版本
            </RouterLink>
          </template>
        </PageHeader>

        <div class="meta-band card">
          <div class="meta-item">
            <span class="caption">版本总数</span>
            <p class="num meta-value">{{ doc.version_count }}</p>
          </div>
          <div class="meta-item">
            <span class="caption">已发布</span>
            <p class="num meta-value">{{ doc.published_count }}</p>
          </div>
          <div class="meta-item">
            <span class="caption">创建时间</span>
            <p class="num meta-value">{{ formatDate(doc.created_at) }}</p>
          </div>
          <div class="meta-item">
            <span class="caption">演示数据</span>
            <p class="meta-value">{{ doc.is_demo ? "是" : "否" }}</p>
          </div>
        </div>

        <section class="section">
          <div class="section-head">
            <h2>当前可用版本</h2>
            <p class="caption">同一逻辑文档可以有多个已发布版本并存，按院系与年级分别命中。</p>
          </div>
          <div v-if="published.length" class="scope-grid">
            <article v-for="item in doc.available_scopes" :key="item.version_no" class="scope-card card">
              <p class="scope-card__ver num">v{{ item.version_no }}</p>
              <p class="scope-card__range">{{ scopeLabel(item.departments, item.grades) }}</p>
              <p class="caption">命中该范围的学生检索时使用此版本</p>
            </article>
          </div>
          <EmptyState v-else title="还没有已发布版本" description="审核通过并发布后，学生才能检索到这份资料。" compact />
        </section>

        <section class="section">
          <div class="section-head">
            <h2>全部版本</h2>
            <p class="caption">版本号只增不改；下架的版本仍保留在这里，便于追溯历史引用。</p>
          </div>

          <div class="table-wrap">
            <table class="data">
              <thead>
                <tr>
                  <th>版本</th>
                  <th>状态</th>
                  <th>发布单位</th>
                  <th>适用范围</th>
                  <th>生效 / 失效</th>
                  <th>片段</th>
                  <th>更新时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="version in doc.versions" :key="version.id">
                  <td>
                    <span class="num strong">v{{ version.version_no }}</span>
                    <p class="caption">{{ version.file_name }}</p>
                  </td>
                  <td><StatusTag :status="version.status" /></td>
                  <td>{{ version.publisher }}</td>
                  <td>
                    <span v-if="!version.departments.length && !version.grades.length" class="caption">全校通用</span>
                    <template v-else>
                      <span v-for="g in version.grades" :key="g" class="tag">{{ g }}</span>
                      <span v-for="d in version.departments" :key="d" class="tag">{{ d }}</span>
                    </template>
                  </td>
                  <td class="num">
                    {{ version.effective_at || "—" }}<br />
                    <span class="caption">{{ version.expires_at || "长期有效" }}</span>
                  </td>
                  <td class="num">{{ version.chunk_count }}</td>
                  <td class="num">{{ formatDate(version.updated_at || version.created_at) }}</td>
                  <td>
                    <RouterLink class="text-link" :to="`/admin/versions/${version.id}`">
                      {{ version.status === "ready" ? "审核" : "查看" }}
                    </RouterLink>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <p v-if="!doc.versions.length" class="caption" style="margin-top: 12px">该文档暂无任何版本记录。</p>
          <p v-if="others.length" class="caption" style="margin-top: 12px">
            另有 {{ others.length }} 个非发布状态版本（草稿 / 处理中 / 待审核 / 失败 / 已下架），均不参与 AI 回答。
          </p>
        </section>
      </template>

      <EmptyState v-else :title="error || '文档不存在'" description="可能已被删除，或链接中的编号不正确。">
        <RouterLink class="btn btn-secondary btn-sm" to="/admin/documents">返回列表</RouterLink>
      </EmptyState>
    </div>
  </div>
</template>

<style scoped>
.meta-band {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  padding: 16px;
}

.meta-item {
  padding: 12px 14px;
  border-radius: var(--r-md);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
}

.meta-item span {
  display: block;
  margin-bottom: 4px;
}

.meta-value {
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 20px;
  font-weight: 600;
  color: var(--ink);
}

.section {
  margin-top: 28px;
}

.section-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
  flex-wrap: wrap;
}

.section-head h2 {
  font-family: var(--font-display);
  font-size: 18px;
  font-weight: 650;
}

.scope-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 16px;
}

.scope-card {
  padding: 18px;
}

.scope-card__ver {
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 13px;
  color: var(--accent-deep);
  font-weight: 600;
}

.scope-card__range {
  margin: 6px 0 4px;
  font-size: 15px;
  font-weight: 600;
}

.strong {
  font-weight: 600;
}

td .tag {
  margin-right: 4px;
}

@media (max-width: 734px) {
  .meta-band {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
