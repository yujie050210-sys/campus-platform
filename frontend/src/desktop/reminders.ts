/**
 * M4-A 桌面后台提醒同步模块（§6 / P1-05 / P2-07）。
 *
 * 职责：
 * - 从当前已打开的用户 Dexie 缓存（`study_tasks` DDL + `cached_snapshots` 课表快照）计算未来 48 小时内
 *   的课前 15 分钟（`class_soon`）与任务截止（`ddl_due`）非敏感提醒描述符；
 * - 严格在前端先行执行与 Rust `desktop.rs` 对齐的上限/字符/路径校验（≤200 项、≤256 KiB、title ≤120、
 *   body ≤300、dedup_key ≤128 正则、due_at_ms ∈ [now - 60s, now + 48h]、route_path 站内白名单）；
 * - 经由 `desktop_reminders_sync` 推送至 Rust 统一后台调度器；登出 / A→B 切换立即传空列表清空。
 */
import {
  isTauriRuntime,
  syncDesktopReminders,
  type DesktopReminderDescriptor,
  type DesktopRemindersSyncResponse,
} from "../api/desktop";
import type { AcademicTimetableResponse } from "../api/types";
import { getActiveLocalDb, getActiveOfflineUserId } from "../offline/db";
import { getAuthSessionGen } from "../offline/network";
import type { LocalStudyTask } from "../offline/types";

export const REMINDERS_MAX_ITEMS = 200;
export const REMINDERS_MAX_PAYLOAD_BYTES = 262_144;
export const REMINDER_TITLE_MAX_CHARS = 120;
export const REMINDER_BODY_MAX_CHARS = 300;
export const REMINDER_DEDUP_KEY_MAX_LEN = 128;
export const REMINDER_ROUTE_MAX_LEN = 128;
export const REMINDER_PAST_JITTER_MS = 60_000;
export const REMINDER_FUTURE_WINDOW_MS = 48 * 3_600 * 1_000;

const DEDUP_KEY_RE = /^[A-Za-z0-9:._-]{1,128}$/;
const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/g;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

function sanitizeText(raw: string, maxChars: number): string {
  const cleaned = raw.replace(CONTROL_CHAR_RE, " ").replace(/\s+/g, " ").trim();
  if (!cleaned) return "";
  const chars = Array.from(cleaned);
  return chars.length <= maxChars ? cleaned : chars.slice(0, maxChars).join("");
}

/** 严格站内路径白名单（拒绝 `//`、反斜杠、scheme `:`、控制字符与超长路径）。 */
export function sanitizeReminderRoutePath(path: string | null | undefined): string | null {
  if (typeof path !== "string") return null;
  const trimmed = path.trim();
  if (
    !trimmed ||
    trimmed.length > REMINDER_ROUTE_MAX_LEN ||
    !trimmed.startsWith("/") ||
    trimmed.startsWith("//") ||
    trimmed.includes("\\") ||
    trimmed.includes(":") ||
    /[\u0000-\u001f\u007f]/.test(trimmed)
  ) {
    return null;
  }
  return trimmed;
}

function sanitizeDedupKey(raw: string): string | null {
  const cleaned = raw.replace(/[^A-Za-z0-9:._-]/g, "_").slice(0, REMINDER_DEDUP_KEY_MAX_LEN);
  return DEDUP_KEY_RE.test(cleaned) ? cleaned : null;
}

function formatLocalDate(date: Date): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function parseHhMm(raw: string): { hour: number; minute: number } | null {
  const m = /^(\d{1,2}):(\d{2})(?::\d{2})?$/.exec(raw.trim());
  if (!m) return null;
  const hour = Number(m[1]);
  const minute = Number(m[2]);
  if (!Number.isInteger(hour) || !Number.isInteger(minute) || hour < 0 || hour > 23 || minute < 0 || minute > 59) {
    return null;
  }
  return { hour, minute };
}

function computeAcademicWeekForDate(termStartDate: string | null, targetDate: Date): number | null {
  if (!termStartDate || !ISO_DATE_RE.test(termStartDate)) return null;
  const [y, m, d] = termStartDate.split("-").map(Number);
  const start = new Date(y, m - 1, d, 0, 0, 0, 0);
  const dayStart = new Date(
    targetDate.getFullYear(),
    targetDate.getMonth(),
    targetDate.getDate(),
    0,
    0,
    0,
    0,
  );
  const diffDays = Math.floor((dayStart.getTime() - start.getTime()) / 86_400_000);
  if (diffDays < 0) return null;
  return Math.floor(diffDays / 7) + 1;
}

export interface BuildDesktopRemindersInput {
  tasks?: LocalStudyTask[];
  timetable?: AcademicTimetableResponse | null;
  notifyBeforeClassMinutes?: number;
  notifyDdlEnabled?: boolean;
  nowMs?: number;
}

/**
 * 纯函数计算未来 48 小时内合规提醒描述符（按 `due_at_ms` 升序，去重并受 200 项与 256 KiB 硬限制）。
 */
export function buildDesktopReminders(
  input: BuildDesktopRemindersInput,
): DesktopReminderDescriptor[] {
  const nowMs = input.nowMs ?? Date.now();
  const minDue = nowMs - REMINDER_PAST_JITTER_MS;
  const maxDue = nowMs + REMINDER_FUTURE_WINDOW_MS;
  const beforeClassMin = Math.max(0, Math.min(60, Math.round(input.notifyBeforeClassMinutes ?? 15)));
  const ddlEnabled = input.notifyDdlEnabled !== false;

  const candidates: DesktopReminderDescriptor[] = [];

  // 1) 课前提醒（未来 48h：覆盖今天、明天、后天三天窗口）
  const timetable = input.timetable;
  if (timetable && beforeClassMin > 0 && Array.isArray(timetable.meetings) && timetable.meetings.length > 0) {
    const sectionMap = new Map<number, { hour: number; minute: number }>();
    for (const sec of timetable.sections || []) {
      const parsed = parseHhMm(sec.start_time);
      if (parsed) sectionMap.set(sec.section_no, parsed);
    }
    const offDates = new Set((timetable.off_days || []).map((o) => o.date));
    const baseDay = new Date(nowMs);
    baseDay.setHours(0, 0, 0, 0);

    for (let offset = 0; offset <= 2; offset += 1) {
      const day = new Date(baseDay.getTime() + offset * 86_400_000);
      const dateStr = formatLocalDate(day);
      if (offDates.has(dateStr)) continue;
      // 1 = Monday .. 7 = Sunday
      const weekday = day.getDay() === 0 ? 7 : day.getDay();
      const weekNo = computeAcademicWeekForDate(timetable.term_start_date, day);
      if (
        weekNo != null &&
        typeof timetable.total_weeks === "number" &&
        timetable.total_weeks > 0 &&
        weekNo > timetable.total_weeks
      ) {
        continue;
      }

      for (const meeting of timetable.meetings) {
        if (meeting.weekday !== weekday) continue;
        if (weekNo != null && Array.isArray(meeting.weeks) && meeting.weeks.length > 0) {
          if (!meeting.weeks.includes(weekNo)) continue;
        }
        const startTime = sectionMap.get(meeting.section_start);
        if (!startTime) continue;
        const classStart = new Date(
          day.getFullYear(),
          day.getMonth(),
          day.getDate(),
          startTime.hour,
          startTime.minute,
          0,
          0,
        );
        const dueAtMs = classStart.getTime() - beforeClassMin * 60_000;
        if (dueAtMs < minDue || dueAtMs > maxDue) continue;

        const dedupKey = sanitizeDedupKey(
          `class:${dateStr}:s${meeting.section_start}:${meeting.section_end}`,
        );
        const courseTitle = sanitizeText(meeting.course_name || "课程", 80);
        const location = sanitizeText(meeting.location || "", 60);
        const hhmm = `${String(startTime.hour).padStart(2, "0")}:${String(startTime.minute).padStart(2, "0")}`;
        const title = sanitizeText(`课前提醒：${courseTitle}`, REMINDER_TITLE_MAX_CHARS);
        const body = sanitizeText(
          location
            ? `${hhmm} 上课（第 ${meeting.section_start}-${meeting.section_end} 节 · ${location}）`
            : `${hhmm} 上课（第 ${meeting.section_start}-${meeting.section_end} 节）`,
          REMINDER_BODY_MAX_CHARS,
        );
        const routePath = sanitizeReminderRoutePath("/timetable");
        if (!dedupKey || !title || !body) continue;
        candidates.push({
          dedup_key: dedupKey,
          kind: "class_soon",
          due_at_ms: dueAtMs,
          title,
          body,
          route_path: routePath,
        });
      }
    }
  }

  // 2) DDL 截止提醒（仅未完成且未删除的 deadline 任务）
  if (ddlEnabled && Array.isArray(input.tasks)) {
    for (const task of input.tasks) {
      if (!task || task.deleted_at || task.status !== "todo") continue;
      if (task.kind !== "deadline" || !task.due_at) continue;
      const dueAtMs = Date.parse(task.due_at);
      if (!Number.isFinite(dueAtMs) || dueAtMs < minDue || dueAtMs > maxDue) continue;

      const taskIdPart =
        task.server_id != null
          ? `s${task.server_id}`
          : task.client_uuid.slice(0, 36);
      const dedupKey = sanitizeDedupKey(`ddl:${taskIdPart}:${Math.floor(dueAtMs / 60_000)}`);
      const safeTaskTitle = sanitizeText(task.title || "截止任务", 90);
      const title = sanitizeText(`截止提醒：${safeTaskTitle}`, REMINDER_TITLE_MAX_CHARS);
      const dueDate = new Date(dueAtMs);
      const timeLabel = `${String(dueDate.getMonth() + 1).padStart(2, "0")}-${String(dueDate.getDate()).padStart(2, "0")} ${String(dueDate.getHours()).padStart(2, "0")}:${String(dueDate.getMinutes()).padStart(2, "0")}`;
      const body = sanitizeText(
        `任务「${safeTaskTitle}」将于 ${timeLabel} 截止，请及时处理。`,
        REMINDER_BODY_MAX_CHARS,
      );
      const routePath = sanitizeReminderRoutePath("/today");
      if (!dedupKey || !title || !body) continue;
      candidates.push({
        dedup_key: dedupKey,
        kind: "ddl_due",
        due_at_ms: dueAtMs,
        title,
        body,
        route_path: routePath,
      });
    }
  }

  candidates.sort((a, b) => a.due_at_ms - b.due_at_ms || a.dedup_key.localeCompare(b.dedup_key));

  const seen = new Set<string>();
  const accepted: DesktopReminderDescriptor[] = [];
  const encoder = new TextEncoder();
  // 预留外层 JSON `{"items":[...]}` 开销
  let totalBytes = 16;

  for (const item of candidates) {
    if (accepted.length >= REMINDERS_MAX_ITEMS) break;
    if (seen.has(item.dedup_key)) continue;
    const itemBytes = encoder.encode(JSON.stringify(item)).byteLength + 1;
    if (totalBytes + itemBytes > REMINDERS_MAX_PAYLOAD_BYTES) break;
    seen.add(item.dedup_key);
    accepted.push(item);
    totalBytes += itemBytes;
  }

  return accepted;
}

/**
 * 读取当前活跃用户的 Dexie 本地缓存并同步未来 48h 提醒至 Rust 调度器。
 * 严格校验 `authGen` 与 `userId`，避免跨账号或未水合前越界读取 Dexie。
 */
export async function syncDesktopRemindersFromLocal(opts?: {
  userId?: number | null;
  authGen?: number;
  nowMs?: number;
}): Promise<DesktopRemindersSyncResponse | null> {
  if (!isTauriRuntime()) return null;
  const expectedGen = opts?.authGen ?? getAuthSessionGen();
  const db = getActiveLocalDb();
  const activeUid = getActiveOfflineUserId();
  if (!db || activeUid == null) return null;
  if (opts?.userId != null && opts.userId !== activeUid) return null;
  if (getAuthSessionGen() !== expectedGen) return null;

  try {
    const [tasks, prefRows, snapshots] = await Promise.all([
      db.study_tasks.toArray(),
      db.user_preferences.toArray(),
      db.cached_snapshots.toArray(),
    ]);
    if (
      getAuthSessionGen() !== expectedGen ||
      getActiveLocalDb() !== db ||
      getActiveOfflineUserId() !== activeUid
    ) {
      return null;
    }

    const prefRow = prefRows[0];
    const notifyBeforeClassMinutes =
      typeof prefRow?.notify_before_class_minutes === "number"
        ? prefRow.notify_before_class_minutes
        : 15;
    const notifyDdlEnabled =
      typeof prefRow?.notify_ddl_enabled === "boolean" ? prefRow.notify_ddl_enabled : true;

    let timetable: AcademicTimetableResponse | null = null;
    const currentTerm = typeof prefRow?.current_term === "string" ? prefRow.current_term : "";
    if (currentTerm) {
      const exactSnap = snapshots.find((s) => s.cache_key === `timetable:${currentTerm}`);
      if (exactSnap?.data && typeof exactSnap.data === "object") {
        timetable = exactSnap.data as AcademicTimetableResponse;
      }
    }
    if (!timetable) {
      const anyTimetable = snapshots
        .filter((s) => s.cache_key.startsWith("timetable:"))
        .sort((a, b) => (b.updated_at || "").localeCompare(a.updated_at || ""))[0];
      if (anyTimetable?.data && typeof anyTimetable.data === "object") {
        timetable = anyTimetable.data as AcademicTimetableResponse;
      }
    }

    const items = buildDesktopReminders({
      tasks,
      timetable,
      notifyBeforeClassMinutes,
      notifyDdlEnabled,
      nowMs: opts?.nowMs,
    });
    return await syncDesktopReminders(items);
  } catch {
    return null;
  }
}

/** 登出、401 或 A→B 切换时立即清空 Rust 侧全部后台提醒定时器。 */
export async function clearDesktopRemindersOnShell(): Promise<void> {
  if (!isTauriRuntime()) return;
  try {
    await syncDesktopReminders([]);
  } catch {
    /* ignore cleanup failure */
  }
}
