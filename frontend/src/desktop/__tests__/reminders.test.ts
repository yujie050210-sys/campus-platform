import { afterEach, describe, expect, it, vi } from "vitest";
import {
  buildDesktopReminders,
  clearDesktopRemindersOnShell,
  REMINDERS_MAX_ITEMS,
  REMINDERS_MAX_PAYLOAD_BYTES,
  sanitizeReminderRoutePath,
} from "../reminders";
import type { AcademicTimetableResponse } from "../../api/types";
import type { LocalStudyTask } from "../../offline/types";

function makeTask(overrides: Partial<LocalStudyTask> = {}): LocalStudyTask {
  return {
    client_uuid: "task-uuid-1",
    server_id: 10,
    local_id: 10,
    local_pending: 0,
    plan_client_uuid: null,
    plan_server_id: null,
    title: "提交数据结构实验报告",
    scheduled_date: "2026-12-01",
    planned_start_time: null,
    estimated_minutes: 30,
    priority: "high",
    status: "todo",
    kind: "deadline",
    due_at: new Date(Date.UTC(2026, 11, 1, 12, 0, 0)).toISOString(),
    version: 1,
    sync_seq: 1,
    completed_at: null,
    deleted_at: null,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
    ...overrides,
  };
}

describe("M4-A desktop/reminders.ts", () => {
  afterEach(() => {
    delete window.__TAURI__;
    vi.restoreAllMocks();
  });

  it("computes 48h class_soon (15m before) & ddl_due reminders and filters out-of-window / completed / off-days", () => {
    const now = new Date(2026, 11, 1, 7, 30, 0, 0).getTime(); // Tue 07:30 local
    const timetable: AcademicTimetableResponse = {
      term: "2026-2027-1",
      today: "2026-12-01",
      weekday: 2,
      term_start_date: "2026-11-23",
      total_weeks: 18,
      current_week: 2,
      campus: "红河",
      sections: [
        { section_no: 1, start_time: "08:00", end_time: "08:45" },
        { section_no: 3, start_time: "10:00", end_time: "10:45" },
      ],
      off_days: [{ date: "2026-12-02", weekday: 3, kind: "holiday", label: "休假" }],
      meetings: [
        {
          weekday: 2,
          section_start: 1,
          section_end: 2,
          course_name: "高等数学\u0007",
          teacher: "张老师",
          location: "知津楼A101",
          campus: "红河",
          weeks_csv: "1-16",
          weeks: [1, 2, 3],
        },
        {
          weekday: 3, // 2026-12-02 is an off_day -> must be skipped
          section_start: 3,
          section_end: 4,
          course_name: "大学英语",
          teacher: "李老师",
          location: "B202",
          campus: "红河",
          weeks_csv: "1-16",
          weeks: [1, 2, 3],
        },
      ],
    };

    const items = buildDesktopReminders({
      nowMs: now,
      timetable,
      notifyBeforeClassMinutes: 15,
      notifyDdlEnabled: true,
      tasks: [
        makeTask({
          server_id: 1,
          title: "实验报告",
          due_at: new Date(now + 3_600_000).toISOString(),
        }),
        makeTask({
          server_id: 2,
          title: "已完成DDL",
          status: "done",
          due_at: new Date(now + 3_600_000).toISOString(),
        }),
        makeTask({
          server_id: 3,
          title: "超过48小时DDL",
          due_at: new Date(now + 72 * 3_600_000).toISOString(),
        }),
      ],
    });

    expect(items).toHaveLength(2);
    expect(items[0].kind).toBe("class_soon");
    expect(items[0].title).toContain("高等数学");
    expect(items[0].title).not.toContain("\u0007");
    expect(items[0].due_at_ms).toBe(new Date(2026, 11, 1, 7, 45, 0, 0).getTime());
    expect(items[0].route_path).toBe("/timetable");

    expect(items[1].kind).toBe("ddl_due");
    expect(items[1].title).toContain("实验报告");
    expect(items[1].route_path).toBe("/today");
  });

  it("caps output at <=200 items and <=256 KiB and validates internal route_path whitelist", () => {
    const now = Date.now();
    const tasks: LocalStudyTask[] = Array.from({ length: 260 }, (_, idx) =>
      makeTask({
        client_uuid: `u-${idx}`,
        server_id: idx + 1,
        title: `任务-${idx}-` + "X".repeat(200),
        due_at: new Date(now + (idx + 1) * 60_000).toISOString(),
      }),
    );

    const items = buildDesktopReminders({ nowMs: now, tasks });
    expect(items.length).toBeLessThanOrEqual(REMINDERS_MAX_ITEMS);
    const bytes = new TextEncoder().encode(JSON.stringify({ items })).byteLength;
    expect(bytes).toBeLessThanOrEqual(REMINDERS_MAX_PAYLOAD_BYTES);
    expect(items.every((i) => Array.from(i.title).length <= 120)).toBe(true);
    expect(items.every((i) => Array.from(i.body).length <= 300)).toBe(true);
    expect(items.every((i) => /^[A-Za-z0-9:._-]{1,128}$/.test(i.dedup_key))).toBe(true);

    expect(sanitizeReminderRoutePath("/timetable")).toBe("/timetable");
    expect(sanitizeReminderRoutePath("//evil.com/phish")).toBeNull();
    expect(sanitizeReminderRoutePath("https://evil.com")).toBeNull();
    expect(sanitizeReminderRoutePath("/a\\b")).toBeNull();
    expect(sanitizeReminderRoutePath("/a\nb")).toBeNull();
  });

  it("clearDesktopRemindersOnShell sends empty list to Rust desktop_reminders_sync", async () => {
    const invoke = vi.fn().mockResolvedValue({ accepted: 0, rejected: 0 });
    window.__TAURI__ = {
      core: { invoke },
      event: { listen: vi.fn().mockResolvedValue(() => {}) },
      window: {
        getCurrentWindow: () => ({
          startDragging: vi.fn(),
          minimize: vi.fn(),
          toggleMaximize: vi.fn(),
          close: vi.fn(),
          isMaximized: vi.fn(),
        }),
      },
    };
    await clearDesktopRemindersOnShell();
    expect(invoke).toHaveBeenCalledWith("desktop_reminders_sync", { req: { items: [] } });
  });
});
