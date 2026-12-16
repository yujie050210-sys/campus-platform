<script setup lang="ts">
import { ElMessage } from "element-plus";
import { useSync } from "../stores/sync";
import type { ConflictRecord } from "../api/types";

const sync = useSync();
sync.init();

async function copyLocalPayload(record: ConflictRecord) {
  const text = JSON.stringify(record.local_payload, null, 2);
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    }
    ElMessage.success("已复制被覆盖的本地内容");
  } catch {
    ElMessage.info("请在下方文本框手动复制内容");
  }
}

async function acknowledgeAll() {
  await sync.markAllRead();
  ElMessage.success("已清除未读冲突提醒");
}
</script>

<template>
  <el-drawer
    v-model="sync.drawerOpen"
    title="同步状态与冲突中心"
    size="420px"
    append-to-body
    class="sync-conflict-drawer"
  >
    <div class="sync-drawer__head">
      <div>
        <div class="sync-drawer__status">{{ sync.statusLabel }}</div>
        <div class="sync-drawer__meta">
          待同步 {{ sync.pendingCount }} 条 · 未读冲突 {{ sync.unreadConflictCount }} 条
        </div>
      </div>
      <div class="sync-drawer__actions">
        <button
          type="button"
          class="btn btn--soft"
          :disabled="!sync.online || sync.status === 'syncing'"
          @click="sync.syncNow()"
        >
          立即同步
        </button>
        <button
          v-if="sync.unreadConflictCount > 0"
          type="button"
          class="btn btn--primary"
          @click="acknowledgeAll"
        >
          我知道了
        </button>
      </div>
    </div>

    <section v-if="sync.failedOps.length > 0" class="sync-section">
      <h4>永久校验失败（{{ sync.failedOps.length }}）</h4>
      <div v-for="op in sync.failedOps" :key="op.op_id" class="sync-card sync-card--error">
        <div class="sync-card__title">{{ op.entity_title || op.entity }}</div>
        <div class="sync-card__reason">错误代码：{{ op.last_error || "VALIDATION_ERROR" }}</div>
        <pre class="sync-card__json">{{ JSON.stringify(op.payload, null, 2) }}</pre>
        <button
          v-if="op.seq != null"
          type="button"
          class="btn btn--soft"
          @click="sync.discardFailedOp(op.seq)"
        >
          丢弃该失败项
        </button>
      </div>
    </section>

    <section class="sync-section">
      <h4>同步冲突记录（{{ sync.conflicts.length }}）</h4>
      <p v-if="sync.conflicts.length === 0" class="sync-empty">当前没有冲突或被覆盖记录。</p>
      <div
        v-for="item in sync.conflicts"
        :key="item.id"
        class="sync-card"
        :class="{ 'is-unread': item.unread }"
      >
        <div class="sync-card__head">
          <span class="sync-card__title">{{ item.entity_title }}</span>
          <span v-if="item.unread" class="unread-dot">未读</span>
        </div>
        <div class="sync-card__reason">原因：{{ item.reason }}</div>
        <div class="sync-card__diff">
          <div><strong>本地修改：</strong>{{ item.local_summary }}</div>
          <div><strong>服务端保留：</strong>{{ item.server_summary }}</div>
        </div>
        <pre class="sync-card__json">{{ JSON.stringify(item.local_payload, null, 2) }}</pre>
        <div class="sync-card__foot">
          <button type="button" class="btn btn--soft" @click="copyLocalPayload(item)">
            复制被覆盖文本
          </button>
          <button type="button" class="btn btn--soft" @click="sync.dismissConflict(item.id)">
            移除记录
          </button>
        </div>
      </div>
    </section>
  </el-drawer>
</template>

<style scoped>
/* 抽屉本体（.el-drawer）由 styles/element.css 统一管，这里只画内容层 */
.sync-drawer__head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line);
}
.sync-drawer__status {
  font-weight: 650;
  font-size: 16px;
  color: var(--ink);
}
.sync-drawer__meta {
  font-size: 12.5px;
  color: var(--ink-3);
  margin-top: 2px;
}
.sync-drawer__actions {
  display: flex;
  gap: 8px;
}
.sync-section {
  margin-top: 16px;
}
.sync-section h4 {
  font-size: 13px;
  font-weight: 650;
  color: var(--ink-2);
  margin-bottom: 10px;
}
.sync-empty {
  font-size: 12.5px;
  color: var(--ink-3);
}
.sync-card {
  padding: 12px 14px;
  border-radius: var(--r-md);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  margin-bottom: 10px;
  font-size: 12.5px;
  color: var(--ink-2);
}
.sync-card.is-unread {
  background: color-mix(in srgb, var(--warn) 12%, transparent);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--warn) 34%, transparent);
}
.sync-card--error {
  background: color-mix(in srgb, var(--bad) 12%, transparent);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--bad) 34%, transparent);
}
.sync-card__head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.sync-card__title {
  font-weight: 600;
  font-size: 13.5px;
  color: var(--ink);
}
.unread-dot {
  padding: 1px 8px;
  border-radius: var(--r-pill);
  background: color-mix(in srgb, var(--warn) 20%, transparent);
  color: var(--warn);
  font-size: 11.5px;
  font-weight: 600;
  white-space: nowrap;
}
.sync-card__reason {
  color: var(--ink-3);
  margin: 4px 0 6px;
}
.sync-card__json {
  background: var(--card-solid);
  padding: 8px 10px;
  border-radius: var(--r-sm);
  box-shadow: inset 0 0 0 1px var(--line-2);
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--ink-2);
  overflow-x: auto;
  max-height: 120px;
  margin: 6px 0;
}
.sync-card__foot {
  display: flex;
  gap: 8px;
}

/* 模板用的是 .btn--soft / .btn--primary，但全站样式里只定义了 .btn（透明底）。
   不补这两条，抽屉里的「立即同步 / 我知道了 / 复制」就是没有面的文字按钮。 */
.btn--soft {
  background: var(--card-solid);
  box-shadow: inset 0 0 0 1px var(--line-2);
  color: var(--ink-2);
}
.btn--soft:hover {
  color: var(--ink);
  box-shadow: inset 0 0 0 1px var(--line-2), var(--shadow);
}
.btn--primary {
  background: var(--accent-grad);
  color: var(--accent-ink);
  box-shadow: 0 10px 22px -12px var(--accent-glow), inset 0 1px 0 rgba(255, 255, 255, 0.45);
}
.btn--primary:hover {
  box-shadow: 0 16px 28px -12px var(--accent-glow), inset 0 1px 0 rgba(255, 255, 255, 0.55);
}
</style>
