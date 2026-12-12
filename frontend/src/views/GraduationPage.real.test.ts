import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock("../api/academics", () => ({
  fetchGraduation: vi.fn(),
  fetchGrades: vi.fn(),
}));

import { fetchGrades, fetchGraduation } from "../api/academics";
import { ApiError } from "../api/client";
import type {
  GradesResponse,
  GraduationResponse,
  ReasonCode,
  SourceRef,
} from "../api/types";
import GraduationPage from "./GraduationPage.vue";

const mockedFetchGraduation = vi.mocked(fetchGraduation);
const mockedFetchGrades = vi.mocked(fetchGrades);

const mountedWrappers: ReturnType<typeof mount>[] = [];

function mountPage() {
  const wrapper = mount(GraduationPage);
  mountedWrappers.push(wrapper);
  return wrapper;
}

function makeSourceRef(overrides: Partial<SourceRef> = {}): SourceRef {
  return {
    source_kind: "knowledge_version",
    source_id: 21,
    label: "人工智能培养方案 v3",
    scope: "campus",
    publisher: "教务处",
    source_url: null,
    file_name: "plan.pdf",
    file_sha256: "9f8e7d6c5b4a3210fedcba",
    captured_at: "2026-11-20T00:00:00Z",
    effective_at: "2026-09-01",
    expires_at: null,
    usable: true,
    availability_status: "usable",
    block_reason: null,
    ...overrides,
  };
}

function makeGraduationResponse(overrides: Partial<GraduationResponse> = {}): GraduationResponse {
  return {
    student: { department: "人工智能学院", grade: "2023级" },
    graduation: {
      kind: "graduation",
      status: "met",
      reason_code: null,
      rule: { version_no: 3, source_ref: makeSourceRef() },
      items: [
        {
          id: "req-1",
          title: "专业核心课",
          status: "met",
          reason_code: null,
          required: 12,
          earned: 14,
          deficit: 0,
        },
      ],
      totals: { required: 12, earned: 14, deficit: 0 },
    },
    degree: {
      kind: "degree",
      status: "unmet",
      reason_code: null,
      rule: { version_no: 2, source_ref: makeSourceRef({ label: "学位授予细则 v2" }) },
      items: [
        {
          id: "req-2",
          title: "核心绩点",
          status: "unmet",
          reason_code: null,
          required: 3,
          earned: 2.6,
          deficit: 0.4,
        },
      ],
      totals: { required: null, earned: null, deficit: null },
    },
    ...overrides,
  };
}

function makeEmptyGrades(): GradesResponse {
  return { term: null, items: [], courses: [] };
}

beforeEach(() => {
  mockedFetchGraduation.mockReset();
  mockedFetchGrades.mockReset();
});

afterEach(() => {
  while (mountedWrappers.length > 0) {
    mountedWrappers.pop()?.unmount();
  }
});

describe("GraduationPage real API behavior", () => {
  it("c2: renders graduation and degree in two side-by-side cards with independent badges and no merged verdict", async () => {
    mockedFetchGraduation.mockResolvedValueOnce(makeGraduationResponse());
    mockedFetchGrades.mockResolvedValueOnce(makeEmptyGrades());

    const wrapper = mountPage();
    await flushPromises();

    const gradCard = wrapper.find('[data-testid="branch-graduation"]');
    const degreeCard = wrapper.find('[data-testid="branch-degree"]');
    expect(gradCard.exists()).toBe(true);
    expect(degreeCard.exists()).toBe(true);
    expect(gradCard.text()).toContain("毕业要求");
    expect(degreeCard.text()).toContain("学位要求");
    expect(gradCard.find('[data-testid="branch-status"]').text()).toBe("达标");
    expect(degreeCard.find('[data-testid="branch-status"]').text()).toBe("未达标");
    expect(wrapper.text()).not.toContain("是否毕业");
    expect(wrapper.text()).not.toContain("综合结论");
  });

  it.each<[ReasonCode, string]>([
    ["rule_missing", "尚未配置规则"],
    ["source_blocked", "规则或成绩的来源不可用"],
    ["grade_missing", "还没有导入成绩"],
    ["rule_indeterminate", "数据不足，无法判定"],
  ])("c3: maps reason_code %s to exact closed message", async (code, expectedText) => {
    mockedFetchGraduation.mockResolvedValueOnce(
      makeGraduationResponse({
        graduation: {
          kind: "graduation",
          status: "unknown",
          reason_code: code,
          rule: null,
          items: [
            {
              id: "req-1",
              title: "规则核对项",
              status: "unknown",
              reason_code: code,
              required: null,
              earned: null,
              deficit: null,
            },
          ],
          totals: { required: null, earned: null, deficit: null },
        },
      }),
    );
    mockedFetchGrades.mockResolvedValueOnce(makeEmptyGrades());

    const wrapper = mountPage();
    await flushPromises();

    const gradCard = wrapper.find('[data-testid="branch-graduation"]');
    expect(gradCard.find('[data-testid="branch-status"]').text()).toBe("待确认");
    expect(gradCard.find('[data-testid="branch-reason"]').text()).toBe(expectedText);
    expect(gradCard.find('[data-testid="item-reason"]').text()).toBe(expectedText);
  });

  it("c4: displays version and source label, source-unusable badge when usable=false, and unbound text when rule=null", async () => {
    mockedFetchGraduation.mockResolvedValueOnce(
      makeGraduationResponse({
        graduation: {
          kind: "graduation",
          status: "unknown",
          reason_code: "source_blocked",
          rule: {
            version_no: 4,
            source_ref: makeSourceRef({
              label: "已撤回培养方案 v4",
              usable: false,
              availability_status: "blocked_by_source",
              block_reason: "source_withdrawn",
            }),
          },
          items: [],
          totals: { required: null, earned: null, deficit: null },
        },
        degree: {
          kind: "degree",
          status: "unknown",
          reason_code: "rule_missing",
          rule: null,
          items: [],
          totals: { required: null, earned: null, deficit: null },
        },
      }),
    );
    mockedFetchGrades.mockResolvedValueOnce(makeEmptyGrades());

    const wrapper = mountPage();
    await flushPromises();

    const gradRule = wrapper.find('[data-testid="branch-graduation"] [data-testid="branch-rule"]');
    expect(gradRule.text()).toContain("规则 v4 · 来源 已撤回培养方案 v4");
    expect(
      wrapper.find('[data-testid="branch-graduation"] [data-testid="source-unusable-badge"]').text(),
    ).toBe("来源不可用");

    const degreeRule = wrapper.find('[data-testid="branch-degree"] [data-testid="branch-rule"]');
    expect(degreeRule.text()).toBe("未绑定规则");
  });

  it("renders em-dash (—) for all null numeric values across requirements, totals, and grades", async () => {
    mockedFetchGraduation.mockResolvedValueOnce(
      makeGraduationResponse({
        graduation: {
          kind: "graduation",
          status: "unknown",
          reason_code: "rule_indeterminate",
          rule: { version_no: 1, source_ref: makeSourceRef() },
          items: [
            {
              id: "req-null",
              title: "待补全指标",
              status: "unknown",
              reason_code: "rule_indeterminate",
              required: null,
              earned: null,
              deficit: null,
            },
          ],
          totals: { required: null, earned: null, deficit: null },
        },
      }),
    );
    mockedFetchGrades.mockResolvedValueOnce({
      term: null,
      items: [],
      courses: [
        {
          course_name: "体育",
          attempt_count: 1,
          effective_attempt_id: 9,
          credit: null,
          score_numeric: null,
          gpa: null,
          source_ref: makeSourceRef({ source_kind: "academic_batch", scope: "personal" }),
        },
      ],
    });

    const wrapper = mountPage();
    await flushPromises();

    const gradReqRow = wrapper.find('[data-testid="branch-graduation"] [data-testid="requirement-row"]');
    const reqNums = gradReqRow.findAll(".req-num").map((n) => n.text());
    expect(reqNums).toEqual(["—", "—", "—"]);

    const gradTotals = wrapper.find('[data-testid="branch-graduation"] [data-testid="branch-totals"]');
    expect(gradTotals.findAll(".req-num").map((n) => n.text())).toEqual(["—", "—", "—"]);

    const courseRow = wrapper.find('[data-testid="grade-course-row"]');
    expect(courseRow.findAll(".req-num").map((n) => n.text())).toEqual(["—", "—", "—"]);
  });

  it("c5: renders merged courses, expands attempts on click, shows 8-char sha256 or 无来源 and 来源不可用", async () => {
    const batchSha = "a1b2c3d4e5f600112233445566778899";
    const batchRef = makeSourceRef({
      source_kind: "academic_batch",
      source_id: 50,
      scope: "personal",
      file_sha256: batchSha,
      usable: true,
    });
    const unlinkedRef = makeSourceRef({
      source_kind: "academic_batch",
      source_id: 0,
      scope: "personal",
      file_sha256: null,
      usable: false,
      availability_status: "blocked_by_source",
      block_reason: "source_unlinked",
    });

    mockedFetchGraduation.mockResolvedValueOnce(makeGraduationResponse());
    mockedFetchGrades.mockResolvedValueOnce({
      term: null,
      courses: [
        {
          course_name: "高等数学",
          attempt_count: 2,
          effective_attempt_id: 2,
          credit: 4,
          score_numeric: 88,
          gpa: 3.8,
          source_ref: batchRef,
        },
        {
          course_name: "线性代数",
          attempt_count: 1,
          effective_attempt_id: 3,
          credit: 3,
          score_numeric: 75,
          gpa: 2.5,
          source_ref: unlinkedRef,
        },
      ],
      items: [
        {
          id: 1,
          term: "2024-2025-1",
          course_name: "高等数学",
          course_kind: "必修",
          credit: 4,
          score_raw: "58",
          score_numeric: 58,
          gpa: 0,
          attempt_key: "default",
          created_at: "2026-11-19T00:00:00Z",
          source_ref: batchRef,
        },
        {
          id: 2,
          term: "2024-2025-2",
          course_name: "高等数学",
          course_kind: "必修",
          credit: 4,
          score_raw: "88",
          score_numeric: 88,
          gpa: 3.8,
          attempt_key: "retake-1",
          created_at: "2026-11-20T00:00:00Z",
          source_ref: batchRef,
        },
        {
          id: 3,
          term: "2024-2025-1",
          course_name: "线性代数",
          course_kind: "必修",
          credit: 3,
          score_raw: "75",
          score_numeric: 75,
          gpa: 2.5,
          attempt_key: "default",
          created_at: "2026-11-20T00:00:00Z",
          source_ref: unlinkedRef,
        },
      ],
    });

    const wrapper = mountPage();
    await flushPromises();

    const courseRows = wrapper.findAll('[data-testid="grade-course-row"]');
    expect(courseRows).toHaveLength(2);
    expect(courseRows[0].find('[data-testid="course-source-hash"]').text()).toBe("a1b2c3d4");
    expect(courseRows[1].find('[data-testid="course-source-hash"]').text()).toBe("无来源");
    expect(courseRows[1].find('[data-testid="grade-source-unusable"]').text()).toBe("来源不可用");

    // 展开前不渲染 attempt 行
    expect(wrapper.findAll('[data-testid="grade-attempt-row"]')).toHaveLength(0);

    // 点击第一门课程展开 2 条 attempt
    await courseRows[0].trigger("click");
    const attempts = wrapper.findAll('[data-testid="grade-attempt-row"]');
    expect(attempts).toHaveLength(2);
    expect(attempts[0].text()).toContain("2024-2025-1");
    expect(attempts[0].text()).toContain("default");
    expect(attempts[0].text()).toContain("58");
    expect(attempts[1].text()).toContain("2024-2025-2");
    expect(attempts[1].text()).toContain("retake-1");
    expect(attempts[1].text()).toContain("88");
  });

  it("c6: empty rule state shows banner and contains no hardcoded threshold values", async () => {
    mockedFetchGraduation.mockResolvedValueOnce({
      student: { department: "", grade: "未填年级" },
      graduation: {
        kind: "graduation",
        status: "unknown",
        reason_code: "rule_missing",
        rule: null,
        items: [],
        totals: { required: null, earned: null, deficit: null },
      },
      degree: {
        kind: "degree",
        status: "unknown",
        reason_code: "rule_missing",
        rule: null,
        items: [],
        totals: { required: null, earned: null, deficit: null },
      },
    });
    mockedFetchGrades.mockResolvedValueOnce(makeEmptyGrades());

    const wrapper = mountPage();
    await flushPromises();

    expect(wrapper.find('[data-testid="student-profile"]').text()).toBe("未填年级");
    expect(wrapper.find('[data-testid="empty-rules-banner"]').text()).toContain(
      "尚未配置学业规则，无法给出毕业/学位结论",
    );
    expect(wrapper.find('[data-testid="grades-empty"]').text()).toContain("还没有导入成绩");

    const renderedText = wrapper.text();
    for (const forbidden of ["160", "2.0", "60", "3.5"]) {
      expect(renderedText).not.toContain(forbidden);
    }
  });

  it("c7: shows error banner and retry button that calls both APIs again", async () => {
    mockedFetchGraduation.mockRejectedValueOnce(new ApiError("SERVER_ERROR", "毕业规则读取失败", 500));
    mockedFetchGrades.mockResolvedValueOnce(makeEmptyGrades());

    const wrapper = mountPage();
    await flushPromises();

    expect(mockedFetchGraduation).toHaveBeenCalledTimes(1);
    expect(mockedFetchGrades).toHaveBeenCalledTimes(1);

    const errBox = wrapper.find('[data-testid="error-state"]');
    expect(errBox.exists()).toBe(true);
    expect(errBox.text()).toContain("毕业规则读取失败");

    mockedFetchGraduation.mockResolvedValueOnce(makeGraduationResponse());
    mockedFetchGrades.mockResolvedValueOnce(makeEmptyGrades());
    await wrapper.find('[data-testid="retry-btn"]').trigger("click");
    await flushPromises();

    expect(mockedFetchGraduation).toHaveBeenCalledTimes(2);
    expect(mockedFetchGrades).toHaveBeenCalledTimes(2);
    expect(wrapper.find('[data-testid="error-state"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="branch-graduation"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="branch-degree"]').exists()).toBe(true);
  });
});
