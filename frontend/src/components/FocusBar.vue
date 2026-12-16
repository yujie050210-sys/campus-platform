<script setup lang="ts">
import { computed } from "vue";
import { useRouter } from "vue-router";
import { Pause, Play } from "lucide-vue-next";
import { useFocus } from "../stores/focus";

const focus = useFocus();
const router = useRouter();

const label = computed(() => (focus.session?.status === "paused" ? "已暂停" : "专注中"));

async function toggle() {
  if (!focus.session) return;
  await focus.transition(focus.session.status === "running" ? "pause" : "resume");
}

async function finish() {
  await focus.transition("finish");
  await focus.refresh();
  router.push("/focus");
}
</script>

<template>
  <!-- 根元素不能是 live region：里面有每秒变化的计时器，读屏会每秒播报一次。
       状态播报只交给 .state。 -->
  <div class="focus-bar">
    <div class="focus-bar__inner">
      <div class="focus-bar__left">
        <span class="dot" :class="{ paused: focus.session?.status === 'paused' }" />
        <span class="state" role="status" aria-live="polite">{{ label }}</span>
        <span class="task">{{ focus.session?.task?.title || "未关联任务" }}</span>
      </div>
      <div class="focus-bar__time mono" aria-label="剩余时间">{{ focus.remainingLabel }}</div>
      <div class="focus-bar__right">
        <button class="btn btn-sm btn-quiet" type="button" @click="toggle">
          <component :is="focus.session?.status === 'running' ? Pause : Play" :size="13" />
          {{ focus.session?.status === "running" ? "暂停" : "继续" }}
        </button>
        <button class="btn btn-sm btn-secondary" type="button" @click="router.push('/focus')">专注页</button>
        <button class="btn btn-sm btn-primary" type="button" @click="finish">结束</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 专注条是全站预算里的第 3 层磨砂（壳体 1 + 浮层 1 + 专注条 1）。
   它不带任何淡入淡出（v-if 直接出现 / 消失），所以磨砂始终有效。 */
.focus-bar {
  position: sticky;
  bottom: 0;
  z-index: 35;
  background: var(--shell-bg);
  backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  border-top: 1px solid var(--line-2);
}

.focus-bar__inner {
  max-width: var(--content-max);
  margin: 0 auto;
  height: 64px;
  padding: 0 24px;
  display: flex;
  align-items: center;
  gap: 20px;
}

.focus-bar__left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex: 1;
}

.state {
  font-size: 13px;
  font-weight: 600;
}

.task {
  font-size: 13px;
  color: var(--color-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dot.paused {
  background-color: var(--color-warning);
}

/* 磨砂元素内部只做颜色过渡：位移会建立 backdrop root，WebView2 上模糊失效 */
.focus-bar .btn:active {
  transform: none;
}

.dot {
  transition: background-color var(--dur-base) var(--ease-standard);
}

.focus-bar__time {
  font-size: 20px;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.focus-bar__right {
  display: flex;
  align-items: center;
  gap: 8px;
}

@media (max-width: 640px) {
  .focus-bar__inner {
    padding: 0 12px;
    gap: 10px;
    height: 60px;
  }
  .task {
    display: none;
  }
  .focus-bar__right .btn-quiet {
    display: none;
  }
}
</style>
