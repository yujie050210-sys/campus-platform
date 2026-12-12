"""DB-budgeted ARQ worker. A detached provider thread can never publish."""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
from datetime import timedelta

from sqlalchemy import and_, or_, select, update, text

from app.core.config import settings
from app.core.db_locks import enter_user_write_tx, begin_write_tx
from app.core.errors import AppError

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
LEASE_TTL = 240
PROVIDER_TIMEOUT = 90.0
SYNC_TIMEOUT = 60.0


async def enqueue(task_id, *, redis=None, delay=0):
    owned_pool = None
    try:
        if redis is None:
            from arq.connections import create_pool, RedisSettings
            owned_pool = redis = await create_pool(RedisSettings.from_dsn(settings.redis_url))
        # No fixed job id: re-enqueue while the current ARQ job exists is required.
        await redis.enqueue_job("compile_personal_wiki", task_id, _defer_by=timedelta(seconds=delay))
        return True
    except Exception:
        log.warning("wiki enqueue failed task=%s; DB queued compensation remains active", task_id)
        return False
    finally:
        if owned_pool is not None:
            try:
                await owned_pool.aclose()
            except Exception:
                log.warning("wiki enqueue pool close failed")


def claim_task(task_id, max_attempts):
    from app.core.db import SessionLocal
    from app.db.models import WikiCompileTask
    from app.wiki import service as s
    # Phase 1 only ever locks this single task, commits before acquiring a user lock.
    with SessionLocal() as db:
        now, token = s.now(), secrets.token_hex(24)
        count = db.execute(update(WikiCompileTask).where(
            WikiCompileTask.id == task_id, WikiCompileTask.status == "queued",
            WikiCompileTask.attempt < max_attempts, WikiCompileTask.llm_calls_used < 3,
            or_(WikiCompileTask.next_retry_at.is_(None), WikiCompileTask.next_retry_at <= now),
        ).values(status="running", stage="load_sources", attempt=WikiCompileTask.attempt + 1,
                 repair_attempts=0, lease_token=token, lease_expires_at=now + timedelta(seconds=LEASE_TTL),
                 next_retry_at=None, started_at=now, updated_at=now)).rowcount
        db.commit()
        return token if count == 1 else None


def heartbeat(task_id, token, *, stage, consume=False, repair=False):
    from app.core.db import SessionLocal
    from app.db.models import WikiCompileTask
    from app.wiki import service as s
    with SessionLocal() as db:
        values = dict(stage=stage, updated_at=s.now(), lease_expires_at=s.now() + timedelta(seconds=LEASE_TTL))
        conditions = [WikiCompileTask.id == task_id, WikiCompileTask.status == "running",
                      WikiCompileTask.lease_token == token, WikiCompileTask.lease_expires_at > s.now()]
        if consume:
            conditions.append(WikiCompileTask.llm_calls_used < 3)
            values["llm_calls_used"] = WikiCompileTask.llm_calls_used + 1
        if repair:
            conditions.append(WikiCompileTask.repair_attempts < 1)
            values["repair_attempts"] = WikiCompileTask.repair_attempts + 1
        changed = db.execute(update(WikiCompileTask).where(*conditions).values(**values)).rowcount
        db.commit()  # Budget is durable BEFORE the external call.
        if changed != 1:
            s.fail("LEASE_OR_BUDGET_LOST", 409)


def fail_task(task_id, token, code, max_attempts):
    from app.core.db import SessionLocal
    from app.db.models import WikiCompileTask
    from app.wiki import service as s
    with SessionLocal() as db:
        if db.get_bind().dialect.name == "sqlite":
            db.execute(text("PRAGMA busy_timeout=3000"))
        else:
            db.execute(text("SET LOCAL lock_timeout = '3000ms'"))
        begin_write_tx(db)
        row = db.scalar(select(WikiCompileTask).where(WikiCompileTask.id == task_id).with_for_update())
        if row is None or row.status != "running" or row.lease_token != token:
            return None
        permanent = code in {"SOURCE_UNAVAILABLE", "SOURCE_STALE", "EMPTY_SOURCE", "LLM_CONFIG_INVALID",
                             "LOCAL_GATEWAY_COMPILE_UNSUPPORTED", "LEASE_OR_BUDGET_LOST"}
        retry = not permanent and row.attempt < max_attempts and row.llm_calls_used < 3
        delay = min(60, 2 ** row.attempt) if retry else None
        row.status = "queued" if retry else ("canceled" if code == "SOURCE_UNAVAILABLE" else "dead_letter")
        row.error_code, row.error_summary = code, "编译未完成，请检查来源或模型设置后重试"
        row.lease_token = row.lease_expires_at = None
        row.next_retry_at = s.now() + timedelta(seconds=delay) if retry else None
        row.updated_at = s.now()
        if not retry:
            row.finished_at = s.now()
        db.commit()
        return delay


async def compile_personal_wiki(ctx, task_id, *, synchronous=False):
    from app.core.db import SessionLocal
    from app.db.models import WikiCompileTask
    from app.wiki import service as s
    max_attempts = 1 if synchronous else MAX_ATTEMPTS
    token = claim_task(task_id, max_attempts)
    if token is None:
        return {"claimed": False}
    timeout = SYNC_TIMEOUT if synchronous else PROVIDER_TIMEOUT
    deadline = asyncio.get_running_loop().time() + timeout
    try:
        with SessionLocal() as db:
            task = db.get(WikiCompileTask, task_id)
            user_id = task.owner_id
            sources, text = s.load_compile_input(db, task)
            if task.provider_mode == "mock":
                raw = s.mock_output(task, sources, text)
                provider = None
            elif task.provider_mode == "byok":
                provider = s.provider_for_task(db, task, timeout)
                raw = None
            else:
                s.fail("LOCAL_GATEWAY_COMPILE_UNSUPPORTED")
        prompt = json.dumps({"sources": sources, "text": text}, ensure_ascii=False)
        if provider is not None:
            heartbeat(task_id, token, stage="generate", consume=True)
            # Reserve a short finalization window in the 60s synchronous fallback.
            raw = await asyncio.wait_for(asyncio.to_thread(provider.generate, s.SYSTEM_PROMPT, prompt),
                                         timeout=max(.001, deadline - asyncio.get_running_loop().time() - (4 if synchronous else 0)))
        try:
            pages = s.validate_output(raw, sources)
        except AppError:
            if provider is None or synchronous:
                raise
            heartbeat(task_id, token, stage="generate", consume=True, repair=True)
            raw = await asyncio.wait_for(asyncio.to_thread(provider.generate, s.SYSTEM_PROMPT,
                        prompt + '\nReturn corrected schema-compliant JSON.'),
                        timeout=max(.001, deadline - asyncio.get_running_loop().time()))
            pages = s.validate_output(raw, sources)
        heartbeat(task_id, token, stage="publish")
        # Phase 2 lock order is USER -> TASK -> SOURCE; Phase 1 is already committed.
        with SessionLocal() as db:
            enter_user_write_tx(db, user_id)
            task = db.get(WikiCompileTask, task_id)
            result = s.publish(db, task, token, pages)
            db.commit()
        return result
    except Exception as exc:
        code = "PROVIDER_TIMEOUT" if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) else (
            exc.code if isinstance(exc, AppError) else "COMPILE_ERROR")
        # Deliberately no await/to_thread here: timeout state transition is immediate.
        # Failure state transition has an explicit 3s database lock timeout;
        # enqueue happens only after its commit and never owns retry authority.
        delay = fail_task(task_id, token, code, max_attempts)
        if delay is not None:
            await enqueue(task_id, redis=ctx.get("redis"), delay=delay)
        return {"error_code": code}


async def reap_expired_wiki_compile_tasks(ctx):
    from app.core.db import SessionLocal
    from app.db.models import WikiCompileTask
    from app.wiki import service as s
    now = s.now()
    age = now - timedelta(seconds=60)
    eligible = or_(
        and_(WikiCompileTask.status == "running", WikiCompileTask.lease_expires_at < now),
        and_(WikiCompileTask.status == "queued", WikiCompileTask.updated_at < age,
             or_(and_(WikiCompileTask.next_retry_at.is_not(None), WikiCompileTask.next_retry_at <= now),
                 and_(WikiCompileTask.next_retry_at.is_(None), WikiCompileTask.attempt == 0))),
    )
    with SessionLocal() as db:
        ids = list(db.scalars(select(WikiCompileTask.id).where(eligible).order_by(WikiCompileTask.id).limit(100)))
    requeued = dead = 0
    for task_id in ids:
        with SessionLocal() as db:
            begin_write_tx(db)
            row = db.scalar(select(WikiCompileTask).where(WikiCompileTask.id == task_id, eligible).with_for_update())
            if row is None:
                continue
            exhausted = row.attempt >= 3 or row.llm_calls_used >= 3
            row.status = "dead_letter" if exhausted else "queued"
            row.lease_token = row.lease_expires_at = None
            # Keep the exact dual predicate eligible even if enqueue fails for
            # an initial orphan (attempt=0) that has no retry timestamp yet.
            row.next_retry_at = now if not exhausted else None
            row.updated_at = now
            if exhausted:
                row.error_code = "LEASE_EXPIRED_RETRY_LIMIT"
                row.error_summary = "编译重试预算已用尽"
                row.finished_at = now
            db.commit()
        if exhausted:
            dead += 1
        else:
            requeued += int(await enqueue(task_id, redis=ctx.get("redis")))
    return {"requeued": requeued, "dead_letter": dead}
