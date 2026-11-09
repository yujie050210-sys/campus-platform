<script setup lang="ts">
import { ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { Download } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import { api, ApiError } from "../api/client";
import { useAuth } from "../stores/auth";

const auth = useAuth();
const router = useRouter();
const scopes = ref<string[]>(["personal_documents", "conversations", "study"]);
const password = ref("");
const confirmed = ref(false);
const busy = ref(false);
const exporting = ref(false);

function toggle(value: string) {
  if (scopes.value.includes(value)) scopes.value = scopes.value.filter((s) => s !== value);
  else scopes.value = [...scopes.value, value];
}

async function exportData() {
  exporting.value = true;
  try {
    const response = await fetch("/api/v1/privacy/export", { credentials: "include" });
    if (!response.ok) throw new Error("导出失败，请稍后重试");
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "my-data.json";
    link.click();
    URL.revokeObjectURL(url);
    ElMessage.success("已生成导出文件");
  } catch (err) {
    ElMessage.error((err as Error).message);
  } finally {
    exporting.value = false;
  }
}

async function remove() {
  if (!confirmed.value) {
    ElMessage.warning("请先勾选确认清理范围");
    return;
  }
  if (!password.value) {
    ElMessage.warning("请输入登录密码");
    return;
  }
  busy.value = true;
  try {
    const result = await api<{ removed: Record<string, number> }>("/privacy/delete-request", {
      method: "POST",
      body: { password: password.value, scopes: scopes.value, confirm: true },
    });
    ElMessage.success(`已清理：${JSON.stringify(result.removed)}`);
    password.value = "";
    confirmed.value = false;
  } catch (err) {
    ElMessage.error((err as ApiError).message);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="page">
    <div class="container-narrow container">
      <PageHeader title="隐私设置" subtitle="这里说明数据如何被使用，并提供本人导出与清理。" />

      <section class="card block">
        <h2 class="tagline">AI 数据说明</h2>
        <ul>
          <li>校园问答只会检索管理员已发布的公开资料；个人资料问答只会检索你上传的文件。</li>
          <li>当前为演示环境，模型为本地确定性实现，回答由检索片段抽取生成，不调用外部模型接口。</li>
          <li>接入真实模型前，需要明确告知发送范围、限制最小必要内容，并允许不启用相关 AI 功能。</li>
          <li>管理员默认没有私人笔记与私人会话的全文入口；排障使用脱敏元数据。</li>
        </ul>
      </section>

      <section class="card block">
        <div class="row-between">
          <div>
            <h2 class="tagline">导出我的数据</h2>
            <p class="caption">包含个人资料清单、计划、任务、专注、打卡、会话与消息，不包含密码哈希与令牌。</p>
          </div>
          <button class="btn btn-secondary btn-sm" type="button" :disabled="exporting" @click="exportData">
            <Download :size="13" /> {{ exporting ? "生成中…" : "下载 JSON" }}
          </button>
        </div>
      </section>

      <section class="card block danger-block">
        <h2 class="tagline">清理我的数据</h2>
        <p class="caption">
          清理会立即撤销相关内容的可访问性；讨论室中已发送给其他人的消息按治理规则保留，不属于本次清理范围。
        </p>

        <div class="scope-list">
          <label class="checkline">
            <input type="checkbox" :checked="scopes.includes('personal_documents')" @change="toggle('personal_documents')" />
            个人资料文件与检索片段
          </label>
          <label class="checkline">
            <input type="checkbox" :checked="scopes.includes('conversations')" @change="toggle('conversations')" />
            我的问答会话与消息
          </label>
          <label class="checkline">
            <input type="checkbox" :checked="scopes.includes('study')" @change="toggle('study')" />
            我的计划、任务、专注记录与打卡
          </label>
        </div>

        <label class="field">
          <span>登录密码（二次确认）</span>
          <input v-model="password" class="input" type="password" autocomplete="current-password" />
        </label>

        <label class="checkline">
          <input v-model="confirmed" type="checkbox" />
          我已了解清理不可撤销，并确认上述范围
        </label>

        <div class="row">
          <button class="btn btn-danger btn-sm" type="button" :disabled="busy" @click="remove">
            {{ busy ? "清理中…" : "执行清理" }}
          </button>
          <button class="btn btn-sm" type="button" @click="router.push('/account/password')">修改密码</button>
        </div>
      </section>

      <p class="fine-print foot">账号：{{ auth.user?.username }} · 导出与清理仅作用于本人数据。</p>
    </div>
  </div>
</template>

<style scoped>
.block {
  margin-bottom: 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.block ul {
  margin: 0;
  padding-left: 18px;
  font-size: 14px;
  line-height: 1.8;
  color: var(--color-muted-80);
}

.scope-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 0;
  border-top: 1px solid var(--color-divider);
  border-bottom: 1px solid var(--color-divider);
}

.danger-block {
  border-color: rgba(180, 35, 24, 0.24);
}

.foot {
  margin-top: 12px;
}
</style>
