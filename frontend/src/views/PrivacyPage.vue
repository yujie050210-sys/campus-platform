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
const scopeLabels: Record<string, string> = {
  personal_documents: "个人资料与 Wiki",
  conversations: "问答会话与模型配置",
  study: "学习与打卡记录",
  academics: "学业与课表数据",
};
const scopes = ref<string[]>([]);
const reviewing = ref(false);
let reviewContext: CapturedPrivacyContext | null = null;

function review() {
  reviewContext = captureSessionContext();
  reviewing.value = true;
}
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
  workspaceId: string;
  generation: number;
  authUserId: number | null;
  authGen: number;
}

function captureSessionContext(): CapturedPrivacyContext {
  return {
    db: getActiveLocalDb(),
    offlineUserId: getActiveOfflineUserId(),
    epoch: getRuntimeAuthEpoch(),
    workspaceId: auth.workspaceId,
    generation: auth.generation,
    authUserId: auth.user?.id ?? null,
    authGen: getAuthSessionGen(),
  };
}

function hasSessionContextChanged(ctx: CapturedPrivacyContext): boolean {
  if (auth.workspaceId !== ctx.workspaceId || auth.generation !== ctx.generation) return true;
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
  reviewing.value = false;
  confirmed.value = false;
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
  if (!reviewing.value || busy.value || exporting.value) return;
  if (!reviewContext || hasSessionContextChanged(reviewContext)) {
    reviewing.value = false;
    confirmed.value = false;
    scopes.value = [];
    ElMessage.warning("工作区已切换，请重新选择清理范围。");
    return;
  }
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
  reviewing.value = false;
  confirmed.value = false;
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
      scopes.value = [];
      confirmed.value = false;
    }
    ElMessage.success("已完成所选范围的数据清理");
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
          <button class="btn btn-secondary btn-sm" type="button" :disabled="exporting || busy" @click="exportData">
            <Download :size="13" /> {{ exporting ? "生成中…" : "下载 JSON" }}
          </button>
        </div>
      </section>

      <section class="card block">
        <h2 class="tagline">备份与恢复</h2>
        <p class="caption">本机启动器会在启动已有 SQLite 工作区时，将数据库快照写入该工作区的 backups 目录。JSON 导出不包含上传原件，不能用于完整恢复。</p>
        <details>
          <summary>如何恢复工作区</summary>
          <p>先停止本机服务，保留原工作区、配套的 files 原件和备份。按仓库 docs/部署与恢复手册.md 的步骤，用 restore_sqlite_backup 把快照恢复到不存在的新路径。核对完整性、外键与原件后再切换工作区，避免覆盖原库。</p>
        </details>
      </section>

      <section class="card block danger-block">
        <h2 class="tagline">按范围清理数据</h2>
        <p class="caption">
          只清理已勾选的数据，保留学校配置。软删记录和历史备份不会被物理擦除。
        </p>
        <p class="caption">
          每次清理都会切换到新一代离线库。旧库中尚未同步的修改、浏览器里的地图收藏与浏览记录、课程资料关联和首页偏好不会自动迁移。请先完成同步并备份重要数据。
        </p>

        <div class="scope-list">
          <label class="checkline scope-option">
            <input
              type="checkbox"
              :disabled="busy"
              value="personal_documents"
              :checked="scopes.includes('personal_documents')"
              @change="toggle('personal_documents')"
            />
            <span>
              <strong>个人资料与 Wiki</strong>
              <small class="scope-impact">附带影响：同时删除个人上传原件、检索切片、离线 PDF 缓存以及全部个人 Wiki 页面与编译候选。</small>
            </span>
          </label>
          <label class="checkline scope-option">
            <input
              type="checkbox"
              :disabled="busy"
              value="conversations"
              :checked="scopes.includes('conversations')"
              @change="toggle('conversations')"
            />
            <span>
              <strong>问答会话与模型配置</strong>
              <small class="scope-impact">附带影响：同时删除全部会话与消息、引用点击记录、关联评测候选，并清除当前保存的个人模型配置（含 BYOK 密钥）。</small>
            </span>
          </label>
          <label class="checkline scope-option">
            <input
              type="checkbox"
              :disabled="busy"
              value="study"
              :checked="scopes.includes('study')"
              @change="toggle('study')"
            />
            <span>
              <strong>学习与打卡记录</strong>
              <small class="scope-impact">附带影响：同时删除学习计划、任务、专注记录、每日打卡、对应离线待传队列以及历史兼容目标记录。</small>
            </span>
          </label>
          <label class="checkline scope-option">
            <input
              type="checkbox"
              :disabled="busy"
              value="academics"
              :checked="scopes.includes('academics')"
              @change="toggle('academics')"
            />
            <span>
              <strong>学业与课表数据</strong>
              <small class="scope-impact">附带影响：同时删除课表、成绩记录、学业导入批次与暂存原稿，并作废已有学业导入幂等键与离线快照。</small>
            </span>
          </label>
        </div>

        <label class="checkline">
          <input v-model="confirmed" type="checkbox" :disabled="!scopes.length || busy" @change="reviewing = false" />
          我已阅读上述各范围的附带影响，确认清理不可撤销
        </label>

        <div v-if="!reviewing" class="row">
          <button class="btn btn-danger btn-sm" type="button" :disabled="!confirmed || busy || exporting" @click="review">
            {{ busy ? "清理中…" : "核对清理范围" }}
          </button>
        </div>
        <div v-else class="confirmation">
          <p role="alert">将清理{{ scopes.map(scope => scopeLabels[scope]).join("、") }}。清理后不再读取旧代次的本机偏好和地点收藏。此操作无法撤销，是否继续？</p>
          <div class="row">
            <button class="btn btn-secondary" type="button" @click="reviewing = confirmed = false">取消</button>
            <button class="btn btn-danger" type="button" :disabled="busy || exporting" @click="remove">执行清理</button>
          </div>
        </div>

        <section v-if="deleteSummary" class="delete-result" role="status" aria-live="polite" aria-label="本次清理结果">
          <h3 class="tagline">本次清理结果</h3>
          <dl class="delete-result-list">
            <div class="delete-result-row">
              <dt>个人资料与 Wiki</dt>
              <dd>
                {{
                  wasScopeExecuted(deleteSummary, "personal_documents")
                    ? `已清理 ${deleteSummary.removed.personal_documents ?? 0} 项`
                    : "本次未选择（未清理）"
                }}
              </dd>
            </div>
            <div class="delete-result-row">
              <dt>问答会话与模型配置</dt>
              <dd>
                {{
                  wasScopeExecuted(deleteSummary, "conversations")
                    ? `已清理 ${deleteSummary.removed.conversations ?? 0} 个会话`
                    : "本次未选择（未清理）"
                }}
              </dd>
            </div>
            <div class="delete-result-row">
              <dt>学习计划、任务、专注与打卡</dt>
              <dd>
                {{
                  wasScopeExecuted(deleteSummary, "study")
                    ? `已清理 ${deleteSummary.removed.study ?? 0} 条`
                    : "本次未选择（未清理）"
                }}
              </dd>
            </div>
            <div class="delete-result-row">
              <dt>学业数据</dt>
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

      <p class="fine-print foot">导出与清理仅作用于当前工作区，保留所有者绑定。</p>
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
  border: 1px solid color-mix(in srgb, var(--bad) 26%, transparent);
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
