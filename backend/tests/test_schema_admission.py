"""Local schema admission through the real CLI lock and ASGI lifespan."""
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import sqlite3
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import UUID

import pytest
import sqlalchemy as sa
import uvicorn
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app import cli, main
from app.auth.workspace import Binding
from app.core import database_lifecycle, db, migrations, schema_contract
from app.core.config import settings

LEGACY = migrations.REV_0014
BOUND = migrations.REV_0015
HEAD = schema_contract.HEAD_REVISION
SCHOOL = 3442
OWNER_ID = 42
WORKSPACE_ID = "f93804d6-a212-4cca-acd0-5e6ce9cd340b"


def sql(path, statement, params=()):
    with closing(sqlite3.connect(path)) as connection, connection:
        return connection.execute(statement, params).fetchall()


def build_workspace(path, revision=LEGACY, *, demo=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = sa.create_engine(sa.URL.create("sqlite", database=str(path)))
    try:
        with engine.connect() as connection:
            migrations._run_upgrade_to(connection, revision)
    finally:
        engine.dispose()
    sql(path, """
        INSERT INTO "user" (id, username, password_hash, role, status, school_id,
                            display_name, department, grade, created_at)
        VALUES (?, 'local-owner', '!', 'student', 'active', ?, 'F02 owner', '', '', '2026-12-22')
        """, (OWNER_ID, SCHOOL))
    if revision in (BOUND, migrations.REV_0016, HEAD):
        sql(path, 'UPDATE "user" SET workspace_id = ?, workspace_generation = 4, workspace_is_demo = ?',
            (WORKSPACE_ID, demo))


def spy_on_migration(monkeypatch):
    upgrade = Mock(wraps=migrations.command.upgrade)
    stamp = Mock(wraps=migrations.command.stamp)
    monkeypatch.setattr(migrations.command, "upgrade", upgrade)
    monkeypatch.setattr(migrations.command, "stamp", stamp)
    return upgrade, stamp


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    data = tmp_path / "workspaces"
    paths = cli.plan_paths(False, data_root=data, environ={})
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("test frontend", encoding="utf-8")
    monkeypatch.setattr(cli, "launch_environment", lambda: {"FRONTEND_DIST": str(dist)})
    original_plan = cli.plan_paths
    monkeypatch.setattr(cli, "plan_paths", lambda demo, **kwargs: original_plan(demo, data_root=data, **kwargs))
    monkeypatch.setattr(cli, "socket", SimpleNamespace(AF_INET=0, SOCK_STREAM=0, socket=MagicMock()))
    browser_opened = Event()
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: browser_opened.set())
    for key in ("DATABASE_URL", "FILE_STORAGE_ROOT", "EVAL_EXPORT_DIR", "AUTH_MODE", "DEMO_MODE",
                "LISTEN_PORT"):
        monkeypatch.setenv(key, "")
    monkeypatch.setenv("FRONTEND_DIST", str(dist))
    monkeypatch.setattr(settings, "file_storage_root", str(paths.files))
    engine = sa.create_engine(sa.URL.create("sqlite", database=str(paths.db)))
    sa.event.listen(engine, "connect", db._sqlite_pragmas)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "SessionLocal", sessions)
    monkeypatch.setattr(db, "SessionLocal", sessions)

    def run(self, *, sockets):
        browser_opened.clear()
        try:
            origin = f"http://127.0.0.1:{self.config.port}"
            with TestClient(self.config.app, base_url=origin, client=("127.0.0.1", 40000)):
                self.started = True
                assert browser_opened.wait(5), "launcher never observed the ready state"
        finally:
            self.should_exit = True

    monkeypatch.setattr(uvicorn.Server, "run", run)
    yield paths
    engine.dispose()


@pytest.mark.parametrize("revision", (*schema_contract.SERVE_UPGRADE_REVISIONS, HEAD))
def test_schema_fingerprint_matches_frozen_migrations(revision):
    actual = migrations._schema_fingerprint(migrations._reference_schema(revision))
    assert actual == schema_contract.SCHEMA_FINGERPRINTS[revision], f"Schema fingerprint drift for {revision}"


@pytest.mark.parametrize("existing", ["missing", "zero-byte", "empty-sqlite"])
def test_empty_workspace_initializes(launcher, existing):
    if existing != "missing":
        launcher.root.mkdir(parents=True)
        launcher.db.touch()
        if existing == "empty-sqlite":
            sql(launcher.db, "VACUUM")
    cli.serve(Namespace(demo=False, port=8000))
    assert sql(launcher.db, "SELECT version_num FROM alembic_version") == [(HEAD,)]
    assert sql(launcher.db, "SELECT count(*) FROM sqlite_master WHERE type='table' AND name != 'alembic_version'") == [
        (schema_contract.HEAD_TABLE_COUNT,),
    ]
    owners = sql(launcher.db, 'SELECT username, workspace_generation, workspace_is_demo FROM "user"')
    assert owners == [("local-owner", 1, 0)]
    assert not (launcher.root / ".initializing").exists()


@pytest.mark.parametrize("revision", schema_contract.SERVE_UPGRADE_REVISIONS)
def test_legal_personal_copy_upgrades_after_backup(launcher, tmp_path, revision):
    source = tmp_path / "offline-original.db"
    build_workspace(source, revision)
    launcher.root.mkdir(parents=True)
    snapshot = source.read_bytes()
    launcher.db.write_bytes(snapshot)
    cli.serve(Namespace(demo=False, port=8000))

    assert source.read_bytes() == snapshot
    assert sql(launcher.db, "SELECT version_num FROM alembic_version") == [(HEAD,)]
    owner_id, name, uuid, generation, demo = sql(
        launcher.db, 'SELECT id, display_name, workspace_id, workspace_generation, workspace_is_demo FROM "user"',
    )[0]
    assert (owner_id, name, str(UUID(uuid)), demo) == (OWNER_ID, "F02 owner", uuid, 0)
    if revision in (BOUND, migrations.REV_0016):
        assert (uuid, generation) == (WORKSPACE_ID, 4)
    else:
        assert generation == 1
    backup, = launcher.backups.iterdir()
    assert sql(backup, "SELECT version_num FROM alembic_version") == [(revision,)]
    assert sql(backup, 'SELECT id, display_name FROM "user"') == [(OWNER_ID, "F02 owner")]



def test_policy_distinguishes_bound_0015_from_unbound_upgrade_targets():
    assert schema_contract.SERVE_UPGRADE_REVISIONS[-3:] == (LEGACY, BOUND, migrations.REV_0016)
    assert schema_contract.MIGRATION_POLICY.upgrade_revisions == schema_contract.APPROVED_REVISIONS[:-1]
    assert BOUND not in schema_contract.UNBOUND_OWNER_REVISIONS
    assert HEAD not in schema_contract.SERVE_UPGRADE_REVISIONS


def test_bound_demo_upgrade_keeps_identity_and_cannot_activate_as_personal(tmp_path):
    path = tmp_path / "demo.db"
    build_workspace(path, BOUND, demo=True)
    with pytest.raises(schema_contract.OwnerAdmissionError):
        schema_contract.inspect_serve_workspace(path, demo=False, school_id=SCHOOL)
    admission = schema_contract.inspect_serve_workspace(path, demo=True, school_id=SCHOOL)
    assert admission.owner == schema_contract.Owner(OWNER_ID, WORKSPACE_ID, 4)
    engine = sa.create_engine(sa.URL.create("sqlite", database=str(path)))
    try:
        with engine.connect() as connection:
            result = migrations.apply_serve_admission(connection, admission)
            assert (result.revision, result.tables) == (HEAD, 48)
    finally:
        engine.dispose()
    assert sql(path, 'SELECT workspace_id, workspace_generation, workspace_is_demo FROM "user"') == [
        (WORKSPACE_ID, 4, 1),
    ]


@pytest.mark.parametrize(("revision", "mutation", "message"), [
    (LEGACY, 'UPDATE "user" SET password_hash = \'old-login\'', "owner binding"),
    (LEGACY, "UPDATE school SET is_active = 0 WHERE id = 3442", "owner binding"),
    (HEAD, 'UPDATE "user" SET workspace_id = \'not-a-uuid\'', "workspace identity"),
    (HEAD, 'UPDATE "user" SET workspace_generation = 0', "workspace identity"),
    (HEAD, 'UPDATE "user" SET workspace_is_demo = 1', "workspace identity"),
    (LEGACY, "UPDATE alembic_version SET version_num = 'unknown_revision'", "workspace schema"),
    (LEGACY, 'ALTER TABLE "user" ADD COLUMN unexpected TEXT', "workspace schema"),
    (HEAD, 'ALTER TABLE "user" ADD COLUMN unexpected TEXT', "workspace schema"),
])
def test_invalid_workspace_rejected_before_backup_or_migration(launcher, monkeypatch, revision, mutation, message):
    build_workspace(launcher.db, revision)
    sql(launcher.db, mutation)
    before = launcher.db.read_bytes()
    writers = spy_on_migration(monkeypatch)
    with pytest.raises(ValueError, match=f"OWNER_IMPORT_REQUIRED:.*{message}"):
        cli.serve(Namespace(demo=False, port=8000))
    assert launcher.db.read_bytes() == before
    assert not launcher.backups.exists()
    for writer in writers:
        writer.assert_not_called()


def test_backup_failure_calls_no_migration(launcher, monkeypatch):
    build_workspace(launcher.db)
    before = launcher.db.read_bytes()
    backup = Mock(side_effect=OSError("backup filesystem unavailable"))
    monkeypatch.setattr(database_lifecycle, "create_sqlite_backup", backup)
    writers = spy_on_migration(monkeypatch)
    with pytest.raises(database_lifecycle.BackupError) as error:
        cli.serve(Namespace(demo=False, port=8000))
    assert not error.value.migration_ran
    backup.assert_called_once_with(launcher.db, launcher.backups)
    assert launcher.db.read_bytes() == before
    for writer in writers:
        writer.assert_not_called()


def test_legacy_migration_rolls_back_if_binding_write_fails(launcher, monkeypatch):
    build_workspace(launcher.db)
    monkeypatch.setattr(migrations, "uuid4", Mock(side_effect=RuntimeError("binding interrupted")))
    with pytest.raises(database_lifecycle.DatabaseInitializationError):
        cli.serve(Namespace(demo=False, port=8000))
    assert sql(launcher.db, "SELECT version_num FROM alembic_version") == [(LEGACY,)]
    assert "workspace_id" not in {column[1] for column in sql(launcher.db, 'PRAGMA table_info("user")')}
    backup, = launcher.backups.iterdir()
    assert sql(backup, "SELECT version_num FROM alembic_version") == [(LEGACY,)]


@pytest.mark.parametrize("revision", [LEGACY, HEAD])
def test_package_never_invokes_migration(launcher, tmp_path, monkeypatch, revision):
    build_workspace(launcher.db, revision)
    launcher.files.mkdir()
    before = launcher.db.read_bytes()
    writers = spy_on_migration(monkeypatch)
    package_error = "OWNER_IMPORT_REQUIRED" if revision == LEGACY else "PACKAGE_IO_ERROR"
    with pytest.raises(ValueError, match=package_error):
        cli.package_command(Namespace(package_action="import", path=str(tmp_path / "absent.zip")))
    assert launcher.db.read_bytes() == before
    assert not launcher.backups.exists()
    for writer in writers:
        writer.assert_not_called()


@pytest.mark.parametrize(("revision", "mutation", "status"), [
    pytest.param(LEGACY, None, 503, id="legacy"),
    pytest.param(HEAD, None, 200, id="current"),
    pytest.param(HEAD, 'ALTER TABLE "user" ADD COLUMN unexpected TEXT', 503, id="schema-drift"),
    pytest.param(
        HEAD, 'UPDATE "user" SET workspace_id = \'27a504b2-09ce-4c62-88a6-d32831bfb1fb\'',
        503, id="binding-mismatch",
    ),
])
def test_readiness_never_invokes_migration(launcher, monkeypatch, revision, mutation, status):
    build_workspace(launcher.db, revision)
    launcher.files.mkdir()
    if mutation:
        sql(launcher.db, mutation)
    before = launcher.db.read_bytes()
    writers = spy_on_migration(monkeypatch)
    application = main.create_app(startup_context={"testing": True, "port": 8000})
    application.state.ready = True
    application.state.binding = Binding(OWNER_ID, WORKSPACE_ID, SCHOOL, False)
    application.state.export_subsystem_degraded = False
    response = TestClient(application, base_url="http://127.0.0.1:8000").get("/health/ready")
    assert response.status_code == status
    if status == 503:
        assert response.json() == {"status": "unavailable"}
    assert launcher.db.read_bytes() == before
    assert not launcher.backups.exists()
    for writer in writers:
        writer.assert_not_called()


@pytest.mark.parametrize("mutation", [
    'UPDATE "user" SET password_hash = \'changed\'',
    'ALTER TABLE "user" ADD COLUMN unexpected TEXT',
    "UPDATE alembic_version SET version_num = 'unknown_revision'",
    None,
])
def test_serve_rechecks_inside_lock(launcher, tmp_path, monkeypatch, mutation):
    # With no mutation, a competing process finishes first start before we lock.
    if mutation:
        build_workspace(launcher.db, HEAD)
    else:
        competing_db = tmp_path / "competing.db"
        build_workspace(competing_db, HEAD)
    lock = cli.workspace_lock

    @contextmanager
    def lock_after_change(root):
        if mutation:
            sql(launcher.db, mutation)
        else:
            competing_db.replace(launcher.db)
        with lock(root):
            yield

    monkeypatch.setattr(cli, "workspace_lock", lock_after_change)
    writers = spy_on_migration(monkeypatch)
    if mutation:
        with pytest.raises(ValueError, match="OWNER_IMPORT_REQUIRED"):
            cli.serve(Namespace(demo=False, port=8000))
        assert not launcher.backups.exists()
    else:
        run = uvicorn.Server.run

        def assert_existing(self, *, sockets):
            assert not self.config.app.state.startup_context["allow_create"]
            assert not (launcher.root / ".initializing").exists()
            run(self, sockets=sockets)

        monkeypatch.setattr(uvicorn.Server, "run", assert_existing)
        cli.serve(Namespace(demo=False, port=8000))
        assert sql(launcher.db, 'SELECT workspace_id FROM "user"') == [(WORKSPACE_ID,)]
    for writer in writers:
        writer.assert_not_called()


def test_package_rechecks_current_schema_inside_lock(launcher, tmp_path, monkeypatch):
    build_workspace(launcher.db, HEAD)
    launcher.files.mkdir()
    lock = cli.workspace_lock

    @contextmanager
    def lock_after_schema_change(root):
        sql(launcher.db, "UPDATE alembic_version SET version_num = ?", (LEGACY,))
        with lock(root):
            yield

    monkeypatch.setattr(cli, "workspace_lock", lock_after_schema_change)
    writers = spy_on_migration(monkeypatch)
    with pytest.raises(ValueError, match="OWNER_IMPORT_REQUIRED"):
        cli.package_command(Namespace(package_action="import", path=str(tmp_path / "absent.zip")))
    for writer in writers:
        writer.assert_not_called()


def test_concurrent_first_start_only_initializes_once(launcher, monkeypatch):
    original_lock = cli.workspace_lock
    both_admitted = Barrier(2)
    competing_launcher_rejected = Event()

    @contextmanager
    def synchronized_lock(root):
        both_admitted.wait(timeout=5)
        with original_lock(root):
            assert competing_launcher_rejected.wait(5)
            yield

    monkeypatch.setattr(cli, "workspace_lock", synchronized_lock)
    upgrade, stamp = spy_on_migration(monkeypatch)

    def launch(port):
        try:
            cli.serve(Namespace(demo=False, port=port))
            return "started"
        except RuntimeError as exc:
            assert "already open" in str(exc)
            competing_launcher_rejected.set()
            return "busy"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = sorted(pool.map(launch, [8000, 8002]))
    assert outcomes == ["busy", "started"]
    upgrade.assert_called_once()
    stamp.assert_not_called()
    assert sql(launcher.db, 'SELECT count(*) FROM "user"') == [(1,)]
