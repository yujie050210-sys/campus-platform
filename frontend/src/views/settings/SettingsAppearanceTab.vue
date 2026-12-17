<script setup lang="ts">
import { ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { Check, Monitor, Moon, Sun } from "lucide-vue-next";
import { getAuthSessionGen } from "../../offline/network";
import { useAuth } from "../../stores/auth";
import { usePreferences } from "../../stores/preferences";
import { useTheme, type ThemeMode, type UiDensity } from "../../stores/theme";

const auth = useAuth();
const preferences = usePreferences();
const theme = useTheme();

const themeMode = ref<ThemeMode>(theme.mode.value);
const uiDensity = ref<UiDensity>(theme.density.value);
const reduceMotion = ref(
  typeof localStorage !== "undefined" && localStorage.getItem("motion") === "off",
);
const transparencyOff = ref(
  typeof localStorage !== "undefined" && localStorage.getItem("transparency") === "off",
);
const notifyBeforeClass = ref(preferences.prefs.notify_before_class_minutes);
const notifyDdl = ref(preferences.prefs.notify_ddl_enabled);
const saving = ref(false);

watch(
  () => [
    preferences.prefs.theme_mode,
    preferences.prefs.ui_density,
    preferences.prefs.notify_before_class_minutes,
    preferences.prefs.notify_ddl_enabled,
  ] as const,
  ([nextTheme, nextDensity, nextBeforeClass, nextDdl]) => {
    themeMode.value = nextTheme;
    uiDensity.value = nextDensity;
    notifyBeforeClass.value = nextBeforeClass;
    notifyDdl.value = nextDdl;
  },
);

async function chooseTheme(next: ThemeMode) {
  themeMode.value = next;
  theme.setTheme(next);
  await persistAppearance({ theme_mode: next });
}

async function chooseDensity(next: UiDensity) {
  uiDensity.value = next;
  theme.setDensity(next);
  await persistAppearance({ ui_density: next });
}

function toggleReduceMotion() {
  reduceMotion.value = !reduceMotion.value;
  if (typeof localStorage !== "undefined") {
    if (reduceMotion.value) localStorage.setItem("motion", "off");
    else localStorage.removeItem("motion");
  }
  if (typeof document !== "undefined") {
    if (reduceMotion.value) document.documentElement.dataset.motion = "off";
    else delete document.documentElement.dataset.motion;
  }
  ElMessage.success(reduceMotion.value ? "已减弱界面动效" : "已恢复默认界面动效");
}

function toggleTransparency() {
  transparencyOff.value = !transparencyOff.value;
  if (typeof localStorage !== "undefined") {
    if (transparencyOff.value) localStorage.setItem("transparency", "off");
    else localStorage.removeItem("transparency");
  }
  if (typeof document !== "undefined") {
    if (transparencyOff.value) document.documentElement.dataset.transparency = "off";
    else delete document.documentElement.dataset.transparency;
  }
  ElMessage.success(transparencyOff.value ? "已关闭透明效果" : "已恢复默认外观");
}

async function saveReminders() {
  const raw = notifyBeforeClass.value as unknown;
  const parsed =
    raw === "" || raw === null || raw === undefined || (typeof raw === "string" && raw.trim() === "")
      ? Number.NaN
      : Number(raw);
  if (!Number.isInteger(parsed) || parsed < 0 || parsed > 120) {
    ElMessage.warning("课前提醒分钟数需为 0–120 之间的整数");
    return;
  }
  await persistAppearance({
    notify_before_class_minutes: parsed,
    notify_ddl_enabled: Boolean(notifyDdl.value),
  });
}

async function persistAppearance(patch: {
  theme_mode?: ThemeMode;
  ui_density?: UiDensity;
  notify_before_class_minutes?: number;
  notify_ddl_enabled?: boolean;
}) {
  if (!auth.user) return;
  saving.value = true;
  try {
    const res = await preferences.updatePreferences(patch, {
      userId: auth.user.id,
      role: auth.user.role,
      authGen: getAuthSessionGen(),
    });
    if (res.saved === "online") {
      ElMessage.success("外观偏好已保存");
    } else if (res.saved === "offline") {
      ElMessage.success("外观偏好已应用并将在联网后同步");
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "外观偏好保存失败");
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <div class="settings-content">
    <section class="card settings-card">
      <header class="row-between">
        <div>
          <h2 class="tagline">主题配色</h2>
          <p class="caption">支持跟随系统、亮色与暗色；退出登录后登录页将保留同一视觉主题。</p>
        </div>
        <span class="tag tag-blue">
          {{ themeMode === "system" ? "跟随系统" : themeMode === "dark" ? "暗色" : "亮色" }}
        </span>
      </header>

      <div class="settings-preset-grid" role="radiogroup" aria-label="主题模式">
        <button
          type="button"
          class="theme-card"
          :class="{ 'is-active': themeMode === 'system' }"
          role="radio"
          :aria-checked="themeMode === 'system'"
          @click="chooseTheme('system')"
        >
          <span class="theme-text">
            <strong>跟随系统</strong>
            <small>自动匹配操作系统明暗偏好</small>
          </span>
          <Check v-if="themeMode === 'system'" :size="14" class="theme-check" />
          <Monitor v-else :size="14" class="theme-icon" />
        </button>

        <button
          type="button"
          class="theme-card"
          :class="{ 'is-active': themeMode === 'light' }"
          role="radio"
          :aria-checked="themeMode === 'light'"
          @click="chooseTheme('light')"
        >
          <span class="theme-text">
            <strong>亮色</strong>
            <small>浅灰白 · MAGPIE LIGHT</small>
          </span>
          <Check v-if="themeMode === 'light'" :size="14" class="theme-check" />
          <Sun v-else :size="14" class="theme-icon" />
        </button>

        <button
          type="button"
          class="theme-card"
          :class="{ 'is-active': themeMode === 'dark' }"
          role="radio"
          :aria-checked="themeMode === 'dark'"
          @click="chooseTheme('dark')"
        >
          <span class="theme-text">
            <strong>暗色</strong>
            <small>炭黑 · MAGPIE DARK</small>
          </span>
          <Check v-if="themeMode === 'dark'" :size="14" class="theme-check" />
          <Moon v-else :size="14" class="theme-icon" />
        </button>
      </div>
    </section>

    <section class="card settings-card">
      <header class="row-between">
        <div>
          <h2 class="tagline">信息密度</h2>
          <p class="caption">调整导航项高度、卡片内边距与列表行距。</p>
        </div>
        <span class="tag tag-blue">{{ uiDensity === "compact" ? "紧凑" : "标准" }}</span>
      </header>

      <div class="theme-grid" role="radiogroup" aria-label="界面密度">
        <button
          type="button"
          class="theme-card"
          :class="{ 'is-active': uiDensity === 'comfortable' }"
          role="radio"
          :aria-checked="uiDensity === 'comfortable'"
          @click="chooseDensity('comfortable')"
        >
          <span class="theme-text">
            <strong>标准留白</strong>
            <small>默认舒适阅读间距</small>
          </span>
        </button>
        <button
          type="button"
          class="theme-card"
          :class="{ 'is-active': uiDensity === 'compact' }"
          role="radio"
          :aria-checked="uiDensity === 'compact'"
          @click="chooseDensity('compact')"
        >
          <span class="theme-text">
            <strong>紧凑排布</strong>
            <small>同屏展示更多任务与数据行</small>
          </span>
        </button>
      </div>

      <label class="checkline" style="margin-top: 6px;">
        <input type="checkbox" :checked="reduceMotion" @change="toggleReduceMotion" />
        减弱本机界面动效（写入本机偏好，离线生效）
      </label>
      <label class="checkline">
        <input type="checkbox" :checked="transparencyOff" @change="toggleTransparency" />
        关闭透明效果（当前界面全部为实底，此开关仅保留兼容，不改变外观；写入本机偏好）
      </label>
    </section>

    <section class="card settings-card">
      <header class="row-between">
        <div>
          <h2 class="tagline">站内提醒偏好</h2>
          <p class="caption">控制课前提醒提前量与 DDL 截止通知。</p>
        </div>
      </header>

      <div class="settings-grid-2">
        <label class="field">
          <span>课前提醒提前量（分钟，0 为关闭）</span>
          <input v-model.number="notifyBeforeClass" class="input" type="number" min="0" max="120" />
        </label>
      </div>

      <label class="checkline">
        <input v-model="notifyDdl" type="checkbox" />
        开启任务与截止日期（DDL）站内通知
      </label>

      <div class="row">
        <button type="button" class="btn btn-primary" :disabled="saving" @click="saveReminders">
          保存提醒设置
        </button>
      </div>
    </section>
  </div>
</template>
