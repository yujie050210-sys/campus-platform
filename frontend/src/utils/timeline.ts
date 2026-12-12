import type {
  AcademicBellSection,
  AcademicCalendarCurrentResponse,
  AcademicTimetableMeeting,
  AcademicTimetableResponse,
  PreferencePeriod,
  Task,
} from "../api/types";
import { computeWeekInfo, type WeekInfo } from "../stores/preferences";

export const BIZ_TIMEZONE = "Asia/Shanghai";
export const BIZ_OFFSET_MS = 8 * 60 * 60 * 1000;
const MS_PER_DAY = 86_400_000;
const WEEKDAY_LABELS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"] as const;

/**
 * 将任意 Date / 时间戳 / ISO 字符串转换为 Asia/Shanghai 业务日 YYYY-MM-DD。
 * 绝不依赖宿主系统的 getTimezoneOffset()。
 */
export function toBizDateISO(input: Date | string | number = new Date()): string {
  const ms =
    input instanceof Date
      ? input.getTime()
      : typeof input === "number"
        ? input
        : Date.parse(normalizeIsoWithUtc(input));
  if (!Number.isFinite(ms)) {
    return toBizDateISO(new Date());
  }
  const shifted = new Date(ms + BIZ_OFFSET_MS);
  const y = shifted.getUTCFullYear();
  const m = String(shifted.getUTCMonth() + 1).padStart(2, "0");
  const d = String(shifted.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function normalizeIsoWithUtc(raw: string): string {
  const s = raw.trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) {
    return `${s}T00:00:00+08:00`;
  }
  if (/(?:Z|[+-]\d{2}:\d{2})$/i.test(s)) {
    return s;
  }
  return `${s}Z`;
}

/**
 * 将 Asia/Shanghai 业务日 YYYY-MM-DD 的 00:00:00 转换为 UTC 毫秒时间戳。
 */
export function bizDateStartUtcMs(isoDate: string): number {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate.trim());
  if (!m) return NaN;
  const y = Number(m[1]);
  const mo = Number(m[2]);
  const d = Number(m[3]);
  return Date.UTC(y, mo - 1, d, 0, 0, 0, 0) - BIZ_OFFSET_MS;
}

/**
 * 将 Asia/Shanghai 业务日期 + 本地时刻（HH:MM 或 HH:MM:SS）转换为 UTC ISO 字符串。
 */
export function bizDateTimeToUtcIso(isoDate: string, timeStr = "23:59"): string {
  const baseMs = bizDateStartUtcMs(isoDate);
  if (!Number.isFinite(baseMs)) return new Date().toISOString();
  const parsed = parseTimeParts(timeStr);
  const h = parsed?.hour ?? 23;
  const min = parsed?.minute ?? 59;
  const sec = parsed?.second ?? 0;
  return new Date(baseMs + (h * 3600 + min * 60 + sec) * 1000).toISOString();
}

/**
 * 将 UTC ISO 字符串转换为 Asia/Shanghai 业务日期与时刻。
 */
export function utcIsoToBizParts(
  utcIso: string | null | undefined,
): { date: string; time: string; display: string } | null {
  if (!utcIso) return null;
  const ms = Date.parse(normalizeIsoWithUtc(utcIso));
  if (!Number.isFinite(ms)) return null;
  const shifted = new Date(ms + BIZ_OFFSET_MS);
  const y = shifted.getUTCFullYear();
  const mo = String(shifted.getUTCMonth() + 1).padStart(2, "0");
  const d = String(shifted.getUTCDate()).padStart(2, "0");
  const h = String(shifted.getUTCHours()).padStart(2, "0");
  const min = String(shifted.getUTCMinutes()).padStart(2, "0");
  return {
    date: `${y}-${mo}-${d}`,
    time: `${h}:${min}`,
    display: `${mo}-${d} ${h}:${min}`,
  };
}

/**
 * 业务日加减天数（纯公历计算，不受宿主时区影响）。
 */
export function addBizDays(isoDate: string, deltaDays: number): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate.trim());
  if (!m) return toBizDateISO();
  const dt = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + deltaDays));
  const y = dt.getUTCFullYear();
  const mo = String(dt.getUTCMonth() + 1).padStart(2, "0");
  const d = String(dt.getUTCDate()).padStart(2, "0");
  return `${y}-${mo}-${d}`;
}

/**
 * 返回业务日的星期（1=周一 ... 7=周日）。
 */
export function bizWeekday1to7(isoDate: string): number {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate.trim());
  if (!m) return 1;
  const dow = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]))).getUTCDay();
  return dow === 0 ? 7 : dow;
}

/**
 * 返回业务日的中文星期标签（周一..周日）。
 */
export function bizWeekdayLabel(isoDate: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate.trim());
  if (!m) return "";
  const dow = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]))).getUTCDay();
  return WEEKDAY_LABELS[dow] ?? "";
}

/**
 * 计算今日 DDL 展示窗口 [today_local_start - 7d, today_local_start + 8d) 的 UTC 毫秒边界。
 */
export function deadlineWindowUtcBounds(todayBizDate: string): {
  startUtcMs: number;
  endUtcMs: number;
} {
  const todayStart = bizDateStartUtcMs(todayBizDate);
  return {
    startUtcMs: todayStart - 7 * MS_PER_DAY,
    endUtcMs: todayStart + 8 * MS_PER_DAY,
  };
}

export function formatDeadlineCountdown(
  dueAtUtcIso: string | null | undefined,
  nowMs: number = Date.now(),
): { label: string; isOverdue: boolean; isUrgent: boolean } {
  if (!dueAtUtcIso) {
    return { label: "未设截止", isOverdue: false, isUrgent: false };
  }
  const dueMs = Date.parse(normalizeIsoWithUtc(dueAtUtcIso));
  if (!Number.isFinite(dueMs)) {
    return { label: "时间无效", isOverdue: false, isUrgent: false };
  }
  const diffMs = dueMs - nowMs;
  if (diffMs < 0) {
    const overHours = Math.floor(Math.abs(diffMs) / 3_600_000);
    if (overHours < 24) {
      return {
        label: overHours <= 0 ? "刚刚逾期" : `已逾期 ${overHours} 小时`,
        isOverdue: true,
        isUrgent: true,
      };
    }
    const overDays = Math.floor(overHours / 24);
    return { label: `已逾期 ${overDays} 天`, isOverdue: true, isUrgent: true };
  }
  const leftHours = Math.floor(diffMs / 3_600_000);
  if (leftHours < 1) {
    const leftMins = Math.max(1, Math.ceil(diffMs / 60_000));
    return { label: `剩 ${leftMins} 分钟`, isOverdue: false, isUrgent: true };
  }
  if (leftHours < 24) {
    return { label: `剩 ${leftHours} 小时`, isOverdue: false, isUrgent: true };
  }
  const leftDays = Math.floor(leftHours / 24);
  return {
    label: `剩 ${leftDays} 天`,
    isOverdue: false,
    isUrgent: leftDays <= 2,
  };
}

function parseTimeParts(
  raw: string | null | undefined,
): { hour: number; minute: number; second: number } | null {
  if (!raw) return null;
  const m = /^(\d{1,2}):(\d{2})(?::(\d{2}))?$/.exec(raw.trim());
  if (!m) return null;
  const hour = Number(m[1]);
  const minute = Number(m[2]);
  const second = m[3] ? Number(m[3]) : 0;
  if (
    !Number.isInteger(hour) ||
    !Number.isInteger(minute) ||
    !Number.isInteger(second) ||
    hour < 0 ||
    hour > 23 ||
    minute < 0 ||
    minute > 59 ||
    second < 0 ||
    second > 59
  ) {
    return null;
  }
  return { hour, minute, second };
}

export function parseTimeToMinutes(raw: string | null | undefined): number | null {
  const parts = parseTimeParts(raw);
  if (!parts) return null;
  return parts.hour * 60 + parts.minute;
}

export function formatMinutesToHHMM(totalMinutes: number): string {
  const clamped = Math.max(0, Math.min(23 * 60 + 59, Math.floor(totalMinutes)));
  const h = Math.floor(clamped / 60);
  const m = clamped % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}

export function resolvePeriodTimes(
  customPeriods?: PreferencePeriod[] | null,
  timetableSections?: AcademicBellSection[] | null,
): Map<number, { start_time: string; end_time: string }> {
  const map = new Map<number, { start_time: string; end_time: string }>();
  if (Array.isArray(timetableSections)) {
    for (const sec of timetableSections) {
      if (
        Number.isInteger(sec.section_no) &&
        sec.section_no > 0 &&
        parseTimeToMinutes(sec.start_time) != null &&
        parseTimeToMinutes(sec.end_time) != null
      ) {
        map.set(sec.section_no, {
          start_time: sec.start_time.slice(0, 5),
          end_time: sec.end_time.slice(0, 5),
        });
      }
    }
  }
  // 用户自定义作息严格优先于课表默认作息
  if (Array.isArray(customPeriods)) {
    for (const sec of customPeriods) {
      if (
        Number.isInteger(sec.section_no) &&
        sec.section_no > 0 &&
        parseTimeToMinutes(sec.start_time) != null &&
        parseTimeToMinutes(sec.end_time) != null
      ) {
        map.set(sec.section_no, {
          start_time: sec.start_time.slice(0, 5),
          end_time: sec.end_time.slice(0, 5),
        });
      }
    }
  }
  return map;
}

function parseWeeksCsv(csv: string | null | undefined): Set<number> {
  const set = new Set<number>();
  if (!csv) return set;
  for (const part of csv.split(/[，,、\s]+/)) {
    const trimmed = part.trim();
    if (!trimmed) continue;
    const range = /^(\d+)-(\d+)$/.exec(trimmed);
    if (range) {
      const a = Number(range[1]);
      const b = Number(range[2]);
      for (let w = a; w <= b && w <= 40; w += 1) set.add(w);
    } else if (/^\d+$/.test(trimmed)) {
      set.add(Number(trimmed));
    }
  }
  return set;
}

function meetingHitsWeek(meeting: AcademicTimetableMeeting, weekNumber: number): boolean {
  if (Array.isArray(meeting.weeks) && meeting.weeks.length > 0) {
    return meeting.weeks.includes(weekNumber);
  }
  if (meeting.weeks_csv) {
    return parseWeeksCsv(meeting.weeks_csv).has(weekNumber);
  }
  return false;
}

export interface TimelineCourseBlock {
  key: string;
  course_name: string;
  teacher: string | null;
  location: string | null;
  weekday: number;
  section_start: number;
  section_end: number;
  sectionLabel: string;
  startTime: string | null;
  endTime: string | null;
  startMinutes: number | null;
  endMinutes: number | null;
  hasClockTime: boolean;
}

/**
 * 复用 M3-B `computeWeekInfo`，向其传入确定落在目标 Asia/Shanghai 业务日中午（+08:00 12:00）的
 * UTC 瞬时值 `bizDateStartUtcMs(isoDate) + 12h`，完全免疫宿主本地时区偏移。
 */
export function computeDateWeekInfo(
  isoDate: string,
  termStartMonday: string | null | undefined,
  calendar: AcademicCalendarCurrentResponse | null | undefined,
): WeekInfo {
  const startUtcMs = bizDateStartUtcMs(isoDate);
  const bizNoonInstant = Number.isNaN(startUtcMs)
    ? new Date()
    : new Date(startUtcMs + 12 * 3600_000);
  return computeWeekInfo(termStartMonday, calendar, bizNoonInstant);
}

/**
 * 纯函数：根据目标业务日、课表数据、周次配置与作息表生成当日真实课程块。
 * - off_days（holiday/suspension）、学期外、未配置周次、weeks_csv 不命中时返回空数组。
 * - 无作息配置时仅显示节次（hasClockTime=false），绝不伪造 08:00。
 */
export function getDailyCourses(params: {
  date: string;
  timetable: AcademicTimetableResponse | null | undefined;
  termStartMonday?: string | null;
  calendar?: AcademicCalendarCurrentResponse | null;
  customPeriods?: PreferencePeriod[] | null;
}): TimelineCourseBlock[] {
  const { date, timetable, termStartMonday, calendar, customPeriods } = params;
  if (!timetable || !Array.isArray(timetable.meetings) || timetable.meetings.length === 0) {
    return [];
  }

  // 节假日/停课日不生成课程
  const isOffDay = (timetable.off_days ?? []).some(
    (d) => d.date === date && (d.kind === "holiday" || d.kind === "suspension"),
  );
  if (isOffDay) return [];

  const effectiveCalendar: AcademicCalendarCurrentResponse | null =
    calendar ??
    (timetable.term_start_date &&
    typeof timetable.total_weeks === "number" &&
    timetable.total_weeks > 0
      ? {
          term: timetable.term,
          today: timetable.today,
          weekday: timetable.weekday,
          term_start_date: timetable.term_start_date,
          total_weeks: timetable.total_weeks,
          current_week: timetable.current_week,
          status: "in_term",
          source: "academic_calendar",
        }
      : null);

  const weekInfo = computeDateWeekInfo(date, termStartMonday, effectiveCalendar);
  if (weekInfo.status !== "in_term" || weekInfo.weekNumber == null) {
    return [];
  }

  const weekday = bizWeekday1to7(date);
  const periodMap = resolvePeriodTimes(customPeriods, timetable.sections);
  const blocks: TimelineCourseBlock[] = [];

  for (const m of timetable.meetings) {
    if (m.weekday !== weekday) continue;
    if (!meetingHitsWeek(m, weekInfo.weekNumber)) continue;

    const startPeriod = periodMap.get(m.section_start);
    const endPeriod = periodMap.get(m.section_end);
    const startMin = startPeriod ? parseTimeToMinutes(startPeriod.start_time) : null;
    const endMin = endPeriod ? parseTimeToMinutes(endPeriod.end_time) : null;
    const hasClockTime = startMin != null && endMin != null && endMin > startMin;

    const sectionLabel =
      m.section_start === m.section_end
        ? `第 ${m.section_start} 节`
        : `第 ${m.section_start}-${m.section_end} 节`;

    blocks.push({
      key: `${m.course_name}:${m.weekday}:${m.section_start}-${m.section_end}:${m.location ?? ""}`,
      course_name: m.course_name,
      teacher: m.teacher ?? null,
      location: m.location ?? null,
      weekday: m.weekday,
      section_start: m.section_start,
      section_end: m.section_end,
      sectionLabel,
      startTime: hasClockTime ? startPeriod!.start_time : null,
      endTime: hasClockTime ? endPeriod!.end_time : null,
      startMinutes: hasClockTime ? startMin : null,
      endMinutes: hasClockTime ? endMin : null,
      hasClockTime,
    });
  }

  blocks.sort(
    (a, b) =>
      a.section_start - b.section_start ||
      a.section_end - b.section_end ||
      a.course_name.localeCompare(b.course_name),
  );
  return blocks;
}

/**
 * 半开区间冲突判定：[aStart, aEnd) 与 [bStart, bEnd) 重叠当且仅当 aStart < bEnd && bStart < aEnd。
 * 首尾相接（如 09:40 结束与 09:40 开始）不判定为冲突。
 */
export function hasHalfOpenOverlap(
  aStart: number,
  aEnd: number,
  bStart: number,
  bEnd: number,
): boolean {
  return aStart < bEnd && bStart < aEnd;
}

export function detectTaskCourseConflicts(
  task: { planned_start_time: string | null | undefined; estimated_minutes: number },
  courses: TimelineCourseBlock[],
): TimelineCourseBlock[] {
  const tStart = parseTimeToMinutes(task.planned_start_time);
  if (tStart == null) return [];
  const duration = Math.max(1, Number(task.estimated_minutes) || 30);
  const tEnd = tStart + duration;
  return courses.filter(
    (c) =>
      c.hasClockTime &&
      c.startMinutes != null &&
      c.endMinutes != null &&
      hasHalfOpenOverlap(tStart, tEnd, c.startMinutes, c.endMinutes),
  );
}

export type TodayTimelineItem =
  | {
      type: "course";
      key: string;
      sortMinutes: number;
      course: TimelineCourseBlock;
    }
  | {
      type: "task";
      key: string;
      sortMinutes: number;
      task: Task;
      displayTime: string;
      isSuggestedTime: boolean;
      conflicts: TimelineCourseBlock[];
    };

/**
 * 将当日任务与课程排布为统一时间轴：
 * - 有 planned_start_time 的任务严格按真实时刻展示并检测课程冲突；
 * - 无 planned_start_time 的任务按建议时段顺延并尽量避开已知课程时段。
 */
export function buildTodayTimeline(
  tasks: Task[],
  courses: TimelineCourseBlock[],
): TodayTimelineItem[] {
  const occupied: Array<{ start: number; end: number }> = [];
  for (const c of courses) {
    if (c.hasClockTime && c.startMinutes != null && c.endMinutes != null) {
      occupied.push({ start: c.startMinutes, end: c.endMinutes });
    }
  }

  const timedTasks: Task[] = [];
  const untimedTasks: Task[] = [];
  for (const t of tasks) {
    if (parseTimeToMinutes(t.planned_start_time) != null) {
      timedTasks.push(t);
      const start = parseTimeToMinutes(t.planned_start_time)!;
      occupied.push({ start, end: start + Math.max(5, t.estimated_minutes || 30) });
    } else {
      untimedTasks.push(t);
    }
  }

  occupied.sort((a, b) => a.start - b.start || a.end - b.end);

  const items: TodayTimelineItem[] = [];

  for (const c of courses) {
    items.push({
      type: "course",
      key: `course:${c.key}`,
      sortMinutes: c.hasClockTime && c.startMinutes != null ? c.startMinutes : c.section_start * 50,
      course: c,
    });
  }

  for (const t of timedTasks) {
    const startMin = parseTimeToMinutes(t.planned_start_time)!;
    items.push({
      type: "task",
      key: `task:${t.id}`,
      sortMinutes: startMin,
      task: t,
      displayTime: formatMinutesToHHMM(startMin),
      isSuggestedTime: false,
      conflicts: detectTaskCourseConflicts(t, courses),
    });
  }

  let cursor = 9 * 60; // 默认从 09:00 起建议顺延
  for (const t of untimedTasks) {
    const dur = Math.max(5, t.estimated_minutes || 30);
    let candidate = cursor;
    let moved = true;
    while (moved && candidate + dur <= 23 * 60 + 30) {
      moved = false;
      for (const block of occupied) {
        if (hasHalfOpenOverlap(candidate, candidate + dur, block.start, block.end)) {
          candidate = block.end + 10;
          moved = true;
          break;
        }
      }
    }
    occupied.push({ start: candidate, end: candidate + dur });
    occupied.sort((a, b) => a.start - b.start || a.end - b.end);
    cursor = candidate + dur + 10;
    items.push({
      type: "task",
      key: `task:${t.id}`,
      sortMinutes: candidate,
      task: t,
      displayTime: formatMinutesToHHMM(candidate),
      isSuggestedTime: true,
      conflicts: [],
    });
  }

  items.sort((a, b) => a.sortMinutes - b.sortMinutes || (a.type === "course" ? -1 : 1));
  return items;
}

export interface ExtractedDeadlineClue {
  title: string;
  scheduledDate: string;
  dueTime: string;
  dueAtUtcIso: string;
  sourceText: string;
}

/**
 * 从助手回答文本中提取日期线索作为 DDL 草案（只读纯函数，绝不自动写入）。
 */
export function extractDeadlineClues(
  text: string,
  baseBizDate: string = toBizDateISO(),
): ExtractedDeadlineClue[] {
  if (!text || !text.trim()) return [];
  const results: ExtractedDeadlineClue[] = [];
  const seen = new Set<string>();
  const baseYear = Number(baseBizDate.slice(0, 4)) || 2026;
  const lines = text
    .split(/[\n。；;!！]+/)
    .map((l) => l.trim())
    .filter(Boolean);

  for (const line of lines) {
    const hasKeyword =
      /(截止|DDL|ddl|提交|上交|报名|答辩|考试|测验|汇报|作业|论文|评审|归档|完成)/i.test(line);
    if (!hasKeyword) continue;

    let scheduledDate: string | null = null;
    const isoMatch = /(\d{4})-(\d{1,2})-(\d{1,2})/.exec(line);
    const cnMatch = /(?:(\d{4})年)?(\d{1,2})月(\d{1,2})[日号]/.exec(line);
    if (isoMatch) {
      scheduledDate = `${isoMatch[1]}-${String(Number(isoMatch[2])).padStart(2, "0")}-${String(Number(isoMatch[3])).padStart(2, "0")}`;
    } else if (cnMatch) {
      const yr = cnMatch[1] ? Number(cnMatch[1]) : baseYear;
      scheduledDate = `${yr}-${String(Number(cnMatch[2])).padStart(2, "0")}-${String(Number(cnMatch[3])).padStart(2, "0")}`;
    } else if (line.includes("明天")) {
      scheduledDate = addBizDays(baseBizDate, 1);
    } else if (line.includes("后天")) {
      scheduledDate = addBizDays(baseBizDate, 2);
    }

    if (!scheduledDate) continue;

    const timeMatch = /(\d{1,2}):(\d{2})/.exec(line);
    const dueTime = timeMatch
      ? `${String(Number(timeMatch[1])).padStart(2, "0")}:${timeMatch[2]}`
      : "23:59";
    const cleanedTitle = line
      .replace(/\d{4}-\d{1,2}-\d{1,2}/g, "")
      .replace(/(?:\d{4}年)?\d{1,2}月\d{1,2}[日号]/g, "")
      .replace(/\d{1,2}:\d{2}/g, "")
      .replace(/^[•\-*\d.、\s]+/, "")
      .trim()
      .slice(0, 48);

    const title = cleanedTitle || "截止事项";
    const dedupKey = `${scheduledDate}:${dueTime}:${title}`;
    if (seen.has(dedupKey)) continue;
    seen.add(dedupKey);

    results.push({
      title,
      scheduledDate,
      dueTime,
      dueAtUtcIso: bizDateTimeToUtcIso(scheduledDate, dueTime),
      sourceText: line.slice(0, 80),
    });
    if (results.length >= 5) break;
  }

  return results;
}
