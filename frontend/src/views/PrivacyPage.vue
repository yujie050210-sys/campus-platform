<script setup lang="ts">
import { onBeforeUnmount, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { Download } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import { api, apiBlob, ApiError, isDesktopTransportActive } from "../api/client";
import { useAuth } from "../stores/auth";
import {
  clearPrivacyScopesLocal,
  getActiveLocalDb,
  getActiveOfflineUserId,
  getRuntimeAuthEpoch,
  WriteGateError,
} from "../offline/db";
import {
  clearLastUser,
  getAuthSessionGen,
  installAuthFetchGuard,
  isSessionStaleError,
} from "../offline/network";

const props = withDefaults(defineProps<{ embedded?: boolean }>(), { embedded: false });
const auth = useAuth();
const router = useRouter();
const scopes = ref<string[]>(["personal_documents", "conversations", "study", "academics"]);
const password = ref("");
const confirmed = ref(false);
const busy = ref(false);
const exporting = ref(false);
let unmounted = false;
let exportAbortController: AbortController | null = null;

onBeforeUnmount(() => {
  unmounted = true;
  if (exportAbortController) {
    try {
      exportAbortController.abort();
    } catch {
      /* ignore abort errors */
    }
    exportAbortController = null;
  }
});

interface CapturedPrivacyContext {
  db: ReturnType<typeof getActiveLocalDb>;
  offlineUserId: number | null;
  epoch: number;
  authUserId: number | null;
  authGen: number;
}

function captureSessionContext(): CapturedPrivacyContext {
  return {
    db: getActiveLocalDb(),
    offlineUserId: getActiveOfflineUserId(),
    epoch: getRuntimeAuthEpoch(),
    authUserId: auth.user?.id ?? null,
    authGen: getAuthSessionGen(),
  };
}

function hasSessionContextChanged(ctx: CapturedPrivacyContext): boolean {
  if (getAuthSessionGen() !== ctx.authGen) return true;
  if (ctx.authUserId != null) {
    if (auth.user?.id !== ctx.authUserId) return true;
  } else if (auth.user?.id != null) {
    return true;
  }
  if (ctx.db != null) {
    return (
      getActiveLocalDb() !== ctx.db ||
      getActiveOfflineUserId() !== ctx.offlineUserId ||
      getRuntimeAuthEpoch() !== ctx.epoch
    );
  }
  return getActiveLocalDb() != null;
}

interface PrivacyDeleteResponse {
  ok?: boolean;
  scopes?: string[];
  removed: Record<string, number>;
  failed_files?: number;
  note?: string;
}

const deleteSummary = ref<PrivacyDeleteResponse | null>(null);

function wasScopeExecuted(summary: PrivacyDeleteResponse, scope: string): boolean {
  if (Array.isArray(summary.scopes)) {
    return summary.scopes.includes(scope);
  }
  if (scope === "academics") {
    return (
      "course_meetings" in summary.removed ||
      "grade_attempts" in summary.removed ||
      "academic_import_batches" in summary.removed ||
      "academic_import_records" in summary.removed ||
      "academics" in summary.removed
    );
  }
  return scope in summary.removed;
}

function toggle(value: string) {
  if (scopes.value.includes(value)) scopes.value = scopes.value.filter((s) => s !== value);
  else scopes.value = [...scopes.value, value];
}

async function exportData() {
  installAuthFetchGuard();
  exporting.value = true;
  const ctx = captureSessionContext();
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  exportAbortController = controller;
  try {
    const { blob } = await apiBlob("/privacy/export", {
      ...(controller ? { signal: controller.signal } : {}),
    });
    if (unmounted) return;
    if (hasSessionContextChanged(ctx)) {
      ElMessage.warning("检测到登录账号或会话已切换，已丢弃旧会话导出文件以避免跨账号泄漏");
      return;
    }
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "my-data.json";
    link.click();
    URL.revokeObjectURL(url);
    ElMessage.success("已生成导出文件");
  } catch (err) {
    if (unmounted) return;
    if (isSessionStaleError(err) || hasSessionContextChanged(ctx)) {
      ElMessage.warning("检测到登录账号或会话已切换，已取消导出以避免跨账号泄漏");
      return;
    }
    ElMessage.error((err as Error).message);
  } finally {
    if (exportAbortController === controller) {
      exportAbortController = null;
    }
    if (!unmounted) {
      exporting.value = false;
    }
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
  if (scopes.value.length === 0) {
    ElMessage.warning("请至少选择一个清理范围");
    return;
  }
  installAuthFetchGuard();
  deleteSummary.value = null;
  busy.value = true;
  const ctx = captureSessionContext();
  try {
    const selectedScopes = [...scopes.value];
    const result = await api<PrivacyDeleteResponse>("/privacy/delete-request", {
      method: "POST",
      body: { password: password.value, scopes: selectedScopes, confirm: true },
    });
    if (hasSessionContextChanged(ctx)) {
      ElMessage.warning("检测到登录账号或会话已切换，已跳过当前本地缓存清理以避免影响当前账号");
      password.value = "";
      confirmed.value = false;
      return;
    }
    if (ctx.db && ctx.offlineUserId != null) {
      try {
        await clearPrivacyScopesLocal(ctx.db, selectedScopes, ctx.offlineUserId, ctx.epoch);
      } catch (localErr) {
        if (localErr instanceof WriteGateError) {
          ElMessage.warning("检测到登录账号或会话已切换，已跳过当前本地缓存清理以避免影响当前账号");
          password.value = "";
          confirmed.value = false;
          return;
        }
        throw localErr;
      }
    }
    // M4-A §4.2：桌面端隐私清理确认后，按崩溃一致顺序先 clearLastUser() 再 CAS clear_token（Web 语义不变）
    if (isDesktopTransportActive() && !hasSessionContextChanged(ctx)) {
      clearLastUser();
      await auth.clearDesktopCredentialCas();
    }
    deleteSummary.value = result;
    ElMessage.success(`已清理：${JSON.stringify(result.removed)}`);
    password.value = "";
    confirmed.value = false;
  } catch (err) {
    if (isSessionStaleError(err) || hasSessionContextChanged(ctx)) {
      ElMessage.warning("检测到登录账号或会话已切换，已跳过当前本地缓存清理以避免影响当前账号");
      password.value = "";
      confirmed.value = false;
      return;
    }
    ElMessage.error((err as ApiError).message);
  } finally {
    if (!unmounted) {
      busy.value = false;
    }
  }
}
</script>

<template>
  <div :class="props.embedded ? 'privacy-embedded' : 'page'">
    <div :class="props.embedded ? '' : 'container-narrow container'">
      <PageHeader
        v-if="!props.embedded"
        title="隐私设置"
        subtitle="这里说明数据如何被使用，并提供本人导出与清理。"
      />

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
            <p class="caption">
              包含个人资料清单、计划、任务、专注、打卡、会话、消息及已导入的课表与成绩事实记录，不包含密码哈希、令牌与导入暂存原稿。
            </p>
          </div>
          <button class="btn btn-secondary btn-sm" type="button" :disabled="exporting" @click="exportData">
            <Download :size="13" /> {{ exporting ? "生成中…" : "下载 JSON" }}
          </button>
        </div>
      </section>

      <section class="card block danger-block">
        <h2 class="tagline">清理我的数据</h2>
        <p class="caption">
          清理会立即撤销或硬删所选范围内的本人数据（若选中「学业数据」，将同时清除课表、成绩、导入批次与暂存记录并作废已有幂等键）；讨论室中已发送给其他人的消息及脱敏审计元数据按治理规则保留，不属于本次清理范围。
        </p>

        <div class="scope-list">
          <label class="checkline">
            <input
              type="checkbox"
              value="personal_documents"
              :checked="scopes.includes('personal_documents')"
              @change="toggle('personal_documents')"
            />
            个人资料文件与检索片段
          </label>
          <label class="checkline">
            <input
              type="checkbox"
              value="conversations"
              :checked="scopes.includes('conversations')"
              @change="toggle('conversations')"
            />
            我的问答会话与消息
          </label>
          <label class="checkline">
            <input
              type="checkbox"
              value="study"
              :checked="scopes.includes('study')"
              @change="toggle('study')"
            />
            我的计划、任务、专注记录与打卡
          </label>
          <label class="checkline">
            <input
              type="checkbox"
              value="academics"
              :checked="scopes.includes('academics')"
              @change="toggle('academics')"
            />
            我的课表、成绩与学业导入暂存记录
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
          <button
            v-if="!props.embedded"
            class="btn btn-sm"
            type="button"
            @click="router.push('/account/password')"
          >
            修改密码
          </button>
        </div>

        <section v-if="deleteSummary" class="delete-result" role="status" aria-live="polite" aria-label="本次清理结果">
          <h3 class="tagline">本次清理结果</h3>
          <dl class="delete-result-list">
            <div class="delete-result-row">
              <dt>个人资料文件与检索片段（personal_documents）</dt>
              <dd>
                {{
                  wasScopeExecuted(deleteSummary, "personal_documents")
                    ? `已清理 ${deleteSummary.removed.personal_documents ?? 0} 项`
                    : "本次未选择（未清理）"
                }}
              </dd>
            </div>
            <div class="delete-result-row">
              <dt>问答会话与消息（conversations）</dt>
              <dd>
                {{
                  wasScopeExecuted(deleteSummary, "conversations")
                    ? `已清理 ${deleteSummary.removed.conversations ?? 0} 个会话`
                    : "本次未选择（未清理）"
                }}
              </dd>
            </div>
            <div class="delete-result-row">
              <dt>学习计划、任务、专注与打卡（study）</dt>
              <dd>
                {{
                  wasScopeExecuted(deleteSummary, "study")
                    ? `已清理 ${deleteSummary.removed.study ?? 0} 条`
                    : "本次未选择（未清理）"
                }}
              </dd>
            </div>
            <div class="delete-result-row">
              <dt>学业数据（academics）</dt>
              <dd>
                {{
                  wasScopeExecuted(deleteSummary, "academics")
                    ? `课表 ${deleteSummary.removed.course_meetings ?? 0} 条、成绩 ${deleteSummary.removed.grade_attempts ?? 0} 条、导入批次 ${deleteSummary.removed.academic_import_batches ?? 0} 个、暂存记录 ${deleteSummary.removed.academic_import_records ?? 0} 条`
                    : "本次未选择（未清理）"
                }}
              </dd>
            </div>
          </dl>
          <p v-if="(deleteSummary.failed_files ?? 0) > 0" class="caption">
            未能删除的本地文件：{{ deleteSummary.failed_files }} 个
          </p>
          <p v-if="deleteSummary.note" class="caption">{{ deleteSummary.note }}</p>
        </section>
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

.delete-result {
  padding-top: 12px;
  border-top: 1px solid var(--color-divider);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.delete-result-list {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.delete-result-row {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 8px;
  font-size: 14px;
}

.delete-result-row dt {
  color: var(--color-muted-80);
}

.delete-result-row dd {
  margin: 0;
  font-weight: 500;
}

.foot {
  margin-top: 12px;
}
</style>
