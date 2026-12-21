"""B02-01 知识私域边界：合成学生 A/B/管理员矩阵。

全部数据只写本进程 B01 临时库与临时文件根；问答走真实 HTTP 登录 + CSRF，
模型与嵌入均为仓库内 mock provider，不访问学校材料、网络或真实库。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from tests.owner_support import Actor
from app.auth.service import hash_password
from app.core.config import settings
from app.core.errors import AppError
from app.db.models import (
    AuditLog,
    Conversation,
    Document,
    DocumentChunk,
    DocumentVersion,
    Feedback,
    IngestionTask,
    Message,
    MessageCitation,
    User,
)
from app.knowledge import service as knowledge

PASSWORD = "privacy-probe-password"
API = "/api/v1"


# ---------------------------------------------------------------------------
# 合成账号与登录
# ---------------------------------------------------------------------------
def _account(username: str, role: str, department: str, grade: str) -> User:
    return User(
        username=username,
        password_hash=hash_password(PASSWORD),
        role=role,
        display_name=f"账号{username}",
        department=department,
        grade=grade,
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))


def _marker(label: str) -> str:
    """唯一私有标记：落库正文/标题/文件名里都带，用来断言泄漏。"""
    return f"PRIVATE-{label}-{hashlib.sha256(label.encode()).hexdigest()[:12]}"


def _synthetic_text(marker: str, keyword: str) -> bytes:
    return (
        f"# {marker}\n\n"
        f"{keyword}{marker}规定：学生需在截止日前完成登记。\n\n"
        f"{keyword}补充说明：逾期需联系辅导员补办。\n"
    ).encode("utf-8")


_GENERIC_404 = {
    "code": "NOT_FOUND",
    "message": "该记录不存在或已不可访问",
    "detail": {},
}


def _body_without_request_id(response) -> dict:
    return {k: v for k, v in response.json().items() if k != "request_id"}


@pytest.fixture
def synthetic_accounts(db_session):
    users = {
        "alice": _account("privacy-alice", "student", "人工智能学院", "2023级"),
        "bob": _account("privacy-bob", "student", "经济管理学院", "2024级"),
        "root": _account("privacy-root", "admin", "人工智能学院", "2023级"),
    }
    db_session.add_all(users.values())
    db_session.commit()
    return users


def _login(client: TestClient, db_session, username: str) -> dict[str, str]:
    from tests.owner_support import login_headers
    return login_headers(client, username)


def _actor_of(db_session, username: str) -> Actor:
    user = db_session.scalar(select(User).where(User.username == username))
    assert user is not None
    return Actor(
        user_id=user.id,
        role=user.role,
        session_id=0,
        status=user.status,
        username=user.username,
        display_name=user.display_name,
        department=user.department,
        grade=user.grade,
    )


def _ingest(actor: Actor, db, *, scope: str, text: bytes, title: str, document_id: int | None = None) -> dict:
    return knowledge.ingest_document(
        actor,
        db,
        filename=f"{title}.md",
        content=text,
        title=title,
        category="课程资料",
        scope=scope,
        document_id=document_id,
        publisher="本人上传" if scope == "personal" else "重庆文理学院",
        source_url="",
        published_at=None,
        effective_at=None,
        expires_at=None,
        departments=[],
        grades=[],
    )


def _upload_http(client: TestClient, db_session, username: str, *, title: str, text: bytes) -> dict:
    headers = _login(client, db_session, username)
    response = client.post(
        f"{API}/personal-documents",
        files={"file": (f"{title}.md", text, "text/markdown")},
        data={"title": title, "category": "课程资料"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _publish(actor: Actor, db, version_id: int) -> dict:
    return knowledge.publish_version(actor, db, version_id, [])


# ---------------------------------------------------------------------------
# 状态快照：负例写入前后逐字段比对
# ---------------------------------------------------------------------------
def _state(db) -> dict:
    version_rows = db.execute(
        select(
            DocumentVersion.id, DocumentVersion.status, DocumentVersion.build_state,
            DocumentVersion.withdraw_reason, DocumentVersion.chunk_count,
            DocumentVersion.publisher, DocumentVersion.effective_at, DocumentVersion.updated_at,
        ).order_by(DocumentVersion.id)
    ).all()
    task_rows = db.execute(
        select(IngestionTask.id, IngestionTask.status, IngestionTask.stage,
               IngestionTask.attempt, IngestionTask.updated_at).order_by(IngestionTask.id)
    ).all()
    audit_count = db.scalar(select(func.count(AuditLog.id)))
    feedback_rows = db.execute(
        select(Feedback.id, Feedback.status, Feedback.resolution, Feedback.handler_id).order_by(Feedback.id)
    ).all()
    doc_rows = db.execute(select(Document.id, Document.status).order_by(Document.id)).all()
    return {
        "versions": [tuple(r) for r in version_rows],
        "tasks": [tuple(r) for r in task_rows],
        "documents": [tuple(r) for r in doc_rows],
        "feedback": [tuple(r) for r in feedback_rows],
        "audit_count": audit_count,
    }


def _files(path: Path) -> dict[str, str]:
    return {
        p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(path.rglob("*"))
        if p.is_file()
    }


def _assert_generic_404(response, *markers: str) -> None:
    assert response.status_code == 404, response.text
    payload = response.json()
    assert payload["code"] == "NOT_FOUND"
    blob = json.dumps(payload, ensure_ascii=False)
    for marker in markers:
        assert marker not in blob


def _absent(markers: list[str], payload) -> None:
    """只在明确的数据字段里核对，避免整条 JSON 的任意数字位碰撞。"""
    if isinstance(payload, dict):
        for key, value in payload.items():
            _absent(markers, value)
    elif isinstance(payload, list):
        for item in payload:
            _absent(markers, item)
    elif isinstance(payload, str):
        for marker in markers:
            assert marker not in payload, f"私有标记泄漏到返回文本: {payload[:120]!r}"


# ---------------------------------------------------------------------------
# c1 个人可用且隔离
# ---------------------------------------------------------------------------
def test_owner_personal_ready_is_usable_and_retrievable_end_to_end(client, db_session, synthetic_accounts):
    marker = _marker("ALICE-READY")
    uploaded = _upload_http(client, db_session, "privacy-alice", title=marker, text=_synthetic_text(marker, "学籍登记"))
    document_id = uploaded["document"]["id"]
    version_id = uploaded["version"]["id"]
    assert uploaded["version"]["status"] == "ready"

    alice = _actor_of(db_session, "privacy-alice")
    resolved = knowledge.resolve_access(alice, db_session, "personal")
    assert version_id in resolved["usable_version_ids"]
    assert document_id in {v["document_id"] for v in resolved["versions"]}

    alice_headers = _login(client, db_session, "privacy-alice")
    conversation = client.post(f"{API}/conversations", json={"scope": "personal"}, headers=alice_headers)
    assert conversation.status_code == 200, conversation.text
    conversation_id = conversation.json()["id"]
    sent = client.post(
        f"{API}/conversations/{conversation_id}/messages",
        json={"content": "学籍登记截止日前要做什么？", "client_request_id": "req-alice-0001"},
        headers=alice_headers,
    )
    assert sent.status_code == 200, sent.text
    body = sent.json()
    assert body["assistant"]["answer_status"] == "answered", body
    assert marker in body["assistant"]["content"]
    citations = body["assistant"]["citations"]
    assert citations and citations[0]["scope"] == "personal"

    # 实际阅读路径同样拿到正文，不是只返回 ID。
    reader = client.get(f"{API}/library/{document_id}", headers=alice_headers)
    assert reader.status_code == 200, reader.text
    reader_text = json.dumps(reader.json(), ensure_ascii=False)
    assert marker in reader_text and "学籍登记" in reader_text

    source = client.get(f"{API}/sources/{citations[0]['citation_id']}", headers=alice_headers)
    assert source.status_code == 200, source.text
    source_body = source.json()
    assert source_body["accessible"] is True
    assert marker in source_body["title"] and "学籍登记" in source_body["quote"]

    # B / 管理员：真实 HTTP 越权全部 404，且不出现任何私有标记。
    for username in ("privacy-bob", "privacy-root"):
        headers = _login(client, db_session, username)
        if username == "privacy-bob":
            for path in (
                f"{API}/library/{document_id}",
                f"{API}/library/{document_id}?version={version_id}",
                f"{API}/sources/{citations[0]['citation_id']}",
            ):
                response = client.get(path, headers=headers)
                _assert_generic_404(response, marker, "学籍登记")
            deleted = client.delete(f"{API}/personal-documents/{document_id}", headers=headers)
            _assert_generic_404(deleted, marker)
            library = client.get(f"{API}/library?scope=personal", headers=headers)
            assert library.status_code == 200
            _absent([marker], library.json())
            assert document_id not in {item["id"] for item in library.json()["items"]}
        else:
            # 管理员角色不自动继承个人资料；管理端也不存在私人导出/阅读后门。
            for path in (
                f"{API}/library/{document_id}",
                f"{API}/admin/documents/{document_id}",
                f"{API}/admin/versions/{version_id}",
                f"{API}/admin/versions/{version_id}/preview",
            ):
                response = client.get(path, headers=headers)
                assert response.status_code in {403, 404}, (path, response.status_code)
                _absent([marker, "学籍登记"], response.json())

    # B 也不能把 A 的版本挂到自己名下（document_id 复用桥）：
    # 上传接口本身不接收 document_id，服务层按同一归属边界拒绝。
    bob = _actor_of(db_session, "privacy-bob")
    with pytest.raises(Exception) as bridge_exc:
        _ingest(
            bob,
            db_session,
            scope="personal",
            text="# BRIDGE-PRIVATE\n\n借用正文\n".encode("utf-8"),
            title="借用",
            document_id=document_id,
        )
    assert getattr(bridge_exc.value, "code", "") == "NOT_FOUND"
    assert getattr(bridge_exc.value, "detail", {}) == {}

    # 管理员按个人 ID 拿文档/版本：404 且与不存在 ID 同文案；B 作为学生不得进入管理端。
    # （管理员 Cookie 会话已在上面循环中验证 overview/router 通过。）
    root_headers = _login(client, db_session, "privacy-root")
    for template, real_id in (
        (f"{API}/admin/documents/{{}}", document_id),
        (f"{API}/admin/versions/{{}}", version_id),
    ):
        missing = client.get(template.format(999_999), headers=root_headers)
        assert missing.status_code == 404, (template, missing.text)
        owned = client.get(template.format(real_id), headers=root_headers)
        assert owned.status_code == 404, (template, owned.text)
        assert owned.json()["message"] == missing.json()["message"]
        _absent([marker], owned.json())
    bob_headers = _login(client, db_session, "privacy-bob")
    assert client.get(f"{API}/admin/versions/{version_id}", headers=bob_headers).status_code == 404

    # 本人删除仍成功；A 删除后 reader 立即 404，B 依旧 404。
    alice_headers = _login(client, db_session, "privacy-alice")
    deleted = client.delete(f"{API}/personal-documents/{document_id}", headers=alice_headers)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["document_id"] == document_id
    assert client.get(f"{API}/library/{document_id}", headers=alice_headers).status_code == 404
    # 重复删除同一 ID：已删除文档不属于可访问域，返回同一 404，不泄漏已删对象。
    again = client.delete(f"{API}/personal-documents/{document_id}", headers=alice_headers)
    _assert_generic_404(again, marker)


def test_personal_published_still_only_owner_and_campus_ready_never_usable(db_session, synthetic_accounts):
    alice = _actor_of(db_session, "privacy-alice")
    root = _actor_of(db_session, "privacy-root")

    personal = _ingest(alice, db_session, scope="personal", text=_synthetic_text(_marker("ALICE-PUB"), "奖学金"), title="个人已发布")
    # 个人发布只经本人材料库语义（这里直接落状态），不走管理端发布。
    personal_version = db_session.get(DocumentVersion, personal["version"]["id"])
    personal_version.status = "published"
    db_session.commit()

    campus = _ingest(root, db_session, scope="campus", text=_synthetic_text(_marker("CAMPUS-READY"), "选课"), title="校园待审")
    assert campus["version"]["status"] == "ready"

    alice_view = knowledge.resolve_access(alice, db_session, "personal")
    assert personal["version"]["id"] in alice_view["usable_version_ids"]

    bob = _actor_of(db_session, "privacy-bob")
    bob_view = knowledge.resolve_access(bob, db_session, "personal")
    assert bob_view["usable_version_ids"] == []
    assert personal["document"]["id"] not in {v["document_id"] for v in bob_view["versions"]}

    # 管理员角色不继承学生的个人视图。
    admin_view = knowledge.resolve_access(root, db_session, "personal")
    assert admin_view["usable_version_ids"] == []

    campus_view = knowledge.resolve_access(bob, db_session, "campus")
    assert campus["version"]["id"] not in campus_view["usable_version_ids"]
    assert campus["document"]["id"] not in {v["document_id"] for v in campus_view["versions"]}

    # 未知 scope 拒绝，不返回任何 documents。
    with pytest.raises(Exception) as excinfo:
        knowledge.resolve_access(alice, db_session, "everything")
    assert "未知" in str(excinfo.value)


def test_unknown_scope_is_rejected_by_reader_library_and_scope_resolvers(client, db_session, synthetic_accounts):
    """未知 scope 不得被 reader/library/resolve_access 当成校园分支放行。"""
    alice = _actor_of(db_session, "privacy-alice")
    marker = _marker("ALICE-UNKNOWN-SCOPE")
    uploaded = _ingest(alice, db_session, scope="personal", text=_synthetic_text(marker, "学籍"), title=marker)
    document = db_session.get(Document, uploaded["document"]["id"])
    version = db_session.get(DocumentVersion, uploaded["version"]["id"])

    # 未知 scope 在列表/解析入口保持既有 422(VALIDATION_ERROR) 拒绝语义，且不返回任何文档。
    headers = _login(client, db_session, "privacy-alice")
    for scope in ("unknown-domain", "everything"):
        with pytest.raises(AppError) as scope_exc:
            knowledge.resolve_access(alice, db_session, scope)
        assert scope_exc.value.status_code == 422
        with pytest.raises(AppError) as list_exc:
            knowledge.list_library(alice, db_session, scope)
        assert list_exc.value.status_code == 422
        listed = client.get(f"{API}/library", params={"scope": scope}, headers=headers)
        assert listed.status_code == 422, (scope, listed.text)
        _absent([marker], listed.json())

    # 落库层的异常 scope + 已发布版本：reader 必须拒绝，不能落入「非个人即校园」兜底。
    document.scope = "unknown-domain"
    version.status = "published"
    db_session.commit()

    expected = AppError("NOT_FOUND", "该记录不存在或已不可访问", 404)
    with pytest.raises(AppError) as excinfo:
        knowledge.get_reader_document(alice, db_session, document.id)
    assert excinfo.value.status_code == expected.status_code
    assert excinfo.value.code == expected.code
    assert excinfo.value.message == expected.message
    assert excinfo.value.detail == {}

    reader = client.get(f"{API}/library/{document.id}", headers=headers)
    assert reader.status_code == 404, reader.text
    assert _body_without_request_id(reader) == _GENERIC_404
    _absent([marker, "学籍"], reader.json())

    # 恢复为合法个人 scope 后，本人 reader 依旧可用（拒绝未知 scope 不误伤正常路径）。
    document.scope = "personal"
    version.status = "ready"
    db_session.commit()
    ok = client.get(f"{API}/library/{document.id}", headers=headers)
    assert ok.status_code == 200, ok.text
    assert marker in json.dumps(ok.json(), ensure_ascii=False)


def test_source_rejects_unknown_scope_citation_for_non_owner(client, db_session, synthetic_accounts):
    """source 的归属边界不按「非个人即校园」兜底：未知 scope 的引用对非法请求者同样 404。"""
    alice = _actor_of(db_session, "privacy-alice")
    marker = _marker("ALICE-UNKNOWN-SOURCE")
    uploaded = _ingest(alice, db_session, scope="personal", text=_synthetic_text(marker, "借阅"), title=marker)
    version = db_session.get(DocumentVersion, uploaded["version"]["id"])
    conversation = Conversation(user_id=alice.user_id, scope="personal", title=marker)
    db_session.add(conversation)
    db_session.flush()
    message = Message(conversation_id=conversation.id, role="assistant", content=f"回答{marker}", answer_status="answered")
    db_session.add(message)
    db_session.flush()
    citation = MessageCitation(
        message_id=message.id,
        chunk_id=db_session.scalar(select(DocumentChunk.id).where(DocumentChunk.version_id == version.id)),
        version_id=version.id,
        citation_no=1,
        title_snapshot=marker,
        publisher_snapshot="本人上传",
        version_no_snapshot=version.version_no,
        scope_snapshot="personal",
        locator_snapshot="{}",
        quote_snapshot=f"正文{marker}",
    )
    db_session.add(citation)
    document = db_session.get(Document, uploaded["document"]["id"])
    document.scope = "unknown-domain"
    db_session.commit()

    with pytest.raises(AppError) as excinfo:
        knowledge.get_source(alice, db_session, citation.id)
    assert excinfo.value.code == "NOT_FOUND"

    bob_headers = _login(client, db_session, "privacy-bob")
    response = client.get(f"{API}/sources/{citation.id}", headers=bob_headers)
    assert response.status_code == 404, response.text
    _absent([marker], response.json())


def test_campus_published_rules_preserved_and_withdrawn_citation_is_masked(client, db_session, synthetic_accounts):
    root = _actor_of(db_session, "privacy-root")
    bob = _actor_of(db_session, "privacy-bob")
    alice = _actor_of(db_session, "privacy-alice")
    marker = _marker("CAMPUS-PUB")

    # 适用年级 = Bob 的 2024级；Alice 不适用但能看到、被标记不可用。
    campus = _ingest(root, db_session, scope="campus", text=_synthetic_text(marker, "重修"), title="校园重修细则")
    version = db_session.get(DocumentVersion, campus["version"]["id"])
    version.grades_json = json.dumps(["2024级"], ensure_ascii=False)
    db_session.commit()
    _publish(root, db_session, version.id)

    bob_view = knowledge.resolve_access(bob, db_session, "campus")
    assert version.id in bob_view["usable_version_ids"]
    alice_view = knowledge.resolve_access(alice, db_session, "campus")
    assert version.id not in alice_view["usable_version_ids"]
    assert any(b["id"] == version.id and b["reason"] == "grade_mismatch" for b in alice_view["blocked"])

    # 合法校园问答路径仍可用。
    headers = _login(client, db_session, "privacy-bob")
    conversation = client.post(f"{API}/conversations", json={"scope": "campus"}, headers=headers).json()
    sent = client.post(
        f"{API}/conversations/{conversation['id']}/messages",
        json={"content": "重修需要怎么办理？", "client_request_id": "req-bob-campus-01"},
        headers=headers,
    )
    assert sent.status_code == 200, sent.text
    citation = sent.json()["assistant"]["citations"][0]

    knowledge.withdraw_version(root, db_session, version.id, "换新版本")
    source = client.get(f"{API}/sources/{citation['citation_id']}", headers=headers)
    assert source.status_code == 200, source.text
    assert source.json()["state"] == "withdrawn"
    assert source.json()["accessible"] is False
    assert source.json()["quote"] == "" and source.json()["locator"] == {}
    assert source.json()["source_ref"]["source_id"] is None
    assert marker not in source.text


# ---------------------------------------------------------------------------
# c2 管理 ID 边界
# ---------------------------------------------------------------------------
def _admin_id_matrix(client, headers, *, document_id, version_id, task_id, foreign_version_id):
    return [
        ("GET", f"{API}/admin/versions/{version_id}", None),
        ("PATCH", f"{API}/admin/versions/{version_id}", {"publisher": "篡改"}),
        ("GET", f"{API}/admin/versions/{version_id}/preview", None),
        ("POST", f"{API}/admin/versions/{version_id}/publish", {"replaces_version_ids": []}),
        ("POST", f"{API}/admin/versions/{version_id}/withdraw", {"reason": "越权"}),
        ("POST", f"{API}/admin/versions/{version_id}/retry", None),
        ("GET", f"{API}/admin/tasks/{task_id}", None),
        ("GET", f"{API}/admin/documents/{document_id}", None),
        # 替换 ID 桥：把校园版本挂到私有版本上无效。
        ("POST", f"{API}/admin/versions/{foreign_version_id}/publish",
         {"replaces_version_ids": [version_id]}),
    ]


def test_admin_id_paths_reject_personal_targets_without_mutation(client, db_session, synthetic_accounts):
    alice = _actor_of(db_session, "privacy-alice")
    root = _actor_of(db_session, "privacy-root")
    marker = _marker("ALICE-ADMIN")

    personal = _ingest(alice, db_session, scope="personal", text=_synthetic_text(marker, "学籍"), title=marker)
    personal_version = personal["version"]["id"]
    personal_document = personal["document"]["id"]
    task_id = db_session.scalar(
        select(IngestionTask.id).where(IngestionTask.version_id == personal_version)
    )
    campus = _ingest(root, db_session, scope="campus", text=_synthetic_text(_marker("CAMPUS-OK"), "选课"), title="校园正常")
    campus_ready = campus["version"]["id"]

    headers = _login(client, db_session, "privacy-root")
    before = _state(db_session)
    files_before = _files(Path(settings.file_storage_root))

    matrix = _admin_id_matrix(
        client,
        headers,
        document_id=personal_document,
        version_id=personal_version,
        task_id=task_id,
        foreign_version_id=campus_ready,
    )
    for method, path, payload in matrix:
        response = client.request(method, path, json=payload, headers=headers)
        _assert_generic_404(response, marker, "学籍")
    # 与同路由的不存在 ID 逐字段一致（只排除每次请求不同的 request_id），
    # 否则「存在但非校园」与「不存在」的文案差异本身就泄露存在性。
    pairs = [
        ("GET", f"{API}/admin/versions/{{}}", None),
        ("PATCH", f"{API}/admin/versions/{{}}", {"publisher": "篡改"}),
        ("GET", f"{API}/admin/versions/{{}}/preview", None),
        ("POST", f"{API}/admin/versions/{{}}/publish", {"replaces_version_ids": []}),
        ("POST", f"{API}/admin/versions/{{}}/withdraw", {"reason": "越权"}),
        ("POST", f"{API}/admin/versions/{{}}/retry", None),
        ("GET", f"{API}/admin/tasks/{{}}", None),
    ]
    for method, template, payload in pairs:
        identifier = task_id if "/tasks/" in template else personal_version
        owned = client.request(method, template.format(identifier), json=payload, headers=headers)
        absent = client.request(method, template.format(999_999), json=payload, headers=headers)
        assert owned.status_code == absent.status_code == 404, (template, owned.text, absent.text)
        assert _body_without_request_id(owned) == _body_without_request_id(absent), template
        assert _body_without_request_id(owned) == _GENERIC_404, (template, owned.text)

    bridge = client.post(
        f"{API}/admin/documents/{personal_document}/versions",
        files={"file": ("bridge.md", b"# bridge\n\nbridge body\n", "text/markdown")},
        data={"publisher": "重庆文理学院"},
        headers=headers,
    )
    _assert_generic_404(bridge, marker)

    payload = _state(db_session)
    assert payload["versions"] == before["versions"]
    assert payload["tasks"] == before["tasks"]
    assert payload["feedback"] == before["feedback"]
    assert payload["audit_count"] == before["audit_count"]
    assert _files(Path(settings.file_storage_root)) == files_before

    # 服务层 helper 直接调用同样拒绝，不只路由挡。
    with pytest.raises(Exception) as exc:
        knowledge.publish_version(root, db_session, personal_version, [])
    assert "not" in str(exc).lower() or "不存在" in str(exc)
    with pytest.raises(Exception):
        knowledge.withdraw_version(root, db_session, personal_version, "越权")
    with pytest.raises(Exception):
        knowledge.retry_build(root, db_session, personal_version)

    # 合法校园发布仍成功；桥接被拒绝后私有版本保持原状，校园版本照常发布。
    preview = client.get(f"{API}/admin/versions/{campus_ready}/preview", headers=headers)
    assert preview.status_code == 200, preview.text
    published = client.post(
        f"{API}/admin/versions/{campus_ready}/publish",
        json={"replaces_version_ids": []},
        headers=headers,
    )
    assert published.status_code == 200, published.text
    assert db_session.get(DocumentVersion, personal_version).status == "ready"


def test_admin_valid_campus_operations_still_work(client, db_session, synthetic_accounts):
    root = _actor_of(db_session, "privacy-root")
    headers = _login(client, db_session, "privacy-root")
    campus = _ingest(root, db_session, scope="campus", text=_synthetic_text(_marker("CAMPUS-FULL"), "考试"), title="校园考试")
    version_id = campus["version"]["id"]

    assert client.get(f"{API}/admin/versions/{version_id}", headers=headers).status_code == 200
    patched = client.patch(
        f"{API}/admin/versions/{version_id}",
        json={"publisher": "教务处", "grades": ["2023级"]},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["publisher"] == "教务处"
    assert client.get(f"{API}/admin/versions/{version_id}/preview", headers=headers).status_code == 200
    published = client.post(f"{API}/admin/versions/{version_id}/publish", json={}, headers=headers)
    assert published.status_code == 200
    withdrawn = client.post(
        f"{API}/admin/versions/{version_id}/withdraw", json={"reason": "测试下架"}, headers=headers
    )
    assert withdrawn.status_code == 200
    assert withdrawn.json()["status"] == "withdrawn"


# ---------------------------------------------------------------------------
# c3 列表 / 反馈 / 去重
# ---------------------------------------------------------------------------
def _seed_personal_personal_and_campus(db_session, synthetic_accounts):
    alice = _actor_of(db_session, "privacy-alice")
    bob = _actor_of(db_session, "privacy-bob")
    root = _actor_of(db_session, "privacy-root")
    shared = _synthetic_text(_marker("SHARED-BYTES"), "相同的字节")
    a = _ingest(alice, db_session, scope="personal", text=shared, title="A 相同文件")
    b = _ingest(bob, db_session, scope="personal", text=shared, title="B 相同文件")
    campus = _ingest(root, db_session, scope="campus", text=shared, title="校园相同文件")
    return {"a": a, "b": b, "campus": campus, "alice": alice, "bob": bob, "root": root}


def test_dedup_is_scoped_to_authorized_domain(db_session, synthetic_accounts):
    seeded = _seed_personal_personal_and_campus(db_session, synthetic_accounts)
    a, b, campus = seeded["a"], seeded["b"], seeded["campus"]
    assert a["document"]["id"] != b["document"]["id"] != campus["document"]["id"]
    assert a["document"]["id"] != campus["document"]["id"]

    # 同一授权域内保留既有重复语义：A 再传相同字节 → DUPLICATE_FILE，指向 A 自己的对象。
    with pytest.raises(Exception) as exc:
        _ingest(
            seeded["alice"],
            db_session,
            scope="personal",
            text=_synthetic_text(_marker("SHARED-BYTES"), "相同的字节"),
            title="A 重复",
        )
    error = exc.value
    assert getattr(error, "code", "") == "DUPLICATE_FILE"
    assert error.detail["document_id"] == a["document"]["id"]
    assert error.detail["version_id"] == a["version"]["id"]

    # 校园重复同样稳定。
    with pytest.raises(Exception) as exc2:
        _ingest(seeded["root"], db_session, scope="campus",
                text=_synthetic_text(_marker("SHARED-BYTES"), "相同的字节"), title="校园重复")
    assert exc2.value.detail["document_id"] == campus["document"]["id"]


def test_personal_duplicate_does_not_leak_other_students_id_and_unauthorized_reuse_is_404(
    client, db_session, synthetic_accounts
):
    alice = _actor_of(db_session, "privacy-alice")
    marker = _marker("ALICE-DEDUP")
    text = _synthetic_text(marker, "成绩复核")
    his = _ingest(alice, db_session, scope="personal", text=text, title=marker)

    headers = _login(client, db_session, "privacy-bob")
    # 1) B 上传与 A 完全相同的字节：B 不收到 A 的 document/version ID。
    #    （B 自带标题，标记只存在于 A 的正文/文件名中。）
    response = client.post(
        f"{API}/personal-documents",
        files={"file": ("copy.md", text, "text/markdown")},
        data={"title": "B 自己的标题", "category": "课程资料"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    created = response.json()
    assert created["document"]["id"] != his["document"]["id"]
    _absent([marker], created)

    # 2) 服务层对未授权的 document_id 追加版本：先鉴权再查重，generic 404 且不含任何 ID。
    bob = _actor_of(db_session, "privacy-bob")
    with pytest.raises(Exception) as exc:
        _ingest(
            bob,
            db_session,
            scope="personal",
            text=text + b"extra",
            title=marker,
            document_id=his["document"]["id"],
        )
    assert getattr(exc.value, "code", "") == "NOT_FOUND"
    assert getattr(exc.value, "detail", {}) == {}

    # 3) 校园与个人碰撞：B 的字节已由 A 个人拥有；管理员上传相同字节得到独立校园对象。
    root_headers = _login(client, db_session, "privacy-root")
    campus = client.post(
        f"{API}/admin/documents",
        files={"file": ("campus.md", text, "text/markdown")},
        data={"title": "校园成绩复核"},
        headers=root_headers,
    )
    assert campus.status_code == 200, campus.text
    _absent([marker], campus.json())
    returned = campus.json()
    assert returned["document"]["id"] != his["document"]["id"]
    assert returned["version"]["id"] != his["version"]["id"]
    assert returned["document"]["scope"] == "campus"

    # 4) A 自己再传相同字节仍然是自己的 DUPLICATE_FILE。
    alice_headers = _login(client, db_session, "privacy-alice")
    dup = client.post(
        f"{API}/personal-documents",
        files={"file": ("again.md", text, "text/markdown")},
        data={"title": marker, "category": "课程资料"},
        headers=alice_headers,
    )
    assert dup.status_code == 409, dup.text
    assert dup.json()["detail"]["document_id"] == his["document"]["id"]


def _make_conversation_with_feedback(db_session, username: str, *, scope: str, marker: str) -> int:
    user = db_session.scalar(select(User).where(User.username == username))
    conversation = Conversation(user_id=user.id, scope=scope, title=marker)
    db_session.add(conversation)
    db_session.flush()
    message = Message(conversation_id=conversation.id, role="assistant", content=f"回答正文{marker}", answer_status="answered")
    db_session.add(message)
    db_session.flush()
    record = Feedback(message_id=message.id, user_id=user.id, rating="down", comment=f"反馈{marker}")
    db_session.add(record)
    db_session.commit()
    return record.id


def test_admin_lists_and_feedback_exclude_personal_objects(client, db_session, synthetic_accounts):
    # 私有资产：个人文档 + 不可见失败任务 + 私人会话/反馈。
    alice = _actor_of(db_session, "privacy-alice")
    marker = _marker("ALICE-LIST")
    personal = _ingest(alice, db_session, scope="personal", text=_synthetic_text(marker, "借阅"), title=marker)
    personal_version = db_session.get(DocumentVersion, personal["version"]["id"])
    personal_version.status = "failed"
    personal_version.build_state = "failed"
    personal_task = db_session.scalar(select(IngestionTask).where(IngestionTask.version_id == personal_version.id))
    personal_task.status = "failed"
    personal_task.stage = "failed"
    personal_task.error_message = f"错误{marker}"
    db_session.commit()

    # 管理员看到的失败任务列表不能包含个人任务，计数与列表一致。
    root_headers = _login(client, db_session, "privacy-root")
    overview = client.get(f"{API}/admin/overview", headers=root_headers).json()
    assert overview["failed_list"] == []
    assert client.get(f"{API}/admin/tasks?status=failed", headers=root_headers).json()["total"] == 0

    # 管理员按个人版本 ID 重试：404 且不切换任务为 running。
    retried = client.post(f"{API}/admin/versions/{personal_version.id}/retry", headers=root_headers)
    _assert_generic_404(retried, marker)
    db_session.expire_all()
    refreshed = db_session.get(IngestionTask, personal_task.id)
    assert refreshed.status == "failed" and refreshed.attempt == 1
    assert db_session.get(DocumentVersion, personal_version.id).status == "failed"

    personal_feedback = _make_conversation_with_feedback(db_session, "privacy-alice", scope="personal", marker=marker)

    # 合法校园资产：一条 pending 反馈与查询是否还包括。
    _make_conversation_with_feedback(db_session, "privacy-root", scope="campus", marker=_marker("ROOT-CAMPUS"))

    headers = _login(client, db_session, "privacy-root")
    rejected = [marker, "借阅"]
    for path in (
        f"{API}/admin/overview",
        f"{API}/admin/documents",
        f"{API}/admin/documents?status=failed",
        f"{API}/admin/tasks",
        f"{API}/admin/tasks?status=failed",
        f"{API}/admin/feedback",
        f"{API}/admin/knowledge-gaps",
        f"{API}/admin/messages",
    ):
        response = client.get(path, headers=headers)
        assert response.status_code == 200, (path, response.text)
        _absent(rejected, response.json())

    overview = client.get(f"{API}/admin/overview", headers=headers).json()
    tasks = client.get(f"{API}/admin/tasks?status=failed", headers=headers).json()
    feedback = client.get(f"{API}/admin/feedback", headers=headers).json()
    assert overview["failed_tasks"] == 0
    assert tasks["total"] == 0
    assert feedback["total"] == 1  # 只剩校园反馈

    before = _state(db_session)
    patch = client.patch(
        f"{API}/admin/feedback/{personal_feedback}",
        json={"status": "resolved", "resolution": "越权处理"},
        headers=headers,
    )
    _assert_generic_404(patch, marker)
    assert _state(db_session)["feedback"] == before["feedback"]

    # 合法校园反馈仍可处理。
    campus_feedback = feedback["items"][0]["id"]
    resolved = client.patch(
        f"{API}/admin/feedback/{campus_feedback}",
        json={"status": "resolved", "resolution": "已处理"},
        headers=headers,
    )
    assert resolved.status_code == 200, resolved.text


# ---------------------------------------------------------------------------
# c4 回归保护：现有功能不被关闭
# ---------------------------------------------------------------------------
def test_campus_reader_and_library_remain_functional(client, db_session, synthetic_accounts):
    root = _actor_of(db_session, "privacy-root")
    campus = _ingest(root, db_session, scope="campus", text=_synthetic_text(_marker("CAMPUS-LIB"), "选课"), title="校园选课")
    _publish(root, db_session, campus["version"]["id"])

    headers = _login(client, db_session, "privacy-bob")
    library = client.get(f"{API}/library?scope=campus", headers=headers)
    assert library.status_code == 200
    assert campus["document"]["id"] in {item["id"] for item in library.json()["items"]}
    reader = client.get(f"{API}/library/{campus['document']['id']}", headers=headers)
    assert reader.status_code == 200, reader.text
    assert "选课" in json.dumps(reader.json(), ensure_ascii=False)

    # legacy: ?version=<campus version id> 可查看未发布的 ready（阅读器字段语义保持）。
    ready = _ingest(root, db_session, scope="campus", text=_synthetic_text(_marker("CAMPUS-READY2"), "社团"), title="校园社团")
    reader2 = client.get(f"{API}/library/{ready['document']['id']}?version={ready['version']['id']}", headers=headers)
    assert reader2.status_code == 404  # 未发布版本不对外
