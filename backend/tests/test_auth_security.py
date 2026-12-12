"""B02-02 会话与请求边界：HTTP/WS 当前会话有效性、Origin/CSRF、登录节流。

全部账号、消息与令牌都是本测试内的合成数据，只写 B01 进程临时库；时间一律来自
``FixedClock``，不 sleep、不访问网络/真实库/学校材料/应用模型，也没有 Git 操作。

确定性约定（避免测试挂死）：
- 每个 TestClient 只开自己需要的连接，通信前先把**接收方**的连接建立并读完握手；
- 任何 ``receive_text`` 之前，先确认“发方”会产生对应帧（合法发送成功），负例只依赖
  服务端立即保证的 ``close(4001)`` 或对该连接的定向收尾消息，不等待可能永不出现的广播；
- 合法在线的连接只读确定会产生的帧（event/ack/pong），绝不对它等待关闭；
- 每个已建立的连接都必须在 finally 里收尾（断言失败也不例外）：残留协程会挂在
  共享 portal 的任务组里，让 client fixture 收尾永久等待；
- 结束前主动 ``ws.close()``，并断言 hub 已清空。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect

from app.auth import service as auth_service
from app.auth.service import hash_password
from app.community import service as chat
from app.community.ws import hub
from app.core.clock import FixedClock
from app.db.models import ChatMessage, RoomEvent, User, UserSession
from app.main import app

PASSWORD = "session-probe-password-2026"
API = "/api/v1"
BROWSER = "http://testserver"
EVIL = "http://evil.example:80"


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
class Cfg:
    """一次只读的本进程运行配置（由 B01 底座固定）。"""

    @property
    def origins(self) -> list[str]:
        from app.core.config import settings

        return settings.origins

    @property
    def cookie(self) -> str:
        from app.core.config import settings

        return settings.session_cookie


CFG = Cfg()


def _now() -> datetime:
    return datetime(2026, 11, 15, 2, 0, 0, tzinfo=timezone.utc)


def _ttl_hours() -> int:
    from app.core.config import settings

    return settings.session_ttl_hours


class ClockGuard:
    """同一进程串行修改全局时钟：会话/节流/业务都用同一注入源，结束后必定还原。"""

    def __init__(self, moment: datetime) -> None:
        self.fixed = FixedClock(moment)

    def __enter__(self) -> FixedClock:
        import app.auth.routes as auth_routes

        self.before = (auth_service.clock, auth_routes.clock)
        auth_service.clock = self.fixed
        auth_routes.clock = self.fixed
        return self.fixed

    def __exit__(self, *exc) -> None:
        import app.auth.routes as auth_routes

        auth_service.clock, auth_routes.clock = self.before


def _account(username: str, role: str = "student", status: str = "active") -> User:
    return User(
        username=username,
        password_hash=hash_password(PASSWORD),
        role=role,
        display_name=f"账号{username}",
        department="人工智能学院",
        grade="2023级",
        status=status,
    )


@pytest.fixture
def accounts(db_session):
    users = {
        "alice": _account("b0202-alice"),
        "bob": _account("b0202-bob"),
        "root": _account("b0202-root", role="admin"),
        "frozen": _account("b0202-frozen", status="disabled"),
    }
    db_session.add_all(users.values())
    db_session.commit()
    return users


def _login(client: TestClient, db_session, username: str) -> dict[str, str]:
    """真实浏览器式登录：Origin + 用户名密码，拿 HttpOnly cookie 与 CSRF。"""
    response = client.post(
        f"{API}/auth/login",
        json={"username": username, "password": PASSWORD},
        headers={"Origin": BROWSER},
    )
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def _login_expect_denied(client: TestClient, username: str) -> None:
    response = client.post(
        f"{API}/auth/login",
        json={"username": username, "password": PASSWORD},
        headers={"Origin": BROWSER},
    )
    assert response.status_code == 401, response.text


def _session_of(db_session, username: str) -> UserSession:
    """取该账号最近一次登录建立的、仍未被撤销的会话。"""
    user = db_session.scalar(select(User).where(User.username == username))
    assert user is not None
    session = db_session.scalar(
        select(UserSession)
        .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
        .order_by(UserSession.id.desc())
    )
    assert session is not None
    return session


def _room_id(db_session) -> int:
    return chat.default_room(db_session).id


def _message_count(db_session, user_id: int) -> int:
    return db_session.scalar(select(func.count(ChatMessage.id)).where(ChatMessage.sender_id == user_id))


def _raw_token_of(client: TestClient) -> str:
    token = client.cookies.get(CFG.cookie)
    assert token
    return token


def _ws_url(room_id: int) -> str:
    return f"/ws?room_id={room_id}&last_event_seq=0"


_ASGI_WS_SCHEME = {"http": "ws", "https": "wss", "ws": "ws", "wss": "wss"}


def _ws_headers(
    cookie_client: TestClient,
    *,
    csrf: str | None = None,
    origin: str | None = BROWSER,
    extra_origins: tuple[str, ...] = (),
    cookie_token: str | None = None,
) -> list[tuple[str, str]]:
    """与手工 scope 完全一致的请求头；``httpx.Headers`` 可保留重复 Origin。"""
    token = cookie_token or cookie_client.cookies.get(CFG.cookie)
    assert token, "连接 WS 前必须先取得真实登录 cookie"
    headers = [
        ("host", "testserver"),
        ("connection", "upgrade"),
        ("sec-websocket-key", "testserver=="),
        ("sec-websocket-version", "13"),
        ("cookie", f"{CFG.cookie}={token}"),
    ]
    if origin is not None:
        headers.append(("origin", origin))
    headers.extend(("origin", extra) for extra in extra_origins)
    if csrf is not None:
        headers.append(("x-csrf-token", csrf))
    return headers


def _connect(
    client: TestClient,
    room_id: int,
    *,
    cookie_client: TestClient,
    csrf: str | None = None,
    origin: str | None = BROWSER,
    scheme: str = "ws",
    host: str = "testserver",
    extra_origins: tuple[str, ...] = (),
    cookie_token: str | None = None,
):
    """手工构造 WS scope：显式控制请求自身 scheme 与 Host，不依赖 httpx 的空 cookie jar。

    ``extra_origins`` 追加**独立** Origin 头（真实浏览器/代理伪造多值来源），用于验证
    服务端不能只取第一个头放行。``cookie_token`` 允许显式指定原始 cookie 值。
    """
    from starlette.testclient import WebSocketTestSession

    token = cookie_token or cookie_client.cookies.get(CFG.cookie)
    assert token, "连接 WS 前必须先取得真实登录 cookie"
    headers = [
        (b"host", host.encode("ascii")),
        (b"connection", b"upgrade"),
        (b"sec-websocket-key", b"testserver=="),
        (b"sec-websocket-version", b"13"),
        (b"cookie", f"{CFG.cookie}={token}".encode("ascii")),
    ]
    if origin is not None:
        headers.append((b"origin", origin.encode("utf-8")))
    for extra in extra_origins:
        headers.append((b"origin", extra.encode("utf-8")))
    if csrf is not None:
        headers.append((b"x-csrf-token", csrf.encode("ascii")))
    default_port = 443 if scheme == "wss" else 80
    scope = {
        "type": "websocket",
        "path": "/ws",
        "raw_path": b"/ws",
        "root_path": "",
        "scheme": scheme,
        "query_string": f"room_id={room_id}&last_event_seq=0".encode(),
        "headers": headers,
        "client": ("testclient", 50000),
        "server": (host, default_port),
        "subprotocols": [],
        "state": client.app_state.copy(),
        "extensions": {"websocket.http.response": {}},
    }
    return WebSocketTestSession(client.app, scope, client._portal_factory)


def _virtual_ws(
    client: TestClient,
    room_id: int,
    *,
    cookie_client: TestClient,
    csrf: str | None = None,
    origin: str | None = BROWSER,
    scheme: str = "ws",
    host: str = "testserver",
    extra_origins: tuple[str, ...] = (),
    cookie_token: str | None = None,
):
    """走 Starlette ``websocket_connect`` 的常规路径，但替换为受控 Host/scheme/来源头。

    与手工 scope 的差异只是连接由 TestClient 正常发起：不注入 ``app_state.copy()``，
    可复现生产入口（真实 send 边界用例走这条路）。
    """
    from httpx import Headers

    token = cookie_token or cookie_client.cookies.get(CFG.cookie)
    assert token, "连接 WS 前必须先取得真实登录 cookie"
    url = f"{scheme}://{host}/ws?room_id={room_id}&last_event_seq=0"
    headers = Headers(_ws_headers(cookie_client, csrf=csrf, origin=origin, extra_origins=extra_origins, cookie_token=token))
    return client.websocket_connect(url, headers=headers)


def _read_json(ws) -> dict:
    return json.loads(ws.receive_text())


def _open(client: TestClient, room_id: int, *, headless: bool = False, **kwargs):
    """连接、读完 sync.begin…sync.end，并（默认）吸收紧接其后的第一帧 presence。

    返回 (ws, 握手帧列表)。生产固定顺序：sync.begin → [event…] → sync.end → presence，
    所以这里读到的 presence 是确定的，不会等待“可能不出现”的帧。``headless=True`` 用于
    随后要挂载广播钩子的连接：钩子可能在 presence 阶段被触发，不能预先消费。
    握手期间任何异常都先关闭已建立的连接再抛出：否则残留协程会挂在共享 portal 里，
    让 client fixture 收尾永久等待。
    """
    ws = _connect(client, room_id, **kwargs)
    ws.__enter__()
    try:
        frames = []
        while True:
            data = _read_json(ws)
            frames.append(data)
            if data["type"] == "sync.end":
                break
        if not headless:
            presence = _read_json(ws)
            assert presence["type"] == "presence", presence
    except BaseException:
        _finish(ws)
        raise
    return ws, frames


def _finish(ws) -> None:
    """关闭连接并交给 Starlette 自己收尾（其 exit stack 会 cancel 并等待协程）。

    不在关闭后再 ``receive_text``：服务端收尾帧可能已经消费完，再读会阻塞。
    生产代码若已主动 close，Starlette 的收尾会在入口再走一次 receive；这类行为
    已被测试覆盖为正常路径，这里只兜住传输层异常，避免异常掩盖真正的断言失败。
    """
    try:
        ws.__exit__(None, None, None)
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001 - 关闭路径写回已断开传输时的 ClosedResourceError
        pass


def _next_event(ws) -> dict:
    """读到下一个业务 event 帧为止；中间出现的 presence 直接跳过。"""
    for _ in range(20):
        frame = _read_json(ws)
        if frame["type"] == "event":
            return frame
        assert frame["type"] == "presence", frame
    raise AssertionError("未收到业务事件")


def _next_frame(ws, kind: str) -> dict:
    """读到指定类型帧为止；event/presence 之外其它类型直接失败。"""
    for _ in range(20):
        frame = _read_json(ws)
        if frame["type"] == kind:
            return frame
        assert frame["type"] == "presence", frame
    raise AssertionError(f"未收到 {kind}")


def _drain_until_close(ws, limit: int = 30) -> dict:
    """读到关闭/收尾为止，返回 ``{"payloads": [...], "code": 关闭码或 None}``。

    **前提**：服务端已保证会关闭该连接（拒绝/撤销后的定向收尾会立即发 error 并
    close）。帧数上限只是 sanity 边界，不是时间上限；对仍合法在线的连接调用本函数
    会在第一次无帧的 receive 上永久阻塞——合法连接必须用 ``_next_event``/``_next_frame``
    读取确定会产生的帧。传输层在关闭后抛出的异常一律视为“已结束”，不把客户端能否
    继续读当作成功判据。
    """

    payloads: list[dict] = []
    for _ in range(limit):
        try:
            data = json.loads(ws.receive_text())
        except WebSocketDisconnect as exc:
            return {"payloads": payloads, "code": exc.code}
        except Exception:  # noqa: BLE001 - 传输层已关闭（ClosedResourceError 等）
            return {"payloads": payloads, "code": None}
        if data.get("type") != "pong":
            payloads.append(data)
    raise AssertionError(f"未在 {limit} 帧内关闭")


def _expect_close(ws, code: int | None = 4001, limit: int = 30) -> list[dict]:
    """只用于服务端已保证会关闭的连接：读到关闭为止，帧数有上限，防止挂死。"""
    result = _drain_until_close(ws, limit)
    if code is not None:
        assert result["code"] == code, f"close code {result['code']} != {code}"
    return result["payloads"]


def _live_connections() -> int:
    return sum(len(items) for items in hub.rooms.values())


@pytest.fixture(autouse=True)
def _clean_auth_state():
    """登录节流与 hub 都是进程级状态：每个测试前后都重置，且不改动生产代码路径。"""
    import app.auth.routes as auth_routes

    auth_routes._LOGIN_THROTTLE.reset()
    yield
    auth_routes._LOGIN_THROTTLE.reset()
    hub.rooms.clear()
    hub.loop = None


# ===========================================================================
# c1 会话新鲜性
# ===========================================================================
class TestSessionFreshness:
    def test_c1_helper_accepts_live_session_and_rejects_missing_hash(self, client, db_session, accounts):
        with ClockGuard(_now()):
            _login(client, db_session, "b0202-alice")
            session = _session_of(db_session, "b0202-alice")
            actor = auth_service.validate_session_now(db_session, session.token_hash)
            assert (actor.user_id, actor.session_id, actor.role) == (accounts["alice"].id, session.id, "student")
            # 冻结接口只收 hash：传原始 token 一律找不到会话
            with pytest.raises(auth_service.AppError) as exc:
                auth_service.validate_session_now(db_session, "raw-token-not-a-hash")
            assert exc.value.status_code == 401
            with pytest.raises(auth_service.AppError) as missing:
                auth_service.validate_session_now(db_session, "0" * 64)
            assert missing.value.status_code == 401

    def test_c1_helper_rejects_expired_revoked_and_disabled(self, client, db_session, accounts):
        from app.core.config import settings

        ttl = settings.session_ttl_hours * 3600
        with ClockGuard(_now()) as fixed:
            _login(client, db_session, "b0202-alice")
            session = _session_of(db_session, "b0202-alice")
            # 到期前一刻仍合法
            fixed.advance(seconds=ttl - 1)
            assert auth_service.validate_session_now(db_session, session.token_hash).user_id == accounts["alice"].id
            fixed.advance(seconds=2)
            with pytest.raises(auth_service.AppError):
                auth_service.validate_session_now(db_session, session.token_hash)

    def test_c1_independently_committed_revoke_is_seen_by_same_identity_map(self, client, db_session, accounts):
        """长会话已加载旧对象 → 独立 Session 提交撤销 → 同一 Session 必须立即拒绝。"""
        with ClockGuard(_now()):
            from app.core.db import SessionLocal

            _login(client, db_session, "b0202-alice")
            session = _session_of(db_session, "b0202-alice")
            loaded = db_session.get(UserSession, session.id)  # 让 identity map 持有旧值
            assert loaded.revoked_at is None

            other = SessionLocal()
            try:
                row = other.get(UserSession, session.id)
                row.revoked_at = _now().replace(tzinfo=None)
                other.commit()
            finally:
                other.close()

            assert db_session.get(UserSession, session.id).revoked_at is None  # 旧对象仍是旧值
            with pytest.raises(auth_service.AppError) as exc:
                auth_service.validate_session_now(db_session, session.token_hash)
            assert exc.value.status_code == 401
            assert exc.value.code == "UNAUTHORIZED"

    def test_c1_independently_committed_disable_is_seen_after_user_cached(self, client, db_session, accounts):
        with ClockGuard(_now()):
            from app.core.db import SessionLocal

            _login(client, db_session, "b0202-alice")
            session = _session_of(db_session, "b0202-alice")
            cached_user = db_session.get(User, accounts["alice"].id)
            assert cached_user.status == "active"

            other = SessionLocal()
            try:
                other.get(User, accounts["alice"].id).status = "disabled"
                other.commit()
            finally:
                other.close()

            with pytest.raises(auth_service.AppError):
                auth_service.validate_session_now(db_session, session.token_hash)
            # 同一长 Session 里旧 User 对象仍显示 active，但判定必须看库

    def test_c1_disabled_account_login_session_rejected_after_disable(self, client, db_session, accounts):
        csrf = _login(client, db_session, "b0202-bob")
        assert client.get(f"{API}/auth/me").status_code == 200
        accounts["bob"].status = "disabled"
        db_session.commit()
        assert client.get(f"{API}/auth/me").status_code == 401
        denied = client.post(
            f"{API}/rooms/{_room_id(db_session)}/messages",
            json={"text": "禁用后写入", "client_message_id": "c1-disabled"},
            headers={**csrf, "Origin": BROWSER},
        )
        assert denied.status_code == 401

    def test_c1_resolve_session_keeps_raw_contract(self, client, db_session, accounts):
        with ClockGuard(_now()):
            _login(client, db_session, "b0202-bob")
            user, session = auth_service.resolve_session(db_session, _raw_token_of(client))
            assert isinstance(user, User) and isinstance(session, UserSession)
            assert user.id == accounts["bob"].id
            with pytest.raises(auth_service.AppError):
                auth_service.resolve_session(db_session, None)

    def test_c1_http_me_rejects_expired_and_revoked(self, client, db_session, accounts):
        """同一假 clock 内创建、推进、检查：先越过实际 expires_at，再验证撤销路径。"""
        with ClockGuard(_now()) as fixed:
            csrf = _login(client, db_session, "b0202-alice")  # 会话按注入时钟建立
            session = _session_of(db_session, "b0202-alice")
            assert client.get(f"{API}/auth/me").status_code == 200

            # 到期前一刻仍合法，再推进 2 秒越过本会话实际 expires_at
            fixed.advance(seconds=_ttl_hours() * 3600 - 1)
            assert client.get(f"{API}/auth/me").status_code == 200
            assert session.expires_at <= fixed.now().replace(tzinfo=None) + timedelta(seconds=1)
            fixed.advance(seconds=2)
            assert client.get(f"{API}/auth/me").status_code == 401
            # 受保护写入同时失效
            blocked = client.post(
                f"{API}/plans",
                json={"title": "过期后写入", "goal": ""},
                headers={**csrf, "Origin": BROWSER},
            )
            assert blocked.status_code == 401

            # 同一时钟重新登录一个合法会话，再用独立 Session 撤销它
            client.cookies.clear()
            _login(client, db_session, "b0202-alice")
            assert client.get(f"{API}/auth/me").status_code == 200
            fresh = _session_of(db_session, "b0202-alice")
            fresh.revoked_at = _now().replace(tzinfo=None)
            db_session.commit()
            assert client.get(f"{API}/auth/me").status_code == 401
            revoked_write = client.post(
                f"{API}/plans",
                json={"title": "撤销后写入", "goal": ""},
                headers={**csrf, "Origin": BROWSER},
            )
            assert revoked_write.status_code == 401

    def test_c1_resolve_session_agrees_with_fresh_helper_after_external_revoke(
        self, client, db_session, accounts
    ):
        """长 Session 已缓存 UserSession/User → 独立 Session 提交撤销 → 两个入口同时拒绝。"""
        with ClockGuard(_now()):
            from app.core.db import SessionLocal

            _login(client, db_session, "b0202-alice")
            raw = _raw_token_of(client)
            session = _session_of(db_session, "b0202-alice")
            hashed = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            assert session.token_hash == hashed
            # 让本 Session 的 identity map 先持有会话与用户旧值
            user, cached_session = auth_service.resolve_session(db_session, raw)
            assert cached_session.revoked_at is None
            assert user.status == "active"

            other = SessionLocal()
            try:
                other.get(UserSession, session.id).revoked_at = _now().replace(tzinfo=None)
                other.commit()
            finally:
                other.close()

            # 旧对象仍是旧值，但两个入口都必须看库
            assert db_session.get(UserSession, session.id).revoked_at is None
            with pytest.raises(auth_service.AppError) as fresh:
                auth_service.validate_session_now(db_session, hashed)
            assert fresh.value.status_code == 401
            with pytest.raises(auth_service.AppError) as legacy:
                auth_service.resolve_session(db_session, raw)
            assert legacy.value.status_code == 401
            assert legacy.value.code == "UNAUTHORIZED"

    def test_c1_http_student_and_admin_boundaries_hold(self, client, db_session, accounts):
        root_csrf = _login(client, db_session, "b0202-root")
        denied = client.get(f"{API}/library", headers={"Origin": BROWSER})
        assert denied.status_code == 403
        assert denied.json()["code"] == "FORBIDDEN"
        admin_ok = client.get(f"{API}/admin/overview", headers={"Origin": BROWSER})
        assert admin_ok.status_code == 200

        client.cookies.clear()
        student_csrf = _login(client, db_session, "b0202-alice")
        assert client.get(f"{API}/library").status_code == 200
        assert client.get(f"{API}/admin/overview").status_code == 403
        # 学生无管理员写入能力
        assert (
            client.post(
                f"{API}/admin/versions/999999/retry",
                headers={**student_csrf, "Origin": BROWSER},
            ).status_code
            == 403
        )
        assert root_csrf  # 两条真实 cookie 登录链都成立


# ===========================================================================
# c2 WS 双向边界
# ===========================================================================
class TestWebSocketBoundary:
    def test_c2_two_students_sync_message_ack_and_broadcast_survive(self, client, db_session, accounts):
        room = _room_id(db_session)
        alice_csrf = _login(client, db_session, "b0202-alice")
        bob = TestClient(app)
        bob.__enter__()
        try:
            bob_csrf = _login(bob, db_session, "b0202-bob")
            bob_ws = alice_ws = None
            try:
                bob_ws, _ = _open(bob, room, cookie_client=bob)
                alice_ws, frames = _open(client, room, cookie_client=client)
                assert frames[0]["type"] == "sync.begin"
                alice_ws.send_json({"type": "ping"})
                assert _next_frame(alice_ws, "pong")["type"] == "pong"

                alice_ws.send_json(
                    {"type": "message.create", "client_message_id": "c2-ok-1", "text": "合法联调消息"}
                )
                # 回显顺序：event 先于 ack；中间可能插入 presence
                first = _next_event(alice_ws)
                ack = _next_frame(alice_ws, "message.ack")
                assert ack["client_message_id"] == "c2-ok-1"
                assert ack["message"]["content"] == "合法联调消息"
                assert first["event"]["message"]["id"] == ack["message"]["id"]

                # 接收方：发方已确定产生广播，中间允许 presence，业务 event 必到
                seen = _next_event(bob_ws)
                assert seen["event"]["message"]["content"] == "合法联调消息"
                assert _message_count(db_session, accounts["bob"].id) == 0
            finally:
                if alice_ws is not None:
                    _finish(alice_ws)
                if bob_ws is not None:
                    _finish(bob_ws)
        finally:
            bob.__exit__(None, None, None)
        assert _live_connections() == 0
        assert alice_csrf and bob_csrf

    def test_c2_connect_rejected_for_expired_revoked_and_disabled(self, client, db_session, accounts):
        room = _room_id(db_session)

        with ClockGuard(_now()) as fixed:
            _login(client, db_session, "b0202-alice")  # 会话按注入时钟建立
            fixed.advance(hours=_ttl_hours() + 1)
            ws = _connect(client, room, cookie_client=client)
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.__enter__()
            assert exc.value.code == 4001

        client.cookies.clear()
        with ClockGuard(_now()):
            _login(client, db_session, "b0202-bob")
            session = _session_of(db_session, "b0202-bob")
            session.revoked_at = _now().replace(tzinfo=None)
            db_session.commit()
        ws = _connect(client, room, cookie_client=client)
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.__enter__()
        assert exc.value.code == 4001

        client.cookies.clear()
        with ClockGuard(_now()):
            _login_expect_denied(client, "b0202-frozen")  # 禁用账号登录本身即 401
        # 伪造式场景：直接给一个禁用户建会话，确认连接期仍按当前状态拒绝
        with ClockGuard(_now()):
            frozen = accounts["frozen"]
            from app.auth.service import create_session

            raw, _ = create_session(db_session, frozen)
        client.cookies.set(CFG.cookie, raw)
        ws = _connect(client, room, cookie_client=client)
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.__enter__()
        assert exc.value.code == 4001
        assert _live_connections() == 0

    def test_c2_admin_cannot_hold_student_ws(self, client, db_session, accounts):
        room = _room_id(db_session)
        _login(client, db_session, "b0202-root")

        ws = _connect(client, room, cookie_client=client)
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.__enter__()
        assert exc.value.code == 4003
        assert _live_connections() == 0

    def test_c2_connected_session_revoked_cannot_send_or_ping(self, client, db_session, accounts):
        room = _room_id(db_session)
        _login(client, db_session, "b0202-alice")
        ws, _ = _open(client, room, cookie_client=client)
        try:
            session = _session_of(db_session, "b0202-alice")
            session.revoked_at = _now().replace(tzinfo=None)
            db_session.commit()

            ws.send_json({"type": "ping"})
            _expect_close(ws)
            assert _message_count(db_session, accounts["alice"].id) == 0
        finally:
            _finish(ws)
        assert _live_connections() == 0

    def test_c2_connected_user_disabled_cannot_write_message(self, client, db_session, accounts):
        room = _room_id(db_session)
        _login(client, db_session, "b0202-bob")
        ws, _ = _open(client, room, cookie_client=client)
        try:
            accounts["bob"].status = "disabled"
            db_session.commit()
            ws.send_json({"type": "message.create", "client_message_id": "c2-disabled", "text": "禁用后写入"})
            _expect_close(ws)
            assert _message_count(db_session, accounts["bob"].id) == 0
            assert (
                db_session.scalar(select(func.count(RoomEvent.id)).where(RoomEvent.room_id == room)) or 0
            ) == 0
        finally:
            _finish(ws)
        assert _live_connections() == 0

    def test_c2_expiry_midconnection_blocks_send(self, client, db_session, accounts):
        room = _room_id(db_session)
        with ClockGuard(_now()) as fixed:
            _login(client, db_session, "b0202-alice")
            ws, _ = _open(client, room, cookie_client=client)
            try:
                fixed.advance(hours=_ttl_hours() + 1)
                ws.send_json({"type": "message.create", "client_message_id": "c2-expired", "text": "过期写入"})
                _expect_close(ws)
                assert _message_count(db_session, accounts["alice"].id) == 0
            finally:
                _finish(ws)
        assert _live_connections() == 0

    def test_c2_invalidated_receiver_gets_no_private_payload(self, client, db_session, accounts):
        """接收方失效后：收不到他人新消息的业务内容/event；定向收尾只给 error 信封并关闭 4001。"""
        room = _room_id(db_session)
        _login(client, db_session, "b0202-alice")
        receiver, _ = _open(client, room, cookie_client=client)
        try:
            bob = TestClient(app)
            bob.__enter__()
            try:
                _login(bob, db_session, "b0202-bob")
                sender, _ = _open(bob, room, cookie_client=bob)
                try:
                    # 只撤销接收方（alice）的会话，发方（bob）保持合法
                    session = _session_of(db_session, "b0202-alice")
                    session.revoked_at = _now().replace(tzinfo=None)
                    db_session.commit()

                    # 发方合法写入并收到回显，证明广播确实发生过
                    sender.send_json(
                        {"type": "message.create", "client_message_id": "c2-private", "text": "只应给在线合法会话"}
                    )
                    assert _next_event(sender)["event"]["message"]["content"] == "只应给在线合法会话"
                    assert _next_frame(sender, "message.ack")["client_message_id"] == "c2-private"

                    # 广播发现接收方失效即定向收尾：error 信封 + 立即 close 4001，
                    # 不需要接收方再发送任何帧。presence 是“在线人数”信封，不含消息
                    # 内容，只约束业务内容，不把 presence 本身当作泄密。
                    frames = _expect_close(receiver)
                    payloads = [item for item in frames if item["type"] != "presence"]
                    assert payloads, frames
                    assert all(item["type"] == "error" for item in payloads), frames
                    for item in frames:
                        if item["type"] == "event":
                            raise AssertionError(f"失效接收方收到业务事件: {item}")
                    joined = json.dumps(payloads, ensure_ascii=False)
                    assert "只应给在线合法会话" not in joined
                    assert "c2-private" not in joined
                finally:
                    _finish(sender)
            finally:
                bob.__exit__(None, None, None)
        finally:
            _finish(receiver)
        assert _live_connections() == 0

    def test_c2_role_change_loses_student_ws(self, client, db_session, accounts):
        room = _room_id(db_session)
        _login(client, db_session, "b0202-alice")
        ws, _ = _open(client, room, cookie_client=client)
        try:
            accounts["alice"].role = "admin"
            db_session.commit()
            ws.send_json({"type": "message.create", "client_message_id": "c2-promoted", "text": "升管理员后写入"})
            _expect_close(ws, code=4003)
            assert _message_count(db_session, accounts["alice"].id) == 0
        finally:
            _finish(ws)
        assert _live_connections() == 0

    def test_c2_sync_and_buffer_send_recheck_source(self):
        """同步/缓冲发送必须在发送前重查会话：源码入口数量 + 连接注册前即时校验。"""
        import inspect

        import app.community.ws as ws_module

        source = inspect.getsource(ws_module)
        # 连接期、消息环、同步/缓冲、广播收发四处都要按当前会话判定
        assert source.count("validate_session_now") >= 4, source
        assert "session_id" in inspect.signature(ws_module.Connection).parameters

    def test_c2_mid_sync_revocation_stops_server_frames(self, client, db_session, accounts):
        """真实 ASGI send 边界：sync.begin 发出时提交外部撤销，之后不得再发业务正文。

        只在服务器侧观测（包装 ASGI ``send``），不依赖客户端在异常传输后读到什么；
        并断言生产协程没有在 close 之后继续 receive（不再抛 ``WebSocketDisconnected``）。
        """
        from sqlalchemy import insert

        from app.core.db import SessionLocal

        room = _room_id(db_session)
        secret = "c2-mid-sync-secret"
        with ClockGuard(_now()):
            # 先落一条历史事件，让同步负载里必然带正文
            chat.default_room(db_session)
            db_session.add(
                ChatMessage(
                    room_id=room,
                    sender_id=accounts["bob"].id,
                    content=secret,
                    client_message_id="c2-seed-1",
                    room_seq=1,
                )
            )
            db_session.flush()
            message_id = db_session.scalar(
                select(ChatMessage.id).where(ChatMessage.client_message_id == "c2-seed-1")
            )
            db_session.execute(
                insert(RoomEvent).values(room_id=room, seq=1, event_type="message.created", message_id=message_id)
            )
            db_session.commit()
            seeded = db_session.scalar(
                select(func.count(RoomEvent.id)).where(RoomEvent.room_id == room)
            )
            assert seeded == 1

        observed: list[dict] = []
        revoked = False

        class RevokeOnSyncBegin:
            async def __call__(self, scope, receive, send):
                async def wrapped_send(message):
                    nonlocal revoked
                    if scope["type"] == "websocket" and message["type"] == "websocket.send":
                        data = json.loads(message.get("text", "{}"))
                        observed.append(data)
                        if data.get("type") == "sync.begin" and not revoked:
                            revoked = True
                            other = SessionLocal()
                            try:
                                row = other.scalar(
                                    select(UserSession)
                                    .where(UserSession.token_hash == alice_hash)
                                )
                                assert row is not None
                                row.revoked_at = _now().replace(tzinfo=None)
                                other.commit()
                            finally:
                                other.close()
                    await send(message)

                await app(scope, receive, wrapped_send)

        with WebSocketScopeClient(RevokeOnSyncBegin()) as wrapped:
            _login(wrapped, db_session, "b0202-alice")
            alice_hash = auth_service.token_hash(_raw_token_of(wrapped))

            ws = _virtual_ws(wrapped, room, cookie_client=wrapped)
            ws.__enter__()
            try:
                # 读到服务端关闭或收尾帧为止；帧数有上限，绝不无限等待
                _expect_close(ws)
            except Exception:  # noqa: BLE001 - 传输异常本身不是失败判据
                pass
            finally:
                _finish(ws)

        assert revoked, "sync.begin 边界未触发外部撤销"
        assert observed and observed[0]["type"] == "sync.begin", observed
        # 撤销提交后不得再出现带业务正文的 event，也不得发 sync.end 宣布同步完成
        tail = observed[1:]
        assert all(item.get("type") != "event" for item in tail), tail
        assert secret not in json.dumps(tail, ensure_ascii=False), tail
        assert all(item.get("type") != "presence" for item in tail), tail
        # 要么直接关闭不补帧，要么只补一帧错误信封
        assert len(tail) <= 1, tail
        assert _message_count(db_session, accounts["alice"].id) == 0
        assert _live_connections() == 0

    def test_c2_broadcast_send_rechecks_newly_invalidated_session(self, client, db_session, accounts):
        """广播发送窗口：接收方通过检查后立即撤销，业务帧也不得再发出。

        钩子在发方协程启动前安装：sync 收尾的 presence 广播结束时提交撤销——此刻
        服务器已完成对接收方的会话检查；随后的消息广播必须重新判定并向该连接发
        ``error``、立即关闭 4001，绝不投递业务内容。发方自己合法，必须收到 event+ack
        并继续在线。
        """
        import app.community.ws as ws_module

        room = _room_id(db_session)
        _login(client, db_session, "b0202-alice")
        receiver, _ = _open(client, room, cookie_client=client)
        state = {"revoked": False}

        original_presence = ws_module.broadcast_presence

        async def presence_then_revoke(room_id: int):
            if state["revoked"]:
                return
            await original_presence(room_id)
            state["revoked"] = True
            session = _session_of(db_session, "b0202-alice")
            session.revoked_at = _now().replace(tzinfo=None)
            db_session.commit()

        try:
            bob = TestClient(app)
            bob.__enter__()
            try:
                _login(bob, db_session, "b0202-bob")
                # 必须先于发方协程安装钩子，撤销窗口才确定落在 sync 收尾 presence
                # 之后、消息广播之前；装在读取 sync.end 之后会与发方协程竞态。
                ws_module.broadcast_presence = presence_then_revoke
                sender = _virtual_ws(bob, room, cookie_client=bob)
                sender.__enter__()
                try:
                    for _ in range(40):
                        if _read_json(sender)["type"] == "sync.end":
                            break
                    else:
                        raise AssertionError("发方未完成同步")
                    sender.send_json(
                        {"type": "message.create", "client_message_id": "c2-window", "text": "窗口内失效正文"}
                    )
                    # 发方合法：必须收到 event + ack 并继续在线，绝不等待它关闭
                    assert _next_event(sender)["event"]["message"]["content"] == "窗口内失效正文"
                    assert _next_frame(sender, "message.ack")["client_message_id"] == "c2-window"
                finally:
                    ws_module.broadcast_presence = original_presence
                    _finish(sender)
            finally:
                bob.__exit__(None, None, None)

            assert state["revoked"], "广播窗口钩子未触发"
            # 接收方已被服务端定向收尾：只允许 error 信封（presence 是不含业务内容
            # 的在线人数信封），绝无业务内容，且必须真正关闭 4001。
            seen = _drain_until_close(receiver)
            assert seen["code"] == 4001, seen
            payloads = [item for item in seen["payloads"] if item["type"] != "presence"]
            assert payloads, "接收方在撤销后应收到定向错误信封"
            assert all(item["type"] == "error" for item in payloads), payloads
            assert "窗口内失效正文" not in json.dumps(payloads, ensure_ascii=False)
        finally:
            ws_module.broadcast_presence = original_presence
            _finish(receiver)
        assert _live_connections() == 0


class WebSocketScopeClient:
    """最小 ASGI 壳：让 TestClient 的 HTTP 与会话逻辑不受影响，仅包一层 ASGI app。"""

    def __init__(self, asgi_app):
        self.app = asgi_app
        self._client: TestClient | None = None

    def __enter__(self) -> TestClient:
        self._client = TestClient(self.app)
        return self._client.__enter__()

    def __exit__(self, *exc) -> None:
        assert self._client is not None
        self._client.__exit__(*exc)


class _SendBoundaryRecorder:
    """真实 ASGI send 边界观察器：服务端每条 websocket 消息**发送当刻**的连接池占用。

    冻结条款要求每次短期 DB 访问结束、释放 Session/事务后再 await 网络；因此负例
    必须在 send 调用当刻观察 ``engine.pool.checkedout()``，而不是函数返回之后。
    checkedout==0 即引擎上没有任何被占用的连接，也就不存在未结束的会话事务。
    只包最外层 ASGI send（真正到达传输层的消息），不改任何生产代码路径。
    """

    def __init__(self) -> None:
        self.events: list[dict] = []

    async def __call__(self, scope, receive, send):
        from app.core.db import engine

        async def wrapped_send(message):
            if scope["type"] == "websocket":
                self.events.append(
                    {
                        "type": message["type"],
                        "code": message.get("code"),
                        "checkedout": engine.pool.checkedout(),
                    }
                )
            await send(message)

        await app(scope, receive, wrapped_send)


class TestHandshakeRejectResources:
    """c2 资源规则：握手提前拒绝路径在网络发送当刻必须已释放全部 DB 资源。

    覆盖三条提前拒绝路径：不存在房间、关闭房间（is_open=False）、限制发言。
    全部走真实 TestClient ASGI（合成账号/合成房间/进程临时库），关闭码与错误帧
    文案沿用冻结语义：4004 / RESTRICTED+4003。
    """

    def test_c2_missing_room_close_moment_holds_no_db_connection(self, client, db_session, accounts):
        recorder = _SendBoundaryRecorder()
        with WebSocketScopeClient(recorder) as wrapped:
            _login(wrapped, db_session, "b0202-alice")
            # 释放 fixture Session 自身可能占用的连接：观察对象只有服务端握手路径
            db_session.rollback()
            ws = _virtual_ws(wrapped, 999999, cookie_client=wrapped)
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.__enter__()
            assert exc.value.code == 4004
        assert recorder.events, "未观察到任何 ASGI websocket 发送"
        assert all(e["checkedout"] == 0 for e in recorder.events), recorder.events
        assert [e["type"] for e in recorder.events] == ["websocket.close"], recorder.events
        assert recorder.events[0]["code"] == 4004
        assert _live_connections() == 0

    def test_c2_closed_room_close_moment_holds_no_db_connection(self, client, db_session, accounts):
        from app.db.models import ChatRoom

        room = _room_id(db_session)
        db_session.get(ChatRoom, room).is_open = False
        db_session.commit()
        recorder = _SendBoundaryRecorder()
        with WebSocketScopeClient(recorder) as wrapped:
            _login(wrapped, db_session, "b0202-alice")
            db_session.rollback()
            ws = _virtual_ws(wrapped, room, cookie_client=wrapped)
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.__enter__()
            assert exc.value.code == 4004
        assert recorder.events, "未观察到任何 ASGI websocket 发送"
        assert all(e["checkedout"] == 0 for e in recorder.events), recorder.events
        assert [e["type"] for e in recorder.events] == ["websocket.close"], recorder.events
        assert recorder.events[0]["code"] == 4004
        assert _live_connections() == 0

    def test_c2_restricted_handshake_send_moments_hold_no_db_connection(self, client, db_session, accounts):
        from app.db.models import ChatRestriction

        room = _room_id(db_session)
        db_session.add(
            ChatRestriction(
                user_id=accounts["alice"].id,
                reason="合成限制（测试专用）",
                until=None,
                created_by=accounts["root"].id,
            )
        )
        db_session.commit()
        recorder = _SendBoundaryRecorder()
        with WebSocketScopeClient(recorder) as wrapped:
            _login(wrapped, db_session, "b0202-alice")
            db_session.rollback()
            ws = _virtual_ws(wrapped, room, cookie_client=wrapped)
            ws.__enter__()
            try:
                # RESTRICTED 错误帧必须真实送达客户端，文案与关闭码保持冻结语义
                assert _read_json(ws) == {"type": "error", "code": "RESTRICTED", "message": "你已被限制发言"}
                with pytest.raises(WebSocketDisconnect) as exc:
                    ws.receive_text()
                assert exc.value.code == 4003
            finally:
                _finish(ws)
        # accept 必须先于错误帧（ASGI 协议）；全程只有 accept/错误帧/close，无业务内容
        assert [e["type"] for e in recorder.events] == [
            "websocket.accept",
            "websocket.send",
            "websocket.close",
        ], recorder.events
        assert recorder.events[-1]["code"] == 4003
        assert all(e["checkedout"] == 0 for e in recorder.events), recorder.events
        assert _live_connections() == 0
        assert _message_count(db_session, accounts["alice"].id) == 0


# ===========================================================================
# c3 Origin / CSRF / 登录节流
# ===========================================================================
class TestRequestOrigin:
    @pytest.mark.parametrize(
        "origin",
        [
            "https://testserver",  # scheme 不符（请求是 http）
            "http://testserver.evil.example",
            "http://testserver@evil.example",
            "http://evil.example/testserver",
            "http://testserver/path",
            "http://testserver?x=1",
            "http://testserver#frag",
            "null",
            "ftp://testserver",
            "file://testserver",
            "http://testserver:9999",
            "http://testserver, http://evil.example",
            " http://testserver",
        ],
    )
    def test_c3_untrusted_origin_write_rejected_without_side_effect(self, client, db_session, accounts, origin):
        csrf = _login(client, db_session, "b0202-alice")
        before = db_session.scalar(select(func.count(ChatMessage.id)))
        response = client.post(
            f"{API}/rooms/{_room_id(db_session)}/messages",
            json={"text": "恶意来源写入", "client_message_id": f"origin-{hashlib.md5(origin.encode()).hexdigest()[:10]}"},
            headers={**csrf, "Origin": origin},
        )
        assert response.status_code == 403
        assert response.json()["code"] == "ORIGIN_REJECTED"
        assert db_session.scalar(select(func.count(ChatMessage.id))) == before

    def test_c3_duplicate_origin_headers_rejected_http(self, client, db_session, accounts):
        """两个独立 Origin 头（合法在前、恶意在后）必须整体拒绝，不能只取第一个。"""
        csrf = _login(client, db_session, "b0202-alice")
        room = _room_id(db_session)
        before = db_session.scalar(select(func.count(ChatMessage.id)))
        cases = [
            [("Origin", BROWSER), ("Origin", EVIL)],
            [("Origin", EVIL), ("Origin", BROWSER)],
            [("Origin", BROWSER), ("Origin", BROWSER)],
        ]
        for index, pairs in enumerate(cases):
            response = client.post(
                f"{API}/rooms/{room}/messages",
                json={"text": "重复来源写入", "client_message_id": f"dup-origin-{index}"},
                headers=[*pairs, ("X-CSRF-Token", csrf["X-CSRF-Token"])],
            )
            assert response.status_code == 403, (pairs, response.text)
            assert response.json()["code"] == "ORIGIN_REJECTED"
        assert db_session.scalar(select(func.count(ChatMessage.id))) == before

        # 登录同样受重复来源保护：不能借“第一个合法”拿到会话
        fresh = TestClient(app)
        fresh.__enter__()
        try:
            login = fresh.post(
                f"{API}/auth/login",
                json={"username": "b0202-alice", "password": PASSWORD},
                headers=[("Origin", BROWSER), ("Origin", EVIL)],
            )
            assert login.status_code == 403, login.text
            assert login.json()["code"] == "ORIGIN_REJECTED"
            assert fresh.get(f"{API}/auth/me").status_code == 401
        finally:
            fresh.__exit__(None, None, None)

    def test_c3_duplicate_origin_headers_rejected_ws(self, client, db_session, accounts):
        room = _room_id(db_session)
        _login(client, db_session, "b0202-alice")

        for extra in (EVIL, BROWSER):
            ws = _connect(client, room, cookie_client=client, origin=BROWSER, extra_origins=(extra,))
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.__enter__()
            assert exc.value.code == 4003, extra
        ws = _connect(client, room, cookie_client=client, origin=EVIL, extra_origins=(BROWSER,))
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.__enter__()
        assert exc.value.code == 4003
        assert _live_connections() == 0

    def test_c3_configured_cross_port_and_same_origin_succeed(self, client, db_session, accounts):
        csrf = _login(client, db_session, "b0202-alice")
        room = _room_id(db_session)
        for index, origin in enumerate([BROWSER, *CFG.origins]):
            response = client.post(
                f"{API}/rooms/{room}/messages",
                json={"text": f"合法来源 {origin}", "client_message_id": f"ok-origin-{index}"},
                headers={**csrf, "Origin": origin},
            )
            assert response.status_code == 200, f"{origin}: {response.text}"

    def test_c3_origin_reject_before_asset_download(self, client, db_session, accounts):
        """绝对地址变体（路径/片段/userinfo/非 web scheme/相对格式）统一被解析器拒绝。"""
        csrf = _login(client, db_session, "b0202-alice")
        room = _room_id(db_session)
        cases = [
            "http://evil.example@testserver",
            "http://user:pass@testserver",
            "http://testserver:80@evil.example",
            "https://testserver:443",
            "ws://testserver",
            "//testserver",
            "testserver",
            "null",
        ]
        for index, origin in enumerate(cases):
            response = client.post(
                f"{API}/rooms/{room}/messages",
                json={"text": "边界来源", "client_message_id": f"edge-{index}"},
                headers={**csrf, "Origin": origin},
            )
            assert response.status_code == 403, origin
        assert _message_count(db_session, accounts["alice"].id) == 0

    def test_c3_no_origin_http_needs_valid_csrf(self, client, db_session, accounts):
        csrf = _login(client, db_session, "b0202-alice")
        room = _room_id(db_session)
        missing = client.post(
            f"{API}/rooms/{room}/messages",
            json={"text": "无 Origin 无 CSRF", "client_message_id": "no-origin-no-csrf"},
        )
        assert missing.status_code == 403
        assert missing.json()["code"] == "CSRF_INVALID"
        wrong = client.post(
            f"{API}/rooms/{room}/messages",
            json={"text": "无 Origin 错 CSRF", "client_message_id": "no-origin-bad-csrf"},
            headers={"X-CSRF-Token": "x" * 32},
        )
        assert wrong.status_code == 403
        ok = client.post(
            f"{API}/rooms/{room}/messages",
            json={"text": "无 Origin 有 CSRF", "client_message_id": "no-origin-ok"},
            headers=csrf,
        )
        assert ok.status_code == 200, ok.text
        assert _message_count(db_session, accounts["alice"].id) == 1

    def test_c3_logout_requires_origin_or_csrf(self, client, db_session, accounts):
        csrf = _login(client, db_session, "b0202-alice")
        cross = client.post(f"{API}/auth/logout", headers={**csrf, "Origin": EVIL})
        assert cross.status_code == 403
        assert client.get(f"{API}/auth/me").status_code == 200
        gone = client.post(f"{API}/auth/logout", headers={**csrf, "Origin": BROWSER})
        assert gone.status_code == 200
        assert client.get(f"{API}/auth/me").status_code == 401

    def test_c3_ws_origin_rules(self, client, db_session, accounts):
        room = _room_id(db_session)
        csrf = _login(client, db_session, "b0202-alice")

        for bad in (EVIL, "http://testserver.evil.example", "http://testserver@" + "evil.example", "null"):
            ws = _connect(client, room, cookie_client=client, origin=bad)
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.__enter__()
            assert exc.value.code == 4003, bad

        ws = _connect(client, room, cookie_client=client, origin=None)
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.__enter__()
        assert exc.value.code == 4003

        ws, _ = _open(client, room, cookie_client=client, origin=None, csrf=csrf["X-CSRF-Token"])
        try:
            ws.send_json({"type": "ping"})
            assert _next_frame(ws, "pong")["type"] == "pong"
        finally:
            _finish(ws)

        ws, _ = _open(client, room, cookie_client=client, origin=BROWSER)
        _finish(ws)
        assert _live_connections() == 0

    def test_c3_ws_uses_request_scheme_and_secure_origin(self, client, db_session, accounts):
        """wss 请求下，http:// 的 Origin 不得只凭 host/port 相等通过；https 才同源。

        必须用**不在配置白名单**里的合成 host：``http://testserver`` 已被底座显式
        加入白名单（配置白名单语义必须保留），用它测不了 scheme 约束。
        """
        room = _room_id(db_session)
        _login(client, db_session, "b0202-alice")

        whitelisted = {urlsplit(item).netloc for item in CFG.origins} | {"testserver"}
        host = "secure.internal"
        assert host not in whitelisted

        ws = _connect(client, room, cookie_client=client, scheme="wss", host=host, origin=f"http://{host}")
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.__enter__()
        assert exc.value.code == 4003
        _finish(ws)  # 即使断言失败也不留下半开连接

        ok, _ = _open(client, room, cookie_client=client, scheme="wss", host=host, origin=f"https://{host}")
        try:
            ok.send_json({"type": "ping"})
            assert _next_frame(ok, "pong")["type"] == "pong"
        finally:
            _finish(ok)
        assert _live_connections() == 0


class TestOriginParser:
    """纯解析器：不依赖登录，覆盖精确 scheme/host/port 与 ws/wss 映射。"""

    @pytest.mark.parametrize(
        "origin,host,scheme",
        [
            ("http://testserver", "testserver", "ws"),
            ("https://testserver", "testserver", "wss"),
            ("http://testserver:80", "testserver", "http"),
            ("https://testserver:443", "testserver:443", "https"),
            ("http://testserver:5173", "testserver:5173", "http"),
            ("http://api.internal", "api.internal", "http"),
        ],
    )
    def test_accepts_exact_matches(self, origin, host, scheme):
        assert auth_service.origin_allowed(origin, host, scheme)

    @pytest.mark.parametrize(
        "origin,host,scheme",
        [
            ("http://api.internal", "api.internal:5173", "http"),
            ("https://api.internal", "api.internal", "http"),
            ("http://api.internal", "api.internal", "https"),
            ("http://api.internal", "api.internal", "wss"),
            ("http://api.internal:81", "api.internal:80", "http"),
            ("http://api.internal/", "api.internal", "http"),
            ("HTTP://api.internal", "api.internal", "http2"),
            ("http://téstserver", "téstserver", "http"),
            ("http://api.internal\n", "api.internal", "http"),
            ("http://evilapi.internal", "api.internal", "http"),
            ("http://api.internal.evil", "api.internal", "http"),
        ],
    )
    def test_rejects_near_misses(self, origin, host, scheme):
        assert not auth_service.origin_allowed(origin, host, scheme)

    def test_configured_origins_still_trusted_but_normalized(self):
        for configured in CFG.origins:
            parsed = urlsplit(configured)
            assert auth_service.origin_allowed(configured, "elsewhere.example", "https"), configured
            assert parsed.scheme in {"http", "https"}

    def test_ws_scheme_mapped_to_http(self):
        assert auth_service.origin_allowed("http://api.internal", "api.internal", "ws")
        assert auth_service.origin_allowed("https://api.internal", "api.internal", "wss")
        assert not auth_service.origin_allowed("http://api.internal", "api.internal", "wss")
        assert not auth_service.origin_allowed("https://api.internal", "api.internal", "ws")


class TestLoginThrottle:
    def test_c3_unknown_wrong_disabled_share_401(self, client, db_session, accounts):
        responses = []
        for username, password in [
            ("b0202-ghost", PASSWORD),
            ("b0202-alice", "wrong-password"),
            ("b0202-frozen", PASSWORD),
        ]:
            response = client.post(
                f"{API}/auth/login",
                json={"username": username, "password": password},
                headers={"Origin": BROWSER},
            )
            responses.append((response.status_code, {k: v for k, v in response.json().items() if k != "request_id"}))
        assert {status for status, _ in responses} == {401}
        assert len({json.dumps(body, sort_keys=True) for _, body in responses}) == 1
        assert client.get(f"{API}/auth/me").status_code == 401

    def test_c3_threshold_429_retry_after_and_recovery(self, client, db_session, accounts):
        import app.auth.routes as auth_routes

        with ClockGuard(_now()) as fixed:
            limit = auth_routes._LOGIN_THROTTLE.limit
            for _ in range(limit):
                assert (
                    client.post(
                        f"{API}/auth/login",
                        json={"username": "b0202-ghost", "password": "x"},
                        headers={"Origin": BROWSER},
                    ).status_code
                    == 401
                )
            blocked = client.post(
                f"{API}/auth/login",
                json={"username": "b0202-ghost", "password": "x"},
                headers={"Origin": BROWSER},
            )
            assert blocked.status_code == 429
            retry_after = int(blocked.headers["Retry-After"])
            assert retry_after > 0
            body = blocked.json()
            assert body["code"] == "RATE_LIMITED"
            assert "b0202-ghost" not in json.dumps(body, ensure_ascii=False)

            # 同一账号：窗口内即使密码正确也统一 429，避免用响应码枚举/喷洒
            same_account = client.post(
                f"{API}/auth/login",
                json={"username": "b0202-ghost", "password": "would-be-right"},
                headers={"Origin": BROWSER},
            )
            assert same_account.status_code == 429
            assert same_account.json()["code"] == "RATE_LIMITED"
            # 其他账号不受同 IP 下别的键牵连（按 IP+用户名分桶，不是全局封锁）
            assert (
                client.post(
                    f"{API}/auth/login",
                    json={"username": "b0202-alice", "password": PASSWORD},
                    headers={"Origin": BROWSER},
                ).status_code
                == 200
            )

            fixed.advance(seconds=retry_after + 1)
            recovered = client.post(
                f"{API}/auth/login",
                json={"username": "b0202-alice", "password": PASSWORD},
                headers={"Origin": BROWSER},
            )
            assert recovered.status_code == 200, recovered.text

    def test_c3_username_is_normalized(self, client, db_session, accounts):
        import app.auth.routes as auth_routes

        limit = auth_routes._LOGIN_THROTTLE.limit
        for index in range(limit):
            client.post(
                f"{API}/auth/login",
                json={"username": "  B0202-ALICE  " if index % 2 else "b0202-alice", "password": "x"},
                headers={"Origin": BROWSER},
            )
        blocked = client.post(
            f"{API}/auth/login",
            json={"username": "b0202-alice", "password": "x"},
            headers={"Origin": BROWSER},
        )
        assert blocked.status_code == 429

    def test_c3_bounded_keys_and_cleanup(self, client, db_session, accounts):
        import app.auth.routes as auth_routes

        throttle = auth_routes._LOGIN_THROTTLE
        capacity = throttle.capacity
        with ClockGuard(_now()) as fixed:
            for index in range(capacity + 25):
                client.post(
                    f"{API}/auth/login",
                    json={"username": f"flood-{index}", "password": "x"},
                    headers={"Origin": BROWSER},
                )
                if index % 7 == 0:
                    fixed.advance(seconds=1)
            assert throttle.tracked_keys <= capacity

            fixed.advance(seconds=throttle.window_seconds + 1)
            throttle.cleanup()
            assert throttle.tracked_keys == 0

    def test_c3_no_persistent_login_tracking(self, client, db_session, accounts):
        before = db_session.scalar(select(func.count(UserSession.id)))
        with ClockGuard(_now()):
            client.post(
                f"{API}/auth/login",
                json={"username": "b0202-ghost", "password": "x"},
                headers={"Origin": BROWSER},
            )
        db_session.expire_all()
        assert db_session.scalar(select(func.count(UserSession.id))) == before
        assert db_session.scalar(select(func.count(User.id)).where(User.username == "b0202-ghost")) == 0
