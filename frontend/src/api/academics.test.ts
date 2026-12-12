import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./client", () => {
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
    newIdempotencyKey: () => `key-seq-${++seq}`,
  };
});

import { api } from "./client";
import {
  ACADEMIC_MAX_FILE_BYTES,
  buildAcademicCommitPayload,
  commitAcademicImport,
  nextAcademicIdempotencyKey,
  parseJsonPasteRecords,
  previewAcademicImport,
  validateAcademicFile,
  validateAcademicText,
} from "./academics";
import type { AcademicImportFormat, AcademicImportPreviewResponse } from "./types";

const mockedApi = vi.mocked(api);

function makePreviewResponse(
  overrides: Partial<AcademicImportPreviewResponse> = {},
): AcademicImportPreviewResponse {
  return {
    batch_id: 42,
    status: "previewed",
    preview_hash: "a".repeat(64),
    kind: "schedule",
    term: "2026-2027-1",
    scope: "partial",
    identity_status: "user_attested",
    adapter_version: "p1-v1",
    base_revision: 7,
    record_count: 1,
    records: [
      {
        course_name: "算法分析",
        teacher: "张老师",
        location: "教A-201",
        weekday: 1,
        section_start: 1,
        section_end: 2,
        weeks: [1, 2, 3],
        term: "2026-2027-1",
      },
    ],
    warnings: [],
    expires_at: "2026-11-18T12:00:00Z",
    ...overrides,
  };
}

beforeEach(() => {
  mockedApi.mockReset();
  mockedApi.mockResolvedValue(makePreviewResponse());
});

describe("academics local prechecks", () => {
  it("enforces extension whitelist and 10 MiB exact boundary without parsing content", () => {
    for (const ext of ["xlsx", "csv", "tsv", "pdf", "json"]) {
      const okFile = new File(["synthetic"], `sample.${ext}`, { type: "application/octet-stream" });
      const res = validateAcademicFile(okFile);
      expect(res).toEqual({ ok: true, format: ext });
    }

    expect(validateAcademicFile(new File(["x"], "bad.html")).ok).toBe(false);
    expect(validateAcademicFile(new File(["x"], "legacy.xls")).ok).toBe(false);

    const exactLimit = new File(["x"], "exact.csv");
    Object.defineProperty(exactLimit, "size", { value: ACADEMIC_MAX_FILE_BYTES });
    expect(validateAcademicFile(exactLimit)).toEqual({ ok: true, format: "csv" });

    const overLimit = new File(["x"], "over.csv");
    Object.defineProperty(overLimit, "size", { value: ACADEMIC_MAX_FILE_BYTES + 1 });
    expect(validateAcademicFile(overLimit).ok).toBe(false);
  });

  it("checks non-empty text via trim while accepting leading/trailing spaces", () => {
    expect(validateAcademicText("   \n\t  ").ok).toBe(false);
    expect(validateAcademicText("  课程名称,成绩\n数学,90  ")).toEqual({ ok: true });
  });

  it("unwraps array or {records: [...]} JSON paste only and rejects invalid wrappers", () => {
    const arrRes = parseJsonPasteRecords('[{"course_name":"高等数学"}]');
    expect(arrRes).toEqual({ ok: true, records: [{ course_name: "高等数学" }] });

    const objRes = parseJsonPasteRecords('{"records":[{"course_name":"线性代数"}]}');
    expect(objRes).toEqual({ ok: true, records: [{ course_name: "线性代数" }] });

    expect(parseJsonPasteRecords("{invalid json").ok).toBe(false);
    expect(parseJsonPasteRecords('{"records":[],"extra":1}').ok).toBe(false);
    expect(parseJsonPasteRecords('{"items":[]}').ok).toBe(false);
  });
});

describe("academics preview & commit request shaping", () => {
  it("sends source_format=json inline with records and never raw_text, identity_status, or replaces_batch_id", async () => {
    const controller = new AbortController();
    const records = [
      {
        course_name: "  +Intro to Cookie  ",
        teacher: null,
        location: "A101",
        weekday: 2,
        section_start: 3,
        section_end: 4,
        weeks: [1, 2],
        term: "2026-2027-1",
      },
    ];

    await previewAcademicImport(
      {
        mode: "json",
        kind: "schedule",
        term: "2026-2027-1",
        scope: "partial",
        records,
      },
      controller.signal,
    );

    expect(mockedApi).toHaveBeenCalledTimes(1);
    const [path, options] = mockedApi.mock.calls[0];
    expect(path).toBe("/academics/imports");
    expect(options?.method).toBe("POST");
    expect(options?.signal).toBe(controller.signal);
    const body = options?.body as Record<string, unknown>;
    expect(body).toEqual({
      kind: "schedule",
      term: "2026-2027-1",
      source_profile: "p1_template",
      source_format: "json",
      scope: "partial",
      records,
    });
    expect("raw_text" in body).toBe(false);
    expect("identity_status" in body).toBe(false);
    expect("replaces_batch_id" in body).toBe(false);
  });

  it.each(["csv", "tsv"] as const)(
    "sends source_format=%s inline with verbatim raw_text (untrimmed) and no records",
    async (fmt) => {
      const raw = "  课程名称\t成绩  \n  高等数学\t95  \n";
      await previewAcademicImport({
        mode: "text",
        kind: "grades",
        term: "2026-2027-1",
        scope: "full",
        source_format: fmt,
        raw_text: raw,
      });

      const [path, options] = mockedApi.mock.calls[0];
      expect(path).toBe("/academics/imports");
      const body = options?.body as Record<string, unknown>;
      expect(body).toEqual({
        kind: "grades",
        term: "2026-2027-1",
        source_profile: "p1_template",
        source_format: fmt,
        scope: "full",
        raw_text: raw,
      });
      expect("records" in body).toBe(false);
      expect("identity_status" in body).toBe(false);
      expect("replaces_batch_id" in body).toBe(false);
    },
  );

  it.each(["xlsx", "pdf", "csv", "tsv", "json"] as AcademicImportFormat[])(
    "sends multipart FormData for %s files with metadata-only meta part",
    async (fmt) => {
      const file = new File([`synthetic-${fmt}`], `import.${fmt}`);
      await previewAcademicImport({
        mode: "file",
        kind: fmt === "pdf" ? "grades" : "schedule",
        term: "2026-2027-1",
        scope: "partial",
        source_format: fmt,
        file,
      });

      const [path, options] = mockedApi.mock.calls[0];
      expect(path).toBe("/academics/imports");
      expect(options?.method).toBe("POST");
      expect(options?.body).toBeUndefined();
      expect(options?.form).toBeInstanceOf(FormData);

      const form = options?.form as FormData;
      const metaRaw = form.get("meta");
      expect(typeof metaRaw).toBe("string");
      const meta = JSON.parse(String(metaRaw)) as Record<string, unknown>;
      expect(meta).toEqual({
        kind: fmt === "pdf" ? "grades" : "schedule",
        term: "2026-2027-1",
        source_profile: "p1_template",
        source_format: fmt,
        scope: "partial",
      });
      expect("records" in meta).toBe(false);
      expect("raw_text" in meta).toBe(false);
      expect("identity_status" in meta).toBe(false);
      expect("replaces_batch_id" in meta).toBe(false);
      expect(form.get("file")).toBe(file);
    },
  );

  it("maps expected_revision from preview.base_revision and preserves preview_hash and scope", async () => {
    const preview = makePreviewResponse({
      batch_id: 99,
      base_revision: 12,
      preview_hash: "f".repeat(64),
      scope: "full",
    });
    const key1 = nextAcademicIdempotencyKey();
    const payload = buildAcademicCommitPayload(preview, key1);
    expect(payload).toEqual({
      expected_revision: 12,
      preview_hash: "f".repeat(64),
      idempotency_key: key1,
      explicit_confirmation: true,
      scope: "full",
    });

    mockedApi.mockResolvedValueOnce({ committed: true, record_count: 1, revision: 13 });
    await commitAcademicImport(99, payload);
    expect(mockedApi).toHaveBeenCalledWith("/academics/imports/99/commit", {
      method: "POST",
      body: payload,
      signal: undefined,
    });

    // 同批重试沿用同一 payload 与 key；新预览生成新 key
    const key2 = nextAcademicIdempotencyKey();
    expect(key2).not.toBe(key1);
  });
});

describe("v4 R2: JSON non-finite numeric transport fidelity guard", () => {
  it("rejects 1e400, -1e400, and nested non-finite numbers locally in parseJsonPasteRecords and previewAcademicImport with zero API calls", async () => {
    const posOverflow = '[{"course_name":"CODEX-OVERFLOW","credit":1e400,"gpa":1e400,"score_raw":"90","term":"2026-2027-1"}]';
    const negOverflow = '{"records":[{"course_name":"X","credit":-1e400,"score_raw":"80","term":"2026-2027-1"}]}';
    const nestedOverflow = '[{"course_name":"X","nested":{"arr":[1,{"bad":1e400}]}}]';

    const r1 = parseJsonPasteRecords(posOverflow);
    expect(r1.ok).toBe(false);
    const r2 = parseJsonPasteRecords(negOverflow);
    expect(r2.ok).toBe(false);
    const r3 = parseJsonPasteRecords(nestedOverflow);
    expect(r3.ok).toBe(false);

    await expect(
      previewAcademicImport({
        mode: "json",
        kind: "grades",
        term: "2026-2027-1",
        scope: "partial",
        records: [{ course_name: "X", credit: Infinity, gpa: 4.0 }],
      }),
    ).rejects.toThrow(/非有限/);

    await expect(
      previewAcademicImport({
        mode: "json",
        kind: "grades",
        term: "2026-2027-1",
        scope: "partial",
        records: [{ course_name: "X", nested: { score_numeric: Number.NaN } }],
      }),
    ).rejects.toThrow(/非有限/);

    expect(mockedApi).not.toHaveBeenCalled();
  });

  it("allows finite numbers (including out-of-range finite values) and explicit null verbatim without stringifying, and lets file upload pass raw bytes", async () => {
    const rawJson =
      '[{"course_name":"正常与超界有限数","credit":999999,"gpa":-1,"score_numeric":null,"score_raw":"90","term":"2026-2027-1"}]';
    const parsed = parseJsonPasteRecords(rawJson);
    expect(parsed.ok).toBe(true);
    if (!parsed.ok) throw new Error("expected ok");

    expect(typeof parsed.records[0].credit).toBe("number");
    expect(parsed.records[0].credit).toBe(999999);
    expect(parsed.records[0].gpa).toBe(-1);
    expect(parsed.records[0].score_numeric).toBeNull();

    await previewAcademicImport({
      mode: "json",
      kind: "grades",
      term: "2026-2027-1",
      scope: "partial",
      records: parsed.records,
    });
    expect(mockedApi).toHaveBeenCalledTimes(1);
    const sentBody = mockedApi.mock.calls[0][1]?.body as { records: Record<string, unknown>[] };
    expect(typeof sentBody.records[0].credit).toBe("number");
    expect(sentBody.records[0].credit).toBe(999999);
    expect(sentBody.records[0].score_numeric).toBeNull();

    // 同一份含 1e400 字节走文件上传路径不被前端拦截，仍交由后端返回 422 INVALID_NUMBER
    const overflowBytes = '[{"course_name":"CODEX-OVERFLOW","credit":1e400,"gpa":1e400,"score_raw":"90","term":"2026-2027-1"}]';
    const overflowFile = new File([overflowBytes], "overflow.json", { type: "application/json" });
    expect(validateAcademicFile(overflowFile)).toEqual({ ok: true, format: "json" });
    await previewAcademicImport({
      mode: "file",
      kind: "grades",
      term: "2026-2027-1",
      scope: "partial",
      source_format: "json",
      file: overflowFile,
    });
    expect(mockedApi).toHaveBeenCalledTimes(2);
    expect((mockedApi.mock.calls[1][1]?.form as FormData).get("file")).toBe(overflowFile);
  });
});
