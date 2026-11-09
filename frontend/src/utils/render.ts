export type Part = { type: "text"; text: string } | { type: "cite"; no: number };

export type Block =
  | { kind: "paragraph"; parts: Part[] }
  | { kind: "list"; items: Part[][] }
  | { kind: "heading"; parts: Part[] };

const CITE_RE = /\[(\d+)\]/g;

export function splitCitations(text: string): Part[] {
  const parts: Part[] = [];
  let cursor = 0;
  let match: RegExpExecArray | null;
  CITE_RE.lastIndex = 0;
  while ((match = CITE_RE.exec(text)) !== null) {
    if (match.index > cursor) {
      parts.push({ type: "text", text: text.slice(cursor, match.index) });
    }
    parts.push({ type: "cite", no: Number(match[1]) });
    cursor = match.index + match[0].length;
  }
  if (cursor < text.length) {
    parts.push({ type: "text", text: text.slice(cursor) });
  }
  return parts;
}

export function renderBlocks(content: string): Block[] {
  const blocks: Block[] = [];
  const lines = (content || "").split("\n");
  let listBuffer: Part[][] = [];

  const flushList = () => {
    if (listBuffer.length) {
      blocks.push({ kind: "list", items: listBuffer });
      listBuffer = [];
    }
  };

  for (const raw of lines) {
    const line = raw.trim();
    if (!line) {
      flushList();
      continue;
    }
    if (line.startsWith("- ") || line.startsWith("• ")) {
      listBuffer.push(splitCitations(line.slice(2)));
      continue;
    }
    flushList();
    if (/^#{1,3}\s/.test(line)) {
      blocks.push({ kind: "heading", parts: splitCitations(line.replace(/^#{1,3}\s/, "")) });
    } else {
      blocks.push({ kind: "paragraph", parts: splitCitations(line) });
    }
  }
  flushList();
  return blocks;
}
