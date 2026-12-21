"""M3-C flexible integration; synthetic fixtures only."""
import io
import json
import zipfile
from types import SimpleNamespace
from uuid import uuid4
from xml.etree import ElementTree as ET

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select

from app.academics import service
from app.auth.service import hash_password
from app.core.errors import AppError
from app.core.upload_guard import guard_xlsx
from app.db.models import AcademicImportBatch, CourseMeeting, GradeAttempt, User

API = "/api/v1/academics"
TERM = "2026-2027-1"


@pytest.fixture
def auth(client, db_session):
    user = User(username="m3c_import", password_hash=hash_password("m3c-import-password"),
                role="student", status="active", display_name="合成导入", department="", grade="", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add(user)
    db_session.commit()
    uid = user.id
    response = __import__('tests.owner_support', fromlist=['launch_response']).launch_response(client, user.username)
    assert response.status_code == 200, response.text
    headers = {"Origin": "http://127.0.0.1:8000", "X-CSRF-Token": response.json()["csrf_token"]}
    db_session.rollback()
    return uid, headers


def meta(**extra):
    return {"kind": "grades", "term": "", "scope": "partial", "source_profile": "flexible_v1",
            "source_format": "csv", **extra}


def preview(client, auth, data):
    return client.post(API + "/imports", headers=auth[1], json=data)


def upload(client, auth, data, payload, filename="synthetic.xlsx"):
    return client.post(API + "/imports", headers=auth[1],
                       data={"meta": json.dumps(data)}, files={"file": (filename, payload, "application/octet-stream")})


def commit(client, auth, batch, **extra):
    return client.post(API + f"/imports/{batch['batch_id']}/commit", headers=auth[1], json={
        "expected_revision": batch["base_revision"], "preview_hash": batch["preview_hash"],
        "scope": batch["scope"], "explicit_confirmation": True, "idempotency_key": str(uuid4()), **extra})


def workbook(rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()


def repack(parts):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in parts.items():
            archive.writestr(name, body)
    return stream.getvalue()


def printer_book():
    data = workbook([["课程名称", "星期", "节次", "周次", "课程编号"], ["合成数学", "周一", "第1-2节", "1-16周(单)", "X001"]])
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    ct = ET.fromstring(parts["[Content_Types].xml"])
    ET.SubElement(ct, "{http://schemas.openxmlformats.org/package/2006/content-types}Default",
                  Extension="bin", ContentType="application/octet-stream")
    parts["[Content_Types].xml"] = ET.tostring(ct)
    parts["xl/printerSettings/printerSettings1.bin"] = b"synthetic-printer"
    parts["xl/worksheets/_rels/sheet1.xml.rels"] = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rPrint" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/printerSettings" '
        'Target="../printerSettings/printerSettings1.bin"/></Relationships>').encode()
    return repack(parts)


def test_needs_mapping_no_batch_and_retry(client, db_session, auth):
    data = meta(term=TERM, raw_text="自定义科目,最终值,课程编号\n合成数学,91,X01")
    response = preview(client, auth, data)
    assert response.status_code == 200, response.text
    mapped = response.json()
    assert mapped["status"] == "needs_mapping" and set(mapped["missing_fields"]) == {"course_name", "score"}
    assert db_session.scalar(select(func.count()).select_from(AcademicImportBatch)) == 0
    db_session.rollback()
    response = preview(client, auth, {**data, "column_mapping": {"course_name": 0, "score": "最终值"}})
    assert response.status_code == 200, response.text
    assert response.json()["records"][0]["course_name"] == "合成数学"
    assert response.json()["warnings"]


def test_multi_term_rows_duplicate_attempts_full_scope(client, db_session, auth):
    raw = "合成成绩单\n学年,学期,课程名称,成绩,学分,考核方式,课程代码\n2025-2026,1,合成数学,58,3,正考,M1\n2025-2026,1,合成数学,85,3,重修,M1\n2025-2026,2,合成英语,良,2,,E1\n2026-2027,1,合成物理,90,2,,P1"
    db_session.add(GradeAttempt(user_id=auth[0], term="2024-2025-1", course_name="保留历史", score_raw="80", attempt_key="default"))
    db_session.commit()
    response = preview(client, auth, meta(raw_text=raw, scope="full"))
    assert response.status_code == 200, response.text
    batch = response.json()
    assert batch["term"] == "__multi__" and len(batch["term_groups"]) == 3
    assert len({r["attempt_key"] for r in batch["records"] if r["course_name"] == "合成数学"}) == 2
    assert commit(client, auth, batch).status_code == 200
    db_session.expire_all()
    assert len(db_session.scalars(select(GradeAttempt)).all()) == 5
    db_session.rollback()


def test_html_fake_xls_and_ole2_rejection(client, auth):
    html = '<!DOCTYPE html><html><script>ignored()</script><table><tr><th>学年</th><th>学期</th><th>课程名称</th><th>成绩</th></tr><tr><td>2026-2027</td><td>秋</td><td>合成课程</td><td>优</td></tr></table></html>'
    response = upload(client, auth, meta(source_format="html"), html.encode("gb18030"), "synthetic.xls")
    assert response.status_code == 200, response.text
    assert response.json()["records"][0]["term"] == TERM
    assert commit(client, auth, response.json()).status_code == 200
    response = upload(client, auth, meta(source_format="html"), b"\xd0\xcf\x11\xe0" + b"\x00" * 64, "old.xls")
    assert (response.status_code, response.json()["code"]) == (400, "LEGACY_XLS_UNSUPPORTED")


def test_grid_multiple_courses_double_leading_columns(client, db_session, auth):
    rows = [["合成大学课表"], ["合成学期"], ["时段", "节次", "周一", "周二", "周三", "周四", "周五"],
            ["上午", "第1-2节", "高等数学\n1-16周(单)\n张老师\nA301\n\n大学物理\n2-16周(双)\n李老师\nB204"]]
    response = upload(client, auth, meta(kind="schedule", term=TERM, source_format="xlsx"), workbook(rows))
    assert response.status_code == 200, response.text
    batch = response.json()
    assert batch["record_count"] == 2
    assert batch["records"][0]["weeks"] == list(range(1, 17, 2))
    assert commit(client, auth, batch).status_code == 200
    assert db_session.scalar(select(func.count()).select_from(CourseMeeting)) == 2


def test_printer_settings_flexible_only_extra_columns(client, auth):
    data = printer_book()
    response = upload(client, auth, meta(kind="schedule", term=TERM, source_format="xlsx"), data)
    assert response.status_code == 200, response.text
    assert response.json()["warnings"]
    strict = upload(client, auth, meta(kind="schedule", term=TERM, source_format="xlsx", source_profile="p1_template"), data)
    assert strict.status_code == 415


@pytest.mark.parametrize("kind", ["schedule", "grades"])
def test_template_download_authenticated_memory_xlsx(client, auth, kind):
    response = client.get(API + f"/templates/{kind}")
    assert response.status_code == 200, response.text
    book = load_workbook(io.BytesIO(response.content))
    assert len(book.worksheets) == 2 and book.worksheets[0].max_row == 3
    batch = upload(client, auth, meta(kind=kind, term=TERM, source_format="xlsx"), response.content)
    assert batch.status_code == 200, batch.text
    assert batch.json()["record_count"] == 2


def test_invalid_rows_unchanged_and_repeat_impact(client, auth, db_session):
    header = "课程名称,星期,节次,周次,教室\n"
    record = "合成,周五,1-2,1-18,知津楼 D405"
    data = meta(kind="schedule", term=TERM, raw_text=header + record)
    batch = preview(client, auth, data).json()
    assert commit(client, auth, batch).status_code == 200
    for invalid in [record.replace("1-18", "0-31"), record.replace("1-2", '"1,4"'),
                    record.replace("合成", ""), record + "\n" + record]:
        response = preview(client, auth, {**data, "raw_text": header + invalid})
        assert response.status_code == 422, response.text
        assert "row" in response.json()["detail"]
    assert db_session.scalar(select(CourseMeeting.location)) == "知津楼 D405"
    db_session.rollback()
    repeated = preview(client, auth, {**data, "raw_text": header + record.replace("知津楼 D405", "恪勤楼")}).json()
    assert "重复 1 条" in repeated["warnings"][0]
    assert commit(client, auth, repeated).status_code == 200
    assert db_session.scalars(select(CourseMeeting.location)).all() == ["恪勤楼"]


def test_duplicate_grade_and_unsupported_schedule_pdf(client, auth):
    data = meta(term=TERM, raw_text="课程名称,成绩,学分\n合成,80,2\n合成,80,2")
    response = preview(client, auth, data)
    assert response.status_code == 422 and response.json()["code"] == "DUPLICATE_RECORD_KEY"
    response = upload(client, auth, meta(kind="schedule", term=TERM, source_format="pdf"), b"%PDF-", "synthetic.pdf")
    assert response.status_code == 422 and "课表 PDF" in response.json()["message"]


@pytest.mark.parametrize("sentinel", ["__auto__", "__multi__"])
def test_sentinels_and_p1_mapping_isolation(client, auth, sentinel):
    data = meta(source_format="json", records=[{"course_name": "合成", "score_raw": "90", "term": sentinel}])
    response = preview(client, auth, data)
    assert (response.status_code, response.json()["code"]) == (422, "VALIDATION_ERROR")
    response = preview(client, auth, meta(kind="schedule", term=sentinel, raw_text="a,b\nx,y"))
    assert (response.status_code, response.json()["code"]) == (422, "VALIDATION_ERROR")
    response = preview(client, auth, meta(term=TERM, source_profile="p1_template", column_mapping={}, raw_text="a,b\nx,y"))
    assert response.json()["code"] == "UNKNOWN_FIELD"


def multi_body():
    return meta(source_format='json', records=[
        {'course_name': '合成甲', 'score_raw': '90', 'term': '2025-2026-1'},
        {'course_name': '合成乙', 'score_raw': '80', 'term': TERM}])


def test_multi_revision_conflict_and_both_lock_recovery_paths(client, db_session, auth):
    batch = preview(client, auth, multi_body()).json()
    assert batch.get('status') == 'previewed', batch
    single = preview(client, auth, meta(source_format='json', term=TERM,
                     records=[{'course_name': '并发', 'score_raw': '90', 'term': TERM}])).json()
    assert commit(client, auth, single).status_code == 200
    response = commit(client, auth, batch)
    assert (response.status_code, response.json()['code']) == (409, 'REVISION_CONFLICT')
    actor = SimpleNamespace(user_id=auth[0])
    with pytest.raises(AppError) as caught:
        service.resolve_commit_lock(actor, db_session, batch['batch_id'], batch['base_revision'])
    assert caught.value.code == 'REVISION_CONFLICT'
    with pytest.raises(AppError) as caught:
        service._lock_after_claim(db_session, user_id=auth[0], kind='grades', term='__multi__',
                                  expected_revision=batch['base_revision'], batch_id=batch['batch_id'])
    assert caught.value.code == 'REVISION_CONFLICT'


def test_multi_sorted_locks_and_transaction_rollback(client, db_session, auth, monkeypatch):
    from app.core import db_locks
    batch = preview(client, auth, multi_body()).json()
    calls = []
    original = db_locks.lock_import_domain
    def record(db, **kwargs):
        calls.append(kwargs['term'])
        return original(db, **kwargs)
    monkeypatch.setattr(db_locks, 'lock_import_domain', record)
    def fail():
        raise AppError('SYNTHETIC_ROLLBACK', '合成回滚', 409)
    monkeypatch.setattr(service, '_checkpoint_after_facts', fail)
    response = commit(client, auth, batch)
    assert response.status_code == 409
    assert calls == ['2025-2026-1', TERM, '__multi__']
    db_session.expire_all()
    assert db_session.scalar(select(func.count()).select_from(GradeAttempt)) == 0
    assert db_session.get(AcademicImportBatch, batch['batch_id']).status == 'previewed'


def comment_book():
    book = Workbook()
    sheet = book.active
    sheet.append(['课程名称', '成绩', '学年学期'])
    sheet.append(['合成', '90', TERM])
    from openpyxl.comments import Comment
    sheet['A1'].comment = Comment('synthetic', 'fixture')
    stream = io.BytesIO()
    book.save(stream)
    with zipfile.ZipFile(io.BytesIO(stream.getvalue())) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    replacements = {'xl/comments/comment1.xml': 'xl/comments1.xml',
                    'xl/drawings/commentsDrawing1.vml': 'xl/drawings/vmlDrawing1.vml'}
    for old, new in replacements.items():
        if old in parts:
            parts[new] = parts.pop(old)
        parts['[Content_Types].xml'] = parts['[Content_Types].xml'].replace(old.encode(), new.encode())
        parts['xl/worksheets/_rels/sheet1.xml.rels'] = parts['xl/worksheets/_rels/sheet1.xml.rels'].replace(old.encode(), new.encode())
    return repack(parts)


def test_comment_vml_precise_profile_isolation(client, auth):
    data = comment_book()
    guard_xlsx(data, allow_harmless_office_parts=True)
    with pytest.raises(AppError):
        guard_xlsx(data)
    response = upload(client, auth, meta(source_format='xlsx', term=TERM), data)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize('attack', ['drawing', 'vba', 'embedding', 'external', 'reltype', 'ctype', 'traversal', 'dtd', 'vmlscript', 'vmlhref', 'vmlmode', 'vmlrelative'])
def test_flexible_container_safety_stays_closed(attack):
    data = comment_book() if attack.startswith('vml') else printer_book()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    relpath = 'xl/worksheets/_rels/sheet1.xml.rels'
    if attack == 'drawing':
        parts['xl/drawings/drawing1.xml'] = b'<drawing/>'
    elif attack == 'vba':
        parts['xl/vbaProject.bin'] = b'vba'
    elif attack == 'embedding':
        parts['xl/embeddings/oleObject1.bin'] = b'ole'
    elif attack == 'external':
        parts[relpath] = parts[relpath].replace(b'Target="../printerSettings', b'TargetMode="External" Target="https://invalid.example/printerSettings')
    elif attack == 'reltype':
        parts[relpath] = parts[relpath].replace(b'/relationships/printerSettings', b'/relationships/worksheet')
    elif attack == 'ctype':
        parts['[Content_Types].xml'] = parts['[Content_Types].xml'].replace(b'application/octet-stream', b'application/xml')
    elif attack == 'traversal':
        parts['../outside.xml'] = b'<x/>'
    elif attack == 'dtd':
        parts['xl/workbook.xml'] = b'<!DOCTYPE workbook [<!ENTITY x "bad">]>' + parts['xl/workbook.xml']
    elif attack == 'vmlscript':
        parts['xl/drawings/vmlDrawing1.vml'] = b'<xml><script>bad()</script></xml>'
    elif attack == 'vmlhref':
        parts['xl/drawings/vmlDrawing1.vml'] = b'<xml><image href="https://invalid.example/a"/></xml>'
    elif attack == 'vmlrelative':
        parts['xl/drawings/vmlDrawing1.vml'] = b'<xml><image src="../../outside.png"/></xml>'
    else:
        parts['xl/drawings/vmlDrawing1.vml'] = b'<xml TargetMode="External"/>'
    with pytest.raises(AppError):
        guard_xlsx(repack(parts), allow_harmless_office_parts=True)


@pytest.mark.parametrize('text', ['<!DOCTYPE html SYSTEM "file:///synthetic"><table/>',
                                 '<!DOCTYPE html [<!ENTITY x "bad">]><table/>'])
def test_html_dtd_rejected(client, auth, text):
    response = upload(client, auth, meta(source_format='html'), text.encode(), 'unsafe.html')
    assert (response.status_code, response.json()['code']) == (400, 'XML_DTD_FORBIDDEN')


def table_pdf():
    # Hand-built vector grid + text; pdfplumber must extract the real table.
    rows = [['Course Name', 'Score', 'Term'], ['Synthetic Math', '90', '2025-2026-1'],
            ['Synthetic Math', '85', '2025-2026-1'], ['Synthetic Physics', '82', '2025-2026-2'],
            ['Synthetic English', '95', TERM]]
    commands = ['0.5 w']
    xs = [50, 250, 350, 550]
    for x in xs:
        commands.append(f'{x} 600 m {x} 750 l S')
    for y in range(600, 751, 30):
        commands.append(f'50 {y} m 550 {y} l S')
    for index, row in enumerate(rows):
        for col, value in enumerate(row):
            commands.append(f'BT /F1 11 Tf {xs[col]+5} {730-index*30} Td ({value}) Tj ET')
    content = '\n'.join(commands).encode('ascii')
    objects = {
        1: b'<< /Type /Catalog /Pages 2 0 R >>',
        2: b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        3: b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
        4: b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
        5: b'<< /Length ' + str(len(content)).encode() + b' >>\nstream\n' + content + b'\nendstream',
    }
    out = bytearray(b'%PDF-1.4\n')
    offsets = {}
    for number, body in objects.items():
        offsets[number] = len(out)
        out.extend(f'{number} 0 obj\n'.encode() + body + b'\nendobj\n')
    xref = len(out)
    out.extend(b'xref\n0 6\n0000000000 65535 f \n')
    for number in range(1, 6):
        out.extend(f'{offsets[number]:010d} 00000 n \n'.encode())
    out.extend(f'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())
    return bytes(out)


@pytest.mark.parametrize('fmt', ['pdf', 'xlsx'])
def test_three_term_pdf_xlsx_and_duplicate_attempts(client, auth, fmt):
    data = table_pdf() if fmt == 'pdf' else workbook([
        ['Course Name', 'Score', 'Term'], ['Synthetic Math', '90', '2025-2026-1'],
        ['Synthetic Math', '85', '2025-2026-1'], ['Synthetic Physics', '82', '2025-2026-2'],
        ['Synthetic English', '95', TERM]])
    response = upload(client, auth, meta(source_format=fmt), data, f'synthetic.{fmt}')
    assert response.status_code == 200, response.text
    batch = response.json()
    assert batch['term'] == '__multi__' and len(batch['term_groups']) == 3
    assert batch['record_count'] == 4 and batch['warnings']
    assert commit(client, auth, batch).status_code == 200


def test_single_term_preview_conflicts_after_covering_multi_commit(client, auth):
    single = preview(client, auth, meta(source_format='json', term=TERM,
                     records=[{'course_name': '先预览', 'score_raw': '90', 'term': TERM}])).json()
    multi = preview(client, auth, multi_body()).json()
    assert commit(client, auth, multi).status_code == 200
    response = commit(client, auth, single)
    assert (response.status_code, response.json()['code']) == (409, 'REVISION_CONFLICT')


def test_html_semester_column_without_year_uses_real_term(client, auth):
    response = preview(client, auth, meta(raw_text='课程名称,成绩,学期\n合成数学,90,2026-2027-1'))
    assert response.status_code == 200, response.text
    assert response.json()['term'] == TERM


def test_grid_inline_brackets_courses_and_notes(client, auth):
    rows = [['节次', '周一', '周二', '周三', '周四', '周五'],
            ['(3-4节)', '合成数学 ◇ 教师:甲 ◇ [1-8周] ◇ 教室:A101\n合成物理 ◇ 教师:乙 ◇ [9-16周] ◇ 教室:B202'],
            ['备注：合成提示']]
    response = upload(client, auth, meta(kind='schedule', term=TERM, source_format='xlsx'), workbook(rows))
    assert response.status_code == 200, response.text
    records = response.json()['records']
    assert [r['course_name'] for r in records] == ['合成数学', '合成物理']
    assert records[0]['teacher'] == '甲' and records[1]['location'] == 'B202'
    assert response.json()['warnings']


def test_flexible_pdf_table_then_text_fallback_and_active_content():
    from app.academics.pdf_worker import parse_pdf_bytes, PdfFailure
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject, DictionaryObject, TextStringObject
    data = table_pdf()
    assert len(parse_pdf_bytes(data, flexible=True)['rows']) == 5
    reader = PdfReader(io.BytesIO(data))
    writer = PdfWriter()
    writer.add_page(reader.pages[0])
    lines = ['Course Name  Score  Term', 'Synthetic Math  90  2025-2026-1', 'Synthetic English  85  2026-2027-1']
    commands = ['BT /F1 11 Tf 50 750 Td']
    for index, line in enumerate(lines):
        if index:
            commands.append('0 -25 Td')
        commands.append(f'({line}) Tj')
    commands.append('ET')
    content = DecodedStreamObject()
    content.set_data('\n'.join(commands).encode())
    writer.pages[0][NameObject('/Contents')] = writer._add_object(content)
    stream = io.BytesIO()
    writer.write(stream)
    rows = parse_pdf_bytes(stream.getvalue(), flexible=True)['rows']
    assert rows[1] == ['Synthetic Math', '90', '2025-2026-1']
    writer._root_object[NameObject('/OpenAction')] = DictionaryObject({NameObject('/S'): NameObject('/JavaScript'),
                                                                    NameObject('/JS'): TextStringObject('bad()')})
    hostile = io.BytesIO()
    writer.write(hostile)
    with pytest.raises(PdfFailure):
        parse_pdf_bytes(hostile.getvalue(), flexible=True)


def test_grid_vertical_course_merge_includes_all_covered_sections(client, auth):
    book = Workbook()
    sheet = book.active
    sheet.append(['时段', '节次', '周一', '周二', '周三', '周四', '周五'])
    sheet.append(['上午', '1-2节', '合成数学\n1-16周\n甲老师\nA101'])
    sheet.append(['上午', '3-4节'])
    sheet.merge_cells('C2:C3')
    stream = io.BytesIO()
    book.save(stream)
    response = upload(client, auth, meta(kind='schedule', term=TERM, source_format='xlsx'), stream.getvalue())
    assert response.status_code == 200, response.text
    record = response.json()['records'][0]
    assert (record['section_start'], record['section_end']) == (1, 4)
