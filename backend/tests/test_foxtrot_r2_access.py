"""P0-2 ordinary reads share the same identity, version and snapshot boundary."""
from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from tests.owner_support import Actor
from app.auth.service import create_session
from app.core.clock import clock
from app.core.errors import AppError
from app.core.storage import storage
from app.db.models import (CitationClickLog, Conversation, Document, DocumentChunk,
                           DocumentVersion, Message, MessageCitation, School, User)
from app.knowledge import service
from app.knowledge.sources import build_source_ref
from app.settings.routes import ProfilePatch, patch_profile


@pytest.fixture
def reader(db_session, monkeypatch, client):
    today = date(2026, 12, 15)
    monkeypatch.setattr(clock, "local_date", lambda moment=None: today)
    for school_id in (3442, 9999):
        school = db_session.get(School, school_id)
        if school is None:
            db_session.add(School(id=school_id, code=str(school_id), name=f"合成学校{school_id}",
                                  has_campus_kb=True, is_active=True))
        else:
            school.has_campus_kb = school.is_active = True
    user = User(username="r2_reader", password_hash="synthetic", role="student", status="active",
                display_name="合成读者", department="学院甲", grade="2024级", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    other = User(username="r2_other", password_hash="synthetic", role="student", status="active",
                 display_name="另一读者", school_id=9999, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add_all([user, other])
    db_session.commit()
    actor = Actor(user.id, user.role, 0, user.status, user.username, user.display_name,
                  user.department, user.grade, user.school_id)
    return db_session, actor, user, other, today


def _version(reader, *, document=None, scope="campus", version_no=1, **changes):
    db, actor, user, other, today = reader
    if document is None:
        document = Document(title="合成校规", scope=scope, status="active",
                            school_id=3442 if scope == "campus" else None,
                            owner_id=user.id if scope == "personal" else None)
        db.add(document)
        db.flush()
    raw = b"%PDF-1.4\nsynthetic authorization bytes\n%%EOF"
    values = dict(document_id=document.id, version_no=version_no,
                  status="published" if scope == "campus" else "ready", publisher="合成发布者",
                  effective_at=today - timedelta(days=2), source_url="https://example.invalid/original",
                  file_type="pdf", file_name="private-original.pdf", file_hash=hashlib.sha256(raw).hexdigest(),
                  file_path=storage.put_bytes(raw, suffix=".pdf"), departments_json='["学院甲"]',
                  grades_json='["2024级"]', chunk_count=1, build_state="succeeded")
    values.update(changes)
    version = DocumentVersion(**values)
    db.add(version)
    db.flush()
    chunk = DocumentChunk(version_id=version.id, chunk_index=0, content="不得再暴露的原文",
                          locator_json='{"type":"page","page":1}')
    db.add(chunk)
    db.commit()
    return document, version, chunk


@pytest.mark.parametrize("field,value", [
    ("school_id", 9999),
    ("role", "admin"), ("username", "replacement"), ("owner_id", 123),
    ("target_track", "kaoyan"), ("school_verified_type", "verified"),
])
def test_profile_rejects_every_non_preference_identity_field(field, value):
    with pytest.raises(ValidationError):
        ProfilePatch.model_validate({"display_name": "允许的名字", field: value})


def test_profile_accepts_only_display_major_and_nullable_graduation_year(reader):
    db, actor, user, other, today = reader
    result = patch_profile(ProfilePatch(display_name="新名字", major="新专业", graduation_year=None), actor, db)
    assert result["display_name"] == "新名字" and result["major"] == "新专业"
    assert result["graduation_year"] is None
    assert result["department"] == "学院甲" and result["grade"] == "2024级"
    assert result["school_id"] == 3442


@pytest.mark.parametrize("changes,reason", [
    ({"effective_at": date(2026, 12, 16)}, "source_not_effective"),
    ({"expires_at": date(2026, 12, 14)}, "source_expired"),
    ({"departments_json": '["学院乙"]'}, "source_not_applicable"),
    ({"grades_json": '["2023级"]'}, "source_not_applicable"),
    ({"departments_json": '{"malformed":true}'}, "source_not_applicable"),
    ({"status": "withdrawn"}, "source_withdrawn"),
    ({"status": "ready"}, "source_not_effective"),
])
def test_restricted_versions_are_absent_from_reader_library_retrieval_and_files(reader, changes, reason):
    db, actor, *_ = reader
    document, version, _ = _version(reader, **changes)
    assert version.id not in service.resolve_access(actor, db, "campus")["usable_version_ids"]
    assert service.list_library(actor, db, "campus") == []
    for requested_version in (None, version.id):
        for read in (service.get_reader_document, service.require_pdf_file):
            with pytest.raises(AppError) as error:
                read(actor, db, document.id, requested_version)
            assert error.value.status_code == 404
    source = build_source_ref(actor, db, "knowledge_version", version.id)
    assert source["usable"] is False and source["block_reason"] == reason
    for name in ("source_id", "source_url", "file_name", "file_sha256"):
        assert source[name] is None


def test_default_selection_and_version_diff_exclude_inapplicable_versions(reader):
    db, actor, *_ = reader
    document, visible, _ = _version(reader, version_no=2)
    _, hidden_previous, _ = _version(reader, document=document, version_no=1, grades_json='["2023级"]')
    _, hidden_latest, _ = _version(reader, document=document, version_no=3, grades_json='["2025级"]')
    result = service.get_reader_document(actor, db, document.id)
    assert result["version"]["id"] == visible.id
    assert [item["id"] for item in result["versions"]] == [visible.id]
    assert result["previous_version_no"] is None and result["version_changes"] == []
    listing = service.list_library(actor, db, "campus")[0]
    assert listing["latest_version"]["id"] == visible.id
    assert [item["id"] for item in listing["versions"]] == [visible.id]
    assert service.require_pdf_file(actor, db, document.id)[1].id == visible.id


@pytest.mark.parametrize("foreign", ["wrong_school", "null_school", "other_owner"])
def test_wrong_school_and_other_owner_are_identical_404_including_admin(reader, foreign):
    db, actor, user, other, today = reader
    document, version, _ = _version(reader, scope="personal" if foreign == "other_owner" else "campus")
    if foreign == "other_owner":
        document.owner_id = other.id
    else:
        document.school_id = 9999 if foreign == "wrong_school" else None
    db.commit()
    for role in ("student", "admin"):
        actor.role = role
        for read in (lambda: service.get_reader_document(actor, db, document.id, version.id),
                     lambda: service.require_pdf_file(actor, db, document.id, version.id),
                     lambda: build_source_ref(actor, db, "knowledge_version", version.id)):
            with pytest.raises(AppError) as error:
                read()
            assert error.value.status_code == 404


@pytest.mark.parametrize("method,headers", [("GET", {}), ("HEAD", {}), ("GET", {"Range": "bytes=0-8"}),
                                            ("HEAD", {"Range": "bytes=0-8", "If-Range": '"old"'})])
@pytest.mark.parametrize("restriction", ["withdrawn", "future", "mismatch", "wrong_school"])
def test_file_http_rechecks_explicit_version_before_headers(reader, client, method, headers, restriction):
    db, actor, user, other, today = reader
    document, version, _ = _version(reader)
    from tests.owner_support import login_headers
    login_headers(client, user)
    if restriction == "withdrawn":
        version.status = "withdrawn"
    elif restriction == "future":
        version.effective_at = today + timedelta(days=1)
    elif restriction == "mismatch":
        version.grades_json = '["2023级"]'
    else:
        document.school_id = 9999
    db.commit()
    result = client.request(method, f"/api/v1/library/{document.id}/file?version={version.id}",
                            headers=headers)
    assert result.status_code == 404
    for name in ("etag", "accept-ranges", "content-range", "content-disposition"):
        assert name not in result.headers


def test_withdrawn_citation_keeps_metadata_and_clears_every_content_path(reader):
    db, actor, user, other, today = reader
    document, version, chunk = _version(reader)
    conversation = Conversation(user_id=user.id, scope="campus")
    db.add(conversation)
    db.flush()
    message = Message(conversation_id=conversation.id, role="assistant", answer_status="answered", content="历史回答")
    db.add(message)
    db.flush()
    citation = MessageCitation(message_id=message.id, citation_no=1, chunk_id=chunk.id, version_id=version.id,
                               title_snapshot=document.title, version_no_snapshot=version.version_no,
                               publisher_snapshot=version.publisher, scope_snapshot="campus",
                               quote_snapshot=chunk.content, locator_snapshot=chunk.locator_json)
    db.add(citation)
    version.status = "withdrawn"
    version.withdraw_reason = "合成撤回原因"
    db.commit()
    result = service.get_source(actor, db, citation.id)
    assert result["accessible"] is result["usable"] is False
    assert result["state"] == "withdrawn" and result["withdrawn_reason"] == "合成撤回原因"
    assert result["title"] == document.title and result["version_no"] == version.version_no
    assert result["quote"] == "" and result["locator"] == {} and result["locator_text"] == ""
    for key in ("source_url", "source_id", "document_id", "version_id"):
        assert result[key] is None
    assert result["source_ref"]["usable"] is False
    assert result["source_ref"]["source_id"] is None
    assert db.query(CitationClickLog).count() == 0


def test_personal_only_ready_published_versions_are_readable(reader):
    db, actor, *_ = reader
    document, version, _ = _version(reader, scope="personal", status="ready")
    assert service.get_reader_document(actor, db, document.id, version.id)["version"]["id"] == version.id
    version.status = "draft"
    db.commit()
    assert service.list_library(actor, db, "personal") == []
    with pytest.raises(AppError) as error:
        service.get_reader_document(actor, db, document.id, version.id)
    assert error.value.status_code == 404


def test_preview_shows_pending_only_to_same_school_and_hides_withdrawn_content(reader):
    from app.admin.routes import preview_version

    db, actor, *_ = reader
    document, version, chunk = _version(reader, status="ready")
    assert preview_version(version.id, actor, db)["chunks"][0]["content"] == chunk.content
    version.status = "withdrawn"
    db.commit()
    view = preview_version(version.id, actor, db)
    assert view["chunks"] == [] and view["version"]["status"] == "withdrawn"
    assert version.source_url not in json.dumps(view) and version.file_name not in json.dumps(view)
    document.school_id = 9999
    db.commit()
    with pytest.raises(AppError) as missing:
        preview_version(version.id, actor, db)
    assert missing.value.status_code == 404


def test_history_does_not_return_private_snapshot_or_withdrawn_extracts(reader):
    from app.conversations.service import get_conversation

    db, actor, user, *_ = reader
    document, version, chunk = _version(reader)
    conversation = Conversation(user_id=user.id, scope="campus")
    db.add(conversation)
    db.flush()
    message = Message(conversation_id=conversation.id, role="assistant", answer_status="answered",
                      content="摘录 [1] " + chunk.content,
                      query_snapshot_json=json.dumps({"scope": "campus", "usable_version_ids": [version.id],
                          "_profile": {"session_id": 123}, "versions": [{"id": version.id, "quote": chunk.content}]}))
    db.add(message)
    db.flush()
    db.add(MessageCitation(message_id=message.id, citation_no=1, chunk_id=chunk.id, version_id=version.id,
                           title_snapshot=document.title, scope_snapshot="campus", quote_snapshot=chunk.content,
                           locator_snapshot=chunk.locator_json))
    version.status = "withdrawn"
    db.commit()
    result = get_conversation(actor, db, conversation.id)
    serialized = json.dumps(result, ensure_ascii=False)
    assert chunk.content not in serialized and "_profile" not in serialized
    assert not result["snapshot"].get("usable_version_ids")
    citation = result["messages"][0]["citations"][0]
    assert citation["state"] == "withdrawn" and not citation["accessible"]
    assert citation["locator_text"] == "" and citation["source_ref"]["source_id"] is None


def test_export_and_feedback_share_withdrawn_answer_mask_and_skip_pending(reader):
    from app.admin.routes import list_feedback
    from app.conversations.service import submit_feedback
    from app.privacy.routes import export_data

    db, actor, user, other, _ = reader
    document, version, chunk = _version(reader)
    conversation = Conversation(user_id=user.id, scope="campus")
    db.add(conversation)
    db.flush()
    pending = Message(conversation_id=conversation.id, role="rag_pending", content="分体内部问题")
    message = Message(conversation_id=conversation.id, role="assistant", answer_status="answered",
                      content=chunk.content + " [1]")
    db.add_all([pending, message])
    db.flush()
    db.add(MessageCitation(message_id=message.id, citation_no=1, version_id=version.id,
                           chunk_id=chunk.id, title_snapshot=document.title, quote_snapshot=chunk.content))
    db.commit()
    submit_feedback(actor, db, message.id, "down", "outdated", "")
    assert list_feedback(actor=actor, db=db)["items"][0]["answer_preview"] == message.content
    version.status = "withdrawn"
    db.commit()
    assert list_feedback(actor=actor, db=db)["items"][0]["answer_preview"] == ""
    exported = json.loads(export_data(actor, db).body)["messages"]
    assert [(m["role"], m["content"]) for m in exported] == [("assistant", "")]
    actor.school_id = other.school_id
    with pytest.raises(AppError):
        list_feedback(actor=actor, db=db)


@pytest.mark.parametrize("cited", [True, False], ids=["citation", "uncited-input"])
def test_school_reassignment_masks_old_answer_without_losing_history_or_export(reader, client, cited):
    from app.conversations.service import submit_feedback

    db, actor, user, other, today = reader
    document, version, chunk = _version(reader, published_at=today)
    conversation = Conversation(user_id=user.id, scope="campus", title="旧校问答")
    db.add(conversation)
    db.flush()
    answer = Message(conversation_id=conversation.id, role="assistant", request_id="old-school",
                     answer_status="answered", reason_code="OK", content=chunk.content,
                     query_snapshot_json=json.dumps({"_input_version_ids": [version.id],
                         "_citation_count": int(cited), "usable_version_ids": [version.id]}))
    db.add(answer)
    db.flush()
    if cited:
        citation = MessageCitation(message_id=answer.id, citation_no=1, chunk_id=chunk.id,
            version_id=version.id, title_snapshot=document.title, version_no_snapshot=version.version_no,
            scope_snapshot="campus", publisher_snapshot=version.publisher, quote_snapshot=chunk.content,
            locator_snapshot=chunk.locator_json)
        db.add(citation)
    db.commit()
    submit_feedback(actor, db, answer.id, "down", "outdated", "")
    from tests.owner_support import login_headers
    student_headers = login_headers(client, user)
    url = f"/api/v1/conversations/{conversation.id}"
    assert client.get(url, headers=student_headers).json()["messages"][0]["content"] == chunk.content

    # Trusted reassignment, while the previous school's source continues to exist.
    document.school_id = other.school_id
    other.role = "admin"
    document.title = "改校后的旧校标题"
    version.publisher = "改校后的旧校发布者"
    db.commit()
    admin_headers = student_headers
    history = client.get(url, headers=student_headers)
    listing = client.get(url + "/messages", headers=student_headers)
    export = client.get("/api/v1/privacy/export", headers=student_headers)
    detail = client.get(f"/api/v1/admin/messages/{conversation.id}", headers=admin_headers)
    feedback = client.get("/api/v1/admin/feedback", headers=admin_headers)
    for response in (history, listing, export, detail, feedback):
        assert response.status_code == 200, response.text
        assert chunk.content not in response.text and document.title not in response.text
        assert version.publisher not in response.text and version.source_url not in response.text
    assert export.json()["messages"][0]["content"] == ""
    assert feedback.json()["items"][0]["answer_preview"] == ""
    assert history.json()["snapshot"]["usable_version_ids"] == []
    for row in (history.json()["messages"][0], listing.json()["items"][0], detail.json()["messages"][0]):
        assert row["content"] == "" and row["status"] == "answered"
        if cited:
            ref = row["citations"][0]
            assert ref["accessible"] is ref["usable"] is False
            assert ref["state"] == "school_unavailable" and ref["reason"] == "source_school_unavailable"
            assert ref["published_at"] == today.isoformat() and ref["effective_at"] == version.effective_at.isoformat()
            assert ref["locator_text"] == "" and ref["source_ref"]["source_id"] is None
            assert ref["source_ref"]["label"] == "合成校规 v1" and ref["source_ref"]["publisher"] == "合成发布者"
        else:
            assert row["citations"] == []
    if cited:
        assert client.get(f"/api/v1/sources/{citation.id}", headers=student_headers).status_code == 404
    assert client.get(f"/api/v1/sources/knowledge_version/{version.id}", headers=student_headers).status_code == 404
    db.refresh(answer)
    assert answer.content == chunk.content
