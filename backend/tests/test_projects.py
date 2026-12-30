"""Project API, source permission rechecks, and legacy compatibility."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import pytest
from sqlalchemy import func, select

from app.db.models import (
    AgentAction, AgentRun, Conversation, Document, DocumentVersion, Message,
    MutationRecord, Project, ProjectSource, School, StudyPlan, User,
)
from tests.owner_support import login_headers

PROJECTS = "/api/v1/projects"
CONVERSATIONS = "/api/v1/conversations"


@pytest.fixture
def owned(client, owner_headers):
    return client, client.app.state.binding.owner_id


def create(client, name="课程项目", **kwargs):
    response = client.post(PROJECTS, json={"name": name}, **kwargs)
    assert response.status_code == 200, response.text
    return response.json()


def seed_file(db, title, *, owner_id=None, school_id=None, number=1, status=None, batch=None, **kwargs):
    scope = "personal" if owner_id is not None else "campus"
    doc = Document(title=title, owner_id=owner_id, school_id=school_id, scope=scope)
    db.add(doc)
    db.flush()
    version = DocumentVersion(
        document_id=doc.id, version_no=number, status=status or ("ready" if scope == "personal" else "published"),
        file_path=f"packages/{batch}/{doc.id:032x}.txt" if batch else "",
        **kwargs,
    )
    db.add(version)
    db.flush()
    return version


def seed_other_owner(db):
    other = User(username="other-project-owner", password_hash="!", school_id=3442)
    db.add(other)
    db.flush()
    return other.id


def intent(version, **kwargs):
    return {"kind": "file", "source_id": str(version.document_id), "version": str(version.id), **kwargs}


def replace(client, path, expected_revision, sources, **kwargs):
    return client.put(path + "/sources", json={"expected_revision": expected_revision, "sources": sources}, **kwargs)


def parallel(call_one, call_two):
    barrier = Barrier(2)

    def simultaneous(call):
        barrier.wait(timeout=5)
        return call()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(simultaneous, call_one)
        second = pool.submit(simultaneous, call_two)
        return first.result(timeout=15), second.result(timeout=15)


def test_projects_require_owner_and_csrf(client, owner_headers):
    csrf = client.headers.pop("X-CSRF-Token")
    denied = client.post(PROJECTS, json={"name": "禁止创建"})
    assert denied.status_code == 403 and denied.json()["code"] == "CSRF_INVALID"
    client.headers["X-CSRF-Token"] = csrf
    client.cookies.clear()
    assert client.get(PROJECTS).status_code == 401


def test_project_crud_revision_and_idempotency(owned):
    client, _ = owned
    default, = client.get(PROJECTS).json()["items"]
    assert (default["is_default"], default["name"], default["revision"]) == (True, "默认项目", 1)

    headers = {"X-Idempotency-Key": "create-one"}
    project = create(client, "课程项目", headers=headers)
    assert create(client, "课程项目", headers=headers) == project
    assert client.post(PROJECTS, json={"name": "另一个"}, headers=headers).json()["code"] == "MUTATION_KEY_CONFLICT"
    assert client.get(PROJECTS).json()["items"] == [default, project]
    assert client.post(PROJECTS, json={"name": " ", "is_default": True}).status_code == 422

    path = f"{PROJECTS}/{project['id']}"
    patch = {"description": "项目描述", "name": " 课程项目二 ", "expected_revision": 1}
    headers = {"X-Idempotency-Key": "patch-one"}
    response = client.patch(path, json=patch, headers=headers)
    assert response.status_code == 200, response.text
    updated = response.json()
    assert (updated["name"], updated["description"], updated["revision"]) == ("课程项目二", "项目描述", 2)
    assert client.patch(path, json=patch, headers=headers).json() == updated
    stale = client.patch(path, json=patch)
    assert stale.status_code == 409 and stale.json()["code"] == "REVISION_CONFLICT"
    assert client.get(path).json() == updated


def test_foreign_project_matches_unknown_404(owned, db_session):
    client, owner = owned
    client.headers.update(login_headers(client, owner))
    foreign = Project(owner_id=seed_other_owner(db_session), name="秘密项目")
    db_session.add(foreign)
    db_session.commit()
    assert client.get(PROJECTS).json()["items"][0]["id"] != foreign.id
    assert client.get(CONVERSATIONS, params={"project_id": foreign.id}).status_code == 404
    for call in (
        lambda path: client.get(path),
        lambda path: client.patch(path, json={"expected_revision": 1, "name": "另一项目"}),
        lambda path: client.get(path + "/sources"),
        lambda path: replace(client, path, 1, []),
        lambda path: client.get(path + "/context-options"),
    ):
        first, second = call(f"{PROJECTS}/{foreign.id}"), call(f"{PROJECTS}/999999")
        assert first.status_code == second.status_code == 404
        assert first.json()["message"] == second.json()["message"]


def test_sources_replace_is_atomic_and_revalidates_on_replay_and_reads(owned, db_session):
    client, owner = owned
    client.headers.update(login_headers(client, owner))
    project = create(client)
    path = f"{PROJECTS}/{project['id']}"
    good = seed_file(db_session, "我的项目文件", owner_id=owner)
    other = seed_file(db_session, "不可见私有文件", owner_id=seed_other_owner(db_session))
    db_session.commit()
    selected = intent(good, mode="fixed")
    headers = {"X-Idempotency-Key": "source-one"}
    first = replace(client, path, 1, [selected], headers=headers)
    assert first.status_code == 200, first.text
    assert first.json() == {"items": [selected], "project_id": project["id"], "revision": 2}
    assert replace(client, path, 1, [selected], headers=headers).json() == first.json()

    wrong_version = selected | {"version": str(other.id)}
    missing = selected | {"source_id": "9" * 25}
    not_found = [replace(client, path, 2, [selected, bad]) for bad in (intent(other), wrong_version, missing)]
    assert [response.status_code for response in not_found] == [404, 404, 404]
    assert len({response.json()["message"] for response in not_found}) == 1
    assert replace(client, path, 2, [selected, selected]).status_code == 422
    assert replace(client, path, 1, []).json()["code"] == "REVISION_CONFLICT"
    assert client.get(path + "/sources").json() == first.json()

    db_session.refresh(good)
    good.status = "withdrawn"
    db_session.commit()
    assert replace(client, path, 1, [selected], headers=headers).status_code == 404
    assert client.get(path + "/sources").json()["items"] == []
    assert client.get(path + "/context-options", params={"q": "我的项目文件"}).json()["items"] == []
    assert db_session.scalar(select(func.count()).select_from(ProjectSource)) == 1

    removed = replace(client, path, 2, [])
    assert removed.status_code == 200 and removed.json()["items"] == [] and removed.json()["revision"] == 3
    db_session.expire_all()
    assert db_session.get(Document, good.document_id).title == "我的项目文件"
    assert db_session.get(DocumentVersion, good.id).status == "withdrawn"
    assert db_session.scalar(select(func.count()).select_from(ProjectSource)) == 0


def test_context_options_filter_permission_before_search_and_pagination(owned, db_session):
    client, owner = owned
    client.headers.update(login_headers(client, owner))
    project = create(client)
    other_project = create(client, "同一所有者其他项目")
    path = f"{PROJECTS}/{project['id']}"
    db_session.get(School, 3442).has_campus_kb = True
    batch = "b" * 32
    blocked_batch = "c" * 32
    private = seed_file(db_session, "专项 personal", owner_id=owner,
                        publisher="<b>发布者</b>\u0000\n" + "长" * 130)
    pack_file = seed_file(db_session, "专项 published", school_id=3442, batch=batch)
    other = seed_file(db_session, "专项 SECRET owner", owner_id=seed_other_owner(db_session),
                      publisher="SECRET publisher")
    foreign = seed_file(db_session, "专项 SECRET school", school_id=None)
    limited = seed_file(db_session, "专项 SECRET department", school_id=3442, departments_json='["other"]')
    expired = seed_file(db_session, "专项 SECRET expired", school_id=3442, expires_at=date(2020, 1, 1))
    seed_file(db_session, "partly available pack", school_id=3442, batch=blocked_batch)
    seed_file(db_session, "专项 SECRET partial pack", school_id=3442, batch=blocked_batch, status="withdrawn")
    db_session.commit()
    response = client.post(CONVERSATIONS, json={"project_id": project["id"], "context_mode": "per_turn", "scope": "project", "title": "专项 session"})
    assert response.status_code == 200, response.text
    session = response.json()
    db_session.add_all([
        Message(conversation_id=session["id"], request_id="visible", role="user", content="可见消息"),
        Message(conversation_id=session["id"], request_id="pending", role="assistant", content="SECRET pending",
                reason_code="rag_pending"),
    ])
    db_session.commit()
    foreign_session = client.post(CONVERSATIONS, json={
        "project_id": other_project["id"], "context_mode": "per_turn", "scope": "project", "title": "专项 SECRET other project",
    }).json()

    items = []
    params = {"q": "专项", "kinds": "file,pack,session", "limit": 1}
    while True:
        result = client.get(path + "/context-options", params=params)
        assert result.status_code == 200, result.text
        body = result.json()
        assert "SECRET" not in result.text
        items.extend(body["items"])
        if body["next_cursor"] is None:
            break
        assert len(items) < 5
        params["cursor"] = body["next_cursor"]
    assert {(item["kind"], item["source_id"]) for item in items} == {
        ("file", str(private.document_id)), ("file", str(pack_file.document_id)),
        ("pack", batch), ("session", str(session["id"])),
    }
    assert client.get(path + "/context-options", params={"kinds": "pack"}).json()["items"][0]["source_id"] == batch
    pack, = [item for item in items if item["kind"] == "pack"]
    session_option, = [item for item in items if item["kind"] == "session"]
    assert (pack["scope"], pack["preview"]) == ("campus", "含 1 份资料")
    assert (session_option["scope"], session_option["preview"]) == ("project", "1 条消息")
    files = {item["source_id"]: item for item in items if item["kind"] == "file"}
    assert files[str(pack_file.document_id)]["scope"] == "campus"
    preview = files[str(private.document_id)]["preview"]
    assert files[str(private.document_id)]["scope"] == "personal"
    assert preview.startswith("发布者") and preview.endswith("版本 1")
    assert len(preview) <= 120 and preview.isprintable() and "<" not in preview
    selected = [{key: item[key] for key in ("kind", "source_id", "version")} for item in (pack, session_option)]
    assert replace(client, path, 1, selected).status_code == 200
    outside_session = {"kind": "session", "source_id": str(foreign_session["id"]), "version": foreign_session["last_message_at"]}
    for bad in (intent(other), intent(foreign), intent(limited), intent(expired),
                outside_session, selected[0] | {"source_id": blocked_batch}):
        assert replace(client, path, 2, [bad]).status_code == 404

    db_session.refresh(pack_file)
    pack_file.status = "withdrawn"
    db_session.commit()
    assert client.get(path + "/context-options", params={"kinds": "pack"}).json()["items"] == []
    assert client.get(path + "/sources").json()["items"] == [selected[1] | {"mode": "default"}]


def test_conversation_legacy_and_project_boundaries(owned, db_session):
    client, _ = owned
    first = create(client)
    second = create(client, "另一个项目")
    default = client.get(PROJECTS).json()["items"][0]
    legacy = client.post(CONVERSATIONS, json={"title": "旧会话", "scope": "study"}).json()
    assert (legacy["project_id"], legacy["context_mode"]) == (default["id"], "legacy")
    assert client.get(f"{CONVERSATIONS}/{legacy['id']}").json()["conversation"]["title"] == "旧会话"

    payload = {"title": "项目会话", "scope": "project", "project_id": first["id"], "context_mode": "per_turn"}
    headers = {"X-Idempotency-Key": "per-turn-one"}
    response = client.post(CONVERSATIONS, json=payload, headers=headers)
    assert response.status_code == 200, response.text
    conversation = response.json()
    path = f"{CONVERSATIONS}/{conversation['id']}"
    assert client.post(CONVERSATIONS, json=payload, headers=headers).json() == conversation
    assert client.post(CONVERSATIONS, json=payload | {"project_id": second["id"]}, headers=headers).status_code == 409
    assert client.post(CONVERSATIONS, json=payload | {"project_id": 999999}).status_code == 404
    assert client.post(CONVERSATIONS, json={"context_mode": "per_turn"}).status_code == 422
    assert client.post(CONVERSATIONS, json={"project_id": first["id"]}).status_code == 422
    assert [item["id"] for item in client.get(CONVERSATIONS).json()["items"]] == [legacy["id"]]
    assert [item["id"] for item in client.get(CONVERSATIONS, params={"project_id": first["id"]}).json()["items"]] == [
        conversation["id"],
    ]
    assert client.get(CONVERSATIONS, params={"project_id": second["id"]}).json()["items"] == []
    assert client.get(path, params={"project_id": first["id"]}).status_code == 200
    assert client.get(path).status_code == 404
    assert client.get(path, params={"project_id": second["id"]}).status_code == 404
    assert client.get(path + "/messages", params={"project_id": second["id"]}).status_code == 404
    assert client.patch(path, params={"project_id": second["id"]}, json={"title": "越界"}).status_code == 404
    assert client.delete(path, params={"project_id": second["id"]}).status_code == 404

    bodies = {
        "/messages": {"content": "测试", "client_request_id": "blocked-send"},
        "/messages/stream": {"content": "测试", "client_request_id": "blocked-stream"},
        "/prepare-retrieval": {"content": "测试", "client_request_id": "blocked-prepare"},
        "/commit-local-answer": {"retrieval_ticket": "ticket", "answer_text": "answer"},
        "/messages/cancel": {"request_id": "blocked-cancel"},
    }
    for suffix, body in bodies.items():
        denied = client.post(path + suffix, json=body, params={"project_id": first["id"]})
        assert denied.status_code == 409 and denied.json()["code"] == "CONTEXT_MODE_UNSUPPORTED"
        assert client.post(path + suffix, json=body, params={"project_id": second["id"]}).status_code == 404
    assert db_session.scalar(select(func.count()).select_from(Message)) == 0
    assert db_session.get(Conversation, conversation["id"]).deleted_at is None


def test_concurrent_project_receipts_and_shared_revision(owned, db_session):
    client, owner = owned
    headers = {"X-Idempotency-Key": "simultaneous-create"}
    one, two = parallel(lambda: create(client, headers=headers), lambda: create(client, headers=headers))
    assert one == two
    path = f"{PROJECTS}/{one['id']}"
    version = seed_file(db_session, "用于并发的资料", owner_id=owner)
    db_session.commit()

    one_key = {"X-Idempotency-Key": "simultaneous-replace"}
    selection = [intent(version)]
    one, two = parallel(
        lambda: replace(client, path, 1, selection, headers=one_key),
        lambda: replace(client, path, 1, selection, headers=one_key),
    )
    assert one.status_code == two.status_code == 200
    assert one.json() == two.json() and one.json()["revision"] == 2

    patch, replace_response = parallel(
        lambda: client.patch(path, json={"expected_revision": 2, "name": "并发更新"}),
        lambda: replace(client, path, 2, []),
    )
    assert {patch.status_code, replace_response.status_code} == {200, 409}
    current = client.get(path + "/sources").json()
    assert current["revision"] == 3
    assert len(current["items"]) == (1 if patch.status_code == 200 else 0)


def test_demo_reset_creates_a_clean_default_project(demo_client):
    from tests.conftest import owner_session

    client = demo_client
    body = owner_session(client)
    side_project = create(client, "演示用临时项目")
    assert len(client.get(PROJECTS).json()["items"]) == 2
    reset = client.post("/api/v1/system/demo/reset", json={"confirm": True}, headers={
        "X-Idempotency-Key": "reset-projects", "X-Workspace-Generation": str(body["generation"]),
    })
    assert reset.status_code == 200, reset.text
    default, = client.get(PROJECTS).json()["items"]
    assert default["is_default"] and default["name"] == "默认项目" and default["revision"] == 1
    assert client.get(f"{PROJECTS}/{side_project['id']}").status_code == 404


def test_legacy_admin_views_exclude_campus_project_conversations(owned, db_session):
    client, _ = owned
    project = create(client)
    legacy = client.post(CONVERSATIONS, json={"scope": "campus", "title": "旧校园会话"}).json()
    per_turn = client.post(CONVERSATIONS, json={
        "title": "项目校园会话", "project_id": project["id"], "context_mode": "per_turn", "scope": "project",
    }).json()

    db_session.get(Conversation, per_turn["id"]).scope = "campus"
    db_session.commit()
    messages = client.get("/api/v1/admin/messages")
    assert messages.status_code == 200, messages.text
    assert messages.json()["total"] == 1
    assert [item["id"] for item in messages.json()["items"]] == [legacy["id"]]
    assert client.get(f"/api/v1/admin/messages/{legacy['id']}").status_code == 200
    per_turn_detail = client.get(f"/api/v1/admin/messages/{per_turn['id']}")
    assert per_turn_detail.status_code == 404
    assert client.get("/api/v1/admin/overview").json()["campus_conversations"] == 1


def test_agent_rejects_project_runs_and_confirms_without_writing(owned, db_session):
    client, _ = owned
    project = create(client)
    created = client.post(CONVERSATIONS, json={"title": "Agent 历史会话"})
    assert created.status_code == 200, created.text
    conversation_id = created.json()["id"]
    runs = "/api/v1/agent/runs"
    request = {"message": "制定一份线性代数复习计划，每天60分钟", "conversation_id": conversation_id}
    run_key = {"X-Idempotency-Key": "old-run"}
    response = client.post(runs, json=request, headers=run_key)
    assert response.status_code == 200, response.text
    pending = response.json()["action"]
    response = client.post(runs, json=request)
    assert response.status_code == 200, response.text
    completed = response.json()["action"]
    confirmation_key = {"X-Idempotency-Key": "old-confirm"}
    completed_path = f"/api/v1/agent/actions/{completed['id']}/confirm"
    completed_body = {"preview_hash": completed["preview_hash"]}
    assert client.post(completed_path, json=completed_body, headers=confirmation_key).status_code == 200

    # Exercise the confirmation guard with actions that already reference this conversation.
    conversation = db_session.get(Conversation, conversation_id)
    conversation.project_id = project["id"]
    conversation.context_mode = "per_turn"
    db_session.commit()
    tables = (AgentRun, AgentAction, StudyPlan, MutationRecord)
    before = [db_session.scalar(select(func.count()).select_from(model)) for model in tables]
    for response in (
        client.post(runs, json=request, headers={"X-Idempotency-Key": "blocked-run"}),
        client.post(runs, json=request, headers=run_key),
        client.post(f"/api/v1/agent/actions/{pending['id']}/confirm", json={"preview_hash": pending["preview_hash"]},
                    headers={"X-Idempotency-Key": "blocked-confirm"}),
        client.post(completed_path, json=completed_body, headers=confirmation_key),
    ):
        assert response.status_code == 409 and response.json()["code"] == "CONTEXT_MODE_UNSUPPORTED"
    assert [db_session.scalar(select(func.count()).select_from(model)) for model in tables] == before
    assert db_session.get(AgentAction, pending["id"], populate_existing=True).status == "pending"


def test_privacy_cleanup_hides_selected_sources_and_denies_replay(owned, db_session):
    client, owner_id = owned
    project = create(client)
    path = f"{PROJECTS}/{project['id']}"
    file = seed_file(db_session, "待清理文件", owner_id=owner_id)
    db_session.commit()
    session = client.post(CONVERSATIONS, json={
        "title": "待清理会话", "project_id": project["id"], "context_mode": "per_turn", "scope": "project",
    }).json()
    sources = [
        intent(file),
        {"kind": "session", "source_id": str(session["id"]), "version": session["last_message_at"]},
    ]
    key = {"X-Idempotency-Key": "before-cleanup"}
    assert replace(client, path, 1, sources, headers=key).status_code == 200
    assert len(client.get(path + "/sources").json()["items"]) == 2
    assert len(client.get(path + "/context-options").json()["items"]) == 2

    cleaned = client.post("/api/v1/privacy/delete-request", json={
        "scopes": ["conversations", "personal_documents"], "confirm": True,
    })
    assert cleaned.status_code == 200, cleaned.text
    client.headers["X-Workspace-Generation"] = str(cleaned.json()["generation"])
    assert client.get(path + "/sources").json()["items"] == []
    assert client.get(path + "/context-options").json()["items"] == []
    rejected = replace(client, path, 1, sources, headers=key)
    assert rejected.status_code == 404 and rejected.json()["code"] == "NOT_FOUND"


def test_context_options_reject_invalid_parameters_and_forged_cursors(owned, db_session):
    client, owner_id = owned
    first, second = create(client), create(client, "另一个项目")
    path = f"{PROJECTS}/{first['id']}/context-options"
    original = seed_file(db_session, "游标文件一", owner_id=owner_id)
    seed_file(db_session, "游标文件二", owner_id=owner_id)
    db_session.commit()
    params = {"limit": 1, "kinds": "file"}
    page = client.get(path, params=params)
    assert page.status_code == 200, page.text
    token = page.json()["next_cursor"]
    assert token
    assert client.get(path, params=params | {"cursor": token}).status_code == 200

    for invalid_params in (
        {"kinds": "file,unknown"}, {"cursor": ""}, {"cursor": "malformed"},
        params | {"cursor": f"file:{original.document_id}"},
        params | {"cursor": token[:-1] + ("0" if token[-1] != "0" else "1")},
        params | {"cursor": token, "q": "不同的搜索"},
        {"limit": 0}, {"limit": 101},
    ):
        response = client.get(path, params=invalid_params)
        assert response.status_code == 422, response.text
    assert client.get(f"{PROJECTS}/{second['id']}/context-options",
                      params=params | {"cursor": token}).status_code == 422


def test_source_replacement_rejects_oversize_and_duplicate_intents(owned, db_session):
    client, owner_id = owned
    project = create(client)
    version = seed_file(db_session, "边界资料", owner_id=owner_id)
    db_session.commit()
    selected = intent(version)
    path = f"{PROJECTS}/{project['id']}"
    for sources in (
        [selected] * 101, [selected, selected | {"mode": "fixed"}],
        [selected | {"source_id": "9" * 65}], [selected | {"version": "9" * 97}],
    ):
        rejected = replace(client, path, 1, sources)
        assert rejected.status_code == 422, rejected.text
    assert client.get(path + "/sources").json()["revision"] == 1
