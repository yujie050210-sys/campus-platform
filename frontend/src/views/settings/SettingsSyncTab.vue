<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  getActiveLocalDb,
  getActiveOfflineUserId,
  getRuntimeAuthEpoch,
  WriteGateError,
} from "../../offline/db";
import { getAuthSessionGen, isSessionStaleError } from "../../offline/network";
import { clearReadOnlyCachesLocal, getReadOnlyCacheStats } from "../../offline/repository";
import { useAuth } from "../../stores/auth";
import { useSync } from "../../stores/sync";

const auth = useAuth();
const sync = useSync();
sync.init();

const stats = ref<{
  docs: number;
  docChars: number;
  chunks: number;
  snapshots: number;
  pdfBlobs: number;
  pdfBlobBytes: number;
}>({
  docs: 0,
  docChars: 0,
  chunks: 0,
  snapshots: 0,
  pdfBlobs: 0,
  pdfBlobBytes: 0,
});
const clearing = ref(false);
let unmounted = false;

function formatPdfSize(bytes: number): string {
  if (!bytes || bytes <= 0) return "0.00 MB";
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

onBeforeUnmount(() => {
  unmounted = true;
});

async function refreshStats() {
  const db = getActiveLocalDb();
  if (!db) {
    stats.value = { docs: 0, docChars: 0, chunks: 0, snapshots: 0, pdfBlobs: 0, pdfBlobBytes: 0 };
    return;
  }
  const gen = getAuthSessionGen();
  try {
    const res = await getReadOnlyCacheStats(db);
    if (unmounted || getAuthSessionGen() !== gen || getActiveLocalDb() !== db) return;
    stats.value = res;
  } catch {
    /* ignore */
  }
}

async function handleSyncNow() {
  await sync.syncNow();
  await refreshStats();
}

async function handleClearReadOnlyCaches() {
  const db = getActiveLocalDb();
  const uid = getActiveOfflineUserId();
  const epoch = getRuntimeAuthEpoch();
  const gen = getAuthSessionGen();
  if (!db || uid == null || auth.user?.id !== uid) {
    ElMessage.warning("当前没有可清理的本机只读缓存库");
    return;
  }

  try {
    await ElMessageBox.confirm(
      "此操作仅清理离线文档全文、BM25 检索索引、只读页面快照与离线 PDF 原件缓存；您的个人 Wiki、未同步队列与核心学习数据将完整保留。",
      "确认清理只读缓存",
      { confirmButtonText: "确认清理", cancelButtonText: "取消", type: "info" },
    );
  } catch {
    return;
  }

  if (unmounted || getAuthSessionGen() !== gen || auth.user?.id !== uid) {
    ElMessage.warning("检测到工作区或会话已切换，已跳过缓存清理");
    return;
  }

  clearing.value = true;
  try {
    await clearReadOnlyCachesLocal(db, uid, epoch);
    if (unmounted || getAuthSessionGen() !== gen || auth.user?.id !== uid) return;
    await refreshStats();
    ElMessage.success("已清理本机只读缓存与本地检索索引");
  } catch (err) {
    if (err instanceof WriteGateError || isSessionStaleError(err) || getAuthSessionGen() !== gen) {
      ElMessage.warning("检测到工作区或会话已切换，已跳过缓存清理");
      return;
    }
    ElMessage.error(err instanceof Error ? err.message : "清理失败");
  } finally {
    if (!unmounted && getAuthSessionGen() === gen && auth.user?.id === uid) {
      clearing.value = false;
    }
  }
}

onMounted(() => {
  void sync.refresh();
  void refreshStats();
});
</script>

<template>
  <div class="settings-content">
    <section class="card settings-card">
      <header class="row-between">
        <div>
          <h2 class="tagline">离线同步状态</h2>
          <p class="caption">本地待上传修改在恢复联网后会自动增量同步，也可手动触发立即同步。</p>
        </div>
        <span class="tag tag-blue">{{ sync.statusLabel }}</span>
      </header>

      <div class="settings-grid-2">
        <div>
          <div class="caption">待同步队列</div>
          <strong>{{ sync.pendingCount }} 条</strong>
        </div>
        <div>
          <div class="caption">最近同步时间</div>
          <strong>{{ sync.lastSyncedAt || "尚未记录" }}</strong>
        </div>
        <div>
          <div class="caption">未读冲突提醒</div>
          <strong>{{ sync.unreadConflictCount }} 条</strong>
        </div>
        <div>
          <div class="caption">永久校验失败</div>
          <strong>{{ sync.failedCount }} 条</strong>
        </div>
      </div>

      <p v-if="sync.lastError" class="field-error">最近错误：{{ sync.lastError }}</p>

      <div class="row">
        <button
          type="button"
          class="btn btn-primary"
          :disabled="!sync.online || sync.status === 'syncing'"
          @click="handleSyncNow"
        >
          立即同步
        </button>
        <button type="button" class="btn btn-secondary" @click="sync.openDrawer()">
          打开冲突与失败中心
        </button>
      </div>
    </section>

    <section class="card settings-card">
      <header class="row-between">
        <div>
          <h2 class="tagline">本机只读缓存与检索索引</h2>
          <p class="caption">
            安全清理只读文档缓存、离线 PDF 原件缓存与 BM25 索引，绝不删除个人 Wiki、待同步队列或学习计划/任务数据。
          </p>
        </div>
      </header>

      <div class="settings-grid-2">
        <div>
          <div class="caption">已缓存文档数</div>
          <strong>{{ stats.docs }} 篇</strong>
        </div>
        <div>
          <div class="caption">已缓存文本量</div>
          <strong>{{ stats.docChars }} 字符</strong>
        </div>
        <div>
          <div class="caption">检索分段索引</div>
          <strong>{{ stats.chunks }} 条</strong>
        </div>
        <div>
          <div class="caption">只读页面快照</div>
          <strong>{{ stats.snapshots }} 份</strong>
        </div>
        <div data-testid="settings-pdf-cache-stats">
          <div class="caption">离线 PDF 原件缓存（上限 50 MB）</div>
          <strong>{{ stats.pdfBlobs }} 份 · {{ formatPdfSize(stats.pdfBlobBytes) }}</strong>
        </div>
      </div>

      <p class="caption" data-testid="privacy-domain-disclosure">
        隐私域说明：从个人 Wiki 确认生成的考前复习计划与任务归属「学习计划（study）」域管理，仅清理「个人文档（personal_documents）」域不会自动删除已确认计划；如需一并清除已确认计划标题与任务，请同时勾选「学习数据（study）」域。
      </p>

      <div class="row">
        <button
          type="button"
          class="btn btn-secondary"
          :disabled="clearing"
          @click="handleClearReadOnlyCaches"
        >
          {{ clearing ? "清理中…" : "清理只读缓存" }}
        </button>
      </div>
    </section>
  </div>
</template>
