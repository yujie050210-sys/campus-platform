"""账号与可撤销会话。"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import clock
from app.core.config import settings
from app.core.db import get_db
from app.core.errors import AppError, forbidden, unauthorized
from app.db.models import AuditLog, User, UserSession

PBKDF2_ROUNDS = 200_000


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, rounds, salt, digest = stored.split("$", 3)
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256":
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), int(rounds))
    return hmac.compare_digest(candidate.hex(), digest)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass
class Actor:
    user_id: int
    role: str
    session_id: int
    status: str
    username: str
    display_name: str
    department: str
    grade: str

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def public_user(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "display_name": user.display_name,
        "department": user.department,
        "grade": user.grade,
    }


def create_session(db: Session, user: User, request: Request | None = None) -> tuple[str, UserSession]:
    raw = secrets.token_urlsafe(32)
    session = UserSession(
        user_id=user.id,
        token_hash=token_hash(raw),
        csrf_token=secrets.token_urlsafe(24),
        expires_at=clock.now().replace(tzinfo=None) + timedelta(hours=settings.session_ttl_hours),
        user_agent=(request.headers.get("user-agent", "")[:250] if request else ""),
        ip_hint=(request.client.host if request and request.client else ""),
    )
    db.add(session)
    db.commit()
    return raw, session


def resolve_session(db: Session, raw_token: str | None) -> tuple[User, UserSession]:
    if not raw_token:
        raise unauthorized()
    session = db.scalar(select(UserSession).where(UserSession.token_hash == token_hash(raw_token)))
    if session is None or session.revoked_at is not None:
        raise unauthorized()
    if session.expires_at <= clock.now().replace(tzinfo=None):
        raise unauthorized()
    user = db.get(User, session.user_id)
    if user is None or user.status != "active":
        raise unauthorized()
    return user, session


def revoke_sessions(db: Session, user_id: int, except_session_id: int | None = None) -> int:
    stmt = select(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
    sessions = list(db.scalars(stmt))
    count = 0
    for session in sessions:
        if except_session_id and session.id == except_session_id:
            continue
        session.revoked_at = clock.now().replace(tzinfo=None)
        count += 1
    db.commit()
    return count


def origin_allowed(origin: str | None, host: str | None) -> bool:
    """同源与白名单来源放行；跨站写入在 CSRF 令牌与 SameSite 之外再设一道关口。"""
    if not origin:
        # 非浏览器客户端不带 Origin，写入仍由 CSRF 令牌与服务端会话双重约束。
        return True
    if origin in settings.origins:
        return True
    # 同源部署（前端构建产物由本服务托管）时 Origin 与 Host 相同，属于可信来源；
    # 跨站请求的 Origin 一定与 Host 不同，因此不削弱防护。
    return bool(host) and urlsplit(origin).netloc == host


def check_origin(request: Request) -> None:
    if not origin_allowed(request.headers.get("origin"), request.headers.get("host")):
        raise AppError("ORIGIN_REJECTED", "请求来源不被允许", 403)


def require_actor(request: Request, db: Session = Depends(get_db)) -> Actor:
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
    if request.method in {"POST", "PATCH", "PUT", "DELETE"}:
        header = request.headers.get("x-csrf-token", "")
        if not header or not hmac.compare_digest(header, session.csrf_token):
            raise AppError("CSRF_INVALID", "请求校验失败，请刷新页面后重试", 403)
    return actor


def require_admin(actor: Actor) -> Actor:
    if not actor.is_admin:
        raise forbidden("该操作仅限管理员")
    return actor


def require_student(actor: Actor = Depends(require_actor)) -> Actor:
    """管理员首版不继承学生权限，避免用管理账号产出学习数据。"""
    if actor.is_admin:
        raise forbidden("管理账号不继承学生权限，请使用学生账号")
    return actor


def audit(db: Session, actor_id: int | None, action: str, target_type: str = "", target_id: int | None = None, detail: str = "{}") -> None:
    db.add(AuditLog(actor_id=actor_id, action=action, target_type=target_type, target_id=target_id, detail_json=detail))
