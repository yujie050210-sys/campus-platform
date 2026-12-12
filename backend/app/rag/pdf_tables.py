"""Ruled PDF tables and conservative running-header/footer removal."""
from __future__ import annotations

from collections import defaultdict
import re

PDF_TABLE_SETTINGS = {
    "vertical_strategy": "lines", "horizontal_strategy": "lines",
    "snap_tolerance": 3, "join_tolerance": 3, "edge_min_length": 10,
    "intersection_tolerance": 3,
}
_PAGE_NUMBER = re.compile(r"^(?:第\s*\d+\s*页(?:\s*/\s*共?\s*\d+\s*页?)?|[-—–]?\s*\d+\s*[-—–]?|\d+\s*/\s*\d+)$")


def clean_cell(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().replace("|", r"\|")


def markdown_table(rows: list[list], *, trim_empty: bool = False) -> tuple[str, int, int]:
    values = [[clean_cell(cell) for cell in row] for row in rows]
    cols = max((len(row) for row in values), default=0)
    values = [row + [""] * (cols - len(row)) for row in values]
    if trim_empty:
        values = [row for row in values if any(row)]
        keep = [i for i in range(cols) if any(row[i] for row in values)]
        values = [[row[i] for i in keep] for row in values]
        cols = len(keep)
    if not values or not any(any(row) for row in values):
        return "", 0, 0
    render = lambda row: "| " + " | ".join(row) + " |"
    lines = [render(values[0]), render(["---"] * cols)]
    lines.extend(render(row) for row in values[1:])
    return "\n".join(lines), len(values), cols


def _inside(obj, bbox):
    x = (obj.get("x0", 0) + obj.get("x1", 0)) / 2
    y = (obj.get("top", 0) + obj.get("bottom", 0)) / 2
    return bbox[0] <= x <= bbox[2] and bbox[1] <= y <= bbox[3]


def page_blocks(page) -> list[dict]:
    blocks = []
    if page.lines or page.rects:
        for table in page.find_tables(PDF_TABLE_SETTINGS):
            text, rows, cols = markdown_table(table.extract(), trim_empty=True)
            # At least two nonempty cells, excluding the markdown separator.
            if rows < 2 or cols < 2 or sum(bool(clean_cell(c)) for row in table.extract() for c in row) < 2:
                continue
            blocks.append({"text": text, "bbox": table.bbox, "type": "table", "rows": rows, "cols": cols})
    boxes = [block["bbox"] for block in blocks]
    prose = page.filter(lambda obj: not any(_inside(obj, box) for box in boxes))
    for line in prose.extract_text_lines(return_chars=False):
        if line["text"].strip():
            blocks.append({"text": line["text"].strip(), "bbox": (line["x0"], line["top"], line["x1"], line["bottom"]), "type": "page"})
    return sorted(blocks, key=lambda b: (b["bbox"][1], b["bbox"][0]))


def strip_running_bands(pages: list[dict]) -> None:
    if len(pages) < 3:
        return
    candidates = []
    for n, page in enumerate(pages):
        height = page["height"]
        for band in ("header", "footer"):
            items = [(i, b) for i, b in enumerate(page["blocks"]) if b["type"] == "page" and
                     (b["bbox"][3] <= .12 * height if band == "header" else b["bbox"][1] >= .88 * height)]
            for i, block in (items[:2] if band == "header" else items[-2:]):
                normalized = re.sub(r"\d+", "#", re.sub(r"\s+", " ", block["text"]).strip())
                candidates.append((n, i, band, normalized, block["bbox"][1] / height, bool(_PAGE_NUMBER.fullmatch(block["text"]))))
    groups = defaultdict(list)
    for item in candidates:
        groups[(item[2], item[3])].append(item)
    remove = set()
    for items in groups.values():
        for item in items:
            matches = [v for v in items if abs(item[4] - v[4]) <= .02]
            count = len({v[0] for v in matches})
            if count >= 3 and (count / len(pages) >= .6 or item[2] == "footer" and item[5]):
                remove.update((v[0], v[1]) for v in matches)
    # Pure page numbers may change digit layout across pages; group separately.
    numbers = [v for v in candidates if v[2] == "footer" and v[5]]
    if len({v[0] for v in numbers}) >= 3:
        remove.update((v[0], v[1]) for v in numbers)
    for n, page in enumerate(pages):
        page["blocks"] = [b for i, b in enumerate(page["blocks"]) if (n, i) not in remove]
