import "fake-indexeddb/auto";
import { afterEach, describe, expect, it } from "vitest";
import type { AcademicTimetableResponse, Task, TodayResponse } from "../../api/types";
import {
  CampusLocalDB,
  closeActiveUserDb,
  getRuntimeAuthEpoch,
  openUserDb,
} from "../../offline/db";
import {
  cacheTodayFromRest,
  createTaskLocal,
  getScheduleWeekLocal,
  getTodayLocal,
} from "../../offline/repository";
import {
  addBizDays,
  bizDateStartUtcMs,
  bizDateTimeToUtcIso,
  buildTodayTimeline,
  computeDateWeekInfo,
  deadlineWindowUtcBounds,
  detectTaskCourseConflicts,
  extractDeadlineClues,
  getDailyCourses,
  hasHalfOpenOverlap,
  toBizDateISO,
  utcIsoToBizParts,
} from "../../utils/timeline";

const openDbs: CampusLocalDB[] = [];

afterEach(async () => {
  await closeActiveUserDb();
  while (openDbs.length > 0) {
    const db = openDbs.pop()!;
    await db.delete();
  }
});

describe("M3-C timeline Asia/Shanghai & course conflict pure functions", () => {
  it("converts midnight +/-30m UTC instants to exact Asia/Shanghai business dates", () => {
    // 2026-11-28T15:30:00Z = 2026-11-28 23:30 +08:00
    expect(toBizDateISO("2026-11-28T15:30:00Z")).toBe("2026-11-28");
    // 2026-11-28T16:30:00Z = 2026-11-29 00:30 +08:00
    expect(toBizDateISO("2026-11-28T16:30:00Z")).toBe("2026-11-29");
    expect(bizDateTimeToUtcIso("2026-11-29", "00:30")).toBe("2026-11-28T16:30:00.000Z");
    expect(utcIsoToBizParts("2026-11-28T16:30:00Z")).toEqual({
      date: "2026-11-29",
      time: "00:30",
      display: "11-29 00:30",
    });

    const bounds = deadlineWindowUtcBounds("2026-11-29");
    expect(bounds.startUtcMs).toBe(bizDateStartUtcMs("2026-11-22"));
    expect(bounds.endUtcMs).toBe(bizDateStartUtcMs("2026-12-07"));
  });

  it("enforces off_days, term range, weeks_csv, and period priority without fabricating 08:00", () => {
    const timetable: AcademicTimetableResponse = {
      term: "2026-2027-1",
      today: "2026-09-07",
      weekday: 1,
      term_start_date: "2026-09-07",
      total_weeks: 16,
      current_week: 1,
      campus: null,
      sections: [
        { section_no: 1, start_time: "08:00", end_time: "08:45" },
        { section_no: 2, start_time: "08:55", end_time: "09:40" },
      ],
      off_days: [{ date: "2026-09-14", weekday: 1, kind: "holiday", label: "中秋节" }],
      meetings: [
        {
          weekday: 1,
          section_start: 1,
          section_end: 2,
          course_name: "高等数学",
          teacher: "张老师",
          location: "A101",
          campus: null,
          weeks_csv: "1-2,4",
          weeks: [1, 2, 4],
        },
        {
          weekday: 1,
          section_start: 5,
          section_end: 6,
          course_name: "无作息课程",
          teacher: null,
          location: null,
          campus: null,
          weeks_csv: "1",
          weeks: [1],
        },
      ],
    };

    // 第 1 周周一：命中两门课；custom_period_times_json 优先于 timetable.sections
    const day1 = getDailyCourses({
      date: "2026-09-07",
      timetable,
      termStartMonday: "2026-09-07",
      customPeriods: [
        { section_no: 1, start_time: "08:15", end_time: "09:00" },
        { section_no: 2, start_time: "09:10", end_time: "09:55" },
      ],
    });
    expect(day1).toHaveLength(2);
    expect(day1[0].course_name).toBe("高等数学");
    expect(day1[0].startTime).toBe("08:15");
    expect(day1[0].endTime).toBe("09:55");
    expect(day1[0].hasClockTime).toBe(true);
    // 无作息配置不猜 08:00
    expect(day1[1].course_name).toBe("无作息课程");
    expect(day1[1].hasClockTime).toBe(false);
    expect(day1[1].startTime).toBeNull();

    // 节假日 off_days：课程为空
    expect(getDailyCourses({ date: "2026-09-14", timetable, termStartMonday: "2026-09-07" })).toEqual([]);
    // 第 3 周 weeks 不命中：课程为空
    expect(getDailyCourses({ date: "2026-09-21", timetable, termStartMonday: "2026-09-07" })).toEqual([]);
    // 学期外（未开学）：课程为空
    expect(getDailyCourses({ date: "2026-08-31", timetable, termStartMonday: "2026-09-07" })).toEqual([]);
  });

  it("uses half-open intervals where touching endpoints do not conflict", () => {
    expect(hasHalfOpenOverlap(480, 580, 580, 610)).toBe(false);
    expect(hasHalfOpenOverlap(480, 580, 579, 610)).toBe(true);

    const courses = [
      {
        key: "c1",
        course_name: "线性代数",
        teacher: null,
        location: null,
        weekday: 1,
        section_start: 1,
        section_end: 2,
        sectionLabel: "第 1-2 节",
        startTime: "08:00",
        endTime: "09:40",
        startMinutes: 480,
        endMinutes: 580,
        hasClockTime: true,
      },
    ];
    // 首尾相接 09:40 开始不冲突
    expect(
      detectTaskCourseConflicts({ planned_start_time: "09:40", estimated_minutes: 30 }, courses),
    ).toHaveLength(0);
    // 重叠 09:10 开始冲突
    expect(
      detectTaskCourseConflicts({ planned_start_time: "09:10", estimated_minutes: 30 }, courses),
    ).toHaveLength(1);

    const tasks: Task[] = [
      {
        id: 1,
        plan_id: null,
        plan_title: null,
        title: "定时任务",
        scheduled_date: "2026-09-07",
        planned_start_time: "09:00:00",
        estimated_minutes: 30,
        priority: "normal",
        status: "todo",
        version: 1,
        completed_at: null,
        is_overdue: false,
      },
      {
        id: 2,
        plan_id: null,
        plan_title: null,
        title: "无时刻任务",
        scheduled_date: "2026-09-07",
        planned_start_time: null,
        estimated_minutes: 30,
        priority: "normal",
        status: "todo",
        version: 1,
        completed_at: null,
        is_overdue: false,
      },
    ];
    const timeline = buildTodayTimeline(tasks, courses);
    const untimedEntry = timeline.find((i) => i.type === "task" && i.task.id === 2);
    expect(untimedEntry?.type).toBe("task");
    if (untimedEntry?.type === "task") {
      expect(untimedEntry.isSuggestedTime).toBe(true);
      // 避开 08:00-09:40 课程，顺延至 09:50
      expect(untimedEntry.displayTime).toBe("09:50");
    }
  });

  it("extracts DDL clues read-only without side effects", () => {
    const clues = extractDeadlineClues(
      "请注意：实验报告需要在 2026-12-05 18:00 前提交；另外 12月8日 期末考试报名截止。",
      "2026-11-29",
    );
    expect(clues).toHaveLength(2);
    expect(clues[0].scheduledDate).toBe("2026-12-05");
    expect(clues[0].dueTime).toBe("18:00");
    expect(clues[1].scheduledDate).toBe("2026-12-08");
  });

  it("caches today deadlines and computes offline getTodayLocal + getScheduleWeekLocal backlog", async () => {
    const db = (await openUserDb(902))!;
    openDbs.push(db);
    const today = "2026-11-29";
    const yesterday = addBizDays(today, -1);
    const nextWeekStart = addBizDays(today, -6);

    const restToday: TodayResponse = {
      date: today,
      weekday: "周日",
      tasks: [],
      unplanned: [],
      deadlines: [
        {
          id: 501,
          plan_id: null,
          plan_title: null,
          title: "计网实验 DDL",
          scheduled_date: "2026-12-02",
          planned_start_time: null,
          estimated_minutes: 30,
          priority: "high",
          status: "todo",
          kind: "deadline",
          due_at: bizDateTimeToUtcIso("2026-12-02", "23:59"),
          version: 1,
          completed_at: null,
          is_overdue: false,
        },
      ],
      plans: [],
      focus: null,
      checkin: null,
      summary: {
        start: today,
        end: today,
        days: [{ date: today, focus_seconds: 0, tasks_done: 0, checked_in: false }],
        totals: {
          focus_seconds: 0,
          tasks_done: 0,
          full_pomodoros: 0,
          checkin_days: 0,
          todo_tasks: 1,
          active_plans: 0,
        },
        streak: 0,
      },
    };

    await cacheTodayFromRest(db, restToday, 902, getRuntimeAuthEpoch());
    await createTaskLocal(db, {
      title: "历史逾期任务",
      scheduled_date: yesterday,
      estimated_minutes: 20,
    });
    await createTaskLocal(db, {
      title: "窗口内未定时任务",
      scheduled_date: today,
      estimated_minutes: 25,
    });

    const localToday = await getTodayLocal(db, today);
    expect(localToday.deadlines?.map((d) => d.title)).toContain("计网实验 DDL");

    const localWeek = await getScheduleWeekLocal(db, nextWeekStart, today);
    const backlogTitles = localWeek.backlog.map((b) => b.title);
    expect(backlogTitles).toContain("窗口内未定时任务");
    // F-06: scheduled_date < start is overdue backlog, while yesterday >= nextWeekStart with no plan/time is window unscheduled
    expect(backlogTitles).toContain("历史逾期任务");
  });

  it("R-01: computeDateWeekInfo reuses computeWeekInfo accurately across term start, week boundary, and month end under any host TZ", () => {
    const termStart = "2026-09-07"; // Monday
    // Before term
    expect(computeDateWeekInfo("2026-09-06", termStart, null).status).toBe("before_term");
    // Exact term start Monday -> Week 1
    expect(computeDateWeekInfo("2026-09-07", termStart, null)).toMatchObject({
      status: "in_term",
      weekNumber: 1,
      source: "term_start_monday",
    });
    // Adjacent week boundary: Sun Sep 13 -> Week 1, Mon Sep 14 -> Week 2
    expect(computeDateWeekInfo("2026-09-13", termStart, null).weekNumber).toBe(1);
    expect(computeDateWeekInfo("2026-09-14", termStart, null).weekNumber).toBe(2);
    // Month-end boundary: Sep 30 -> Week 4, Oct 1 -> Week 4
    expect(computeDateWeekInfo("2026-09-30", termStart, null).weekNumber).toBe(4);
    expect(computeDateWeekInfo("2026-10-01", termStart, null).weekNumber).toBe(4);
  });

  it("F-06: getScheduleWeekLocal uses scheduled_date < start for overdue backlog across past, future, and cross-week windows", async () => {
    const db = (await openUserDb(903))!;
    openDbs.push(db);
    // Create tasks spanning past week, current week, and future week
    await createTaskLocal(db, {
      title: "过去周已定时任务",
      scheduled_date: "2026-11-10",
      planned_start_time: "09:00",
      estimated_minutes: 30,
    });
    await createTaskLocal(db, {
      title: "跨周未定时任务",
      scheduled_date: "2026-11-25",
      estimated_minutes: 30,
    });
    await createTaskLocal(db, {
      title: "未来周已定时任务",
      scheduled_date: "2026-12-10",
      planned_start_time: "14:00",
      estimated_minutes: 30,
    });
    await createTaskLocal(db, {
      title: "未来周未定时任务",
      scheduled_date: "2026-12-12",
      estimated_minutes: 30,
    });

    // Future week [2026-12-07..2026-12-13]:
    // - 2026-11-10 & 2026-11-25 (< start) are in overdue backlog
    // - 2026-12-12 (in window, no plan, no start_time) is in window backlog
    // - 2026-12-10 (in window, HAS start_time) is NOT in backlog
    const futureWeek = await getScheduleWeekLocal(db, "2026-12-07", "2026-12-13");
    const futureBacklog = futureWeek.backlog.map((t) => t.title);
    expect(futureBacklog).toContain("过去周已定时任务");
    expect(futureBacklog).toContain("跨周未定时任务");
    expect(futureBacklog).toContain("未来周未定时任务");
    expect(futureBacklog).not.toContain("未来周已定时任务");

    // Past week [2026-11-09..2026-11-15]:
    // - 2026-11-10 is inside window (>= start) and HAS start_time -> NOT in backlog!
    // - 2026-11-25 & future tasks (> end) -> NOT in backlog!
    const pastWeek = await getScheduleWeekLocal(db, "2026-11-09", "2026-11-15");
    expect(pastWeek.backlog.map((t) => t.title)).toEqual([]);
  });
});
