"""Approved schema and workspace admission policies for the local launcher."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import sqlalchemy as sa

APPROVED_REVISIONS = (
    "0001_baseline",
    "0002_transaction_foundation",
    "0003_task_planned_start_time",
    "0004_academic_import",
    "0005_academic_calendar_schedule",
    "0006_academic_source_provenance",
    "0007_academic_graduation_rules",
    "0008_track_targets",
    "0009_m1_foundation",
    "0010_m2a_rag_ingestion",
    "0011_m2b_hybrid_rag",
    "0012_m3b_notifications",
    "0013_m3d_personal_wiki",
    "0014_m4b_community",
    "0015_remove_community",
    "0016_project",
    "0017_turn_context",
)
HEAD_REVISION = APPROVED_REVISIONS[-1]
HEAD_TABLE_COUNT = 48
WORKSPACE_BINDING_REVISION = "0015_remove_community"
# 0009 introduced school ownership. Revisions before 0015 have no workspace
# UUID, generation or demo flag, so only personal copies can be activated.
UNBOUND_OWNER_REVISIONS = APPROVED_REVISIONS[:APPROVED_REVISIONS.index(WORKSPACE_BINDING_REVISION)]
SERVE_UPGRADE_REVISIONS = APPROVED_REVISIONS[APPROVED_REVISIONS.index("0009_m1_foundation"):-1]

# Normalized reflections of the frozen migrations. Admission reads these
# expectations directly, including on cold starts with an empty process cache.
SCHEMA_FINGERPRINTS = {
    "0009_m1_foundation": "b795146721786a8c01ef395b7c5dd5ddb68e92681e2de614c3aba0fc51981c68",
    "0010_m2a_rag_ingestion": "8b4d4c39122a3197ada413d702e74fe9eead80d025a0d83c4ebaf8660bf3ed0c",
    "0011_m2b_hybrid_rag": "a8550dee56c73fe2c8904d2eb15ef0610e55b127899435bfb1a3570d8c3cadc1",
    "0012_m3b_notifications": "7f29c99b4de5cb7b8bd9e38d1e16a5fea9f281b52a5566e0d0e2e2d079d28b1a",
    "0013_m3d_personal_wiki": "9b4f64b489eaaa66c32e790e7929e586990cf743ecf462f09216a2a07f0e62f5",
    "0014_m4b_community": "268135ea6344ebbad93f6143936500d27dc42afbec7d5b572c08e737f8fcee2d",
    "0015_remove_community": "b8f6d79c9ac2e4c62de77fe4024e8c5347df9612a0351da571b5a950da94ec20",
    "0017_turn_context": "1800e0ba33c0f93c2e7d6977f1d05a8e17cac477fbc882c3de8891d745f4a6df",
    "0016_project": "e81df1291688a6f82d6127b1d2938e495d1720b63b485f74fe52edb885f08668",
}


@dataclass(frozen=True)
class SchemaPolicy:
    allow_empty: bool = False
    upgrade_revisions: tuple[str, ...] = ()
    adopt_baseline: bool = False


SERVE_POLICY = SchemaPolicy(allow_empty=True, upgrade_revisions=SERVE_UPGRADE_REVISIONS)
READ_ONLY_POLICY = SchemaPolicy()
MIGRATION_POLICY = SchemaPolicy(
    allow_empty=True, upgrade_revisions=APPROVED_REVISIONS[:-1], adopt_baseline=True,
)


class OwnerAdmissionError(ValueError):
    """The existing owner cannot be activated for the selected workspace."""


@dataclass(frozen=True)
class Owner:
    id: int
    workspace_id: str | None = None
    generation: int | None = None


@dataclass(frozen=True)
class SchemaAdmission:
    action: str
    revision: str | None
    tables: int


@dataclass(frozen=True)
class ServeAdmission:
    schema: SchemaAdmission
    owner: Owner | None
    demo: bool
    school_id: int


def has_owner_credentials(username, password_hash, status, actual_school, school_id) -> bool:
    return (username, password_hash, status, actual_school) == ("local-owner", "!", "active", school_id)


def has_workspace_binding(workspace_id, generation, is_demo, demo) -> bool:
    try:
        canonical_uuid = str(UUID(workspace_id)) == workspace_id
    except (ValueError, TypeError, AttributeError):
        return False
    return canonical_uuid and type(generation) is int and generation >= 1 and is_demo == demo


def _read_owner(connection: sa.Connection, *, demo: bool, school_id: int, legacy: bool) -> Owner:
    columns = "id, username, password_hash, status, school_id"
    if not legacy:
        columns += ", workspace_id, workspace_generation, workspace_is_demo"
    users = connection.exec_driver_sql(f'SELECT {columns} FROM "user" LIMIT 2').all()
    school_active = connection.execute(
        sa.text("SELECT is_active FROM school WHERE id = :id"), {"id": school_id},
    ).scalar_one_or_none()
    if (len(users) != 1 or school_active != 1
            or not has_owner_credentials(*users[0][1:5], school_id)):
        raise OwnerAdmissionError("OWNER_IMPORT_REQUIRED: invalid or ambiguous owner binding")
    user = users[0]
    if legacy:
        if demo:
            raise OwnerAdmissionError("OWNER_IMPORT_REQUIRED: legacy owner has no demo binding")
        return Owner(user.id)
    if not has_workspace_binding(user.workspace_id, user.workspace_generation, user.workspace_is_demo, demo):
        raise OwnerAdmissionError("OWNER_IMPORT_REQUIRED: invalid workspace identity")
    return Owner(user.id, user.workspace_id, user.workspace_generation)


@contextmanager
def read_only_sqlite(path: Path):
    """Observe schema and owner in one read snapshot without opening a writable DB."""
    uri = path.absolute().as_uri() + "?mode=ro"
    engine = sa.create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("BEGIN")
            yield connection
    finally:
        engine.dispose()


def admit_serve(connection: sa.Connection, *, demo: bool, school_id: int) -> ServeAdmission:
    from app.core.migrations import inspect_schema
    schema = inspect_schema(connection, SERVE_POLICY)
    owner = None
    if schema.action != "created":
        owner = _read_owner(connection, demo=demo, school_id=school_id, legacy=schema.revision in UNBOUND_OWNER_REVISIONS)
    return ServeAdmission(schema, owner, demo, school_id)


def inspect_serve_workspace(path: Path, *, demo: bool, school_id: int) -> ServeAdmission:
    if not path.exists():
        return ServeAdmission(SchemaAdmission("created", None, 0), None, demo, school_id)
    with read_only_sqlite(path) as connection:
        return admit_serve(connection, demo=demo, school_id=school_id)


def require_current_workspace(connection: sa.Connection, *, demo: bool, school_id: int) -> Owner:
    from app.core.migrations import inspect_schema
    inspect_schema(connection, READ_ONLY_POLICY)
    return _read_owner(connection, demo=demo, school_id=school_id, legacy=False)


def initialize_serve_database(engine: sa.Engine, admission: ServeAdmission) -> None:
    """Back up a locked workspace before opening a writable connection."""
    from app.core import database_lifecycle as lifecycle
    from app.core.migrations import apply_serve_admission

    path = lifecycle._engine_file_path(engine)
    backup = None
    if path.is_file() and (admission.schema.action != "created" or path.stat().st_size):
        try:
            backup = lifecycle.create_sqlite_backup(path, path.parent / lifecycle.BACKUP_DIRNAME)
        except lifecycle.BackupError:
            raise
        except OSError as exc:
            raise lifecycle.BackupError("Workspace backup failed before migration") from exc
    migration_ran = False
    try:
        with engine.connect() as connection:
            migration_ran = True
            apply_serve_admission(connection, admission)
    except Exception as exc:
        error = lifecycle.DatabaseInitializationError(
            "Workspace schema admission failed during startup", migration_ran=migration_ran,
        )
        error.backup_path = str(backup) if backup else None
        raise error from exc
