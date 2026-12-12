"""Explicit synthetic PostgreSQL checks. Never collected by pytest.

Run with --url postgresql+psycopg://postgres@127.0.0.1:55432/m1a_test
and one of the six --stage values. JSON is persisted before console output.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import json
import multiprocessing as mp
import os
from pathlib import Path
import sys
import threading
import time
import traceback
from types import SimpleNamespace
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import sqlalchemy as sa
from alembic import command
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[3]
STAGES = ("migrate", "structure", "partial-unique", "concurrency", "advisory", "seed")


def prepare_imports(url: str, output: Path) -> None:
    # Prevent application Settings from even attempting to read .env.
    from pydantic_settings import BaseSettings
    original = BaseSettings.__init__
    def without_env(self, *args, **kwargs):
        kwargs["_env_file"] = None
        return original(self, *args, **kwargs)
    BaseSettings.__init__ = without_env
    os.environ["DATABASE_URL"] = url
    os.environ["FILE_STORAGE_ROOT"] = str(output / "synthetic-files")
    os.environ["DEMO_MODE"] = "true"
    os.environ["MODEL_PROVIDER"] = "mock"


def migrate(conn, target="0009_m1_foundation", *, downgrade=False):
    from app.core import migrations as m
    config = m._build_config()
    m._attach(config, conn)
    (command.downgrade if downgrade else command.upgrade)(config, target)


def stage_migrate(engine):
    from app.core import migrations as m
    with engine.connect() as conn:
        assert sa.inspect(conn).get_table_names() == [], "migrate stage requires an empty synthetic database"
        conn.rollback()
        first = m.ensure_current(conn)
        assert (first.action, first.revision, first.tables) == ("created", m.HEAD_REVISION, 41)
        assert conn.execute(sa.text("SELECT version_num FROM alembic_version")).fetchall() == [(m.HEAD_REVISION,)]
        conn.rollback()
        writes = []
        def capture(c, cur, statement, params, context, many):
            if statement.lstrip().split(None, 1)[0].upper() in {"INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP"}:
                writes.append(statement)
        sa.event.listen(conn, "before_cursor_execute", capture)
        second = m.ensure_current(conn)
        sa.event.remove(conn, "before_cursor_execute", capture)
        assert second.action == "unchanged" and not writes
        with conn.begin():
            migrate(conn, m.REV_0008, downgrade=True)
        assert conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == m.REV_0008
        assert "school" not in sa.inspect(conn).get_table_names()
        conn.rollback()
        upgraded = m.ensure_current(conn)
        assert upgraded.action == "upgraded" and upgraded.tables == 41
    return {"first": first.__dict__, "second": second.__dict__, "second_writes": writes,
            "downgrade": "head -> 0008_track_targets via alembic.command.downgrade", "upgrade": upgraded.__dict__}


def stage_structure(engine):
    from app.core import migrations as m
    with engine.connect() as conn:
        reflected = m._reflect_business_schema(sa.inspect(conn))
        assert m._compare(m._head_schema(), reflected) == []
        info = conn.execute(sa.text(
            "SELECT table_name,column_name,data_type,is_nullable,column_default,is_identity "
            "FROM information_schema.columns WHERE table_schema='public' ORDER BY table_name,ordinal_position"
        )).mappings().all()
        by_key = {(r["table_name"], r["column_name"]): dict(r) for r in info}
        for table in ("study_plan", "study_task", "focus_session", "daily_checkin", "user_preference"):
            assert by_key[(table, "sync_seq")]["data_type"] == "bigint"
        assert by_key[("school", "id")]["column_default"] is None
        assert by_key[("school", "id")]["is_identity"] == "NO"
        identities = {(r["table_name"], r["column_name"]) for r in info if r["is_identity"] == "YES"}
        assert identities == {("user_preference", "id"), ("user_llm_setting", "id")}
        assert ("sync_op_log", "id") not in by_key
        assert sa.inspect(conn).get_pk_constraint("sync_op_log")["constrained_columns"] == ["user_id", "op_id"]
        expected = {"uq_message_assistant_request": "WHERE role = 'assistant'",
                    "uq_academic_import_batch_committed_scope": "WHERE status = 'committed'",
                    "uq_academic_graduation_rule_published": "WHERE status = 'published'"}
        indexes = conn.execute(sa.text("SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public'")).fetchall()
        partial = {}
        for name, definition in indexes:
            if name in expected:
                assert " WHERE " in definition
                predicate = m._normalize_index_predicate(definition.split(" WHERE ", 1)[1])
                assert predicate == expected[name], (name, predicate)
                partial[name] = {"definition": definition, "predicate": predicate}
        assert set(partial) == set(expected)
        checks = conn.execute(sa.text(
            "SELECT conname,contype,pg_get_constraintdef(oid) AS definition "
            "FROM pg_constraint WHERE conrelid='user_llm_setting'::regclass AND contype='c'"
        )).mappings().all()
        checks = [dict(row) for row in checks]
        assert any(c["conname"] == "ck_user_llm_setting_mode" for c in checks)
    return {"columns": [dict(r) for r in info], "identities": sorted(identities), "partial_indexes": partial, "checks": checks}


def add_user(db, tag):
    from app.db.models import User
    user = User(username="m1a_" + tag + uuid4().hex[:10], password_hash="synthetic", role="student",
                display_name="合成用户", department="合成学院", grade="2023", status="active")
    db.add(user)
    db.flush()
    return user


def add_source(db, user):
    from app.db.models import Document, DocumentVersion, DocumentChunk
    doc = Document(title="合成来源", category="测试", scope="campus", owner_id=user.id, is_demo=False, status="active")
    db.add(doc)
    db.flush()
    version = DocumentVersion(document_id=doc.id, version_no=1, status="published", build_state="ready")
    db.add(version)
    db.flush()
    chunk = DocumentChunk(version_id=version.id, chunk_index=0, content="合成内容")
    db.add(chunk)
    db.flush()
    return doc, version, chunk


def expect_integrity(db, call, state):
    try:
        with db.begin_nested():
            call()
            db.flush()
    except IntegrityError as exc:
        assert getattr(exc.orig, "sqlstate", None) == state, str(exc.orig)
        return state
    raise AssertionError("expected IntegrityError " + state)


def stage_partial_unique(engine):
    from app.db.models import AcademicImportBatch, AcademicGraduationRule, Conversation, Message, UserLlmSetting
    with Session(engine) as db:
        user = add_user(db, "partial")
        _, version, _ = add_source(db, user)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        def batch(status):
            return AcademicImportBatch(user_id=user.id, kind="schedule", source_profile="p1_template", source_format="json",
                term="m1a-partial", scope="partial", status=status, preview_hash="a"*64, adapter_version="p1-v1",
                base_revision=0, identity_status="user_attested", created_at=now, expires_at=now)
        db.add_all([batch("previewed"), batch("previewed"), batch("committed")])
        db.flush()
        import_code = expect_integrity(db, lambda: db.add(batch("committed")), "23505")
        def rule(status, version_no):
            return AcademicGraduationRule(department="m1a_"+str(user.id), grade="2023", kind="graduation", version_no=version_no,
                status=status, source_version_id=version.id, rule_json="{}", created_at=now, updated_at=now)
        db.add_all([rule("superseded", 1), rule("superseded", 2), rule("published", 3)])
        db.flush()
        rule_code = expect_integrity(db, lambda: db.add(rule("published", 4)), "23505")
        conversation = Conversation(user_id=user.id, scope="campus", title="synthetic")
        db.add(conversation)
        db.flush()
        db.add_all([Message(conversation_id=conversation.id, request_id="same", role="user", content="u"),
                    Message(conversation_id=conversation.id, request_id="same", role="assistant", content="a")])
        db.flush()
        message_code = expect_integrity(db, lambda: db.add(Message(conversation_id=conversation.id, request_id="same", role="assistant", content="duplicate")), "23505")
        check_code = expect_integrity(db, lambda: db.add(UserLlmSetting(user_id=user.id, mode="invalid")), "23514")
        db.rollback()
    return {"previewed_duplicates": 2, "superseded_duplicates": 2, "user_plus_assistant": "allowed",
            "committed_duplicate": import_code, "published_duplicate": rule_code,
            "assistant_duplicate": message_code, "invalid_mode": check_code}


def stage_concurrency(engine):
    from app.academics import service as academics, schemas
    from app.conversations import service as conversations
    from app.core import db_locks
    from app.core.clock import clock
    from app.core.errors import AppError
    from app.db.models import Conversation, Message, DocumentVersion
    with Session(engine) as db:
        user = add_user(db, "concurrent")
        _, version, chunk = add_source(db, user)
        conversation = Conversation(user_id=user.id, scope="campus", title="合成并发")
        db.add(conversation)
        db.flush()
        uid, cid, vid, chunkid = user.id, conversation.id, version.id, chunk.id
        db.commit()
    actor = SimpleNamespace(user_id=uid, is_admin=False, role="student", department="合成学院", grade="2023")
    barrier = threading.Barrier(2)
    def insert():
        with Session(engine) as db:
            barrier.wait(timeout=20)
            row, inserted = conversations._insert_assistant_if_absent(actor, db, cid, "m1a-concurrent-request",
                result={"status":"cancelled","reason_code":"USER_CANCELLED","answer":"","citation_ids":[]},
                snapshot={}, evidence=[], scope="campus", started=clock.now())
            return {"id": row.id, "inserted": inserted}
    with ThreadPoolExecutor(max_workers=2) as executor:
        insert_results = list(executor.map(lambda _: insert(), range(2)))
    with Session(engine) as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(Message).where(Message.conversation_id==cid, Message.role=="assistant")) == 1
    assert sorted(r["inserted"] for r in insert_results) == [False, True]
    with Session(engine) as first, Session(engine) as second:
        db_locks.begin_write_tx(first)
        db_locks.lock_versions_for_share(first, [vid])
        second.execute(sa.text("SET LOCAL lock_timeout = '2s'"))
        began = time.monotonic()
        try:
            second.execute(sa.update(DocumentVersion).where(DocumentVersion.id==vid).values(status="withdrawn"))
        except OperationalError as exc:
            assert exc.orig.sqlstate == "55P03"
            lock_elapsed = time.monotonic()-began
            lock_state = exc.orig.sqlstate
            second.rollback()
        else:
            raise AssertionError("FOR SHARE did not block withdrawn UPDATE")
        first.commit()
        second.execute(sa.update(DocumentVersion).where(DocumentVersion.id==vid).values(status="withdrawn"))
        second.commit()
        row, inserted = conversations._insert_assistant_if_absent(actor, first, cid, "m1a-after-withdraw",
            result={"status":"answered","reason_code":"","answer":"old","citation_ids":[1]}, snapshot={},
            evidence=[{"version_id":vid,"chunk_id":chunkid,"source_id":"S1","build_id":None,"rank":1,"raw_distance":0}],
            scope="campus", started=clock.now())
        assert row.reason_code == "SOURCE_UNAVAILABLE" and inserted
    previews=[]
    for number in range(2):
        with Session(engine) as db:
            preview=academics.create_preview(actor, db,
                envelope={"kind":"schedule","term":"2026-2027-1","scope":"partial","source_profile":"p1_template","source_format":"json"},
                raw_records=[({"course_name":f"合成课程{number}","teacher":"","location":"","weekday":1,"section_start":1,"section_end":2,"weeks":[1],"term":"2026-2027-1"},"probe")])
            db.commit()
            previews.append(preview)
    before_lock=threading.Barrier(2)
    original=db_locks.lock_import_domain
    observed=[]
    def align_then_lock(db, **kwargs):
        before_lock.wait(timeout=20)
        original(db, **kwargs)
        locks=db.execute(sa.text("SELECT mode,granted FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'")).fetchall()
        assert any(granted for _,granted in locks)
        observed.append([list(row) for row in locks])
    db_locks.lock_import_domain=align_then_lock
    def commit(number):
        preview=previews[number]
        with Session(engine) as db:
            try:
                result=academics.commit_import(actor,db,preview["batch_id"],
                    {"expected_revision":0,"preview_hash":preview["preview_hash"],"idempotency_key":f"m1a-cas-{number}","explicit_confirmation":True,"scope":"partial"})
                db.commit()
                return {"status":"committed","result":result}
            except AppError as exc:
                db.rollback()
                assert exc.status_code==409
                return {"status":"conflict","code":exc.code,"http_status":exc.status_code}
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            import_results=list(executor.map(commit,range(2)))
    finally:
        db_locks.lock_import_domain=original
    assert sorted(r["status"] for r in import_results)==["committed","conflict"]
    return {"assistant":insert_results,"share_lock":{"sqlstate":lock_state,"elapsed_seconds":lock_elapsed,"after_commit_update":"success","later_reference":"SOURCE_UNAVAILABLE"},"import_cas":import_results,"xact_advisory_locks":observed,"barrier":"before lock_import_domain; after batch validation"}


def initialize_worker(url, output, start, queue):
    prepare_imports(url, Path(output))
    from app.core.database_lifecycle import initialize_database
    engine=sa.create_engine(url)
    try:
        start.wait(30)
        result=initialize_database(engine)
        queue.put({"result":result.__dict__})
    except BaseException:
        queue.put({"error":traceback.format_exc()})
    finally:
        engine.dispose()


def stage_advisory(engine, output):
    from app.core import database_lifecycle as lifecycle, migrations as m
    # Isolate destructive DDL to a new, explicit derived synthetic database.
    url=engine.url.set(database=engine.url.database+"_advisory")
    admin_url=engine.url.set(database="postgres")
    admin=sa.create_engine(admin_url,isolation_level="AUTOCOMMIT")
    name=engine.dialect.identifier_preparer.quote_identifier(url.database)
    with admin.connect() as conn:
        assert not conn.execute(sa.text("SELECT 1 FROM pg_database WHERE datname=:n"),{"n":url.database}).scalar(), "derived advisory synthetic DB already exists"
        conn.exec_driver_sql("CREATE DATABASE "+name)
    workers=[]
    secondary=None
    try:
        context=mp.get_context("spawn")
        start=context.Event()
        queue=context.Queue()
        workers=[context.Process(target=initialize_worker,args=(url.render_as_string(hide_password=False),str(output),start,queue)) for _ in range(2)]
        for worker in workers:worker.start()
        start.set()
        results=[queue.get(timeout=90) for _ in workers]
        exits=[]
        for worker in workers:
            worker.join(90)
            assert not worker.is_alive(), "initialization worker timeout"
            exits.append(worker.exitcode)
        assert exits==[0,0] and not any("error" in r for r in results),results
        assert sorted(r["result"]["action"] for r in results)==["created","unchanged"]
        secondary=sa.create_engine(url)
        with secondary.connect() as conn:
            assert conn.execute(sa.text("SELECT COUNT(*) FROM alembic_version")).scalar()==1
        original=m.ensure_current
        injected=[]
        def fail_after_lock(conn):
            held=conn.execute(sa.text("SELECT count(*) FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory' AND objid=782341 AND granted")).scalar()
            assert held==1
            injected.append(held)
            raise RuntimeError("m1a deliberate ensure_current failure after advisory acquisition")
        m.ensure_current=fail_after_lock
        try:
            try:lifecycle.initialize_database(secondary)
            except lifecycle.DatabaseInitializationError:pass
            else:raise AssertionError("failure injection did not fail")
        finally:m.ensure_current=original
        with secondary.connect() as conn:
            residual=conn.execute(sa.text("SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND objid=782341 AND database=(SELECT oid FROM pg_database WHERE datname=current_database())")).scalar()
            assert residual==0
        recovered=lifecycle.initialize_database(secondary)
        assert recovered.action=="unchanged"
        secondary.dispose()
        return {"process_results":results,"process_exits":exits,"injected_after_lock":injected,"remaining_782341_locks":residual,"recovery":recovered.__dict__,"database":url.database}
    finally:
        if secondary is not None:
            secondary.dispose()
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(10)
                if worker.is_alive():
                    worker.kill()
                    worker.join(10)
        with admin.connect() as conn:conn.exec_driver_sql("DROP DATABASE "+name+" WITH (FORCE)")
        admin.dispose()


def stage_seed(engine):
    from app.core import migrations as m
    data=json.loads((ROOT/"backend/migrations/seeds/schools_v1.json").read_text(encoding="utf-8"))
    assert len(data["items"])==data["meta"]["dedup_count"]==2593
    assert all(set(i)=={"id","code","name","province","city"} for i in data["items"])
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT COUNT(*) FROM school")).scalar()==2593
        assert conn.execute(sa.text("SELECT id,name FROM school WHERE has_campus_kb")).fetchall()==[(3442,"重庆文理学院")]
        assert conn.execute(sa.text("SELECT COUNT(DISTINCT code) FROM school")).scalar()==2593
        conn.rollback()
        # All prior probe rows are synthetic; verify migration backfill from 0008.
        with conn.begin():migrate(conn,m.REV_0008,downgrade=True)
    with engine.begin() as conn:
        uid=conn.execute(sa.text('INSERT INTO "user" (username,password_hash,role,display_name,department,grade,status,created_at) VALUES (:name,\'hash\',\'student\',\'合成\',\'\',\'\',\'active\',CURRENT_TIMESTAMP) RETURNING id'),{"name":"m1a_old_"+uuid4().hex[:8]}).scalar_one()
        for scope in ("campus","personal"):
            conn.execute(sa.text("INSERT INTO document (title,category,scope,owner_id,is_demo,status,created_at) VALUES ('合成','测试',:scope,:uid,false,'active',CURRENT_TIMESTAMP)"),{"scope":scope,"uid":uid})
        conn.execute(sa.text("INSERT INTO chat_room (name,description,is_open,last_seq) VALUES ('m1a-old-room','',true,0)"))
        for _ in range(2):
            conn.execute(sa.text("INSERT INTO study_task (owner_id,title,scheduled_date,estimated_minutes,priority,status,version,created_at,updated_at) VALUES (:uid,'合成任务',CURRENT_DATE,30,'normal','todo',1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"),{"uid":uid})
        migrate(conn,m.HEAD_REVISION)
        user=conn.execute(sa.text('SELECT school_id,major,school_verified_type,target_track FROM "user" WHERE id=:id'),{"id":uid}).one()
        assert tuple(user)==(3442,"","self_selected","")
        docs=conn.execute(sa.text("SELECT scope,school_id FROM document WHERE owner_id=:id ORDER BY scope"),{"id":uid}).fetchall()
        assert docs==[("campus",3442),("personal",None)]
        assert conn.execute(sa.text("SELECT school_id,room_kind FROM chat_room WHERE name='m1a-old-room'")).one()==(3442,"campus")
        tasks=conn.execute(sa.text("SELECT client_uuid,sync_seq,kind FROM study_task WHERE owner_id=:id"),{"id":uid}).fetchall()
        assert len(tasks)==2 and len({r[0] for r in tasks})==2
        assert all(r[0] and r[1:]==(0,"task") for r in tasks)
    return {"schools":2593,"campus_kb_school":3442,"user":list(user),"documents":[list(r) for r in docs],"tasks":[list(r) for r in tasks],"seed_schema":"exactly id/code/name/province/city"}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--url",required=True)
    parser.add_argument("--stage",choices=STAGES,required=True)
    parser.add_argument("--output-dir",type=Path,default=ROOT/"tmp"/("m1a-"+datetime.now().strftime("%Y%m%d-%H%M%S")+"-evidence"))
    args=parser.parse_args()
    url=sa.engine.make_url(args.url)
    if url.drivername!="postgresql+psycopg" or url.host!="127.0.0.1" or url.port!=55432 or not (url.database or "").startswith("m1a_test"):
        raise SystemExit("Only explicit local synthetic m1a_test* databases are allowed")
    output=args.output_dir.resolve()
    output.mkdir(parents=True,exist_ok=True)
    started=datetime.now(timezone.utc)
    record={"argv":sys.argv,"cwd":str(Path.cwd()),"started":started.isoformat(),"stage":args.stage,"exit":None,"timed_out":False,"elapsed_seconds":None}
    path=output/("pg-"+args.stage+".json")
    path.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding="utf-8")
    clock=time.monotonic()
    engine=None
    try:
        prepare_imports(args.url,output)
        engine=sa.create_engine(url,pool_size=8,max_overflow=8,pool_pre_ping=True)
        functions={"migrate":stage_migrate,"structure":stage_structure,"partial-unique":stage_partial_unique,"concurrency":stage_concurrency,"seed":stage_seed}
        record["result"]=stage_advisory(engine,output) if args.stage=="advisory" else functions[args.stage](engine)
        record["exit"]=0
    except BaseException:
        record["exit"]=1
        record["error"]=traceback.format_exc()
    finally:
        if engine is not None:engine.dispose()
        record["elapsed_seconds"]=time.monotonic()-clock
        path.write_text(json.dumps(record,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
    print(path.read_text(encoding="utf-8"))
    return record["exit"]


if __name__=="__main__":
    raise SystemExit(main())
