<script setup lang="ts">
import { ref } from "vue";
import { CalendarDays, BookOpen, GraduationCap, ChevronRight, RotateCcw } from "lucide-vue-next";
import { ElMessage, ElMessageBox } from "element-plus";
import { useAuth } from "../../stores/auth";
import { usePreferences } from "../../stores/preferences";
import { getAuthSessionGen } from "../../offline/network";
import { DEFAULT_USER_PREFERENCE_VALUES as defaults } from "../../offline/repository";
import { useCampusPreferences, resetCampusPreferences, modules } from "../../campus/preferences";
import { setEffectDisabled } from "./effects";

const auth = useAuth();
const prefs = useCampusPreferences();
const preferences = usePreferences();
const busy = ref(false);
const pages = { "/today": "今日", "/campus": "校园", "/timetable": "课表", "/plans": "学习计划", "/library": "知识库", "/assistant": "助手", "/insights": "记录" };

const imports = [
  { title: "导入课表", to: "/timetable?import=schedule", icon: CalendarDays },
  { title: "导入成绩", to: "/timetable?import=grades", icon: GraduationCap },
  { title: "添加资料", to: "/library?upload=1", icon: BookOpen },
];

async function reset() {
  const gen = getAuthSessionGen();
  const owner = auth.user;
  if (busy.value || !owner) return;
  try {
    await ElMessageBox.confirm(
      "将恢复启动页、今日模块、地图显示、外观、专注、提醒和问答范围的默认值。学期与作息、课程、成绩、资料、学习记录、收藏、最近浏览和模型配置都会保留。",
      "恢复默认偏好？", { confirmButtonText: "恢复默认", cancelButtonText: "取消", type: "warning" },
    );
  } catch { return; }
  if (gen !== getAuthSessionGen() || auth.user?.id !== owner.id) return;
  busy.value = true;
  try {
    const result = await preferences.updatePreferences({
      theme_mode: defaults.theme_mode, ui_density: defaults.ui_density,
      weekly_focus_target_minutes: defaults.weekly_focus_target_minutes,
      pomodoro_minutes: defaults.pomodoro_minutes,
      short_break_minutes: defaults.short_break_minutes, long_break_minutes: defaults.long_break_minutes,
      auto_start_break: defaults.auto_start_break, sound_enabled: defaults.sound_enabled,
      default_task_minutes: defaults.default_task_minutes,
      conflict_alert_enabled: defaults.conflict_alert_enabled,
      notify_before_class_minutes: defaults.notify_before_class_minutes,
      notify_ddl_enabled: defaults.notify_ddl_enabled,
      default_rag_scope: defaults.default_rag_scope,
    }, { userId: owner.id, role: owner.role, authGen: gen });
    if (gen !== getAuthSessionGen() || auth.user?.id !== owner.id) return;
    if (result.saved === "stale") {
      ElMessage.warning("未能恢复偏好，请重新连接当前工作区。");
      return;
    }
    resetCampusPreferences();
    setEffectDisabled("motion", false);
    setEffectDisabled("transparency", false);
    ElMessage.success(result.saved === "offline" ? "已在本机恢复默认偏好，重新连接后将同步。" : "已恢复默认偏好");
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "恢复默认偏好失败");
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="settings-content">
    <section class="card settings-card">
      <div class="row-between">
        <h2 class="tagline">导入与添加</h2>
        <RouterLink class="text-link" to="/onboarding">使用指南</RouterLink>
      </div>
      <div class="preference-list">
        <RouterLink v-for="item in imports" :key="item.to" class="preference-row" :to="item.to">
          <component :is="item.icon" :size="18" aria-hidden="true" />
          <span>{{ item.title }}</span>
          <ChevronRight :size="16" aria-hidden="true" />
        </RouterLink>
      </div>
    </section>
    <section class="card settings-card">
      <h2 class="tagline">启动与首页</h2>
      <div class="preference-list">
        <label class="preference-row">
          <span>启动时打开</span>
          <select class="input" v-model="prefs.start">
            <option v-for="(label, path) in pages" :key="path" :value="path">{{ label }}</option>
          </select>
        </label>
        <label v-for="name in modules" :key="name" class="preference-row">
          <span>今日显示{{ name }}</span>
          <input type="checkbox" role="switch" v-model="prefs.modules" :value="name" />
        </label>
      </div>
    </section>
    <section class="card settings-card">
      <div class="preference-row">
        <span>恢复默认偏好<small>保留课程、资料、收藏和学习记录。</small></span>
        <button class="btn btn-secondary" type="button" @click="reset" :disabled="busy || !auth.user">
          <RotateCcw :size="14" aria-hidden="true" />{{ busy ? "恢复中…" : "恢复默认" }}
        </button>
      </div>
    </section>
  </div>
</template>
