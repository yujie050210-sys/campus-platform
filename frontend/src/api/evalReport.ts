/**
 * 离线只读评测报告契约（Decision §2 / §5 A2）。
 *
 * 报告由离线 evaluation runner 产出静态 JSON 并拷贝至 `frontend/public/eval-report.json`
 * （或发行构建目录根路径 `/eval-report.json`），前端只读加载，不新增后端路由。
 * 模拟（mock）与真实（real）生成严格分报，任何缺失指标均显示「未知」。
 */

export type EvalCandidateMethod = "sparse" | "hash256" | "rrf";

export type EvalItemStatus = "hit" | "miss" | "wrong_version" | "refused" | "false_answer" | "false_refusal" | "error" | string;

export interface EvalReportProfile {
  school_name?: string | null;
  department?: string | null;
  grade?: string | null;
}

export interface EvalCandidateMetrics {
  hit_at_1: number | null;
  mrr: number | null;
  recall_at_5: number | null;
  wrong_version: number | null;
  negative_false_answer_rate: number | null;
  positive_false_refusal_rate: number | null;
  total_items?: number | null;
}

export interface EvalQuestionItem {
  id: string;
  question: string;
  group: string;
  fact_id?: string | null;
  profile_grade?: string | null;
  expected_version: string | null;
  retrieved_version: string | null;
  expected_locator?: string | null;
  retrieved_locator?: string | null;
  rank: number | null;
  hit: boolean;
  status: EvalItemStatus;
  failure_reason: string | null;
}

export interface EvalCandidateGroup {
  name: EvalCandidateMethod;
  label?: string;
  metrics: EvalCandidateMetrics;
  items: EvalQuestionItem[];
}

export interface EvalGateAblationRow {
  variant: string;
  label?: string;
  hit_at_1?: number | null;
  mrr?: number | null;
  recall_at_5?: number | null;
  wrong_version?: number | null;
  negative_false_answer_rate: number | null;
  positive_false_refusal_rate: number | null;
  note?: string | null;
}

export interface EvalGateAblation {
  summary?: string | null;
  threshold_calibration_note?: string | null;
  rows?: EvalGateAblationRow[];
  with_gate?: EvalGateAblationRow | null;
  without_gate?: EvalGateAblationRow | null;
}

export interface EvalGenerationArm {
  arm: "no_retrieval" | "basic_retrieval" | "enhanced_retrieval" | string;
  label?: string;
  correctness_avg?: number | null;
  citation_support_rate?: number | null;
  refusal_accuracy?: number | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  total_tokens?: number | null;
  sample_count?: number | null;
}

export interface EvalGenerationChannel {
  mode: "mock" | "real";
  provider?: string | null;
  model_name?: string | null;
  evaluated_at?: string | null;
  note?: string | null;
  arms?: EvalGenerationArm[];
  token_usage?: {
    prompt_tokens?: number | null;
    completion_tokens?: number | null;
    total_tokens?: number | null;
  } | null;
}

export interface EvalGenerationSection {
  /** 单通道兼容写法（例如仅跑 mock 时只传 mode:"mock"） */
  mode?: "mock" | "real" | null;
  provider?: string | null;
  model_name?: string | null;
  note?: string | null;
  arms?: EvalGenerationArm[];
  token_usage?: {
    prompt_tokens?: number | null;
    completion_tokens?: number | null;
    total_tokens?: number | null;
  } | null;
  /** 推荐分报写法：模拟与真实生成各自独立字段，严禁混报 */
  mock?: EvalGenerationChannel | null;
  real?: EvalGenerationChannel | null;
}

export interface EvalReportDocument {
  schema_version?: string | null;
  generated_at: string | null;
  corpus_sha256: string | null;
  split_date: string | null;
  chunking?: string | null;
  candidate_budget?: number | null;
  cross_ref_enabled?: boolean | null;
  profile: EvalReportProfile | null;
  candidates: EvalCandidateGroup[];
  gate_ablation?: EvalGateAblation | null;
  generation?: EvalGenerationSection | null;
}

export type EvalReportLoadResult =
  | { state: "ready"; report: EvalReportDocument }
  | { state: "empty"; reason: string }
  | { state: "error"; message: string };

export const EVAL_REPORT_URL = "/eval-report.json";

export const CANDIDATE_LABELS: Record<EvalCandidateMethod, string> = {
  sparse: "稀疏检索（BM25 / 词法）",
  hash256: "256 维字符哈希",
  rrf: "RRF 融合检索",
};

export function formatMetricRate(val: number | null | undefined): string {
  if (typeof val !== "number" || !Number.isFinite(val)) return "未知";
  return `${(val * 100).toFixed(1)}%`;
}

export function formatMetricScore(val: number | null | undefined): string {
  if (typeof val !== "number" || !Number.isFinite(val)) return "未知";
  return val.toFixed(3);
}

export function formatMetricCount(val: number | null | undefined): string {
  if (typeof val !== "number" || !Number.isFinite(val)) return "未知";
  return String(val);
}

export function formatTextOrUnknown(val: string | number | null | undefined): string {
  if (val === null || val === undefined) return "未知";
  const text = String(val).trim();
  return text ? text : "未知";
}

function isValidReportShape(raw: unknown): raw is EvalReportDocument {
  if (!raw || typeof raw !== "object") return false;
  const obj = raw as Record<string, unknown>;
  if (!Array.isArray(obj.candidates)) return false;
  return true;
}

/**
 * 从静态路径 `/eval-report.json` 只读拉取评测报告。
 * 404 或非 JSON（如 SPA HTML fallback）视为「尚未生成评测报告」。
 */
export async function fetchEvalReport(url = EVAL_REPORT_URL): Promise<EvalReportLoadResult> {
  try {
    const res = await fetch(url, {
      method: "GET",
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    if (res.status === 404 || res.status === 204) {
      return { state: "empty", reason: "not_found" };
    }
    if (!res.ok) {
      return { state: "error", message: `读取评测报告失败（HTTP ${res.status}）` };
    }
    const contentType = res.headers.get("content-type") || "";
    const text = await res.text();
    const trimmed = text.trim();
    if (!trimmed || trimmed.startsWith("<!") || trimmed.startsWith("<html")) {
      return { state: "empty", reason: "spa_fallback" };
    }
    if (contentType && !contentType.includes("json") && !trimmed.startsWith("{")) {
      return { state: "empty", reason: "non_json" };
    }
    const parsed: unknown = JSON.parse(trimmed);
    if (!isValidReportShape(parsed)) {
      return { state: "error", message: "评测报告 JSON 格式不完整（缺少 candidates 字段）" };
    }
    return { state: "ready", report: parsed };
  } catch (err) {
    if (err instanceof SyntaxError) {
      return { state: "error", message: "评测报告 JSON 解析失败，请检查文件完整性" };
    }
    return {
      state: "error",
      message: err instanceof Error ? err.message : "加载评测报告时发生网络异常",
    };
  }
}
