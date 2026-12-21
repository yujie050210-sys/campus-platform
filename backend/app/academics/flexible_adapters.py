"""flexible_v1 bounded discovery, HTML/XLSX/grid adapters and templates."""
from __future__ import annotations

import csv
import io
import re
import unicodedata

from app.academics import adapters
from app.core.errors import AppError
from app.core.upload_guard import MAX_TEXT_BYTES, decode_text, guard_text

ALIASES = {key: set(values) | {key} for key, values in adapters._ALIASES.items()}
for key, values in {
    "course_name": ["课程题目"], "weekday": ["上课星期", "周几"], "section": ["小节", "节次范围"],
    "weeks": ["教学周", "周数"], "teacher": ["授课教师", "主讲教师"], "location": ["授课地点"],
    "score": ["最终成绩", "综合成绩", "课程成绩"], "credit": ["课程学分"], "term": ["开课学期"],
    "academic_year": ["学年"], "semester": ["学期", "学季"], "course_kind": ["修读性质"],
    "attempt_hint": ["考核方式", "考试性质", "修读方式", "重修标记"], "gpa": ["课程绩点"],
}.items():
    ALIASES.setdefault(key, {key}).update(values)
REQUIRED = {"schedule": ["course_name", "weekday", "section", "weeks"], "grades": ["course_name", "score"]}
OPTIONAL = {"schedule": ["teacher", "location", "campus"],
            "grades": ["credit", "gpa", "term", "academic_year", "semester", "course_kind", "attempt_hint"]}


class NeedsMapping(Exception):
    def __init__(self, response):
        self.response = response


def invalid(message, code="VALIDATION_ERROR"):
    raise AppError(code, message, 422)


def norm(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or ""))).casefold()


def bounded(rows):
    if len(rows) > adapters.MAX_ROWS:
        invalid("表格超过 5000 行", "TOO_MANY_ROWS")
    total = 0
    result = []
    for row in rows:
        if len(row) > adapters.MAX_COLUMNS:
            invalid("表格超过 64 列", "TOO_MANY_COLUMNS")
        values = [adapters._cell_text(cell) for cell in row]
        if any(len(cell) > adapters.MAX_CELL_CHARS for cell in values):
            invalid("单元格超过 1000 字符", "CELL_TOO_LONG")
        total += len(values)
        if total > adapters.MAX_CELLS:
            invalid("表格超过 50000 单元格", "TOO_MANY_CELLS")
        result.append(values)
    return result


def header_mapping(row, kind):
    fields = REQUIRED[kind] + OPTIONAL[kind]
    has_year = any(norm(cell) in {norm(a) for a in ALIASES['academic_year']} for cell in row)
    lookup = {norm(alias): field for field in fields if field != 'semester' or has_year for alias in ALIASES[field]}
    if has_year:
        lookup[norm("学期")] = "semester"
    return {field: index for index, cell in enumerate(row) if (field := lookup.get(norm(cell))) is not None}


def section(raw):
    text = unicodedata.normalize("NFKC", raw).strip()
    numbers = [int(value) for value in re.findall(r"\d+", text)]
    if not numbers or re.sub(r"[\d\s第节小()\[\],、~～—–\-]", "", text):
        invalid("节次格式无法识别")
    if any(not 1 <= n <= 16 for n in numbers):
        invalid("节次须在 1–16 之间", "INVALID_LAYOUT")
    if numbers != sorted(set(numbers)) or (
        numbers != list(range(numbers[0], numbers[-1]+1))
        and (len(numbers) > 2 or not re.search(r"[~～—–\-]", text))
    ):
        invalid("节次必须为连续区间")
    return adapters.parse_section(f"{numbers[0]}-{numbers[-1]}")


def weeks(raw):
    text = unicodedata.normalize("NFKC", raw).strip()
    text = text.replace("教学周", "").replace("第", "").replace("周", "").replace("、", ",").replace("，", ",")
    text = re.sub(r"[~～—–]", "-", text).strip("[] ")
    parity = re.search(r"\((单|双)\)$", text)
    if parity and "(" not in text[:parity.start()]:
        suffix = parity.group(0)
        text = ",".join(part + suffix for part in text[:parity.start()].split(","))
    return adapters.parse_weeks(text)


def term_value(value, year="", semester=""):
    value = value.strip()
    if year:
        year = unicodedata.normalize("NFKC", year).replace("学年", "").strip()
        year = re.sub(r"[~～—–/]", "-", year)
        match = re.fullmatch(r"(\d{4})(?:-(\d{4}))?", year)
        sem = {"1": "1", "2": "2", "上": "1", "下": "2", "秋": "1", "春": "2", "第一学期": "1", "第二学期": "2"}.get(semester.strip())
        if not match or not sem:
            invalid("学年/学期无法组合")
        value = f"{match[1]}-{match[2] or str(int(match[1])+1)}-{sem}"
    if not value or value in {"__auto__", "__multi__"} or len(value) > 32:
        invalid("每行必须有真实学期")
    return value


def consume(rows, envelope, source="table", merges=None):
    rows = bounded(rows)
    kind = envelope['kind']
    if kind == 'schedule':
        for index, row in enumerate(rows[:15]):
            weekdays = {col: adapters._WEEKDAY_MAP[norm_cell] for col, cell in enumerate(row)
                        if (norm_cell := unicodedata.normalize('NFKC', cell).strip()) in adapters._WEEKDAY_MAP}
            if len(weekdays) >= 5:
                return consume_grid(rows, index, weekdays, envelope['term'], source, merges)
    candidates = [(len(set(mapping) & set(REQUIRED[kind])) * 10 + len(mapping), index, mapping)
                  for index, row in enumerate(rows[:15]) if any(row)
                  for mapping in [header_mapping(row, kind)]]
    if not candidates:
        invalid("没有可识别表头", "NO_DATA_ROWS")
    _, index, mapping = max(candidates, key=lambda item: (item[0], -item[1]))
    headers = rows[index]
    for field, value in (envelope.get('column_mapping') or {}).items():
        if field not in REQUIRED[kind] + OPTIONAL[kind]:
            invalid("未知映射字段")
        if isinstance(value, str):
            if value not in headers:
                invalid("映射列名不存在")
            value = headers.index(value)
        if type(value) is not int or not 0 <= value < len(headers):
            invalid("映射列索引超出范围")
        mapping[field] = value
    if len(set(mapping.values())) != len(mapping):
        invalid("同一列不能同时用于多个字段，请重新选择。", "DUPLICATE_COLUMN")
    missing = [field for field in REQUIRED[kind] if field not in mapping]
    if missing:
        raise NeedsMapping(dict(status='needs_mapping', kind=kind, source_format=envelope['source_format'],
                                detected_headers=headers, auto_mapping=mapping, required_fields=REQUIRED[kind],
                                optional_fields=OPTIONAL[kind], sample_rows=rows[index+1:index+6], missing_fields=missing))
    warnings = []
    extra = [cell for col, cell in enumerate(headers) if cell and col not in mapping.values()]
    if extra:
        warnings.append("已忽略未映射列：" + "、".join(extra))
    records = []
    for number, row in enumerate(rows[index+1:], index+2):
        if not any(row):
            continue
        row += [''] * max(0, len(headers)-len(row))
        get = lambda key: row[mapping[key]].strip() if key in mapping and mapping[key] < len(row) else ''
        if not get('course_name'):
            if any(get(field) for field in REQUIRED[kind] if field != 'course_name'):
                raise AppError("MISSING_FIELD", f"第 {number} 行缺少课程名称", 422,
                               {"row": number, "field": "course_name"})
            warnings.append(f"已忽略附注行 {number}")
            continue
        if kind == 'schedule':
            try:
                a, b = section(get('section'))
                weekday = adapters.parse_weekday(get('weekday'))
                week_numbers = weeks(get('weeks'))
            except AppError as exc:
                raise AppError(exc.code, f"第 {number} 行，{exc.message}", exc.status_code,
                               {**exc.detail, "row": number}) from exc
            record = dict(course_name=get('course_name'), weekday=weekday,
                          section_start=a, section_end=b, weeks=week_numbers, term=envelope['term'],
                          teacher=get('teacher') or None, location=get('location') or None, campus=get('campus') or None)
        else:
            term = term_value(get('term') or envelope['term'], get('academic_year'), get('semester'))
            record = dict(course_name=get('course_name'), score_raw=get('score'), term=term,
                          course_kind=get('course_kind') or None, credit=get('credit') or None, gpa=get('gpa') or None,
                          attempt_key={'重修': 'retest', '补考': 'resit'}.get(get('attempt_hint'), 'default'))
        records.append((record, f'{source}:{number}'))
    return records, warnings


def consume_grid(rows, header_index, weekdays, term, source, merges=None):
    records, warnings = [], []
    previous_section = None
    first_day = min(weekdays)
    for number, row in enumerate(rows[header_index+1:], header_index+2):
        if not any(row[col].strip() for col in weekdays if col < len(row)):
            if any(row) and not any(re.search(r'\d', cell) for cell in row[:first_day]):
                warnings.append(f'已忽略附注行 {number}')
            continue
        guide = next((cell for cell in reversed(row[:first_day]) if re.search(r'\d', cell)), '')
        if guide:
            previous_section = section(guide)
        if previous_section is None:
            if any(row):
                warnings.append(f'已忽略附注行 {number}')
            continue
        for col, day in weekdays.items():
            raw = row[col].strip() if col < len(row) else ''
            if not raw:
                continue
            course_section = previous_section
            for min_col, min_row, max_col, max_row in merges or []:
                if min_col == max_col == col+1 and min_row == number and max_row > min_row:
                    spans = [previous_section]
                    for continuation in rows[min_row:min(max_row, len(rows))]:
                        guide = next((cell for cell in reversed(continuation[:first_day]) if re.search(r'\d', cell)), '')
                        if guide:
                            spans.append(section(guide))
                    course_section = (min(a for a, _ in spans), max(b for _, b in spans))
            for block in split_courses(raw):
                lines = [line.strip() for line in block.splitlines() if line.strip()]
                week_index = next((i for i, line in enumerate(lines) if re.search(r'\d.*周', line)), None)
                if week_index is None or not lines:
                    invalid('课程块缺少明确周次')
                match = re.search(r'(?:第)?\d[\d\s,、，~～—–\-]*(?:周)(?:\s*[（(][单双][)）])?', lines[week_index])
                if match is None:
                    invalid('课程周次无法识别')
                week_values = weeks(match.group(0))
                title = re.sub(r'\s*[\[（(]?\d.*周.*$', '', lines[0]).strip()
                if not title:
                    invalid('课程名称为空')
                remaining = [line for i, line in enumerate(lines[1:], 1) if i != week_index]
                teacher = next((re.sub(r'^(?:教师|老师)[:：]\s*', '', v) for v in remaining if '老师' in v or v.startswith('教师')), None)
                if teacher is None and len(remaining) >= 2:
                    teacher = remaining[0]
                location = next((re.sub(r'^(?:地点|教室)[:：]\s*', '', v) for v in reversed(remaining)
                                 if v != teacher and not v.startswith('教师')), None)
                records.append((dict(course_name=title, teacher=teacher, location=location, campus=None,
                                     weekday=day, section_start=course_section[0], section_end=course_section[1],
                                     weeks=week_values, term=term), f'{source}:{number}:{col+1}:{len(records)+1}'))
    return records, warnings


def split_courses(raw):
    raw = re.sub(r'\s*[◆◇]\s*', '\n', raw)
    blocks = re.split(r'\n\s*\n|\n\s*[-=]{3,}\s*\n', raw)
    result = []
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        positions = [i for i, line in enumerate(lines) if re.search(r'\d.*周', line)]
        if len(positions) <= 1:
            result.append('\n'.join(lines))
            continue
        start = 0
        for position in positions[1:]:
            previous = max(i for i in positions if i < position)
            boundary = max(previous+1, position - (positions[0] if positions[0] else 1))
            result.append('\n'.join(lines[start:boundary]))
            start = boundary
        result.append('\n'.join(lines[start:]))
    return [block for block in result if block.strip()]


def parse_html(data, envelope):
    from lxml import etree
    text = decode_text(data)
    if len(data) > MAX_TEXT_BYTES:
        raise AppError('TEXT_TOO_LARGE', 'HTML 超过文本预算', 413)
    if re.search(r'<!ENTITY|<!DOCTYPE\s+[^>]*\[|<!DOCTYPE\s+[^>]*(?:SYSTEM|PUBLIC)', text, re.I):
        raise AppError('XML_DTD_FORBIDDEN', 'HTML 不允许 DTD/ENTITY', 400)
    root = etree.HTML(text, parser=etree.HTMLParser(no_network=True, recover=True))
    if root is None:
        invalid('HTML 没有表格')
    for node in root.xpath('//script|//style'):
        parent = node.getparent()
        if parent is not None:
            parent.remove(node)
    tables, total = [], 0
    for table in root.xpath('//table'):
        rows, spans = [], {}
        for row_index, tr in enumerate(table.xpath('./tr|./thead/tr|./tbody/tr|./tfoot/tr')):
            if row_index >= adapters.MAX_ROWS:
                invalid('HTML 行数超预算', 'TOO_MANY_ROWS')
            row, col = [], 0
            for td in tr.xpath('./th|./td'):
                while (row_index, col) in spans:
                    row.append(spans[(row_index, col)])
                    col += 1
                try:
                    rowspan, colspan = int(td.get('rowspan', '1')), int(td.get('colspan', '1'))
                except ValueError:
                    invalid('HTML 合并格不合法')
                if not 1 <= rowspan <= adapters.MAX_ROWS or not 1 <= colspan <= adapters.MAX_COLUMNS or col+colspan > adapters.MAX_COLUMNS:
                    invalid('HTML 合并格超预算')
                total += rowspan * colspan
                if total > adapters.MAX_CELLS:
                    invalid('HTML 单元格超预算', 'TOO_MANY_CELLS')
                value = '\n'.join(t.strip() for t in td.itertext() if t.strip())
                for rr in range(row_index, row_index+rowspan):
                    for cc in range(col, col+colspan):
                        spans[(rr, cc)] = value if cc == col else ''
                row.extend([value] + ['']*(colspan-1))
                col += colspan
            while (row_index, col) in spans:
                row.append(spans[(row_index, col)])
                col += 1
            rows.append(row)
        tables.append(rows)
    if not tables:
        invalid('HTML 没有表格')
    rank = lambda rows: max((len(header_mapping(row, envelope['kind'])) for row in rows[:15]), default=0)
    best = max(rank(rows) for rows in tables)
    records, warnings = [], []
    for index, rows in enumerate(tables):
        if rank(rows) != best:
            continue
        items, notes = consume(rows, envelope, f'html:{index+1}')
        records.extend(items)
        warnings.extend(notes)
    return records, warnings


def parse_xlsx(data, envelope):
    import openpyxl
    metadata = adapters._grid_xlsx_budget(data)
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    records, warnings = [], []
    try:
        if len(book.worksheets) > adapters.MAX_SHEETS:
            invalid('工作表数超预算', 'TOO_MANY_SHEETS')
        candidates, total = [], 0
        for index, sheet in enumerate(book.worksheets, 1):
            meta = metadata.get(f'xl/worksheets/sheet{index}.xml', {})
            if meta.get('missing_cache'):
                invalid('公式格没有缓存值')
            sheet.reset_dimensions()
            rows = []
            for row in sheet.iter_rows():
                if len(rows) >= adapters.MAX_ROWS:
                    invalid('工作表行数超预算', 'TOO_MANY_ROWS')
                rows.append([adapters._cell_text(cell.value) for cell in row])
                total += len(row)
                if total > adapters.MAX_CELLS:
                    invalid('工作簿单元格超预算', 'TOO_MANY_CELLS')
            bounded(rows)
            for min_col, min_row, max_col, max_row in meta.get('merges', []):
                if min_col == max_col and min_col <= 2 and min_row <= len(rows):
                    value = rows[min_row-1][min_col-1] if min_col <= len(rows[min_row-1]) else ''
                    for rr in range(min_row, min(max_row, len(rows))):
                        rows[rr] += [''] * max(0, min_col-len(rows[rr]))
                        rows[rr][min_col-1] = value
            score = max((len(header_mapping(row, envelope['kind'])) for row in rows[:15]), default=0)
            if envelope['kind'] == 'schedule' and any(sum(cell.strip() in adapters._WEEKDAY_MAP for cell in row) >= 5 for row in rows[:15]):
                score = 100
            candidates.append((score, sheet.title, rows, meta.get('merges', [])))
        best = max((item[0] for item in candidates), default=0)
        for score, title, rows, merges in candidates:
            if score != best:
                continue
            items, notes = consume(rows, envelope, f'sheet:{title}', merges)
            records.extend(items)
            warnings.extend(notes)
    finally:
        book.close()
    return records, warnings


def parse_text(text, envelope):
    if len(text.encode('utf-8')) > MAX_TEXT_BYTES:
        raise AppError('TEXT_TOO_LARGE', '文本超出 512 KiB', 413)
    guard_text(text)
    reader = csv.reader(io.StringIO(text), delimiter='\t' if envelope['source_format'] == 'tsv' else ',')
    rows = []
    for row in reader:
        if len(rows) >= adapters.MAX_ROWS:
            invalid('表格行数超预算', 'TOO_MANY_ROWS')
        rows.append(row)
    return consume(rows, envelope)


def template_bytes(kind):
    import openpyxl
    if kind not in {'schedule', 'grades'}:
        raise AppError('NOT_FOUND', '模板类型不存在', 404)
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = '课表' if kind == 'schedule' else '成绩'
    rows = ([['课程名称', '星期', '节次', '周次', '教师', '教室', '校区'],
             ['示例数学', '周一', '1-2', '1-16', '示例教师', 'A101', '示例校区'],
             ['示例英语', '周二', '3-4', '1-16(双)', '示例教师', 'B202', '示例校区']]
            if kind == 'schedule' else
            [['课程名称', '成绩', '学分', '学年学期', '课程性质', '绩点'],
             ['示例数学', '90', '3', '2026-2027-1', '必修', '4.0'],
             ['示例英语', '良', '2', '2026-2027-2', '必修', None]])
    for row in rows:
        sheet.append(row)
    guide = book.create_sheet('填写说明')
    for text in ['课表必填课程名称、星期、节次、周次；成绩必填课程名称、成绩。',
                 '周次示例 1-16、1-16(单)；节次示例 1-2；学期示例 2026-2027-1。',
                 '所有示例为合成数据，请删除示例后填写。']:
        guide.append([text])
    sheet.freeze_panes = 'A2'
    for cell in sheet[1]:
        cell.font = openpyxl.styles.Font(bold=True, color='FFFFFF')
        cell.fill = openpyxl.styles.PatternFill('solid', fgColor='222B45')
    for column in sheet.columns:
        sheet.column_dimensions[column[0].column_letter].width = 20
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue()
