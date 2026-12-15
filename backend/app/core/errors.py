"""统一错误契约：code / message / request_id，不返回堆栈。"""
from __future__ import annotations

import uuid
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse


class AppError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400, detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.detail = detail or {}


def not_found(message: str = "该记录不存在或已不可访问") -> AppError:
    return AppError("NOT_FOUND", message, 404)


def forbidden(message: str = "你没有权限查看此内容") -> AppError:
    return AppError("FORBIDDEN", message, 403)


def unauthorized(message: str = "会话已失效，请从启动器重新连接") -> AppError:
    return AppError("UNAUTHORIZED", message, 401)


def conflict(message: str, code: str = "CONFLICT") -> AppError:
    return AppError(code, message, 409)


def invalid(message: str, code: str = "VALIDATION_ERROR") -> AppError:
    return AppError(code, message, 422)


async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "code": exc.code,
            "message": exc.message,
            "request_id": getattr(request.state, "request_id", "-"),
            "detail": exc.detail,
        },
        headers=getattr(exc, "headers", None),
    )


def new_request_id() -> str:
    return f"req_{uuid.uuid4().hex[:16]}"
