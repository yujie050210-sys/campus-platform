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
    newIdempotencyKey: () => `tt-key-${++seq}`,
  };
});

import * as clientModule from "../api/client";
import type { AcademicTimetableResponse } from "../api/types";
import { WEEK_COURSES } from "../mock/demo";
import TimetablePage from "./TimetablePage.vue";

const mockedApi = vi.mocked(clientModule.api);
const ApiError = clientModule.ApiError;

const mountedWrappers: ReturnType<typeof mount>[] = [];

function mountTimetable() {
  const wrapper = mount(TimetablePage, {
    global: { stubs: { Teleport: true } },
  });
  mountedWrappers.push(wrapper);
  return wrapper;
}

function makeTimetable(overrides: Partial<AcademicTimetableResponse> = {}): AcademicTimetableResponse {
  return {
    term: "2025-2026-1",
    today: "2026-11-19",
    weekday: 4,
    term_start_date: null,
    total_weeks: null,
    current_week: null,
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

describe("TimetablePage", () => {
  it("renders unselected idle contract without auto GET or any demo course", async () => {
    const wrapper = mountTimetable();
    await flushPromises();

    expect(mockedApi).not.toHaveBeenCalled();
    expect(wrapper.findAll(".tt__day")).toHaveLength(7);
    expect(wrapper.findAll(".tt__day.is-today")).toHaveLength(0);
    expect(wrapper.findAll("button").some((b) => b.text().includes("导入课表 / 成绩"))).toBe(true);
    expect(wrapper.find('[data-testid="state-idle"]').text()).toContain("先选择学期");
    expect(wrapper.findAll(".tt-course")).toHaveLength(0);
    expect(wrapper.text()).not.toContain("演示课表");

    expect(WEEK_COURSES.length).toBeGreaterThan(0);
    for (const demo of WEEK_COURSES) {
      expect(wrapper.text()).not.toContain(demo.title);
      expect(wrapper.text()).not.toContain(demo.start);
    }
  });

  it("keeps explicit empty state and error state mutually exclusive across term switches", async () => {
    mockedApi.mockResolvedValueOnce(makeTimetable({ term: "2025-2026-1", meetings: [] }));
    const wrapper = mountTimetable();

    await wrapper.find("#timetable-term-input").setValue("2025-2026-1");
    await wrapper.find("form.term-form").trigger("submit");
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledTimes(1);
    expect(wrapper.find('[data-testid="state-empty"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="state-error"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="state-idle"]').exists()).toBe(false);
    expect(wrapper.text()).toContain("当前周次未知");
    expect(wrapper.text()).toContain("作息未配置");

    for (const demo of WEEK_COURSES) {
      expect(wrapper.text()).not.toContain(demo.title);
      expect(wrapper.text()).not.toContain(demo.start);
    }

    mockedApi.mockRejectedValueOnce(new ApiError("VALIDATION_ERROR", "term 非法", 422, "req_tt_422"));
    await wrapper.find("#timetable-term-input").setValue("bad-term");
    await wrapper.find("form.term-form").trigger("submit");
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledTimes(2);
    expect(wrapper.find('[data-testid="state-error"]').exists()).toBe(true);
    expect(wrapper.find('[role="alert"]').text()).toContain("term 非法");
    expect(wrapper.find('[data-testid="state-empty"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="state-idle"]').exists()).toBe(false);
    expect(wrapper.findAll(".tt-course")).toHaveLength(0);
  });

  it("omits campus param by default and disables week filter when current_week is null", async () => {
    mockedApi.mockResolvedValueOnce(
      makeTimetable({
        term: "2026-2027-1",
        current_week: null,
        meetings: [
          {
            weekday: 1,
            section_start: 1,
            section_end: 2,
            course_name: "线性代数",
            teacher: "李老师",
            location: "主楼 101",
            campus: null,
            weeks_csv: "1,2",
            weeks: [1, 2],
          },
        ],
      }),
    );

    const wrapper = mountTimetable();
    await wrapper.find("#timetable-term-input").setValue("2026-2027-1");
    await wrapper.find("form.term-form").trigger("submit");
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledTimes(1);
    expect(mockedApi.mock.calls[0][0]).toBe("/academics/timetable?term=2026-2027-1");
    expect(wrapper.find<HTMLSelectElement>('[data-testid="week-filter"]').element.disabled).toBe(true);
    expect(wrapper.findAll(".tt-course")).toHaveLength(1);
    expect(wrapper.text()).toContain("当前周次未知");
  });
});
