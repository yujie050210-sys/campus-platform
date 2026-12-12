export type WikiInlineNode =
  | { type: "text"; text: string }
  | { type: "strong"; text: string }
  | { type: "em"; text: string }
  | { type: "code"; text: string }
  | { type: "backlink"; slug: string; label: string }
  | { type: "page_ref"; page: number; label: string };

export type WikiBlockNode =
  | { type: "heading"; level: 1 | 2 | 3; inlines: WikiInlineNode[] }
  | { type: "paragraph"; inlines: WikiInlineNode[] }
  | { type: "ul"; items: WikiInlineNode[][] }
  | { type: "ol"; items: WikiInlineNode[][] }
  | { type: "blockquote"; inlines: WikiInlineNode[] }
  | { type: "code"; language: string; code: string }
  | { type: "table"; headers: WikiInlineNode[][]; rows: WikiInlineNode[][][] };

const INLINE_PATTERN =
  /!\[([^\]]*)\]\([^)]*\)|\[([^\]]+)\]\(([^)]*)\)|\[\[([^\]|]+)(?:\|([^\]]+))?\]\]|\[[pP]\.(\d+)\]|`([^`\n]+)`|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*/g;

function sanitizePlainSegment(raw: string): string {
  // 零 HTML 解释：Vue 模板纯文本插值自动转义，此处仅剥离危险控制字符
  return raw.replace(/\u0000/g, "");
}

export function parseWikiInlines(raw: string): WikiInlineNode[] {
  const text = sanitizePlainSegment(raw);
  if (!text) return [];

  const nodes: WikiInlineNode[] = [];
  let cursor = 0;
  let match: RegExpExecArray | null;
  INLINE_PATTERN.lastIndex = 0;

  while ((match = INLINE_PATTERN.exec(text)) !== null) {
    if (match.index > cursor) {
      nodes.push({ type: "text", text: text.slice(cursor, match.index) });
    }

    if (match[1] !== undefined) {
      // 严禁自动加载外部图片：将 Markdown 图片降级为安全纯文本占位
      const alt = match[1].trim();
      nodes.push({ type: "text", text: alt ? `[图片已拦截：${alt}]` : "[图片已拦截]" });
    } else if (match[2] !== undefined && match[3] !== undefined) {
      // 普通 Markdown 外链不渲染可执行链接，保留可读文本
      nodes.push({ type: "text", text: match[2].trim() || match[3].trim() });
    } else if (match[4] !== undefined) {
      const slug = match[4].trim();
      const label = (match[5] ?? slug).trim();
      if (slug) {
        nodes.push({ type: "backlink", slug, label });
      }
    } else if (match[6] !== undefined) {
      const page = Number(match[6]);
      if (Number.isInteger(page) && page >= 1) {
        nodes.push({ type: "page_ref", page, label: `p.${page}` });
      } else {
        nodes.push({ type: "text", text: match[0] });
      }
    } else if (match[7] !== undefined) {
      nodes.push({ type: "code", text: match[7] });
    } else if (match[8] !== undefined) {
      nodes.push({ type: "strong", text: match[8] });
    } else if (match[9] !== undefined) {
      nodes.push({ type: "em", text: match[9] });
    }

    cursor = match.index + match[0].length;
  }

  if (cursor < text.length) {
    nodes.push({ type: "text", text: text.slice(cursor) });
  }
  return nodes;
}

function splitTableRow(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  return trimmed.split("|").map((cell) => cell.trim());
}

function isTableSeparator(line: string): boolean {
  const trimmed = line.trim();
  if (!trimmed.includes("|")) return false;
  const cells = splitTableRow(trimmed);
  return cells.length > 0 && cells.every((c) => /^:?-{3,}:?$/.test(c));
}

export function parseWikiMarkdown(markdown: string): WikiBlockNode[] {
  const lines = (markdown || "").replace(/\r\n?/g, "\n").split("\n");
  const blocks: WikiBlockNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Fenced code block
    const fenceMatch = /^```([a-zA-Z0-9_-]*)\s*$/.exec(trimmed);
    if (fenceMatch) {
      const language = fenceMatch[1] || "";
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !/^```\s*$/.test(lines[i].trim())) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      blocks.push({ type: "code", language, code: codeLines.join("\n") });
      continue;
    }

    // Headings h1-h3 (h4+ collapsed to h3 for clean semantic hierarchy)
    const headingMatch = /^(#{1,6})\s+(.+)$/.exec(trimmed);
    if (headingMatch) {
      const level = Math.min(3, headingMatch[1].length) as 1 | 2 | 3;
      blocks.push({ type: "heading", level, inlines: parseWikiInlines(headingMatch[2].trim()) });
      i += 1;
      continue;
    }

    // Blockquote
    if (trimmed.startsWith(">")) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i += 1;
      }
      blocks.push({ type: "blockquote", inlines: parseWikiInlines(quoteLines.join(" ")) });
      continue;
    }

    // Table
    if (
      trimmed.includes("|") &&
      i + 1 < lines.length &&
      isTableSeparator(lines[i + 1])
    ) {
      const headers = splitTableRow(trimmed).map((cell) => parseWikiInlines(cell));
      i += 2;
      const rows: WikiInlineNode[][][] = [];
      while (i < lines.length) {
        const rowLine = lines[i].trim();
        if (!rowLine || !rowLine.includes("|")) break;
        const cells = splitTableRow(rowLine).map((cell) => parseWikiInlines(cell));
        rows.push(cells);
        i += 1;
      }
      blocks.push({ type: "table", headers, rows });
      continue;
    }

    // Unordered list
    if (/^[-*+]\s+/.test(trimmed)) {
      const items: WikiInlineNode[][] = [];
      while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
        items.push(parseWikiInlines(lines[i].trim().replace(/^[-*+]\s+/, "")));
        i += 1;
      }
      blocks.push({ type: "ul", items });
      continue;
    }

    // Ordered list
    if (/^\d+\.\s+/.test(trimmed)) {
      const items: WikiInlineNode[][] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(parseWikiInlines(lines[i].trim().replace(/^\d+\.\s+/, "")));
        i += 1;
      }
      blocks.push({ type: "ol", items });
      continue;
    }

    // Paragraph (collect consecutive plain lines)
    const paraLines: string[] = [trimmed];
    i += 1;
    while (i < lines.length) {
      const next = lines[i].trim();
      if (
        !next ||
        /^```/.test(next) ||
        /^#{1,6}\s+/.test(next) ||
        next.startsWith(">") ||
        /^[-*+]\s+/.test(next) ||
        /^\d+\.\s+/.test(next) ||
        (next.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
      ) {
        break;
      }
      paraLines.push(next);
      i += 1;
    }
    blocks.push({ type: "paragraph", inlines: parseWikiInlines(paraLines.join(" ")) });
  }

  return blocks;
}

/** 从 Markdown 正文中自动提取 [[slug]] 双向链接列表（去重，最多 64 项）。 */
export function extractBacklinkSlugs(markdown: string): string[] {
  const seen = new Set<string>();
  const re = /\[\[([^\]|]+)(?:\|[^\]]+)?\]\]/g;
  let match: RegExpExecArray | null;
  while ((match = re.exec(markdown || "")) !== null) {
    const slug = match[1].trim();
    if (slug) {
      seen.add(slug);
      if (seen.size >= 64) break;
    }
  }
  return Array.from(seen);
}
