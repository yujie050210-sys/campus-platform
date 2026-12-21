import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import ImportPreview from "./ImportPreview.vue";
import type {
  AcademicGradeRecord,
  AcademicImportPreviewResponse,
  AcademicScheduleRecord,
} from "../../api/types";

function makeScheduleRecord(index: number, overrides: Partial<AcademicScheduleRecord> = {}): AcademicScheduleRecord {
  return {
    course_name: `合成课程 ${index}`,
    teacher: `教师 ${index}`,
    location: `教学楼 ${index}`,
    weekday: ((index - 1) % 7) + 1,
    section_start: 1,
    section_end: 2,
    weeks: [1, 2, 3],
    term: "2026-2027-1",
    ...overrides,
  };
}

function makeGradeRecord(index: number, overrides: Partial<AcademicGradeRecord> = {}): AcademicGradeRecord {
  return {
    course_name: `成绩课程 ${index}`,
    course_kind: "必修",
    credit: "2.00",
    score_raw: "90",
    score_numeric: "90.00",
    gpa: "4.00",
    attempt_key: "default",
    term: "2026-2027-1",
    ...overrides,
  };
}

function makePreview(overrides: Partial<AcademicImportPreviewResponse> = {}): AcademicImportPreviewResponse {
  return {
    batch_id: 1,
    status: "previewed",
    preview_hash: "b".repeat(64),
    kind: "schedule",
    term: "2026-2027-1",
    scope: "partial",
    identity_status: "user_attested",
    adapter_version: "p1-v1",
    base_revision: 0,
    record_count: 1,
    records: [makeScheduleRecord(1)],
    warnings: [],
    expires_at: "2026-11-18T12:00:00Z",
    ...overrides,
  };
}

function mountPreview(preview: AcademicImportPreviewResponse, propsOverride: Record<string, unknown> = {}) {
  return mount(ImportPreview, {
    props: {
      preview,
      sourceProfile: "p1_template",
      sourceFormat: "xlsx",
      isExpired: false,
      remainingText: "有效期剩余 30 分钟",
      ...propsOverride,
    },
  });
}

describe("ImportPreview", () => {
  it("renders schedule and grades headers/fields with 1-based array index and unknown enum literal", () => {
    const scheduleWrapper = mountPreview(
      makePreview({
        kind: "schedule",
        records: [
          makeScheduleRecord(1, { teacher: null, location: null, weekday: 9 }),
        ],
      }),
    );
    expect(scheduleWrapper.findAll("thead th").map((th) => th.text())).toEqual([
      "行号",
      "课程名称",
      "教师",
      "地点",
      "星期",
      "节次起",
      "节次止",
      "周次",
    ]);
    expect(scheduleWrapper.text()).toContain("当前返回数组的显示序号（1-based），不代表原文件物理行号");
    const tds = scheduleWrapper.findAll("tbody tr:first-child td").map((td) => td.text());
    expect(tds[0]).toBe("1");
    expect(tds[2]).toBe("—");
    expect(tds[3]).toBe("地点待确认");
    expect(scheduleWrapper.text()).toContain("无法唯一匹配");
    expect(tds[4]).toBe("9");

    const gradesWrapper = mountPreview(
      makePreview({
        kind: "grades",
        identity_status: "custom_unknown_status" as string,
        records: [
          makeGradeRecord(1, {
            course_kind: null,
            score_raw: "缓考",
            score_numeric: null,
            credit: 0,
            gpa: null,
          }),
        ],
      }),
      { sourceFormat: "pdf" },
    );
    expect(gradesWrapper.findAll("thead th").map((th) => th.text())).toEqual([
      "行号",
      "课程名称",
      "课程性质",
      "原始成绩",
      "数值成绩",
      "学分",
      "绩点",
    ]);
    expect(gradesWrapper.text()).toContain("custom_unknown_status");
    expect(gradesWrapper.text()).toContain("缓考");
    expect(gradesWrapper.text()).toContain("0");
    expect(gradesWrapper.text()).toContain("p1_template / pdf");
  });

  it("displays batch-level warnings (first 3 + total N) and toggles full expansion", async () => {
    const warnings = [
      "sheet:Sheet1: 跳过空行 1 行",
      "sheet:Sheet2: 跳过空行 2 行",
      "PDF: 跳过重复表头 1 行",
      "第四条批级告警",
      "第五条批级告警",
    ];
    const wrapper = mountPreview(makePreview({ warnings }));

    expect(wrapper.text()).toContain("[批级告警] 共 5 条");
    expect(wrapper.text()).toContain(warnings[0]);
    expect(wrapper.text()).toContain(warnings[2]);
    expect(wrapper.text()).not.toContain(warnings[3]);

    await wrapper.find(".preview-warnings button").trigger("click");
    expect(wrapper.text()).toContain(warnings[3]);
    expect(wrapper.text()).toContain(warnings[4]);
  });

  it("alerts when record_count differs from records.length while keeping real array pagination", () => {
    const wrapper = mountPreview(
      makePreview({
        record_count: 10,
        records: [makeScheduleRecord(1), makeScheduleRecord(2)],
      }),
    );

    expect(wrapper.find(".preview-mismatch").exists()).toBe(true);
    expect(wrapper.text()).toContain("服务端 record_count 为 10 条");
    expect(wrapper.text()).toContain("实际返回记录数组长度为 2 条");
    expect(wrapper.text()).toContain("服务端计数");
    expect(wrapper.text()).toContain("10 条");
    expect(wrapper.findAll("tbody tr")).toHaveLength(2);
    expect(wrapper.find(".preview-pager").text()).toContain("1 / 1");
  });

  it.each([
    { count: 51, expectedPages: 2, lastRowIndex: 51, lastPageCount: 1 },
    { count: 101, expectedPages: 3, lastRowIndex: 101, lastPageCount: 1 },
    { count: 5001, expectedPages: 101, lastRowIndex: 5001, lastPageCount: 1 },
  ])(
    "handles pagination boundary for $count records without truncation or fake empty rows",
    async ({ count, expectedPages, lastRowIndex, lastPageCount }) => {
      const records = Array.from({ length: count }, (_, idx) => makeScheduleRecord(idx + 1));
      const wrapper = mountPreview(
        makePreview({
          record_count: count,
          records,
        }),
      );

      expect(wrapper.find(".preview-pager").text()).toContain(`1 / ${expectedPages}`);
      expect(wrapper.findAll("tbody tr")).toHaveLength(50);

      const nextBtn = wrapper.findAll(".preview-pager button")[1];
      for (let page = 1; page < expectedPages; page += 1) {
        await nextBtn.trigger("click");
      }

      expect(wrapper.find(".preview-pager").text()).toContain(`${expectedPages} / ${expectedPages}`);
      const rows = wrapper.findAll("tbody tr");
      expect(rows).toHaveLength(lastPageCount);
      expect(rows[0].find("td").text()).toBe(String(lastRowIndex));
      expect(rows[0].text()).toContain(`合成课程 ${lastRowIndex}`);
    },
  );

  it("renders literal <script>/Cookie/+/-/=/spaces verbatim without html injection or trimming, with title and pre-wrap detail", async () => {
    const trickyCourse = "  +Intro to Cookie <script>alert(1)</script>  @lab  ";
    const longTeacher = "超长教师姓名_".repeat(20);
    const wrapper = mountPreview(
      makePreview({
        records: [
          makeScheduleRecord(1, {
            course_name: trickyCourse,
            teacher: longTeacher,
            location: "  =A101   B202  ",
          }),
        ],
      }),
    );

    expect(wrapper.find("script").exists()).toBe(false);
    const courseSpan = wrapper.find(".course-cell .cell-truncate");
    expect(courseSpan.attributes("title")).toBe(trickyCourse);
    expect(courseSpan.element.textContent).toBe(trickyCourse);

    const teacherSpan = wrapper.findAll("tbody td .cell-truncate")[1];
    expect(teacherSpan.attributes("title")).toBe(longTeacher);

    await wrapper.find(".detail-btn").trigger("click");
    const detailRow = wrapper.find(".detail-row");
    expect(detailRow.exists()).toBe(true);
    const preEls = detailRow.findAll(".raw-pre");
    expect(preEls.length).toBeGreaterThan(0);
    expect(preEls[0].element.textContent).toBe(trickyCourse);
    expect(detailRow.text()).toContain("  =A101   B202  ");
  });
});
