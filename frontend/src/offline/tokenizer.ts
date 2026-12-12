/**
 * Verbatim frontend port of backend/app/rag/tokenizer.py:
 * ASCII words lowercase intact; single Han chars intact; >=2 Han chars as overlapping bigrams;
 * 13 campus synonym groups with exact=1.0 / synonym=0.5 weights for offline BM25 queries.
 */

export const SYNONYM_GROUPS: readonly (readonly string[])[] = [
  ["挂科", "不及格", "未通过", "重修", "重读", "补考"],
  ["查重", "文字复制比", "复制比", "重复率", "学术不端检测"],
  ["保研", "推荐免试", "推免"],
  ["绩点", "gpa", "平均学分绩点"],
  ["奖学金", "国家奖学金", "励志奖学金", "评奖"],
  ["助学金", "困难认定", "资助", "助学贷款"],
  ["转专业", "专业调整", "调换专业"],
  ["休学", "复学", "保留学籍"],
  ["退学", "学籍警示", "学业预警"],
  ["缓考", "缺考", "免考"],
  ["毕业设计", "毕业论文", "开题", "答辩"],
  ["选课", "退选", "补选", "学分上限"],
  ["第二课堂", "素质拓展", "创新学分"],
];

const TOKEN_RE = /[a-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff]+/gi;

function isAsciiSegment(part: string): boolean {
  return /^[a-z0-9]+$/i.test(part);
}

/** Tokenize text into deterministic ASCII words + CJK bigrams matching backend tokenize_for_fts. */
export function tokenizeText(text: string): string[] {
  const result: string[] = [];
  const lower = text.toLowerCase();
  const matches = lower.match(TOKEN_RE);
  if (!matches) return result;
  for (const part of matches) {
    if (isAsciiSegment(part) || part.length === 1) {
      result.push(part);
    } else {
      for (let i = 0; i < part.length - 1; i += 1) {
        result.push(part.slice(i, i + 2));
      }
    }
  }
  return result;
}

/**
 * Expand a user query into weighted BM25 tokens.
 * Original query tokens receive weight 1.0; matched synonym group tokens receive weight 0.5.
 */
export function expandQueryTokens(query: string): Map<string, number> {
  const weights = new Map<string, number>();
  const lower = query.toLowerCase();
  const baseTokens = tokenizeText(lower);
  for (const tok of baseTokens) {
    weights.set(tok, 1.0);
  }

  for (const group of SYNONYM_GROUPS) {
    const matched = group.some((term) => lower.includes(term.toLowerCase()));
    if (!matched) continue;
    for (const term of group) {
      for (const tok of tokenizeText(term)) {
        if (!weights.has(tok)) {
          weights.set(tok, 0.5);
        }
      }
    }
  }
  return weights;
}
