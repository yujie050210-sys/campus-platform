import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { nextTick } from "vue";

vi.mock("../../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../api/client")>();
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
    newIdempotencyKey: () => `flex-idem-${++seq}`,
  };
});

import * as clientModule from "../../../api/client";
import { validateAcademicFile } from "../../../api/academics";
import type {
  AcademicImportNeedsMappingResponse,
  AcademicImportPreviewResponse,
} from "../../../api/types";
import ImportDialog from "../ImportDialog.vue";
import ImportPreview from "../ImportPreview.vue";
import { classifyImportError } from "../importErrors";

const mockedApi = vi.mocked(clientModule.api);
const mountedWrappers: ReturnType<typeof mount>[] = [];

afterEach(() => {
  while (mountedWrappers.length > 0) {
    mountedWrappers.pop()?.unmount();
  }
});

beforeEach(() => {
  mockedApi.mockReset();
});

describe("M3-C flexible_v1 import UI & mapping", () => {
  it("keeps validateAcademicFile default p1_template strict while flexible_v1 accepts html/xls", () => {
    const htmlFile = new File(["<table></table>"], "schedule.html", { type: "text/html" });
    const xlsFile = new File(["<table></table>"], "grades.xls", { type: "application/vnd.ms-excel" });

    expect(validateAcademicFile(htmlFile).ok).toBe(false);
    expect(validateAcademicFile(xlsFile).ok).toBe(false);

    expect(validateAcademicFile(htmlFile, "flexible_v1")).toEqual({ ok: true, format: "html" });
    expect(validateAcademicFile(xlsFile, "flexible_v1")).toEqual({ ok: true, format: "html" });
  });

  it("defaults ImportDialog to p1_template and unlocks flexible switcher, empty grades term, template link, and needs_mapping flow", async () => {
    // 1) Default profile is p1_template (no profile switcher)
    const p1Wrapper = mount(ImportDialog, {
      props: { modelValue: true },
      global: { stubs: { Teleport: true } },
    });
    mountedWrappers.push(p1Wrapper);
    await flushPromises();
    expect(p1Wrapper.find('[data-testid="profile-switcher"]').exists()).toBe(false);
    expect(p1Wrapper.text()).toContain("p1_template");

    // 2) Flexible profile with grades allows empty term and handles needs_mapping -> previewed
    const flexWrapper = mount(ImportDialog, {
      props: { modelValue: true, defaultProfile: "flexible_v1", defaultKind: "grades" },
      global: { stubs: { Teleport: true } },
    });
    mountedWrappers.push(flexWrapper);
    await flushPromises();

    expect(flexWrapper.find('[data-testid="profile-switcher"]').exists()).toBe(true);
    expect(flexWrapper.find('[data-testid="download-template-link"]').attributes("href")).toBe(
      "/api/v1/academics/templates/grades",
    );

    const tabs = flexWrapper.findAll('[role="tab"]');
    await tabs[1].trigger("click");
    await flexWrapper.find("select[disabled]") // no-op check
    // Switch text format to csv
    const selects = flexWrapper.findAll("select");
    await selects[2].setValue("csv");
    await flexWrapper.find("textarea").setValue("自定义课名,最终得分,课程学分\n算法设计,92,3.0");

    const needsMappingResp: AcademicImportNeedsMappingResponse = {
      status: "needs_mapping",
      kind: "grades",
      source_format: "csv",
      detected_headers: ["自定义课名", "最终得分", "课程学分"],
      auto_mapping: { course_name: 0, score: null, credit: 2 },
      required_fields: ["course_name", "score"],
      optional_fields: ["credit", "term"],
      sample_rows: [["算法设计", "92", "3.0"]],
      missing_fields: ["score"],
    };
    const previewedResp: AcademicImportPreviewResponse = {
      batch_id: 202,
      status: "previewed",
      preview_hash: "d".repeat(64),
      kind: "grades",
      term: "__multi__",
      terms: ["2025-2026-1", "2025-2026-2"],
      term_groups: [
        { term: "2025-2026-1", record_count: 1 },
        { term: "2025-2026-2", record_count: 1 },
      ],
      scope: "partial",
      identity_status: "user_attested",
      adapter_version: "flexible-v1",
      base_revision: 1,
      record_count: 2,
      records: [
        {
          course_name: "算法设计",
          course_kind: "必修",
          credit: "3.0",
          score_raw: "92",
          score_numeric: "92",
          gpa: "4.0",
          attempt_key: "default",
          term: "2025-2026-1",
        },
        {
          course_name: "编译原理",
          course_kind: "必修",
          credit: "3.0",
          score_raw: "88",
          score_numeric: "88",
          gpa: "3.7",
          attempt_key: "default",
          term: "2025-2026-2",
        },
      ],
      warnings: [],
      expires_at: new Date(Date.now() + 30 * 60 * 1000).toISOString(),
    };

    mockedApi
      .mockResolvedValueOnce(needsMappingResp)
      .mockResolvedValueOnce(previewedResp);

    const previewBtn = flexWrapper
      .findAll(".dialog-footer button")
      .find((b) => b.text().includes("预览"));
    await previewBtn!.trigger("click");
    await flushPromises();
    await nextTick();

    // Entered mapping phase: auto-mapped numeric columns are pre-selected
    expect(flexWrapper.find('[data-testid="column-mapping-step"]').exists()).toBe(true);
    expect(
      (flexWrapper.find('[data-testid="mapping-select-course_name"]').element as HTMLSelectElement)
        .value,
    ).toBe("0");
    expect(
      (flexWrapper.find('[data-testid="mapping-select-credit"]').element as HTMLSelectElement)
        .value,
    ).toBe("2");
    await flexWrapper.find('[data-testid="mapping-select-score"]').setValue("0");
    expect(flexWrapper.get('[data-testid="mapping-confirm-btn"]').attributes("disabled")).toBeDefined();
    expect(flexWrapper.get('[role="alert"]').text()).toContain("同一列");
    await flexWrapper.find('[data-testid="mapping-select-score"]').setValue("1");
    await flexWrapper.find('[data-testid="mapping-confirm-btn"]').trigger("click");
    await flushPromises();
    await nextTick();

    // Resubmitted with integer column_mapping (auto + manual mixed) and entered previewed with multi-term display
    expect(mockedApi).toHaveBeenCalledTimes(2);
    expect(mockedApi.mock.calls[1][1]?.body).toMatchObject({
      source_profile: "flexible_v1",
      column_mapping: { course_name: 0, score: 1, credit: 2 },
    });
    expect(flexWrapper.find('[data-testid="preview-term-groups"]').exists()).toBe(true);
    expect(flexWrapper.find('[data-testid="preview-term-col"]').exists()).toBe(true);
  });

  it("renders multi-term groups in ImportPreview and classifies LEGACY_XLS_UNSUPPORTED cleanly", () => {
    const preview: AcademicImportPreviewResponse = {
      batch_id: 303,
      status: "previewed",
      preview_hash: "e".repeat(64),
      kind: "grades",
      term: "__multi__",
      terms: ["2024-2025-1", "2024-2025-2"],
      term_groups: [
        { term: "2024-2025-1", record_count: 1 },
        { term: "2024-2025-2", record_count: 1 },
      ],
      scope: "partial",
      identity_status: "user_attested",
      adapter_version: "flexible-v1",
      base_revision: 0,
      record_count: 2,
      records: [
        {
          course_name: "大学英语",
          course_kind: "必修",
          credit: "2.0",
          score_raw: "85",
          score_numeric: "85",
          gpa: "3.7",
          attempt_key: "default",
          term: "2024-2025-1",
        },
        {
          course_name: "操作系统",
          course_kind: "必修",
          credit: "4.0",
          score_raw: "91",
          score_numeric: "91",
          gpa: "4.0",
          attempt_key: "default",
          term: "2024-2025-2",
        },
      ],
      warnings: [],
      expires_at: "2026-12-01T00:00:00Z",
    };

    const wrapper = mount(ImportPreview, {
      props: {
        preview,
        sourceProfile: "flexible_v1",
        sourceFormat: "xlsx",
        isExpired: false,
        remainingText: "有效期剩余 30 分钟",
      },
    });
    mountedWrappers.push(wrapper);
    expect(wrapper.find('[data-testid="preview-term-groups"]').text()).toContain("2024-2025-1");
    expect(wrapper.find('[data-testid="preview-term-groups"]').text()).toContain("2024-2025-2");

    const err = classifyImportError(
      new clientModule.ApiError("LEGACY_XLS_UNSUPPORTED", "不支持旧版 xls", 400),
      "preview",
    );
    expect(err.title).toContain(".xls");
    expect(err.actionHint).toContain(".xlsx");
  });
});
