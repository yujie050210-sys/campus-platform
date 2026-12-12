import type { GradeItem } from "../api/types";

export type GpaScale = "4.0" | "5.0";
export type RetakeMode = "highest" | "all";

export interface GpaCourseEntry {
  key: string;
  id?: number;
  attempt_key?: string;
  term: string;
  course_name: string;
  credit: number | null;
  score_raw: string;
  score_numeric: number | null;
  gpa: number | null;
  isHypothetical?: boolean;
  included?: boolean;
  /** 用户在模拟器中修改的分数（数值或五级/字母字符串），未修改时为 undefined。 */
  simulatedScoreRaw?: string;
}

export interface GpaExcludedEntry {
  key: string;
  course_name: string;
  term: string;
  reason: string;
}

export interface GpaTermTrend {
  term: string;
  gpa: number | null;
  formattedGpa: string;
  totalCredits: number;
  courseCount: number;
}

export interface GpaCalculationResult {
  gpa: number | null;
  formattedGpa: string;
  totalCredits: number;
  countedCount: number;
  excluded: GpaExcludedEntry[];
  termTrends: GpaTermTrend[];
}

const NON_GRADED_KEYWORDS = new Set([
  "免修",
  "缓考",
  "缺考",
  "放弃",
  "通过",
  "不通过",
  "P",
  "NP",
  "PASS",
  "FAIL",
  "W",
  "I",
]);

const GRADE_TO_NUMERIC: Record<string, number> = {
  优: 95,
  优秀: 95,
  良: 85,
  良好: 85,
  中: 75,
  中等: 75,
  及格: 65,
  合格: 65,
  不及格: 0,
  不合格: 0,
  "A+": 95,
  A: 95,
  "A-": 90,
  "B+": 85,
  B: 82,
  "B-": 78,
  "C+": 75,
  C: 72,
  D: 62,
  F: 0,
};

export function mapRawScoreToNumeric(raw: string | null | undefined): number | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const upper = trimmed.toUpperCase();
  if (NON_GRADED_KEYWORDS.has(trimmed) || NON_GRADED_KEYWORDS.has(upper)) {
    return null;
  }
  if (Object.prototype.hasOwnProperty.call(GRADE_TO_NUMERIC, trimmed)) {
    return GRADE_TO_NUMERIC[trimmed];
  }
  if (Object.prototype.hasOwnProperty.call(GRADE_TO_NUMERIC, upper)) {
    return GRADE_TO_NUMERIC[upper];
  }
  const num = Number(trimmed);
  if (Number.isFinite(num) && num >= 0 && num <= 100) {
    return num;
  }
  return null;
}

export function isNonGradedRaw(raw: string | null | undefined): boolean {
  if (!raw) return false;
  const trimmed = raw.trim();
  return NON_GRADED_KEYWORDS.has(trimmed) || NON_GRADED_KEYWORDS.has(trimmed.toUpperCase());
}

/**
 * 百分制分数转绩点：
 * - 5.0 制：score >= 60 ? max(0, (score - 50) / 10) : 0
 * - 4.0 制：>=90→4.0, 85–89→3.7, 82–84→3.3, 78–81→3.0, 75–77→2.7,
 *           72–74→2.3, 68–71→2.0, 64–67→1.5, 60–63→1.0, <60→0.0
 */
export function scoreToGpaPoint(score: number, scale: GpaScale): number {
  if (!Number.isFinite(score) || score < 60) return 0;
  if (scale === "5.0") {
    return Math.max(0, Number(((score - 50) / 10).toFixed(4)));
  }
  if (score >= 90) return 4.0;
  if (score >= 85) return 3.7;
  if (score >= 82) return 3.3;
  if (score >= 78) return 3.0;
  if (score >= 75) return 2.7;
  if (score >= 72) return 2.3;
  if (score >= 68) return 2.0;
  if (score >= 64) return 1.5;
  return 1.0;
}

export function gradeItemsToEntries(items: GradeItem[]): GpaCourseEntry[] {
  return items.map((item) => ({
    key: `real:${item.id}`,
    id: item.id,
    attempt_key: item.attempt_key,
    term: item.term,
    course_name: item.course_name,
    credit: item.credit,
    score_raw: item.score_raw,
    score_numeric: item.score_numeric,
    gpa: item.gpa,
    isHypothetical: false,
    included: true,
  }));
}

interface ResolvedRow {
  entry: GpaCourseEntry;
  credit: number;
  point: number;
  /** 用于后端 rules.select_effective_attempts 对齐排名的分数：未模拟改分时严格取 entry.score_numeric，不混入等级映射值；模拟改分时取模拟分。 */
  rankScoreNumeric: number | null;
}

function resolveEntryPoint(
  entry: GpaCourseEntry,
  scale: GpaScale,
  forceUnifiedScale: boolean,
): { ok: true; row: ResolvedRow } | { ok: false; reason: string } {
  if (entry.included === false) {
    return { ok: false, reason: "已手动取消勾选" };
  }
  if (entry.credit == null || !Number.isFinite(entry.credit) || entry.credit <= 0) {
    return { ok: false, reason: "无有效学分" };
  }

  const rawScoreNumeric =
    entry.score_numeric != null && Number.isFinite(entry.score_numeric)
      ? entry.score_numeric
      : null;

  const isSimulated = entry.simulatedScoreRaw !== undefined && entry.simulatedScoreRaw.trim() !== "";
  if (isSimulated) {
    const raw = entry.simulatedScoreRaw!.trim();
    if (isNonGradedRaw(raw)) {
      return { ok: false, reason: "非计入等级" };
    }
    const simNumeric = mapRawScoreToNumeric(raw);
    if (simNumeric === null) {
      return { ok: false, reason: "模拟分数无效" };
    }
    return {
      ok: true,
      row: {
        entry,
        credit: entry.credit,
        point: scoreToGpaPoint(simNumeric, scale),
        rankScoreNumeric: simNumeric,
      },
    };
  }

  // 默认策略：原成绩行自带 gpa 字段优先；开启统一制式重算则按所选制式重算
  if (!forceUnifiedScale && entry.gpa != null && Number.isFinite(entry.gpa)) {
    return {
      ok: true,
      row: {
        entry,
        credit: entry.credit,
        point: entry.gpa,
        rankScoreNumeric: rawScoreNumeric,
      },
    };
  }

  if (rawScoreNumeric == null && isNonGradedRaw(entry.score_raw)) {
    return { ok: false, reason: "非计入等级" };
  }
  const conversionScore = rawScoreNumeric ?? mapRawScoreToNumeric(entry.score_raw);
  if (conversionScore === null) {
    return { ok: false, reason: "非计入等级或无有效分值" };
  }
  return {
    ok: true,
    row: {
      entry,
      credit: entry.credit,
      point: scoreToGpaPoint(conversionScore, scale),
      rankScoreNumeric: rawScoreNumeric,
    },
  };
}

function compareCodePoints(a: string, b: string): number {
  if (a < b) return -1;
  if (a > b) return 1;
  return 0;
}

/**
 * 与后端 rules.select_effective_attempts 对齐的 attempt 排名：
 * (score_numeric is not None, score_numeric or 0, term, attempt_key, id)。
 * 原始 gpa 仅决定选中 attempt 的绩点，不改变 attempt 排名；
 * 未模拟改分时不将五级/字母等级映射分混入排名。
 */
function isAttemptHigherRank(row: ResolvedRow, prev: ResolvedRow): boolean {
  const rowHasNum = row.rankScoreNumeric !== null ? 1 : 0;
  const prevHasNum = prev.rankScoreNumeric !== null ? 1 : 0;
  if (rowHasNum !== prevHasNum) return rowHasNum > prevHasNum;

  const rowScore = row.rankScoreNumeric ?? 0;
  const prevScore = prev.rankScoreNumeric ?? 0;
  if (rowScore !== prevScore) return rowScore > prevScore;

  const termCmp = compareCodePoints(row.entry.term, prev.entry.term);
  if (termCmp !== 0) return termCmp > 0;

  const attemptCmp = compareCodePoints(
    row.entry.attempt_key ?? "",
    prev.entry.attempt_key ?? "",
  );
  if (attemptCmp !== 0) return attemptCmp > 0;

  return (row.entry.id ?? 0) > (prev.entry.id ?? 0);
}

export function calculateGpa(
  entries: GpaCourseEntry[],
  options: {
    scale: GpaScale;
    forceUnifiedScale?: boolean;
    retakeMode?: RetakeMode;
    selectedTerm?: string;
  },
): GpaCalculationResult {
  const {
    scale,
    forceUnifiedScale = false,
    retakeMode = "highest",
    selectedTerm = "ALL",
  } = options;

  const excluded: GpaExcludedEntry[] = [];
  const validRows: ResolvedRow[] = [];

  for (const entry of entries) {
    const resolved = resolveEntryPoint(entry, scale, forceUnifiedScale);
    if (!resolved.ok) {
      excluded.push({
        key: entry.key,
        course_name: entry.course_name,
        term: entry.term,
        reason: resolved.reason,
      });
    } else {
      validRows.push(resolved.row);
    }
  }

  let effectiveRows: ResolvedRow[];
  if (retakeMode === "highest") {
    const bestByCourse = new Map<string, ResolvedRow>();
    for (const row of validRows) {
      const nameKey = row.entry.course_name.trim();
      const prev = bestByCourse.get(nameKey);
      if (!prev) {
        bestByCourse.set(nameKey, row);
      } else {
        const better = isAttemptHigherRank(row, prev);
        if (better) {
          excluded.push({
            key: prev.entry.key,
            course_name: prev.entry.course_name,
            term: prev.entry.term,
            reason: "重修已覆盖",
          });
          bestByCourse.set(nameKey, row);
        } else {
          excluded.push({
            key: row.entry.key,
            course_name: row.entry.course_name,
            term: row.entry.term,
            reason: "重修已覆盖",
          });
        }
      }
    }
    effectiveRows = Array.from(bestByCourse.values());
  } else {
    effectiveRows = validRows;
  }

  // 分学期趋势（基于有效记录）
  const termMap = new Map<string, { weighted: number; credits: number; count: number }>();
  for (const r of effectiveRows) {
    const t = r.entry.term || "未分学期";
    const agg = termMap.get(t) ?? { weighted: 0, credits: 0, count: 0 };
    agg.weighted += r.credit * r.point;
    agg.credits += r.credit;
    agg.count += 1;
    termMap.set(t, agg);
  }
  const termTrends: GpaTermTrend[] = Array.from(termMap.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([term, agg]) => {
      const val = agg.credits > 0 ? Number((agg.weighted / agg.credits).toFixed(2)) : null;
      return {
        term,
        gpa: val,
        formattedGpa: val === null ? "—" : val.toFixed(2),
        totalCredits: Number(agg.credits.toFixed(2)),
        courseCount: agg.count,
      };
    });

  const filtered =
    selectedTerm && selectedTerm !== "ALL"
      ? effectiveRows.filter((r) => r.entry.term === selectedTerm)
      : effectiveRows;

  let totalCredits = 0;
  let weightedSum = 0;
  for (const r of filtered) {
    totalCredits += r.credit;
    weightedSum += r.credit * r.point;
  }
  const gpa = totalCredits > 0 ? Number((weightedSum / totalCredits).toFixed(2)) : null;

  return {
    gpa,
    formattedGpa: gpa === null ? "—" : gpa.toFixed(2),
    totalCredits: Number(totalCredits.toFixed(2)),
    countedCount: filtered.length,
    excluded:
      selectedTerm && selectedTerm !== "ALL"
        ? excluded.filter((e) => e.term === selectedTerm)
        : excluded,
    termTrends,
  };
}
