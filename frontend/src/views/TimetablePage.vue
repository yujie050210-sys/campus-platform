<script setup lang="ts">
/**
 * 课表：基于后端真实已提交排课（GET /api/v1/academics/timetable）渲染 16×7 节次网格。
 * 显式输入学期后查询；不猜学期、不推算本地日期、不硬编作息钟点。
 */
import { computed, onBeforeUnmount, ref } from "vue";
import { AlertTriangle, Calendar, Clock, LoaderCircle, MapPin, RefreshCw, Upload, User } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import ImportDialog from "../components/academics/ImportDialog.vue";
import { ApiError } from "../api/client";
import { fetchAcademicTimetable } from "../api/academics";
import { getActiveLocalDb, getActiveOfflineUserId, getRuntimeAuthEpoch } from "../offline/db";
import { isBrowserOnline, isNetworkError, isOnlineRef } from "../offline/network";
import { getSnapshot, saveSnapshot } from "../offline/repository";
import type {
  AcademicBellSection,
  AcademicCalendarOffDay,
  AcademicTimetableMeeting,
  AcademicTimetableResponse,
} from "../api/types";

type TimetableState = "idle" | "loading" | "ready" | "error";

type TimetableErrorInfo = {
  code: string;
  title: string;
  message: string;
};

type PositionedMeeting = {
  meeting: AcademicTimetableMeeting;
  sectionStart: number;
  sectionEnd: number;
  sectionSpan: number;
  lane: number;
  laneCount: number;
  colStart: number;
  colSpan: number;
};

type DayColumnLayout = {
  weekday: number;
  label: string;
  gridCols: number;
  items: PositionedMeeting[];
};

const WEEKDAY_COLUMNS = [
  { weekday: 1, label: "周一" },
  { weekday: 2, label: "周二" },
  { weekday: 3, label: "周三" },
  { weekday: 4, label: "周四" },
  { weekday: 5, label: "周五" },
  { weekday: 6, label: "周六" },
  { weekday: 7, label: "周日" },
] as const;

const SECTIONS = Array.from({ length: 16 }, (_, index) => index + 1);

const termInput = ref("");
const campusInput = ref("");
const activeTerm = ref<string | null>(null);
const activeCampus = ref<string | null>(null);
const weekFilter = ref<string>("all");
const state = ref<TimetableState>("idle");
const timetable = ref<AcademicTimetableResponse | null>(null);
const errorInfo = ref<TimetableErrorInfo | null>(null);
const importOpen = ref(false);

let requestSeq = 0;
let activeController: AbortController | null = null;
let isUnmounted = false;

const trimmedTermInput = computed(() => termInput.value.trim());

function abortInFlight() {
  if (activeController) {
    activeController.abort();
    activeController = null;
  }
}

function classifyTimetableError(error: unknown): TimetableErrorInfo {
  if (error instanceof ApiError) {
    if (error.status === 401) {
      return {
        code: error.code || "UNAUTHORIZED",
        title: "登录状态已失效",
        message: error.message || "当前登录状态已失效，请重新登录后查看课表。",
      };
    }
    if (error.status === 403) {
      return {
        code: error.code || "FORBIDDEN",
        title: "无权限查看课表",
        message: error.message || "当前账号无权查看学生课表，请使用学生账号登录后重试。",
      };
    }
    if (error.status === 422) {
      return {
        code: error.code || "VALIDATION_ERROR",
        title: "学期参数无效",
        message: error.message || "学期须为 1–32 个非空字符、校区不超过 64 字符，请检查后重试。",
      };
    }
    return {
      code: error.code || "REQUEST_FAILED",
      title: "课表加载失败",
      message: error.message || `请求失败（${error.status}）`,
    };
  }

  return {
    code: "NETWORK_ERROR",
    title: "网络连接异常",
    message:
      error instanceof Error && error.message
        ? `无法获取课表：${error.message}`
        : "无法连接服务器，请检查网络后重试。",
  };
}

async function loadTimetable(rawTerm: string, rawCampus?: string | null) {
  const normalizedTerm = rawTerm.trim();
  if (!normalizedTerm) return;
  const normalizedCampus = rawCampus?.trim() || null;

  if (normalizedTerm !== activeTerm.value) {
    weekFilter.value = "all";
  }

  abortInFlight();
  const seq = ++requestSeq;
  const controller = new AbortController();
  activeController = controller;

  activeTerm.value = normalizedTerm;
  activeCampus.value = normalizedCampus;
  state.value = "loading";
  errorInfo.value = null;
  timetable.value = null;
  const db = getActiveLocalDb();
  const snapKey = `timetable:${normalizedTerm}`;

  if (!isBrowserOnline() && db) {
    const snap = await getSnapshot<AcademicTimetableResponse>(db, snapKey);
    if (isUnmounted || seq !== requestSeq) return;
    activeController = null;
    if (snap?.data) {
      timetable.value = snap.data;
      state.value = "ready";
    } else {
      errorInfo.value = {
        code: "OFFLINE_NO_CACHE",
        title: "暂无该学期离线课表",
        message: "当前处于离线模式，请联网查询一次该学期课表后再查看。",
      };
      state.value = "error";
    }
    return;
  }

  const capturedUid = getActiveOfflineUserId();
  const capturedEpoch = getRuntimeAuthEpoch();
  try {
    const response = await fetchAcademicTimetable(
      normalizedTerm,
      controller.signal,
      normalizedCampus,
    );
    if (isUnmounted || seq !== requestSeq || controller.signal.aborted) return;
    activeController = null;
    timetable.value = response;
    if (db && capturedUid != null) {
      void saveSnapshot(db, snapKey, response, capturedUid, capturedEpoch).catch(() => {});
    }
    if (response.current_week === null) {
      weekFilter.value = "all";
    } else if (weekFilter.value !== "all" && weekFilter.value !== "current") {
      const parsedWeek = Number(weekFilter.value);
      if (
        !Number.isInteger(parsedWeek) ||
        parsedWeek < 1 ||
        (response.total_weeks !== null && parsedWeek > response.total_weeks)
      ) {
        weekFilter.value = "all";
      }
    }
    state.value = "ready";
  } catch (error) {
    if (isUnmounted || seq !== requestSeq || controller.signal.aborted) return;
    activeController = null;
    if (isNetworkError(error) && db) {
      const snap = await getSnapshot<AcademicTimetableResponse>(db, snapKey);
      if (snap?.data) {
        timetable.value = snap.data;
        state.value = "ready";
        return;
      }
    }
    timetable.value = null;
    errorInfo.value = classifyTimetableError(error);
    state.value = "error";
  }
}

function handleTermSubmit() {
  if (!trimmedTermInput.value) return;
  void loadTimetable(trimmedTermInput.value, campusInput.value);
}

function refreshActiveTerm() {
  if (!activeTerm.value) return;
  void loadTimetable(activeTerm.value, activeCampus.value);
}

function handleImportCommitted() {
  // @committed 仅包含 {committed, record_count, revision}，不假定其携带 term；只刷新当前正在查询的学期。
  if (!activeTerm.value) return;
  void loadTimetable(activeTerm.value, activeCampus.value);
}

onBeforeUnmount(() => {
  isUnmounted = true;
  requestSeq += 1;
  abortInFlight();
});

function isToday(weekday: number): boolean {
  return state.value === "ready" && timetable.value?.weekday === weekday;
}

const isWeekFilterDisabled = computed(() => !timetable.value || timetable.value.current_week === null);

const weekOptions = computed<number[]>(() => {
  const current = timetable.value;
  if (!current || current.current_week === null) return [];
  const total =
    current.total_weeks !== null && current.total_weeks > 0
      ? current.total_weeks
      : Math.max(current.current_week, 16);
  return Array.from({ length: total }, (_, index) => index + 1);
});

const selectedWeekNumber = computed<number | null>(() => {
  const current = timetable.value;
  if (!current || current.current_week === null) return null;
  if (weekFilter.value === "all") return null;
  if (weekFilter.value === "current") return current.current_week;
  const parsed = Number(weekFilter.value);
  return Number.isInteger(parsed) && parsed >= 1 ? parsed : null;
});

const visibleMeetings = computed<AcademicTimetableMeeting[]>(() => {
  const meetings = timetable.value?.meetings ?? [];
  const targetWeek = selectedWeekNumber.value;
  if (targetWeek === null) return meetings;
  return meetings.filter((meeting) => meeting.weeks.includes(targetWeek));
});

const sectionMap = computed<Map<number, AcademicBellSection>>(() => {
  const map = new Map<number, AcademicBellSection>();
  for (const item of timetable.value?.sections ?? []) {
    map.set(item.section_no, item);
  }
  return map;
});

function formatSectionClock(sectionNo: number): string {
  const item = sectionMap.value.get(sectionNo);
  if (!item || !item.start_time || !item.end_time) return "作息未配置";
  return `${item.start_time}–${item.end_time}`;
}

function formatMeetingClock(sectionStart: number, sectionEnd: number): string {
  const startItem = sectionMap.value.get(sectionStart);
  const endItem = sectionMap.value.get(sectionEnd);
  if (!startItem?.start_time || !endItem?.end_time) return "作息未配置";
  return `${startItem.start_time}–${endItem.end_time}`;
}

function parseIsoDateDays(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso.trim());
  if (!match) return null;
  let y = Number(match[1]);
  const m = Number(match[2]);
  const d = Number(match[3]);
  if (m < 1 || m > 12 || d < 1 || d > 31) return null;
  y -= m <= 2 ? 1 : 0;
  const era = Math.floor(y / 400);
  const yoe = y - era * 400;
  const doy = Math.floor((153 * (m + (m > 2 ? -3 : 9)) + 2) / 5) + d - 1;
  const doe = yoe * 365 + Math.floor(yoe / 4) - Math.floor(yoe / 100) + doy;
  return era * 146097 + doe - 719468;
}

const currentWeekOffDayByWeekday = computed<Map<number, AcademicCalendarOffDay>>(() => {
  const map = new Map<number, AcademicCalendarOffDay>();
  const current = timetable.value;
  if (!current || current.current_week === null || !current.term_start_date) return map;
  const startDays = parseIsoDateDays(current.term_start_date);
  if (startDays === null) return map;

  const weekStart = startDays + (current.current_week - 1) * 7;
  const weekEnd = weekStart + 6;
  for (const event of current.off_days ?? []) {
    const eventDays = parseIsoDateDays(event.date);
    if (eventDays !== null && eventDays >= weekStart && eventDays <= weekEnd) {
      map.set(event.weekday, event);
    }
  }
  return map;
});

function offDayFor(weekday: number): AcademicCalendarOffDay | null {
  if (state.value !== "ready") return null;
  return currentWeekOffDayByWeekday.value.get(weekday) ?? null;
}

function formatOffDayBadge(event: AcademicCalendarOffDay): string {
  const label = event.label?.trim();
  if (label) return label;
  return event.kind === "holiday" ? "放假" : "停课";
}

function gcd(a: number, b: number): number {
  let x = a;
  let y = b;
  while (y !== 0) {
    const next = x % y;
    x = y;
    y = next;
  }
  return x || 1;
}

function lcm(a: number, b: number): number {
  return (a * b) / gcd(a, b);
}

function compareMeetings(a: AcademicTimetableMeeting, b: AcademicTimetableMeeting): number {
  if (a.section_start !== b.section_start) return a.section_start - b.section_start;
  if (a.section_end !== b.section_end) return a.section_end - b.section_end;
  const byName = a.course_name.localeCompare(b.course_name, "zh-Hans-CN");
  if (byName !== 0) return byName;
  return a.weeks_csv.localeCompare(b.weeks_csv);
}

/**
 * 为同一星期列内的重叠/同节碰撞课程分配互不遮挡的分轨列（lane），
 * 使并列课程在 CSS Grid 中完整展示。
 */
function buildDayColumnLayout(
  weekday: number,
  label: string,
  meetings: AcademicTimetableMeeting[],
): DayColumnLayout {
  const sorted = [...meetings]
    .map((meeting) => {
      const sectionStart = Math.min(16, Math.max(1, Math.trunc(meeting.section_start)));
      const sectionEnd = Math.min(16, Math.max(sectionStart, Math.trunc(meeting.section_end)));
      return {
        meeting,
        sectionStart,
        sectionEnd,
        sectionSpan: sectionEnd - sectionStart + 1,
      };
    })
    .sort((a, b) => compareMeetings(a.meeting, b.meeting));

  if (sorted.length === 0) {
    return { weekday, label, gridCols: 1, items: [] };
  }

  type ClusterEntry = (typeof sorted)[number] & { lane: number };
  const clusters: { entries: ClusterEntry[]; laneCount: number }[] = [];

  let currentEntries: (typeof sorted)[number][] = [];
  let clusterMaxEnd = 0;

  for (const item of sorted) {
    if (currentEntries.length === 0 || item.sectionStart <= clusterMaxEnd) {
      currentEntries.push(item);
      clusterMaxEnd = Math.max(clusterMaxEnd, item.sectionEnd);
    } else {
      clusters.push(assignClusterLanes(currentEntries));
      currentEntries = [item];
      clusterMaxEnd = item.sectionEnd;
    }
  }
  if (currentEntries.length > 0) {
    clusters.push(assignClusterLanes(currentEntries));
  }

  function assignClusterLanes(entries: (typeof sorted)[number][]) {
    const laneEnds: number[] = [];
    const placed: ClusterEntry[] = [];
    for (const entry of entries) {
      let assigned = laneEnds.findIndex((end) => end < entry.sectionStart);
      if (assigned === -1) {
        assigned = laneEnds.length;
        laneEnds.push(entry.sectionEnd);
      } else {
        laneEnds[assigned] = entry.sectionEnd;
      }
      placed.push({ ...entry, lane: assigned });
    }
    return { entries: placed, laneCount: laneEnds.length };
  }

  const counts = [...new Set(clusters.map((cluster) => cluster.laneCount))];
  const combinedLcm = counts.reduce((acc, count) => lcm(acc, count), 1);
  const gridCols = combinedLcm <= 12 ? combinedLcm : Math.max(1, ...counts);

  const items: PositionedMeeting[] = [];
  for (const cluster of clusters) {
    const canSubdivide = gridCols % cluster.laneCount === 0;
    const colSpan = canSubdivide ? gridCols / cluster.laneCount : 1;
    for (const entry of cluster.entries) {
      items.push({
        meeting: entry.meeting,
        sectionStart: entry.sectionStart,
        sectionEnd: entry.sectionEnd,
        sectionSpan: entry.sectionSpan,
        lane: entry.lane,
        laneCount: cluster.laneCount,
        colStart: entry.lane * colSpan + 1,
        colSpan,
      });
    }
  }

  return { weekday, label, gridCols, items };
}

const dayColumnLayouts = computed<DayColumnLayout[]>(() => {
  const meetings = visibleMeetings.value;
  return WEEKDAY_COLUMNS.map((col) =>
    buildDayColumnLayout(
      col.weekday,
      col.label,
      meetings.filter((meeting) => meeting.weekday === col.weekday),
    ),
  );
});

const mobileGroups = computed(() => {
  const meetings = visibleMeetings.value;
  return WEEKDAY_COLUMNS.map((col) => ({
    weekday: col.weekday,
    label: col.label,
    meetings: meetings.filter((meeting) => meeting.weekday === col.weekday).sort(compareMeetings),
  }));
});

function formatSectionRange(start: number, end: number): string {
  return start === end ? `第 ${start} 节` : `第 ${start}-${end} 节`;
}

function formatWeeks(weeks: number[], weeksCsv: string): string {
  const valid = [...new Set(weeks.filter((w) => Number.isInteger(w) && w > 0))].sort((a, b) => a - b);
  if (valid.length === 0) {
    return weeksCsv ? `${weeksCsv} 周` : "周次未指定";
  }

  const parts: string[] = [];
  let rangeStart = valid[0];
  let rangeEnd = valid[0];

  for (let i = 1; i < valid.length; i += 1) {
    const current = valid[i];
    if (current === rangeEnd + 1) {
      rangeEnd = current;
    } else {
      parts.push(rangeStart === rangeEnd ? `${rangeStart}` : `${rangeStart}-${rangeEnd}`);
      rangeStart = current;
      rangeEnd = current;
    }
  }
  parts.push(rangeStart === rangeEnd ? `${rangeStart}` : `${rangeStart}-${rangeEnd}`);
  return `${parts.join(", ")} 周`;
}

function meetingKey(meeting: AcademicTimetableMeeting, index: number): string {
  return `${meeting.weekday}-${meeting.section_start}-${meeting.section_end}-${meeting.course_name}-${meeting.weeks_csv}-${index}`;
}

/** 课程色：同一门课（按课程名）稳定落在 --c1…--c8 之一，样式里用 var(--c) 取色。 */
function courseColorVar(meeting: AcademicTimetableMeeting): string {
  let hash = 0;
  for (const ch of meeting.course_name) hash = (hash * 31 + ch.codePointAt(0)!) >>> 0;
  return `var(--c${(hash % 8) + 1})`;
}
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        eyebrow="Timetable"
        title="课表"
        subtitle="按学期查询已提交的课程安排。课程与「一周安排」里的任务分开维护，不再混排在同一张周视图里。"
      >
        <template #actions>
          <button
            class="btn btn-primary btn-sm"
            type="button"
            :disabled="!isOnlineRef"
            @click="importOpen = true"
          >
            <Upload :size="13" /> 导入课表 / 成绩
          </button>
        </template>
      </PageHeader>

      <div class="strip">
        <form class="term-form" @submit.prevent="handleTermSubmit">
          <label for="timetable-term-input" class="term-form__label">学期</label>
          <input
            id="timetable-term-input"
            v-model="termInput"
            class="input term-form__input"
            type="text"
            placeholder="输入学期，例如 2025-2026-1"
            autocomplete="off"
          />
          <label for="timetable-campus-input" class="term-form__label">校区</label>
          <input
            id="timetable-campus-input"
            v-model="campusInput"
            class="input term-form__input term-form__input--campus"
            type="text"
            placeholder="可选，如 A校区"
            autocomplete="off"
          />
          <button class="btn btn-secondary btn-sm" type="submit" :disabled="!trimmedTermInput">
            查询课表
          </button>
          <button
            v-if="activeTerm"
            class="btn btn-quiet btn-sm"
            type="button"
            :disabled="state === 'loading'"
            @click="refreshActiveTerm"
          >
            <RefreshCw :size="13" /> 刷新
          </button>
        </form>

        <span class="grow" />

        <template v-if="state === 'ready' && timetable">
          <span class="tag tag-blue mono">{{ timetable.term }}</span>
          <span class="caption num">
            {{ selectedWeekNumber === null ? `${timetable.meetings.length} 条排课` : `${visibleMeetings.length} / ${timetable.meetings.length} 条排课` }}
          </span>
          <span
            v-if="timetable.current_week === null"
            class="tag tag-warning"
            data-testid="week-status"
          >
            当前周次未知
          </span>
          <span v-else class="tag tag-blue" data-testid="week-status">
            第 {{ timetable.current_week }} 周
          </span>
          <label class="week-filter" for="timetable-week-filter">
            <span class="caption">周次筛选</span>
            <select
              id="timetable-week-filter"
              v-model="weekFilter"
              class="select week-filter__select"
              data-testid="week-filter"
              :disabled="isWeekFilterDisabled"
            >
              <option value="all">全部周次</option>
              <option v-if="timetable.current_week !== null" value="current">
                本周（第 {{ timetable.current_week }} 周）
              </option>
              <option v-for="weekNo in weekOptions" :key="weekNo" :value="String(weekNo)">
                第 {{ weekNo }} 周
              </option>
            </select>
          </label>
          <span class="tag" data-testid="clock-status">
            <Clock :size="11" />
            {{
              timetable.sections.length > 0
                ? `作息已配置（${timetable.campus || "default"}）`
                : "作息未配置"
            }}
          </span>
          <span v-if="timetable.campus" class="tag mono" data-testid="effective-campus">
            作息校区：{{ timetable.campus }}
          </span>
          <span class="caption mono">{{ timetable.today }}</span>
        </template>
        <template v-else>
          <span class="tag" data-testid="clock-status">
            <Clock :size="11" /> 作息未配置
          </span>
        </template>
      </div>

      <div class="tt-stage" :data-state="state">
        <template v-if="state === 'idle'">
          <div class="tt-wrap tt-wrap--header-only">
            <div class="tt tt--header-only">
              <div class="tt__corner">节次 / 作息</div>
              <div
                v-for="day in WEEKDAY_COLUMNS"
                :key="day.weekday"
                class="tt__day"
                :style="{ gridColumn: String(day.weekday + 1), gridRow: '1' }"
              >
                <span>{{ day.label }}</span>
              </div>
            </div>
          </div>

          <section class="tt-state-card" role="status" data-testid="state-idle">
            <h3>请先选择学期</h3>
            <p class="caption">
              在上方输入学年学期（如 <code>2025-2026-1</code>）并点击「查询课表」，即可查看已提交的课程安排。
            </p>
          </section>
        </template>

        <section
          v-else-if="state === 'loading'"
          class="tt-state-card"
          role="status"
          aria-busy="true"
          data-testid="state-loading"
        >
          <div class="tt-state-card__row">
            <LoaderCircle :size="18" class="spin" />
            <h3>正在加载「{{ activeTerm }}」课表…</h3>
          </div>
          <p class="caption">正在向服务器请求已提交的学期排课数据。</p>
        </section>

        <section
          v-else-if="state === 'error' && errorInfo"
          class="tt-state-card tt-state-card--error"
          role="alert"
          data-testid="state-error"
        >
          <div class="tt-state-card__row">
            <AlertTriangle :size="18" />
            <h3>{{ errorInfo.title }}</h3>
            <span v-if="errorInfo.code" class="tag tag-danger mono">{{ errorInfo.code }}</span>
          </div>
          <p class="caption">{{ errorInfo.message }}</p>
          <div class="tt-state-card__actions">
            <button
              v-if="activeTerm"
              class="btn btn-secondary btn-sm"
              type="button"
              @click="refreshActiveTerm"
            >
              重试
            </button>
          </div>
        </section>

        <template v-else-if="state === 'ready' && timetable">
          <section
            v-if="timetable.meetings.length === 0"
            class="tt-state-card"
            role="status"
            data-testid="state-empty"
          >
            <h3>当前学期暂无已提交课表</h3>
            <p class="caption">
              学期「{{ timetable.term }}」尚未导入任何排课记录，你可以先通过上方或下方入口导入课表。
            </p>
            <div class="tt-state-card__actions">
              <button class="btn btn-primary btn-sm" type="button" @click="importOpen = true">
                <Upload :size="13" /> 立即导入课表
              </button>
            </div>
          </section>

          <div v-else data-testid="state-populated">
            <p
              v-if="visibleMeetings.length === 0 && selectedWeekNumber !== null"
              class="tt-filter-empty"
              role="status"
              data-testid="week-filter-empty"
            >
              第 {{ selectedWeekNumber }} 周暂无排课，可切换回「全部周次」查看本学期全部 {{ timetable.meetings.length }} 条排课。
            </p>

            <div class="tt-wrap">
              <div class="tt">
                <div class="tt__corner" style="grid-column: 1; grid-row: 1">节次 / 作息</div>

                <div
                  v-for="day in WEEKDAY_COLUMNS"
                  :key="day.weekday"
                  class="tt__day"
                  :class="{ 'is-today': isToday(day.weekday), 'is-off-day': Boolean(offDayFor(day.weekday)) }"
                  :data-weekday="day.weekday"
                  :style="{ gridColumn: String(day.weekday + 1), gridRow: '1' }"
                >
                  <span>{{ day.label }}</span>
                  <span v-if="isToday(day.weekday)" class="tt__today-badge">今日</span>
                  <span
                    v-if="offDayFor(day.weekday)"
                    class="tag tt__off-badge"
                    :class="offDayFor(day.weekday)!.kind === 'holiday' ? 'tag-warning' : 'tag-danger'"
                    data-testid="desktop-off-badge"
                  >
                    {{ formatOffDayBadge(offDayFor(day.weekday)!) }}
                  </span>
                </div>

                <div
                  v-for="section in SECTIONS"
                  :key="`time-${section}`"
                  class="tt__time"
                  :data-section="section"
                  :style="{ gridColumn: '1', gridRow: String(section + 1) }"
                >
                  <b class="num">第 {{ section }} 节</b>
                  <span class="tt__clock-hint num">{{ formatSectionClock(section) }}</span>
                </div>

                <div
                  v-for="dayLayout in dayColumnLayouts"
                  :key="`col-${dayLayout.weekday}`"
                  class="tt__day-col"
                  :data-weekday="dayLayout.weekday"
                  :style="{
                    gridColumn: String(dayLayout.weekday + 1),
                    gridRow: '2 / span 16',
                    gridTemplateColumns: `repeat(${dayLayout.gridCols}, minmax(0, 1fr))`,
                  }"
                >
                  <div
                    v-for="section in SECTIONS"
                    :key="`cell-${dayLayout.weekday}-${section}`"
                    class="tt__cell"
                    :class="{ 'is-today': isToday(dayLayout.weekday) }"
                    :data-weekday="dayLayout.weekday"
                    :data-section="section"
                    :style="{ gridRow: String(section), gridColumn: '1 / -1' }"
                  />

                  <article
                    v-for="(item, index) in dayLayout.items"
                    :key="meetingKey(item.meeting, index)"
                    class="tt-course"
                    :data-weekday="item.meeting.weekday"
                    :data-section-start="item.sectionStart"
                    :data-section-end="item.sectionEnd"
                    :data-section-span="item.sectionSpan"
                    :data-lane="item.lane"
                    :data-lane-count="item.laneCount"
                    :data-col-start="item.colStart"
                    :data-col-span="item.colSpan"
                    :style="{
                      gridRow: `${item.sectionStart} / span ${item.sectionSpan}`,
                      gridColumn: `${item.colStart} / span ${item.colSpan}`,
                      '--c': courseColorVar(item.meeting),
                    }"
                  >
                    <b>{{ item.meeting.course_name }}</b>
                    <span class="tt-course__meta num">
                      {{ formatSectionRange(item.meeting.section_start, item.meeting.section_end) }} ·
                      {{ formatWeeks(item.meeting.weeks, item.meeting.weeks_csv) }}
                    </span>
                    <span class="tt-course__clock num" data-testid="course-clock">
                      <Clock :size="10" /> {{ formatMeetingClock(item.meeting.section_start, item.meeting.section_end) }}
                    </span>
                    <span v-if="item.meeting.campus" class="tag tt-course__campus" data-testid="course-campus">
                      {{ item.meeting.campus }}
                    </span>
                    <span v-if="item.meeting.teacher" class="tt-course__detail">
                      <User :size="10" /> {{ item.meeting.teacher }}
                    </span>
                    <span v-if="item.meeting.location" class="tt-course__detail">
                      <MapPin :size="10" /> {{ item.meeting.location }}
                    </span>
                  </article>
                </div>
              </div>
            </div>

            <div class="tt-mobile" aria-label="移动端按星期课表">
              <section
                v-for="group in mobileGroups"
                :key="group.weekday"
                class="tt-mobile-group"
                :class="{ 'is-today': isToday(group.weekday), 'is-off-day': Boolean(offDayFor(group.weekday)) }"
                :data-weekday="group.weekday"
              >
                <header class="tt-mobile-group__head">
                  <h3>{{ group.label }}</h3>
                  <span v-if="isToday(group.weekday)" class="tag tag-blue">今日</span>
                  <span
                    v-if="offDayFor(group.weekday)"
                    class="tag tt-mobile-off-badge"
                    :class="offDayFor(group.weekday)!.kind === 'holiday' ? 'tag-warning' : 'tag-danger'"
                    data-testid="mobile-off-badge"
                  >
                    {{ formatOffDayBadge(offDayFor(group.weekday)!) }}
                  </span>
                  <span class="caption num">{{ group.meetings.length }} 门</span>
                </header>

                <div v-if="group.meetings.length > 0" class="tt-list">
                  <article
                    v-for="(meeting, index) in group.meetings"
                    :key="meetingKey(meeting, index)"
                    class="tt-mobile-card"
                    :style="{ '--c': courseColorVar(meeting) }"
                  >
                    <div class="tt-mobile-time">
                      <b class="num">{{ formatSectionRange(meeting.section_start, meeting.section_end) }}</b>
                      <span class="num">{{ formatMeetingClock(meeting.section_start, meeting.section_end) }}</span>
                    </div>
                    <div class="tt-mobile-body">
                      <div class="tt-mobile-title-row">
                        <b>{{ meeting.course_name }}</b>
                        <span v-if="meeting.campus" class="tag tt-mobile-campus" data-testid="mobile-course-campus">
                          {{ meeting.campus }}
                        </span>
                      </div>
                      <span class="tt-mobile-meta">
                        <Calendar :size="11" /> {{ formatWeeks(meeting.weeks, meeting.weeks_csv) }}
                      </span>
                      <span v-if="meeting.teacher" class="tt-mobile-meta">
                        <User :size="11" /> {{ meeting.teacher }}
                      </span>
                      <span v-if="meeting.location" class="tt-mobile-meta">
                        <MapPin :size="11" /> {{ meeting.location }}
                      </span>
                    </div>
                  </article>
                </div>
                <p v-else class="tt-empty">当日无课</p>
              </section>
            </div>
          </div>
        </template>
      </div>

      <p class="fine-print tt-note">
        课程、教学日历与作息时间均来自服务端配置与已提交课表导入；未配置对应节次作息时显示「作息未配置」。
      </p>
    </div>

    <ImportDialog v-model="importOpen" default-profile="flexible_v1" @committed="handleImportCommitted" />
  </div>
</template>

<style scoped>
/* ---------- 查询条 ---------- */
.strip {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 14px 16px;
  margin-bottom: 16px;
  border-radius: var(--r-lg);
  background: var(--card);
  box-shadow: var(--shadow), inset 0 0 0 1px var(--card-edge), inset 0 1px 0 var(--card-line);
}

.term-form {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.term-form__label {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ink-2);
}

.term-form__input {
  width: 190px;
}

.term-form__input--campus {
  width: 140px;
}

.week-filter {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.week-filter__select {
  width: auto;
  min-width: 132px;
}

/* ---------- 提示条与状态卡 ---------- */
.tt-filter-empty {
  padding: 12px 16px;
  margin-bottom: 12px;
  border-radius: var(--r-md);
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent-line);
  font-size: 13px;
  line-height: 1.6;
  color: var(--ink);
}

.tt-state-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 24px 22px;
  margin-top: 12px;
  border-radius: var(--r-lg);
  background: var(--card);
  box-shadow: var(--shadow), inset 0 0 0 1px var(--card-edge), inset 0 1px 0 var(--card-line);
}

.tt-state-card--error {
  background: color-mix(in srgb, var(--bad) 8%, var(--card-solid));
  box-shadow: var(--shadow), inset 0 0 0 1px color-mix(in srgb, var(--bad) 32%, transparent);
}

.tt-state-card h3 {
  font-size: 16px;
  font-weight: 650;
  line-height: 1.35;
  color: var(--ink);
}

.tt-state-card__row {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--ink);
}

.tt-state-card--error .tt-state-card__row {
  color: var(--bad);
}

.tt-state-card__actions {
  display: flex;
  gap: 8px;
  margin-top: 4px;
}

.tt-state-card code {
  font-family: var(--font-mono);
  font-size: 12px;
  padding: 1px 6px;
  border-radius: var(--radius-xs);
  background: var(--well);
}

/* ---------- 网格 ---------- */
.tt-wrap {
  overflow-x: auto;
  padding-bottom: 6px;
  scrollbar-width: thin;
  scrollbar-color: var(--line-2) transparent;
}

/* 行高是唯一的节次单位：外层网格的 16 行与每个日列内部的 16 行必须写成同一个值，
   否则课程卡（按行跨越）与空格子错位。改行高只改这一个数。 */
.tt {
  --tt-row: 76px;
  --tt-gap: 6px;
  display: grid;
  grid-template-columns: 104px repeat(7, minmax(0, 1fr));
  grid-template-rows: auto repeat(16, var(--tt-row));
  gap: var(--tt-gap);
  min-width: 820px;
}

.tt--header-only {
  grid-template-rows: auto;
}

.tt__corner {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 8px 4px;
  border-radius: 16px;
  background: var(--well);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.06em;
  color: var(--ink-3);
}

.tt__day {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 4px 6px;
  min-height: 52px;
  padding: 8px 6px 9px;
  border-radius: 16px;
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.3;
  color: var(--ink);
}

.tt__day.is-today {
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--accent) 35%, transparent);
  color: var(--accent-deep);
}

.tt__today-badge {
  padding: 1px 8px;
  border-radius: var(--r-pill);
  background: var(--accent);
  color: var(--accent-ink);
  font-size: 11px;
  font-weight: 650;
  line-height: 1.5;
}

.tt__off-badge,
.tt-mobile-off-badge {
  font-size: 11px;
}

.tt__time {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 2px;
  min-height: var(--tt-row);
  padding: 6px 4px;
  border-radius: 16px;
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  color: var(--ink-3);
}

.tt__time b {
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1.3;
  color: var(--ink);
}

.tt__clock-hint {
  font-size: 11px;
  line-height: 1.35;
  text-align: center;
  color: var(--ink-3);
}

.tt__day-col {
  display: grid;
  grid-template-rows: repeat(16, var(--tt-row));
  row-gap: var(--tt-gap);
  column-gap: var(--tt-gap);
  min-width: 0;
}

.tt__cell {
  min-height: var(--tt-row);
  min-width: 0;
  border-radius: 16px;
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  z-index: 0;
}

.tt__cell.is-today {
  background: color-mix(in srgb, var(--accent) 6%, transparent);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--accent) 18%, transparent);
}

/* ---------- 课程卡：面色 16% + 左侧色条 + 同色内描边 ---------- */
.tt-course {
  position: relative;
  z-index: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 9px 10px 9px 14px;
  border-radius: 16px;
  overflow: hidden;
  background: color-mix(in srgb, var(--c) 16%, var(--card-solid));
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--c) 28%, transparent);
  color: var(--ink);
  transition: box-shadow var(--dur-fast) var(--ease);
}

.tt-course::before {
  content: "";
  position: absolute;
  left: 0;
  top: 10px;
  bottom: 10px;
  width: 4px;
  border-radius: 0 4px 4px 0;
  background: var(--c);
}

.tt-course:hover {
  box-shadow:
    0 14px 24px -16px color-mix(in srgb, var(--c) 60%, transparent),
    inset 0 0 0 1px color-mix(in srgb, var(--c) 45%, transparent);
}

.tt-course b {
  display: block;
  font-size: 13px;
  font-weight: 650;
  line-height: 1.35;
  color: var(--ink);
  word-break: break-word;
}

.tt-course__meta {
  font-size: 11px;
  line-height: 1.4;
  color: var(--ink-2);
}

.tt-course__clock,
.tt-course__detail {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  line-height: 1.4;
  color: var(--ink-3);
  word-break: break-word;
}

.tt-course__clock svg,
.tt-course__detail svg {
  flex: none;
}

.tt-course__campus {
  align-self: flex-start;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  font-size: 11px;
}

.tt-mobile {
  display: none;
}

.tt-note {
  margin-top: 16px;
  max-width: 760px;
}

/* ---------- 移动端：按星期分组的卡片列表 ---------- */
@media (max-width: 833px) {
  .tt-wrap:not(.tt-wrap--header-only) {
    display: none;
  }

  .tt-wrap--header-only {
    display: none;
  }

  .tt-mobile {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }

  .tt-mobile-group {
    padding: 14px;
    border-radius: var(--r-lg);
    background: var(--card);
    box-shadow: var(--shadow), inset 0 0 0 1px var(--card-edge), inset 0 1px 0 var(--card-line);
  }

  .tt-mobile-group.is-today {
    box-shadow: var(--shadow), inset 0 0 0 1px color-mix(in srgb, var(--accent) 35%, transparent);
  }

  .tt-mobile-group__head {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-bottom: 12px;
    flex-wrap: wrap;
  }

  .tt-mobile-group__head h3 {
    font-size: 16px;
    font-weight: 650;
    line-height: 1.3;
    color: var(--ink);
  }

  .tt-mobile-group.is-today .tt-mobile-group__head h3 {
    color: var(--accent-deep);
  }

  .tt-list {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }

  .tt-mobile-card {
    position: relative;
    display: flex;
    gap: 14px;
    min-height: 56px;
    padding: 12px 14px 12px 16px;
    border-radius: var(--r-md);
    overflow: hidden;
    background: color-mix(in srgb, var(--c) 16%, var(--card-solid));
    box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--c) 28%, transparent);
  }

  .tt-mobile-card::before {
    content: "";
    position: absolute;
    left: 0;
    top: 12px;
    bottom: 12px;
    width: 4px;
    border-radius: 0 4px 4px 0;
    background: var(--c);
  }

  .tt-mobile-time {
    flex: 0 0 96px;
    display: flex;
    flex-direction: column;
    gap: 2px;
    font-size: 11.5px;
    line-height: 1.4;
    color: var(--ink-3);
  }

  .tt-mobile-time b {
    font-size: 13px;
    font-weight: 600;
    line-height: 1.35;
    color: var(--ink);
  }

  .tt-mobile-body {
    display: flex;
    flex-direction: column;
    gap: 4px;
    min-width: 0;
  }

  .tt-mobile-title-row {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }

  .tt-mobile-title-row b {
    font-size: 14.5px;
    font-weight: 650;
    line-height: 1.4;
    color: var(--ink);
  }

  .tt-mobile-meta {
    display: flex;
    align-items: center;
    gap: 5px;
    font-size: 12px;
    line-height: 1.45;
    color: var(--ink-2);
  }

  .tt-mobile-meta svg {
    flex: none;
  }

  .tt-empty {
    padding: 16px;
    border-radius: var(--r-md);
    background: var(--well);
    box-shadow: inset 0 0 0 1px var(--well-line);
    text-align: center;
    font-size: 12.5px;
    color: var(--ink-3);
  }
}
</style>
