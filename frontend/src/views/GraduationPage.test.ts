import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock("../api/academics", () => ({
  fetchGraduation: vi.fn(),
  fetchGrades: vi.fn(),
}));

import { fetchGrades, fetchGraduation } from "../api/academics";
import type { GradesResponse, GraduationResponse, SourceRef } from "../api/types";
import GraduationPage from "./GraduationPage.vue";

const mockedFetchGraduation = vi.mocked(fetchGraduation);
const mockedFetchGrades = vi.mocked(fetchGrades);

const sourceRef: SourceRef = {
  source_kind: "knowledge_version",
  source_id: 11,
  label: "培养方案 v1",
  scope: "campus",
  publisher: "教务处",
  source_url: null,
  file_name: "rule.pdf",
  file_sha256: "1234567890abcdef",
  captured_at: "2026-11-20T00:00:00Z",
  effective_at: "2026-09-01",
  expires_at: null,
  usable: true,
  availability_status: "usable",
  block_reason: null,
};

const graduationSample: GraduationResponse = {
  student: { department: "人工智能学院", grade: "2023级" },
  graduation: {
    kind: "graduation",
    status: "met",
    reason_code: null,
    rule: { version_no: 1, source_ref: sourceRef },
    items: [
      { id: "req-1", title: "通识必修学分", status: "met", reason_code: null, required: 10, earned: 12, deficit: 0 },
    ],
    totals: { required: 10, earned: 12, deficit: 0 },
  },
  degree: {
    kind: "degree",
    status: "unmet",
    reason_code: null,
    rule: { version_no: 1, source_ref: sourceRef },
    items: [
      { id: "req-2", title: "学位课绩点", status: "unmet", reason_code: null, required: 3, earned: 2.8, deficit: 0.2 },
    ],
    totals: { required: null, earned: null, deficit: null },
  },
};

const gradesSample: GradesResponse = {
  term: null,
  items: [],
  courses: [],
};

const wrappers: ReturnType<typeof mount>[] = [];

beforeEach(() => {
  mockedFetchGraduation.mockReset();
  mockedFetchGrades.mockReset();
});

afterEach(() => {
  while (wrappers.length > 0) {
    wrappers.pop()?.unmount();
  }
});

describe("GraduationPage", () => {
  it("renders separate graduation and degree branches from real API", async () => {
    mockedFetchGraduation.mockResolvedValueOnce(graduationSample);
    mockedFetchGrades.mockResolvedValueOnce(gradesSample);

    const w = mount(GraduationPage);
    wrappers.push(w);
    await flushPromises();

    expect(w.text()).toContain("毕业自查");
    expect(w.find('[data-testid="branch-graduation"]').text()).toContain("毕业要求");
    expect(w.find('[data-testid="branch-graduation"] [data-testid="branch-status"]').text()).toBe("达标");
    expect(w.find('[data-testid="branch-degree"]').text()).toContain("学位要求");
    expect(w.find('[data-testid="branch-degree"] [data-testid="branch-status"]').text()).toBe("未达标");
    expect(w.findAll('[data-testid="requirement-row"]')).toHaveLength(2);
  });
});
