<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { ArrowRight } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import EmptyState from "../components/EmptyState.vue";
import { api, ApiError, formatMinutes, todayISO } from "../api/client";
import type { Summary } from "../api/types";
import { getActiveLocalDb, getActiveOfflineUserId, getRuntimeAuthEpoch } from "../offline/db";
import { isBrowserOnline, isNetworkError } from "../offline/network";
import { getInsightsLocal, saveSnapshot } from "../offline/repository";

const summary = ref<Summary | null>(null);
const sessions = ref<
  { id: number; status: string; target_minutes: number; accumulated_seconds: number; local_start: string; task_title: string | null }[]
>([]);
const notes = ref<{ id: number; local_date: string; note: string }[]>([]);
const loading = ref(true);
const error = ref("");
/** 柱状：外层高度静态，内层 scaleY(0) → 1（只在首屏数据到达时演一次） */
const barsReady = ref(false);

const start = ref(todayISO().slice(0, 8) + "01");
const end = ref(todayISO());

const maxFocus = computed(() => Math.max(1, ...(summary.value?.days.map((d) => d.focus_seconds) || [1])));
const focusDays = computed(() => summary.value?.days.filter((d) => d.focus_seconds > 0) || []);

async function load(showSkeleton = false) {
  // loading 只服务首屏：切区间时保留上一屏数据原地替换，
  // 否则整块内容先塌成骨架屏再长回来（"闪一下"）。
  if (showSkeleton) loading.value = true;
  error.value = "";
  const db = getActiveLocalDb();
  const snapKey = `summary:${start.value}:${end.value}`;
  if (!isBrowserOnline() && db) {
    try {
      const local = await getInsightsLocal(db, start.value, end.value);
      summary.value = local.summary;
      sessions.value = local.sessions;
      notes.value = local.notes;
    } catch {
      error.value = "读取本地学习记录失败";
    } finally {
      loading.value = false;
    }
    return;
  }
  const capturedUid = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  try {
    const [data, recent, noteData] = await Promise.all([
      api<Summary>(`/study/summary?start=${start.value}&end=${end.value}`),
      api<{ items: typeof sessions.value }>("/study/recent-sessions"),
      api<{ items: { id: number; local_date: string; note: string }[] }>("/study/notes"),
    ]);
    summary.value = data;
    sessions.value = recent.items;
    notes.value = noteData.items.filter((n) => n.note);
    if (db && capturedUid != null) {
      void saveSnapshot(
        db,
        snapKey,
        {
          summary: data,
          sessions: recent.items,
          notes: notes.value,
        },
        capturedUid,
        capturedEpoch,
      ).catch(() => {});
    }
  } catch (err) {
    if (isNetworkError(err) && db) {
      const local = await getInsightsLocal(db, start.value, end.value);
      summary.value = local.summary;
      sessions.value = local.sessions;
      notes.value = local.notes;
    } else {
      error.value = (err as ApiError).message;
    }
  } finally {
    loading.value = false;
  }
  // 只在第一次拿到数据时演那一次 400ms 增长；之后换区间直接换高度，不再回 0 重播
  if (barsReady.value) return;
  await nextTick();
  // 强制一次样式计算，保证 scaleY(0) → scaleY(1) 有过渡起点
  const bars = document.querySelector<HTMLElement>(".bars");
  if (bars) void bars.offsetHeight;
  barsReady.value = true;
}

function quickRange(days: number) {
  const today = new Date();
  const from = new Date();
  from.setDate(today.getDate() - (days - 1));
  start.value = from.toISOString().slice(0, 10);
  end.value = today.toISOString().slice(0, 10);
  load(false);
}

async function submit() {
  if (start.value > end.value) {
    ElMessage.warning("开始日期不能晚于结束日期");
    return;
  }
  await load(false);
}

onMounted(() => load(true));
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader title="学习记录" subtitle="三类事实分开统计：任务完成事件、专注区间、打卡记录。预计时长不计入实测。" />

      <div class="filters card">
        <div class="row wrap">
          <label class="field">
            <span>开始</span>
            <input v-model="start" class="input" type="date" />
          </label>
          <label class="field">
            <span>结束</span>
            <input v-model="end" class="input" type="date" />
          </label>
          <button class="btn btn-primary btn-sm" type="button" @click="submit">查询</button>
        </div>
        <div class="row">
          <button class="btn btn-sm btn-quiet" type="button" @click="quickRange(7)">近 7 天</button>
          <button class="btn btn-sm btn-quiet" type="button" @click="quickRange(30)">近 30 天</button>
        </div>
      </div>

      <p v-if="error" class="error-banner">{{ error }}</p>
      <div v-if="loading" class="skeleton" style="height: 160px; margin-top: 16px" />

      <template v-else-if="summary">
        <section class="stats-band m-stagger">
          <div>
            <p class="stat-label">专注时长</p>
            <p class="stat-value num">{{ formatMinutes(summary.totals.focus_seconds) }}</p>
          </div>
          <div>
            <p class="stat-label">完成任务</p>
            <p class="stat-value num">{{ summary.totals.tasks_done }}<span>个</span></p>
          </div>
          <div>
            <p class="stat-label">完整番茄</p>
            <p class="stat-value num">{{ summary.totals.full_pomodoros }}<span>次</span></p>
          </div>
          <div>
            <p class="stat-label">打卡天数</p>
            <p class="stat-value num">{{ summary.totals.checkin_days }}<span>天</span></p>
          </div>
          <div>
            <p class="stat-label">连续打卡</p>
            <p class="stat-value num">{{ summary.streak }}<span>天</span></p>
          </div>
        </section>

        <section class="card chart-card">
          <header class="row-between">
            <h2 class="tagline">每日专注</h2>
            <span class="caption">单位：分钟 · 只显示有专注记录的日期</span>
          </header>

          <EmptyState
            v-if="!focusDays.length"
            title="这段时间还没有专注记录"
            description="完成一次专注后，这里按天显示真实时长；任务完成数与打卡在下方单独统计。"
            compact
          >
            <RouterLink class="btn btn-primary btn-sm" to="/focus">开始专注</RouterLink>
          </EmptyState>

          <div v-else class="bars" :class="{ 'is-ready': barsReady }">
            <div v-for="day in focusDays" :key="day.date" class="bar-col">
              <div class="bar-track">
                <div
                  class="bar"
                  :class="{ 'is-peak': day.focus_seconds === maxFocus }"
                  :style="{ height: `${Math.max(4, (day.focus_seconds / maxFocus) * 100)}%` }"
                  :title="`${day.date}：${Math.round(day.focus_seconds / 60)} 分钟`"
                />
              </div>
              <span class="bar-label num">{{ day.date.slice(5) }}</span>
              <span class="bar-value num">{{ Math.round(day.focus_seconds / 60) }}</span>
            </div>
          </div>
        </section>

        <div class="grid-2 lower">
          <section class="card">
            <header class="row-between">
              <h2 class="tagline">最近专注</h2>
              <RouterLink class="text-link" to="/focus">继续专注</RouterLink>
            </header>
            <EmptyState v-if="!sessions.length" title="还没有完成的专注记录" compact />
            <ul v-else class="record-list">
              <li v-for="item in sessions" :key="item.id">
                <div>
                  <p class="record-title">{{ item.task_title || "未关联任务" }}</p>
                  <p class="caption num">{{ item.local_start }} · {{ item.target_minutes }} 分钟目标</p>
                </div>
                <span class="tag" :class="item.status === 'completed' ? 'tag-success' : ''">
                  {{ item.status === "completed" ? "完整" : "提前结束" }}
                </span>
              </li>
            </ul>
          </section>

          <section class="card">
            <header class="row-between">
              <h2 class="tagline">打卡心得</h2>
              <span class="caption">默认仅自己可见</span>
            </header>
            <EmptyState v-if="!notes.length" title="还没有写心得" description="打卡时可以记录一条简短复盘。" compact />
            <ul v-else class="record-list">
              <li v-for="note in notes" :key="note.id">
                <div>
                  <p class="record-title">{{ note.note }}</p>
                  <p class="caption num">{{ note.local_date }}</p>
                </div>
              </li>
            </ul>
          </section>
        </div>

        <RouterLink class="next" to="/assistant?scope=study">
          让助手基于这些记录给出下一步建议 <ArrowRight :size="13" />
        </RouterLink>
      </template>
    </div>
  </div>
</template>

<style scoped>
/* ---------- 查询条 ---------- */
.filters {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 12px 16px;
  flex-wrap: wrap;
}

.filters .input {
  width: 168px;
}

.error-banner {
  margin-top: 16px;
  padding: 12px 16px;
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--bad) 10%, var(--card-solid));
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--bad) 30%, transparent);
  color: var(--bad);
  font-size: 13px;
  line-height: 1.55;
}

/* ---------- KPI：五张凹槽卡 + 大号等宽数字 ---------- */
.stats-band {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 12px;
  margin-top: 16px;
}

.stats-band > div {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  padding: 16px 18px;
  border-radius: var(--r-lg);
  background: var(--card);
  box-shadow: var(--shadow), inset 0 0 0 1px var(--card-edge), inset 0 1px 0 var(--card-line);
  transition: box-shadow var(--dur-fast) var(--ease);
}

.stats-band > div:hover {
  box-shadow: var(--shadow-hover), inset 0 0 0 1px var(--line-2), inset 0 1px 0 var(--card-line);
}

.stat-label {
  font-size: 12.5px;
  line-height: 1.4;
  color: var(--ink-3);
}

/* 「专注时长」可能出「12 小时 30 分钟」这种长值：窄列里允许折行，text-wrap: balance
   让它断成「12 小时 / 30 分钟」而不是留一个孤字。 */
.stat-value {
  font-family: var(--num);
  font-variant-numeric: tabular-nums;
  font-size: 28px;
  font-weight: 600;
  line-height: 1.15;
  letter-spacing: -0.01em;
  color: var(--ink);
  text-wrap: balance;
}

.stat-value span {
  margin-left: 4px;
  font-family: var(--font);
  font-size: 12.5px;
  font-weight: 400;
  letter-spacing: 0;
  color: var(--ink-3);
}

/* ---------- 柱状图：--chart-grid 网格线，--bar / --seq3 柱色 ---------- */
.chart-card {
  margin-top: 16px;
}

/* 网格线画在 .bars 的背景里（0/25/50/75/100% 共五道），柱体盖在网格线之上。
   标签区固定 40px（两行 16px + 两道 4px 间距），所以轨道高 = 容器高 − 40px，
   网格线的平铺高度与起点都按这个值算，柱高百分比与网格线才是同一刻度。 */
.bars {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  height: 220px;
  margin-top: 20px;
  overflow-x: auto;
  scrollbar-width: thin;
  scrollbar-color: var(--line-2) transparent;
  background-image: linear-gradient(var(--chart-grid) 1px, transparent 1px);
  background-size: 100% calc((100% - 40px) / 4);
  background-position: 0 0;
}

.bar-col {
  flex: 1 0 32px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  height: 100%;
  min-width: 0;
}

.bar-track {
  flex: 1;
  width: 100%;
  max-width: 40px;
  display: flex;
  align-items: flex-end;
  overflow: hidden;
}

/* 高度由外层给（静态）；增长只走 transform。圆角取小值，避免 4% 矮柱被压成椭圆 */
.bar {
  width: 100%;
  background-color: var(--bar);
  border-radius: 3px 3px 0 0;
  transform-origin: bottom center;
  transform: scaleY(0);
  transition:
    transform var(--dur-slow) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.bars.is-ready .bar {
  transform: scaleY(1);
}

/* 峰值柱与 hover 只换底色，不位移不缩放 */
.bar.is-peak,
.bar:hover {
  background-color: var(--seq3);
}

.bar-label {
  height: 16px;
  font-size: 11px;
  line-height: 16px;
  color: var(--ink-3);
}

.bar-value {
  height: 16px;
  font-size: 11px;
  font-weight: 600;
  line-height: 16px;
  color: var(--ink-2);
}

.bar-col:hover .bar-value {
  color: var(--accent-deep);
}

/* ---------- 记录列表 ---------- */
.lower {
  margin-top: 16px;
}

.record-list {
  list-style: none;
  padding: 0;
  margin: 8px 0 0;
}

.record-list li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  min-height: 52px;
  padding: 10px;
  margin: 0 -10px;
  border-radius: var(--r-sm);
  transition: background-color var(--dur-fast) var(--ease);
}

.record-list li + li {
  border-top: 1px solid var(--line);
}

.record-list li:hover {
  background: var(--well);
}

.record-title {
  font-size: 14px;
  font-weight: 550;
  line-height: 1.5;
  color: var(--ink);
}

.next {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-top: 20px;
  padding: 10px 18px;
  border-radius: var(--r-pill);
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  font-size: 13.5px;
  font-weight: 600;
  color: var(--accent-deep);
  transition:
    background-color var(--dur-fast) var(--ease),
    color var(--dur-fast) var(--ease);
}

.next:hover {
  background: color-mix(in srgb, var(--accent) 22%, transparent);
  color: var(--accent-deep);
}

.next:active {
  transform: scale(var(--press-scale));
}

@media (max-width: 1023px) {
  .stats-band {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@media (max-width: 734px) {
  .stats-band {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
  }

  .stats-band > div {
    padding: 14px;
  }

  .stat-value {
    font-size: 26px;
  }

  .filters .input {
    width: 100%;
  }

  .record-list li {
    margin: 0;
    padding: 10px 0;
    border-radius: 0;
  }
}
</style>
