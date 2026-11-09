<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { ShieldAlert, UserX } from "lucide-vue-next";
import PageHeader from "../../components/PageHeader.vue";
import EmptyState from "../../components/EmptyState.vue";
import { api, ApiError, formatDateTime } from "../../api/client";
import type { AdminUserRow, ChatReportRow, ChatRestrictionRow } from "../../api/types";

const route = useRoute();
const mode = computed(() => (route.meta.mode === "restrictions" ? "restrictions" : "reports"));

const reports = ref<ChatReportRow[]>([]);
const restrictions = ref<ChatRestrictionRow[]>([]);
const users = ref<AdminUserRow[]>([]);
const loading = ref(true);
const error = ref("");
const flash = ref("");
const busy = ref<number | null>(null);

const resolving = ref<number | null>(null);
const resolution = ref("");

const form = ref({ user_id: "", reason: "", minutes: 60 });
const creating = ref(false);

const durations = [
  { value: 60, label: "1 小时" },
  { value: 1440, label: "1 天" },
  { value: 10080, label: "7 天" },
];

async function loadReports() {
  loading.value = true;
  error.value = "";
  try {
    const data = await api<{ items: ChatReportRow[] }>("/admin/chat-reports");
    reports.value = data.items;
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    loading.value = false;
  }
}

async function loadRestrictions() {
  loading.value = true;
  error.value = "";
  try {
    const [list, people] = await Promise.all([
      api<{ items: ChatRestrictionRow[] }>("/admin/chat-restrictions"),
      api<{ items: AdminUserRow[] }>("/admin/users"),
    ]);
    restrictions.value = list.items;
    users.value = people.items;
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    loading.value = false;
  }
}

function load() {
  flash.value = "";
  if (mode.value === "reports") loadReports();
  else loadRestrictions();
}

async function resolveReport(item: ChatReportRow, action: "resolve" | "hide") {
  busy.value = item.id;
  error.value = "";
  flash.value = "";
  try {
    await api(`/admin/chat-reports/${item.id}`, {
      method: "PATCH",
      body: { action, resolution: resolution.value || (action === "hide" ? "内容违规，已隐藏" : "已核实处理") },
    });
    flash.value = action === "hide" ? "已隐藏该消息并关闭举报。" : "举报已关闭。";
    resolving.value = null;
    resolution.value = "";
    await loadReports();
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    busy.value = null;
  }
}

async function restrict() {
  if (!form.value.user_id) {
    error.value = "请选择要限制的学生";
    return;
  }
  creating.value = true;
  error.value = "";
  flash.value = "";
  try {
    await api("/admin/chat-restrictions", {
      method: "POST",
      body: { user_id: Number(form.value.user_id), reason: form.value.reason, minutes: form.value.minutes },
    });
    flash.value = "已设置发言限制，该学生在到期前无法发送消息。";
    form.value = { user_id: "", reason: "", minutes: 60 };
    await loadRestrictions();
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    creating.value = false;
  }
}

async function revoke(item: ChatRestrictionRow) {
  busy.value = item.id;
  error.value = "";
  flash.value = "";
  try {
    await api(`/admin/chat-restrictions/${item.id}/revoke`, { method: "POST" });
    flash.value = `已解除 ${item.user_name} 的发言限制。`;
    await loadRestrictions();
  } catch (err) {
    error.value = (err as ApiError).message;
  } finally {
    busy.value = null;
  }
}

function active(item: ChatRestrictionRow): boolean {
  if (item.revoked_at) return false;
  if (!item.until) return false;
  return new Date(item.until).getTime() > Date.now();
}

watch(mode, load);
onMounted(load);
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        v-if="mode === 'reports'"
        eyebrow="Chat governance"
        title="聊天举报"
        subtitle="学生举报的学习交流内容。隐藏后消息保留占位提示，正文不再返回；处理记录留痕便于追溯。"
      >
        <template #actions>
          <RouterLink class="btn btn-quiet btn-sm" to="/admin/chat-restrictions">发言限制</RouterLink>
          <button class="btn btn-quiet btn-sm" type="button" @click="load">刷新</button>
        </template>
      </PageHeader>
      <PageHeader v-else eyebrow="Chat governance" title="发言限制" subtitle="对违规账号临时限制发言。到期自动解除，也可以提前手动解除。">
        <template #actions>
          <RouterLink class="btn btn-quiet btn-sm" to="/admin/chat-reports">聊天举报</RouterLink>
          <button class="btn btn-quiet btn-sm" type="button" @click="load">刷新</button>
        </template>
      </PageHeader>

      <p v-if="flash" class="banner banner-ok">{{ flash }}</p>
      <p v-if="error" class="banner banner-error">{{ error }}</p>

      <div v-if="loading" class="skeleton" style="height: 200px" />

      <!-- 举报 -->
      <template v-else-if="mode === 'reports'">
        <EmptyState v-if="!reports.length" title="还没有收到举报" description="学生在学习交流中举报消息后会出现在这里。" />

        <div v-else class="list">
          <article v-for="item in reports" :key="item.id" class="card item">
            <header class="item__head">
              <div class="row" style="gap: 8px">
                <ShieldAlert :size="15" style="color: var(--color-warning)" />
                <span class="item__reason">{{ item.reason || "未填写举报理由" }}</span>
              </div>
              <span class="tag" :class="item.status === 'resolved' ? 'tag-success' : 'tag-warning'">
                {{ item.status === "resolved" ? "已处理" : "待处理" }}
              </span>
            </header>

            <p class="preview" :class="{ hidden: item.message_hidden }">
              {{ item.message_hidden ? "该消息已被隐藏，正文不再返回。" : item.message_preview || "（消息已删除）" }}
            </p>

            <div class="item__meta">
              <span class="caption">举报人：{{ item.reporter }}</span>
              <span class="caption num">{{ formatDateTime(item.created_at) }}</span>
              <span class="caption num">消息 #{{ item.message_id }}</span>
            </div>

            <p v-if="item.status === 'resolved'" class="resolved-note">
              处理说明：{{ item.resolution || "（未填写）" }}
            </p>

            <div v-if="resolving === item.id" class="resolve-form">
              <textarea v-model="resolution" class="textarea" rows="2" placeholder="写明核实结论与处理动作" />
              <div class="row">
                <button class="btn btn-danger btn-sm" type="button" :disabled="busy === item.id" @click="resolveReport(item, 'hide')">
                  隐藏消息并关闭
                </button>
                <button class="btn btn-secondary btn-sm" type="button" :disabled="busy === item.id" @click="resolveReport(item, 'resolve')">
                  无需隐藏，仅关闭
                </button>
                <button class="btn btn-quiet btn-sm" type="button" @click="resolving = null">取消</button>
              </div>
            </div>
            <div v-else-if="item.status !== 'resolved'" class="item__actions">
              <button class="btn btn-secondary btn-sm" type="button" @click="resolving = item.id">处理</button>
            </div>
          </article>
        </div>
      </template>

      <!-- 限制 -->
      <template v-else>
        <div class="layout">
          <div class="main">
            <EmptyState v-if="!restrictions.length" title="还没有发言限制记录" description="在右侧选择学生并设置时长即可创建。" />

            <div v-else class="table-wrap">
              <table class="data">
                <thead>
                  <tr>
                    <th>学生</th>
                    <th>原因</th>
                    <th>状态</th>
                    <th>到期时间</th>
                    <th>创建时间</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="item in restrictions" :key="item.id">
                    <td>
                      <span class="strong">{{ item.user_name }}</span>
                      <p class="caption num">#{{ item.user_id }}</p>
                    </td>
                    <td>{{ item.reason || "—" }}</td>
                    <td>
                      <span class="tag" :class="active(item) ? 'tag-danger' : ''">{{ active(item) ? "限制中" : "已解除" }}</span>
                    </td>
                    <td class="num">{{ formatDateTime(item.until) }}</td>
                    <td class="num">{{ formatDateTime(item.created_at) }}</td>
                    <td>
                      <button
                        v-if="active(item)"
                        class="btn btn-sm btn-quiet"
                        type="button"
                        :disabled="busy === item.id"
                        @click="revoke(item)"
                      >
                        解除
                      </button>
                      <span v-else class="caption">—</span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <aside class="card side">
            <h2 class="side__title"><UserX :size="15" /> 新增限制</h2>
            <div class="stack-sm">
              <div class="field">
                <label for="user">学生</label>
                <select id="user" v-model="form.user_id" class="select">
                  <option value="">选择学生</option>
                  <option v-for="user in users" :key="user.id" :value="String(user.id)">
                    {{ user.name }}（{{ user.username }} · {{ user.grade }}）
                  </option>
                </select>
              </div>
              <div class="field">
                <label for="reason">原因</label>
                <input id="reason" v-model="form.reason" class="input" placeholder="如：发布广告、人身攻击" />
              </div>
              <div class="field">
                <label for="minutes">时长</label>
                <select id="minutes" v-model.number="form.minutes" class="select">
                  <option v-for="item in durations" :key="item.value" :value="item.value">{{ item.label }}</option>
                </select>
              </div>
              <button class="btn btn-primary btn-block" type="button" :disabled="creating" @click="restrict">
                {{ creating ? "提交中…" : "设置限制" }}
              </button>
              <p class="hint">
                限制期间学生仍可阅读历史消息，但发送会被拒绝；到期后自动恢复，无需手动解除。
              </p>
            </div>
          </aside>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.list {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 320px;
  gap: 24px;
  align-items: start;
}

.side {
  position: sticky;
  top: calc(var(--subnav-height) + 16px);
}

.side__title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
  font-weight: 600;
  margin-bottom: 14px;
}

.item__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.item__reason {
  font-size: 14px;
  font-weight: 600;
}

.preview {
  font-size: 13px;
  color: var(--color-muted-80);
  background: var(--color-pearl);
  border-radius: var(--radius-sm);
  padding: 12px 14px;
  line-height: 1.65;
}

.preview.hidden {
  color: var(--color-muted);
  font-style: italic;
}

.item__meta {
  display: flex;
  gap: 14px;
  margin-top: 10px;
  flex-wrap: wrap;
}

.resolved-note {
  margin-top: 10px;
  font-size: 12px;
  color: var(--color-muted);
}

.resolve-form {
  margin-top: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.item__actions {
  margin-top: 14px;
}

.strong {
  font-weight: 600;
}

.banner {
  border-radius: var(--radius-md);
  padding: 12px 16px;
  font-size: 13px;
  margin-bottom: 16px;
}

.banner-ok {
  background: var(--color-success-bg);
  color: var(--color-success);
}

.banner-error {
  background: var(--color-danger-bg);
  color: var(--color-danger);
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
