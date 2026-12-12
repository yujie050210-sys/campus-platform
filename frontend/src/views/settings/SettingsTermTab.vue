<script setup lang="ts">
import { computed, ref, useId, watch } from "vue";
import { ElMessage } from "element-plus";
import type { PreferencePeriod } from "../../api/types";
import { getAuthSessionGen } from "../../offline/network";
import { useAuth } from "../../stores/auth";
import { usePreferences } from "../../stores/preferences";

const auth = useAuth();
const preferences = usePreferences();

const currentTerm = ref(preferences.prefs.current_term);
const termStartMonday = ref(preferences.prefs.term_start_monday ?? "");
const gpaScale = ref<"4.0" | "5.0">(preferences.prefs.gpa_scale);
const periods = ref<PreferencePeriod[]>(
  preferences.prefs.custom_period_times_json.map((p) => ({ ...p })),
);
const saving = ref(false);
const termListId = useId();
const today = new Date();
const academicYear = today.getFullYear() - (today.getMonth() < 8 ? 1 : 0);
const termOptions = Array.from({ length: 5 }, (_, offset) => {
  const year = academicYear + offset - 2;
  return [`${year}-${year + 1}-1`, `${year}-${year + 1}-2`];
}).flat();

watch(
  () => preferences.prefs,
  (next) => {
    currentTerm.value = next.current_term;
    termStartMonday.value = next.term_start_monday ?? "";
    gpaScale.value = next.gpa_scale;
    periods.value = (next.custom_period_times_json || []).map((p) => ({ ...p }));
  },
  { deep: true },
);

const weekStatusLabel = computed(() => preferences.weekInfo.label);

function addPeriod() {
  if (periods.value.length >= 16) {
    ElMessage.warning("最多配置 16 节作息时间");
    return;
  }
  const nextNo = periods.value.length + 1;
  periods.value.push({
    section_no: nextNo,
    start_time: "08:00",
    end_time: "08:45",
  });
}

function removePeriod(idx: number) {
  periods.value.splice(idx, 1);
}

async function save() {
  if (!auth.user) return;
  const termTrimmed = currentTerm.value.trim();
  if (termTrimmed.length > 32) {
    ElMessage.warning("学期标识不能超过 32 个字符");
    return;
  }
  const seenSections = new Set<number>();
  for (const p of periods.value) {
    const rawSec = p.section_no as unknown;
    const sec =
      rawSec === "" || rawSec === null || rawSec === undefined ? Number.NaN : Number(rawSec);
    if (!Number.isInteger(sec) || sec < 1 || sec > 16) {
      ElMessage.warning("节次编号必须为 1–16 的整数");
      return;
    }
    if (seenSections.has(sec)) {
      ElMessage.warning(`第 ${sec} 节编号重复，请调整为不重复的 1–16 节次`);
      return;
    }
    seenSections.add(sec);
    if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(p.start_time) || !/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(p.end_time)) {
      ElMessage.warning(`第 ${sec} 节时间格式需为 HH:MM`);
      return;
    }
    if (p.end_time <= p.start_time) {
      ElMessage.warning(`第 ${sec} 节结束时间必须晚于开始时间`);
      return;
    }
  }

  saving.value = true;
  try {
    const res = await preferences.updatePreferences(
      {
        current_term: termTrimmed,
        term_start_monday: termStartMonday.value.trim() || null,
        gpa_scale: gpaScale.value,
        custom_period_times_json: periods.value.map((p) => ({
          section_no: Number(p.section_no),
          start_time: p.start_time,
          end_time: p.end_time,
        })),
      },
      {
        userId: auth.user.id,
        role: auth.user.role,
        authGen: getAuthSessionGen(),
      },
    );
    if (res.saved === "online") {
      ElMessage.success("学期与课表设置已保存");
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
        <h2 class="tagline">学期、周次与作息设置</h2>
        <p class="caption">设置个人学期与第一周周一日期后，顶栏与今日页将自动计算教学周次。</p>
      </div>
      <span class="tag tag-blue">当前周次：{{ weekStatusLabel }}</span>
    </header>

    <form class="form-grid" @submit.prevent="save">
      <div class="settings-grid-2">
        <label class="field">
          <span>当前学期</span>
          <input
            v-model="currentTerm"
            class="input"
            type="text"
            :list="termListId"
            maxlength="32"
            :placeholder="termOptions[4]"
          />
          <datalist :id="termListId">
            <option v-for="term in termOptions" :key="term" :value="term" />
          </datalist>
          <span class="hint">可选择近五学年的学期，也可输入不超过 32 个字符的自定义学期。</span>
        </label>
        <label class="field">
          <span>第一周周一日期</span>
          <div class="row">
            <input v-model="termStartMonday" class="input" type="date" />
            <button
              v-if="termStartMonday"
              type="button"
              class="btn btn-quiet btn-sm"
              @click="termStartMonday = ''"
            >
              清空
            </button>
          </div>
          <span class="hint">清空后将自动回落学校校历计算周次。</span>
        </label>
      </div>

      <div class="field">
        <span>绩点换算制式</span>
        <div class="row">
          <label class="checkline">
            <input v-model="gpaScale" type="radio" value="4.0" />
            4.0 分制
          </label>
          <label class="checkline">
            <input v-model="gpaScale" type="radio" value="5.0" />
            5.0 分制
          </label>
        </div>
      </div>

      <div class="field">
        <div class="row-between">
          <span>自定义节次作息时间（{{ periods.length }}/16）</span>
          <button type="button" class="btn btn-secondary btn-sm" @click="addPeriod">
            添加节次
          </button>
        </div>
        <div v-if="periods.length > 0" class="period-list">
          <div v-for="(item, idx) in periods" :key="idx" class="row period-row">
            <input
              v-model.number="item.section_no"
              class="input"
              type="number"
              min="1"
              max="16"
              style="width: 80px;"
              aria-label="节次"
            />
            <input v-model="item.start_time" class="input" type="time" aria-label="开始时间" />
            <span>—</span>
            <input v-model="item.end_time" class="input" type="time" aria-label="结束时间" />
            <button type="button" class="btn btn-quiet btn-sm" @click="removePeriod(idx)">
              删除
            </button>
          </div>
        </div>
        <p v-else class="caption">尚未自定义作息时间，课表将沿用学校默认节次时间。</p>
      </div>

      <div class="row">
        <button class="btn btn-primary" type="submit" :disabled="saving">
          {{ saving ? "保存中…" : "保存学期设置" }}
        </button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.period-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 8px;
}
.period-row {
  align-items: center;
}
</style>
