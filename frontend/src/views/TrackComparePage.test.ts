import { beforeEach, describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";
import TrackComparePage from "./TrackComparePage.vue";
import { fetchSchools, type TrackSchoolItem } from "../api/tracks";

vi.mock("../api/tracks", () => ({
  fetchSchools: vi.fn(),
  fetchOverview: vi.fn(),
}));

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

// 合成测试数据：不得使用真实高校材料
function makeSchool(overrides: Partial<TrackSchoolItem> = {}): TrackSchoolItem {
  return {
    id: 1,
    school_name: "示例高校甲",
    major_name: "计算机技术",
    exam_subject: "408 统考",
    retest_line: 340,
    admission_ratio: "5:1",
    status: "known",
    reason_code: null,
    source_ref: {
      source_kind: "knowledge_version",
      source_id: 101,
      scope: "campus",
      label: "示例招生简章 v1",
      usable: true,
      availability_status: "available",
      block_reason: null,
    },
    ...overrides,
  };
}

describe("TrackComparePage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders all schools side by side", async () => {
    // 合成测试数据
    vi.mocked(fetchSchools).mockResolvedValueOnce({
      items: [
        makeSchool({ id: 1, school_name: "示例高校甲", retest_line: 340, admission_ratio: "5:1", exam_subject: "408 统考" }),
        makeSchool({ id: 2, school_name: "示例高校乙", major_name: "软件工程", retest_line: 330, admission_ratio: "6:1", exam_subject: "数据结构" }),
        makeSchool({ id: 3, school_name: "示例高校丙", major_name: "人工智能", retest_line: 320, admission_ratio: "4:1", exam_subject: "算法基础" }),
      ],
    });

    const w = mount(TrackComparePage);
    await tick();

    const cols = w.findAll(".cmp-col");
    expect(cols).toHaveLength(3);
    expect(cols[0].text()).toContain("示例高校甲");
    expect(cols[0].text()).toContain("计算机技术");
    expect(cols[0].get('[data-testid="school-line"]').text()).toBe("340");
    expect(cols[0].get('[data-testid="school-ratio"]').text()).toBe("5:1");
    expect(cols[0].get('[data-testid="school-subject"]').text()).toBe("408 统考");
    expect(cols[0].get('[data-testid="school-source"]').text()).toBe("来源：示例招生简章 v1");
    expect(cols[1].text()).toContain("示例高校乙");
    expect(cols[2].text()).toContain("示例高校丙");
    expect(w.text()).not.toContain("演示模型");
    expect(w.text()).not.toContain("虚构数据");
    w.unmount();
  });

  it("renders field-level unknown values without masking published fields (field_unpublished & edge values)", async () => {
    // 合成测试数据：覆盖 field_unpublished 两方向、exam_subject 空串、admission_ratio="0" 与空白串
    vi.mocked(fetchSchools).mockResolvedValueOnce({
      items: [
        makeSchool({
          id: 11,
          school_name: "示例高校丁",
          exam_subject: "",
          retest_line: 350,
          admission_ratio: null,
          status: "unknown",
          reason_code: "field_unpublished",
        }),
        makeSchool({
          id: 12,
          school_name: "示例高校戊",
          exam_subject: "自命题 801",
          retest_line: null,
          admission_ratio: "1:8",
          status: "unknown",
          reason_code: "field_unpublished",
        }),
        makeSchool({
          id: 13,
          school_name: "示例高校己",
          retest_line: 315,
          admission_ratio: "0",
          status: "known",
          reason_code: null,
        }),
        makeSchool({
          id: 14,
          school_name: "示例高校庚",
          retest_line: 318,
          admission_ratio: "   ",
          status: "unknown",
          reason_code: "field_unpublished",
        }),
      ],
    });

    const w = mount(TrackComparePage);
    await tick();

    const cols = w.findAll(".cmp-col");
    expect(cols).toHaveLength(4);

    // 方向一：retest_line=350 已公布，admission_ratio=null 未公布，exam_subject="" 未公布
    expect(cols[0].get('[data-testid="school-line"]').text()).toBe("350");
    expect(cols[0].get('[data-testid="school-ratio"]').text()).toBe("未公布");
    expect(cols[0].get('[data-testid="school-subject"]').text()).toBe("未公布");
    expect(cols[0].get('[data-testid="school-reason"]').text()).toBe("原件未公布该字段");

    // 方向二：retest_line=null 未公布，admission_ratio="1:8" 已公布
    expect(cols[1].get('[data-testid="school-line"]').text()).toBe("未公布");
    expect(cols[1].get('[data-testid="school-ratio"]').text()).toBe("1:8");
    expect(cols[1].get('[data-testid="school-subject"]').text()).toBe("自命题 801");
    expect(cols[1].get('[data-testid="school-reason"]').text()).toBe("原件未公布该字段");

    // admission_ratio="0" 原样显示
    expect(cols[2].get('[data-testid="school-ratio"]').text()).toBe("0");
    expect(cols[2].find('[data-testid="school-reason"]').exists()).toBe(false);

    // admission_ratio="   " 空白防御归一为 未公布
    expect(cols[3].get('[data-testid="school-line"]').text()).toBe("318");
    expect(cols[3].get('[data-testid="school-ratio"]').text()).toBe("未公布");

    w.unmount();
  });

  it("renders source_missing and source_blocked rows as 未公布 and hides only source line when label missing/blank", async () => {
    // 合成测试数据：覆盖 source_missing / source_blocked 及缺失/空白 source_ref.label
    vi.mocked(fetchSchools).mockResolvedValueOnce({
      items: [
        makeSchool({
          id: 21,
          school_name: "示例高校辛",
          retest_line: null,
          admission_ratio: null,
          status: "unknown",
          reason_code: "source_missing",
          source_ref: {},
        }),
        makeSchool({
          id: 22,
          school_name: "示例高校壬",
          retest_line: null,
          admission_ratio: null,
          status: "unknown",
          reason_code: "source_blocked",
          source_ref: { label: "   " },
        }),
      ],
    });

    const w = mount(TrackComparePage);
    await tick();

    const cols = w.findAll(".cmp-col");
    expect(cols).toHaveLength(2);

    expect(cols[0].get('[data-testid="school-line"]').text()).toBe("未公布");
    expect(cols[0].get('[data-testid="school-ratio"]').text()).toBe("未公布");
    expect(cols[0].get('[data-testid="school-reason"]').text()).toBe("来源缺失，数值未公布");
    expect(cols[0].find('[data-testid="school-source"]').exists()).toBe(false);

    expect(cols[1].get('[data-testid="school-line"]').text()).toBe("未公布");
    expect(cols[1].get('[data-testid="school-ratio"]').text()).toBe("未公布");
    expect(cols[1].get('[data-testid="school-reason"]').text()).toBe("来源不可用，数值未公布");
    expect(cols[1].find('[data-testid="school-source"]').exists()).toBe(false);

    w.unmount();
  });

  it("respects loading > error > empty > grid state priority", async () => {
    // 合成测试数据：loading 未 resolve 时不得提前落入 empty 态
    let resolvePending!: (v: { items: TrackSchoolItem[] }) => void;
    vi.mocked(fetchSchools).mockImplementationOnce(
      () => new Promise((resolve) => { resolvePending = resolve; }),
    );

    const wLoading = mount(TrackComparePage);
    expect(wLoading.text()).toContain("加载中…");
    expect(wLoading.find(".cmp-grid").exists()).toBe(false);
    expect(wLoading.text()).not.toContain("暂无选校规则");
    expect(wLoading.text()).not.toContain("加载失败");

    resolvePending({ items: [makeSchool({ id: 31, school_name: "示例高校癸" })] });
    await tick();
    expect(wLoading.text()).not.toContain("加载中…");
    expect(wLoading.findAll(".cmp-col")).toHaveLength(1);
    wLoading.unmount();

    // 空态
    vi.mocked(fetchSchools).mockResolvedValueOnce({ items: [] });
    const wEmpty = mount(TrackComparePage);
    await tick();
    expect(wEmpty.text()).toContain("暂无选校规则，请联系管理员维护");
    expect(wEmpty.find(".cmp-grid").exists()).toBe(false);
    wEmpty.unmount();

    // 错误态
    vi.mocked(fetchSchools).mockRejectedValueOnce(new Error("network down"));
    const wError = mount(TrackComparePage);
    await tick();
    expect(wError.text()).toContain("选校数据加载失败，请稍后重试");
    expect(wError.find(".cmp-grid").exists()).toBe(false);
    wError.unmount();
  });
});
