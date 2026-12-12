import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import type { GradeItem, SourceRef } from "../../api/types";
import GpaSimulator from "../../components/academics/GpaSimulator.vue";
import {
  calculateGpa,
  gradeItemsToEntries,
  mapRawScoreToNumeric,
  scoreToGpaPoint,
} from "../../utils/gpa";

const dummySource: SourceRef = {
  source_kind: "academic_batch",
  source_id: 1,
  label: "成绩单",
  scope: "personal",
  publisher: null,
  source_url: null,
  file_name: "grades.xlsx",
  file_sha256: "a".repeat(64),
  captured_at: "2026-11-29T00:00:00Z",
  effective_at: null,
  expires_at: null,
  usable: true,
  availability_status: "usable",
  block_reason: null,
};

function makeGrade(overrides: Partial<GradeItem> = {}): GradeItem {
  return {
    id: 1,
    term: "2025-2026-1",
    course_name: "高等数学",
    course_kind: "必修",
    credit: 4,
    score_raw: "90",
    score_numeric: 90,
    gpa: 4.0,
    attempt_key: "default",
    created_at: "2026-11-29T00:00:00Z",
    source_ref: dummySource,
    ...overrides,
  };
}

describe("M3-C GPA simulator pure calculations & component", () => {
  it("converts 4.0/5.0 scales and five-level/letter grades accurately", () => {
    expect(scoreToGpaPoint(95, "5.0")).toBe(4.5);
    expect(scoreToGpaPoint(90, "5.0")).toBe(4.0);
    expect(scoreToGpaPoint(60, "5.0")).toBe(1.0);
    expect(scoreToGpaPoint(59, "5.0")).toBe(0);

    expect(scoreToGpaPoint(92, "4.0")).toBe(4.0);
    expect(scoreToGpaPoint(87, "4.0")).toBe(3.7);
    expect(scoreToGpaPoint(83, "4.0")).toBe(3.3);
    expect(scoreToGpaPoint(79, "4.0")).toBe(3.0);
    expect(scoreToGpaPoint(76, "4.0")).toBe(2.7);
    expect(scoreToGpaPoint(73, "4.0")).toBe(2.3);
    expect(scoreToGpaPoint(69, "4.0")).toBe(2.0);
    expect(scoreToGpaPoint(65, "4.0")).toBe(1.5);
    expect(scoreToGpaPoint(61, "4.0")).toBe(1.0);
    expect(scoreToGpaPoint(55, "4.0")).toBe(0);

    expect(mapRawScoreToNumeric("优秀")).toBe(95);
    expect(mapRawScoreToNumeric("良")).toBe(85);
    expect(mapRawScoreToNumeric("及格")).toBe(65);
    expect(mapRawScoreToNumeric("A-")).toBe(90);
    expect(mapRawScoreToNumeric("免修")).toBeNull();
    expect(mapRawScoreToNumeric("P")).toBeNull();
  });

  it("handles zero denominator, exclusions, original gpa vs unified scale, and retake modes", () => {
    const empty = calculateGpa([], { scale: "4.0" });
    expect(empty.gpa).toBeNull();
    expect(empty.formattedGpa).toBe("—");

    const items: GradeItem[] = [
      makeGrade({ id: 1, course_name: "高数", credit: 4, score_raw: "58", score_numeric: 58, gpa: 0, term: "2025-2026-1" }),
      makeGrade({ id: 2, course_name: "高数", credit: 4, score_raw: "90", score_numeric: 90, gpa: 4.2, term: "2025-2026-2", attempt_key: "retake-1" }),
      makeGrade({ id: 3, course_name: "体育免修", credit: 1, score_raw: "免修", score_numeric: null, gpa: null }),
      makeGrade({ id: 4, course_name: "无学分讲座", credit: 0, score_raw: "95", score_numeric: 95, gpa: 4.0 }),
    ];

    const entries = gradeItemsToEntries(items);
    // 默认：原始 gpa 优先 (4.2) + 重修取最高
    const bestOrig = calculateGpa(entries, { scale: "4.0", forceUnifiedScale: false, retakeMode: "highest" });
    expect(bestOrig.gpa).toBe(4.2);
    expect(bestOrig.totalCredits).toBe(4);
    expect(bestOrig.excluded).toHaveLength(3); // 免修、无学分、被覆盖初修

    // 统一按 4.0 制重算：90 -> 4.0
    const bestUnified = calculateGpa(entries, { scale: "4.0", forceUnifiedScale: true, retakeMode: "highest" });
    expect(bestUnified.gpa).toBe(4.0);

    // 包含全部修读记录：(4*0 + 4*4.0) / 8 = 2.00
    const allUnified = calculateGpa(entries, { scale: "4.0", forceUnifiedScale: true, retakeMode: "all" });
    expect(allUnified.gpa).toBe(2.0);
    expect(allUnified.totalCredits).toBe(8);
  });

  it("F-05: ranks retakes by backend rules (score_numeric presence -> score -> term -> attempt_key -> id) regardless of original gpa", () => {
    const conflictItems: GradeItem[] = [
      // Lower score_numeric (85) but higher original gpa (4.5)
      makeGrade({
        id: 10,
        course_name: "线性代数",
        credit: 3,
        score_raw: "85",
        score_numeric: 85,
        gpa: 4.5,
        term: "2025-2026-1",
        attempt_key: "default",
      }),
      // Higher score_numeric (90) but lower original gpa (3.8) -> MUST WIN, and use 3.8 as point!
      makeGrade({
        id: 11,
        course_name: "线性代数",
        credit: 3,
        score_raw: "90",
        score_numeric: 90,
        gpa: 3.8,
        term: "2025-2026-2",
        attempt_key: "retake-1",
      }),
    ];
    const res = calculateGpa(gradeItemsToEntries(conflictItems), {
      scale: "4.0",
      forceUnifiedScale: false,
      retakeMode: "highest",
    });
    expect(res.gpa).toBe(3.8);
    expect(res.countedCount).toBe(1);
    expect(res.excluded).toHaveLength(1);
    expect(res.excluded[0].term).toBe("2025-2026-1");

    // Tie-breaking: same score_numeric -> higher term -> higher attempt_key -> higher id
    const tieItems: GradeItem[] = [
      makeGrade({
        id: 20,
        course_name: "概率论",
        credit: 3,
        score_raw: "88",
        score_numeric: 88,
        gpa: 3.5,
        term: "2025-2026-1",
        attempt_key: "attempt-a",
      }),
      makeGrade({
        id: 21,
        course_name: "概率论",
        credit: 3,
        score_raw: "88",
        score_numeric: 88,
        gpa: 3.9,
        term: "2025-2026-1",
        attempt_key: "attempt-b",
      }),
    ];
    const tieRes = calculateGpa(gradeItemsToEntries(tieItems), {
      scale: "4.0",
      forceUnifiedScale: false,
      retakeMode: "highest",
    });
    expect(tieRes.gpa).toBe(3.9);
  });

  it("R-02: ranks numeric score_numeric above letter/five-level (score_numeric=null) like backend, while allowing simulated score override", () => {
    const gradeVsNumeric: GradeItem[] = [
      // Five-level grade "优" with score_numeric=null and higher original gpa=4.5
      makeGrade({
        id: 30,
        course_name: "高等数学",
        credit: 4,
        score_raw: "优",
        score_numeric: null,
        gpa: 4.5,
        term: "2025-2026-2",
        attempt_key: "retake-1",
      }),
      // Numeric grade "85" with score_numeric=85 and lower original gpa=3.7 -> MUST WIN like backend!
      makeGrade({
        id: 31,
        course_name: "高等数学",
        credit: 4,
        score_raw: "85",
        score_numeric: 85,
        gpa: 3.7,
        term: "2025-2026-1",
        attempt_key: "default",
      }),
    ];
    const entries = gradeItemsToEntries(gradeVsNumeric);
    const defaultRes = calculateGpa(entries, {
      scale: "4.0",
      forceUnifiedScale: false,
      retakeMode: "highest",
    });
    expect(defaultRes.gpa).toBe(3.7);
    expect(defaultRes.excluded).toHaveLength(1);
    expect(defaultRes.excluded[0].term).toBe("2025-2026-2");

    // Also under forceUnifiedScale=true: "优" maps to 95 for conversion ONLY, NOT for ranking -> 85 still wins (3.7)!
    const unifiedRes = calculateGpa(entries, {
      scale: "4.0",
      forceUnifiedScale: true,
      retakeMode: "highest",
    });
    expect(unifiedRes.gpa).toBe(3.7);

    // Letter grade "A" (score_numeric=null, gpa=null) vs numeric "80" (score_numeric=80, gpa=3.0) -> numeric 80 wins!
    const letterVsNumeric = gradeItemsToEntries([
      makeGrade({
        id: 32,
        course_name: "离散数学",
        credit: 3,
        score_raw: "A",
        score_numeric: null,
        gpa: null,
        term: "2025-2026-2",
      }),
      makeGrade({
        id: 33,
        course_name: "离散数学",
        credit: 3,
        score_raw: "80",
        score_numeric: 80,
        gpa: 3.0,
        term: "2025-2026-1",
      }),
    ]);
    expect(calculateGpa(letterVsNumeric, { scale: "4.0", retakeMode: "highest" }).gpa).toBe(3.0);

    // When user simulates editing the "优" row to "95", simulated score participates in ranking -> 95 > 85 wins (4.0)!
    const simulatedEntries = entries.map((e) =>
      e.id === 30 ? { ...e, simulatedScoreRaw: "95" } : e,
    );
    expect(calculateGpa(simulatedEntries, { scale: "4.0", retakeMode: "highest" }).gpa).toBe(4.0);
  });

  it("mounts GpaSimulator offline, simulates hypothetical course & reset without mutating input items", async () => {
    const items: GradeItem[] = [
      makeGrade({ id: 1, course_name: "数据结构", credit: 4, score_raw: "80", score_numeric: 80, gpa: 3.0 }),
    ];
    const snapshotBefore = JSON.stringify(items);

    const wrapper = mount(GpaSimulator, { props: { items } });
    expect(wrapper.find('[data-testid="gpa-real-value"]').text()).toBe("3.00");
    expect(wrapper.find('[data-testid="gpa-sim-value"]').text()).toBe("3.00");

    // 添加假设课程：4 学分 95 分 (4.0 制 = 4.0) -> (4*3.0 + 4*4.0)/8 = 3.50, Δ = +0.50
    await wrapper.find('[data-testid="gpa-add-hyp-toggle"]').trigger("click");
    await wrapper.find('[data-testid="gpa-hyp-name"]').setValue("机器学习");
    await wrapper.find('[data-testid="gpa-hyp-credit"]').setValue(4);
    await wrapper.find('[data-testid="gpa-hyp-score"]').setValue("95");
    await wrapper.find('[data-testid="gpa-hyp-submit"]').trigger("click");

    expect(wrapper.find('[data-testid="gpa-real-value"]').text()).toBe("3.00");
    expect(wrapper.find('[data-testid="gpa-sim-value"]').text()).toBe("3.50");
    expect(wrapper.find('[data-testid="gpa-delta"]').text()).toBe("+0.50");

    // 重置恢复原状
    await wrapper.find('[data-testid="gpa-reset-btn"]').trigger("click");
    expect(wrapper.find('[data-testid="gpa-sim-value"]').text()).toBe("3.00");
    expect(JSON.stringify(items)).toBe(snapshotBefore);
    wrapper.unmount();
  });
});
