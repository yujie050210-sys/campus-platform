"""认证接口：POST /auth/login 等，统一 /api/v1 前缀在 main 中挂载。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.service import (
    Actor,
    audit,
    check_origin,
    create_session,
    hash_password,
    public_user,
    require_actor,
    resolve_session,
    revoke_sessions,
    verify_password,
)
from app.core.clock import clock
from app.core.config import settings
from app.core.db import get_db
from app.core.errors import AppError, unauthorized
from app.db.models import User, UserSession

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginInput(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class PasswordInput(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        settings.session_cookie,
        token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


@router.post("/login")
def login(payload: LoginInput, request: Request, response: Response, db: Session = Depends(get_db)):
    check_origin(request)
    user = db.scalar(select(User).where(User.username == payload.username.strip()))
    # 统一错误，不暴露账号是否存在
    if user is None or not verify_password(payload.password, user.password_hash) or user.status != "active":
        raise AppError("INVALID_CREDENTIALS", "账号或密码不正确", 401)
    token, session = create_session(db, user, request)
    audit(db, user.id, "auth.login", "user", user.id)
    db.commit()
    _set_cookie(response, token)
    return {
        "user": public_user(user),
        "csrf_token": session.csrf_token,
        "expires_at": session.expires_at.isoformat() + "Z",
        "demo_mode": settings.demo_mode,
        "model_provider": settings.model_provider,
    }


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db), actor: Actor = Depends(require_actor)):
    from app.community.ws import close_user_connections

    session = db.get(UserSession, actor.session_id)
    if session:
        session.revoked_at = clock.now().replace(tzinfo=None)
    audit(db, actor.user_id, "auth.logout", "session", actor.session_id)
    db.commit()
    close_user_connections(actor.user_id)
    response.delete_cookie(settings.session_cookie, path="/")
    return {"ok": True}


@router.get("/me")
def me(request: Request, db: Session = Depends(get_db)):
    user, session = resolve_session(db, request.cookies.get(settings.session_cookie))
    actor = Actor(
        user_id=user.id,
        role=user.role,
        session_id=session.id,
        status=user.status,
        username=user.username,
        display_name=user.display_name,
        department=user.department,
        grade=user.grade,
    )
    return {
        "user": public_user(user),
        "csrf_token": session.csrf_token,
        "demo_mode": settings.demo_mode,
        "model_provider": settings.model_provider,
        "app_name": settings.app_name,
        "school": settings.target_school,
        "actor": {"user_id": actor.user_id, "role": actor.role},
    }


@router.patch("/password")
def change_password(
    payload: PasswordInput,
    response: Response,
    db: Session = Depends(get_db),
    actor: Actor = Depends(require_actor),
):
    from app.community.ws import close_user_connections

    user = db.get(User, actor.user_id)
    if user is None:
        raise unauthorized()
    if not verify_password(payload.old_password, user.password_hash):
        raise AppError("OLD_PASSWORD_INVALID", "原密码不正确", 422)
    if payload.old_password == payload.new_password:
        raise AppError("PASSWORD_UNCHANGED", "新密码不能与原密码相同", 422)
    user.password_hash = hash_password(payload.new_password)
    revoke_sessions(db, user.id)
    audit(db, user.id, "auth.password_changed", "user", user.id)
    db.commit()
    close_user_connections(user.id)
    response.delete_cookie(settings.session_cookie, path="/")
    return {"ok": True, "relogin_required": True}
