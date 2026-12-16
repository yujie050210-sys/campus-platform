<script setup lang="ts">
import { onBeforeUnmount, ref } from "vue";
import { ElMessage } from "element-plus";
import { Download } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import { api, apiBlob, ApiError, isDesktopTransportActive, setWorkspaceContext } from "../api/client";
import { useAuth } from "../stores/auth";
import {
  clearPrivacyScopesLocal,
  closeActiveUserDb,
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
const scopes = ref<string[]>(["personal_documents", "conversations", "study", "academics"]);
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
  generation?: number;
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
      ElMessage.warning("检测到工作区或会话已切换，已丢弃旧会话导出文件以避免跨库泄漏");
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
      ElMessage.warning("检测到工作区或会话已切换，已取消导出以避免跨库泄漏");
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
      body: { scopes: selectedScopes, confirm: true },
    });
    if (hasSessionContextChanged(ctx)) {
      ElMessage.warning("检测到工作区或会话已切换，已跳过当前本地缓存清理以避免影响当前工作区");
      confirmed.value = false;
      return;
    }
    if (ctx.db && ctx.offlineUserId != null) {
      try {
        await clearPrivacyScopesLocal(ctx.db, selectedScopes, ctx.offlineUserId, ctx.epoch);
      } catch (localErr) {
        if (localErr instanceof WriteGateError) {
          ElMessage.warning("检测到工作区或会话已切换，已跳过当前本地缓存清理以避免影响当前工作区");
          confirmed.value = false;
          return;
        }
        throw localErr;
      }
    }
    const nextGeneration =
      typeof result.generation === "number" && result.generation > 0 ? result.generation : 0;
    if (isDesktopTransportActive()) {
      if (nextGeneration > 0) {
        auth.generation = nextGeneration;
        if (auth.workspaceId) {
          setWorkspaceContext(auth.workspaceId, nextGeneration);
        }
      }
      if (getActiveLocalDb()) {
        await closeActiveUserDb({ bumpEpoch: true }).catch(() => {});
      }
      await auth.bootstrap();
      // 桌面端隐私清理确认后清理本地离线缓存标记，避免旧离线缓存复活
      clearLastUser();
      await auth.clearDesktopCredentialCas();
    } else {
      // Web 端通过 bootstrap 触发代次/库名变化 -> switchWorkspaceIsolation 切到新代次分库并更新 last_user
      const bootstrapped = await auth.bootstrap();
      if (!bootstrapped && nextGeneration > 0) {
        auth.generation = nextGeneration;
        if (auth.workspaceId) {
          setWorkspaceContext(auth.workspaceId, nextGeneration);
        }
        if (getActiveLocalDb() && getActiveLocalDb()!.workspaceGeneration !== nextGeneration) {
          await closeActiveUserDb({ bumpEpoch: true }).catch(() => {});
        }
        auth.handleWorkspaceStale("隐私清理已推进工作区代次，请刷新工作区以同步最新状态");
      }
    }
    if (!unmounted) {
      deleteSummary.value = result;
      confirmed.value = false;
    }
    ElMessage.success(`已清理：${JSON.stringify(result.removed)}`);
  } catch (err) {
    if (isSessionStaleError(err) || hasSessionContextChanged(ctx)) {
      ElMessage.warning("检测到工作区或会话已切换，已跳过当前本地缓存清理以避免影响当前工作区");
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
        title="隐私与数据"
        subtitle="这里说明数据如何在本机使用，并提供工作区数据导出与按范围清理。"
      />

      <section class="card block">
        <h2 class="tagline">AI 数据说明</h2>
        <ul>
          <li>校园问答只检索已发布的适用资料版本；个人资料问答只检索你上传的文件与个人 Wiki。</li>
          <li>默认内置模型为本地确定性抽取实现，不向外部模型接口发送正文内容。</li>
          <li>接入自定义远程模型（BYOK）前，请确认对应服务商隐私政策；密钥仅加密保存于本机后端。</li>
        </ul>
      </section>

      <section class="card block">
        <div class="row-between">
          <div>
            <h2 class="tagline">导出我的数据</h2>
            <p class="caption">
              包含个人资料清单、个人 Wiki、计划、任务、专注、打卡、会话、消息、历史兼容目标及已导入的课表与成绩事实记录，不包含会话凭据、模型密钥与导入暂存原稿。
            </p>
          </div>
          <button class="btn btn-secondary btn-sm" type="button" :disabled="exporting" @click="exportData">
            <Download :size="13" /> {{ exporting ? "生成中…" : "下载 JSON" }}
          </button>
        </div>
      </section>

      <section class="card block danger-block">
        <h2 class="tagline">按范围清理数据</h2>
        <p class="caption">
          清理会立即删除所选范围内的工作区数据并推进工作区代次，同时保留本机工作区所有者绑定与学校基础配置；请逐项核对下述附带影响。软删记录与既有历史备份副本不会被物理擦除。
        </p>

        <div class="scope-list">
          <label class="checkline scope-option">
            <input
              type="checkbox"
              value="personal_documents"
              :checked="scopes.includes('personal_documents')"
              @change="toggle('personal_documents')"
            />
            <span>
              <strong>个人资料与 Wiki（personal_documents）</strong>
              <small class="scope-impact">附带影响：同时删除个人上传原件、检索切片、离线 PDF 缓存以及全部个人 Wiki 页面与编译候选。</small>
            </span>
          </label>
          <label class="checkline scope-option">
            <input
              type="checkbox"
              value="conversations"
              :checked="scopes.includes('conversations')"
              @change="toggle('conversations')"
            />
            <span>
              <strong>问答会话与模型配置（conversations）</strong>
              <small class="scope-impact">附带影响：同时删除全部会话与消息、引用点击记录、关联评测候选，并清除当前保存的个人模型配置（含 BYOK 密钥）。</small>
            </span>
          </label>
          <label class="checkline scope-option">
            <input
              type="checkbox"
              value="study"
              :checked="scopes.includes('study')"
              @change="toggle('study')"
            />
            <span>
              <strong>学习与打卡记录（study）</strong>
              <small class="scope-impact">附带影响：同时删除学习计划、任务、专注记录、每日打卡、对应离线待传队列以及历史兼容目标记录。</small>
            </span>
          </label>
          <label class="checkline scope-option">
            <input
              type="checkbox"
              value="academics"
              :checked="scopes.includes('academics')"
              @change="toggle('academics')"
            />
            <span>
              <strong>学业与课表数据（academics）</strong>
              <small class="scope-impact">附带影响：同时删除课表、成绩记录、学业导入批次与暂存原稿，并作废已有学业导入幂等键与离线快照。</small>
            </span>
          </label>
        </div>

        <label class="checkline">
          <input v-model="confirmed" type="checkbox" />
          我已阅读上述各范围的附带影响，确认清理不可撤销
        </label>

        <div class="row">
          <button class="btn btn-danger btn-sm" type="button" :disabled="busy" @click="remove">
            {{ busy ? "清理中…" : "执行清理" }}
          </button>
        </div>

        <section v-if="deleteSummary" class="delete-result" role="status" aria-live="polite" aria-label="本次清理结果">
          <h3 class="tagline">本次清理结果</h3>
          <dl class="delete-result-list">
            <div class="delete-result-row">
              <dt>个人资料与 Wiki（personal_documents）</dt>
              <dd>
                {{
                  wasScopeExecuted(deleteSummary, "personal_documents")
                    ? `已清理 ${deleteSummary.removed.personal_documents ?? 0} 项`
                    : "本次未选择（未清理）"
                }}
              </dd>
            </div>
            <div class="delete-result-row">
              <dt>问答会话与模型配置（conversations）</dt>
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

      <p class="fine-print foot">本机工作区：{{ auth.workspaceId || auth.user?.username || "local-owner" }} · 导出与清理仅作用于当前工作区，保留所有者绑定。</p>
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
  color: var(--ink-2);
}

.scope-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 0;
  border-top: 1px solid var(--line);
  border-bottom: 1px solid var(--line);
}

.scope-option {
  align-items: flex-start;
}

.scope-impact {
  display: block;
  margin-top: 2px;
  font-size: 12.5px;
  color: var(--ink-3);
  line-height: 1.5;
}

.danger-block {
  box-shadow: var(--shadow), inset 0 0 0 1px color-mix(in srgb, var(--bad) 26%, transparent), inset 0 1px 0 var(--card-line);
}

.delete-result {
  padding-top: 12px;
  border-top: 1px solid var(--line);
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
  color: var(--ink-2);
}

.delete-result-row dd {
  margin: 0;
  font-weight: 500;
}

.foot {
  margin-top: 12px;
}
</style>
