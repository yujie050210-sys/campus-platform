"""Shared request quotas and one bounded ingestion slot per API process."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from functools import wraps
import re
import tempfile
import threading
import time

from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.core.config import settings
from app.core.errors import AppError
from app.core.redis_bus import MemoryBus, RedisBus
from app.db.models import User


class ResourceLimiter:
    def __init__(self, namespace: str, limit: int, window_seconds: int = 60):
        self.namespace, self.limit, self.window_seconds = namespace, limit, window_seconds
        self._memory = MemoryBus()
        self._bus = None
        self._init_lock = threading.Lock()

    def _backend(self):
        with self._init_lock:
            if self._bus is None:
                if settings.redis_url.strip():
                    import redis
                    self._bus = RedisBus(redis.Redis.from_url(settings.redis_url,
                        socket_connect_timeout=1, socket_timeout=1), ns=self.namespace)
                else:
                    self._bus = self._memory
            return self._bus

    def consume(self, key: tuple) -> None:
        args = dict(limit=self.limit, window_seconds=self.window_seconds, now=time.time())
        try:
            retry = self._backend().window_consume(key, **args)
        except Exception:
            # The local release uses one API process. Redis failure retains a
            # process-local quota instead of disabling protection altogether.
            self._bus = self._memory
            retry = self._memory.window_consume(key, **args)
        if retry:
            exc = AppError("RATE_LIMITED", "请求过于频繁，请稍后重试", 429, {"retry_after": retry})
            exc.headers = {"Retry-After": str(retry)}
            raise exc

    def check(self, actor, db) -> None:
        # Recreated databases can reuse both the path and a numeric user ID.
        # Account creation time is stable across sign-ins and IP changes.
        url = db.get_bind().url
        database = (url.get_backend_name(), url.host, url.port, url.database)
        created = db.scalar(select(User.created_at).where(User.id == actor.user_id))
        self.consume((database, actor.user_id, created))

    def reset(self) -> None:
        self._memory.reset()
        if self._bus is not None and self._bus is not self._memory:
            self._bus.reset()


generation_limiter = ResourceLimiter("generation", 20)
upload_limiter = ResourceLimiter("uploads", 6)
_ingestion_semaphore = threading.BoundedSemaphore(1)
_ingestion_local = threading.local()


@contextmanager
def ingestion_slot():
    """Reentrant on the owning thread so upload -> inline build shares a slot."""
    depth = getattr(_ingestion_local, "depth", 0)
    if not depth and not _ingestion_semaphore.acquire(blocking=False):
        exc = AppError("INGESTION_BUSY", "已有资料正在处理，请稍后重试", 503)
        exc.headers = {"Retry-After": "1"}
        raise exc
    _ingestion_local.depth = depth + 1
    try:
        yield
    finally:
        _ingestion_local.depth = depth
        if not depth:
            _ingestion_semaphore.release()


def serialized_ingestion(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with ingestion_slot():
            return function(*args, **kwargs)
    return wrapped


def read_upload(file) -> bytes:
    content = file.file.read(settings.upload_max_bytes + 1)
    if len(content) > settings.upload_max_bytes:
        raise AppError("FILE_TOO_LARGE", f"文件超过 {settings.upload_max_mb} MB 上限", 413)
    return content


_UPLOAD_PATH = re.compile(r"^/api/v1/(?:personal-documents|admin/documents(?:/[^/]+/versions)?)/?$")


class UploadBodyLimitMiddleware:
    """Bound actual multipart bytes before FastAPI parses/spools its parts.

    A bounded temporary spool also handles chunked bodies without trusting a
    Content-Length header. Disk operations run off the event loop.
    """
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") != "POST" or not _UPLOAD_PATH.fullmatch(scope["path"]):
            return await self.app(scope, receive, send)
        limit = settings.upload_max_bytes + 256 * 1024
        headers = dict(scope.get("headers", []))
        try:
            declared = int(headers.get(b"content-length", b"0"))
        except ValueError:
            declared = 0
        if declared > limit:
            return await self._reject(scope, receive, send)
        with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as body:
            total = 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                total += len(chunk)
                if total > limit:
                    return await self._reject(scope, receive, send)
                await asyncio.to_thread(body.write, chunk)
                if not message.get("more_body", False):
                    break
            await asyncio.to_thread(body.seek, 0)
            remaining = total

            async def bounded_receive():
                nonlocal remaining
                if remaining:
                    chunk = await asyncio.to_thread(body.read, min(64 * 1024, remaining))
                    remaining -= len(chunk)
                    return {"type": "http.request", "body": chunk, "more_body": remaining > 0}
                return {"type": "http.request", "body": b"", "more_body": False}

            await self.app(scope, bounded_receive, send)

    @staticmethod
    async def _reject(scope, receive, send):
        response = JSONResponse(status_code=413, content={"code": "FILE_TOO_LARGE",
            "message": "上传请求超过大小上限", "request_id": scope.get("state", {}).get("request_id", "-")})
        await response(scope, receive, send)
