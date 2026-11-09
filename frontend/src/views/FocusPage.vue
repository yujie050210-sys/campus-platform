<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { ArrowLeft, Pause, Play } from "lucide-vue-next";
import SlideToConfirm from "../components/SlideToConfirm.vue";
import { api, ApiError, newIdempotencyKey } from "../api/client";
import type { Task, TodayResponse } from "../api/types";
import { useFocus } from "../stores/focus";
import { useMagnetic } from "../composables/useMagnetic";

const focus = useFocus();
const route = useRoute();
const router = useRouter();

const minutes = ref(25);
const selectedTask = ref<number | null>(null);
const tasks = ref<Task[]>([]);
const busy = ref(false);
const offline = ref(!navigator.onLine);
const finished = ref(false);
const finishedTask = ref<{ id: number; title: string } | null>(null);
const slideRef = ref<InstanceType<typeof SlideToConfirm> | null>(null);

// P2：磁性主行动（≤4px，仅 hover:hover + pointer:fine + ≥1024px，reduced-motion 关闭）
const magnetic = useMagnetic();

/** 剩余 ≤60s 时数字转 warning 色，只过渡一次 */
const isWarning = computed(() => {
  if (!focus.session || focus.session.status !== "running") return false;
  return focus.remainingSeconds <= 60;
});

const statusLabel = computed(() => {
  if (!focus.session) return "准备开始";
  if (focus.session.status === "running") return "专注中";
  if (focus.session.status === "paused") return "已暂停";
  if (focus.session.status === "completed") return "已完成";
  return "已提前结束";
});

function goOnline() {
  offline.value = false;
  focus.refresh();
}

function goOffline() {
  offline.value = true;
}

async function loadTasks() {
  const data = await api<TodayResponse>("/today");
  tasks.value = data.tasks.filter((t) => t.status === "todo");
}

async function start() {
  busy.value = true;
  try {
    const session = await focus.start(minutes.value, selectedTask.value, newIdempotencyKey());
    finished.value = false;
    finishedTask.value = session.task ? { id: session.task.id, title: session.task.title } : null;
    focus.startTicking();
  } catch (err) {
    ElMessage.error((err as ApiError).message);
    await focus.refresh();
  } finally {
    busy.value = false;
  }
}

async function toggle() {
  if (!focus.session) return;
  busy.value = true;
  try {
    await focus.transition(focus.session.status === "running" ? "pause" : "resume");
  } catch (err) {
    ElMessage.error((err as ApiError).message);
    await focus.refresh();
  } finally {
    busy.value = false;
  }
}

async function finish() {
  if (!focus.session) return;
  busy.value = true;
  try {
    const task = focus.session.task;
    const session = await focus.transition("finish");
    finished.value = true;
    finishedTask.value = session?.status === "completed" ? task : null;
    if (session?.status === "cancelled") {
      ElMessage.info("已结束本次专注，记录按实际区间保存，不计为完整番茄。");
    }
  } catch (err) {
    ElMessage.error((err as ApiError).message);
    // 失败时把滑动控件复位，避免出现「已结束但还在计时」
    slideRef.value?.reset();
  } finally {
    busy.value = false;
  }
}

async function confirmTask(done: boolean) {
  if (!finishedTask.value) {
    router.push("/today");
    return;
  }
  if (done) {
    try {
      await api(`/tasks/${finishedTask.value.id}/complete`, { method: "POST" });
      ElMessage.success("任务已标记完成");
    } catch (err) {
      ElMessage.error((err as ApiError).message);
    }
  }
  router.push("/today");
}

onMounted(async () => {
  window.addEventListener("online", goOnline);
  window.addEventListener("offline", goOffline);
  await focus.refresh();
  await loadTasks();
  const queryMinutes = Number(route.query.minutes);
  if ([25, 45, 60].includes(queryMinutes)) minutes.value = queryMinutes;
  const queryTask = Number(route.query.task);
  if (queryTask) selectedTask.value = queryTask;
  if (!focus.session) finished.value = false;
});

onBeforeUnmount(() => {
  window.removeEventListener("online", goOnline);
  window.removeEventListener("offline", goOffline);
});
</script>

<template>
  <div class="focus-page">
    <RouterLink class="focus-exit" to="/today">
      <ArrowLeft :size="13" /> 返回今日学习
    </RouterLink>
    <span class="focus-station">站台 03 · STATION 03</span>
    <div class="focus-inner">
      <p class="focus-eyebrow">专注模式</p>

      <Transition name="m-stage" mode="out-in">
        <div v-if="!focus.session || finished" key="setup" class="focus-stage">
          <h1 class="focus-headline" data-page-title>只做眼前这一件事。</h1>
          <p class="focus-sub">计时以服务端时间为准，刷新或切换页面不会丢失进度。休息时间不计入学习时长。</p>

          <div class="preset-row">
            <button
              v-for="value in [25, 45, 60]"
              :key="value"
              class="preset-card"
              :class="{ active: minutes === value }"
              type="button"
              @click="minutes = value"
            >
              <span class="preset-num num">{{ value }}</span>
              <span class="preset-unit">分钟</span>
            </button>
          </div>

          <label class="task-select">
            <span>关联任务（可选）</span>
            <select v-model="selectedTask" class="select">
              <option :value="null">不关联任务</option>
              <option v-for="task in tasks" :key="task.id" :value="task.id">{{ task.title }}</option>
            </select>
          </label>

          <button
            class="btn btn-primary btn-lg"
            type="button"
            :disabled="busy || offline"
            :style="magnetic.style.value"
            @pointermove="magnetic.onPointermove"
            @pointerleave="magnetic.onPointerleave"
            @click="start"
          >
            <Play :size="16" />
            {{ busy ? "开始中…" : "开始专注" }}
          </button>
          <p v-if="offline" class="offline-note">当前离线，无法开始需要服务端确认的计时。</p>
        </div>

        <div v-else key="running" class="focus-stage">
          <div class="session-status">
            <span class="dot" :class="{ paused: focus.session.status === 'paused' }" />
            {{ statusLabel }}
            <span v-if="offline" class="tag tag-warning">离线显示</span>
          </div>

          <p class="timer mono" :class="{ 'is-warning': isWarning }">{{ focus.remainingLabel }}</p>
          <p class="session-task">{{ focus.session.task?.title || "未关联任务" }}</p>

          <div class="session-actions">
            <button class="btn btn-glass" type="button" :disabled="busy || offline" @click="toggle">
              <component :is="focus.session.status === 'running' ? Pause : Play" :size="15" />
              {{ focus.session.status === "running" ? "暂停" : "继续" }}
            </button>
          </div>

          <SlideToConfirm ref="slideRef" :disabled="busy || offline" @confirm="finish" />

          <p class="focus-foot">
            已累计 {{ Math.round(focus.session.accumulated_seconds / 60) }} 分钟 · 目标
            {{ focus.session.target_minutes }} 分钟
          </p>
          <p class="focus-foot muted-dark">
            计时结束只是工具记录，不代表真实注意力；结束后会询问是否完成关联任务。
          </p>
        </div>
      </Transition>

      <!-- 结束后的任务确认 -->
      <div v-if="finished" class="finish-card">
        <p class="finish-title">本次专注已结束</p>
        <p class="finish-text">
          {{ finishedTask ? `关联任务「${finishedTask.title}」完成了吗？` : "未关联任务，可以直接返回今日学习。" }}
        </p>
        <div class="row">
          <button v-if="finishedTask" class="btn btn-primary btn-sm" type="button" @click="confirmTask(true)">
            已完成
          </button>
          <button class="btn btn-quiet btn-sm" type="button" @click="confirmTask(false)">
            {{ finishedTask ? "还没完成" : "返回今日学习" }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.focus-exit {
  position: absolute;
  top: 26px;
  left: 28px;
  height: 30px;
  padding: 0 12px 0 10px;
  border-radius: 99px;
  border: 1px solid rgba(255, 255, 255, 0.18);
  background: rgba(255, 255, 255, 0.06);
  color: rgba(255, 255, 255, 0.72);
  font-size: 10.5px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.focus-exit:hover {
  background: rgba(255, 255, 255, 0.12);
  color: #fff;
}

.focus-station {
  position: absolute;
  top: 32px;
  right: 30px;
  font-size: 8.5px;
  font-weight: 600;
  letter-spacing: 0.14em;
  color: rgba(255, 255, 255, 0.36);
}

.focus-page {
  position: relative;
  /* 静态材质分层：底色 + 顶光 + 极淡环境光（零帧成本，不进动效白名单） */
  background-color: var(--color-tile);
  background-image:
    var(--surface-sheen),
    radial-gradient(120% 80% at 50% -10%, var(--ambient-blue), transparent 62%);
  color: #fff;
  min-height: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 56px 24px 80px;
}

.focus-inner {
  width: 100%;
  max-width: 620px;
  text-align: center;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 16px;
}

/* 预设置区 / 计时区的容器：内部间距与原来 .focus-inner 的 gap 一致，
   这样 <Transition mode="out-in"> 换内容时版式不跳动 */
.focus-stage {
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 16px;
}

.focus-eyebrow {
  font-size: 12px;
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: rgba(255, 255, 255, 0.5);
}

.focus-headline {
  font-family: var(--font-display);
  font-size: 44px;
  font-weight: 600;
  line-height: 1.1;
  letter-spacing: -0.8px;
}

.focus-sub {
  font-size: 15px;
  color: rgba(255, 255, 255, 0.6);
  max-width: 480px;
  line-height: 1.7;
}

.preset-row {
  display: flex;
  gap: 12px;
  margin-top: 12px;
}

.preset-card {
  width: 108px;
  padding: 18px 0;
  border-radius: var(--radius-md);
  border: 1px solid rgba(255, 255, 255, 0.18);
  background-color: rgba(255, 255, 255, 0.04);
  color: #fff;
  display: flex;
  flex-direction: column;
  gap: 4px;
  /* 预设卡不做位移：只过渡边框与底色 */
  transition:
    border-color 180ms var(--ease-standard),
    background-color 180ms var(--ease-standard);
}

.preset-card:hover {
  border-color: rgba(255, 255, 255, 0.4);
}

.preset-card.active {
  border-color: #fff;
  background-color: rgba(255, 255, 255, 0.1);
}

.preset-num {
  font-size: 26px;
  font-weight: 600;
  line-height: 1;
}

.preset-unit {
  font-size: 12px;
  color: rgba(255, 255, 255, 0.6);
}

.task-select {
  width: 100%;
  max-width: 360px;
  text-align: left;
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
  color: rgba(255, 255, 255, 0.6);
}

.task-select .select {
  background: rgba(255, 255, 255, 0.08);
  border-color: rgba(255, 255, 255, 0.18);
  color: #fff;
}

.task-select .select option {
  color: #1d1d1f;
}

.btn-lg {
  padding: 13px 30px;
  font-size: 16px;
  margin-top: 10px;
}

.btn-glass {
  background: rgba(255, 255, 255, 0.1);
  color: #fff;
  padding: 11px 24px;
}

.btn-glass:hover {
  background: rgba(255, 255, 255, 0.18);
}

.session-status {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: rgba(255, 255, 255, 0.7);
}

.dot.paused {
  background: #ffb020;
}

.timer {
  font-size: 88px;
  font-weight: 600;
  letter-spacing: 0.02em;
  line-height: 1;
  margin: 8px 0 0;
  font-variant-numeric: tabular-nums;
  /* 数字本身不动（tabular-nums 原地替换）；只有颜色在 ≤60s 时转一次 */
  color: #fff;
  transition: color 300ms var(--ease-standard);
}

.timer.is-warning {
  /* 专注页恒为暗色表面：浅色主题的 --color-warning(#9a6700) 在 #272729 上只有 ≈2.6:1，
     这里用本页既有的暂停点色 #ffb020（≈7:1），深浅两套主题都可读。 */
  color: #ffb020;
}

.session-task {
  font-size: 17px;
  color: rgba(255, 255, 255, 0.72);
}

.session-actions {
  display: flex;
  gap: 12px;
  margin-top: 12px;
}

.focus-foot {
  font-size: 12px;
  color: rgba(255, 255, 255, 0.5);
}

.muted-dark {
  color: rgba(255, 255, 255, 0.38);
  max-width: 420px;
}

.offline-note {
  font-size: 12px;
  color: #ffd479;
}

.finish-card {
  margin-top: 16px;
  background-color: rgba(255, 255, 255, 0.08);
  border-radius: var(--radius-lg);
  padding: 20px 24px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  align-items: center;
  animation: m-rise var(--dur-base) var(--ease-enter) backwards;
}

.finish-title {
  font-size: 15px;
  font-weight: 600;
}

.finish-text {
  font-size: 13px;
  color: rgba(255, 255, 255, 0.66);
}

@media (max-width: 640px) {
  .focus-headline {
    font-size: 30px;
  }
  .timer {
    font-size: 64px;
  }
  .preset-card {
    width: 88px;
  }
}
</style>
