import { api, apiBlob, apiUrl, newIdempotencyKey } from "./client";
import type {
  AcademicImportCommitRequest,
  AcademicImportCommitResponse,
  AcademicImportFormat,
  AcademicImportKind,
  AcademicImportMeta,
  AcademicImportPreviewOrMappingResponse,
  AcademicImportPreviewResponse,
  AcademicImportScope,
  AcademicImportSourceProfile,
  AcademicTimetableResponse,
  GradesResponse,
  GraduationResponse,
  RuleSavePayload,
  RuleSaveResponse,
} from "./types";

export const ACADEMIC_SOURCE_PROFILE: AcademicImportSourceProfile = "p1_template";
export const FLEXIBLE_SOURCE_PROFILE: AcademicImportSourceProfile = "flexible_v1";
export const ACADEMIC_MAX_FILE_BYTES = 10 * 1024 * 1024;
export const ACADEMIC_ALLOWED_EXTENSIONS = [".xlsx", ".csv", ".tsv", ".pdf", ".json"] as const;
export const FLEXIBLE_ALLOWED_EXTENSIONS = [
  ".xlsx",
  ".xls",
  ".html",
  ".htm",
  ".csv",
  ".tsv",
  ".pdf",
  ".json",
] as const;
export const ACADEMIC_ACCEPT_ATTR = ACADEMIC_ALLOWED_EXTENSIONS.join(",");
export const FLEXIBLE_ACCEPT_ATTR = FLEXIBLE_ALLOWED_EXTENSIONS.join(",");

const FORMAT_BY_EXTENSION: Record<string, AcademicImportFormat> = {
  ".xlsx": "xlsx",
  ".csv": "csv",
  ".tsv": "tsv",
  ".pdf": "pdf",
  ".json": "json",
};

const FLEXIBLE_FORMAT_BY_EXTENSION: Record<string, AcademicImportFormat> = {
  ...FORMAT_BY_EXTENSION,
  ".html": "html",
  ".htm": "html",
  ".xls": "html",
};

export type AcademicPreviewRequest =
  | {
      mode: "file";
      kind: AcademicImportKind;
      term: string;
      scope: AcademicImportScope;
      source_profile?: AcademicImportSourceProfile;
      source_format: AcademicImportFormat;
      file: File;
      column_mapping?: Record<string, string | number>;
      confirmed_terms?: string[];
    }
  | {
      mode: "json";
      kind: AcademicImportKind;
      term: string;
      scope: AcademicImportScope;
      source_profile?: AcademicImportSourceProfile;
      records: Record<string, unknown>[];
      column_mapping?: Record<string, string | number>;
    }
  | {
      mode: "text";
      kind: AcademicImportKind;
      term: string;
      scope: AcademicImportScope;
      source_profile?: AcademicImportSourceProfile;
      source_format: "csv" | "tsv" | "html";
      raw_text: string;
      column_mapping?: Record<string, string | number>;
    };

export function detectAcademicFormat(
  filename: string,
  sourceProfile: AcademicImportSourceProfile = "p1_template",
): AcademicImportFormat | null {
  const lower = filename.toLowerCase();
  const table =
    sourceProfile === "flexible_v1" ? FLEXIBLE_FORMAT_BY_EXTENSION : FORMAT_BY_EXTENSION;
  for (const [ext, format] of Object.entries(table)) {
    if (lower.endsWith(ext)) return format;
  }
  return null;
}

export function validateAcademicFile(
  file: File,
  sourceProfile: AcademicImportSourceProfile = "p1_template",
  kind?: AcademicImportKind,
): { ok: true; format: AcademicImportFormat } | { ok: false; message: string } {
  const format = detectAcademicFormat(file.name, sourceProfile);
  if (kind === "schedule" && format === "pdf") {
    return { ok: false, message: "暂不支持课表 PDF，请使用课表模板、粘贴表格或手动补录。" };
  }
  if (!format) {
    const allowed =
      sourceProfile === "flexible_v1"
        ? FLEXIBLE_ALLOWED_EXTENSIONS
        : ACADEMIC_ALLOWED_EXTENSIONS;
    return {
      ok: false,
      message: `仅支持 ${allowed.filter(ext => kind !== "schedule" || ext !== ".pdf").join(" / ")} 文件`,
    };
  }
  if (file.size > ACADEMIC_MAX_FILE_BYTES) {
    return {
      ok: false,
      message: "单个文件不能超过 10 MiB 上限",
    };
  }
  return { ok: true, format };
}

export function getAcademicTemplateUrl(kind: AcademicImportKind): string {
  return apiUrl(`/academics/templates/${kind}`);
}

export async function downloadAcademicTemplateBlob(
  kind: AcademicImportKind,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string; contentType: string }> {
  const res = await apiBlob(`/academics/templates/${kind}`, { signal });
  return {
    blob: res.blob,
    filename: `academic-${kind}-template.xlsx`,
    contentType: res.contentType,
  };
}

export function validateAcademicText(rawText: string): { ok: true } | { ok: false; message: string } {
  if (!rawText.trim()) {
    return {
      ok: false,
      message: "请输入要导入的文本内容",
    };
  }
  return { ok: true };
}

function findNonFinitePathInner(value: unknown, path: string, ancestors: Set<object>): string | null {
  if (typeof value === "number") {
    return Number.isFinite(value) ? null : path;
  }
  if (value === null || typeof value !== "object") {
    return null;
  }
  if (ancestors.has(value)) {
    return null;
  }
  ancestors.add(value);
  try {
    if (Array.isArray(value)) {
      for (let i = 0; i < value.length; i += 1) {
        const hit = findNonFinitePathInner(value[i], `${path}[${i}]`, ancestors);
        if (hit !== null) return hit;
      }
      return null;
    }
    for (const [key, child] of Object.entries(value as Record<string, unknown>)) {
      const hit = findNonFinitePathInner(child, `${path}.${key}`, ancestors);
      if (hit !== null) return hit;
    }
    return null;
  } finally {
    ancestors.delete(value);
  }
}

/**
 * 传输保真守卫（表示层例外）：递归检查待发送 records 中的所有 number，
 * 拦截会在 JSON.stringify 时静默变成 null 的 Infinity / -Infinity / NaN。
 * 有限数值与显式 null 均原样放行给后端校验。
 */
export function findNonFiniteNumberPath(value: unknown, path = "records"): string | null {
  return findNonFinitePathInner(value, path, new Set<object>());
}

export function parseJsonPasteRecords(
  rawText: string,
): { ok: true; records: Record<string, unknown>[] } | { ok: false; message: string } {
  let parsed: unknown;
  try {
    parsed = JSON.parse(rawText);
  } catch {
    return {
      ok: false,
      message: "JSON 解析失败，请检查括号、引号与逗号语法",
    };
  }

  let records: Record<string, unknown>[] | null = null;
  if (Array.isArray(parsed)) {
    records = parsed as Record<string, unknown>[];
  } else if (parsed !== null && typeof parsed === "object") {
    const obj = parsed as Record<string, unknown>;
    const keys = Object.keys(obj);
    if (keys.length === 1 && keys[0] === "records" && Array.isArray(obj.records)) {
      records = obj.records as Record<string, unknown>[];
    }
  }

  if (records === null) {
    return {
      ok: false,
      message: 'JSON 粘贴仅支持记录数组 [...] 或 {"records": [...]} 包装',
    };
  }

  const nonFinitePath = findNonFiniteNumberPath(records);
  if (nonFinitePath !== null) {
    return {
      ok: false,
      message: `JSON 包含无法安全序列化的非有限数值（位置：${nonFinitePath}），请修正后再试或改用文件上传`,
    };
  }

  return { ok: true, records };
}

export function buildPreviewMetaSnapshot(input: AcademicPreviewRequest): AcademicImportMeta {
  const profile = input.source_profile ?? ACADEMIC_SOURCE_PROFILE;
  const base: AcademicImportMeta = {
    kind: input.kind,
    term: input.term,
    source_profile: profile,
    source_format: input.mode === "json" ? "json" : input.source_format,
    scope: input.scope,
  };
  if (profile === "flexible_v1" && input.column_mapping && Object.keys(input.column_mapping).length > 0) {
    base.column_mapping = input.column_mapping;
  }
  if (profile === "flexible_v1" && input.mode === "file" && input.confirmed_terms?.length) {
    base.confirmed_terms = input.confirmed_terms;
  }
  return base;
}

/**
 * 构造并发送学业导入 preview 请求：
 * - 文件统一走 multipart/form-data（meta 仅含元数据，绝不夹带 records/raw_text）
 * - source_format=json 文本仅带 records，严禁携带 raw_text
 * - csv/tsv 文本原样发送 raw_text（不 trim）
 * - 统一省略 replaces_batch_id，且绝不发送 identity_status
 * - 仅 flexible_v1 允许携带 column_mapping / confirmed_terms，p1_template 保持逐字段锁定
 */
export function previewAcademicImport(
  input: AcademicPreviewRequest,
  signal?: AbortSignal,
): Promise<AcademicImportPreviewOrMappingResponse> {
  const profile = input.source_profile ?? ACADEMIC_SOURCE_PROFILE;
  const extraFlexible =
    profile === "flexible_v1" && input.column_mapping && Object.keys(input.column_mapping).length > 0
      ? { column_mapping: input.column_mapping }
      : {};

  if (input.mode === "file") {
    const meta: AcademicImportMeta = buildPreviewMetaSnapshot(input);
    const form = new FormData();
    form.append("meta", JSON.stringify(meta));
    form.append("file", input.file);
    return api<AcademicImportPreviewOrMappingResponse>("/academics/imports", {
      method: "POST",
      form,
      signal,
    });
  }

  if (input.mode === "json") {
    const nonFinitePath = findNonFiniteNumberPath(input.records);
    if (nonFinitePath !== null) {
      return Promise.reject(
        new Error(`JSON 包含无法安全序列化的非有限数值（位置：${nonFinitePath}），已阻止发送`),
      );
    }
    return api<AcademicImportPreviewOrMappingResponse>("/academics/imports", {
      method: "POST",
      body: {
        kind: input.kind,
        term: input.term,
        source_profile: profile,
        source_format: "json",
        scope: input.scope,
        records: input.records,
        ...extraFlexible,
      },
      signal,
    });
  }

  return api<AcademicImportPreviewOrMappingResponse>("/academics/imports", {
    method: "POST",
    body: {
      kind: input.kind,
      term: input.term,
      source_profile: profile,
      source_format: input.source_format,
      scope: input.scope,
      raw_text: input.raw_text,
      ...extraFlexible,
    },
    signal,
  });
}

export function buildAcademicCommitPayload(
  preview: AcademicImportPreviewResponse,
  idempotencyKey: string,
): AcademicImportCommitRequest {
  if (preview.status !== "previewed") {
    throw new Error("当前预览尚未完成列映射，不能提交");
  }
  return {
    expected_revision: preview.base_revision,
    preview_hash: preview.preview_hash,
    idempotency_key: idempotencyKey,
    explicit_confirmation: true,
    scope: preview.scope,
  };
}

export function commitAcademicImport(
  batchId: number,
  payload: AcademicImportCommitRequest,
  signal?: AbortSignal,
): Promise<AcademicImportCommitResponse> {
  return api<AcademicImportCommitResponse>(`/academics/imports/${batchId}/commit`, {
    method: "POST",
    body: payload,
    signal,
  });
}

export function nextAcademicIdempotencyKey(): string {
  return newIdempotencyKey();
}

export function fetchAcademicTimetable(
  term: string,
  signal?: AbortSignal,
  campus?: string | null,
): Promise<AcademicTimetableResponse> {
  const params = [`term=${encodeURIComponent(term)}`];
  const trimmedCampus = campus?.trim();
  if (trimmedCampus) {
    params.push(`campus=${encodeURIComponent(trimmedCampus)}`);
  }
  return api<AcademicTimetableResponse>(`/academics/timetable?${params.join("&")}`, {
    method: "GET",
    signal,
  });
}

export function fetchGrades(term?: string, signal?: AbortSignal): Promise<GradesResponse> {
  const trimmed = term?.trim();
  const path = trimmed ? `/academics/grades?term=${encodeURIComponent(trimmed)}` : "/academics/grades";
  return api<GradesResponse>(path, {
    method: "GET",
    signal,
  });
}

export function fetchGraduation(signal?: AbortSignal): Promise<GraduationResponse> {
  return api<GraduationResponse>("/academics/graduation", {
    method: "GET",
    signal,
  });
}

export function saveAcademicRule(payload: RuleSavePayload, signal?: AbortSignal): Promise<RuleSaveResponse> {
  return api<RuleSaveResponse>("/admin/academics/rules", {
    method: "PUT",
    body: payload,
    signal,
  });
}
