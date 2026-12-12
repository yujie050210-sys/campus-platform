import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock("../api/client", () => {
  class ApiError extends Error {
    code: string;
    status: number;
    requestId: string;
    detail: Record<string, unknown>;
    constructor(
      code: string,
      message: string,
      status = 400,
      requestId = "",
      detail: Record<string, unknown> = {},
    ) {
      super(message);
      this.code = code;
      this.status = status;
      this.requestId = requestId;
      this.detail = detail;
    }
  }
  let seq = 0;
  return {
    api: vi.fn(),
    ApiError,
    newIdempotencyKey: () => `tt-cal-key-${++seq}`,
  };
});

import * as clientModule from "../api/client";
import type { AcademicTimetableResponse } from "../api/types";
import ImportDialog from "../components/academics/ImportDialog.vue";
import TimetablePage from "./TimetablePage.vue";

const mockedApi = vi.mocked(clientModule.api);

const mountedWrappers: ReturnType<typeof mount>[] = [];

function mountPage() {
  const wrapper = mount(TimetablePage, {
    global: {
      stubs: {
        Teleport: true,
        ImportDialog: true,
      },
    },
  });
  mountedWrappers.push(wrapper);
  return wrapper;
}

async function queryTimetable(wrapper: ReturnType<typeof mount>, term: string, campus = "") {
  await wrapper.find("#timetable-term-input").setValue(term);
  await wrapper.find("#timetable-campus-input").setValue(campus);
  await wrapper.find("form.term-form").trigger("submit");
}

function makeTimetable(overrides: Partial<AcademicTimetableResponse> = {}): AcademicTimetableResponse {
  return {
    term: "2026-2027-1",
    today: "2026-09-17",
    weekday: 4,
    term_start_date: "2026-09-07",
    total_weeks: 20,
    current_week: 2,
    campus: "default",
    sections: [],
    off_days: [],
    meetings: [],
    ...overrides,
  };
}

beforeEach(() => {
  mockedApi.mockReset();
});

afterEach(() => {
  while (mountedWrappers.length > 0) {
    mountedWrappers.pop()?.unmount();
  }
});

describe("TimetablePage B09-2 calendar, bell schedule, campus & off_days (c12 / c13)", () => {
  it("c13: defaults week filter to all, filters by current/specific week, and disables filter when current_week is null", async () => {
    mockedApi
      .mockResolvedValueOnce(
        makeTimetable({
          current_week: 3,
          total_weeks: 18,
          meetings: [
            {
              weekday: 1,
              section_start: 1,
              section_end: 2,
              course_name: "单周物理",
              teacher: "张老师",
              location: "理教 102",
              campus: "主校区",
              weeks_csv: "1,3,5",
              weeks: [1, 3, 5],
            },
            {
              weekday: 2,
              section_start: 3,
              section_end: 4,
              course_name: "双周化学",
              teacher: "李老师",
              location: "理教 204",
              campus: "主校区",
              weeks_csv: "2,4,6",
              weeks: [2, 4, 6],
            },
            {
              weekday: 5,
              section_start: 5,
              section_end: 6,
              course_name: "通识全周",
              teacher: null,
              location: null,
              campus: null,
              weeks_csv: "1,2,3,4",
              weeks: [1, 2, 3, 4],
            },
          ],
        }),
      )
      .mockResolvedValueOnce(
        makeTimetable({
          term: "2026-2027-2",
          term_start_date: null,
          total_weeks: null,
          current_week: null,
          meetings: [
            {
              weekday: 1,
              section_start: 1,
              section_end: 2,
              course_name: "无校历课程A",
              teacher: null,
              location: null,
              campus: null,
              weeks_csv: "1,3",
              weeks: [1, 3],
            },
            {
              weekday: 3,
              section_start: 3,
              section_end: 4,
              course_name: "无校历课程B",
              teacher: null,
              location: null,
              campus: null,
              weeks_csv: "2,4",
              weeks: [2, 4],
            },
          ],
        }),
      );

    const wrapper = mountPage();
    await queryTimetable(wrapper, "2026-2027-1");
    await flushPromises();

    expect(wrapper.find('[data-testid="week-status"]').text()).toContain("第 3 周");
    const filter = wrapper.find<HTMLSelectElement>('[data-testid="week-filter"]');
    expect(filter.element.disabled).toBe(false);
    expect(filter.element.value).toBe("all");
    // 默认「全部周次」不过滤，3 门课全部渲染（兼容 B09-1）
    expect(wrapper.findAll(".tt-course")).toHaveLength(3);
    expect(wrapper.text()).toContain("单周物理");
    expect(wrapper.text()).toContain("双周化学");
    expect(wrapper.text()).toContain("通识全周");

    // 切换为「本周」（第 3 周）：保留含第 3 周的课程，过滤掉双周课
    await filter.setValue("current");
    expect(wrapper.findAll(".tt-course")).toHaveLength(2);
    expect(wrapper.text()).toContain("单周物理");
    expect(wrapper.text()).toContain("通识全周");
    expect(wrapper.text()).not.toContain("双周化学");

    // 切换为「第 2 周」：保留含第 2 周的课程
    await filter.setValue("2");
    expect(wrapper.findAll(".tt-course")).toHaveLength(2);
    expect(wrapper.text()).not.toContain("单周物理");
    expect(wrapper.text()).toContain("双周化学");
    expect(wrapper.text()).toContain("通识全周");

    // 切换为第 10 周（无课周）：保留网格并提示当周暂无排课，不落入空学期 state-empty
    await filter.setValue("10");
    expect(wrapper.findAll(".tt-course")).toHaveLength(0);
    expect(wrapper.find('[data-testid="week-filter-empty"]').text()).toContain("第 10 周暂无排课");
    expect(wrapper.find('[data-testid="state-empty"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="state-populated"]').exists()).toBe(true);

    // 切换到无教学日历学期（current_week === null）：禁用筛选并显示全部课程
    await queryTimetable(wrapper, "2026-2027-2");
    await flushPromises();
    expect(wrapper.find('[data-testid="week-status"]').text()).toContain("当前周次未知");
    expect(wrapper.find<HTMLSelectElement>('[data-testid="week-filter"]').element.disabled).toBe(true);
    expect(wrapper.findAll(".tt-course")).toHaveLength(2);
    expect(wrapper.text()).toContain("无校历课程A");
    expect(wrapper.text()).toContain("无校历课程B");
  });

  it("c12: renders configured bell schedule including cross-section start-to-end and falls back when any section is missing", async () => {
    mockedApi.mockResolvedValueOnce(
      makeTimetable({
        campus: "A校区",
        sections: [
          { section_no: 1, start_time: "08:15", end_time: "09:00" },
          { section_no: 2, start_time: "09:10", end_time: "09:55" },
          { section_no: 3, start_time: "10:15", end_time: "11:00" },
          // 故意缺失第 4 节以验证跨节任一缺失回退「作息未配置」
          { section_no: 5, start_time: "14:00", end_time: "14:45" },
        ],
        meetings: [
          {
            weekday: 1,
            section_start: 1,
            section_end: 2,
            course_name: "跨节完整作息课",
            teacher: "赵老师",
            location: "东区 101",
            campus: "A校区",
            weeks_csv: "1,2",
            weeks: [1, 2],
          },
          {
            weekday: 2,
            section_start: 3,
            section_end: 4,
            course_name: "跨节缺末节作息课",
            teacher: "钱老师",
            location: "东区 102",
            campus: "A校区",
            weeks_csv: "1,2",
            weeks: [1, 2],
          },
          {
            weekday: 3,
            section_start: 5,
            section_end: 5,
            course_name: "单节完整作息课",
            teacher: null,
            location: null,
            campus: null,
            weeks_csv: "1",
            weeks: [1],
          },
        ],
      }),
    );

    const wrapper = mountPage();
    await queryTimetable(wrapper, "2026-2027-1", "A校区");
    await flushPromises();

    expect(wrapper.find('[data-testid="clock-status"]').text()).toContain("作息已配置（A校区）");

    // 左侧节次时间格：已配置显示 start–end，缺失显示「作息未配置」
    const timeCells = wrapper.findAll(".tt__time");
    expect(timeCells).toHaveLength(16);
    expect(timeCells[0].text()).toContain("08:15–09:00");
    expect(timeCells[1].text()).toContain("09:10–09:55");
    expect(timeCells[2].text()).toContain("10:15–11:00");
    expect(timeCells[3].text()).toContain("作息未配置");
    expect(timeCells[4].text()).toContain("14:00–14:45");
    expect(timeCells[5].text()).toContain("作息未配置");

    // 桌面课程卡：跨节 1-2 取第 1 节 start 到第 2 节 end；跨节 3-4 缺第 4 节 → 作息未配置
    const desktopCards = wrapper.findAll(".tt-course");
    expect(desktopCards).toHaveLength(3);
    expect(desktopCards[0].find('[data-testid="course-clock"]').text()).toContain("08:15–09:55");
    expect(desktopCards[1].find('[data-testid="course-clock"]').text()).toContain("作息未配置");
    expect(desktopCards[2].find('[data-testid="course-clock"]').text()).toContain("14:00–14:45");

    // 移动端卡片同步遵循跨节首 start..末 end 与缺失回退规则
    const mobileCards = wrapper.findAll(".tt-mobile-card");
    expect(mobileCards).toHaveLength(3);
    expect(mobileCards[0].find(".tt-mobile-time").text()).toContain("08:15–09:55");
    expect(mobileCards[1].find(".tt-mobile-time").text()).toContain("作息未配置");
    expect(mobileCards[2].find(".tt-mobile-time").text()).toContain("14:00–14:45");
  });

  it("c12: forwards optional campus parameter, keeps default empty clean, shows campus badges, and preserves campus on @committed", async () => {
    mockedApi
      .mockResolvedValueOnce(
        makeTimetable({
          campus: "default",
          meetings: [
            {
              weekday: 1,
              section_start: 1,
              section_end: 2,
              course_name: "有校区课程",
              teacher: null,
              location: null,
              campus: "南湖校区",
              weeks_csv: "1",
              weeks: [1],
            },
            {
              weekday: 2,
              section_start: 1,
              section_end: 2,
              course_name: "无校区课程",
              teacher: null,
              location: null,
              campus: null,
              weeks_csv: "1",
              weeks: [1],
            },
          ],
        }),
      )
      .mockResolvedValueOnce(
        makeTimetable({
          campus: "浑南校区",
          sections: [{ section_no: 1, start_time: "08:30", end_time: "09:15" }],
          meetings: [
            {
              weekday: 1,
              section_start: 1,
              section_end: 1,
              course_name: "浑南新课",
              teacher: "孙老师",
              location: "一号楼",
              campus: "浑南校区",
              weeks_csv: "2",
              weeks: [2],
            },
          ],
        }),
      )
      .mockResolvedValueOnce(
        makeTimetable({
          campus: "浑南校区",
          sections: [{ section_no: 1, start_time: "08:30", end_time: "09:15" }],
          meetings: [
            {
              weekday: 1,
              section_start: 1,
              section_end: 1,
              course_name: "浑南刷新后课程",
              teacher: "孙老师",
              location: "一号楼",
              campus: "浑南校区",
              weeks_csv: "2",
              weeks: [2],
            },
          ],
        }),
      );

    const wrapper = mountPage();
    expect(wrapper.find<HTMLInputElement>("#timetable-campus-input").element.value).toBe("");

    // 1) 默认空校区不带 campus 参数；卡片仅当 meeting.campus 非空才渲染标签
    await queryTimetable(wrapper, "2026-2027-1");
    await flushPromises();
    expect(mockedApi.mock.calls[0][0]).toBe("/academics/timetable?term=2026-2027-1");
    expect(wrapper.find('[data-testid="effective-campus"]').text()).toContain("default");

    const monCard = wrapper.find('.tt__day-col[data-weekday="1"] .tt-course');
    const tueCard = wrapper.find('.tt__day-col[data-weekday="2"] .tt-course');
    expect(monCard.find('[data-testid="course-campus"]').text()).toBe("南湖校区");
    expect(tueCard.find('[data-testid="course-campus"]').exists()).toBe(false);
    expect(tueCard.text()).not.toContain("null");
    expect(wrapper.find('.tt-mobile-group[data-weekday="1"] [data-testid="mobile-course-campus"]').text()).toBe("南湖校区");
    expect(wrapper.find('.tt-mobile-group[data-weekday="2"] [data-testid="mobile-course-campus"]').exists()).toBe(false);

    // 2) 填入校区并查询：请求正确编码 &campus=
    await queryTimetable(wrapper, "2026-2027-1", " 浑南校区 ");
    await flushPromises();
    expect(mockedApi.mock.calls[1][0]).toBe(
      "/academics/timetable?term=2026-2027-1&campus=%E6%B5%91%E5%8D%97%E6%A0%A1%E5%8C%BA",
    );
    expect(wrapper.find('[data-testid="effective-campus"]').text()).toContain("浑南校区");
    expect(wrapper.text()).toContain("浑南新课");

    // 3) 未重新提交只改输入框文字后触发 @committed：仅刷新当前已查询的 (activeTerm, activeCampus)
    await wrapper.find("#timetable-term-input").setValue("2027-2028-1");
    await wrapper.find("#timetable-campus-input").setValue("未提交校区");
    wrapper.findComponent(ImportDialog).vm.$emit("committed", {
      committed: true,
      record_count: 1,
      revision: 3,
    });
    await flushPromises();
    expect(mockedApi).toHaveBeenCalledTimes(3);
    expect(mockedApi.mock.calls[2][0]).toBe(
      "/academics/timetable?term=2026-2027-1&campus=%E6%B5%91%E5%8D%97%E6%A0%A1%E5%8C%BA",
    );
    expect(wrapper.text()).toContain("浑南刷新后课程");
  });

  it("c12: renders current-week off_days badges with label or kind fallback and hides badges when out-of-week or current_week is null", async () => {
    // start_date=2026-09-07（周一），第 2 周范围是 2026-09-14（周一）.. 2026-09-20（周日）
    mockedApi
      .mockResolvedValueOnce(
        makeTimetable({
          term_start_date: "2026-09-07",
          total_weeks: 20,
          current_week: 2,
          off_days: [
            // 上周日（2026-09-13，不在第 2 周）→ 不得显示
            { date: "2026-09-13", weekday: 7, kind: "holiday", label: "上周日放假" },
            // 本周二（2026-09-15，label 非空）→ 显示「中秋节」
            { date: "2026-09-15", weekday: 2, kind: "holiday", label: "中秋节" },
            // 本周四（2026-09-17，label=null）→ kind=suspension 兜底「停课」
            { date: "2026-09-17", weekday: 4, kind: "suspension", label: null },
            // 本周五（2026-09-18，label=""）→ kind=holiday 兜底「放假」
            { date: "2026-09-18", weekday: 5, kind: "holiday", label: "  " },
            // 下周一（2026-09-21，不在第 2 周）→ 不得显示
            { date: "2026-09-21", weekday: 1, kind: "suspension", label: "下周一停课" },
          ],
          meetings: [
            {
              weekday: 2,
              section_start: 1,
              section_end: 2,
              course_name: "高等数学",
              teacher: null,
              location: null,
              campus: null,
              weeks_csv: "1,2",
              weeks: [1, 2],
            },
          ],
        }),
      )
      .mockResolvedValueOnce(
        makeTimetable({
          term: "2026-2027-2",
          term_start_date: "2026-09-07",
          total_weeks: 20,
          current_week: null,
          off_days: [{ date: "2026-09-15", weekday: 2, kind: "holiday", label: "不应显示" }],
          meetings: [
            {
              weekday: 2,
              section_start: 1,
              section_end: 2,
              course_name: "未知周次课程",
              teacher: null,
              location: null,
              campus: null,
              weeks_csv: "1",
              weeks: [1],
            },
          ],
        }),
      );

    const wrapper = mountPage();
    await queryTimetable(wrapper, "2026-2027-1");
    await flushPromises();

    // 桌面表头：只显示第 2 周内的周二「中秋节」、周四「停课」、周五「放假」
    const desktopBadges = wrapper.findAll('[data-testid="desktop-off-badge"]');
    expect(desktopBadges).toHaveLength(3);
    expect(wrapper.find('.tt__day[data-weekday="1"] [data-testid="desktop-off-badge"]').exists()).toBe(false);
    expect(wrapper.find('.tt__day[data-weekday="2"] [data-testid="desktop-off-badge"]').text()).toBe("中秋节");
    expect(wrapper.find('.tt__day[data-weekday="4"] [data-testid="desktop-off-badge"]').text()).toBe("停课");
    expect(wrapper.find('.tt__day[data-weekday="5"] [data-testid="desktop-off-badge"]').text()).toBe("放假");
    expect(wrapper.find('.tt__day[data-weekday="7"] [data-testid="desktop-off-badge"]').exists()).toBe(false);

    // 移动端分组头同步显示对应 3 枚徽标
    const mobileBadges = wrapper.findAll('[data-testid="mobile-off-badge"]');
    expect(mobileBadges).toHaveLength(3);
    expect(wrapper.find('.tt-mobile-group[data-weekday="2"] [data-testid="mobile-off-badge"]').text()).toBe("中秋节");
    expect(wrapper.find('.tt-mobile-group[data-weekday="4"] [data-testid="mobile-off-badge"]').text()).toBe("停课");
    expect(wrapper.find('.tt-mobile-group[data-weekday="5"] [data-testid="mobile-off-badge"]').text()).toBe("放假");
    expect(wrapper.text()).not.toContain("上周日放假");
    expect(wrapper.text()).not.toContain("下周一停课");

    // current_week === null 时，即使 off_days 非空也绝不显示任何停课/放假徽标
    await queryTimetable(wrapper, "2026-2027-2");
    await flushPromises();
    expect(wrapper.find('[data-testid="week-status"]').text()).toContain("当前周次未知");
    expect(wrapper.findAll('[data-testid="desktop-off-badge"]')).toHaveLength(0);
    expect(wrapper.findAll('[data-testid="mobile-off-badge"]')).toHaveLength(0);
    expect(wrapper.text()).not.toContain("不应显示");
  });

  it("c12 / c13: preserves side-by-side collision layout together with bell schedule, campus tags, and week filtering", async () => {
    mockedApi.mockResolvedValueOnce(
      makeTimetable({
        current_week: 1,
        total_weeks: 16,
        campus: "B校区",
        sections: [
          { section_no: 1, start_time: "08:00", end_time: "08:45" },
          { section_no: 2, start_time: "08:55", end_time: "09:40" },
        ],
        meetings: [
          {
            weekday: 1,
            section_start: 1,
            section_end: 2,
            course_name: "碰撞单周课",
            teacher: "甲老师",
            location: "B101",
            campus: "B校区",
            weeks_csv: "1,3",
            weeks: [1, 3],
          },
          {
            weekday: 1,
            section_start: 1,
            section_end: 2,
            course_name: "碰撞双周课",
            teacher: "乙老师",
            location: "B102",
            campus: "C校区",
            weeks_csv: "2,4",
            weeks: [2, 4],
          },
        ],
      }),
    );

    const wrapper = mountPage();
    await queryTimetable(wrapper, "2026-2027-1", "B校区");
    await flushPromises();

    // 全部周次：同节碰撞两条并列展示，且各自携带真实作息与校区标签
    const cards = wrapper.findAll('.tt__day-col[data-weekday="1"] .tt-course');
    expect(cards).toHaveLength(2);
    expect(cards[0].attributes("data-lane")).not.toBe(cards[1].attributes("data-lane"));
    expect(cards[0].attributes("data-col-start")).not.toBe(cards[1].attributes("data-col-start"));
    expect(cards[0].find('[data-testid="course-clock"]').text()).toContain("08:00–09:40");
    expect(cards[1].find('[data-testid="course-clock"]').text()).toContain("08:00–09:40");
    expect(cards[0].find('[data-testid="course-campus"]').text()).toBe("B校区");
    expect(cards[1].find('[data-testid="course-campus"]').text()).toBe("C校区");

    // 切至本周（第 1 周）：仅保留单周课，不渲染双周课
    await wrapper.find('[data-testid="week-filter"]').setValue("current");
    const filteredCards = wrapper.findAll('.tt__day-col[data-weekday="1"] .tt-course');
    expect(filteredCards).toHaveLength(1);
    expect(filteredCards[0].text()).toContain("碰撞单周课");
  });
});
