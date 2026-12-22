"""Owner-scoped projects and atomic mutations shared by the project routes."""
from contextlib import contextmanager

from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError

from app.auth.service import actor_from
from app.core import db_locks, idempotency
from app.core.clock import clock, iso
from app.core.errors import AppError, conflict, invalid, not_found, unauthorized
from app.db.models import DEFAULT_PROJECT_NAME, Project, ProjectSource, User, UserSession
from app.projects import candidates


@contextmanager
def write_transaction(db, actor):
    """Serialize project writes and refresh the authenticated actor under the writer lock."""
    try:
        db_locks.enter_user_write_tx(db, actor.user_id)
        user = db.get(User, actor.user_id, populate_existing=True, with_for_update={"read": True})
        if user is None or user.status != "active":
            raise unauthorized()
        if actor.session_id:
            if (user.workspace_id, user.workspace_generation) != (actor.workspace_id, actor.generation):
                raise AppError("WORKSPACE_STALE", "工作区已变化，请重新初始化", 409)
            session = db.get(UserSession, actor.session_id, populate_existing=True, with_for_update={"read": True})
            if (session is None or session.user_id != user.id or session.revoked_at is not None
                    or session.expires_at <= clock.now().replace(tzinfo=None)):
                raise unauthorized()
            actor = actor_from(user, session)
        yield actor
        db.commit()
    except OperationalError as exc:
        db.rollback()
        if db_locks.is_lock_contention(exc):
            raise conflict("项目操作正在处理中，请稍后重试", "MUTATION_IN_PROGRESS") from exc
        raise
    except Exception:
        db.rollback()
        raise


def _project_owner(actor, project_id):
    if not 0 < project_id < 2**31:
        raise not_found()
    return Project.id == project_id, Project.owner_id == actor.user_id


def owned_project(db, actor, project_id, *, lock=False):
    stmt = select(Project).where(*_project_owner(actor, project_id))
    if lock:
        stmt = stmt.with_for_update()
    project = db.scalar(stmt.execution_options(populate_existing=True))
    if project is None:
        raise not_found()
    return project


def default_project(db, actor):
    # The production owner and migrated users already have a default. This also
    # covers legacy callers that provision users directly before creating chats.
    project = db.scalar(select(Project).where(Project.owner_id == actor.user_id, Project.is_default.is_(True)))
    if project is None:
        project = Project(owner_id=actor.user_id, name=DEFAULT_PROJECT_NAME, is_default=True)
        db.add(project)
        db.flush()
    return project


def project_view(project):
    return {
        "id": project.id, "name": project.name, "description": project.description,
        "is_default": project.is_default, "revision": project.revision,
        "created_at": iso(project.created_at), "updated_at": iso(project.updated_at),
    }


def list_projects(actor, db):
    stmt = select(Project).where(Project.owner_id == actor.user_id).order_by(Project.is_default.desc(), Project.id)
    return {"items": [project_view(project) for project in db.scalars(stmt)]}


def create_project(actor, db, payload, key):
    action = "project.create"
    data = payload.model_dump()
    with write_transaction(db, actor):
        claim = idempotency.claim(db, key, actor.user_id, action, data)
        if claim.result is not None:
            owned_project(db, actor, claim.result["id"])
            return claim.result
        project = Project(owner_id=actor.user_id, **data)
        db.add(project)
        db.flush()
        result = project_view(project)
        idempotency.finish(db, key, actor.user_id, action, data, result)
        return result


def _advance_revision(project, expected):
    if project.revision != expected:
        raise conflict("项目已变化，请刷新后重试", "REVISION_CONFLICT")
    project.revision += 1
    project.updated_at = clock.now().replace(tzinfo=None)


def patch_project(actor, db, project_id, payload, key):
    action, target = "project.patch", f"project:{project_id}"
    data = payload.model_dump(exclude_unset=True)
    changes = data.keys() - {"expected_revision"}
    if not changes or any(data[field] is None for field in changes):
        raise invalid("请提供有效的项目字段")
    with write_transaction(db, actor):
        project = owned_project(db, actor, project_id, lock=True)
        claim = idempotency.claim(db, key, actor.user_id, action, data, target=target)
        if claim.result is not None:
            return claim.result
        _advance_revision(project, payload.expected_revision)
        for field in changes:
            setattr(project, field, data[field])
        result = project_view(project)
        idempotency.finish(db, key, actor.user_id, action, data, result, target=target)
        return result


def source_view(item):
    return {"kind": item.kind, "source_id": item.source_id, "version": item.version, "mode": item.mode}


def _sources_view(project, items):
    return {"project_id": project.id, "revision": project.revision, "items": items}


def get_sources(actor, db, project_id):
    """Return saved intents, silently omitting sources whose access or version is no longer valid."""
    # Read the revision and its intents in the same statement snapshot.
    rows = db.execute(
        select(Project, ProjectSource).outerjoin(ProjectSource)
        .where(*_project_owner(actor, project_id)).order_by(ProjectSource.id)
    ).all()
    if not rows:
        raise not_found()
    project = rows[0][0]
    sources = [item for _, item in rows if item is not None]
    allowed = candidates.for_intents(actor, db, project.id, sources)
    return _sources_view(project, [source_view(item) for item in sources if candidates.ref(item) in allowed])


def replace_sources(actor, db, project_id, payload, key):
    action, target = "project.sources.replace", f"project:{project_id}"
    data = payload.model_dump()
    items = payload.sources
    with write_transaction(db, actor) as live:
        project = owned_project(db, live, project_id, lock=True)
        allowed = candidates.for_intents(live, db, project.id, items, lock=True)
        if any(candidates.ref(item) not in allowed for item in items):
            raise not_found()
        if len({(item.kind, item.source_id) for item in items}) != len(items):
            raise invalid("项目来源不能重复")
        claim = idempotency.claim(db, key, actor.user_id, action, data, target=target)
        if claim.result is not None:
            return claim.result
        _advance_revision(project, payload.expected_revision)
        db.execute(delete(ProjectSource).where(ProjectSource.project_id == project.id))
        sources = [source_view(item) for item in items]
        db.add_all(ProjectSource(project_id=project.id, **source) for source in sources)
        result = _sources_view(project, sources)
        idempotency.finish(db, key, actor.user_id, action, data, result, target=target)
        return result
