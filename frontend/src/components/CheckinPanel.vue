<script setup lang="ts">
import { computed, ref } from "vue";
import { ElMessage } from "element-plus";
import { CheckCircle2 } from "lucide-vue-next";
import { api, ApiError, formatMinutes, newIdempotencyKey } from "../api/client";
import type { Checkin, Summary } from "../api/types";

const props = defineProps<{ checkin: Checkin | null; streak: number; summary: Summary }>();
const emit = defineEmits<{ (e: "submitted"): void }>();

const note = ref("");
const share = ref(false);
const busy = ref(false);

const todayFocus = computed(() => props.summary.days[props.summary.days.length - 1]?.focus_seconds || 0);
const todayTasks = computed(() => props.summary.days[props.summary.days.length - 1]?.tasks_done || 0);

async function submit() {
  busy.value = true;
  try {
    await api("/checkins", {
      method: "POST",
      body: { note: note.value, share_note: share.value },
      headers: { "X-Idempotency-Key": newIdempotencyKey() },
    });
    ElMessage.success("已记录今天的打卡");
    emit("submitted");
  } catch (error) {
    ElMessage.error((error as ApiError).message);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section class="checkin card">
    <header class="row-between">
      <h2 class="tagline">今日打卡</h2>
      <span class="tag" :class="checkin ? 'tag-success' : ''">{{ checkin ? "已打卡" : "未打卡" }}</span>
    </header>

    <p v-if="checkin" class="done-line">
      <CheckCircle2 :size="16" />
      今天已记录。连续 {{ streak }} 天。
    </p>
    <p v-else class="hint-line">
      今天尚未打卡<template v-if="streak > 0">，截至昨日已连续 {{ streak }} 天</template>。
    </p>

    <dl class="stats">
      <div>
        <dt>今日专注</dt>
        <dd class="num">{{ formatMinutes(todayFocus) }}</dd>
      </div>
      <div>
        <dt>今日完成任务</dt>
        <dd class="num">{{ todayTasks }} 个</dd>
      </div>
    </dl>

    <template v-if="!checkin">
      <label class="field">
        <span class="sr-only">今日心得（可选，默认私有）</span>
        <textarea
          v-model="note"
          class="textarea"
          maxlength="1000"
          placeholder="今天的学习心得（可选，默认仅自己可见）"
        />
      </label>
      <label class="checkline">
        <input v-model="share" type="checkbox" />
        允许将心得展示在个人记录中（不会自动发到交流室）
      </label>
      <button class="btn btn-primary btn-block" type="button" :disabled="busy" @click="submit">
        {{ busy ? "提交中…" : "记录今天" }}
      </button>
      <p class="fine-print">打卡是你主动确认的学习记录，不等于考勤，也不增加专注时长。</p>
    </template>

    <div v-else class="done-note">
      <p v-if="checkin.note" class="note-text">{{ checkin.note }}</p>
      <p v-else class="fine-print">本次打卡未填写心得。</p>
    </div>
  </section>
</template>

<style scoped>
.checkin {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.done-line {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--color-success);
}

.hint-line {
  font-size: 13px;
  color: var(--color-muted);
}

.stats {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
  margin: 2px 0 4px;
  padding: 14px 0;
  border-top: 1px solid var(--color-divider);
  border-bottom: 1px solid var(--color-divider);
}

.stats dt {
  font-size: 12px;
  color: var(--color-muted);
  margin-bottom: 4px;
}

.stats dd {
  margin: 0;
  font-size: 22px;
  font-weight: 600;
  letter-spacing: -0.3px;
}

.done-note {
  padding-top: 4px;
}

.note-text {
  font-size: 14px;
  line-height: 1.7;
  color: var(--color-muted-80);
  background: var(--color-parchment);
  border-radius: var(--radius-md);
  padding: 12px;
}
</style>
