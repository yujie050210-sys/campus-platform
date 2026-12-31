/**
 * F02-03 §3.6 引用编号：文档引用是正整数，会话引用是 `s-{turn_id}-{citation_no}`。
 * 两类都按字符串传递与比较，任何入口都不得统一调用 Number()（Number("s-501-2") 会得到 NaN）。
 */
import type { Citation } from "./types";

const DOCUMENT_CITATION_ID = /^[1-9][0-9]{0,17}$/;
const SESSION_CITATION_ID = /^s-[1-9][0-9]{0,17}-[1-9][0-9]{0,17}$/;

/** 路由 query 可能是字符串或数组；只取第一个非空值，其余一律视为无效。 */
export function firstQueryValue(value: unknown): string {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) {
    const first = value.find((item) => typeof item === "string");
    return typeof first === "string" ? first : "";
  }
  return "";
}

export function isDocumentCitationId(value: unknown): value is string {
  return typeof value === "string" && DOCUMENT_CITATION_ID.test(value);
}

export function isSessionCitationId(value: unknown): value is string {
  return typeof value === "string" && SESSION_CITATION_ID.test(value);
}

/** 合法引用编号（文档或会话），保持字符串；非法返回空串，调用方不得打开来源面板。 */
export function normalizeCitationId(value: unknown): string {
  const raw = typeof value === "number" && Number.isSafeInteger(value) && value > 0 ? String(value) : value;
  if (typeof raw !== "string") return "";
  if (isDocumentCitationId(raw) || isSessionCitationId(raw)) return raw;
  return "";
}

/** 引用对象的稳定编号：数字 ID 与字符串 ID 都转成字符串，供 URL、v-for key 与去重使用。 */
export function citationKey(citation: Pick<Citation, "citation_id"> | null | undefined): string {
  if (!citation) return "";
  return String(citation.citation_id);
}

/** 按编号比较引用，避免 `91 !== "91"` 造成同一引用出现两次。 */
export function sameCitationId(a: unknown, b: unknown): boolean {
  const left = normalizeCitationId(a);
  return left !== "" && left === normalizeCitationId(b);
}
