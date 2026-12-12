"""认证接口：POST /auth/login 等，统一 /api/v1 前缀在 main 中挂载。"""
from __future__ import annotations

import re
import threading
import secrets

from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.service import (
    Actor,
    actor_from,
    audit,
    check_origin,
    create_session,
    hash_password,
    public_user,
    require_actor,
    resolve_session,
    revoke_sessions,
    session_view,
    verify_password,
)
from app.core.clock import clock
from app.core.config import settings
from app.core.db import get_db
from app.core.errors import AppError, not_found, unauthorized
from app.core.redis_bus import MemoryBus, RedisBus
from app.db.models import User, UserSession

router = APIRouter(prefix="/auth", tags=["auth"])


# ---------------------------------------------------------------------------
# 登录节流：有界内存、单进程、固定窗口
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class LoginPolicy:
    """固定窗口阈值。键 = (客户端IP, 规范化用户名)，只存计数与窗口起点。"""

    limit: int = 5
    window_seconds: int = 300
    capacity: int = 4096


class LoginThrottle:
    """固定窗口限流门面；每实例独立 bus，Redis 异常降级独立内存桶。"""

    def __init__(self, policy: LoginPolicy | None = None) -> None:
        self.policy = policy or LoginPolicy()
        self._lock = threading.Lock()
        self._fallback = MemoryBus(capacity=self.policy.capacity)
        self._bus = self._fallback
        self.degraded = False
        if settings.redis_url:
            import redis
            try:
                self._bus = RedisBus(redis.Redis.from_url(settings.redis_url), ns=secrets.token_hex(16))
            except (redis.RedisError, OSError, TimeoutError):
                self.degraded = True

    def _now(self) -> datetime:
        return clock.now()

    def _call(self, method: str, *args, **kwargs):
        import redis
        try:
            return getattr(self._bus, method)(*args, **kwargs)
        except (redis.RedisError, OSError, TimeoutError):
            self._bus = self._fallback
            self.degraded = True
            return getattr(self._bus, method)(*args, **kwargs)

    @property
    def limit(self) -> int:
        return self.policy.limit

    @property
    def window_seconds(self) -> int:
        return self.policy.window_seconds

    @property
    def capacity(self) -> int:
        return self.policy.capacity

    @property
    def tracked_keys(self) -> int:
        return self._call("tracked_keys")

    def reset(self) -> None:
        self._call("reset")

    def _expired(self, started: datetime, now: datetime) -> bool:
        return now - started >= timedelta(seconds=self.policy.window_seconds)

    def blocked_for(self, client_ip: str, username: str) -> int:
        return self._call("window_blocked", (client_ip, username), limit=self.limit,
                          window_seconds=self.window_seconds, now=self._now().timestamp())

    def register_failure(self, client_ip: str, username: str) -> None:
        self._call("window_hit", (client_ip, username), window_seconds=self.window_seconds,
                   now=self._now().timestamp())

    def cleanup_locked(self, now: datetime) -> None:
        self._call("cleanup", now.timestamp(), window_seconds=self.window_seconds)

    def cleanup(self) -> None:
        with self._lock:
            self.cleanup_locked(self._now())


_LOGIN_THROTTLE = LoginThrottle()


# ---------------------------------------------------------------------------
# 注册节流：独立实例、按 IP；成功与失败各一固定窗口
# ---------------------------------------------------------------------------
class RegisterThrottle:
    """注册专用节流，与登录节流完全隔离（B06-02 §2.5）。

    - 成功注册：同一 IP 每小时最多 5 次；
    - 失败尝试（重名/保留名/弱密码等 4xx）：同一 IP 每 10 分钟最多 20 次。
    复用 ``LoginThrottle`` 的固定窗口/有界内存结构，只把“用户名”槽位固定为空串，
    因为注册没有“已存在用户名”的概念。两个桶都计入、取较大剩余时间作为 Retry-After。
    """

    def __init__(self) -> None:
        self.successes = LoginThrottle(LoginPolicy(limit=5, window_seconds=3600))
        self.failures = LoginThrottle(LoginPolicy(limit=20, window_seconds=600))

    def blocked_for(self, client_ip: str) -> int:
        return max(self.successes.blocked_for(client_ip, ""), self.failures.blocked_for(client_ip, ""))

    def record_success(self, client_ip: str) -> None:
        # LoginThrottle.register_failure 实际是“向固定窗口计数一次”，命名沿用于登录失败。
        self.successes.register_failure(client_ip, "")

    def record_failure(self, client_ip: str) -> None:
        self.failures.register_failure(client_ip, "")

    def reset(self) -> None:
        """测试用：等价于进程重启；生产代码不调用。"""
        self.successes.reset()
        self.failures.reset()


_REGISTER_THROTTLE = RegisterThrottle()

USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
RESERVED_USERNAMES = frozenset({"admin", "administrator", "root", "system", "support", "official", "管理员"})
WEAK_PASSWORDS = frozenset(
    {"password", "12345678", "123456789", "qwerty123", "abc123456", "admin123456", "student123456"}
)


def _throttled(message: str, retry_after: int) -> AppError:
    error = AppError("RATE_LIMITED", message, 429, {"retry_after": retry_after})
    error.headers = {"Retry-After": str(retry_after)}  # type: ignore[attr-defined]
    return error


def normalize_username(username: str) -> str:
    return (username or "").strip().casefold()


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _throttle_guard(request: Request, payload: LoginInput) -> tuple[str, str]:
    key = (_client_ip(request), normalize_username(payload.username))
    retry_after = _LOGIN_THROTTLE.blocked_for(*key)
    if retry_after:
        raise _throttled("登录尝试过于频繁，请稍后再试", retry_after)
    return key


class LoginInput(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class RegisterInput(BaseModel):
    # 长度/字符集在路由内校验：冻结验收要求超长/过短返回 400（密码 400 WEAK_PASSWORD），
    # 若交给 pydantic 会在进入路由前变成 422。display_name 的 64 字上限仍由 pydantic 守。
    username: str = ""
    password: str = ""
    display_name: str = Field(default="", max_length=64)


def _invalid_username(message: str) -> AppError:
    return AppError("INVALID_USERNAME", message, 400)


def _weak_password(message: str) -> AppError:
    return AppError("WEAK_PASSWORD", message, 400)


def _username_taken() -> AppError:
    return AppError("USERNAME_TAKEN", "该用户名已被使用", 409)


def _validate_registration(username: str, password: str) -> str:
    """按冻结 §2.2 / §2.3 校验用户名与密码，返回规范化用户名；不写库。"""
    if not 3 <= len(username) <= 32:
        raise _invalid_username("用户名需为 3–32 位")
    normalized = normalize_username(username)
    if normalized in RESERVED_USERNAMES:
        raise AppError("USERNAME_RESERVED", "该用户名不可用，请更换", 400)
    if not USERNAME_RE.fullmatch(username):
        raise _invalid_username("用户名只能包含字母、数字、下划线或连字符")
    if not 8 <= len(password) <= 128:
        raise _weak_password("密码长度需为 8–128 位")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        raise _weak_password("密码需同时包含字母和数字")
    if normalize_username(password) == normalized:
        raise _weak_password("密码不能与用户名相同")
    if password.casefold() in WEAK_PASSWORDS:
        raise _weak_password("该密码过于常见，请更换")
    return normalized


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


@router.get("/config")
def public_config():
    """未登录首屏所需的最小公开配置（B06-02 §2.7）。

    只返回演示模式与模型来源两个非敏感白名单字段：不含任何用户数据、会话、
    CSRF 或密钥，也不因登录状态变化。前端首屏据此决定是否展示演示账号快填。
    """
    return {"demo_mode": settings.demo_mode, "model_provider": settings.model_provider}


@router.post("/login")
def login(payload: LoginInput, request: Request, response: Response, db: Session = Depends(get_db)):
    check_origin(request)
    key = _throttle_guard(request, payload)
    # 注册一律按规范化（strip + casefold）用户名入库；登录也按规范化值匹配，
    # 因此大小写与首尾空格的输入都能命中同一账号。查询仍只有一次，错误账号/
    # 错误密码/禁用账号继续统一 401，不泄露账号是否存在。
    username = normalize_username(payload.username)
    user = db.scalar(select(User).where(func.lower(User.username) == username))
    # 先节流后查账号；错误账号/错误密码/禁用同 401 文案，不暴露账号是否存在
    if user is None or not verify_password(payload.password, user.password_hash) or user.status != "active":
        _LOGIN_THROTTLE.register_failure(*key)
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
        **({"session_token": token} if request.headers.get("x-client-mode", "").casefold() == "desktop" else {}),
    }


@router.post("/register", status_code=201)
def register(payload: RegisterInput, request: Request, response: Response, db: Session = Depends(get_db)):
    """用户名+密码注册，成功即登录。

    用户名入库前统一规范化（strip + casefold），因此 DB 的原样 unique 即为规范化
    unique；展示名保留用户输入的大小写。返回 **201**：语义上创建了 User 资源；
    返回体与 ``/auth/login`` 完全同形，前端对 2xx 一视同仁。整个注册
    （User + Session + audit）同一外层事务一次 commit。
    """
    check_origin(request)
    client_ip = _client_ip(request)
    retry_after = _REGISTER_THROTTLE.blocked_for(client_ip)
    if retry_after:
        raise _throttled("注册尝试过于频繁，请稍后再试", retry_after)
    try:
        normalized = _validate_registration(payload.username, payload.password)
    except AppError:
        _REGISTER_THROTTLE.record_failure(client_ip)
        raise
    # 查重与校验同用规范化值；入库也存规范化值（小写），让 DB 原样 unique 在并发下
    # 天然等价于规范化 unique：RaceAlice 与 racealice 撞同一条约束，败者由下方
    # IntegrityError 兜底为 409，绝不 500。展示名保留用户原始输入的大小写。
    existing = db.scalar(select(User).where(func.lower(User.username) == normalized))
    if existing is not None:
        _REGISTER_THROTTLE.record_failure(client_ip)
        raise _username_taken()
    display_name = (payload.display_name or "").strip() or payload.username
    try:
        user = User(
            username=normalized,
            password_hash=hash_password(payload.password),
            role="student",  # 固定学生：请求中的 role 等额外字段被忽略，注册不得创建 admin。
            display_name=display_name,
            department="",
            grade="",
            status="active",
        )
        db.add(user)
        db.flush()
        token, session = create_session(db, user, request, commit=False)
        audit(db, user.id, "auth.register", "user", user.id)
        db.commit()
    except IntegrityError:
        db.rollback()
        _REGISTER_THROTTLE.record_failure(client_ip)
        raise _username_taken()
    except Exception:
        db.rollback()
        raise
    _REGISTER_THROTTLE.record_success(client_ip)
    _set_cookie(response, token)
    return {
        "user": public_user(user),
        "csrf_token": session.csrf_token,
        "expires_at": session.expires_at.isoformat() + "Z",
        "demo_mode": settings.demo_mode,
        "model_provider": settings.model_provider,
        **({"session_token": token} if request.headers.get("x-client-mode", "").casefold() == "desktop" else {}),
    }


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db), actor: Actor = Depends(require_actor)):
    from app.community.ws import close_user_connections

    session = db.get(UserSession, actor.session_id)
    if session:
        session.revoked_at = clock.now().replace(tzinfo=None)
    audit(db, actor.user_id, "auth.logout", "session", actor.session_id)
    db.commit()
    close_user_connections(actor.user_id, session_id=actor.session_id)
    response.delete_cookie(settings.session_cookie, path="/")
    return {"ok": True}


@router.get("/me")
def me(request: Request, db: Session = Depends(get_db), actor: Actor = Depends(require_actor)):
    user = db.get(User, actor.user_id, populate_existing=True)
    session = db.get(UserSession, actor.session_id, populate_existing=True)
    if user is None or session is None:
        raise unauthorized()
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


@router.get("/sessions")
def list_sessions(db: Session = Depends(get_db), actor: Actor = Depends(require_actor)):
    now = clock.now().replace(tzinfo=None)
    sessions = db.scalars(select(UserSession).where(
        UserSession.user_id == actor.user_id,
        UserSession.revoked_at.is_(None),
        UserSession.expires_at > now,
    ).order_by(UserSession.created_at.desc(), UserSession.id.desc())).all()
    return {"items": [session_view(session, actor.session_id) for session in sessions]}


@router.delete("/sessions/{session_id}")
def delete_session(session_id: int, db: Session = Depends(get_db), actor: Actor = Depends(require_actor)):
    from app.community.ws import close_user_connections

    session = db.get(UserSession, session_id)
    if session is None or session.user_id != actor.user_id:
        raise not_found()
    session.revoked_at = clock.now().replace(tzinfo=None)
    db.commit()
    close_user_connections(actor.user_id, session_id=session_id)
    return {"ok": True}
