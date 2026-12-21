"""B10-1 c5-c8 source projections, availability, ownership and HTTP errors."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, datetime, timezone

import pytest

from tests.owner_support import Actor
from app.auth.service import hash_password
from app.core.clock import clock
from app.core.errors import AppError
from app.db.models import AcademicImportBatch, Document, DocumentVersion, User

API = "/api/v1"
ORIGIN = "http://127.0.0.1:8000"
PASSWORD = "b101-source-synthetic-password"
TODAY = date(2026, 11, 20)
CAPTURED = datetime(2026, 11, 1, 8, 30, 45)
SOURCE_KEYS = (
    "source_kind",
    "source_id",
    "label",
    "scope",
    "publisher",
    "source_url",
    "file_name",
    "file_sha256",
    "captured_at",
    "effective_at",
    "expires_at",
    "usable",
    "availability_status",
    "block_reason",
)


def _make_user(db, username="b101_source_owner", *, role="student"):
    user = User(
        username=username,
        password_hash=hash_password(PASSWORD),
        role=role,
        display_name="synthetic source owner",
        department="synthetic",
        grade="2026",
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add(user)
    db.commit()
    return user


def _actor(user):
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


def _login(client, user):
    from tests.owner_support import login_headers
    return login_headers(client, user)


def _make_version(
    db,
    user,
    *,
    scope="campus",
    document_status="active",
    version_status="published",
    effective_at=date(2026, 11, 1),
    expires_at=date(2026, 11, 30),
    empty_metadata=False,
):
    document = Document(
        title="合成来源资料",
        scope=scope,
        school_id=3442 if scope == "campus" else None,
        owner_id=user.id if scope == "personal" else None,
        status=document_status,
    )
    db.add(document)
    db.flush()
    version = DocumentVersion(
        document_id=document.id,
        version_no=3,
        status=version_status,
        publisher="" if empty_metadata else "合成发布机构",
        source_url="" if empty_metadata else "https://example.invalid/source",
        file_name="" if empty_metadata else "合成资料.txt",
        file_hash="" if empty_metadata else "a" * 64,
        effective_at=effective_at,
        expires_at=expires_at,
        created_at=CAPTURED,
        uploaded_by=user.id,
    )
    db.add(version)
    db.commit()
    return version


def _make_batch(
    db,
    user,
    *,
    scope="partial",
    status="committed",
    result_revision=1,
    with_file=True,
):
    batch = AcademicImportBatch(
        user_id=user.id,
        kind="grades",
        source_profile="p1_template",
        source_format="csv" if with_file else "json",
        term="2026-2027-1",
        scope=scope,
        status=status,
        preview_hash="b" * 64,
        adapter_version="p1-v1",
        base_revision=0,
        result_revision=result_revision,
        identity_status="unverified",
        created_at=CAPTURED,
        expires_at=datetime(2026, 11, 2, 8, 30, 45),
        source_file_name="合成成绩.csv" if with_file else None,
        source_file_sha256="c" * 64 if with_file else None,
    )
    db.add(batch)
    db.commit()
    return batch


def _assert_captured_at(value):
    assert isinstance(value, str)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    assert parsed == datetime(2026, 11, 1, 8, 30, 45, tzinfo=timezone.utc)


def _assert_availability(projection, usable, reason):
    assert tuple(projection) == SOURCE_KEYS
    assert projection["usable"] is usable
    assert projection["availability_status"] == (
        "usable" if usable else "blocked_by_source"
    )
    assert projection["block_reason"] == reason


@pytest.fixture
def source_today(monkeypatch):
    monkeypatch.setattr(clock, "local_date", lambda moment=None: TODAY)


@pytest.mark.parametrize("scope", ["partial", "full"])
@pytest.mark.parametrize("with_file", [True, False], ids=["file", "json"])
def test_c5_academic_http_projection_has_exact_order_and_personal_scope(
    client, db_session, scope, with_file
):
    user = _make_user(db_session)
    batch = _make_batch(db_session, user, scope=scope, with_file=with_file)
    _login(client, user)

    response = client.get(f"{API}/sources/academic_batch/{batch.id}")

    assert response.status_code == 200, response.text
    projection = response.json()
    assert tuple(projection) == SOURCE_KEYS
    _assert_captured_at(projection["captured_at"])
    assert {key: value for key, value in projection.items() if key != "captured_at"} == {
        "source_kind": "academic_batch",
        "source_id": batch.id,
        "label": "学业导入·grades·2026-2027-1",
        "scope": "personal",
        "publisher": None,
        "source_url": None,
        "file_name": "合成成绩.csv" if with_file else None,
        "file_sha256": "c" * 64 if with_file else None,
        "effective_at": None,
        "expires_at": None,
        "usable": True,
        "availability_status": "usable",
        "block_reason": None,
    }
    assert type(projection["source_id"]) is int


@pytest.mark.parametrize(
    ("scope", "version_status"),
    [("campus", "published"), ("personal", "ready"), ("personal", "published")],
)
def test_c6_knowledge_projection_preserves_source_metadata(
    client, db_session, source_today, scope, version_status
):
    from app.knowledge.sources import build_source_ref

    user = _make_user(db_session)
    version = _make_version(db_session, user, scope=scope, version_status=version_status)
    projection = build_source_ref(_actor(user), db_session, "knowledge_version", version.id)

    assert tuple(projection) == SOURCE_KEYS
    _assert_captured_at(projection["captured_at"])
    assert {key: value for key, value in projection.items() if key != "captured_at"} == {
        "source_kind": "knowledge_version",
        "source_id": version.id,
        "label": "合成来源资料 v3",
        "scope": scope,
        "publisher": "合成发布机构",
        "source_url": "https://example.invalid/source",
        "file_name": "合成资料.txt",
        "file_sha256": "a" * 64,
        "effective_at": "2026-11-01",
        "expires_at": "2026-11-30",
        "usable": True,
        "availability_status": "usable",
        "block_reason": None,
    }
    _login(client, user)
    response = client.get(f"{API}/sources/knowledge_version/{version.id}")
    assert response.status_code == 200, response.text
    assert response.json() == projection


def test_c6_knowledge_empty_metadata_is_null(db_session, source_today):
    from app.knowledge.sources import build_source_ref

    user = _make_user(db_session)
    version = _make_version(
        db_session, user, empty_metadata=True, effective_at=None, expires_at=None
    )

    projection = build_source_ref(_actor(user), db_session, "knowledge_version", version.id)

    for key in ("publisher", "source_url", "file_name", "file_sha256", "effective_at", "expires_at"):
        assert projection[key] is None
    _assert_availability(projection, True, None)


@pytest.mark.parametrize(
    ("scope", "document_status", "version_status", "effective_at", "expires_at", "reason"),
    [
        ("campus", "deleted", "withdrawn", date(2026, 11, 21), date(2026, 11, 19), "source_deleted"),
        ("personal", "deleted", "deleted", None, None, "source_deleted"),
        ("campus", "archived", "published", None, None, "source_deleted"),
        ("campus", "active", "withdrawn", date(2026, 11, 21), date(2026, 11, 19), "source_withdrawn"),
        ("personal", "active", "withdrawn", None, None, "source_withdrawn"),
        ("campus", "active", "draft", date(2026, 11, 21), date(2026, 11, 19), "source_expired"),
        ("personal", "active", "ready", None, date(2026, 11, 19), "source_expired"),
        ("campus", "active", "published", date(2026, 11, 21), None, "source_not_effective"),
        ("personal", "active", "published", date(2026, 11, 21), None, "source_not_effective"),
        ("campus", "active", "draft", None, None, "source_not_effective"),
        ("campus", "active", "ready", None, None, "source_not_effective"),
        ("campus", "active", "deleted", None, None, "source_not_effective"),
        ("personal", "active", "draft", None, None, "source_not_effective"),
        ("personal", "active", "building", None, None, "source_not_effective"),
        ("personal", "active", "deleted", None, None, "source_not_effective"),
    ],
    ids=[
        "deleted-before-withdrawn-expired-and-future",
        "personal-soft-delete",
        "any-inactive-document",
        "withdrawn-before-expired-and-future",
        "personal-withdrawn",
        "expired-before-future-and-state",
        "personal-expired",
        "campus-future-effective",
        "personal-future-effective",
        "campus-draft",
        "campus-ready",
        "campus-deleted-version",
        "personal-draft",
        "personal-building",
        "personal-deleted-version-active-document",
    ],
)
def test_c7_knowledge_unavailability_respects_short_circuit_priority(
    db_session, source_today, scope, document_status, version_status,
    effective_at, expires_at, reason
):
    from app.knowledge.sources import build_source_ref

    user = _make_user(db_session)
    version = _make_version(
        db_session, user, scope=scope, document_status=document_status,
        version_status=version_status, effective_at=effective_at, expires_at=expires_at,
    )

    projection = build_source_ref(_actor(user), db_session, "knowledge_version", version.id)

    _assert_availability(projection, False, reason)


@pytest.mark.parametrize("scope,version_status", [("campus", "published"), ("personal", "ready")])
@pytest.mark.parametrize(
    ("effective_at", "expires_at"),
    [
        (None, None),
        (date(2026, 11, 20), None),
        (None, date(2026, 11, 20)),
        (date(2026, 11, 20), date(2026, 11, 20)),
        (date(2026, 11, 19), date(2026, 11, 21)),
    ],
    ids=["no-dates", "effective-today", "expires-today", "both-today", "inside-range"],
)
def test_c7_knowledge_date_boundaries_are_inclusive(
    db_session, source_today, scope, version_status, effective_at, expires_at
):
    from app.knowledge.sources import build_source_ref

    user = _make_user(db_session)
    version = _make_version(
        db_session, user, scope=scope, version_status=version_status,
        effective_at=effective_at, expires_at=expires_at,
    )

    projection = build_source_ref(_actor(user), db_session, "knowledge_version", version.id)

    _assert_availability(projection, True, None)


@pytest.mark.parametrize(
    ("status", "result_revision", "usable", "reason"),
    [
        ("committed", 1, True, None),
        ("committed", None, True, None),
        ("superseded", 1, True, None),
        ("superseded", 0, True, None),
        ("superseded", None, False, "source_not_effective"),
        ("previewed", None, False, "source_not_effective"),
        ("previewed", 1, False, "source_not_effective"),
        ("expired", None, False, "source_not_effective"),
        ("expired", 1, False, "source_not_effective"),
    ],
    ids=[
        "committed", "committed-without-revision", "submitted-superseded",
        "nonnull-zero-revision", "unsubmitted-superseded", "previewed",
        "previewed-with-revision", "expired", "expired-with-revision",
    ],
)
def test_c7_academic_availability_uses_status_and_submission_revision(
    db_session, status, result_revision, usable, reason
):
    from app.knowledge.sources import build_source_ref

    user = _make_user(db_session)
    batch = _make_batch(db_session, user, status=status, result_revision=result_revision)

    projection = build_source_ref(_actor(user), db_session, "academic_batch", batch.id)

    _assert_availability(projection, usable, reason)
    assert projection["scope"] == "personal"
    assert projection["expires_at"] is None


def test_c7_unlinked_projection_has_exact_values_and_order():
    from app.knowledge.sources import unlinked_source_ref

    projection = unlinked_source_ref()

    assert tuple(projection) == SOURCE_KEYS
    assert projection == {
        "source_kind": "academic_batch",
        "source_id": 0,
        "label": "无来源",
        "scope": "personal",
        "publisher": None,
        "source_url": None,
        "file_name": None,
        "file_sha256": None,
        "captured_at": None,
        "effective_at": None,
        "expires_at": None,
        "usable": False,
        "availability_status": "blocked_by_source",
        "block_reason": "source_unlinked",
    }


@pytest.mark.parametrize("source_kind", ["knowledge_version", "academic_batch"])
def test_c8_missing_source_is_not_found_in_builder_and_http(client, db_session, source_kind):
    from app.knowledge.sources import build_source_ref

    user = _make_user(db_session)
    with pytest.raises(AppError) as missing:
        build_source_ref(_actor(user), db_session, source_kind, 999999)
    assert missing.value.status_code == 404
    assert missing.value.code == "NOT_FOUND"
    _login(client, user)

    response = client.get(f"{API}/sources/{source_kind}/999999")

    assert response.status_code == 404, response.text
    assert response.json()["code"] == "NOT_FOUND"


def test_c8_orphan_knowledge_version_is_not_found(client, db_session, b01_db_path):
    from app.knowledge.sources import build_source_ref

    user = _make_user(db_session)
    version = _make_version(db_session, user)
    version_id = version.id
    db_session.commit()
    with closing(sqlite3.connect(str(b01_db_path))) as connection:
        connection.execute(
            "UPDATE document_version SET document_id = ? WHERE id = ?",
            (999999, version_id),
        )
        connection.commit()
    db_session.expire_all()
    with pytest.raises(AppError) as missing:
        build_source_ref(_actor(user), db_session, "knowledge_version", version_id)
    assert missing.value.status_code == 404
    assert missing.value.code == "NOT_FOUND"
    _login(client, user)

    response = client.get(f"{API}/sources/knowledge_version/{version_id}")

    assert response.status_code == 404, response.text
    assert response.json()["code"] == "NOT_FOUND"


@pytest.mark.parametrize("version_status", ["published", "draft", "withdrawn"])
def test_c8_campus_source_can_be_read_by_another_student(
    client, db_session, source_today, version_status
):
    owner = _make_user(db_session)
    reader = _make_user(db_session, "b101_source_reader")
    version = _make_version(db_session, owner, version_status=version_status)
    _login(client, reader)

    response = client.get(f"{API}/sources/knowledge_version/{version.id}")

    assert response.status_code == 200, response.text
    projection = response.json()
    assert projection["source_id"] == (version.id if version_status == "published" else None)
    assert projection["scope"] == "campus"
    expected = {
        "published": (True, None),
        "draft": (False, "source_not_effective"),
        "withdrawn": (False, "source_withdrawn"),
    }
    _assert_availability(projection, *expected[version_status])


@pytest.mark.parametrize("reader_role", ["student", "admin"])
def test_c8_other_owners_sources_have_the_same_not_found_body(
    client, db_session, source_today, reader_role
):
    from app.knowledge.sources import build_source_ref

    owner = _make_user(db_session)
    reader = _make_user(db_session, "b101_source_reader", role=reader_role)
    version = _make_version(db_session, owner, scope="personal", version_status="ready")
    batch = _make_batch(db_session, owner)
    for source_kind, source_id in (("knowledge_version", version.id), ("academic_batch", batch.id)):
        with pytest.raises(AppError) as denied:
            build_source_ref(_actor(reader), db_session, source_kind, source_id)
        assert denied.value.status_code == 404
        assert denied.value.code == "NOT_FOUND"
    if reader_role == "admin":
        return
    _login(client, reader)
    bodies = []
    for source_kind, source_id in (
        ("knowledge_version", version.id), ("academic_batch", batch.id),
        ("knowledge_version", 999999), ("academic_batch", 999999),
    ):
        response = client.get(f"{API}/sources/{source_kind}/{source_id}")
        assert response.status_code == 404, response.text
        body = response.json()
        assert body["request_id"]
        bodies.append({key: value for key, value in body.items() if key != "request_id"})
    assert bodies == [{
        "code": "NOT_FOUND", "message": "该记录不存在或已不可访问", "detail": {},
    }] * 4


@pytest.mark.parametrize("source_kind", ["knowledge_version", "academic_batch"])
@pytest.mark.parametrize("source_id", ["0", "-1", "abc", "1.0", "+1", "1e0"])
def test_c8_invalid_source_id_has_application_validation_error(
    client, db_session, source_kind, source_id
):
    user = _make_user(db_session)
    _login(client, user)

    response = client.get(f"{API}/sources/{source_kind}/{source_id}")

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert isinstance(response.json()["message"], str)
    assert isinstance(response.json()["detail"], dict)
    assert response.json()["request_id"]


@pytest.mark.parametrize("source_kind", ["unknown", "Knowledge_version", "academic_batches"])
def test_c8_invalid_source_kind_has_application_validation_error(client, db_session, source_kind):
    user = _make_user(db_session)
    _login(client, user)

    response = client.get(f"{API}/sources/{source_kind}/1")

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert isinstance(response.json()["detail"], dict)
    assert response.json()["request_id"]


@pytest.mark.parametrize("source_kind", ["knowledge_version", "academic_batch"])
def test_c8_source_http_requires_student_authentication(client, db_session, source_kind):
    response = client.get(f"{API}/sources/{source_kind}/1")

    assert response.status_code == 401, response.text
    assert response.json()["code"] == "UNAUTHORIZED"
    admin = _make_user(db_session, role="admin")
    _login(client, admin)
    response = client.get(f"{API}/sources/{source_kind}/1")
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "NOT_FOUND"
