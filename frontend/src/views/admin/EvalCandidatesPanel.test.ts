import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import type { EvalCandidate } from "../../api/types";

vi.mock("../../api/client", () => {
  class ApiError extends Error {
    code: string;
    status: number;
    constructor(code: string, message: string, status: number) {
      super(message);
      this.code = code;
      this.status = status;
    }
  }
  return {
    api: vi.fn(),
    apiBlob: vi.fn(),
    ApiError,
    formatDateTime: (value: string | null | undefined) => (value ? value.slice(0, 16) : "—"),
  };
});

import { api, apiBlob, ApiError } from "../../api/client";
import { useAuth } from "../../stores/auth";
import EvalCandidatesPanel from "./EvalCandidatesPanel.vue";

const mockedApi = vi.mocked(api);
const mockedApiBlob = vi.mocked(apiBlob);

function makeCandidate(overrides: Partial<EvalCandidate> = {}): EvalCandidate {
  return {
    id: 1,
    school_id: 3442,
    school_scope_id: 3442,
    source_type: "feedback",
    source_ref: "feedback:10",
    question_redacted: "转专业成绩要求是什么？",
    normalized_question: "转专业成绩要求是什么？",
    bad_answer_redacted: "未能找到相关内容。",
    reason_code: "NO_EVIDENCE",
    issue_type: "incorrect",
    status: "draft",
    expected_status: "",
    expected_reason_code: "",
    golden_answer: "",
    gold_evidence_keys: [],
    tags: [],
    redaction_version: "v1",
    occurrence_count: 2,
    reject_reason: "",
    version: 1,
    created_by: 1,
    reviewed_by: null,
    export_batch: null,
    export_error: "",
    created_at: "2026-12-01T08:00:00Z",
    updated_at: "2026-12-01T08:00:00Z",
    reviewed_at: null,
    exported_at: null,
    export_started_at: null,
    ...overrides,
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  mockedApi.mockReset();
  mockedApiBlob.mockReset();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("M4-B2 EvalCandidatesPanel", () => {
  it("renders all 9 lifecycle status badges (including exporting/export_failed), filters, labels, approves, and rejects", async () => {
    const allNine: EvalCandidate[] = [
      makeCandidate({ id: 1, status: "needs_review", version: 1 }),
      makeCandidate({ id: 2, status: "draft", version: 2 }),
      makeCandidate({ id: 3, status: "labelled", expected_status: "answered", golden_answer: "前10%", gold_evidence_keys: ["doc:1"], version: 3 }),
      makeCandidate({ id: 4, status: "approved", version: 4 }),
      makeCandidate({ id: 5, status: "exporting", export_batch: "20261201T100000Z-aaaa1111", version: 5 }),
      makeCandidate({ id: 6, status: "export_failed", export_batch: "20261201T100100Z-bbbb2222", export_error: "MANIFEST_SHA_MISMATCH", version: 6 }),
      makeCandidate({ id: 7, status: "exported", export_batch: "20261201T100200Z-cccc3333", version: 7 }),
      makeCandidate({ id: 8, status: "rejected", reject_reason: "重复问题", version: 8 }),
      makeCandidate({ id: 9, status: "retracted", version: 9 }),
    ];

    mockedApi.mockImplementation(async (path: string, options?: { method?: string; body?: unknown }) => {
      const body = (options?.body ?? {}) as Record<string, unknown>;
      if (path === "/admin/eval-candidates?page=1&page_size=20") {
        return { items: allNine, total: 9, page: 1, page_size: 20 };
      }
      if (path === "/admin/eval-candidates?page=1&page_size=20&status=export_failed") {
        return { items: [allNine[5]], total: 1, page: 1, page_size: 20 };
      }
      if (path === "/admin/eval-candidates/2" && options?.method === "PATCH") {
        return makeCandidate({
          ...allNine[1],
          status: "labelled",
          expected_status: "answered",
          golden_answer: String(body.golden_answer || ""),
          gold_evidence_keys: (body.gold_evidence_keys as string[]) || [],
          version: 3,
        });
      }
      if (path === "/admin/eval-candidates/3" && options?.method === "PATCH") {
        return makeCandidate({ ...allNine[2], status: "approved", version: 4 });
      }
      if (path === "/admin/eval-candidates/1" && options?.method === "PATCH") {
        return makeCandidate({ ...allNine[0], status: "rejected", reject_reason: String(body.reject_reason || ""), version: 2 });
      }
      throw new Error(`unexpected api call: ${options?.method || "GET"} ${path}`);
    });

    const wrapper = mount(EvalCandidatesPanel);
    await flushPromises();

    // 验证 9 态徽标均渲染且绝无直链 <a href="/api/...">
    expect(wrapper.find('[data-testid="status-badge-1"]').text()).toBe("待复核脱敏");
    expect(wrapper.find('[data-testid="status-badge-5"]').text()).toBe("导出中");
    expect(wrapper.find('[data-testid="status-badge-6"]').text()).toBe("导出隔离");
    expect(wrapper.find('[data-testid="export-failed-reason"]').text()).toContain("MANIFEST_SHA_MISMATCH");
    expect(wrapper.find('a[href*="/api/"]').exists()).toBe(false);

    // 标注编辑 #2 (draft -> labelled)
    await wrapper.find('[data-testid="eval-card-2"] [data-testid="open-edit-btn"]').trigger("click");
    await wrapper.find('[data-testid="edit-golden-answer"]').setValue("大一末绩点排名前 20%");
    await wrapper.find('[data-testid="edit-evidence-keys"]').setValue("doc:12:v1#sec2");
    await wrapper.find('[data-testid="eval-edit-form"]').trigger("submit");
    await flushPromises();
    expect(mockedApi).toHaveBeenCalledWith("/admin/eval-candidates/2", {
      method: "PATCH",
      body: expect.objectContaining({
        expected_version: 2,
        status: "labelled",
        expected_status: "answered",
        golden_answer: "大一末绩点排名前 20%",
        gold_evidence_keys: ["doc:12:v1#sec2"],
      }),
    });

    // 审核通过 #3 (labelled -> approved)
    await wrapper.find('[data-testid="eval-card-3"] [data-testid="approve-candidate-btn"]').trigger("click");
    await flushPromises();
    expect(mockedApi).toHaveBeenCalledWith("/admin/eval-candidates/3", {
      method: "PATCH",
      body: { expected_version: 3, status: "approved" },
    });

    // 拒绝 #1 (needs_review -> rejected)
    await wrapper.find('[data-testid="eval-card-1"] [data-testid="open-reject-btn"]').trigger("click");
    await wrapper.find('[data-testid="reject-reason-input"]').setValue("非校园问题");
    await wrapper.find('[data-testid="eval-reject-form"]').trigger("submit");
    await flushPromises();
    expect(mockedApi).toHaveBeenCalledWith("/admin/eval-candidates/1", {
      method: "PATCH",
      body: { expected_version: 1, status: "rejected", reject_reason: "非校园问题" },
    });

    // 按 export_failed 筛选
    await wrapper.find('[data-testid="eval-filter-export_failed"]').trigger("click");
    await flushPromises();
    expect(mockedApi).toHaveBeenCalledWith("/admin/eval-candidates?page=1&page_size=20&status=export_failed");
  });

  it("downloads via apiBlob with AbortController, displays 409/410/503 errors, and discards blob on auth.sessionGen change", async () => {
    const exportedItem = makeCandidate({
      id: 7,
      status: "exported",
      export_batch: "20261201T100200Z-cccc3333",
      version: 2,
    });

    mockedApi.mockResolvedValue({ items: [exportedItem], total: 1, page: 1, page_size: 20 });

    const createObjectURL = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:eval-jsonl");
    const revokeObjectURL = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    const wrapper = mount(EvalCandidatesPanel);
    await flushPromises();

    // 1) 正常 apiBlob 下载，传入 AbortSignal
    mockedApiBlob.mockResolvedValueOnce({
      blob: new Blob(['{"candidate_id":7}\n'], { type: "application/x-ndjson" }),
      etag: null,
      contentType: "application/x-ndjson",
    });
    await wrapper.find('[data-testid="download-batch-7"]').trigger("click");
    await flushPromises();

    expect(mockedApiBlob).toHaveBeenCalledWith(
      "/admin/eval-candidates/exports/20261201T100200Z-cccc3333/download",
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:eval-jsonl");

    // 2) 409 / 410 / 503 下载错误明确展示
    for (const [status, code, msg] of [
      [409, "EXPORT_INTEGRITY_FAILED", "导出文件完整性校验失败"],
      [410, "EXPORT_BATCH_QUARANTINED", "批次已隔离或撤回"],
      [503, "EXPORT_MANIFEST_CORRUPTED", "评测导出清单损坏"],
    ] as const) {
      mockedApiBlob.mockRejectedValueOnce(new ApiError(code, msg, status));
      await wrapper.find('[data-testid="download-batch-7"]').trigger("click");
      await flushPromises();
      const errText = wrapper.find('[data-testid="eval-download-error"]').text();
      expect(errText).toContain(`[${status}]`);
      expect(errText).toContain(msg);
    }

    // 3) 下载在途时 auth.sessionGen 变化 -> 丢弃旧会话 blob，不触发 createObjectURL/click
    let resolveBlob!: (v: { blob: Blob; etag: string | null; contentType: string }) => void;
    mockedApiBlob.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveBlob = resolve;
      }),
    );
    const auth = useAuth();
    const clickBefore = clickSpy.mock.calls.length;
    await wrapper.find('[data-testid="download-batch-7"]').trigger("click");
    auth.sessionGen += 1;
    await flushPromises();

    resolveBlob({
      blob: new Blob(['{"candidate_id":7}\n']),
      etag: null,
      contentType: "application/x-ndjson",
    });
    await flushPromises();

    expect(clickSpy).toHaveBeenCalledTimes(clickBefore);
    expect(wrapper.find('[data-testid="eval-download-error"]').text()).toContain("会话已切换");
  });
});
