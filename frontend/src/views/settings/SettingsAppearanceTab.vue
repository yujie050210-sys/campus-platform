<script setup lang="ts">
import { ref } from "vue";
import { ElMessage } from "element-plus";
import { Monitor, Moon, Sun } from "lucide-vue-next";
import { getAuthSessionGen } from "../../offline/network";
import { useAuth } from "../../stores/auth";
import { usePreferences } from "../../stores/preferences";
import { useTheme, type ThemeMode, type UiDensity } from "../../stores/theme";
import { useCampusPreferences } from "../../campus/preferences";
import { effectDisabled, setEffectDisabled, type Effect } from "./effects";

const auth = useAuth();
const preferences = usePreferences();
const prefs = useCampusPreferences();
const theme = useTheme();
const saving = ref(false);
const reduceMotion = ref(effectDisabled("motion"));
const transparencyOff = ref(effectDisabled("transparency"));
const modes = [
  { value: "system", label: "跟随系统", icon: Monitor },
  { value: "light", label: "浅色", icon: Sun },
  { value: "dark", label: "深色", icon: Moon },
] as const;

function toggle(key: Effect) {
  const flag = key === "motion" ? reduceMotion : transparencyOff;
  setEffectDisabled(key, !flag.value);
  flag.value = !flag.value;
}

async function save(patch: { theme_mode?: ThemeMode; ui_density?: UiDensity }) {
  if (!auth.user || saving.value) return;
  saving.value = true;
  const gen = getAuthSessionGen();
  try {
    const result = await preferences.updatePreferences(patch, {
      userId: auth.user.id, role: auth.user.role, authGen: gen,
    });
    if (gen !== getAuthSessionGen()) return;
    if (result.saved === "stale") ElMessage.warning("工作区暂不可用，未更改外观。");
    if (result.saved === "offline") ElMessage.success("已在本机保存，重新连接后将同步。");
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "外观偏好保存失败");
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <div class="settings-content">
    <section class="card settings-card">
      <h2 class="tagline">主题</h2>
      <div class="settings-preset-grid" role="group" aria-label="主题模式">
        <button v-for="mode in modes" :key="mode.value" type="button" class="theme-card"
          :class="{ 'is-active': theme.mode.value === mode.value }" :aria-pressed="theme.mode.value === mode.value"
          :disabled="saving" @click="save({ theme_mode: mode.value })">
          <component :is="mode.icon" :size="18" aria-hidden="true" />{{ mode.label }}
        </button>
      </div>
      <label class="preference-row">
        <span>紧凑布局<small>减小列表行距和内容间距。</small></span>
        <input type="checkbox" role="switch" :checked="theme.density.value === 'compact'" :disabled="saving"
          @change="save({ ui_density: theme.density.value === 'compact' ? 'comfortable' : 'compact' })" />
      </label>
    </section>
    <section class="card settings-card">
      <h2 class="tagline">显示与动效</h2>
      <div class="preference-list">
        <label class="preference-row">
          <span>玻璃强度</span>
          <input v-model.number="prefs.glass" :disabled="transparencyOff" type="range" min="0" max="100" />
          <output>{{ prefs.glass }}%</output>
        </label>
        <label class="preference-row"><span>降低透明度</span><input type="checkbox" role="switch" :checked="transparencyOff" @change="toggle('transparency')" /></label>
        <label class="preference-row"><span>增强对比度</span><input v-model="prefs.contrast" type="checkbox" role="switch" /></label>
        <label class="preference-row"><span>减少动效</span><input type="checkbox" role="switch" :checked="reduceMotion" @change="toggle('motion')" /></label>
      </div>
      <p class="caption">系统辅助功能开启时，优先遵循系统设置。</p>
    </section>
  </div>
</template>
