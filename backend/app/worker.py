"""Minimal arq worker; importing it must not initialize the web app or DB."""
from datetime import datetime, timezone

from arq.connections import RedisSettings
from arq.worker import func
from arq import cron

from app.core.config import settings
from app.rag.ingest_worker import ingest_document_version
from app.wiki.compiler_worker import compile_personal_wiki, reap_expired_wiki_compile_tasks


async def reap_deleted_document_files(ctx):
    from app.knowledge.service import reap_deleted_document_files as reap
    return await reap(ctx)


async def ping(ctx: dict) -> dict:
    return {"pong": True, "ts": datetime.now(timezone.utc).isoformat()}


class WorkerSettings:
    functions = [ping, func(ingest_document_version, max_tries=3), func(compile_personal_wiki, max_tries=1, timeout=360)]
    cron_jobs = [cron(reap_expired_wiki_compile_tasks, second=0, timeout=30),
                 cron(reap_deleted_document_files, minute={0, 15, 30, 45}, timeout=60)]
    max_jobs = settings.worker_max_jobs
    job_timeout = 300
    health_check_interval = 15
    redis_settings = RedisSettings.from_dsn(settings.redis_url or "redis://localhost:6379/0")
