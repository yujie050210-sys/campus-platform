"""Transactional revocation and offline inspection of saved project intents."""
from sqlalchemy import and_, or_, select, text, tuple_

from app.auth.service import audit
from app.core.clock import clock
from app.db.models import Conversation, Document, DocumentVersion, Project, ProjectSource
from app.projects.candidates import _PACK_PATH, _row_ids


def lock_catalog(db, *, exclusive=False):
    # The catalog guard also covers projects which have no matching mount yet.
    # SQLite's immediate writer already serializes all these operations.
    if db.get_bind().dialect.name == "postgresql":
        lock = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
        db.execute(text(f"SELECT {lock}(hashtext('project-source-catalog'))"))


def _remove(db, rows):
    projects = sorted({row.project_id for row in rows})
    if not projects:
        return
    now = clock.now().replace(tzinfo=None)
    for project in db.scalars(select(Project).where(Project.id.in_(projects)).order_by(
            Project.id).with_for_update().execution_options(populate_existing=True)):
        project.revision += 1
        project.updated_at = now
    for row in rows:
        db.delete(row)
    db.flush()


def revoke(db, *, versions=(), conversations=()):
    """Call under the existing user writer and catalog guard, before resource locks."""
    files = {(str(v.document_id), str(v.id)) for v in versions}
    batches = {match[1] for v in versions if (match := _PACK_PATH.fullmatch(v.file_path))}
    sessions = {str(ident) for ident in conversations}
    if not (files or batches or sessions):
        return
    stmt = select(ProjectSource).where(or_(
        and_(ProjectSource.kind == "file", tuple_(ProjectSource.source_id, ProjectSource.version).in_(files)),
        and_(ProjectSource.kind == "pack", ProjectSource.source_id.in_(batches)),
        and_(ProjectSource.kind == "session", ProjectSource.source_id.in_(sessions)),
    )).order_by(ProjectSource.project_id, ProjectSource.id)
    _remove(db, db.scalars(stmt.execution_options(populate_existing=True)).all())


def _residuals(db, actor):
    rows = db.scalars(select(ProjectSource).join(Project).where(Project.owner_id == actor.user_id)
                      .order_by(ProjectSource.project_id, ProjectSource.id)).all()
    batches = {}
    for version in db.scalars(select(DocumentVersion).where(DocumentVersion.file_path.startswith("packages/"))):
        if match := _PACK_PATH.fullmatch(version.file_path):
            batches.setdefault(match[1], []).append(version)
    for row in rows:
        ids = _row_ids([row.source_id])
        if row.kind == "session" and ids:
            session = db.get(Conversation, ids[0])
            if session is None or session.deleted_at or (session.user_id, session.project_id) != (
                    actor.user_id, row.project_id):
                yield row, "remove"
                continue
        elif row.kind in ("file", "pack"):
            if row.kind == "file":
                versions = _row_ids([row.version])
                if not ids or not versions:
                    yield row, "review"
                    continue
                version = db.get(DocumentVersion, versions[0])
                if version is None or version.document_id != ids[0]:
                    yield row, "remove"
                    continue
                members = [version]
            else:
                members = batches.get(row.source_id, [])
            for version in members:
                document = db.get(Document, version.document_id)
                if (version.status in ("withdrawn", "deleted") or document is None
                        or document.status == "deleted" or document.scope == "personal"
                        and (row.kind == "pack" or document.owner_id != actor.user_id)):
                    yield row, "remove"
                    break
            else:
                yield row, "check" if members else "review"
                continue
            continue
        elif not ids:
            yield row, "review"
            continue
        yield row, "check"


def inspect_mounts(db, actor, *, repair=False):
    """Offline maintenance only. Back up before repair and recheck under the writer."""
    from app.projects import candidates, service

    def inspect(live):
        report, remove = [], []
        for row, status in _residuals(db, live):
            if status == "check":
                if candidates.for_intents(live, db, row.project_id, [row]):
                    continue
                status = "review"
            report.append({"project_id": row.project_id, "source_row_id": row.id, "status": status})
            if status == "remove":
                remove.append(row)
        if repair and remove:
            _remove(db, remove)
            audit(db, live.user_id, "project.sources.repair", "project_source", detail=str(len(remove)))
        return report

    if not repair:
        return inspect(actor)
    with service.write_transaction(db, actor) as live:
        lock_catalog(db, exclusive=True)
        return inspect(live)
