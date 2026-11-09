"""应用工厂：模块化单体入口。"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.admin.routes import router as admin_router
from app.agent.routes import router as agent_router
from app.auth.routes import router as auth_router
from app.community.routes import router as community_router
from app.community.ws import router as ws_router
from app.conversations.routes import router as conversations_router
from app.core.config import PROJECT_DIR, settings
from app.core.db import SessionLocal, engine, init_db
from app.core.errors import AppError, app_error_handler, new_request_id
from app.knowledge.routes import router as library_router
from app.privacy.routes import router as privacy_router
from app.study.routes import router as study_router

API_PREFIX = "/api/v1"


def create_app() -> FastAPI:
    app = FastAPI(title=settings.app_name, version="1.0.0", docs_url="/api/docs", openapi_url="/api/openapi.json")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-Id"],
    )

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next):
        request.state.request_id = request.headers.get("x-request-id") or new_request_id()
        response = await call_next(request)
        response.headers["X-Request-Id"] = request.state.request_id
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
        return {"status": "ok", "database": "up", "provider": settings.model_provider}

    # 桌面端把前端产物打进了 sidecar，路径由 FRONTEND_DIST 指定；
    # 浏览器部署仍走 PROJECT_DIR/frontend/dist，两种形态共用同一套托管逻辑。
    dist = Path(os.environ.get("FRONTEND_DIST", str(PROJECT_DIR / "frontend" / "dist")))
    if dist.exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str):
            if full_path.startswith(("api/", "ws", "health/")):
                return JSONResponse(status_code=404, content={"code": "NOT_FOUND", "message": "接口不存在"})
            candidate = dist / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(dist / "index.html")

    @app.on_event("startup")
    def _startup() -> None:
        init_db()
        if settings.demo_mode and _is_empty():
            from app.db.seed import seed_demo_data

            seed_demo_data()

    return app


def _is_empty() -> bool:
    from app.db.models import User

    with SessionLocal() as db:
        return db.query(User).count() == 0


app = create_app()
