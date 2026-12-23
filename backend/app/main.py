"""应用工厂：模块化单体入口。"""
from __future__ import annotations

import os
import asyncio
import logging
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.academics.routes import router as academics_router
from app.admin.routes import router as admin_router
from app.agent.routes import router as agent_router
from app.system.routes import router as system_router
from app.conversations.routes import router as conversations_router
from app.projects.routes import router as projects_router
from app.core.config import PROJECT_DIR, settings
from app.core.db import SessionLocal, engine, init_db
from app.core.errors import AppError, app_error_handler, new_request_id
from app.core.resource_limits import UploadBodyLimitMiddleware
from app.knowledge.routes import router as library_router
from app.privacy.routes import router as privacy_router
from app.study.routes import router as study_router
from app.settings.routes import router as settings_router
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
    context = app.state.startup_context
    if context is None:
        raise RuntimeError('Use python -m app.cli serve; trusted listener context required')
    app.state.ready = False
    Path(settings.file_storage_root).mkdir(parents=True, exist_ok=True)
    admission = context.get('schema_admission')
    if admission is None and context.get('testing'):
        init_db()
    else:
        from app.core.schema_contract import initialize_serve_database
        if admission is None or admission.school_id != settings.school_id or admission.demo != context['demo']:
            raise RuntimeError('Trusted workspace admission is missing or disagrees with startup settings')
        initialize_serve_database(engine, admission)
    from app.auth.workspace import initialize_owner
    from app.db.models import UserSession
    from app.core.clock import clock
    from sqlalchemy import update
    with SessionLocal() as db:
        app.state.binding = initialize_owner(db, 'demo' if context['demo'] else 'personal',
                                             allow_create=context.get('allow_create', False))
        db.execute(update(UserSession).values(revoked_at=clock.now().replace(tzinfo=None)))
        if context['demo']:
            from app.db.seed import seed_demo_data
            seed_demo_data(db)
        db.commit()
    if context['demo']:
        from app.admin.eval_candidates import export_lock, get_export_dir
        from app.system.cleanup import recover_cleanup
        with export_lock(get_export_dir()):
            with SessionLocal() as db:
                app.state.demo_cleanup_pending = recover_cleanup(db, get_export_dir())
    app.state.export_subsystem_degraded = await asyncio.to_thread(_recover_eval_exports)
    app.state.ready = True
    try:
        yield
    finally:
        app.state.ready = False



def create_app(*, startup_context=None) -> FastAPI:
    app = FastAPI(title=settings.app_name, version="1.0.0", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=_lifespan)

    app.state.startup_context = startup_context
    app.state.ready = False
    from app.auth.workspace import LaunchTickets
    app.state.tickets = LaunchTickets()
    app.add_middleware(UploadBodyLimitMiddleware)

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next):
        request.state.request_id = request.headers.get("x-request-id") or new_request_id()
        response = await call_next(request)
        response.headers["X-Request-Id"] = request.state.request_id
        return response

    app.add_exception_handler(AppError, app_error_handler)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # No Pydantic input echo: ticket and other sensitive request bodies stay private.
        return JSONResponse(status_code=422, content={'code': 'VALIDATION_ERROR',
            'message': '请求字段无效', 'request_id': getattr(request.state, 'request_id', '-'), 'detail': {}})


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
        system_router,
        study_router,
        library_router,
        conversations_router,
        projects_router,
        agent_router,
        admin_router,
        privacy_router,
        academics_router,
        settings_router,
        sync_router,
        notifications_router,
        wiki_router,
    ):
        app.include_router(router, prefix=API_PREFIX)

    @app.get("/health/live")
    def live():
        return {"status": "ok", "app": settings.app_name, "provider": settings.model_provider, "model_calls": 0}

    @app.get("/health/ready")
    def ready():
        if not app.state.ready:
            return JSONResponse(status_code=503, content={"status": "unavailable"})
        from app.core.schema_contract import read_only_sqlite, require_current_workspace
        from app.core.storage import storage
        if not storage.root.is_dir() or not os.access(storage.root, os.R_OK | os.W_OK):
            return JSONResponse(status_code=503, content={'status': 'unavailable', 'storage': 'down'})
        binding = app.state.binding
        with ExitStack() as stack:
            try:
                source = (read_only_sqlite(Path(engine.url.database))
                          if engine.dialect.name == "sqlite" else engine.connect())
                connection = stack.enter_context(source)
                connection.execute(text("SELECT 1"))
            except Exception:
                return JSONResponse(status_code=503, content={"status": "unavailable", "database": "down"})
            try:
                owner = require_current_workspace(connection, demo=binding.is_demo, school_id=binding.school_id)
                if (owner.id, owner.workspace_id) != (binding.owner_id, binding.workspace_id):
                    raise ValueError("Workspace owner changed")
            except Exception:
                return JSONResponse(status_code=503, content={"status": "unavailable"})
        if settings.redis_url:
            from app.core.redis_bus import get_bus
            try:
                if not get_bus().ping():
                    raise RuntimeError('Redis unavailable')
            except Exception:
                return JSONResponse(status_code=503, content={"status": "unavailable"})
        return {"status": "ok", "database": "up", "provider": settings.model_provider,
                'exports': 'degraded' if app.state.export_subsystem_degraded else 'ready'}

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

    from app.auth.local_http import LocalBoundary
    context = startup_context or {}
    app.add_middleware(LocalBoundary, port=context.get('port', settings.listen_port), testing=context.get('testing', False))
    return app


app = create_app()
