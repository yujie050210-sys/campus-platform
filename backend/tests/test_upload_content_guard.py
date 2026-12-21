"""B08-GUARD 通用资料上传内容守卫验收（c1–c10 的测试部分）。

只用合成字节与 B01 进程私有临时库/文件根；不读真实 .env、业务库、uploads
或学校材料，不连学校服务，不调用真实模型。
"""
from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.auth.service import hash_password
from app.core import upload_guard as G
from app.db.models import Document, DocumentChunk, DocumentVersion, IngestionTask, User
from app.db.seed import seed_demo_data

API = "/api/v1"
BROWSER = "http://127.0.0.1:8000"
PASSWORD = "b08-general-upload-password-2026"

HTML_DOC = b"<!DOCTYPE html>\n<html><head><title>school</title></head><body>secret</body></html>"
COMMENT_THEN_HTML_DOC = (
    b"<!-- saved from url=(0014)about:internet -->\n"
    b"<html><head><title>school</title></head><body>secret</body></html>"
)
HTML_START_ERROR = ("HTML_CONTENT_FORBIDDEN", "不支持 HTML 内容，请上传纯文本或表格文件")


# ---------------------------------------------------------------------------
# 合成账号 / HTTP 工具
# ---------------------------------------------------------------------------
def _account(username: str, role: str) -> User:
    return User(
        username=username,
        password_hash=hash_password(PASSWORD),
        role=role,
        display_name=f"账号{username}",
        department="人工智能学院",
        grade="2023级",
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))


def _add_accounts(db, *users: User) -> None:
    db.add_all(users)
    db.commit()


def _login(client, username: str) -> dict[str, str]:
    from tests.owner_support import login_headers
    return login_headers(client, username)


def _upload(client, headers, filename: str, content: bytes, *, title: str = "通用资料") -> object:
    return client.post(
        f"{API}/personal-documents",
        files={"file": (filename, content, "application/octet-stream")},
        data={"title": title, "category": "课程资料"},
        headers=headers,
    )


def _admin_create(client, headers, filename: str, content: bytes, *, title: str) -> object:
    return client.post(
        f"{API}/admin/documents",
        files={"file": (filename, content, "application/octet-stream")},
        data={"title": title, "category": "综合"},
        headers=headers,
    )


def _admin_append(client, headers, document_id: int, filename: str, content: bytes) -> object:
    return client.post(
        f"{API}/admin/documents/{document_id}/versions",
        files={"file": (filename, content, "application/octet-stream")},
        headers=headers,
    )


def _error(response, status: int, code: str) -> dict:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["code"] == code, body
    return body


def _assert_ready(response) -> dict:
    assert response.status_code == 200, response.text
    body = response.json()
    version = body["version"]
    assert version["status"] == "ready"
    assert version["build_state"] == "succeeded"
    assert version["chunk_count"] > 0
    return body


# ---------------------------------------------------------------------------
# 合成 PDF / DOCX
# ---------------------------------------------------------------------------
def _pdf_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .replace("\t", "\\t")
        .replace("\r", "")
        .replace("\n", "\\n")
    )


def _text_pdf(line: str) -> bytes:
    content = f"BT /F1 12 Tf 72 720 Td ({_pdf_escape(line)}) Tj ET".encode("latin-1")
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        4: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        5: b"<< /Length " + str(len(content)).encode("ascii") + b" >>\nstream\n" + content + b"\nendstream",
    }
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for number in sorted(objects):
        offsets[number] = len(out)
        out.extend(f"{number} 0 obj\n".encode("ascii"))
        out.extend(objects[number])
        out.extend(b"\nendobj\n")
    size = max(objects) + 1
    xref_offset = len(out)
    out.extend(f"xref\n0 {size}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for number in range(1, size):
        assert number in offsets
        out.extend(f"{offsets[number]:010d} 00000 n \n".encode("ascii"))
    out.extend(b"trailer\n")
    out.extend(f"<< /Size {size} /Root 1 0 R >>\n".encode("ascii"))
    out.extend(f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def _docx_bytes(text: str) -> bytes:
    import docx

    document = docx.Document()
    document.add_paragraph(text)
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


# ---------------------------------------------------------------------------
# 快照
# ---------------------------------------------------------------------------
def _files_snapshot(root: Path) -> list[tuple[str, str]]:
    if not root.exists():
        return []
    return sorted(
        (path.relative_to(root).as_posix(), hashlib.sha256(path.read_bytes()).hexdigest())
        for path in root.rglob("*")
        if path.is_file()
    )


def _state(root: Path, db) -> dict:
    db.expire_all()
    documents = [
        tuple(row)
        for row in db.execute(
            select(
                Document.id,
                Document.title,
                Document.category,
                Document.scope,
                Document.owner_id,
                Document.status,
            ).order_by(Document.id)
        ).all()
    ]
    versions = [
        tuple(row)
        for row in db.execute(
            select(
                DocumentVersion.id,
                DocumentVersion.document_id,
                DocumentVersion.version_no,
                DocumentVersion.status,
                DocumentVersion.file_name,
                DocumentVersion.file_path,
                DocumentVersion.file_hash,
                DocumentVersion.file_type,
                DocumentVersion.chunk_count,
                DocumentVersion.build_state,
            ).order_by(DocumentVersion.id)
        ).all()
    ]
    return {
        "files": _files_snapshot(root),
        "documents": documents,
        "versions": versions,
        "tasks": int(db.scalar(select(func.count()).select_from(IngestionTask)) or 0),
        "chunks": int(db.scalar(select(func.count()).select_from(DocumentChunk)) or 0),
    }


# ---------------------------------------------------------------------------
# c1：正常文件仍可上传
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("filename", "kind", "payload", "expected"),
    [
        ("guard-note.md", "text", "# 通用守卫 Markdown\n\n这是 Markdown 样本正文。\n", "这是 Markdown 样本正文。"),
        ("guard-note.markdown", "text", "# 通用守卫长后缀\n\n这是 markdown 长后缀样本正文。\n", "这是 markdown 长后缀样本正文。"),
        ("guard-note.txt", "text", "通用守卫纯文本\n\n这是 TXT 样本正文。\n", "这是 TXT 样本正文。"),
        ("guard-note.pdf", "pdf", "General upload guard PDF sample", "General upload guard PDF sample"),
        ("guard-note.docx", "docx", "通用守卫 DOCX 样本正文", "通用守卫 DOCX 样本正文"),
    ],
    ids=["md", "markdown", "txt", "pdf", "docx"],
)
def test_c1_normal_files_upload_and_build(
    client, db_session, filename: str, kind: str, payload: str, expected: str
):
    user = _account("guard-c1", "student")
    _add_accounts(db_session, user)
    headers = _login(client, user.username)
    if kind == "pdf":
        content = _text_pdf(payload)
    elif kind == "docx":
        content = _docx_bytes(payload)
    else:
        content = payload.encode("utf-8")

    body = _assert_ready(_upload(client, headers, filename, content, title=f"c1-{kind}"))
    version_id = body["version"]["id"]
    chunks = db_session.scalars(
        select(DocumentChunk).where(DocumentChunk.version_id == version_id).order_by(DocumentChunk.chunk_index)
    ).all()
    assert chunks
    assert expected in "\n".join(chunk.content for chunk in chunks)
    document = db_session.get(Document, body["document"]["id"])
    assert document is not None and document.scope == "personal"


# ---------------------------------------------------------------------------
# c2：起始 HTML 被拒 + 前导注释边界（八例）
# ---------------------------------------------------------------------------
_C2_CASES = [
    ("a-doctype", b"<!DOCTYPE html>\n<html><body>school</body></html>", "reject"),
    ("b-html", b"<html><head><title>school</title></head><body>school</body></html>", "reject"),
    ("c-fragment", b'<meta charset="utf-8"><title>school</title><body>school</body>', "reject"),
    ("d-xhtml", b'<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"></html>', "reject"),
    ("e-comment-html", COMMENT_THEN_HTML_DOC, "reject"),
    ("f-comment-then-text", "<!-- saved from url=(0014)about:internet -->\n\n课程讲义正文，不含结构。\n".encode("utf-8"), "ok"),
    ("g-comments-only", b"<!-- first -->\n  \n<!-- second -->\n\t", "guard-ok"),
    ("h-unclosed-comment", b"<!-- saved from url=(0014)about:internet\n<html><body>school</body></html>", "reject"),
]


@pytest.mark.parametrize(("case_id", "sample", "expectation"), _C2_CASES, ids=[c[0] for c in _C2_CASES])
def test_c2_leading_html_and_comment_boundaries(
    client, db_session, case_id: str, sample: bytes, expectation: str
):
    if expectation == "guard-ok":
        assert G.guard_general_upload(".md", sample) is None
        return

    user = _account(f"guard-c2-{case_id}", "student")
    _add_accounts(db_session, user)
    headers = _login(client, user.username)
    response = _upload(client, headers, "c2.md", sample, title=f"c2-{case_id}")
    if expectation == "ok":
        body = _assert_ready(response)
        assert body["version"]["file_type"] == "md"
    else:
        _error(response, 400, HTML_START_ERROR[0])


# ---------------------------------------------------------------------------
# c3：UTF-16 形态
# ---------------------------------------------------------------------------
def test_c3_utf16_bom_html_is_rejected_after_decoding(client, db_session):
    user = _account("guard-c3", "student")
    _add_accounts(db_session, user)
    headers = _login(client, user.username)
    text = "<html><body>school secret</body></html>"
    for encoding, bom in (("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff")):
        response = _upload(
            client,
            headers,
            f"c3-{encoding}.txt",
            bom + text.encode(encoding),
            title=f"c3-{encoding}",
        )
        _error(response, 400, HTML_START_ERROR[0])


def test_c3_utf16_without_bom_and_raw_nul_is_rejected(client, db_session):
    user = _account("guard-c3-nul", "student")
    _add_accounts(db_session, user)
    headers = _login(client, user.username)
    sample = "<html><body>school secret</body></html>".encode("utf-16-le")
    assert b"\x00" in sample
    response = _upload(client, headers, "c3-nul.txt", sample, title="c3-nul")
    _error(response, 400, "BINARY_OR_NULL_BYTES_FORBIDDEN")


# ---------------------------------------------------------------------------
# c4：编码拒绝面
# ---------------------------------------------------------------------------
_C4_CASES = [
    ("utf32-bom", b"\xff\xfe\x00\x00" + "school".encode("utf-32-le"), "INVALID_TEXT_ENCODING"),
    ("utf7-prefix", b"+/v8AAA", "INVALID_TEXT_ENCODING"),
    ("double-decode-failure", b"\xff\xff\xff\xff", "INVALID_TEXT_ENCODING"),
]


@pytest.mark.parametrize(("case_id", "sample", "code"), _C4_CASES, ids=[c[0] for c in _C4_CASES])
def test_c4_unsupported_encodings_are_rejected(client, db_session, case_id: str, sample: bytes, code: str):
    user = _account(f"guard-c4-{case_id}", "student")
    _add_accounts(db_session, user)
    headers = _login(client, user.username)
    response = _upload(client, headers, f"c4-{case_id}.txt", sample, title=f"c4-{case_id}")
    _error(response, 400, code)


# ---------------------------------------------------------------------------
# c5：误杀反证 + 后缀接线证明
# ---------------------------------------------------------------------------
_C5_FALSE_POSITIVES = [
    ("div-mid-body", "guard-c5-div.md", "课程讲义\n\n正文中部贴 <div class=\"x\">块</div> 示例。\n"),
    ("script-mid-body", "guard-c5-script.md", "实验说明\n\n代码示例：<script>alert(1)</script>\n"),
    ("cookie", "guard-c5-cookie.md", "网络笔记\n\nCookie 仅用于会话标识。\n"),
    ("set-cookie", "guard-c5-setcookie.md", "HTTP 响应头包含 Set-Cookie 字段。\n"),
    ("document-cookie", "guard-c5-doccookie.md", "浏览器中 document.cookie 可读取同源 Cookie。\n"),
    ("csrf-token", "guard-c5-csrf.md", "表单提交时携带 csrf_token 参数。\n"),
    ("markdown-hash", "guard-c5-hash.md", "# 第一章 绪论\n\n正文。\n"),
    ("markdown-cn-number", "guard-c5-cn.md", "一、课程目标\n\n正文。\n"),
    ("markdown-abstract", "guard-c5-abstract.md", "摘要\n\n本文讨论通用上传守卫。\n"),
    ("doctype-code-block", "guard-c5-code.md", "示例：\n\n```html\n<!DOCTYPE html>\n<html></html>\n```\n"),
    ("utf8-bom-chinese", "guard-c5-bom.md", b"\xef\xbb\xbf" + "# 中文标题\n\n正文。\n".encode("utf-8")),
]


@pytest.mark.parametrize(
    ("case_id", "filename", "payload"), _C5_FALSE_POSITIVES, ids=[c[0] for c in _C5_FALSE_POSITIVES]
)
def test_c5_false_positive_red_lines_still_pass(
    client, db_session, case_id: str, filename: str, payload
):
    user = _account(f"guard-c5-{case_id}", "student")
    _add_accounts(db_session, user)
    headers = _login(client, user.username)
    content = payload if isinstance(payload, bytes) else payload.encode("utf-8")
    _assert_ready(_upload(client, headers, filename, content, title=f"c5-{case_id}"))


@pytest.mark.parametrize("extension", [".md", ".markdown"])
def test_c5_part2_text_suffixes_use_reject_sample(client, db_session, extension: str):
    user = _account(f"guard-c5-wire-{extension.lstrip('.')}", "student")
    _add_accounts(db_session, user)
    headers = _login(client, user.username)
    response = _upload(client, headers, f"wired{extension}", HTML_DOC, title=f"c5-wire-{extension}")
    body = _error(response, 400, HTML_START_ERROR[0])
    assert body["message"] == HTML_START_ERROR[1]


# ---------------------------------------------------------------------------
# c6：魔数伪装
# ---------------------------------------------------------------------------
_C6_CASES = [
    ("non-pdf", "fake.pdf", b"not a pdf at all", 400, "INVALID_FILE_SIGNATURE"),
    ("non-zip", "fake.docx", b"not a zip container", 400, "INVALID_FILE_SIGNATURE"),
    ("ole-as-docx", "legacy.docx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"legacy", 400, "INVALID_FILE_SIGNATURE"),
    ("xls-suffix", "legacy.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", 422, "VALIDATION_ERROR"),
]


@pytest.mark.parametrize(
    ("case_id", "filename", "sample", "status", "code"),
    _C6_CASES,
    ids=[c[0] for c in _C6_CASES],
)
def test_c6_signature_disguises_are_rejected(
    client, db_session, case_id: str, filename: str, sample: bytes, status: int, code: str
):
    user = _account(f"guard-c6-{case_id}", "student")
    _add_accounts(db_session, user)
    headers = _login(client, user.username)
    response = _upload(client, headers, filename, sample, title=f"c6-{case_id}")
    _error(response, status, code)


# ---------------------------------------------------------------------------
# c7：三入口一致
# ---------------------------------------------------------------------------
def test_c7_all_three_entry_points_reject_with_same_code_and_message(
    client, db_session, b01_files_dir
):
    student = _account("guard-c7-student", "student")
    admin = _account("guard-c7-admin", "admin")
    _add_accounts(db_session, student, admin)

    def reject_without_residue(call):
        before = _state(b01_files_dir, db_session)
        response = call()
        body = _error(response, 400, HTML_START_ERROR[0])
        after = _state(b01_files_dir, db_session)
        assert after == before
        return body

    student_headers = _login(client, student.username)
    personal = reject_without_residue(
        lambda: _upload(client, student_headers, "shared-sample.md", HTML_DOC, title="c7-personal")
    )

    admin_headers = _login(client, admin.username)
    created = reject_without_residue(
        lambda: _admin_create(client, admin_headers, "shared-sample.md", HTML_DOC, title="c7-admin")
    )
    normal = _admin_create(
        client,
        admin_headers,
        "c7-host.md",
        "# 追加目标\n\n用于追加版本的正常校园文档。\n".encode("utf-8"),
        title="c7-host",
    )
    host_body = _assert_ready(normal)
    document_id = host_body["document"]["id"]
    appended = reject_without_residue(
        lambda: _admin_append(client, admin_headers, document_id, "shared-sample.md", HTML_DOC)
    )

    bodies = [personal, created, appended]
    assert {(body["code"], body["message"]) for body in bodies} == {HTML_START_ERROR}
    assert db_session.get(Document, document_id).status == "active"


# ---------------------------------------------------------------------------
# c8：零残留（仅守卫拒绝）
# ---------------------------------------------------------------------------
_C8_CASES = [
    ("c2-a-doctype", "guard-c8-c2a.md", b"<!DOCTYPE html><html><body>school</body></html>", "HTML_CONTENT_FORBIDDEN"),
    ("c2-b-html", "guard-c8-c2b.md", b"<html><head><title>school</title></head><body>school</body></html>", "HTML_CONTENT_FORBIDDEN"),
    ("c2-c-fragment", "guard-c8-c2c.md", b'<meta charset="utf-8"><title>school</title><body>school</body>', "HTML_CONTENT_FORBIDDEN"),
    ("c2-d-xhtml", "guard-c8-c2d.md", b'<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"></html>', "HTML_CONTENT_FORBIDDEN"),
    ("c2-e-comment-html", "guard-c8-c2e.md", COMMENT_THEN_HTML_DOC, "HTML_CONTENT_FORBIDDEN"),
    ("c2-h-unclosed", "guard-c8-c2h.md", b"<!-- saved from url=(0014)about:internet\n<html><body>school</body></html>", "HTML_CONTENT_FORBIDDEN"),
    ("c3-utf16le-bom", "guard-c8-utf16le.txt", b"\xff\xfe" + "<html>school</html>".encode("utf-16-le"), "HTML_CONTENT_FORBIDDEN"),
    ("c3-utf16be-bom", "guard-c8-utf16be.txt", b"\xfe\xff" + "<html>school</html>".encode("utf-16-be"), "HTML_CONTENT_FORBIDDEN"),
    ("c3-utf16-nul", "guard-c8-nul.txt", "<html>school</html>".encode("utf-16-le"), "BINARY_OR_NULL_BYTES_FORBIDDEN"),
    ("c4-utf32", "guard-c8-utf32.txt", b"\xff\xfe\x00\x00" + "school".encode("utf-32-le"), "INVALID_TEXT_ENCODING"),
    ("c4-utf7", "guard-c8-utf7.txt", b"+/v8AAA", "INVALID_TEXT_ENCODING"),
    ("c4-double-decode", "guard-c8-invalid.txt", b"\xff\xff\xff\xff", "INVALID_TEXT_ENCODING"),
    ("c5-md-wired", "guard-c8-wired.md", HTML_DOC, "HTML_CONTENT_FORBIDDEN"),
    ("c5-markdown-wired", "guard-c8-wired.markdown", HTML_DOC, "HTML_CONTENT_FORBIDDEN"),
    ("c6-non-pdf", "guard-c8.pdf", b"not a pdf", "INVALID_FILE_SIGNATURE"),
    ("c6-non-zip", "guard-c8.docx", b"not a zip", "INVALID_FILE_SIGNATURE"),
    ("c6-ole-docx", "guard-c8-ole.docx", b"\xd0\xcf\x11\xe0" + b"legacy", "INVALID_FILE_SIGNATURE"),
]


@pytest.mark.parametrize(("case_id", "filename", "sample", "code"), _C8_CASES, ids=[c[0] for c in _C8_CASES])
def test_c8_guard_rejections_leave_zero_residue(
    client, db_session, b01_files_dir, case_id: str, filename: str, sample: bytes, code: str
):
    user = _account(f"guard-c8-{case_id}", "student")
    _add_accounts(db_session, user)
    headers = _login(client, user.username)
    before = _state(b01_files_dir, db_session)
    response = _upload(client, headers, filename, sample, title=f"c8-{case_id}")
    _error(response, 400, code)
    after = _state(b01_files_dir, db_session)
    assert after == before


# ---------------------------------------------------------------------------
# c9：种子导入不受影响
# ---------------------------------------------------------------------------
def test_c9_seed_demo_data_is_single_owner_and_idempotent(db_session):
    from app.auth.workspace import initialize_owner
    owner = initialize_owner(db_session, 'demo', allow_create=True)
    seed_demo_data(db_session)
    first = int(db_session.scalar(select(func.count()).select_from(Document)) or 0)
    seed_demo_data(db_session)
    db_session.expire_all()

    documents = db_session.scalars(select(Document).order_by(Document.id)).all()
    versions = db_session.scalars(select(DocumentVersion).order_by(DocumentVersion.id)).all()
    assert first == len(documents) == len(versions) == 3
    assert all(document.scope == "campus" and document.is_demo for document in documents)
    assert all(version.is_demo and version.uploaded_by == owner.owner_id for version in versions)

    for version in versions:
        assert version.build_state == "succeeded", (version.id, version.error_message)
        assert version.chunk_count > 0, version.id
        actual_chunks = int(
            db_session.scalar(
                select(func.count()).select_from(DocumentChunk).where(DocumentChunk.version_id == version.id)
            )
            or 0
        )
        assert actual_chunks > 0
