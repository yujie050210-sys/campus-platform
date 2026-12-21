<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { Pause, Play } from "lucide-vue-next";
import { useFocus } from "../stores/focus";

const focus = useFocus();
const router = useRouter();

const label = computed(() => (focus.session?.status === "paused" ? "已暂停" : "专注中"));

/** 32：随路由进出直接切换（壳层 v-if 挂载/卸载），不做淡入。 */
const live = ref(false);
onMounted(() => {
  live.value = true;
});
onBeforeUnmount(() => {
  live.value = false;
});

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
  <div v-if="live" class="focus-bar">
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
/* 专注条：实底 + 顶部细线，没有磨砂。 */
.focus-bar {
  width: 100%;
  position: sticky;
  bottom: 0;
  z-index: 35;
  background: var(--card);
  border-top: 1px solid var(--line);
}

.focus-bar__inner {
  width: 100%;
  height: 52px;
  padding: 0 20px;
  display: flex;
  align-items: center;
  gap: 16px;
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

.dot {
  transition: background-color var(--dur-instant) var(--ease-standard);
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
