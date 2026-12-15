"""应用工厂：模块化单体入口。"""
from __future__ import annotations

import os
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.academics.routes import router as academics_router
from app.admin.routes import router as admin_router
from app.agent.routes import router as agent_router
from app.auth.routes import router as auth_router
from app.community.routes import router as community_router
from app.community.ws import router as ws_router
from app.conversations.routes import router as conversations_router
from app.core.config import PROJECT_DIR, settings
from app.core.db import SessionLocal, engine, init_db
from app.core.errors import AppError, app_error_handler, new_request_id
from app.core.resource_limits import UploadBodyLimitMiddleware
from app.knowledge.routes import router as library_router
from app.privacy.routes import router as privacy_router
from app.study.routes import router as study_router
from app.settings.routes import router as settings_router
from app.tracks.routes import router as tracks_router
from app.sync.routes import router as sync_router
from app.notifications.routes import router as notifications_router
from app.wiki.routes import router as wiki_router

API_PREFIX = "/api/v1"


def _recover_eval_exports() -> bool:
    from app.admin.eval_candidates import export_lock, get_export_dir, recover_pending_exports
    export_dir = get_export_dir()
    try:
        with export_lock(export_dir):
            with SessionLocal() as db:
                recover_pending_exports(db, export_dir)
    except AppError as exc:
        if exc.code != "EXPORT_MANIFEST_CORRUPTED":
            raise
        logging.getLogger(__name__).critical("export_subsystem_degraded code=%s", exc.code)
        return True
    return False


@asynccontextmanager
async def _lifespan(app: FastAPI):
    if settings.require_redis_pubsub and not settings.redis_url:
        raise RuntimeError("REQUIRE_REDIS_PUBSUB requires REDIS_URL")
    init_db()
    if settings.demo_mode and _is_empty():
        from app.db.seed import seed_demo_data
        seed_demo_data()
    # File locking can wait for another API worker; keep that wait off the
    # asyncio loop while preserving strict recovery-before-serving ordering.
    app.state.export_subsystem_degraded = await asyncio.to_thread(_recover_eval_exports)
    from app.community.ws import start_community_runtime, stop_community_runtime
    await start_community_runtime()
    try:
        yield
    finally:
        await stop_community_runtime()


def create_app() -> FastAPI:
    app = FastAPI(title=settings.app_name, version="1.0.0", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=_lifespan)

    app.add_middleware(UploadBodyLimitMiddleware)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(dict.fromkeys([*settings.origins, *settings.desktop_origins_list])),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-Id", "Accept-Ranges", "Content-Range", "Content-Length", "ETag", "Content-Disposition"],
    )

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next):
        request.state.request_id = request.headers.get("x-request-id") or new_request_id()
        response = await call_next(request)
        response.headers["X-Request-Id"] = request.state.request_id
        if "Retry-After" in response.headers and "Access-Control-Expose-Headers" in response.headers:
            response.headers["Access-Control-Expose-Headers"] += ", Retry-After"
        return response

    app.add_exception_handler(AppError, app_error_handler)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):  # noqa: ANN001
        return JSONResponse(
            status_code=500,
            content={
                "code": "INTERNAL_ERROR",
                "message": "服务暂时不可用，请稍后重试",
                "request_id": getattr(request.state, "request_id", "-"),
            },
        )

    for router in (
        auth_router,
        study_router,
        library_router,
        conversations_router,
        agent_router,
        community_router,
        admin_router,
        privacy_router,
        academics_router,
        tracks_router,
        settings_router,
        sync_router,
        notifications_router,
        wiki_router,
    ):
        app.include_router(router, prefix=API_PREFIX)
    app.include_router(ws_router)

    @app.get("/health/live")
    def live():
        return {"status": "ok", "app": settings.app_name, "provider": settings.model_provider, "model_calls": 0}

    @app.get("/health/ready")
    def ready():
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except Exception:  # noqa: BLE001
            return JSONResponse(status_code=503, content={"status": "unavailable", "database": "down"})
        if settings.redis_url:
            from app.community.ws import bus_ready
            if not bus_ready():
                return JSONResponse(status_code=503, content={"status":"unavailable","database":"up","redis":"down"})
        return {"status": "ok", "database": "up", "provider": settings.model_provider}

    # 桌面端把前端产物打进了 sidecar，路径由 FRONTEND_DIST 指定；
    # 浏览器部署仍走 PROJECT_DIR/frontend/dist，两种形态共用同一套托管逻辑。
    dist = Path(os.environ.get("FRONTEND_DIST", str(PROJECT_DIR / "frontend" / "dist")))
    if dist.exists():
        root = dist.resolve()
        assets, index = (root / "assets").resolve(), (root / "index.html").resolve()
        if not assets.is_relative_to(root) or not index.is_relative_to(root):
            raise RuntimeError("Frontend assets and index must stay inside FRONTEND_DIST")
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str):
            # ASGI servers decode once; reject nested encodings as well as
            # Windows separators/drive paths before checking the real target.
            for _ in range(8):
                decoded = unquote(full_path)
                if decoded == full_path:
                    break
                full_path = decoded
            else:
                return JSONResponse(status_code=404, content={"code": "NOT_FOUND", "message": "路径不可访问"})
            full_path = full_path.replace("\\", "/")
            parts = full_path.split("/")
            if (".." in parts or ":" in full_path or "\x00" in full_path
                    or full_path.startswith("/")
                    or parts[0] in {"api", "ws", "health", "docs", "redoc", "openapi.json"}):
                return JSONResponse(status_code=404, content={"code": "NOT_FOUND", "message": "接口不存在"})
            try:
                candidate = (root / full_path).resolve()
            except (OSError, ValueError):
                return JSONResponse(status_code=404, content={"code": "NOT_FOUND", "message": "路径不可访问"})
            if not candidate.is_relative_to(root):
                return JSONResponse(status_code=404, content={"code": "NOT_FOUND", "message": "路径不可访问"})
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(index)

    return app


def _is_empty() -> bool:
    from app.db.models import User

    with SessionLocal() as db:
        return db.query(User).count() == 0


app = create_app()
