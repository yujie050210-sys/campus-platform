import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { nextTick } from "vue";

vi.mock("../../api/client", () => {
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
  let keyCounter = 0;
  return {
    api: vi.fn(),
    apiBlob: vi.fn(),
    apiUrl: (path: string) => `/api/v1${path.startsWith("/") ? path : `/${path}`}`,
    isDesktopTransportActive: () => false,
    ApiError,
    newIdempotencyKey: () => `idem-test-${++keyCounter}`,
    __resetKeyCounter: () => {
      keyCounter = 0;
    },
  };
});

import { ElDialog } from "element-plus";
import * as clientModule from "../../api/client";
import type { AcademicImportCommitResponse, AcademicImportPreviewResponse } from "../../api/types";
import TimetablePage from "../../views/TimetablePage.vue";
import ImportDialog from "./ImportDialog.vue";

const mockedApi = vi.mocked(clientModule.api);
const ApiError = clientModule.ApiError;

function makePreview(overrides: Partial<AcademicImportPreviewResponse> = {}): AcademicImportPreviewResponse {
  const kind = overrides.kind ?? "schedule";
  const term = overrides.term ?? "2026-2027-1";
  const defaultRecords =
    kind === "grades"
      ? [
          {
            course_name: "离散数学",
            course_kind: "学科基础",
            credit: "3.00",
            score_raw: "92",
            score_numeric: "92.00",
            gpa: "4.20",
            attempt_key: "default",
            term,
          },
        ]
      : [
          {
            course_name: "数据结构",
            teacher: "王老师",
            location: "教B-102",
            weekday: 1,
            section_start: 1,
            section_end: 2,
            weeks: [1, 2, 3],
            term,
          },
        ];
  return {
    batch_id: 101,
    status: "previewed",
    preview_hash: "c".repeat(64),
    kind,
    term,
    scope: "partial",
    identity_status: "user_attested",
    adapter_version: "p1-v1",
    base_revision: 5,
    record_count: defaultRecords.length,
    records: defaultRecords,
    warnings: [],
    expires_at: new Date(Date.now() + 30 * 60 * 1000).toISOString(),
    ...overrides,
  };
}

const mountedWrappers: ReturnType<typeof mount>[] = [];

async function mountDialog(modelValue = true) {
  const wrapper = mount(ImportDialog, {
    attachTo: document.body,
    props: {
      modelValue,
      "onUpdate:modelValue": (val: boolean) => {
        void val;
      },
    },
    global: {
      stubs: {
        Teleport: true,
      },
    },
  });
  mountedWrappers.push(wrapper);
  await nextTick();
  await flushPromises();
  await nextTick();
  await flushPromises();
  return wrapper;
}

async function fillJsonAndPreview(
  wrapper: Awaited<ReturnType<typeof mountDialog>>,
  options: { kind?: "schedule" | "grades"; term?: string; scope?: "partial" | "full"; json?: string } = {},
) {
  const selects = wrapper.findAll("select");
  if (options.kind) await selects[0].setValue(options.kind);
  await wrapper.find('input[type="text"]').setValue(options.term ?? "2026-2027-1");
  if (options.scope) await selects[1].setValue(options.scope);

  const tabs = wrapper.findAll('[role="tab"]');
  await tabs[1].trigger("click");
  await wrapper.find("textarea").setValue(
    options.json ??
      JSON.stringify([
        {
          course_name: "数据结构",
          weekday: 1,
          section_start: 1,
          section_end: 2,
          weeks: [1, 2, 3],
          term: options.term ?? "2026-2027-1",
        },
      ]),
  );

  const previewBtn = wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("预览"));
  if (!previewBtn) throw new Error("preview button not found");
  await previewBtn.trigger("click");
  await flushPromises();
}

async function openConfirmAndSubmit(wrapper: Awaited<ReturnType<typeof mountDialog>>) {
  const submitBtn = wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("提交导入"));
  if (!submitBtn) throw new Error("submit button not found");
  await submitBtn.trigger("click");
  await nextTick();
  await flushPromises();
  const confirmBtn = wrapper.findAll(".confirm-actions button").find((b) => b.text().includes("确认提交"));
  if (!confirmBtn) throw new Error("confirm button not found");
  await confirmBtn.trigger("click");
  await flushPromises();
}

beforeEach(() => {
  mockedApi.mockReset();
  (clientModule as unknown as { __resetKeyCounter: () => void }).__resetKeyCounter();
});

afterEach(() => {
  while (mountedWrappers.length > 0) {
    mountedWrappers.pop()?.unmount();
  }
  vi.useRealTimers();
});

describe("TimetablePage import entry", () => {
  it("opens ImportDialog from TimetablePage header action without altering demo grid", async () => {
    const wrapper = mount(TimetablePage, {
      global: { stubs: { Teleport: true } },
    });
    const entryBtn = wrapper.findAll("button").find((b) => b.text().includes("导入课表 / 成绩"));
    expect(entryBtn?.exists()).toBe(true);
    await entryBtn!.trigger("click");
    await flushPromises();
    expect(wrapper.find(".import-dialog").exists()).toBe(true);
    expect(wrapper.findAll(".tt__day")).toHaveLength(7);
  });
});

describe("ImportDialog state machine & lifecycle", () => {
  it("rejects a dropped schedule PDF and allows a manual schedule with parity and quoted text", async () => {
    const wrapper = mount(ImportDialog, {
      props: { modelValue: true, defaultProfile: "flexible_v1", defaultTerm: "2026-2027-1" },
      global: { stubs: { Teleport: true } },
    });
    mountedWrappers.push(wrapper);
    await flushPromises();
    await wrapper.get(".dropzone").trigger("drop", { dataTransfer: { files: [new File(["test"], "a.pdf")] } });
    expect(wrapper.get('[role="alert"]').text()).toContain("暂不支持课表 PDF");
    expect(mockedApi).not.toHaveBeenCalled();
    await wrapper.findAll('[role="tab"]')[2].trigger("click");
    const fields = wrapper.findAll(".manual-grid input");
    await fields[0].setValue('测"试');
    await fields[1].setValue("1-2");
    await fields[2].setValue("1-16(单)");
    await fields[5].setValue("知津楼 D405");
    expect(wrapper.get(".manual-grid small").text()).toContain("知津楼");
    mockedApi.mockResolvedValueOnce(makePreview());
    await wrapper.get(".dialog-footer .btn-primary").trigger("click");
    await flushPromises();
    expect(mockedApi.mock.calls[0][1]?.body).toMatchObject({
      source_format: "tsv", source_profile: "flexible_v1", scope: "partial",
      raw_text: expect.stringContaining('"测""试"\t"1"\t"1-2"\t"1-16(单)"\t"知津楼 D405"'),
    });
    expect(wrapper.get(".import-preview").text()).toContain("未匹配");
  });

  it("uses the same business key and all original fields for a location correction", async () => {
    const meeting = { course_name: "保留原课", weekday: 2, teacher: "教师", campus: "红河",
      location: "旧地点", section_start: 5, section_end: 6, weeks: [1, 3], weeks_csv: "1,3" };
    const wrapper = mount(ImportDialog, {
      props: { modelValue: true, defaultProfile: "flexible_v1", defaultTerm: "2026-2027-1", correctMeeting: meeting },
      global: { stubs: { Teleport: true } },
    });
    mountedWrappers.push(wrapper);
    await flushPromises();
    expect(wrapper.find("select").exists()).toBe(false);
    await wrapper.get(".manual-grid input").setValue("恪勤楼");
    mockedApi.mockResolvedValueOnce(makePreview());
    await wrapper.get(".dialog-footer .btn-primary").trigger("click");
    await flushPromises();
    const { weeks_csv: _csv, ...record } = meeting;
    expect(mockedApi.mock.calls[0][1]?.body).toEqual({
      kind: "schedule", term: "2026-2027-1", scope: "partial", source_format: "json",
      source_profile: "flexible_v1", records: [{ ...record, term: "2026-2027-1", location: "恪勤楼" }],
    });
  });

  it("completes full happy path idle -> picking -> previewing -> previewed -> committing -> committed", async () => {
    let resolvePreview!: (value: AcademicImportPreviewResponse) => void;
    let resolveCommit!: (value: AcademicImportCommitResponse) => void;
    mockedApi
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolvePreview = resolve as (v: AcademicImportPreviewResponse) => void;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveCommit = resolve as (v: AcademicImportCommitResponse) => void;
          }),
      );

    const wrapper = await mountDialog(true);
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("idle");
    expect(document.activeElement).toBe(wrapper.find("select").element);

    await wrapper.find('input[type="text"]').setValue("2026-2027-1");
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("picking");

    await wrapper.findAll('[role="tab"]')[1].trigger("click");
    await wrapper.find("textarea").setValue('[{"course_name":"数据结构","weekday":1,"section_start":1,"section_end":2,"weeks":[1],"term":"2026-2027-1"}]');

    const previewBtn = wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("生成预览"))!;
    await previewBtn.trigger("click");
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("previewing");
    // preview 在途禁止重复触发
    await previewBtn.trigger("click");
    expect(mockedApi).toHaveBeenCalledTimes(1);

    resolvePreview(makePreview({ batch_id: 77, base_revision: 3, scope: "full" }));
    await flushPromises();
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("previewed");

    // 点击提交打开二次确认；取消二次确认绝不销毁预览批次
    await wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("提交导入"))!.trigger("click");
    await nextTick();
    await flushPromises();
    expect(wrapper.text()).toContain("整批替换 (full)");
    expect(wrapper.text()).toContain("不跨类型、不删除另一类课表或成绩数据");
    await wrapper.findAll(".confirm-actions button").find((b) => b.text() === "取消")!.trigger("click");
    await nextTick();
    await flushPromises();
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("previewed");

    // 确认提交进入 committing：锁定取消/关闭/Esc，禁重复提交
    await wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("提交导入"))!.trigger("click");
    await nextTick();
    await flushPromises();
    await wrapper.findAll(".confirm-actions button").find((b) => b.text().includes("确认提交"))!.trigger("click");
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("committing");

    const outerDialog = wrapper.findComponent(ElDialog);
    expect(outerDialog.props("closeOnPressEscape")).toBe(false);
    expect(outerDialog.props("closeOnClickModal")).toBe(false);
    expect(outerDialog.props("showClose")).toBe(false);

    // 尝试触发关闭与重复提交：均被拦截
    outerDialog.vm.$emit("update:modelValue", false);
    await nextTick();
    expect(wrapper.emitted("update:modelValue")).toBeUndefined();
    expect(mockedApi).toHaveBeenCalledTimes(2);

    const commitCall = mockedApi.mock.calls[1];
    expect(commitCall[0]).toBe("/academics/imports/77/commit");
    expect(commitCall[1]?.body).toEqual({
      expected_revision: 3,
      preview_hash: "c".repeat(64),
      idempotency_key: "idem-test-1",
      explicit_confirmation: true,
      scope: "full",
    });

    resolveCommit({ committed: true, record_count: 1, revision: 4 });
    await flushPromises();
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("committed");
    expect(wrapper.text()).toContain("4");
  });

  it("blocks invalid file/text locally and supports keyboard dropzone trigger", async () => {
    const wrapper = await mountDialog(true);
    const dropzone = wrapper.find(".dropzone");
    const fileInput = wrapper.find('input[type="file"]').element as HTMLInputElement;
    const clickSpy = vi.spyOn(fileInput, "click");
    await dropzone.trigger("keydown.enter");
    expect(clickSpy).toHaveBeenCalledTimes(1);

    // 触发超过 10 MiB 预检，不发任何 API 请求
    const oversized = new File(["x"], "big.xlsx");
    Object.defineProperty(oversized, "size", { value: 10 * 1024 * 1024 + 1 });
    Object.defineProperty(fileInput, "files", { value: [oversized], configurable: true });
    await wrapper.find('input[type="file"]').trigger("change");
    expect(wrapper.find('[role="alert"]').text()).toContain("10 MiB");
    expect(mockedApi).not.toHaveBeenCalled();
  });

  it("distinguishes preview network failure vs user cancel vs commit unknown result (3-way split)", async () => {
    // 1) preview 网络失败：只允许重试 preview，绝不出现重试提交
    mockedApi.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const w1 = await mountDialog(true);
    await fillJsonAndPreview(w1);
    expect(w1.find(".import-dialog").attributes("data-phase")).toBe("failed");
    expect(w1.text()).toContain("重新预览");
    expect(w1.text()).not.toContain("同键确认提交");
    expect(w1.text()).not.toContain("重试提交");

    // 2) 用户主动取消 preview：abort 等待，回 picking，不显示网络故障也不提供 commit 重试
    let abortedSignal: AbortSignal | undefined;
    mockedApi.mockImplementationOnce((_path, opts) => {
      abortedSignal = opts?.signal;
      return new Promise((_resolve, reject) => {
        opts?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
      });
    });
    const w2 = await mountDialog(true);
    await fillJsonAndPreview(w2);
    expect(w2.find(".import-dialog").attributes("data-phase")).toBe("previewing");
    const cancelWaitBtn = w2.findAll(".dialog-footer button").find((b) => b.text().includes("取消等待"))!;
    await cancelWaitBtn.trigger("click");
    await flushPromises();
    expect(abortedSignal?.aborted).toBe(true);
    expect(w2.find(".import-dialog").attributes("data-phase")).toBe("picking");
    expect(w2.text()).toContain("已取消等待");
    expect(w2.text()).not.toContain("网络异常");
    expect(w2.text()).not.toContain("同键确认提交");

    // 3) commit 未知网络结果：保存原 batch + 完整 body + 同 idempotency_key 手动确认，不宣称回滚
    mockedApi
      .mockResolvedValueOnce(makePreview({ batch_id: 202, base_revision: 9 }))
      .mockRejectedValueOnce(new TypeError("Connection reset"))
      .mockResolvedValueOnce({ committed: true, record_count: 1, revision: 10 });

    const w3 = await mountDialog(true);
    await fillJsonAndPreview(w3);
    await openConfirmAndSubmit(w3);
    expect(w3.find(".import-dialog").attributes("data-phase")).toBe("failed");
    expect(w3.text()).toContain("不代表服务端已回滚");

    const retrySameKeyBtn = w3.findAll(".dialog-footer button").find((b) => b.text().includes("同键确认提交"))!;
    expect(retrySameKeyBtn.exists()).toBe(true);
    await retrySameKeyBtn.trigger("click");
    await flushPromises();

    expect(w3.find(".import-dialog").attributes("data-phase")).toBe("committed");
    expect(mockedApi.mock.calls[1][1]?.body).toEqual(mockedApi.mock.calls[2][1]?.body);
  });

  it("isolates late preview response across dialog close and reopen", async () => {
    let resolveFirst!: (val: AcademicImportPreviewResponse) => void;
    mockedApi.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveFirst = resolve as (val: AcademicImportPreviewResponse) => void;
        }),
    );

    const wrapper = await mountDialog(true);
    await fillJsonAndPreview(wrapper);
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("previewing");

    // 关闭后重开
    await wrapper.setProps({ modelValue: false });
    await flushPromises();
    await wrapper.setProps({ modelValue: true });
    await flushPromises();

    // 旧 preview 迟到返回：绝不能污染新开的对话框
    resolveFirst(makePreview({ batch_id: 999, term: "STALE-TERM" }));
    await flushPromises();
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("idle");
    expect(wrapper.text()).not.toContain("STALE-TERM");
  });

  it("blocks first commit when locally expired, but allows same-key replay confirmation after unknown result", async () => {
    vi.useFakeTimers();
    const baseTime = new Date("2026-11-18T06:00:00Z");
    vi.setSystemTime(baseTime);

    const expiredSoon = new Date(baseTime.getTime() + 60_000).toISOString();
    mockedApi.mockResolvedValueOnce(makePreview({ batch_id: 301, expires_at: expiredSoon }));

    const w1 = await mountDialog(true);
    await fillJsonAndPreview(w1);
    vi.setSystemTime(baseTime.getTime() + 61_000);
    vi.advanceTimersByTime(16_000);
    await flushPromises();

    const submitBtn = w1.findAll(".dialog-footer button").find((b) => b.text().includes("提交导入"))!;
    expect((submitBtn.element as HTMLButtonElement).disabled).toBe(true);
    expect(mockedApi).toHaveBeenCalledTimes(1);

    // 场景 B：首次提交已发出且遇到未知结果，随后本地到期，仍允许同键确认回放
    vi.setSystemTime(baseTime);
    mockedApi.mockReset();
    mockedApi
      .mockResolvedValueOnce(makePreview({ batch_id: 302, base_revision: 2, expires_at: expiredSoon }))
      .mockRejectedValueOnce(new TypeError("Socket closed"))
      .mockResolvedValueOnce({ committed: true, record_count: 1, revision: 3 });

    const w2 = await mountDialog(true);
    await fillJsonAndPreview(w2);
    await openConfirmAndSubmit(w2);
    expect(w2.find(".import-dialog").attributes("data-phase")).toBe("failed");

    // 超过本地 expires_at
    vi.setSystemTime(baseTime.getTime() + 120_000);
    vi.advanceTimersByTime(16_000);
    await flushPromises();

    const replayBtn = w2.findAll(".dialog-footer button").find((b) => b.text().includes("同键确认提交"))!;
    await replayBtn.trigger("click");
    await flushPromises();
    expect(w2.find(".import-dialog").attributes("data-phase")).toBe("committed");
    expect(mockedApi).toHaveBeenCalledTimes(3);
    expect(mockedApi.mock.calls[2][0]).toBe("/academics/imports/302/commit");
    expect(mockedApi.mock.calls[2][1]?.body).toEqual(mockedApi.mock.calls[1][1]?.body);
  });

  it("handles preview 401/403/400/413/415/422/408/429/500 and unknown code accurately", async () => {
    // 415 -> 回到 picking
    mockedApi.mockRejectedValueOnce(
      new ApiError("XLSX_FEATURE_UNSUPPORTED", "含图表部件，请另存为纯数据工作表", 415, "req_415"),
    );
    const w415 = await mountDialog(true);
    await fillJsonAndPreview(w415);
    expect(w415.find(".import-dialog").attributes("data-phase")).toBe("picking");
    expect(w415.find('[role="alert"]').text()).toContain("XLSX_FEATURE_UNSUPPORTED");

    // 403 -> 保留表单且禁止原样重发
    mockedApi.mockRejectedValueOnce(new ApiError("CSRF_INVALID", "CSRF 校验失败", 403, "req_403"));
    const w403 = await mountDialog(true);
    await fillJsonAndPreview(w403, { term: "2026-2027-2" });
    expect(w403.find(".import-dialog").attributes("data-phase")).toBe("failed");
    expect((w403.find('input[type="text"]').element as HTMLInputElement).value).toBe("2026-2027-2");
    expect(w403.text()).toContain("CSRF_INVALID");
    expect(w403.findAll(".dialog-footer button").map((b) => b.text())).toEqual(["关闭"]);

    // 422 -> 展示真实 detail（sheet/row/line/index/field），不假定 row_ref
    mockedApi.mockRejectedValueOnce(
      new ApiError("TOO_MANY_COLUMNS", "列数超过 64", 422, "req_422", { sheet: "Sheet1", row: 12 }),
    );
    const w422 = await mountDialog(true);
    await fillJsonAndPreview(w422);
    expect(w422.text()).toContain("TOO_MANY_COLUMNS");
    expect(w422.text()).toContain("Sheet1");
    expect(w422.text()).toContain("12");

    // 401 / 400 / 413 / 408 / 429 / 500 / 未知码
    const previewCases: [number, string, string, string][] = [
      [401, "UNAUTHORIZED", "登录已过期", "req_401"],
      [400, "XML_DTD_FORBIDDEN", "XML 不允许 DTD", "req_400"],
      [413, "PDF_TOO_MANY_PAGES", "PDF 页数超出预算", "req_413"],
      [408, "PDF_PARSE_TIMEOUT", "PDF 解析超时", "req_408"],
      [429, "TOO_MANY_PARSES", "排队已满", "req_429"],
      [500, "PDF_PARSE_FAILED", "worker 异常", "req_500"],
      [418, "CUSTOM_UNKNOWN_CODE", "神秘未知拒因", "req_unk"],
    ];

    for (const [status, code, msg, reqId] of previewCases) {
      mockedApi.mockRejectedValueOnce(new ApiError(code, msg, status, reqId));
      const w = await mountDialog(true);
      await fillJsonAndPreview(w);
      expect(w.find('[role="alert"]').text()).toContain(code);
      expect(w.find('[role="alert"]').text()).toContain(status === 401 ? "当前工作区会话已过期" : msg);
      expect(w.find('[role="alert"]').text()).toContain(reqId);
      expect(w.text()).not.toContain("同键确认提交");
    }
  });

  it("handles 404, commit 500, and ALL §4.6 409 branches including MUTATION_KEY_INVALID without terminal backoff", async () => {
    vi.useFakeTimers();

    // 1) 同键继续确认的 409/500：MUTATION_IN_PROGRESS、IMPORT_RETRY_LATER、commit 500
    for (const [status, code] of [
      [409, "MUTATION_IN_PROGRESS"],
      [409, "IMPORT_RETRY_LATER"],
      [500, "INTERNAL_ERROR"],
    ] as const) {
      mockedApi.mockReset();
      mockedApi
        .mockResolvedValueOnce(makePreview({ batch_id: 500, base_revision: 1 }))
        .mockRejectedValueOnce(new ApiError(code, `错误:${code}`, status, `req_${code}`))
        .mockResolvedValueOnce({ committed: true, record_count: 1, revision: 2 });

      const w = await mountDialog(true);
      await fillJsonAndPreview(w);
      await openConfirmAndSubmit(w);
      expect(w.find(".import-dialog").attributes("data-phase")).toBe("failed");
      const sameKeyBtn = w.findAll(".dialog-footer button").find((b) => b.text().includes("同键确认提交"))!;
      expect(sameKeyBtn.exists()).toBe(true);
      await sameKeyBtn.trigger("click");
      await flushPromises();
      expect(w.find(".import-dialog").attributes("data-phase")).toBe("committed");
      expect(mockedApi.mock.calls[1][1]?.body).toEqual(mockedApi.mock.calls[2][1]?.body);
    }

    // 2) 停止旧键 & 需重新预览的终态（无同键按钮、无自动退避）：REVISION_CONFLICT / MUTATION_KEY_CONFLICT / MUTATION_KEY_INVALID / PREVIEW_HASH_MISMATCH / SCOPE_MISMATCH / 未知码
    for (const code of [
      "REVISION_CONFLICT",
      "MUTATION_KEY_CONFLICT",
      "MUTATION_KEY_INVALID",
      "PREVIEW_HASH_MISMATCH",
      "SCOPE_MISMATCH",
      "UNKNOWN_409_CODE",
    ]) {
      mockedApi.mockReset();
      mockedApi
        .mockResolvedValueOnce(makePreview({ batch_id: 600, base_revision: 1 }))
        .mockRejectedValueOnce(new ApiError(code, `拒因:${code}`, 409, `req_${code}`))
        .mockResolvedValueOnce(makePreview({ batch_id: 601, base_revision: 2 }))
        .mockResolvedValueOnce({ committed: true, record_count: 1, revision: 3 });

      const w = await mountDialog(true);
      await fillJsonAndPreview(w);
      await openConfirmAndSubmit(w);
      expect(w.find(".import-dialog").attributes("data-phase")).toBe("failed");
      expect(w.text()).toContain(code);
      expect(w.text()).not.toContain("同键确认提交");

      // 终态错误绝不启动退避定时器
      vi.advanceTimersByTime(30_000);
      await flushPromises();
      expect(mockedApi).toHaveBeenCalledTimes(2);

      // 点击重新导入 -> 重新预览（省略 replaces_batch_id）-> 新 preview 成功后使用新 key 提交
      await w.findAll(".dialog-footer button").find((b) => b.text().includes("重新导入"))!.trigger("click");
      await fillJsonAndPreview(w);
      const rePreviewBody = mockedApi.mock.calls[2][1]?.body as Record<string, unknown>;
      expect("replaces_batch_id" in rePreviewBody).toBe(false);
      await openConfirmAndSubmit(w);

      const oldKey = (mockedApi.mock.calls[1][1]?.body as { idempotency_key: string }).idempotency_key;
      const newKey = (mockedApi.mock.calls[3][1]?.body as { idempotency_key: string }).idempotency_key;
      expect(newKey).not.toBe(oldKey);
      expect(w.find(".import-dialog").attributes("data-phase")).toBe("committed");
    }

    // 3) 回 idle 的终态：404 BATCH_NOT_FOUND、409 BATCH_EXPIRED / BATCH_SUPERSEDED / BATCH_NOT_EDITABLE
    for (const [status, code] of [
      [404, "BATCH_NOT_FOUND"],
      [409, "BATCH_EXPIRED"],
      [409, "BATCH_SUPERSEDED"],
      [409, "BATCH_NOT_EDITABLE"],
    ] as const) {
      mockedApi.mockReset();
      mockedApi
        .mockResolvedValueOnce(makePreview({ batch_id: 700, base_revision: 1 }))
        .mockRejectedValueOnce(new ApiError(code, `批次失效:${code}`, status, `req_${code}`));

      const w = await mountDialog(true);
      await fillJsonAndPreview(w);
      await openConfirmAndSubmit(w);
      expect(w.find(".import-dialog").attributes("data-phase")).toBe("idle");
      expect(w.text()).toContain(code);
      expect(w.text()).not.toContain("同键确认提交");
    }

    // 4) BATCH_ALREADY_COMMITTED：提示已完成但不捏造 revision，无重试
    mockedApi.mockReset();
    mockedApi
      .mockResolvedValueOnce(makePreview({ batch_id: 800, base_revision: 1 }))
      .mockRejectedValueOnce(new ApiError("BATCH_ALREADY_COMMITTED", "该批次已提交", 409, "req_done"));

    const wDone = await mountDialog(true);
    await fillJsonAndPreview(wDone);
    await openConfirmAndSubmit(wDone);
    expect(wDone.find(".import-dialog").attributes("data-phase")).toBe("failed");
    expect(wDone.text()).toContain("BATCH_ALREADY_COMMITTED");
    expect(wDone.text()).toContain("未附带 revision");
    expect(wDone.text()).not.toContain("同键确认提交");
    expect(wDone.text()).not.toContain("数据版本 (revision)");
  });

  it("uploads multipart file and untrimmed CSV/TSV via UI while keeping preview source snapshot immutable", async () => {
    mockedApi.mockResolvedValueOnce(makePreview({ batch_id: 901, kind: "grades" }));
    const wFile = await mountDialog(true);
    await wFile.findAll("select")[0].setValue("grades");
    await wFile.find('input[type="text"]').setValue("2026-2027-1");

    const file = new File(['[{"course_name":"离散数学","score_raw":"92","term":"2026-2027-1"}]'], "grades.json");
    const fileInput = wFile.find('input[type="file"]').element as HTMLInputElement;
    Object.defineProperty(fileInput, "files", { value: [file], configurable: true });
    await wFile.find('input[type="file"]').trigger("change");

    await wFile.findAll(".dialog-footer button").find((b) => b.text().includes("生成预览"))!.trigger("click");
    await flushPromises();

    expect(wFile.find(".import-dialog").attributes("data-phase")).toBe("previewed");
    expect(wFile.text()).toContain("p1_template / json");
    expect(wFile.findAll("thead th").map((th) => th.text())).toEqual([
      "行号",
      "课程名称",
      "课程性质",
      "原始成绩",
      "数值成绩",
      "学分",
      "绩点",
    ]);
    expect(wFile.text()).toContain("离散数学");
    expect(wFile.text()).toContain("学科基础");
    expect(wFile.text()).toContain("92.00");
    expect(wFile.text()).toContain("4.20");
    const formCall = mockedApi.mock.calls[0][1]?.form as FormData;
    expect(formCall).toBeInstanceOf(FormData);
    expect(JSON.parse(String(formCall.get("meta")))).toEqual({
      kind: "grades",
      term: "2026-2027-1",
      source_profile: "p1_template",
      source_format: "json",
      scope: "partial",
    });

    // CSV/TSV 粘贴保留首尾空白
    mockedApi.mockReset();
    mockedApi.mockResolvedValueOnce(makePreview({ batch_id: 902, kind: "schedule" }));
    const wCsv = await mountDialog(true);
    await wCsv.find('input[type="text"]').setValue("2026-2027-1");
    await wCsv.findAll('[role="tab"]')[1].trigger("click");
    await wCsv.findAll("select")[2].setValue("csv");
    const untrimmedCsv = "  课程名称,星期,节次,周次  \n  数据结构,1,1-2,1-16  ";
    await wCsv.find("textarea").setValue(untrimmedCsv);
    await wCsv.findAll(".dialog-footer button").find((b) => b.text().includes("生成预览"))!.trigger("click");
    await flushPromises();

    const csvBody = mockedApi.mock.calls[0][1]?.body as Record<string, unknown>;
    expect(csvBody.source_format).toBe("csv");
    expect(csvBody.raw_text).toBe(untrimmedCsv);
    expect("records" in csvBody).toBe(false);
    expect(wCsv.text()).toContain("p1_template / csv");
  });

  it("aborts in-flight preview and clears countdown timers on unmount", async () => {
    let signal: AbortSignal | undefined;
    let resolvePending!: (val: AcademicImportPreviewResponse) => void;
    mockedApi.mockImplementationOnce((_path, opts) => {
      signal = opts?.signal;
      return new Promise((resolve) => {
        resolvePending = resolve as (val: AcademicImportPreviewResponse) => void;
      });
    });

    const clearIntervalSpy = vi.spyOn(window, "clearInterval");
    const w1 = await mountDialog(true);
    await fillJsonAndPreview(w1);
    expect(signal?.aborted).toBe(false);

    w1.unmount();
    expect(signal?.aborted).toBe(true);
    resolvePending(makePreview({ batch_id: 998 }));
    await flushPromises();

    mockedApi.mockReset();
    mockedApi.mockResolvedValueOnce(makePreview({ batch_id: 999 }));
    const w2 = await mountDialog(true);
    await fillJsonAndPreview(w2);
    w2.unmount();
    expect(clearIntervalSpy).toHaveBeenCalled();
    clearIntervalSpy.mockRestore();
  });

  it("R1: preserves batch_id, full body, and idempotency_key on commit unknown-code 503 without auto-retry", async () => {
    vi.useFakeTimers();
    mockedApi
      .mockResolvedValueOnce(makePreview({ batch_id: 888, base_revision: 11, scope: "full" }))
      .mockRejectedValueOnce(new ApiError("SERVICE_UNAVAILABLE", "上游网关暂时不可用", 503, "req_503_unk"))
      .mockResolvedValueOnce({ committed: true, record_count: 1, revision: 12 });

    const wrapper = await mountDialog(true);
    await fillJsonAndPreview(wrapper, { scope: "full" });
    await openConfirmAndSubmit(wrapper);

    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("failed");
    const alertText = wrapper.find('[role="alert"]').text();
    expect(alertText).toContain("SERVICE_UNAVAILABLE");
    expect(alertText).toContain("上游网关暂时不可用");
    expect(alertText).toContain("req_503_unk");

    // 未知 code 的 5xx 绝不自动退避
    vi.advanceTimersByTime(30_000);
    await flushPromises();
    expect(mockedApi).toHaveBeenCalledTimes(2);

    // 手动同键确认入口仍保留，并原样重发同一 batch_id + body + idempotency_key
    const sameKeyBtn = wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("同键确认提交"));
    expect(sameKeyBtn?.exists()).toBe(true);
    await sameKeyBtn!.trigger("click");
    await flushPromises();

    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("committed");
    expect(mockedApi).toHaveBeenCalledTimes(3);
    expect(mockedApi.mock.calls[2][0]).toBe("/academics/imports/888/commit");
    expect(mockedApi.mock.calls[2][1]?.body).toEqual(mockedApi.mock.calls[1][1]?.body);
  });

  it("R2: rejects multi-file drop, clears prior selection, and sends zero requests", async () => {
    const wrapper = await mountDialog(true);
    const f1 = new File(["a,b\n1,2"], "first.csv", { type: "text/csv" });
    const f2 = new File(["c,d\n3,4"], "second.csv", { type: "text/csv" });

    // 先选入单文件，再一次拖入两个文件：必须清空已有选中并报错
    const fileInput = wrapper.find('input[type="file"]').element as HTMLInputElement;
    Object.defineProperty(fileInput, "files", { value: [f1], configurable: true });
    await wrapper.find('input[type="file"]').trigger("change");
    expect(wrapper.text()).toContain("first.csv");

    await wrapper.find(".dropzone").trigger("drop", {
      dataTransfer: { files: [f1, f2] },
    });
    expect(wrapper.find('[role="alert"]').text()).toContain("一次只能导入一个文件");
    expect(wrapper.text()).not.toContain("first.csv");
    expect(wrapper.text()).not.toContain("second.csv");
    expect(mockedApi).not.toHaveBeenCalled();
  });

  it("R3: blocks as-is preview retry on 403 while keeping form, and allows new preview after state change", async () => {
    mockedApi
      .mockRejectedValueOnce(new ApiError("CSRF_INVALID", "CSRF 校验失败", 403, "req_403_block"))
      .mockResolvedValueOnce(makePreview({ batch_id: 950, term: "2026-2027-3" }));

    const wrapper = await mountDialog(true);
    await fillJsonAndPreview(wrapper, { term: "2026-2027-2" });

    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("failed");
    expect((wrapper.find('input[type="text"]').element as HTMLInputElement).value).toBe("2026-2027-2");
    expect(wrapper.find('[role="alert"]').text()).toContain("已阻止原样重复请求");
    // 不得提供「重新预览」或「生成预览」按钮
    expect(wrapper.findAll(".dialog-footer button").map((b) => b.text())).toEqual(["关闭"]);
    expect(mockedApi).toHaveBeenCalledTimes(1);

    // 调整表单状态后可正常发起新预览
    await wrapper.find('input[type="text"]').setValue("2026-2027-3");
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("picking");
    const newPreviewBtn = wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("生成预览"));
    expect(newPreviewBtn?.exists()).toBe(true);
    await newPreviewBtn!.trigger("click");
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledTimes(2);
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("previewed");
  });

  it("R3b: clicking active text tab after 403 keeps failed block and sends no request, while editing text recovers", async () => {
    mockedApi
      .mockRejectedValueOnce(new ApiError("CSRF_INVALID", "CSRF 校验失败", 403, "req_403_tab_text"))
      .mockResolvedValueOnce(makePreview({ batch_id: 951, term: "2026-2027-2" }));

    const wrapper = await mountDialog(true);
    await fillJsonAndPreview(wrapper, { term: "2026-2027-2" });

    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("failed");
    expect(wrapper.find('[role="alert"]').text()).toContain("CSRF_INVALID");
    expect(wrapper.findAll(".dialog-footer button").map((b) => b.text())).toEqual(["关闭"]);
    expect(mockedApi).toHaveBeenCalledTimes(1);

    // 点击当前 active 的「粘贴文本」标签：按钮已禁用且状态不清空、不发请求
    const textTab = wrapper.findAll('[role="tab"]')[1];
    expect(textTab.attributes("disabled")).toBeDefined();
    expect(textTab.attributes("aria-disabled")).toBe("true");
    await textTab.trigger("click");
    await flushPromises();

    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("failed");
    expect(wrapper.find('[role="alert"]').text()).toContain("已阻止原样重复请求");
    expect(wrapper.findAll(".dialog-footer button").map((b) => b.text())).toEqual(["关闭"]);
    expect(mockedApi).toHaveBeenCalledTimes(1);

    // 修改正文后恢复可预览
    await wrapper.find("textarea").setValue(
      JSON.stringify([
        {
          course_name: "算法导论",
          weekday: 2,
          section_start: 3,
          section_end: 4,
          weeks: [1, 2],
          term: "2026-2027-2",
        },
      ]),
    );
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("picking");
    const newPreviewBtn = wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("生成预览"));
    expect(newPreviewBtn?.exists()).toBe(true);
    await newPreviewBtn!.trigger("click");
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledTimes(2);
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("previewed");
  });

  it("R3c: clicking active file tab after file-mode 403 keeps block, while switching mode recovers", async () => {
    mockedApi
      .mockRejectedValueOnce(new ApiError("FORBIDDEN", "当前账号无权导入课表", 403, "req_403_tab_file"))
      .mockResolvedValueOnce(makePreview({ batch_id: 952, term: "2026-2027-2" }));

    const wrapper = await mountDialog(true);
    await wrapper.find('input[type="text"]').setValue("2026-2027-2");
    const fileInput = wrapper.find('input[type="file"]').element as HTMLInputElement;
    const csvFile = new File(["course_name,weekday\n操作系统,1"], "schedule.csv", { type: "text/csv" });
    Object.defineProperty(fileInput, "files", { value: [csvFile], configurable: true });
    await wrapper.find('input[type="file"]').trigger("change");

    await wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("生成预览"))!.trigger("click");
    await flushPromises();

    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("failed");
    expect(wrapper.find('[role="alert"]').text()).toContain("FORBIDDEN");
    expect(wrapper.findAll(".dialog-footer button").map((b) => b.text())).toEqual(["关闭"]);
    expect(mockedApi).toHaveBeenCalledTimes(1);

    // 点击当前 active 的「上传文件」标签：保持阻断、零请求
    const tabs = wrapper.findAll('[role="tab"]');
    expect(tabs[0].attributes("disabled")).toBeDefined();
    expect(tabs[0].attributes("aria-disabled")).toBe("true");
    await tabs[0].trigger("click");
    await flushPromises();

    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("failed");
    expect(wrapper.find('[role="alert"]').text()).toContain("已阻止原样重复请求");
    expect(wrapper.findAll(".dialog-footer button").map((b) => b.text())).toEqual(["关闭"]);
    expect(mockedApi).toHaveBeenCalledTimes(1);

    // 真正切换到「粘贴文本」标签后恢复
    expect(tabs[1].attributes("disabled")).toBeUndefined();
    await tabs[1].trigger("click");
    await flushPromises();

    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("picking");
    expect(wrapper.find('[role="alert"]').exists()).toBe(false);
    await wrapper.find("textarea").setValue(
      JSON.stringify([
        {
          course_name: "编译原理",
          weekday: 3,
          section_start: 1,
          section_end: 2,
          weeks: [1, 2],
          term: "2026-2027-2",
        },
      ]),
    );
    const recoverBtn = wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("生成预览"));
    expect(recoverBtn?.exists()).toBe(true);
    await recoverBtn!.trigger("click");
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledTimes(2);
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("previewed");
  });

  it("R3d: closing and reopening dialog after 403 resets state and allows new preview", async () => {
    mockedApi
      .mockRejectedValueOnce(new ApiError("CSRF_INVALID", "CSRF 校验失败", 403, "req_403_reopen"))
      .mockResolvedValueOnce(makePreview({ batch_id: 953, term: "2026-2027-1" }));

    let openState = true;
    const wrapper = mount(ImportDialog, {
      attachTo: document.body,
      props: {
        modelValue: openState,
        "onUpdate:modelValue": (val: boolean) => {
          openState = val;
        },
      },
      global: {
        stubs: {
          Teleport: true,
        },
      },
    });
    mountedWrappers.push(wrapper);
    await nextTick();
    await flushPromises();
    await nextTick();
    await flushPromises();

    await fillJsonAndPreview(wrapper, { term: "2026-2027-1" });
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("failed");
    expect(wrapper.findAll(".dialog-footer button").map((b) => b.text())).toEqual(["关闭"]);
    expect(mockedApi).toHaveBeenCalledTimes(1);

    // 点击关闭并重新打开弹窗：重置拒绝态，允许正常发起新预览
    await wrapper.find(".dialog-footer button").trigger("click");
    await nextTick();
    await flushPromises();
    expect(openState).toBe(false);
    expect(wrapper.emitted("update:modelValue")).toEqual([[false]]);

    await wrapper.setProps({ modelValue: false });
    await nextTick();
    await flushPromises();
    expect(wrapper.find(".import-dialog").exists()).toBe(false);

    await wrapper.setProps({ modelValue: true });
    await nextTick();
    await flushPromises();
    await nextTick();
    await flushPromises();

    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("idle");
    expect(wrapper.find('[role="alert"]').exists()).toBe(false);

    await fillJsonAndPreview(wrapper, { term: "2026-2027-1" });
    expect(mockedApi).toHaveBeenCalledTimes(2);
    expect(wrapper.find(".import-dialog").attributes("data-phase")).toBe("previewed");
  });

  it("v4 R2: blocks 1e400 / -1e400 pasted JSON locally with zero API calls while letting file upload reach backend 422", async () => {
    const wrapper = await mountDialog(true);
    await wrapper.findAll("select")[0].setValue("grades");
    await wrapper.find('input[type="text"]').setValue("2026-2027-1");
    await wrapper.findAll('[role="tab"]')[1].trigger("click");

    // 正溢出 1e400 触发本地诊断、零请求
    await wrapper
      .find("textarea")
      .setValue('[{"course_name":"OVERFLOW","credit":1e400,"gpa":1e400,"score_raw":"90","term":"2026-2027-1"}]');
    await wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("生成预览"))!.trigger("click");
    await flushPromises();

    expect(mockedApi).not.toHaveBeenCalled();
    expect(wrapper.find('[role="alert"]').text()).toContain("非有限数值");

    // 负溢出与嵌套非有限数同样本地阻断
    await wrapper
      .find("textarea")
      .setValue('{"records":[{"course_name":"OVERFLOW","nested":{"arr":[-1e400]}}]}');
    await wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("生成预览"))!.trigger("click");
    await flushPromises();
    expect(mockedApi).not.toHaveBeenCalled();
    expect(wrapper.find('[role="alert"]').text()).toContain("非有限数值");

    // 同一份字节走文件上传路径仍发送到后端，由后端返回 422 INVALID_NUMBER
    mockedApi.mockRejectedValueOnce(new ApiError("INVALID_NUMBER", "包含非法数值", 422, "req_file_422"));
    await wrapper.findAll('[role="tab"]')[0].trigger("click");
    const fileInput = wrapper.find('input[type="file"]').element as HTMLInputElement;
    const overflowFile = new File(
      ['[{"course_name":"OVERFLOW","credit":1e400,"gpa":1e400,"score_raw":"90","term":"2026-2027-1"}]'],
      "overflow.json",
      { type: "application/json" },
    );
    Object.defineProperty(fileInput, "files", { value: [overflowFile], configurable: true });
    await wrapper.find('input[type="file"]').trigger("change");
    await wrapper.findAll(".dialog-footer button").find((b) => b.text().includes("生成预览"))!.trigger("click");
    await flushPromises();

    expect(mockedApi).toHaveBeenCalledTimes(1);
    expect(wrapper.find('[role="alert"]').text()).toContain("INVALID_NUMBER");
  });

  it("v4 S1 & S2: displays honest copy for 401 session loss and preview no-response/5xx without claiming batch non-existence", async () => {
    // S1: 401 不得承诺跨登录保留输入
    mockedApi.mockRejectedValueOnce(new ApiError("UNAUTHORIZED", "登录已过期", 401, "req_s1_401"));
    const w401 = await mountDialog(true);
    await fillJsonAndPreview(w401);
    const text401 = w401.find('[role="alert"]').text();
    expect(text401).toContain("从启动器重新连接本机工作区");
    expect(text401).not.toContain("登录");
    expect(text401).toContain("需重新填写");
    expect(text401).not.toContain("已保留当前输入");

    // S2a: preview 网络中断不得声称「未生成」
    mockedApi.mockRejectedValueOnce(new TypeError("Connection lost"));
    const wNet = await mountDialog(true);
    await fillJsonAndPreview(wNet);
    const textNet = wNet.find('[role="alert"]').text();
    expect(textNet).toContain("未收到服务端预览结果，可直接重新发起预览");
    expect(textNet).not.toContain("未生成");

    // S2b: preview 500 不得声称「未生成」
    mockedApi.mockRejectedValueOnce(new ApiError("INTERNAL_ERROR", "内部错误", 500, "req_s2_500"));
    const w500 = await mountDialog(true);
    await fillJsonAndPreview(w500);
    const text500 = w500.find('[role="alert"]').text();
    expect(text500).toContain("未收到服务端预览结果");
    expect(text500).not.toContain("未生成");
  });
});
