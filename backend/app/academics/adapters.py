"""B08-B1 P1 行式布局适配：CSV/TSV、XLSX、PDF TAB 合成语法。

只做“单元格 → canonical raw record”的语法转换；长度/范围/term 等 DTO 校验统一由
``schemas`` 完成。任何超预算都显式报错，不静默截断或丢行。
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from datetime import date, datetime, time
from typing import Any, Iterable, Iterator

from app.core.errors import AppError

MAX_SHEETS = 10
MAX_ROWS = 5000
MAX_COLUMNS = 64
MAX_CELL_CHARS = 1000
MAX_CELLS = 50000

_ALIASES: dict[str, tuple[str, ...]] = {
    "course_name": ("课程名称", "课程", "课程名", "Course Name", "Course"),
    "weekday": ("星期", "星期几", "Weekday", "Day"),
    "section": ("节次", "节", "上课节次", "Section"),
    "weeks": ("周次", "上课周次", "Weeks"),
    "teacher": ("教师", "任课教师", "Teacher"),
    "location": ("上课地点", "教室", "地点", "Location"),
    "campus": ("校区", "上课校区"),
    "score": ("成绩", "考试成绩", "总评成绩", "Score", "Grade"),
    "credit": ("学分", "获得学分", "Credit", "Credits"),
    "term": ("学年学期", "学期", "学期名称", "Term"),
    "course_kind": ("课程性质", "课程类别", "Course Kind"),
    "gpa": ("绩点", "GPA"),
}

_SCHEDULE_FIELDS = ("course_name", "weekday", "section", "weeks", "teacher", "location", "campus")
_GRADE_FIELDS = ("course_name", "score", "credit", "term", "course_kind", "gpa")

_WEEKDAY_MAP = {
    "星期一": 1,
    "周一": 1,
    "星期二": 2,
    "周二": 2,
    "星期三": 3,
    "周三": 3,
    "星期四": 4,
    "周四": 4,
    "星期五": 5,
    "周五": 5,
    "星期六": 6,
    "周六": 6,
    "星期日": 7,
    "周日": 7,
}
_SECTION_RE = re.compile(r"^(\d{1,2})(?:\s*-\s*(\d{1,2}))?$")
_WEEKS_SEGMENT_RE = re.compile(r"^(\d{1,2})(?:\s*-\s*(\d{1,2}))?(?:\s*\((单|双)\))?$")
_PDF_HEADER_FIELDS = ("course_name", "score", "credit", "term")


def _invalid(code: str, message: str, detail: dict[str, Any] | None = None) -> AppError:
    return AppError(code, message, 422, detail)


def _norm_key(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value)
    return " ".join(normalized.split()).casefold()


_ALIAS_LOOKUP = {
    _norm_key(alias): canonical
    for canonical, aliases in _ALIASES.items()
    for alias in aliases
}


def _canonical_header(cell: str) -> str | None:
    return _ALIAS_LOOKUP.get(_norm_key(cell))


def _field_alias_map(kind: str) -> dict[str, str]:
    fields = _SCHEDULE_FIELDS if kind == "schedule" else _GRADE_FIELDS
    return {_norm_key(alias): field for field in fields for alias in _ALIASES[field]}


def _require_fields(kind: str, mapping: dict[str, int]) -> None:
    required = ("course_name", "weekday", "section", "weeks") if kind == "schedule" else ("course_name", "score")
    missing = [field for field in required if field not in mapping]
    if missing:
        raise _invalid("MISSING_FIELD", "缺少必需列", {"fields": missing})


def _map_header(cells: list[str], kind: str) -> dict[str, int]:
    lookup = _field_alias_map(kind)
    mapping: dict[str, int] = {}
    unmapped: list[str] = []
    for index, cell in enumerate(cells):
        field = lookup.get(_norm_key(cell))
        if field is None:
            unmapped.append(cell)
            continue
        if field in mapping:
            raise _invalid("DUPLICATE_COLUMN", "表头包含重复语义列", {"field": field})
        mapping[field] = index
    if unmapped:
        raise _invalid("UNMAPPED_COLUMN", "表头包含未识别列，请人工映射或使用平台模板", {"columns": unmapped})
    _require_fields(kind, mapping)
    return mapping


def _check_column_budget(header: list[str]) -> None:
    if len(header) < 2:
        raise _invalid("TOO_FEW_COLUMNS", "列数少于 2")
    if len(header) > MAX_COLUMNS:
        raise _invalid("TOO_MANY_COLUMNS", "列数超过 64")


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, float):
        text = str(int(value)) if value.is_integer() else format(value, ".15g")
    elif isinstance(value, (datetime, date, time)):
        text = value.isoformat()
    else:
        text = str(value)
    if len(text) > MAX_CELL_CHARS:
        raise _invalid("CELL_TOO_LONG", "单元格超过 1000 字符")
    return text


def _row_texts(cells: Iterable[Any]) -> list[str]:
    return [_cell_text(cell) for cell in cells]


def _trim_trailing_empty(cells: list[str]) -> list[str]:
    end = len(cells)
    while end and cells[end - 1] == "":
        end -= 1
    return cells[:end]


def _non_empty(cells: list[str]) -> bool:
    return any(cell != "" for cell in cells)


def parse_weekday(raw: str) -> int:
    text = unicodedata.normalize("NFKC", raw).strip()
    if text in {str(value) for value in range(1, 8)}:
        return int(text)
    if text in _WEEKDAY_MAP:
        return _WEEKDAY_MAP[text]
    raise _invalid("INVALID_LAYOUT", "星期格式不合法", {"field": "weekday"})


def parse_section(raw: str) -> tuple[int, int]:
    text = unicodedata.normalize("NFKC", raw).strip()
    match = _SECTION_RE.fullmatch(text)
    if not match:
        raise _invalid("INVALID_LAYOUT", "节次格式不合法", {"field": "section"})
    start = int(match.group(1))
    end = int(match.group(2) or start)
    if not (1 <= start <= 16 and 1 <= end <= 16) or end < start:
        raise _invalid("INVALID_LAYOUT", "节次超出 1..16 或起止倒置", {"field": "section"})
    return start, end


def parse_weeks(raw: str) -> list[int]:
    text = unicodedata.normalize("NFKC", raw).strip()
    if not text:
        raise _invalid("INVALID_LAYOUT", "周次不能为空", {"field": "weeks"})
    values: set[int] = set()
    for segment in text.split(","):
        segment = segment.strip()
        match = _WEEKS_SEGMENT_RE.fullmatch(segment)
        if not match:
            raise _invalid("INVALID_LAYOUT", "周次格式不合法", {"field": "weeks"})
        start = int(match.group(1))
        end = int(match.group(2) or start)
        parity = match.group(3)
        if not (1 <= start <= 30 and 1 <= end <= 30) or end < start:
            raise _invalid("INVALID_LAYOUT", "周次超出 1..30 或起止倒置", {"field": "weeks"})
        for value in range(start, end + 1):
            if parity == "单" and value % 2 == 0:
                continue
            if parity == "双" and value % 2 == 1:
                continue
            values.add(value)
    if not values:
        raise _invalid("INVALID_LAYOUT", "周次过滤后为空", {"field": "weeks"})
    return sorted(values)


def _schedule_record(cells: list[str], mapping: dict[str, int], term: str) -> dict[str, Any]:
    start, end = parse_section(cells[mapping["section"]])
    return {
        "course_name": cells[mapping["course_name"]],
        "teacher": cells[mapping["teacher"]] or None if "teacher" in mapping else None,
        "location": cells[mapping["location"]] or None if "location" in mapping else None,
        "campus": cells[mapping["campus"]] or None if "campus" in mapping else None,
        "weekday": parse_weekday(cells[mapping["weekday"]]),
        "section_start": start,
        "section_end": end,
        "weeks": parse_weeks(cells[mapping["weeks"]]),
        "term": term,
    }


def _grade_record(cells: list[str], mapping: dict[str, int], envelope_term: str) -> dict[str, Any]:
    row_term = cells[mapping["term"]].strip() if "term" in mapping else ""
    return {
        "course_name": cells[mapping["course_name"]],
        "course_kind": cells[mapping["course_kind"]] or None if "course_kind" in mapping else None,
        "credit": cells[mapping["credit"]] if "credit" in mapping and cells[mapping["credit"]] != "" else None,
        "score_raw": cells[mapping["score"]],
        "gpa": cells[mapping["gpa"]] if "gpa" in mapping and cells[mapping["gpa"]] != "" else None,
        "attempt_key": "default",
        "term": row_term or envelope_term,
    }


def _emit_row(
    kind: str,
    cells: list[str],
    mapping: dict[str, int],
    term: str,
    *,
    row_ref: str,
    total_cells: int,
) -> tuple[dict[str, Any], int]:
    width = len(cells)
    header_width = max(mapping.values()) + 1
    if width > header_width:
        raise _invalid("ROW_WIDTH_MISMATCH", "数据行列数多于表头", {"row": row_ref})
    if width < header_width:
        cells = cells + [""] * (header_width - width)
    if kind == "schedule":
        record = _schedule_record(cells, mapping, term)
    else:
        record = _grade_record(cells, mapping, term)
    non_empty = sum(1 for cell in cells if cell != "")
    total_cells += non_empty
    if total_cells > MAX_CELLS:
        raise _invalid("TOO_MANY_CELLS", "非空单元格总数超过 50000")
    return record, total_cells


def _consume_rows(
    rows: Iterator[list[str]],
    *,
    kind: str,
    term: str,
    source: str,
    warnings: list[str],
) -> list[tuple[dict[str, Any], str]]:
    buffered: list[list[str]] = []
    header: list[str] | None = None
    for row in rows:
        buffered.append(row)
        if _non_empty(row):
            header = row
            break
        if len(buffered) >= 10:
            break
    if header is None:
        raise _invalid("INVALID_LAYOUT", "前 10 行内没有表头")
    _check_column_budget(header)
    mapping = _map_header(header, kind)

    records: list[tuple[dict[str, Any], str]] = []
    total_cells = 0
    blank_rows = 0
    consumed = len(buffered)
    for row in rows:
        consumed += 1
        if consumed > MAX_ROWS:
            raise _invalid("TOO_MANY_ROWS", "单表行数超过 5000")
        # 冻结 §6.4：列 2..64，按分隔符计数并包含行尾空列；不得因裁剪空尾而漏判。
        if len(row) > MAX_COLUMNS:
            raise _invalid("TOO_MANY_COLUMNS", "列数超过 64", {"row": f"{source}:row:{consumed}"})
        cells = _trim_trailing_empty(row)
        if not _non_empty(cells):
            blank_rows += 1
            continue
        row_ref = f"{source}:row:{consumed}"
        record, total_cells = _emit_row(kind, cells, mapping, term, row_ref=row_ref, total_cells=total_cells)
        records.append((record, row_ref))
    if consumed > MAX_ROWS:
        raise _invalid("TOO_MANY_ROWS", "单表行数超过 5000")
    if not records:
        raise _invalid("NO_DATA_ROWS", "没有可导入的数据行")
    if blank_rows:
        warnings.append(f"{source}: 跳过空行 {blank_rows} 行")
    return records


def parse_delimited(text: str, *, kind: str, term: str, delimiter: str) -> tuple[list[tuple[dict[str, Any], str]], list[str]]:
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    warnings: list[str] = []
    try:
        rows = ([str(cell) for cell in row] for row in reader)
        records = _consume_rows(rows, kind=kind, term=term, source="text", warnings=warnings)
    except csv.Error as exc:
        raise _invalid("INVALID_LAYOUT", "CSV/TSV 行格式不合法") from exc
    return records, warnings


def _iter_sheet_rows(sheet: Any) -> Iterator[list[str]]:
    for row in sheet.iter_rows(values_only=True):
        yield _row_texts(row)


def parse_xlsx(data: bytes, *, kind: str, term: str) -> tuple[list[tuple[dict[str, Any], str]], list[str]]:
    import openpyxl

    try:
        workbook = openpyxl.load_workbook(
            io.BytesIO(data), read_only=True, data_only=True, keep_links=False
        )
    except Exception as exc:  # pragma: no cover - 守卫已先验容器
        raise _invalid("INVALID_XLSX", "XLSX 无法读取") from exc
    warnings: list[str] = []
    records: list[tuple[dict[str, Any], str]] = []
    try:
        sheets = list(workbook.worksheets)
        if len(sheets) > MAX_SHEETS:
            raise _invalid("TOO_MANY_SHEETS", "工作表数量超过 10")
        total_cells = 0
        for sheet in sheets:
            rows = _iter_sheet_rows(sheet)
            buffered: list[list[str]] = []
            header: list[str] | None = None
            for row in rows:
                buffered.append(row)
                if _non_empty(row):
                    header = row
                    break
                if len(buffered) >= 10:
                    break
            if header is None:
                # 冻结 §6.5：表头必须是前 10 行内首个非空行。若前 10 行全空、
                # 后面仍有非空行，说明表头已越界，必须明确报错而不是静默丢表。
                for index, row in enumerate(rows, start=len(buffered) + 1):
                    if index > MAX_ROWS:
                        # 冻结 §6.4：单表行数超过 5000 必须明确报错。若此处只
                        # break 后 continue，第二个无表头工作表会被静默丢弃。
                        raise _invalid(
                            "TOO_MANY_ROWS",
                            "单表行数超过 5000",
                            {"sheet": sheet.title},
                        )
                    if _non_empty(row):
                        raise _invalid(
                            "INVALID_LAYOUT",
                            "工作表首个非空行必须在前 10 行内",
                            {"sheet": sheet.title},
                        )
                continue
            _check_column_budget(header)
            mapping = _map_header(header, kind)
            consumed = len(buffered)
            blank_rows = 0
            for row in rows:
                consumed += 1
                if consumed > MAX_ROWS:
                    raise _invalid("TOO_MANY_ROWS", "单表行数超过 5000", {"sheet": sheet.title})
                # 与 CSV/TSV 同口径：原始行宽含尾部空列，先判 64 列上限再裁剪。
                if len(row) > MAX_COLUMNS:
                    raise _invalid(
                        "TOO_MANY_COLUMNS",
                        "列数超过 64",
                        {"sheet": sheet.title, "row": consumed},
                    )
                cells = _trim_trailing_empty(row)
                if not _non_empty(cells):
                    blank_rows += 1
                    continue
                row_ref = f"sheet:{sheet.title}!row:{consumed}"
                record, total_cells = _emit_row(
                    kind, cells, mapping, term, row_ref=row_ref, total_cells=total_cells
                )
                records.append((record, row_ref))
            if consumed > MAX_ROWS:
                raise _invalid("TOO_MANY_ROWS", "单表行数超过 5000", {"sheet": sheet.title})
            if blank_rows:
                warnings.append(f"sheet:{sheet.title}: 跳过空行 {blank_rows} 行")
        if not records:
            raise _invalid("NO_DATA_ROWS", "没有可导入的数据行")
    finally:
        workbook.close()
    return records, warnings


def _pdf_header(cells: list[str]) -> tuple[tuple[str, ...], list[int]]:
    if len(cells) != 4:
        raise _invalid("PDF_HEADER_MISMATCH", "PDF 表头必须恰为 4 列")
    fields: list[str] = []
    for cell in cells:
        field = _canonical_header(cell)
        if field not in _PDF_HEADER_FIELDS:
            raise _invalid("PDF_HEADER_MISMATCH", "PDF 表头列不在 P1 白名单")
        fields.append(field)
    if tuple(fields) != _PDF_HEADER_FIELDS:
        raise _invalid("PDF_HEADER_MISMATCH", "PDF 表头顺序必须为 课程名称/成绩/学分/学年学期")
    return tuple(_norm_key(cell) for cell in cells), [0, 1, 2, 3]


def parse_pdf_text(text: str, *, term: str) -> tuple[list[tuple[dict[str, Any], str]], list[str]]:
    raw_lines = [line for line in text.splitlines() if line.strip()]
    if not raw_lines:
        raise _invalid("INSUFFICIENT_EXTRACTABLE_TEXT", "PDF 可提取文字不足")
    header_cells = raw_lines[0].split("\t")
    header_key, indexes = _pdf_header(header_cells)
    records: list[tuple[dict[str, Any], str]] = []
    warnings: list[str] = []
    skipped_headers = 0
    for line_no, line in enumerate(raw_lines[1:], start=2):
        cells = line.split("\t")
        if tuple(_norm_key(cell) for cell in cells) == header_key:
            skipped_headers += 1
            continue
        if len(cells) < 4:
            raise _invalid("PDF_ROW_COLUMN_MISMATCH", "PDF 数据行列数少于 4", {"line": line_no})
        if len(cells) > 4:
            raise _invalid("PDF_FIELD_DELIMITER_CONFLICT", "PDF 数据行列数多于 4", {"line": line_no})
        if len(records) >= MAX_ROWS:
            raise _invalid("TOO_MANY_ROWS", "PDF 数据行超过 5000")
        course_name, score, credit, row_term = cells
        record = {
            "course_name": course_name,
            "course_kind": None,
            "credit": credit if credit != "" else None,
            "score_raw": score,
            "gpa": None,
            "attempt_key": "default",
            "term": row_term.strip() or term,
        }
        records.append((record, f"pdf:line:{line_no}"))
    if not records:
        raise _invalid("NO_DATA_ROWS", "PDF 没有可导入的数据行")
    if skipped_headers:
        warnings.append(f"PDF: 跳过重复表头 {skipped_headers} 行")
    return records, warnings


def records_from_json(records: list[Any]) -> tuple[list[tuple[dict[str, Any], str]], list[str]]:
    wrapped: list[tuple[dict[str, Any], str]] = []
    for index, item in enumerate(records):
        if not isinstance(item, dict):
            raise _invalid("TYPE_MISMATCH", "records 元素必须是对象", {"index": index})
        wrapped.append((item, f"records[{index}]"))
    return wrapped, []


# B09-1: explicit grid layout.  The B08 table adapters above remain unchanged.
_GRID_SECTION_RE = re.compile(r"^([0-9]+)(?:-([0-9]+))?$")
_GRID_SECTION_SHAPE = re.compile(r"[0-9一二三四五六七八九十第节周\-–—−~至到、,.]")
_GRID_WEEK_SEGMENT = re.compile(r"^([0-9]+)(?:\s*-\s*([0-9]+))?(?:\s*\((单|双)(?:周)?\))?$")
_GRID_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _grid_norm(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip()


def _grid_section(value: str) -> tuple[int, int] | None:
    match = _GRID_SECTION_RE.fullmatch(_grid_norm(value))
    if match:
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) is not None else start
        if 1 <= start <= end <= 16 and (match.group(2) is None or start < end):
            return start, end
    return None


def _grid_weeks(raw: str) -> list[int]:
    text = _grid_norm(raw)
    if any(token in text for token in ("调休", "放假", "停课")):
        raise _invalid("WEEK_PARSE_UNSUPPORTED", "不支持调休/放假/停课周次语法")
    if text.endswith("周"):
        text = text[:-1].strip()
    weeks: set[int] = set()
    for segment in text.split(","):
        match = _GRID_WEEK_SEGMENT.fullmatch(segment.strip())
        if match is None:
            raise _invalid("WEEK_PARSE_FAILED", "周次必须是整数或闭区间的逗号列表")
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) is not None else start
        if not 1 <= start <= end <= 30:
            raise _invalid("WEEK_PARSE_FAILED", "周次必须在 1..30 内且不得倒置")
        parity = match.group(3)
        weeks.update(
            value for value in range(start, end + 1)
            if parity is None or (parity == "单" and value % 2 == 1)
            or (parity == "双" and value % 2 == 0)
        )
    if not weeks:
        raise _invalid("WEEK_PARSE_FAILED", "周次过滤后为空")
    return sorted(weeks)


def _grid_label(segment: str) -> tuple[str, str] | None:
    # Normalize only for recognition; extract the value from the original string.
    match = re.match(r"^(教师|地点|周次|校区)\s*:", _grid_norm(segment))
    if match is None:
        return None
    for index, char in enumerate(segment):
        if unicodedata.normalize("NFKC", char) == ":":
            return match.group(1), segment[index + 1:]
    return None


def _grid_cell(raw: str) -> dict[str, Any]:
    segments = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not segments[0].strip():
        raise _invalid("VALIDATION_ERROR", "首段必须为课程名")
    labels = [_grid_label(segment) for segment in segments[1:]]
    if any(label is not None for label in labels[:3]):
        blocks: list[dict[str, str]] = []
        current: dict[str, str] = {"course_name": segments[0]}
        for index, (segment, label) in enumerate(zip(segments[1:], labels), 1):
            if label is not None:
                key, value = label
                if key in current:
                    raise _invalid("VALIDATION_ERROR", "同一标签只能出现一次")
                current[key] = value
            elif not segment.strip():
                if any(part.strip() for part in segments[index + 1:]):
                    raise _invalid("VALIDATION_ERROR", "标签格式不得混入空占位槽")
                continue
            elif "周次" in current:
                _grid_weeks(current["周次"])
                blocks.append(current)
                if len(blocks) >= 2:
                    raise _invalid("GRID_CELL_MULTI_COURSE", "单元格含有多门课程")
                current = {"course_name": segment}
            else:
                raise _invalid("VALIDATION_ERROR", "单元格不得混用标签与固定槽位")
        if blocks and "周次" not in current:
            raise _invalid("VALIDATION_ERROR", "标签块之后含有多余内容")
        weeks = _grid_weeks(current.get("周次", ""))
        if blocks:
            raise _invalid("GRID_CELL_MULTI_COURSE", "单元格含有多门课程")
        return {
            "course_name": current["course_name"], "weeks": weeks,
            "teacher": current.get("教师") or None,
            "location": current.get("地点") or None,
            "campus": current.get("校区") or None,
        }

    # Validate the first four positions before examining any additional block.
    first = segments[:4] + [""] * max(0, 4 - len(segments))
    weeks = _grid_weeks(first[3])
    extra = segments[4:]
    if any(label is not None for label in labels[3:]):
        raise _invalid("VALIDATION_ERROR", "固定槽位不得混用标签")
    if any(segment.strip() for segment in extra):
        complete = len(extra) == 4 and bool(extra[0].strip())
        if complete:
            try:
                _grid_weeks(extra[3])
            except AppError:
                complete = False
        if complete:
            raise _invalid("GRID_CELL_MULTI_COURSE", "单元格含有多门课程")
        raise _invalid("VALIDATION_ERROR", "固定槽位之后含有多余内容")
    return {
        "course_name": first[0], "teacher": first[1] or None,
        "location": first[2] or None, "weeks": weeks,
        "campus": None,
    }


def _grid_rows_budget(rows: list[list[str]], total: int) -> int:
    if len(rows) > MAX_ROWS:
        raise _invalid("TOO_MANY_ROWS", "单表行数超过 5000")
    for row in rows:
        if len(row) > MAX_COLUMNS:
            raise _invalid("TOO_MANY_COLUMNS", "列数超过 64")
        for cell in row:
            if len(cell) > MAX_CELL_CHARS:
                raise _invalid("CELL_TOO_LONG", "单元格超过 1000 字符")
            if cell.strip():
                total += 1
                if total > MAX_CELLS:
                    raise _invalid("TOO_MANY_CELLS", "非空单元格总数超过 50000")
    return total


def _grid_consume(
    rows: list[list[str]], *, term: str, source: str,
    merges: list[tuple[int, int, int, int]], warnings: list[str],
) -> list[tuple[dict[str, Any], str]]:
    header_row = next((index for index, row in enumerate(rows, 1) if any(c.strip() for c in row)), None)
    if header_row is None:
        if any(min_col != max_col for min_col, _min_row, max_col, _max_row in merges):
            raise _invalid("GRID_MERGE_CROSS_WEEKDAY", "不支持跨列合并")
        if merges:
            raise _invalid("VALIDATION_ERROR", "空表合并区没有合法表体归属")
        return []
    if header_row > 10:
        raise _invalid("VALIDATION_ERROR", "首个非空行必须在前 10 行内")
    # Column boundaries were checked for all sheets before any merge semantics.
    for min_col, min_row, max_col, max_row in merges:
        if min_col != max_col:
            raise _invalid("GRID_MERGE_CROSS_WEEKDAY", "不支持跨列合并")
    header = rows[header_row - 1] + [""] * 8
    if _grid_norm(header[0]) not in {"", "节次", "课程"} or any(
        _WEEKDAY_MAP.get(_grid_norm(header[index])) != index for index in range(1, 8)
    ):
        raise _invalid("VALIDATION_ERROR", "网格表头必须为节次与周一至周日")
    spans: dict[tuple[int, int], tuple[int, int]] = {}
    covered: set[tuple[int, int]] = set()
    occupied: set[tuple[int, int]] = set()
    for min_col, min_row, max_col, max_row in merges:
        if min_col < 2 or min_row <= header_row or max_row > len(rows):
            raise _invalid("VALIDATION_ERROR", "纵向合并必须完全位于 B..H 表体")
        sections = []
        for row_number in range(min_row, max_row + 1):
            coordinate = (row_number, min_col)
            if coordinate in occupied:
                raise _invalid("VALIDATION_ERROR", "合并区不得重叠")
            occupied.add(coordinate)
            section = _grid_section(rows[row_number - 1][0] if rows[row_number - 1] else "")
            if section is None or section[0] != section[1]:
                raise _invalid("VALIDATION_ERROR", "纵向合并只能覆盖连续单节号")
            sections.append(section[0])
            if row_number > min_row:
                covered.add(coordinate)
        if sections != list(range(sections[0], sections[0] + len(sections))):
            raise _invalid("VALIDATION_ERROR", "纵向合并节次不连续")
        spans[(min_row, min_col)] = (sections[0], sections[-1])
    records = []
    for row_number, raw_row in enumerate(rows[header_row:], header_row + 1):
        row = raw_row + [""] * 8
        a = row[0]
        has_course = any(cell.strip() for cell in row[1:8])
        if not a.strip() and not has_course:
            continue
        section = _grid_section(a)
        if section is None:
            text = _grid_norm(a)
            note = text.startswith(("备注", "说明", "注:", "注："))
            if a.strip() and not has_course and (note or _GRID_SECTION_SHAPE.search(text) is None):
                warnings.append(f"{source}:row:{row_number}: 跳过附注 {a}")
                continue
            raise _invalid("VALIDATION_ERROR", "节次非法、缺节次或行无归属")
        if not has_course:
            continue
        for column in range(2, 9):
            if (row_number, column) in covered or not row[column - 1].strip():
                continue
            record = _grid_cell(row[column - 1])
            start, end = spans.get((row_number, column), section)
            record.update(weekday=column - 1, section_start=start, section_end=end, term=term)
            records.append((record, f"{source}:row:{row_number}:col:{column}"))
    if not records:
        warnings.append(f"{source}: 合法表头但没有课项，跳过空模板")
    return records


def _grid_check_columns(
    rows: list[list[str]], merges: list[tuple[int, int, int, int]],
) -> None:
    if any(cell.strip() for row in rows for cell in row[8:]) or any(
        max_col >= 9 for _min_col, _min_row, max_col, _max_row in merges
    ):
        raise _invalid("VALIDATION_ERROR", "I 列起不得有内容或合并区端点")


def parse_grid_delimited(
    text: str, *, term: str, delimiter: str,
) -> tuple[list[tuple[dict[str, Any], str]], list[str]]:
    rows: list[list[str]] = []
    total = 0
    try:
        for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter):
            if len(rows) >= MAX_ROWS:
                raise _invalid("TOO_MANY_ROWS", "单表行数超过 5000")
            total = _grid_rows_budget([row], total)
            rows.append(row)
    except csv.Error as exc:
        raise _invalid("VALIDATION_ERROR", "CSV/TSV 网格格式非法") from exc
    _grid_check_columns(rows, [])
    warnings: list[str] = []
    records = _grid_consume(rows, term=term, source="text", merges=[], warnings=warnings)
    if not records:
        raise _invalid("NO_DATA_ROWS", "没有可导入的数据行")
    return records, warnings


def _grid_xlsx_budget(data: bytes) -> dict[str, dict[str, Any]]:
    """Scan actual XML coordinates before loading values; never trust dimension."""
    import zipfile
    from xml.etree import ElementTree as ET
    from openpyxl.utils.cell import coordinate_to_tuple, range_boundaries

    metadata: dict[str, dict[str, Any]] = {}
    material_cells = merge_count = expanded = 0
    materialized_total = hyperlink_count = hyperlink_expanded = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        import posixpath
        from openpyxl.cell.text import Text
        from openpyxl.reader.strings import read_string_table
        shared_strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            with archive.open("xl/sharedStrings.xml") as strings_stream:
                shared_strings = read_string_table(strings_stream)
        rel_ns = "{http://schemas.openxmlformats.org/package/2006/relationships}"
        doc_rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
        workbook_root = ET.fromstring(archive.read("xl/workbook.xml"))
        if workbook_root.tag != _GRID_NS + "workbook":
            raise _invalid("VALIDATION_ERROR", "工作簿命名空间不合法")
        if any(
            element.tag != _GRID_NS + "sheets"
            for element in workbook_root if element.tag.rsplit("}", 1)[-1] == "sheets"
        ):
            raise _invalid("VALIDATION_ERROR", "工作簿工作表容器命名空间不合法")
        sheet_containers = workbook_root.findall(_GRID_NS + "sheets")
        if len(sheet_containers) != 1 or any(
            child.tag != _GRID_NS + "sheet" for child in sheet_containers[0]
        ):
            raise _invalid("VALIDATION_ERROR", "工作簿工作表结构不合法")
        sheet_elements = list(sheet_containers[0])
        if len(sheet_elements) > MAX_SHEETS:
            raise _invalid("TOO_MANY_SHEETS", "工作表数量超过 10")
        relations = {
            element.get("Id"): element.get("Target", "")
            for element in ET.fromstring(archive.read("xl/_rels/workbook.xml.rels")).findall(rel_ns + "Relationship")
        }
        sheet_targets = []
        for element in sheet_elements:
            target = relations[element.get(doc_rel_ns + "id")]
            sheet_targets.append(target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target)))
        if len(set(sheet_targets)) != len(sheet_targets):
            raise _invalid("VALIDATION_ERROR", "工作表不能重复引用同一数据部件")
        names = [name for name in archive.namelist() if re.fullmatch(r"xl/worksheets/sheet[1-9][0-9]*\.xml", name)]
        if len(names) > MAX_SHEETS:
            raise _invalid("TOO_MANY_SHEETS", "工作表数量超过 10")
        for name in names:
            merges = []
            hyperlinks = []
            cells = set()
            missing_cache = set()
            max_row = max_col = current_row = current_col = 0
            stack: list[str] = []
            children = {
                _GRID_NS + "sheetData": _GRID_NS + "row",
                _GRID_NS + "row": _GRID_NS + "c",
                _GRID_NS + "mergeCells": _GRID_NS + "mergeCell",
                _GRID_NS + "hyperlinks": _GRID_NS + "hyperlink",
            }
            parents = {
                "sheetData": "worksheet", "row": "sheetData", "c": "row",
                "mergeCells": "worksheet", "mergeCell": "mergeCells",
                "hyperlinks": "worksheet", "hyperlink": "hyperlinks",
            }
            with archive.open(name) as stream:
                for event, element in ET.iterparse(stream, events=("start", "end")):
                    if event == "start":
                        parent = stack[-1] if stack else None
                        local = element.tag.rsplit("}", 1)[-1]
                        if not stack and element.tag != _GRID_NS + "worksheet":
                            raise _invalid("VALIDATION_ERROR", "工作表命名空间不合法")
                        if parent in children and element.tag != children[parent]:
                            raise _invalid("VALIDATION_ERROR", "网格 XML 容器子节点不合法")
                        if local in parents and (
                            element.tag != _GRID_NS + local or parent != _GRID_NS + parents[local]
                        ):
                            raise _invalid("VALIDATION_ERROR", "网格 XML 节点归属不合法")
                        stack.append(element.tag)
                    if event == "start" and element.tag == _GRID_NS + "row":
                        row_number = int(element.get("r", current_row + 1))
                        if row_number <= current_row:
                            raise _invalid("VALIDATION_ERROR", "工作表行必须递增且不能重复")
                        current_row = row_number
                        current_col = 0
                        max_row = max(max_row, current_row)
                    elif event == "end" and element.tag == _GRID_NS + "c":
                        ref = element.get("r")
                        row, column = coordinate_to_tuple(ref) if ref else (current_row, current_col + 1)
                        if row != current_row or row < 1 or column <= current_col:
                            raise _invalid("VALIDATION_ERROR", "单元格坐标不合法")
                        current_col = column
                        cells.add((row, column))
                        max_row, max_col = max(max_row, row), max(max_col, column)
                        material_cells += 1
                        if material_cells > MAX_CELLS:
                            raise _invalid("TOO_MANY_CELLS", "实际单元格总数超过 50000")
                        formula = element.find(_GRID_NS + "f")
                        value = element.find(_GRID_NS + "v")
                        cell_type = element.get("t", "n")
                        raw_value = value.text if value is not None else None
                        if cell_type == "inlineStr":
                            inline = element.find(_GRID_NS + "is")
                            raw_value = Text.from_tree(inline).content if inline is not None else None
                        elif cell_type == "s" and raw_value is not None:
                            string_index = int(raw_value)
                            if not 0 <= string_index < len(shared_strings):
                                raise _invalid("VALIDATION_ERROR", "共享字符串索引不合法")
                            raw_value = shared_strings[string_index]
                        if raw_value is not None and len(str(raw_value)) > MAX_CELL_CHARS:
                            raise _invalid("CELL_TOO_LONG", "单元格超过 1000 字符")
                        if formula is not None and (value is None or value.text is None):
                            missing_cache.add((row, column))
                        element.clear()
                    elif event == "end" and element.tag == _GRID_NS + "mergeCell":
                        bounds = range_boundaries(element.get("ref", ""))
                        min_col, min_row, end_col, end_row = bounds
                        if None in bounds or min_col > end_col or min_row > end_row or min_col < 1 or min_row < 1:
                            raise _invalid("VALIDATION_ERROR", "合并区坐标不合法")
                        max_row, max_col = max(max_row, end_row), max(max_col, end_col)
                        merge_count += 1
                        expanded += (end_row - min_row + 1) * (end_col - min_col + 1)
                        if merge_count > MAX_CELLS or expanded > MAX_CELLS:
                            raise _invalid("TOO_MANY_CELLS", "合并数量或展开总量超过 50000")
                        merges.append(bounds)
                        element.clear()
                    elif event == "end" and element.tag == _GRID_NS + "hyperlink":
                        bounds = range_boundaries(element.get("ref", ""))
                        min_col, min_row, end_col, end_row = bounds
                        if None in bounds or min_col > end_col or min_row > end_row or min_col < 1 or min_row < 1:
                            raise _invalid("VALIDATION_ERROR", "链接范围坐标不合法")
                        max_row, max_col = max(max_row, end_row), max(max_col, end_col)
                        hyperlink_count += 1
                        hyperlink_expanded += (end_row - min_row + 1) * (end_col - min_col + 1)
                        if hyperlink_count > MAX_CELLS or hyperlink_expanded > MAX_CELLS:
                            raise _invalid("TOO_MANY_CELLS", "链接物化数量或展开总量超过 50000")
                        hyperlinks.append(bounds)
                        element.clear()
                    elif event == "end" and element.tag == _GRID_NS + "row":
                        element.clear()
                    if max_row > MAX_ROWS:
                        raise _invalid("TOO_MANY_ROWS", "单表实际行或合并端点超过 5000")
                    if max_col > MAX_COLUMNS:
                        raise _invalid("TOO_MANY_COLUMNS", "实际列或合并端点超过 64")
                    if event == "end":
                        stack.pop()
            # Standard openpyxl loading creates covered merge/link cells too.
            # Count the union before loading, including styled empty cells.
            materialized = set(cells)
            if materialized_total + len(materialized) > MAX_CELLS:
                raise _invalid("TOO_MANY_CELLS", "实际格与合并/链接物化总量超过 50000")
            for min_col, min_row, end_col, end_row in merges + hyperlinks:
                for row in range(min_row, end_row + 1):
                    for column in range(min_col, end_col + 1):
                        materialized.add((row, column))
                        if materialized_total + len(materialized) > MAX_CELLS:
                            raise _invalid("TOO_MANY_CELLS", "实际格与合并/链接物化总量超过 50000")
            materialized_total += len(materialized)
            metadata[name] = {"merges": merges, "missing_cache": missing_cache, "max_row": max_row}
    return metadata


def parse_grid_xlsx(data: bytes, *, term: str) -> tuple[list[tuple[dict[str, Any], str]], list[str]]:
    import openpyxl
    from xml.etree import ElementTree as ET

    try:
        metadata = _grid_xlsx_budget(data)
    except (ValueError, TypeError, KeyError, ET.ParseError) as exc:
        raise _invalid("VALIDATION_ERROR", "XLSX 网格坐标或 XML 不合法") from exc
    workbook = None
    try:
        # XML budget precedes non-read-only loading, including all Cell-creating
        # paths (actual cells, merges and internal hyperlinks).
        workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=False, data_only=True, keep_links=False)
        sheets = []
        total_cells = 0
        # Worksheet.path is reassigned by openpyxl in standard mode. Resolve
        # original part names using the workbook relationship table instead.
        import posixpath
        import zipfile
        rel_ns = "{http://schemas.openxmlformats.org/package/2006/relationships}"
        doc_rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
            targets = {
                rel.get("Id"): posixpath.normpath(posixpath.join("xl", rel.get("Target", "")))
                if not rel.get("Target", "").startswith("/") else rel.get("Target").lstrip("/")
                for rel in rels.findall(rel_ns + "Relationship")
            }
            sheet_parts = {
                element.get("name"): targets[element.get(doc_rel_ns + "id")]
                for element in ET.fromstring(archive.read("xl/workbook.xml")).iter(_GRID_NS + "sheet")
            }
        for sheet in workbook.worksheets:
            meta = metadata[sheet_parts[sheet.title]]
            rows = [[] for _ in range(meta["max_row"])]
            # Do not iterate a sparse worksheet's full rectangle: iter_rows()
            # would manufacture cells beyond the verified materialization set.
            for (row_number, column), cell in sorted(sheet._cells.items()):
                row = rows[row_number - 1]
                row.extend([""] * (column - len(row)))
                row[column - 1] = _cell_text(cell.value)
            total_cells = _grid_rows_budget(rows, total_cells)
            sheets.append((sheet.title, rows, meta))
        # All budgets and all column boundaries precede merge application.
        for _name, rows, meta in sheets:
            _grid_check_columns(rows, meta["merges"])
            if any(column >= 9 for _row, column in meta["missing_cache"]):
                raise _invalid("VALIDATION_ERROR", "I 列起不得有公式格")
        for _name, _rows, meta in sheets:
            if any(column <= 8 for _row, column in meta["missing_cache"]):
                raise _invalid("VALIDATION_ERROR", "公式格没有缓存值")
        warnings: list[str] = []
        records = []
        for name, rows, meta in sheets:
            records.extend(_grid_consume(rows, term=term, source=f"sheet:{name}", merges=meta["merges"], warnings=warnings))
        if not records:
            raise _invalid("NO_DATA_ROWS", "没有可导入的数据行")
        return records, warnings
    except (ValueError, TypeError, KeyError, IndexError, ET.ParseError) as exc:
        raise _invalid("VALIDATION_ERROR", "XLSX 网格无法读取") from exc
    finally:
        if workbook is not None:
            workbook.close()
