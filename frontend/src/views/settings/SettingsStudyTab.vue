<script setup lang="ts">
import { ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { getAuthSessionGen } from "../../offline/network";
import { useAuth } from "../../stores/auth";
import { usePreferences } from "../../stores/preferences";

const auth = useAuth();
const preferences = usePreferences();

const weeklyTarget = ref(preferences.prefs.weekly_focus_target_minutes);
const pomodoroMin = ref(preferences.prefs.pomodoro_minutes);
const shortBreakMin = ref(preferences.prefs.short_break_minutes);
const longBreakMin = ref(preferences.prefs.long_break_minutes);
const autoStartBreak = ref(preferences.prefs.auto_start_break);
const soundEnabled = ref(preferences.prefs.sound_enabled);
const defaultTaskMin = ref(preferences.prefs.default_task_minutes);
const conflictAlert = ref(preferences.prefs.conflict_alert_enabled);
const notifyBeforeClass = ref(preferences.prefs.notify_before_class_minutes);
const notifyDdl = ref(preferences.prefs.notify_ddl_enabled);
const saving = ref(false);

const TARGET_PRESETS = [150, 300, 600, 900];

watch(
  () => preferences.prefs,
  (next) => {
    weeklyTarget.value = next.weekly_focus_target_minutes;
    pomodoroMin.value = next.pomodoro_minutes;
    shortBreakMin.value = next.short_break_minutes;
    longBreakMin.value = next.long_break_minutes;
    autoStartBreak.value = next.auto_start_break;
    soundEnabled.value = next.sound_enabled;
    defaultTaskMin.value = next.default_task_minutes;
    conflictAlert.value = next.conflict_alert_enabled;
    notifyBeforeClass.value = next.notify_before_class_minutes;
    notifyDdl.value = next.notify_ddl_enabled;
  },
  { deep: true },
);

function parseStrictInt(raw: unknown, min: number, max: number): number | null {
  if (raw === "" || raw === null || raw === undefined) return null;
  if (typeof raw === "string" && raw.trim() === "") return null;
  const n = Number(raw);
  if (!Number.isInteger(n) || n < min || n > max) return null;
  return n;
}

async function save() {
  if (!auth.user) return;
  const target = parseStrictInt(weeklyTarget.value, 1, 10080);
  if (target == null) {
    ElMessage.warning("每周专注目标必须为 1–10080 分钟的整数");
    return;
  }
  const pomodoro = parseStrictInt(pomodoroMin.value, 1, 1440);
  if (pomodoro == null) {
    ElMessage.warning("单次番茄钟必须为 1–1440 分钟的整数");
    return;
  }
  const shortBreak = parseStrictInt(shortBreakMin.value, 1, 1440);
  if (shortBreak == null) {
    ElMessage.warning("短休息时长必须为 1–1440 分钟的整数");
    return;
  }
  const longBreak = parseStrictInt(longBreakMin.value, 1, 1440);
  if (longBreak == null) {
    ElMessage.warning("长休息时长必须为 1–1440 分钟的整数");
    return;
  }
  const defaultTask = parseStrictInt(defaultTaskMin.value, 1, 1440);
  if (defaultTask == null) {
    ElMessage.warning("默认任务时长必须为 1–1440 分钟的整数");
    return;
  }
  const notifyBefore = parseStrictInt(notifyBeforeClass.value, 0, 120);
  if (notifyBefore == null) {
    ElMessage.warning("课前提醒提前量必须为 0–120 分钟的整数");
    return;
  }

  saving.value = true;
  try {
    const res = await preferences.updatePreferences(
      {
        weekly_focus_target_minutes: target,
        pomodoro_minutes: pomodoro,
        short_break_minutes: shortBreak,
        long_break_minutes: longBreak,
        auto_start_break: Boolean(autoStartBreak.value),
        sound_enabled: Boolean(soundEnabled.value),
        default_task_minutes: defaultTask,
        conflict_alert_enabled: Boolean(conflictAlert.value),
        notify_before_class_minutes: notifyBefore,
        notify_ddl_enabled: Boolean(notifyDdl.value),
      },
      {
        userId: auth.user.id,
        role: auth.user.role,
        authGen: getAuthSessionGen(),
      },
    );
    if (res.saved === "online") {
      ElMessage.success("学习与提醒设置已保存");
    } else if (res.saved === "offline") {
      ElMessage.success("已保存到本地离线库，联网后自动同步");
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "保存失败");
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <section class="card settings-card">
    <header class="row-between">
      <div>
        <h2 class="tagline">学习目标、专注计时与提醒</h2>
        <p class="caption">每周专注目标会同步体现在侧栏进度条与「今日学习」周里程指标中。</p>
      </div>
    </header>

    <form class="form-grid" @submit.prevent="save">
      <div class="field">
        <span>每周专注目标（分钟）</span>
        <div class="row">
          <input
            v-model.number="weeklyTarget"
            class="input"
            type="number"
            min="1"
            max="10080"
            style="max-width: 180px;"
          />
          <button
            v-for="preset in TARGET_PRESETS"
            :key="preset"
            type="button"
            class="notif-tab"
            :class="{ 'is-active': weeklyTarget === preset }"
            @click="weeklyTarget = preset"
          >
            {{ preset }} 分钟（{{ (preset / 60).toFixed(1) }}h）
          </button>
        </div>
      </div>

      <div class="settings-grid-2">
        <label class="field">
          <span>单次番茄钟（分钟）</span>
          <input v-model.number="pomodoroMin" class="input" type="number" min="1" max="1440" />
        </label>
        <label class="field">
          <span>默认任务时长（分钟）</span>
          <input v-model.number="defaultTaskMin" class="input" type="number" min="1" max="1440" />
        </label>
        <label class="field">
          <span>短休息时长（分钟）</span>
          <input v-model.number="shortBreakMin" class="input" type="number" min="1" max="1440" />
        </label>
        <label class="field">
          <span>长休息时长（分钟）</span>
          <input v-model.number="longBreakMin" class="input" type="number" min="1" max="1440" />
        </label>
        <label class="field">
          <span>课前提醒提前量（分钟，0 表示关闭）</span>
          <input v-model.number="notifyBeforeClass" class="input" type="number" min="0" max="120" />
        </label>
      </div>

      <div class="settings-switches">
        <label class="checkline">
          <input v-model="autoStartBreak" type="checkbox" />
          专注结束后自动进入休息倒计时
        </label>
        <label class="checkline">
          <input v-model="soundEnabled" type="checkbox" />
          开启专注提示音
        </label>
        <label class="checkline">
          <input v-model="conflictAlert" type="checkbox" />
          日程时间冲突时弹出提醒
        </label>
        <label class="checkline">
          <input v-model="notifyDdl" type="checkbox" />
          接收任务 DDL 临近站内通知
        </label>
      </div>

      <div class="row">
        <button class="btn btn-primary" type="submit" :disabled="saving">
          {{ saving ? "保存中…" : "保存学习偏好" }}
        </button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.settings-switches {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
</style>
