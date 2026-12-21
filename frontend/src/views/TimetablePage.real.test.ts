import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { nextTick } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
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
    ...actual,
    api: vi.fn(),
    ApiError,
    newIdempotencyKey: () => `tt-real-key-${++seq}`,
  };
});

import * as clientModule from "../api/client";
import { fetchAcademicTimetable } from "../api/academics";
import type { AcademicImportPreviewResponse, AcademicTimetableResponse } from "../api/types";
import ImportDialog from "../components/academics/ImportDialog.vue";
import { WEEK_COURSES } from "../mock/demo";
import TimetablePage from "./TimetablePage.vue";

const mockedApi = vi.mocked(clientModule.api);
const ApiError = clientModule.ApiError;

const mountedWrappers: ReturnType<typeof mount>[] = [];

function mountPage(stubImportDialog = true) {
  const wrapper = mount(TimetablePage, {
    global: {
      stubs: {
        Teleport: true,
        ...(stubImportDialog ? { ImportDialog: true } : {}),
      },
    },
  });
  mountedWrappers.push(wrapper);
  return wrapper;
}

async function queryTerm(wrapper: ReturnType<typeof mount>, term: string) {
  await wrapper.find("#timetable-term-input").setValue(term);
  await wrapper.find("form.term-form").trigger("submit");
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
  vi.useRealTimers();
});

describe("TimetablePage real API & grid integration (c11 / c12)", () => {
  it.each(["schedule", "grades"])("opens the %s import deep link and clears it on close", async (kind) => {
    const router = createRouter({ history: createMemoryHistory(), routes: [
      { path: "/timetable", component: TimetablePage },
    ] });
    await router.push({ path: "/timetable", query: { import: kind } });
    const wrapper = mount(TimetablePage, { global: { plugins: [router], stubs: { Teleport: true } } });
    mountedWrappers.push(wrapper);
    await flushPromises();
    const dialog = wrapper.find(".import-dialog");
    expect((dialog.get("select").element as HTMLSelectElement).value).toBe(kind);
    expect(dialog.get("input[type=file]").attributes("accept")?.includes(".pdf")).toBe(kind === "grades");
    expect(dialog.get("[download]").attributes("href")).toContain("/templates/" + kind);
    await wrapper.get(".dialog-footer button").trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.query.import).toBeUndefined();
    expect(mockedApi).not.toHaveBeenCalled();
  });

  it("maps the selected occurrence, skipping cancelled days and keeping the original room", async () => {
    const router = createRouter({ history: createMemoryHistory(), routes: [
      { path: "/timetable", component: TimetablePage },
      { path: "/campus", component: { template: "<div/>" } },
    ] });
    await router.push("/timetable");
    const wrapper = mount(TimetablePage, { global: { plugins: [router], stubs: { Teleport: true } } });
    mountedWrappers.push(wrapper);
    mockedApi.mockResolvedValueOnce(makeTimetable({
      term_start_date: "2026-11-16", total_weeks: 16, current_week: 1,
      off_days: [{ date: "2026-11-20", weekday: 5, kind: "holiday", label: "放假" }],
      meetings: [{ weekday: 5, section_start: 1, section_end: 2, location: "知津楼 D405",
        course_name: "数据结构", teacher: null, campus: "红河", weeks: [1, 3], weeks_csv: "1,3" }],
    }));
    await queryTerm(wrapper, "2025-2026-1");
    await flushPromises();
    await wrapper.get(".tt-course").trigger("click");
    await flushPromises();
    expect(wrapper.get(".meeting-summary").text()).toContain("2026-12-04");
    await wrapper.get(".meeting-actions .btn-primary").trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.path).toBe("/campus");
    expect(router.currentRoute.value.query).toEqual({
      location: "知津楼 D405", course: "数据结构", date: "2026-12-04",
    });
    window.history.replaceState(null, "");
  });

  it("refreshes the committed term when there was no prior query", async () => {
    const wrapper = mountPage();
    mockedApi.mockResolvedValueOnce(makeTimetable());
    wrapper.findComponent(ImportDialog).vm.$emit("committed", { committed: true, record_count: 1, revision: 1 },
      { kind: "schedule", term: "2025-2026-1", setCurrent: false });
    await flushPromises();
    expect(mockedApi).toHaveBeenCalledWith("/academics/timetable?term=2025-2026-1", expect.anything());
    expect(wrapper.get('[data-testid="state-empty"]').text()).toContain("2025-2026-1");
  });

  it("c12: fetchAcademicTimetable encodes term query parameter and passes AbortSignal", async () => {
    const controller = new AbortController();
    const expected = makeTimetable({ term: "2025 秋/春&1" });
    mockedApi.mockResolvedValueOnce(expected);

    const res = await fetchAcademicTimetable("2025 秋/春&1", controller.signal);
    expect(res).toEqual(expected);
    expect(mockedApi).toHaveBeenCalledTimes(1);
    expect(mockedApi).toHaveBeenCalledWith(
      "/academics/timetable?term=2025%20%E7%A7%8B%2F%E6%98%A5%261",
      {
        method: "GET",
        signal: controller.signal,
      },
    );
  });

  it("c11: renders 16x7 desktop grid, section spans, unconfigured clock, unknown week without filtering, and server weekday", async () => {
    // 本地时钟设为周一（2026-11-16），服务端返回 weekday=4（周四）：页面必须只信服务端 weekday
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-11-16T09:00:00+08:00"));

    mockedApi.mockResolvedValueOnce(
      makeTimetable({
        term: "2025-2026-1",
        today: "2026-11-19",
        weekday: 4,
        term_start_date: null,
        current_week: null,
        meetings: [
          {
            weekday: 1,
            section_start: 1,
            section_end: 2,
            course_name: "高等数学",
            teacher: "李教授",
            location: "理教 101",
            campus: null,
            weeks_csv: "1,2,3,4",
            weeks: [1, 2, 3, 4],
          },
          {
            weekday: 4,
            section_start: 3,
            section_end: 5,
            course_name: "编译原理",
            teacher: null,
            location: null,
            campus: null,
            weeks_csv: "1,3,5",
            weeks: [1, 3, 5],
          },
          {
            weekday: 7,
            section_start: 9,
            section_end: 9,
            course_name: "形势与政策",
            teacher: "王老师",
            location: "主楼 202",
            campus: null,
            weeks_csv: "12",
            weeks: [12],
          },
        ],
      }),
    );

    const wrapper = mountPage();
    await queryTerm(wrapper, "2025-2026-1");
    await flushPromises();

    expect(wrapper.find('[data-testid="state-populated"]').exists()).toBe(true);
    expect(wrapper.findAll(".tt__day")).toHaveLength(7);
    expect(wrapper.findAll(".tt__time")).toHaveLength(16);
    expect(wrapper.findAll(".tt__cell")).toHaveLength(112);

    // 16 节全部显示「作息未配置」，绝不出现假钟点
    const timeLabels = wrapper.findAll(".tt__time");
    for (let i = 0; i < 16; i += 1) {
      expect(timeLabels[i].text()).toContain(`第 ${i + 1} 节`);
      expect(timeLabels[i].text()).toContain("作息未配置");
    }
    expect(wrapper.find('[data-testid="clock-status"]').text()).toContain("作息未配置");
    expect(wrapper.text()).not.toMatch(/\b\d{2}:\d{2}\b/);

    // current_week === null → 顶部提示「当前周次未知」，且不按未知周次过滤任何课程
    expect(wrapper.find('[data-testid="week-status"]').text()).toContain("当前周次未知");
    const cards = wrapper.findAll(".tt-course");
    expect(cards).toHaveLength(3);
    expect(cards[0].attributes("data-section-span")).toBe("2");
    expect(cards[0].attributes("style")).toContain("grid-row: 1 / span 2");
    expect(cards[1].attributes("data-section-span")).toBe("3");
    expect(cards[1].attributes("style")).toContain("grid-row: 3 / span 3");
    expect(cards[2].attributes("data-section-span")).toBe("1");
    expect(cards[2].attributes("style")).toContain("grid-row: 9 / span 1");
    expect(cards[2].text()).toContain("形势与政策");
    expect(cards[1].text()).not.toContain("null");

    // 当日高亮只认服务端 weekday=4（周四），而不是本地时钟的周一
    const todayHeaders = wrapper.findAll(".tt__day.is-today");
    expect(todayHeaders).toHaveLength(1);
    expect(todayHeaders[0].attributes("data-weekday")).toBe("4");
    expect(todayHeaders[0].text()).toContain("周四");
  });

  it("c11: renders all colliding meetings side-by-side in desktop grid without occlusion", async () => {
    mockedApi.mockResolvedValueOnce(
      makeTimetable({
        meetings: [
          {
            weekday: 1,
            section_start: 1,
            section_end: 2,
            course_name: "算法导论（单班）",
            teacher: "张老师",
            location: "东区 301",
            campus: null,
            weeks_csv: "1,3,5",
            weeks: [1, 3, 5],
          },
          {
            weekday: 1,
            section_start: 1,
            section_end: 2,
            course_name: "机器学习（双班）",
            teacher: "赵老师",
            location: "西区 402",
            campus: null,
            weeks_csv: "2,4,6",
            weeks: [2, 4, 6],
          },
          {
            weekday: 3,
            section_start: 1,
            section_end: 3,
            course_name: "系统编程",
            teacher: "陈老师",
            location: "实验楼 A101",
            campus: null,
            weeks_csv: "1,2,3",
            weeks: [1, 2, 3],
          },
          {
            weekday: 3,
            section_start: 2,
            section_end: 4,
            course_name: "软件工程",
            teacher: "刘老师",
            location: "实验楼 B202",
            campus: null,
            weeks_csv: "4,5,6",
            weeks: [4, 5, 6],
          },
        ],
      }),
    );

    const wrapper = mountPage();
    await queryTerm(wrapper, "2025-2026-1");
    await flushPromises();

    const cards = wrapper.findAll(".tt-course");
    expect(cards).toHaveLength(4);
    expect(wrapper.text()).toContain("算法导论（单班）");
    expect(wrapper.text()).toContain("机器学习（双班）");
    expect(wrapper.text()).toContain("系统编程");
    expect(wrapper.text()).toContain("软件工程");

    const monCards = wrapper.findAll('.tt__day-col[data-weekday="1"] .tt-course');
    expect(monCards).toHaveLength(2);
    expect(monCards[0].attributes("data-lane")).not.toBe(monCards[1].attributes("data-lane"));
    expect(monCards[0].attributes("data-col-start")).not.toBe(monCards[1].attributes("data-col-start"));
    expect(monCards[0].attributes("data-section-span")).toBe("2");
    expect(monCards[1].attributes("data-section-span")).toBe("2");

    const wedCards = wrapper.findAll('.tt__day-col[data-weekday="3"] .tt-course');
    expect(wedCards).toHaveLength(2);
    expect(wedCards[0].attributes("data-lane")).not.toBe(wedCards[1].attributes("data-lane"));
    expect(wedCards[0].attributes("data-col-start")).not.toBe(wedCards[1].attributes("data-col-start"));
    expect(wedCards[0].attributes("data-section-span")).toBe("3");
    expect(wedCards[1].attributes("data-section-span")).toBe("3");
  });

  it("c11: renders mobile grouped-by-weekday list with section range, course, teacher, location, and weeks", async () => {
    mockedApi.mockResolvedValueOnce(
      makeTimetable({
        weekday: 2,
        meetings: [
          {
            weekday: 2,
            section_start: 3,
            section_end: 4,
            course_name: "离散结构",
            teacher: "周老师",
            location: "明德楼 201",
            campus: null,
            weeks_csv: "1,2,4,5,6",
            weeks: [1, 2, 4, 5, 6],
          },
          {
            weekday: 2,
            section_start: 3,
            section_end: 4,
            course_name: "数据库系统",
            teacher: "吴老师",
            location: "明德楼 305",
            campus: null,
            weeks_csv: "3,7",
            weeks: [3, 7],
          },
        ],
      }),
    );

    const wrapper = mountPage();
    await queryTerm(wrapper, "2025-2026-1");
    await flushPromises();

    const groups = wrapper.findAll(".tt-mobile-group");
    expect(groups).toHaveLength(7);
    expect(groups[1].classes()).toContain("is-today");
    expect(groups[1].text()).toContain("周二");
    expect(groups[1].text()).toContain("今日");
    expect(groups[1].text()).toContain("第 3-4 节");
    expect(groups[1].text()).toContain("作息未配置");
    expect(groups[1].text()).toContain("离散结构");
    expect(groups[1].text()).toContain("周老师");
    expect(groups[1].text()).toContain("明德楼 201");
    expect(groups[1].text()).toContain("1-2, 4-6 周");
    expect(groups[1].text()).toContain("数据库系统");
    expect(groups[0].find(".tt-empty").text()).toContain("当日无课");
  });

  it("c12: sends exact term query and refreshes only the active queried term on @committed", async () => {
    mockedApi
      .mockResolvedValueOnce(
        makeTimetable({
          term: "2025-2026-1",
          meetings: [
            {
              weekday: 1,
              section_start: 1,
              section_end: 2,
              course_name: "旧排课",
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
          term: "2025-2026-1",
          meetings: [
            {
              weekday: 1,
              section_start: 1,
              section_end: 2,
              course_name: "新提交排课",
              teacher: "孙老师",
              location: "知新楼 108",
              campus: null,
              weeks_csv: "1,2",
              weeks: [1, 2],
            },
          ],
        }),
      );

    const wrapper = mountPage();
    const dialog = wrapper.findComponent(ImportDialog);

    // 未选学期时收到 @committed 不得发起 GET（事件不带 term）
    dialog.vm.$emit("committed", { committed: true, record_count: 1, revision: 1 });
    await flushPromises();
    expect(mockedApi).not.toHaveBeenCalled();

    // 显式查询 2025-2026-1
    await queryTerm(wrapper, "  2025-2026-1  ");
    await flushPromises();
    expect(mockedApi).toHaveBeenCalledTimes(1);
    expect(mockedApi.mock.calls[0][0]).toBe("/academics/timetable?term=2025-2026-1");
    expect(wrapper.text()).toContain("旧排课");

    // 输入框改为未提交的 2025-2026-2 后收到 @committed：仍只刷新当前正在查询的 2025-2026-1
    await wrapper.find("#timetable-term-input").setValue("2025-2026-2");
    dialog.vm.$emit("committed", { committed: true, record_count: 1, revision: 2 });
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledTimes(2);
    expect(mockedApi.mock.calls[1][0]).toBe("/academics/timetable?term=2025-2026-1");
    expect(wrapper.text()).toContain("新提交排课");
    expect(wrapper.text()).not.toContain("旧排课");
  });

  it("c12: isolates late resolve/reject responses across term switches and aborts on switch & unmount", async () => {
    let resolveTermA!: (value: AcademicTimetableResponse) => void;
    let rejectTermB!: (reason?: unknown) => void;
    let signalTermA: AbortSignal | undefined;
    let signalTermB: AbortSignal | undefined;
    let signalTermC: AbortSignal | undefined;

    mockedApi
      .mockImplementationOnce((_path, opts) => {
        signalTermA = opts?.signal;
        return new Promise<AcademicTimetableResponse>((resolve) => {
          resolveTermA = resolve;
        });
      })
      .mockImplementationOnce((_path, opts) => {
        signalTermB = opts?.signal;
        return new Promise<AcademicTimetableResponse>((_resolve, reject) => {
          rejectTermB = reject;
        });
      })
      .mockImplementationOnce((_path, opts) => {
        signalTermC = opts?.signal;
        return Promise.resolve(
          makeTimetable({
            term: "2025-2026-3",
            meetings: [
              {
                weekday: 5,
                section_start: 1,
                section_end: 2,
                course_name: "第三学期课程",
                teacher: null,
                location: null,
                campus: null,
                weeks_csv: "1",
                weeks: [1],
              },
            ],
          }),
        );
      })
      .mockImplementationOnce((_path, opts) => {
        signalTermC = opts?.signal;
        return new Promise<AcademicTimetableResponse>(() => {});
      });

    const wrapper = mountPage();
    await queryTerm(wrapper, "2025-2026-1");
    expect(wrapper.find('[data-testid="state-loading"]').exists()).toBe(true);
    expect(signalTermA?.aborted).toBe(false);

    // 切换到学期 2：必须中止学期 1 请求
    await queryTerm(wrapper, "2025-2026-2");
    expect(signalTermA?.aborted).toBe(true);
    expect(signalTermB?.aborted).toBe(false);

    // 切换到学期 3 并完成加载
    await queryTerm(wrapper, "2025-2026-3");
    expect(signalTermB?.aborted).toBe(true);
    await flushPromises();
    expect(wrapper.find('[data-testid="state-populated"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("第三学期课程");

    // 学期 1 迟到成功、学期 2 迟到失败，均不得覆盖学期 3 结果
    resolveTermA(
      makeTimetable({
        term: "2025-2026-1",
        meetings: [
          {
            weekday: 1,
            section_start: 1,
            section_end: 2,
            course_name: "迟到幽灵课",
            teacher: null,
            location: null,
            campus: null,
            weeks_csv: "1",
            weeks: [1],
          },
        ],
      }),
    );
    rejectTermB(new ApiError("INTERNAL_ERROR", "迟到错误", 500));
    await flushPromises();

    expect(wrapper.find('[data-testid="state-populated"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="state-error"]').exists()).toBe(false);
    expect(wrapper.text()).toContain("第三学期课程");
    expect(wrapper.text()).not.toContain("迟到幽灵课");
    expect(wrapper.text()).not.toContain("迟到错误");

    // 发起新查询并在途卸载组件：必须中止在途请求
    await queryTerm(wrapper, "2026-2027-1");
    expect(signalTermC?.aborted).toBe(false);
    wrapper.unmount();
    expect(signalTermC?.aborted).toBe(true);
  });

  it("c12: keeps real empty state mutually exclusive with 401, 403, 422, and network failures and checks all WEEK_COURSES", async () => {
    // 1) 成功但为空：显示真实空态并引导导入，绝不回退任何 WEEK_COURSES 演示课程
    mockedApi.mockResolvedValueOnce(makeTimetable({ term: "2025-2026-1", meetings: [] }));
    const wrapper = mountPage(false);
    await queryTerm(wrapper, "2025-2026-1");
    await flushPromises();

    expect(wrapper.find('[data-testid="state-empty"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="state-error"]').exists()).toBe(false);
    expect(wrapper.text()).toContain("当前学期暂无已提交课表");
    expect(wrapper.text()).toContain("立即导入课表");
    expect(WEEK_COURSES.length).toBeGreaterThan(0);
    for (const demo of WEEK_COURSES) {
      expect(wrapper.text()).not.toContain(demo.title);
      expect(wrapper.text()).not.toContain(demo.start);
    }

    // 空态引导按钮可打开 ImportDialog
    await wrapper.find('[data-testid="state-empty"] button').trigger("click");
    await flushPromises();
    expect(wrapper.find(".import-dialog").exists()).toBe(true);

    // 2) 401 / 403 / 422 / 网络失败：分别与成功空态严格互斥
    const failures: Array<{ err: unknown; code: string; hint: string }> = [
      {
        err: new ApiError("UNAUTHORIZED", "请先登录", 401, "req_401"),
        code: "UNAUTHORIZED",
        hint: "本机连接已失效",
      },
      {
        err: new ApiError("FORBIDDEN", "仅学生可访问个人课表", 403, "req_403"),
        code: "FORBIDDEN",
        hint: "无权限查看课表",
      },
      {
        err: new ApiError("VALIDATION_ERROR", "term 长度不能超过 32", 422, "req_422"),
        code: "VALIDATION_ERROR",
        hint: "学期参数无效",
      },
      {
        err: new TypeError("Failed to fetch"),
        code: "NETWORK_ERROR",
        hint: "网络连接异常",
      },
    ];

    for (const item of failures) {
      mockedApi.mockRejectedValueOnce(item.err);
      await queryTerm(wrapper, "2025-2026-1");
      await flushPromises();

      expect(wrapper.find('[data-testid="state-error"]').exists()).toBe(true);
      expect(wrapper.find('[data-testid="state-empty"]').exists()).toBe(false);
      expect(wrapper.find('[data-testid="state-populated"]').exists()).toBe(false);
      expect(wrapper.find('[role="alert"]').text()).toContain(item.hint);
      expect(wrapper.find('[role="alert"]').text()).toContain(item.code);
      for (const demo of WEEK_COURSES) {
        expect(wrapper.text()).not.toContain(demo.title);
      }
    }

    // 3) 点击重试可恢复成功态
    mockedApi.mockResolvedValueOnce(
      makeTimetable({
        term: "2025-2026-1",
        meetings: [
          {
            weekday: 1,
            section_start: 1,
            section_end: 2,
            course_name: "重试恢复课程",
            teacher: null,
            location: null,
            campus: null,
            weeks_csv: "1",
            weeks: [1],
          },
        ],
      }),
    );
    await wrapper.find('[data-testid="state-error"] button').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-testid="state-error"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="state-populated"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("重试恢复课程");
  });

  it("c12: fetchAcademicTimetable encodes optional campus and omits blank or null campus", async () => {
    const controller = new AbortController();
    mockedApi.mockResolvedValue(makeTimetable());

    await fetchAcademicTimetable("2025-2026-1", controller.signal, "  南湖 校区&A  ");
    await fetchAcademicTimetable("2025-2026-1", controller.signal, "   ");
    await fetchAcademicTimetable("2025-2026-1", controller.signal, null);

    expect(mockedApi).toHaveBeenNthCalledWith(
      1,
      "/academics/timetable?term=2025-2026-1&campus=%E5%8D%97%E6%B9%96%20%E6%A0%A1%E5%8C%BA%26A",
      { method: "GET", signal: controller.signal },
    );
    expect(mockedApi).toHaveBeenNthCalledWith(2, "/academics/timetable?term=2025-2026-1", {
      method: "GET",
      signal: controller.signal,
    });
    expect(mockedApi).toHaveBeenNthCalledWith(3, "/academics/timetable?term=2025-2026-1", {
      method: "GET",
      signal: controller.signal,
    });
  });

  it("c14: ImportDialog committed state replaces demo grid copy with real timetable notice", async () => {
    const preview: AcademicImportPreviewResponse = {
      batch_id: 701,
      status: "previewed",
      preview_hash: "b".repeat(64),
      kind: "schedule",
      term: "2026-2027-1",
      scope: "partial",
      identity_status: "user_attested",
      adapter_version: "p1-v1",
      base_revision: 0,
      record_count: 1,
      records: [
        {
          course_name: "数据结构",
          teacher: "王老师",
          location: "教A-101",
          weekday: 1,
          section_start: 1,
          section_end: 2,
          weeks: [1, 2],
          term: "2026-2027-1",
        },
      ],
      warnings: [],
      expires_at: new Date(Date.now() + 30 * 60 * 1000).toISOString(),
    };
    mockedApi
      .mockResolvedValueOnce(preview)
      .mockResolvedValueOnce({ committed: true, record_count: 1, revision: 1 });

    const wrapper = mount(ImportDialog, {
      attachTo: document.body,
      props: {
        modelValue: true,
        "onUpdate:modelValue": () => {},
      },
      global: { stubs: { Teleport: true } },
    });
    mountedWrappers.push(wrapper);
    await nextTick();
    await flushPromises();

    await wrapper.find('input[type="text"]').setValue("2026-2027-1");
    await wrapper.findAll('[role="tab"]')[1].trigger("click");
    await wrapper.find("textarea").setValue(
      JSON.stringify([
        {
          course_name: "数据结构",
          weekday: 1,
          section_start: 1,
          section_end: 2,
          weeks: [1, 2],
          term: "2026-2027-1",
        },
      ]),
    );

    await wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("生成预览"))!.trigger("click");
    await flushPromises();
    await wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("提交导入"))!.trigger("click");
    await nextTick();
    await flushPromises();
    await wrapper.findAll(".confirm-actions button").find((b) => b.text().includes("确认提交"))!.trigger("click");
    await flushPromises();

    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("committed");
    expect(wrapper.text()).toContain("数据已持久化保存");
    expect(wrapper.text()).toContain("课表将自动刷新");
    expect(wrapper.text()).not.toContain("演示课表");
    expect(wrapper.text()).not.toContain("演示视图");
  });
});
