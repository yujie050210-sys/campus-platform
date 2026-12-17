<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { ArrowLeft, Coffee, History, Pause, Play } from "lucide-vue-next";
import SlideToConfirm from "../components/SlideToConfirm.vue";
import { api, ApiError, newIdempotencyKey } from "../api/client";
import type { Task, TodayResponse } from "../api/types";
import { useFocus, playFocusChime } from "../stores/focus";
import { usePreferences } from "../stores/preferences";
import { getActiveLocalDb } from "../offline/db";
import {
  getAuthSessionGen,
  isBrowserOnline,
  isNetworkError,
  isOnlineRef,
  isSessionStaleError,
} from "../offline/network";
import { getTodayLocal, updateTaskLocal, type TaskViewModel } from "../offline/repository";
import { triggerPushDebounced } from "../offline/syncEngine";
import { bizDateTimeToUtcIso, toBizDateISO } from "../utils/timeline";

const focus = useFocus();
const preferences = usePreferences();
const route = useRoute();
const router = useRouter();

const minutes = ref(preferences.prefs.pomodoro_minutes || 25);
const customMinutesOpen = ref(false);
const customMinutesInput = ref(preferences.prefs.pomodoro_minutes || 25);
const selectedTask = ref<number | null>(null);
const tasks = ref<Task[]>([]);
const busy = ref(false);
const offline = computed(() => !isOnlineRef.value);
const canOfflineFocus = computed(() => Boolean(getActiveLocalDb()));
const finished = ref(false);
const finishedTask = ref<{ id: number; title: string } | null>(null);
const finishedCompleted = ref(false);
const slideRef = ref<InstanceType<typeof SlideToConfirm> | null>(null);
let unmounted = false;

// 手动补记专注弹窗状态
const manualOpen = ref(false);
const manualDate = ref(toBizDateISO());
const manualEndTime = ref("12:00");
const manualDuration = ref(25);
const manualTaskId = ref<number | null>(null);
const manualSaving = ref(false);

const presetOptions = computed(() => {
  const prefMin = preferences.prefs.pomodoro_minutes;
  const raw = [prefMin, 25, 45, 60].filter(
    (v) => typeof v === "number" && Number.isInteger(v) && v >= 1 && v <= 180,
  );
  return Array.from(new Set(raw));
});

/** 剩余 ≤60s 时数字转 warning 色，只换一次（直接切换，不补间） */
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

/** 失联提示只有真正展示后才从 store 清除，避免 AppShell 先 refresh 时丢失。 */
function showStaleNotice() {
  const staleMinutes = focus.consumeStaleNotice();
  if (staleMinutes !== null) {
    ElMessage.info(`上次专注因超过 ${staleMinutes} 分钟无心跳，已按服务端记录结算。`);
  }
}

async function goOnline() {
  const authGen = getAuthSessionGen();
  await focus.refresh();
  if (unmounted || getAuthSessionGen() !== authGen) return;
  showStaleNotice();
}

function selectPreset(val: number) {
  minutes.value = val;
  customMinutesInput.value = val;
}

function applyCustomMinutes() {
  const n = Math.round(Number(customMinutesInput.value));
  if (!Number.isInteger(n) || n < 1 || n > 180) {
    ElMessage.warning("自定义专注时长需为 1–180 分钟的整数");
    return;
  }
  minutes.value = n;
  customMinutesInput.value = n;
  customMinutesOpen.value = false;
}

async function loadTasks() {
  const authGen = getAuthSessionGen();
  const db = getActiveLocalDb();
  if (!isBrowserOnline()) {
    if (db) {
      const data = await getTodayLocal(db);
      if (unmounted || getAuthSessionGen() !== authGen) return;
      tasks.value = data.tasks.filter((t) => t.status === "todo");
    } else {
      tasks.value = [];
    }
    return;
  }
  try {
    const data = await api<TodayResponse>("/today");
    if (unmounted || getAuthSessionGen() !== authGen) return;
    tasks.value = data.tasks.filter((t) => t.status === "todo");
  } catch (err) {
    if (unmounted || getAuthSessionGen() !== authGen || isSessionStaleError(err)) return;
    if (isNetworkError(err) && db) {
      const data = await getTodayLocal(db);
      if (unmounted || getAuthSessionGen() !== authGen) return;
      tasks.value = data.tasks.filter((t) => t.status === "todo");
      return;
    }
    throw err;
  }
}

async function start() {
  const authGen = getAuthSessionGen();
  const safeMin = Math.round(Number(minutes.value));
  if (!Number.isInteger(safeMin) || safeMin < 1 || safeMin > 180) {
    ElMessage.warning("专注时长需为 1–180 分钟的整数");
    return;
  }
  focus.skipBreak();
  busy.value = true;
  try {
    const session = await focus.start(safeMin, selectedTask.value, newIdempotencyKey());
    if (unmounted || getAuthSessionGen() !== authGen || !session) return;
    showStaleNotice();
    finished.value = false;
    finishedCompleted.value = false;
    finishedTask.value = session.task ? { id: session.task.id, title: session.task.title } : null;
    focus.startTicking();
  } catch (err) {
    if (unmounted || getAuthSessionGen() !== authGen || isSessionStaleError(err)) return;
    ElMessage.error((err as ApiError).message || "开始专注失败");
    await focus.refresh();
  } finally {
    if (!unmounted && getAuthSessionGen() === authGen) {
      busy.value = false;
    }
  }
}

async function toggle() {
  if (!focus.session) return;
  const authGen = getAuthSessionGen();
  busy.value = true;
  try {
    await focus.transition(focus.session.status === "running" ? "pause" : "resume");
    if (unmounted || getAuthSessionGen() !== authGen) return;
    showStaleNotice();
  } catch (err) {
    if (unmounted || getAuthSessionGen() !== authGen || isSessionStaleError(err)) return;
    ElMessage.error((err as ApiError).message || "状态切换失败");
    await focus.refresh();
  } finally {
    if (!unmounted && getAuthSessionGen() === authGen) {
      busy.value = false;
    }
  }
}

async function finish() {
  if (!focus.session) return;
  const authGen = getAuthSessionGen();
  busy.value = true;
  try {
    const task = focus.session.task;
    const session = await focus.transition("finish");
    if (unmounted || getAuthSessionGen() !== authGen || !session) return;
    showStaleNotice();
    finished.value = true;
    finishedCompleted.value = session.status === "completed";
    finishedTask.value = session.status === "completed" ? task : null;
    if (session.status === "completed") {
      if (preferences.prefs.sound_enabled) {
        playFocusChime();
      }
      if (preferences.prefs.auto_start_break) {
        focus.startBreak("short");
      }
    } else if (session.status === "cancelled") {
      ElMessage.info("已结束本次专注，记录按实际区间保存，不计为完整番茄。");
    }
  } catch (err) {
    if (unmounted || getAuthSessionGen() !== authGen || isSessionStaleError(err)) return;
    ElMessage.error((err as ApiError).message || "结束专注失败");
    // 失败时把滑动控件复位，避免出现「已结束但还在计时」
    slideRef.value?.reset();
  } finally {
    if (!unmounted && getAuthSessionGen() === authGen) {
      busy.value = false;
    }
  }
}

function openManualModal() {
  const now = new Date();
  manualDate.value = toBizDateISO(now);
  const hh = String(now.getHours()).padStart(2, "0");
  const mm = String(now.getMinutes()).padStart(2, "0");
  manualEndTime.value = `${hh}:${mm}`;
  manualDuration.value = Math.min(180, Math.max(1, preferences.prefs.pomodoro_minutes || 25));
  manualTaskId.value = selectedTask.value;
  manualOpen.value = true;
}

async function submitManualLog() {
  const authGen = getAuthSessionGen();
  const dur = Math.round(Number(manualDuration.value));
  if (!Number.isInteger(dur) || dur < 1 || dur > 180) {
    ElMessage.warning("补记时长需为 1–180 分钟的整数");
    return;
  }
  const endedAtIso = bizDateTimeToUtcIso(manualDate.value, manualEndTime.value);
  if (Date.parse(endedAtIso) > Date.now() + 60_000) {
    ElMessage.warning("不能补记未来时间段的专注记录");
    return;
  }
  manualSaving.value = true;
  try {
    const res = await focus.logManual({
      ended_at: endedAtIso,
      duration_minutes: dur,
      task_id: manualTaskId.value,
      key: newIdempotencyKey(),
    });
    if (unmounted || getAuthSessionGen() !== authGen || !res) return;
    manualOpen.value = false;
    ElMessage.success(offline.value ? "已离线补记专注，联网后自动同步" : "专注补记已保存");
  } catch (err) {
    if (unmounted || getAuthSessionGen() !== authGen || isSessionStaleError(err)) return;
    const code = (err as { code?: string })?.code;
    if (code === "FOCUS_INTERVAL_OVERLAP") {
      ElMessage.error("补记时段与已有专注记录重叠，请调整结束时间或时长");
    } else {
      ElMessage.error(err instanceof Error ? err.message : "补记失败");
    }
  } finally {
    if (!unmounted && getAuthSessionGen() === authGen) {
      manualSaving.value = false;
    }
  }
}

async function confirmTask(done: boolean) {
  const authGen = getAuthSessionGen();
  if (!finishedTask.value) {
    router.push("/today");
    return;
  }
  if (done) {
    const id = finishedTask.value.id;
    const db = getActiveLocalDb();
    if ((!isBrowserOnline() || id < 0) && db) {
      try {
        const localToday = await getTodayLocal(db);
        if (unmounted || getAuthSessionGen() !== authGen) return;
        const target = localToday.tasks.find((t) => t.id === id);
        if (target) {
          await updateTaskLocal(db, (target as TaskViewModel).client_uuid ?? target.id, {
            status: "done",
          });
          triggerPushDebounced();
          ElMessage.success("任务已标记完成（离线）");
        }
      } catch {
        ElMessage.error("本地完成任务失败");
      }
      router.push("/today");
      return;
    }
    try {
      // 专注会话快照只带 task.id/title，完成前拉取当前版本以满足必填 CAS。
      const data = await api<TodayResponse>("/today");
      if (unmounted || getAuthSessionGen() !== authGen) return;
      const task = data.tasks.find((t) => t.id === id);
      if (!task) {
        ElMessage.error("任务状态已变化，请刷新后重试");
        router.push("/today");
        return;
      }
      await api(`/tasks/${id}/complete`, {
        method: "POST",
        body: { expected_version: task.version },
      });
      if (unmounted || getAuthSessionGen() !== authGen) return;
      ElMessage.success("任务已标记完成");
    } catch (err) {
      if (unmounted || getAuthSessionGen() !== authGen || isSessionStaleError(err)) return;
      if (isNetworkError(err) && db) {
        await updateTaskLocal(db, id, { status: "done" });
        triggerPushDebounced();
        ElMessage.success("任务已标记完成（离线）");
      } else {
        const apiError = err as ApiError;
        ElMessage.error(apiError.code === "VERSION_CONFLICT" ? "已被修改，已刷新" : apiError.message);
      }
    }
  }
  router.push("/today");
}

onMounted(async () => {
  const authGen = getAuthSessionGen();
  window.addEventListener("online", goOnline);
  await focus.refresh();
  if (unmounted || getAuthSessionGen() !== authGen) return;
  showStaleNotice();
  await loadTasks();
  if (unmounted || getAuthSessionGen() !== authGen) return;
  const queryMinutes = Number(route.query.minutes);
  if (Number.isInteger(queryMinutes) && queryMinutes >= 1 && queryMinutes <= 180) {
    minutes.value = queryMinutes;
    customMinutesInput.value = queryMinutes;
  } else {
    minutes.value = preferences.prefs.pomodoro_minutes || 25;
    customMinutesInput.value = minutes.value;
  }
  const queryTask = Number(route.query.task);
  if (queryTask) selectedTask.value = queryTask;
  if (!focus.session) finished.value = false;
});

onBeforeUnmount(() => {
  unmounted = true;
  window.removeEventListener("online", goOnline);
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
        <div v-if="focus.breakActive" key="break" class="focus-stage" data-testid="focus-break-stage">
          <div class="session-status">
            <Coffee :size="15" />
            <span>{{ focus.breakKind === "long" ? "长休息" : "短休息" }} · 休息中 · 不计入学习时长</span>
          </div>
          <p class="timer mono">{{ focus.breakRemainingLabel }}</p>
          <p class="focus-sub">喝口水、远眺放松一下。本休息计时仅在前端内存运行，不会写入专注统计。</p>
          <div class="session-actions">
            <button class="btn btn-secondary" type="button" data-testid="skip-break-btn" @click="focus.skipBreak()">
              跳过休息
            </button>
          </div>
        </div>

        <div v-else-if="!focus.session || finished" key="setup" class="focus-stage">
          <h1 class="focus-headline" data-page-title>只做眼前这一件事。</h1>
          <p class="focus-sub">计时以服务端时间为准，刷新或切换页面不会丢失进度。休息时间不计入学习时长。</p>

          <div class="preset-row">
            <button
              v-for="value in presetOptions"
              :key="value"
              class="preset-card"
              :class="{ active: minutes === value }"
              type="button"
              @click="selectPreset(value)"
            >
              <span class="preset-num num">{{ value }}</span>
              <span class="preset-unit">分钟</span>
            </button>
            <button
              class="preset-card"
              :class="{ active: customMinutesOpen || !presetOptions.includes(minutes) }"
              type="button"
              data-testid="custom-minutes-toggle"
              @click="customMinutesOpen = !customMinutesOpen"
            >
              <span class="preset-num num">{{ !presetOptions.includes(minutes) ? minutes : "自选" }}</span>
              <span class="preset-unit">1–180m</span>
            </button>
          </div>

          <div v-if="customMinutesOpen" class="custom-duration-row">
            <input
              v-model.number="customMinutesInput"
              type="number"
              min="1"
              max="180"
              step="1"
              class="input custom-min-input"
              aria-label="自定义专注分钟数"
              data-testid="custom-minutes-input"
            />
            <button class="btn btn-secondary btn-sm" type="button" @click="applyCustomMinutes">确定</button>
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
            :disabled="busy || (offline && !canOfflineFocus)"
            @click="start"
          >
            <Play :size="16" />
            {{ busy ? "开始中…" : "开始专注" }}
          </button>
          <p v-if="offline && !canOfflineFocus" class="offline-note">当前离线，无法开始需要服务端确认的计时。</p>
          <p v-else-if="offline" class="offline-note">当前离线，专注记录将先保存在本地，联网后自动同步。</p>

          <div class="setup-secondary-actions">
            <button
              class="btn btn-secondary btn-sm"
              type="button"
              :disabled="offline && !canOfflineFocus"
              data-testid="manual-focus-btn"
              @click="openManualModal"
            >
              <History :size="14" /> 手动补记专注
            </button>
          </div>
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
            <button
              class="btn btn-secondary"
              type="button"
              :disabled="busy || (offline && !canOfflineFocus)"
              @click="toggle"
            >
              <component :is="focus.session.status === 'running' ? Pause : Play" :size="15" />
              {{ focus.session.status === "running" ? "暂停" : "继续" }}
            </button>
          </div>

          <SlideToConfirm ref="slideRef" :disabled="busy || (offline && !canOfflineFocus)" @confirm="finish" />

          <p class="focus-foot">
            已累计 {{ Math.round(focus.session.accumulated_seconds / 60) }} 分钟 · 目标
            {{ focus.session.target_minutes }} 分钟
          </p>
          <p class="focus-foot muted-dark">
            计时结束只是工具记录，不代表真实注意力；结束后会询问是否完成关联任务。
          </p>
        </div>
      </Transition>

      <!-- 结束后的任务确认：随阶段切换直接出现，不另起动画（R7 §31：一次只淡入一个新阶段） -->
      <div v-if="finished && !focus.breakActive" class="finish-card">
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
          <button
            v-if="finishedCompleted"
            class="btn btn-secondary btn-sm"
            type="button"
            data-testid="start-short-break-btn"
            @click="focus.startBreak('short')"
          >
            短休息 ({{ preferences.prefs.short_break_minutes }}m)
          </button>
          <button
            v-if="finishedCompleted"
            class="btn btn-secondary btn-sm"
            type="button"
            data-testid="start-long-break-btn"
            @click="focus.startBreak('long')"
          >
            长休息 ({{ preferences.prefs.long_break_minutes }}m)
          </button>
        </div>
      </div>

      <!-- 手动补记专注弹窗 -->
      <div v-if="manualOpen" class="manual-modal-backdrop" @click.self="manualOpen = false">
        <div class="manual-modal" data-testid="manual-focus-modal">
          <h2 class="manual-title">手动补记专注</h2>
          <p class="manual-hint">仅支持补记过去时段（1–180 分钟），不可与已有专注记录重叠。</p>
          <div class="manual-form">
            <label class="manual-field">
              <span>结束日期</span>
              <input v-model="manualDate" type="date" class="input" />
            </label>
            <label class="manual-field">
              <span>结束时刻</span>
              <input v-model="manualEndTime" type="time" class="input" />
            </label>
            <label class="manual-field">
              <span>专注时长（分钟，1–180）</span>
              <input v-model.number="manualDuration" type="number" min="1" max="180" step="1" class="input" />
            </label>
            <label class="manual-field">
              <span>关联任务（可选）</span>
              <select v-model="manualTaskId" class="select">
                <option :value="null">不关联具体任务</option>
                <option v-for="t in tasks" :key="t.id" :value="t.id">{{ t.title }}</option>
              </select>
            </label>
          </div>
          <div class="row" style="justify-content: flex-end; margin-top: 14px">
            <button class="btn btn-quiet btn-sm" type="button" @click="manualOpen = false">取消</button>
            <button
              class="btn btn-primary btn-sm"
              type="button"
              :disabled="manualSaving"
              data-testid="manual-focus-submit"
              @click="submitManualLog"
            >
              {{ manualSaving ? "保存中…" : "确认补记" }}
            </button>
          </div>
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
  border-radius: var(--r-lg);
  border: 1px solid var(--tile-line);
  background: var(--tile-well);
  color: var(--tile-ink2);
  font-size: 10.5px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

@media (hover: hover) and (pointer: fine) {
  .focus-exit:hover {
    border-color: var(--tile-ink3);
    color: var(--tile-ink);
  }
}

.focus-station {
  position: absolute;
  top: 32px;
  right: 30px;
  font-size: 8.5px;
  font-weight: 600;
  letter-spacing: 0.14em;
  color: var(--tile-ink3);
}

.focus-page {
  position: relative;
  /* R7：纯色深色瓦片，没有顶光与环境光 */
  background: var(--tile);
  color: var(--tile-ink);
  /* 瓦片在两套主题下都是深色：原生控件（步进箭头、选择弹层、日期面板）统一用深色配色 */
  color-scheme: dark;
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
  color: var(--tile-ink3);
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
  color: var(--tile-ink2);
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
  border: 1px solid var(--tile-line);
  background-color: var(--tile-well);
  color: var(--tile-ink);
  display: flex;
  flex-direction: column;
  gap: 4px;
  /* 预设卡不做位移：只过渡边线（R7 §26：选项 140 标准） */
  transition: border-color var(--dur-fast) var(--ease-standard);
}

@media (hover: hover) and (pointer: fine) {
  .preset-card:hover {
    border-color: var(--tile-ink3);
  }
}

.preset-card.active {
  border-color: var(--tile-ink);
  background-color: var(--tile-card);
}

.preset-num {
  font-size: 26px;
  font-weight: 600;
  line-height: 1;
}

.preset-unit {
  font-size: 12px;
  color: var(--tile-ink2);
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
  color: var(--tile-ink2);
}

/* 瓦片上的表单控件（关联任务、自定义时长、手动补记）：瓦片面 + 细线 + 瓦片墨色 */
.focus-page .input,
.focus-page .select {
  background: var(--tile-card);
  border-color: var(--tile-line);
  color: var(--tile-ink);
}

/* 下拉列表是浏览器弹层：跟随瓦片配色 */
.focus-page .select option {
  background-color: var(--tile-card);
  color: var(--tile-ink);
}

/* 浅色主题的 --ink 在瓦片上不可见：焦点环与表单焦点边线一律用瓦片墨色，立即出现 */
.focus-page :focus-visible,
.focus-page .slide-confirm:focus-visible {
  outline-color: var(--tile-ink);
}

.focus-page .input:focus,
.focus-page .select:focus {
  border-color: var(--tile-ink);
  box-shadow: 0 0 0 1px var(--tile-ink);
  transition: none;
}

@media (hover: hover) and (pointer: fine) {
  .focus-page .input:hover:not(:focus),
  .focus-page .select:hover:not(:focus) {
    border-color: var(--tile-ink3);
  }
}

/* base.css 在深色主题下会反相日期 / 时间图标；瓦片上图标已随 color-scheme 变浅，不再反相 */
:root[data-theme="dark"] .focus-page input[type="date"]::-webkit-calendar-picker-indicator,
:root[data-theme="dark"] .focus-page input[type="time"]::-webkit-calendar-picker-indicator {
  filter: none;
  opacity: 0.55;
}

.btn-lg {
  height: 42px;
  padding: 0 30px;
  font-size: 16px;
  margin-top: 10px;
}

/* 瓦片上的按钮与标签：两套主题下都用瓦片面 / 瓦片线 / 瓦片墨色，主按钮黑白反相 */
.focus-page .btn-primary {
  background: var(--tile-btn);
  border-color: var(--tile-btn);
  color: var(--tile-btn-ink);
}

.focus-page .btn-secondary {
  background: var(--tile-card);
  border-color: var(--tile-line);
  color: var(--tile-ink);
}

.focus-page .btn-quiet {
  color: var(--tile-ink2);
}

.focus-page .tag {
  background: var(--tile-well);
  border-color: var(--tile-line);
  color: var(--tile-ink2);
}

.focus-page .tag-warning {
  border-color: var(--tile-ink3);
  color: color-mix(in srgb, var(--warn) 55%, var(--tile-ink));
}

@media (hover: hover) and (pointer: fine) {
  .focus-page .btn-secondary:hover:not(:disabled) {
    border-color: var(--tile-ink3);
  }

  .focus-page .btn-quiet:hover:not(:disabled) {
    background-color: var(--tile-well);
    color: var(--tile-ink);
  }
}

.session-status {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--tile-ink2);
}

/* 状态点：只在暂停 / 继续时换底色（R7 §27：90 标准） */
.focus-page .dot {
  transition: background-color var(--dur-instant) var(--ease-standard);
}

/* 警示色在瓦片上的可读版本：浅色主题的 --warn(#8a5a00) 在瓦片上只有约 3.3:1，
   与瓦片墨色混合后两套主题都在 7:1 以上。不新增令牌。 */
.timer.is-warning,
.offline-note {
  color: color-mix(in srgb, var(--warn) 55%, var(--tile-ink));
}

.dot.paused {
  background: color-mix(in srgb, var(--warn) 55%, var(--tile-ink));
}

.timer {
  font-size: 88px;
  font-weight: 600;
  letter-spacing: 0.02em;
  line-height: 1;
  margin: 8px 0 0;
  font-variant-numeric: tabular-nums;
  /* 数字本身不动（tabular-nums 原地替换）；≤60s 直接换色，不补间（R7 §28） */
  color: var(--tile-ink);
}

.session-task {
  font-size: 17px;
  color: var(--tile-ink2);
}

.session-actions {
  display: flex;
  gap: 12px;
  margin-top: 12px;
}

.focus-foot {
  font-size: 12px;
  color: var(--tile-ink2);
}

.muted-dark {
  color: var(--tile-ink3);
  max-width: 420px;
}

.offline-note {
  font-size: 12px;
}

.finish-card {
  margin-top: 16px;
  background-color: var(--tile-card);
  border: 1px solid var(--tile-line);
  border-radius: var(--radius-lg);
  padding: 20px 24px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  align-items: center;
}

.finish-title {
  font-size: 15px;
  font-weight: 600;
}

.finish-text {
  font-size: 13px;
  color: var(--tile-ink2);
}

.custom-duration-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.custom-min-input {
  width: 110px;
  text-align: center;
}

.setup-secondary-actions {
  margin-top: 4px;
}

.presence-switch-card {
  width: 100%;
  max-width: 380px;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  text-align: left;
  padding: 10px 14px;
  border-radius: var(--radius-md);
  border: 1px solid var(--tile-line);
  background: var(--tile-well);
  cursor: pointer;
}

.presence-switch-input {
  margin-top: 2px;
  width: 16px;
  height: 16px;
  accent-color: var(--tile-btn);
  flex: 0 0 auto;
}

.presence-switch-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.presence-switch-title {
  font-size: 13px;
  font-weight: 500;
  color: var(--tile-ink);
}

.presence-switch-desc {
  font-size: 11px;
  line-height: 1.5;
  color: var(--tile-ink2);
}

.manual-modal-backdrop {
  position: fixed;
  inset: 0;
  background: var(--scrim);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 60;
  padding: 16px;
}

.manual-modal {
  width: 100%;
  max-width: 420px;
  background: var(--tile-card);
  color: var(--tile-ink);
  border: 1px solid var(--tile-line);
  border-radius: var(--radius-lg);
  padding: 20px 22px;
  text-align: left;
}

.manual-title {
  font-size: 17px;
  font-weight: 600;
  margin-bottom: 6px;
}

.manual-hint {
  font-size: 12px;
  color: var(--tile-ink2);
  margin-bottom: 14px;
}

.manual-form {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.manual-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--tile-ink2);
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
