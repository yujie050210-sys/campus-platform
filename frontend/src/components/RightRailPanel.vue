<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  ArrowRight,
  BookOpen,
  CalendarClock,
  FileText,
  Play,
  RotateCcw,
  Timer,
  Upload,
} from "lucide-vue-next";
import { ApiError, formatDate } from "../api/client";
import type { LibraryDocument } from "../api/types";
import { useAuth } from "../stores/auth";
import { useFocus } from "../stores/focus";
import { usePreferences } from "../stores/preferences";
import type { TimelineCourseBlock } from "../utils/timeline";

const props = defineProps<{
  nextCourse: TimelineCourseBlock | null;
  recentDocs: LibraryDocument[];
  weekMinutes: number;
  inDrawer?: boolean;
}>();

const emit = defineEmits<{
  (e: "open-profile"): void;
  (e: "navigate"): void;
}>();

const auth = useAuth();
const focus = useFocus();
const preferences = usePreferences();
const router = useRouter();

const resettingDemo = ref(false);

const userInitial = computed(() => (auth.user?.display_name || "同").slice(0, 1));
const profileMeta = computed(() => {
  const parts = [auth.user?.department, auth.user?.grade].filter(Boolean);
  return parts.length ? parts.join(" · ") : "点击补充院系与年级";
});

const latestDoc = computed(() => props.recentDocs[0] ?? null);
const weekTargetMin = computed(() => preferences.weeklyTargetMinutes);
const weekPct = computed(() =>
  Math.min(100, Math.round((props.weekMinutes / Math.max(1, weekTargetMin.value)) * 100)),
);

// 实时专注计时环参数
const RING_R = 26;
const RING_C = 2 * Math.PI * RING_R;
const focusProgress = computed(() => {
  if (!focus.session || !focus.isActive) return 0;
  const totalSec = Math.max(1, (focus.session.target_minutes || 25) * 60);
  const doneSec = Math.max(0, totalSec - focus.remainingSeconds);
  return Math.min(1, Math.max(0, doneSec / totalSec));
});
const ringOffset = computed(() => RING_C * (1 - focusProgress.value));

/** 28：最后一分钟只补一次静态文字提示（不换色、不补间）。 */
const lastMinute = computed(
  () =>
    focus.session?.status === "running" &&
    focus.remainingSeconds > 0 &&
    focus.remainingSeconds <= 60,
);

const focusClockText = computed(() => {
  if (focus.isActive) return focus.remainingLabel;
  const mins = preferences.prefs.pomodoro_minutes || 25;
  return `${String(mins).padStart(2, "0")}:00`;
});

const focusCaption = computed(() => {
  if (!focus.isActive) return "开启一轮无打扰专注";
  const base =
    focus.session?.task?.title ||
    (focus.session?.status === "paused" ? "已暂停" : "专注进行中");
  return lastMinute.value ? `${base} · 最后一分钟` : base;
});

/**
 * 07：周目标条。首次、跨周、换目标时直达；仅同周同目标且分钟数变化时从旧比例补间（200ms）。
 * 比例用 scaleX 表示，轨道定宽、左端为原点。
 */
const goalRatio = ref(0);
const goalTween = ref(false);
let goalKey: string | null = null;
watch(
  [weekPct, weekTargetMin, () => preferences.weekInfo.label] as const,
  ([pct, target, week]) => {
    const key = `${week}|${target}`;
    goalTween.value = goalKey !== null && key === goalKey;
    goalKey = key;
    goalRatio.value = pct / 100;
  },
  { immediate: true },
);

function navigateTo(path: string) {
  emit("navigate");
  void router.push(path);
}

async function handleResetDemo() {
  if (!auth.canDemoReset || resettingDemo.value) return;
  try {
    await ElMessageBox.confirm(
      "重置示例库将清除当前示例修改、推进工作区代次并恢复初始合成语料与学习记录（不会影响个人库）。是否继续？",
      "重置示例工作区",
      {
        confirmButtonText: "确认重置",
        cancelButtonText: "取消",
        type: "warning",
      },
    );
  } catch {
    return;
  }

  resettingDemo.value = true;
  try {
    const res = await auth.resetDemoWorkspace();
    ElMessage.success(
      res.replayed
        ? `示例库重置已完成（幂等回放 · 代次 v${res.generation}）`
        : `示例库已重置（代次 v${res.generation}）`,
    );
    emit("navigate");
  } catch (err) {
    if (err instanceof ApiError && err.code === "WORKSPACE_BUSY") {
      ElMessage.warning("示例库当前有写入或构建任务进行中，请稍后再次点击「重置示例」（将沿用同幂等键重试）");
    } else {
      ElMessage.error(err instanceof Error ? err.message : "重置示例失败，请稍后重试");
    }
  } finally {
    resettingDemo.value = false;
  }
}
</script>

<template>
  <div class="right-rail" :class="{ 'right-rail--drawer': inDrawer }" data-testid="right-rail-panel">
    <!-- 1. 头像与本地画像入口 -->
    <section class="rr-panel">
      <button
        type="button"
        class="rr-me"
        aria-label="打开本地画像编辑"
        data-testid="rail-profile-trigger"
        @click="emit('open-profile')"
      >
        <span class="rr-avatar">{{ userInitial }}</span>
        <span class="rr-me__body">
          <span class="rr-me__top">
            <strong class="rr-me__name">{{ auth.user?.display_name || "本地同学" }}</strong>
            <span v-if="auth.isDemo" class="rr-demo-pill" data-testid="rail-demo-badge">示例库</span>
          </span>
          <span class="rr-me__meta">{{ profileMeta }}</span>
          <span class="rr-me__school">{{ auth.school }}</span>
        </span>
      </button>
    </section>

    <!-- 2. 下节课（无课换最近阅读，空库放上传按钮，右下角溢出构图） -->
    <section class="rr-next" data-testid="rail-next-card">
      <template v-if="nextCourse">
        <div class="rr-next__eyebrow">
          <CalendarClock :size="13" />
          <span>下节课</span>
        </div>
        <h3 class="rr-next__title">{{ nextCourse.course_name }}</h3>
        <p class="rr-next__meta">
          <template v-if="nextCourse.startTime && nextCourse.endTime">
            {{ nextCourse.startTime }}–{{ nextCourse.endTime }}
          </template>
          <template v-else>{{ nextCourse.sectionLabel }}</template>
          <template v-if="nextCourse.location"> · {{ nextCourse.location }}</template>
        </p>
        <button type="button" class="rr-next__link" @click="navigateTo('/timetable')">
          查看课表 <ArrowRight :size="12" />
        </button>
        <div class="rr-next__overflow" aria-hidden="true">
          <span class="num">{{ nextCourse.startTime || nextCourse.sectionLabel }}</span>
        </div>
      </template>

      <template v-else-if="latestDoc">
        <div class="rr-next__eyebrow">
          <BookOpen :size="13" />
          <span>最近阅读</span>
        </div>
        <h3 class="rr-next__title">{{ latestDoc.title }}</h3>
        <p class="rr-next__meta">
          {{ latestDoc.category }} · {{ latestDoc.scope === "campus" ? "校园资料" : "个人资料" }}
        </p>
        <button type="button" class="rr-next__link" @click="navigateTo(`/library/${latestDoc.id}`)">
          继续阅读 <ArrowRight :size="12" />
        </button>
        <div class="rr-next__overflow" aria-hidden="true">
          <FileText :size="18" />
        </div>
      </template>

      <template v-else>
        <div class="rr-next__eyebrow">
          <Upload :size="13" />
          <span>开始建库</span>
        </div>
        <h3 class="rr-next__title">还没有课表与资料</h3>
        <p class="rr-next__meta">上传第一份讲义或校规文档，立刻体验引用追溯问答。</p>
        <button
          type="button"
          class="btn btn-primary btn-sm rr-next__btn"
          data-testid="rail-empty-upload-btn"
          @click="navigateTo('/library')"
        >
          <Upload :size="12" /> 上传资料
        </button>
        <div class="rr-next__overflow" aria-hidden="true">
          <Upload :size="18" />
        </div>
      </template>
    </section>

    <!-- 3. 专注卡（深色瓦片 + 实时计时环 + 本周专注目标） -->
    <section class="rr-focus" data-testid="rail-focus-card">
      <div class="rr-focus__head">
        <span class="rr-focus__label">
          <Timer :size="13" />
          <span>{{ focus.isActive ? "正在专注" : "专注计时" }}</span>
        </span>
        <button
          type="button"
          class="rr-focus__go"
          aria-label="进入专注模式"
          @click="navigateTo('/focus')"
        >
          <Play :size="12" /> {{ focus.isActive ? "返回" : "开始" }}
        </button>
      </div>

      <div class="rr-focus__main">
        <div class="rr-ring" aria-hidden="true">
          <svg viewBox="0 0 64 64" width="64" height="64">
            <circle cx="32" cy="32" :r="RING_R" fill="none" style="stroke: var(--tile-line)" stroke-width="5" />
            <circle
              cx="32"
              cy="32"
              :r="RING_R"
              fill="none"
              style="stroke: var(--tile-ink)"
              stroke-width="5"
              stroke-linecap="round"
              :stroke-dasharray="RING_C"
              :stroke-dashoffset="ringOffset"
              transform="rotate(-90 32 32)"
            />
          </svg>
          <span class="rr-ring__pct num">{{ Math.round(focusProgress * 100) }}%</span>
        </div>
        <div class="rr-focus__info">
          <strong class="rr-focus__clock num">{{ focusClockText }}</strong>
          <span class="rr-focus__sub">{{ focusCaption }}</span>
        </div>
      </div>

      <RouterLink class="rr-goal" to="/settings/study" @click="emit('navigate')">
        <div class="rr-goal__row">
          <span>本周专注目标</span>
          <span class="num">{{ weekMinutes }} / {{ weekTargetMin }} 分钟</span>
        </div>
        <div class="rr-goal__track">
          <span
            class="rr-goal__fill"
            :class="{ 'is-tween': goalTween }"
            :style="{ transform: `scaleX(${goalRatio})` }"
          />
        </div>
      </RouterLink>
    </section>

    <!-- 4. 资料更新 -->
    <section class="rr-panel rr-updates" data-testid="rail-doc-updates">
      <header class="rr-panel__head">
        <span>资料更新</span>
        <RouterLink class="text-link" to="/library" @click="emit('navigate')">全部</RouterLink>
      </header>
      <ul v-if="recentDocs.length" class="rr-doc-list">
        <li v-for="doc in recentDocs.slice(0, 3)" :key="doc.id">
          <button type="button" class="rr-doc-row" @click="navigateTo(`/library/${doc.id}`)">
            <span class="rr-doc-row__icon"><FileText :size="13" /></span>
            <span class="rr-doc-row__text">
              <strong class="rr-doc-row__title">{{ doc.title }}</strong>
              <span class="rr-doc-row__meta">
                {{ doc.latest_version ? `v${doc.latest_version.version_no}` : "文档" }} ·
                {{ formatDate(doc.latest_version?.created_at || doc.created_at) }}
              </span>
            </span>
          </button>
        </li>
      </ul>
      <p v-else class="rr-empty-note">暂无资料更新，可前往知识库上传或查看治理队列。</p>

      <div v-if="auth.canDemoReset" class="rr-demo-actions">
        <button
          type="button"
          class="btn btn-quiet btn-sm rr-demo-reset"
          :disabled="resettingDemo"
          data-testid="demo-reset-btn"
          @click="handleResetDemo"
        >
          <RotateCcw :size="12" />
          {{ resettingDemo ? "重置中…" : "重置示例" }}
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.right-rail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
  height: 100%;
  overflow-y: auto;
  padding: 12px;
}

.right-rail--drawer {
  padding: 0;
}

.rr-panel {
  border-radius: var(--r-lg);
  background: var(--well);
  border: 1px solid var(--well-line);
  padding: 14px;
}

.rr-panel__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12.5px;
  font-weight: 650;
  color: var(--ink-2);
  margin-bottom: 10px;
}

.rr-me {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 11px;
  text-align: left;
  background: transparent;
  border: 0;
  padding: 2px;
  border-radius: var(--r-md);
  transition: background-color var(--dur-fast) var(--ease-standard);
}

@media (hover: hover) and (pointer: fine) {
  .rr-me:hover {
    background: var(--card);
  }
}

.rr-avatar {
  width: 44px;
  height: 44px;
  flex: none;
  border-radius: 50%;
  display: grid;
  place-items: center;
  font-size: 17px;
  font-weight: 700;
  color: var(--btn-ink);
  background: var(--btn);
}

.rr-me__body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.rr-me__top {
  display: flex;
  align-items: center;
  gap: 6px;
}

.rr-me__name {
  font-size: 14.5px;
  font-weight: 650;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rr-demo-pill {
  flex: none;
  padding: 1px 7px;
  border-radius: var(--r-pill);
  background: var(--bg2);
  color: var(--ink-2);
  border: 1px solid var(--line);
  font-size: 10.5px;
  font-weight: 600;
}

.rr-me__meta {
  font-size: 12px;
  color: var(--ink-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rr-me__school {
  font-size: 11px;
  color: var(--ink-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 下节课 / 最近阅读 / 空库上传：白卡 + 1px 细线，右下角一个实底角标 */
.rr-next {
  position: relative;
  overflow: hidden;
  border-radius: var(--r-lg);
  padding: 15px 15px 14px;
  background: var(--card);
  border: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.rr-next__eyebrow {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--ink-3);
}

.rr-next__title {
  font-size: 15px;
  font-weight: 650;
  color: var(--ink);
  line-height: 1.35;
  padding-right: 48px;
}

.rr-next__meta {
  font-size: 12px;
  color: var(--ink-3);
  line-height: 1.45;
  padding-right: 44px;
}

.rr-next__link {
  margin-top: 4px;
  align-self: flex-start;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-2);
  background: transparent;
  border: 0;
  padding: 0;
  transition: color var(--dur-fast) var(--ease-standard);
}

@media (hover: hover) and (pointer: fine) {
  .rr-next__link:hover {
    color: var(--ink);
  }
}

.rr-next__btn {
  margin-top: 6px;
  align-self: flex-start;
}

.rr-next__overflow {
  position: absolute;
  right: 0;
  bottom: 0;
  min-width: 68px;
  height: 40px;
  padding: 0 12px;
  border-top: 1px solid var(--line);
  border-left: 1px solid var(--line);
  border-radius: var(--r-md) 0 0 0;
  background: var(--bg2);
  color: var(--ink-3);
  display: grid;
  place-items: center;
  font-size: 12px;
  font-weight: 650;
  pointer-events: none;
}

/* 专注卡：深色瓦片（两套主题下都是深色）+ 实时计时环 */
.rr-focus {
  border-radius: var(--r-lg);
  padding: 15px;
  background: var(--tile);
  color: var(--tile-ink);
  border: 1px solid var(--tile-line);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

/* 深色面上的焦点环用瓦片墨色，保证对比 */
.rr-focus :focus-visible {
  outline-color: var(--tile-ink);
}

.rr-focus__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.rr-focus__label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--tile-ink2);
}

.rr-focus__go {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 11px;
  border-radius: var(--r-pill);
  border: 1px solid var(--tile-btn);
  background: var(--tile-btn);
  color: var(--tile-btn-ink);
  font-size: 11.5px;
  font-weight: 600;
  transition: opacity var(--dur-fast) var(--ease-standard);
}

@media (hover: hover) and (pointer: fine) {
  .rr-focus__go:hover {
    opacity: 0.88;
  }
}

.rr-focus__main {
  display: flex;
  align-items: center;
  gap: 12px;
}

.rr-ring {
  position: relative;
  width: 64px;
  height: 64px;
  flex: none;
  display: grid;
  place-items: center;
}

.rr-ring__pct {
  position: absolute;
  font-size: 11.5px;
  font-weight: 650;
  color: var(--tile-ink2);
}

.rr-focus__info {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.rr-focus__clock {
  font-size: 26px;
  font-weight: 700;
  line-height: 1.1;
  color: var(--tile-ink);
}

.rr-focus__sub {
  font-size: 11.5px;
  color: var(--tile-ink2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rr-goal {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 10px;
  border-top: 1px solid var(--tile-line);
  color: var(--tile-ink2);
}

.rr-goal__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11.5px;
}

.rr-goal__track {
  height: 5px;
  border-radius: 99px;
  background: var(--tile-line);
  overflow: hidden;
}

/* 比例以 scaleX 表示：定宽轨道、左端原点；只有同周同目标的真实变化才补间 */
.rr-goal__fill {
  display: block;
  height: 100%;
  background: var(--tile-ink);
  transform-origin: left center;
}

.rr-goal__fill.is-tween {
  transition: transform var(--dur-base) var(--ease-standard);
}

/* 资料更新 */
.rr-updates {
  flex: 1;
  display: flex;
  flex-direction: column;
}

.rr-doc-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.rr-doc-row {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 7px 8px;
  border-radius: var(--r-sm);
  border: 0;
  background: transparent;
  text-align: left;
  transition: background-color var(--dur-fast) var(--ease-standard);
}

@media (hover: hover) and (pointer: fine) {
  .rr-doc-row:hover {
    background: var(--card);
  }
}

.rr-doc-row__icon {
  width: 28px;
  height: 28px;
  flex: none;
  border-radius: 8px;
  background: var(--bg2);
  color: var(--ink-2);
  display: grid;
  place-items: center;
}

.rr-doc-row__text {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.rr-doc-row__title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rr-doc-row__meta {
  font-size: 11px;
  color: var(--ink-3);
}

.rr-empty-note {
  font-size: 12px;
  line-height: 1.55;
  color: var(--ink-3);
}

.rr-demo-actions {
  margin-top: auto;
  padding-top: 12px;
}

.rr-demo-reset {
  width: 100%;
  justify-content: center;
}
</style>
