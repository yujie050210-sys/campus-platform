<script setup lang="ts">
import { computed, ref } from "vue";
import { Plus, Trash2 } from "lucide-vue-next";
import { addBizDays, bizWeekdayLabel } from "../utils/timeline";

export interface PlanDayTaskDraft {
  title: string;
  scheduled_date: string;
  estimated_minutes: number;
  planned_start_time?: string | null;
  kind?: "task" | "deadline";
  due_at?: string | null;
}

const props = withDefaults(
  defineProps<{
    modelValue: PlanDayTaskDraft[];
    startDate: string;
    endDate: string;
    dailyMinutes?: number;
    readonly?: boolean;
  }>(),
  {
    dailyMinutes: 60,
    readonly: false,
  },
);

const emit = defineEmits<{
  (e: "update:modelValue", value: PlanDayTaskDraft[]): void;
}>();

const pasteOpen = ref(false);
const pasteText = ref("");

const dateList = computed<string[]>(() => {
  const set = new Set<string>();
  if (props.startDate && props.endDate && props.startDate <= props.endDate) {
    let cur = props.startDate;
    let guard = 0;
    while (cur <= props.endDate && guard < 60) {
      set.add(cur);
      cur = addBizDays(cur, 1);
      guard += 1;
    }
  }
  for (const t of props.modelValue) {
    if (t.scheduled_date) set.add(t.scheduled_date);
  }
  return Array.from(set).sort();
});

const groups = computed(() => {
  const byDate = new Map<string, Array<{ task: PlanDayTaskDraft; index: number }>>();
  for (const d of dateList.value) byDate.set(d, []);
  props.modelValue.forEach((task, index) => {
    const key = task.scheduled_date || props.startDate;
    const arr = byDate.get(key) ?? [];
    arr.push({ task, index });
    byDate.set(key, arr);
  });
  return Array.from(byDate.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([date, entries]) => {
      const totalMinutes = entries.reduce((sum, e) => sum + (Number(e.task.estimated_minutes) || 0), 0);
      const target = Math.max(1, props.dailyMinutes || 60);
      const pct = Math.min(100, Math.round((totalMinutes / target) * 100));
      return {
        date,
        weekday: bizWeekdayLabel(date),
        entries,
        totalMinutes,
        pct,
        overloaded: totalMinutes > target,
      };
    });
});

function addTaskForDate(date: string) {
  if (props.readonly) return;
  const next: PlanDayTaskDraft[] = [
    ...props.modelValue,
    {
      title: "",
      scheduled_date: date,
      estimated_minutes: Math.min(480, Math.max(5, Math.min(props.dailyMinutes || 60, 45))),
      planned_start_time: null,
      kind: "task",
    },
  ];
  emit("update:modelValue", next);
}

function updateTask(index: number, patch: Partial<PlanDayTaskDraft>) {
  if (props.readonly) return;
  const next = props.modelValue.map((item, i) => (i === index ? { ...item, ...patch } : item));
  emit("update:modelValue", next);
}

function removeTask(index: number) {
  if (props.readonly) return;
  emit(
    "update:modelValue",
    props.modelValue.filter((_, i) => i !== index),
  );
}

function applyBatchPaste() {
  if (props.readonly) return;
  const lines = pasteText.value
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
  if (lines.length === 0) return;
  const dates = dateList.value.length ? dateList.value : [props.startDate];
  const defaultDur = Math.min(480, Math.max(5, Math.min(props.dailyMinutes || 60, 45)));
  const added: PlanDayTaskDraft[] = lines.map((title, idx) => {
    const dayIdx = Math.min(
      dates.length - 1,
      Math.floor((idx * dates.length) / Math.max(1, lines.length)),
    );
    return {
      title,
      scheduled_date: dates[dayIdx],
      estimated_minutes: defaultDur,
      planned_start_time: null,
      kind: "task",
    };
  });
  emit("update:modelValue", [...props.modelValue, ...added]);
  pasteText.value = "";
  pasteOpen.value = false;
}
</script>

<template>
  <div class="day-builder" :class="{ 'is-readonly': readonly }" data-testid="plan-day-builder">
    <div v-if="!readonly" class="day-builder__toolbar">
      <span class="caption">按天编排任务（每日负荷上限参考 {{ dailyMinutes }} 分钟）</span>
      <button
        class="btn btn-quiet btn-xs"
        type="button"
        data-testid="builder-paste-toggle"
        @click="pasteOpen = !pasteOpen"
      >
        {{ pasteOpen ? "收起批量粘贴" : "批量粘贴任务" }}
      </button>
    </div>

    <div v-if="!readonly && pasteOpen" class="day-builder__paste">
      <textarea
        v-model="pasteText"
        class="textarea"
        rows="3"
        placeholder="每行一条任务，点击导入后将按计划起止日期均匀分配"
        data-testid="builder-paste-input"
      />
      <div class="row" style="justify-content: flex-end; margin-top: 6px">
        <button
          class="btn btn-primary btn-xs"
          type="button"
          data-testid="builder-paste-apply"
          @click="applyBatchPaste"
        >
          导入到按天列表
        </button>
      </div>
    </div>

    <div class="day-builder__days">
      <section v-for="group in groups" :key="group.date" class="day-card" data-testid="builder-day-group">
        <header class="day-card__head">
          <div class="day-card__title">
            <strong class="num">{{ group.date.slice(5) }}</strong>
            <span class="caption">{{ group.weekday }}</span>
          </div>
          <div class="day-card__load">
            <span class="num" :class="{ 'is-over': group.overloaded }">
              {{ group.totalMinutes }} / {{ dailyMinutes }}m
            </span>
            <span class="load-track" aria-hidden="true">
              <i class="load-fill" :class="{ 'is-over': group.overloaded }" :style="{ width: `${group.pct}%` }" />
            </span>
          </div>
          <button
            v-if="!readonly"
            class="btn btn-quiet btn-xs"
            type="button"
            :aria-label="`添加 ${group.date} 的任务`"
            @click="addTaskForDate(group.date)"
          >
            <Plus :size="11" /> 添加
          </button>
        </header>

        <div v-if="group.entries.length" class="day-card__list">
          <div v-for="{ task, index } in group.entries" :key="`${group.date}-${index}`" class="day-task-row">
            <template v-if="readonly">
              <span v-if="task.planned_start_time" class="num day-task-time">
                {{ task.planned_start_time.slice(0, 5) }}
              </span>
              <span class="day-task-title">{{ task.title }}</span>
              <span class="num day-task-min">{{ task.estimated_minutes }}′</span>
            </template>
            <template v-else>
              <input
                :value="task.title"
                class="input day-task-input"
                placeholder="任务名称"
                @input="updateTask(index, { title: ($event.target as HTMLInputElement).value })"
              />
              <input
                :value="task.planned_start_time || ''"
                type="time"
                class="input day-time-input"
                aria-label="开始时刻"
                @input="
                  updateTask(index, {
                    planned_start_time: ($event.target as HTMLInputElement).value || null,
                  })
                "
              />
              <input
                :value="task.estimated_minutes"
                type="number"
                min="5"
                max="480"
                step="5"
                class="input day-min-input"
                aria-label="预计分钟"
                @input="
                  updateTask(index, {
                    estimated_minutes: Math.min(
                      480,
                      Math.max(5, Number(($event.target as HTMLInputElement).value) || 30),
                    ),
                  })
                "
              />
              <button
                class="btn btn-quiet btn-xs"
                type="button"
                aria-label="删除任务"
                @click="removeTask(index)"
              >
                <Trash2 :size="12" />
              </button>
            </template>
          </div>
        </div>
        <p v-else class="caption day-card__empty">当日暂无任务</p>
      </section>
    </div>
  </div>
</template>

<style scoped>
.day-builder {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.day-builder__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.day-builder__paste {
  border: 1px dashed var(--color-hairline);
  border-radius: var(--radius-md);
  padding: 8px;
  background: var(--color-pearl);
}

.day-builder__days {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 280px;
  overflow-y: auto;
}

.day-card {
  border: 1px solid var(--color-hairline);
  border-radius: var(--radius-md);
  padding: 8px 10px;
  background: var(--color-card);
}

.day-card__head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 6px;
}

.day-card__title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}

.day-card__load {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-left: auto;
  font-size: 11px;
  color: var(--color-muted);
}

.day-card__load .is-over {
  color: var(--color-danger);
  font-weight: 600;
}

.load-track {
  display: inline-block;
  width: 60px;
  height: 5px;
  border-radius: 99px;
  background: var(--color-divider);
  overflow: hidden;
}

.load-fill {
  display: block;
  height: 100%;
  background: var(--color-primary);
  border-radius: 99px;
}

.load-fill.is-over {
  background: var(--color-danger);
}

.day-card__list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.day-task-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}

.day-task-input {
  flex: 1;
  min-width: 0;
}

.day-time-input {
  width: 96px;
}

.day-min-input {
  width: 72px;
}

.day-task-time {
  color: var(--color-primary);
  font-size: 11px;
}

.day-task-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.day-task-min {
  color: var(--color-muted);
  font-size: 11px;
}

.day-card__empty {
  font-size: 11px;
  color: var(--color-muted);
}
</style>
