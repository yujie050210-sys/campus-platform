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


def token_hash(token: str, workspace_id: str = "", channel: str = "web") -> str:
    return hashlib.sha256(("v1|" + workspace_id + "|" + channel + "|" + token).encode("utf-8")).hexdigest()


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
    school_id: int | None = None

    workspace_id: str | None = None
    generation: int = 1


def effective_school_id(actor: Actor) -> int:
    if actor.school_id != settings.school_id:
        raise forbidden("工作区学校绑定无效")
    return settings.school_id


def public_user(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "display_name": user.display_name,
        "department": user.department,
        "grade": user.grade,
    }


def create_session(
    db: Session,
    user: User,
    request: Request | None = None,
    *,
    commit: bool = True,
) -> tuple[str, UserSession]:
    """创建可撤销会话。

    ``commit=True`` 保持既有登录行为（会话单独立即提交）；注册路径传
    ``commit=False``，只 flush 取主键，由调用方把 User + Session + audit
    放在同一外层事务里一次 commit（B06-02 §2.6）。
    """
    raw = secrets.token_urlsafe(32)
    session = UserSession(
        user_id=user.id,
        token_hash=token_hash(raw, user.workspace_id),
        csrf_token=secrets.token_urlsafe(24),
        expires_at=clock.now().replace(tzinfo=None) + timedelta(hours=settings.session_ttl_hours),
        user_agent=(request.headers.get("user-agent", "")[:250] if request else ""),
        ip_hint=(request.client.host if request and request.client else ""),
    )
    db.add(session)
    if commit:
        db.commit()
    else:
        db.flush()
    return raw, session


def resolve_session(db: Session, raw_token: str | None) -> tuple[User, UserSession]:
    """兼容返回 (User, UserSession)，但判定与 ``validate_session_now`` 完全一致。

    两者共用同一新鲜查询（``populate_existing``）：即使本 Session 早已缓存会话/用户
    对象、而另一 Session 已提交撤销/禁用/到期，这里也必须拒绝旧对象。
    """
    if not raw_token:
        raise unauthorized()
    workspace_id = db.scalar(select(User.workspace_id))
    if not workspace_id:
        raise unauthorized()
    return _resolve_fresh(db, token_hash(raw_token, workspace_id))


def _resolve_fresh(db: Session, hashed: str) -> tuple[User, UserSession]:
    now = clock.now().replace(tzinfo=None)
    session = db.scalar(
        select(UserSession)
        .where(UserSession.token_hash == hashed)
        .execution_options(populate_existing=True)
    )
    if session is None or session.revoked_at is not None or session.expires_at <= now:
        raise unauthorized()
    user = db.get(User, session.user_id, populate_existing=True)
    if user is None or user.status != "active":
        raise unauthorized()
    return user, session


def validate_session_now(db: Session, token_hash: str) -> Actor:  # noqa: A002 - 冻结接口签名
    """按库中当前状态判定会话，返回 Actor；不存在/到期/撤销/用户禁用同为 401。

    判定读真实行再映射为不可变快照 Actor，不返回 ORM 对象：长生命周期调用方（WS 连接）
    即便会话或用户对象已被加载过，也拿不到旧状态与旧角色。

    ``populate_existing`` 让命中 identity map 时也覆盖为库里当前值；每次调用只发短查询，
    调用方在 await 网络前必须先结束事务/释放 Session。
    """
    user, session = _resolve_fresh(db, token_hash)
    return Actor(
        user_id=user.id,
        role=user.role,
        session_id=session.id,
        status=user.status,
        username=user.username,
        display_name=user.display_name,
        department=user.department,
        grade=user.grade,
        school_id=user.school_id,
        workspace_id=user.workspace_id,
        generation=user.workspace_generation,
    )


def actor_from(user: User, session: UserSession) -> Actor:
    return Actor(
        user_id=user.id,
        role=user.role,
        session_id=session.id,
        status=user.status,
        username=user.username,
        display_name=user.display_name,
        department=user.department,
        grade=user.grade,
        school_id=user.school_id,
        workspace_id=user.workspace_id,
        generation=user.workspace_generation,
    )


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


_WEB_SCHEMES = {"http": 80, "https": 443}
# 反向代理/WS 握手里等价 scheme 的映射：ws↔http、wss↔https
_SCHEME_ALIASES = {"http": "http", "https": "https", "ws": "http", "wss": "https"}
# 只接受可打印 ASCII；空白、控制符、非 ASCII、逗号/分号拼接的多值来源全部拒绝
_ORIGIN_CHARS = frozenset(chr(code) for code in range(0x21, 0x7F))
_HOST_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-[]:")
_MIN_LABEL = "abcdefghijklmnopqrstuvwxyz0123456789"


def _parse_origin(value: str | None) -> tuple[str, str, int] | None:
    """把 Origin 解析成 (scheme, host, port)；任何非严格 http/https 绝对来源返回 None。

    拒绝：空/``null``/多值/含空白、userinfo、路径/查询/片段、非 web scheme、
    非法端口、缺 host、尾随点、括号/百分号/反斜杠等变体，不做后缀或前缀宽松匹配。
    """
    if not value or value == "null" or not set(value) <= _ORIGIN_CHARS:
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in _WEB_SCHEMES or parts.username or parts.password:
        return None
    if parts.path or parts.query or parts.fragment:
        return None
    authority = parts.netloc
    if authority.count("@") or authority.count(":") > 1 or not authority:
        return None
    host = parts.hostname or ""
    if not host or not set(host) <= _HOST_CHARS:
        return None
    if host.startswith("[") or host.endswith((".", "-")) or host[0] not in _MIN_LABEL:
        return None
    if ".." in host:
        return None
    return parts.scheme, host, _WEB_SCHEMES[parts.scheme] if port is None else port


def origin_allowed(origin: str | None, host: str | None, scheme: str = "http") -> bool:
    if not origin or not host or scheme != 'http':
        return False
    return _parse_origin(origin) == _parse_origin('http://' + host) and _parse_origin(origin) is not None


def _split_host(host: str, scheme: str) -> tuple[str, int]:
    if host.startswith("["):  # IPv6 字面量：按原样比较
        return host, _WEB_SCHEMES[scheme]
    if ":" in host:
        name, _, raw_port = host.rpartition(":")
        return name, int(raw_port) if raw_port.isdigit() else -1
    return host, _WEB_SCHEMES[scheme]


def check_origin(request: Request) -> None:
    values = request.headers.getlist('origin')
    required = request.method in {'POST', 'PUT', 'PATCH', 'DELETE'}
    if not values and not required:
        return
    if len(values) != 1 or not origin_allowed(values[0], request.headers.get('host'), request.url.scheme):
        raise AppError('ORIGIN_REJECTED', '请求来源不被允许', 403)


def _verify_csrf(request: Request, session: UserSession) -> None:
    values = request.headers.getlist('x-csrf-token')
    if len(values) != 1 or not hmac.compare_digest(values[0], session.csrf_token):
        raise AppError('CSRF_INVALID', '请求校验失败，请刷新页面后重试', 403)


def require_actor(request: Request, db: Session = Depends(get_db)) -> Actor:
    from app.auth.workspace import cookie_name, verify_binding, check_preconditions
    check_origin(request)
    # Native bearer exchange stays disabled until the restricted Rust bridge ships.
    if request.headers.getlist('authorization'):
        raise unauthorized()
    binding = request.app.state.binding
    user = verify_binding(db, binding)
    db.info['trusted_binding'] = binding
    name = cookie_name(binding.workspace_id)
    cookies = [part.strip().split('=', 1)[0] for header in request.headers.getlist('cookie') for part in header.split(';')]
    if cookies.count(name) != 1:
        raise unauthorized()
    user, session = resolve_session(db, request.cookies.get(name))
    if request.method in {'POST', 'PATCH', 'PUT', 'DELETE'}:
        _verify_csrf(request, session)
    if ((request.method in {'POST', 'PATCH', 'PUT', 'DELETE'} or request.url.path == '/api/v1/sync/pull')
            and request.url.path != '/api/v1/system/demo/reset'):
        check_preconditions(request, user)
    request.state.session = session
    return actor_from(user, session)


def session_view(session: UserSession, current_session_id: int) -> dict:
    """本人活跃设备投影，不返回 token/hash/CSRF。"""
    return {
        "id": session.id,
        "user_agent": session.user_agent,
        "ip_hint": session.ip_hint,
        "created_at": session.created_at.isoformat() + "Z",
        "expires_at": session.expires_at.isoformat() + "Z",
        "is_current": session.id == current_session_id,
    }


def require_owner(actor: Actor = Depends(require_actor)) -> Actor:
    if actor.status != 'active' or not actor.workspace_id or actor.generation < 1:
        raise unauthorized()
    effective_school_id(actor)
    return actor


def require_admin(actor: Actor) -> Actor:
    return require_owner(actor)


def require_student(actor: Actor = Depends(require_actor)) -> Actor:
    return require_owner(actor)


def audit(db: Session, actor_id: int | None, action: str, target_type: str = "", target_id: int | None = None, detail: str = "{}") -> None:
    db.add(AuditLog(actor_id=actor_id, action=action, target_type=target_type, target_id=target_id, detail_json=detail))
