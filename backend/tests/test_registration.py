"""B06-02 用户注册：c1 成功即登录、c2 校验矩阵、c3 并发/节流/原子性、c4 回归与安全。

全部账号、密码与请求均为本测试内的合成数据，只写 B01 进程临时 SQLite；不读
``.env``/真实库/uploads/网络，不访问学校服务，不用 Git。注册节流与登录节流都是
进程内内存结构，模块内 autouse fixture 每个测试前后各重置一次，等价于进程重启，
避免测试之间（以及与其他测试模块之间）互相污染。
"""
from __future__ import annotations

import json
import logging
import threading

import pytest
from sqlalchemy import func, select
from starlette.requests import Request
from starlette.responses import Response

from app.auth import routes as auth_routes
from app.auth.service import hash_password, verify_password
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.db.models import AuditLog, User, UserSession
from app.main import app  # noqa: F401 - 与其它测试一致，确保应用模块已装配

API = "/api/v1"
BROWSER = "http://testserver"
EVIL = "http://evil.example:80"
PASSWORD = "B06-02-Strong-Pass-1"  # 20 位，同时含字母与数字，且不在弱密码清单


@pytest.fixture(autouse=True)
def reset_throttles():
    """注册/登录节流均为进程级内存；每个测试前后重置，等价于重启进程。"""
    auth_routes._REGISTER_THROTTLE.reset()
    auth_routes._LOGIN_THROTTLE.reset()
    yield
    auth_routes._REGISTER_THROTTLE.reset()
    auth_routes._LOGIN_THROTTLE.reset()


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _register(client, username, password=PASSWORD, origin=BROWSER, **extra):
    payload = {"username": username, "password": password, **extra}
    headers = {"Origin": origin} if origin else {}
    return client.post(f"{API}/auth/register", json=payload, headers=headers)


def _login(client, username, password=PASSWORD, origin=BROWSER):
    return client.post(
        f"{API}/auth/login",
        json={"username": username, "password": password},
        headers={"Origin": origin} if origin else {},
    )


def _seed_user(db, username, password=PASSWORD, role="student", status="active") -> User:
    user = User(
        username=username,
        password_hash=hash_password(password),
        role=role,
        display_name=f"账号{username}",
        department="",
        grade="",
        status=status,
    )
    db.add(user)
    db.commit()
    return user


def _count(db, model, **filters) -> int:
    stmt = select(func.count()).select_from(model)
    for key, value in filters.items():
        stmt = stmt.where(getattr(model, key) == value)
    return db.scalar(stmt) or 0


def _db_counts() -> tuple[int, int, int]:
    """用全新连接统计三张表的总行数，避免读旧 Session 的缓存/快照。"""
    db = SessionLocal()
    try:
        return (_count(db, User), _count(db, UserSession), _count(db, AuditLog))
    finally:
        db.close()


def _user_count(username: str) -> int:
    db = SessionLocal()
    try:
        return _count(db, User, username=username)
    finally:
        db.close()


def _audit_count(action: str) -> int:
    db = SessionLocal()
    try:
        return _count(db, AuditLog, action=action)
    finally:
        db.close()


def _bare_request(ip: str = "203.0.113.7") -> Request:
    """构造真实 Starlette Request：注册路由只读 Origin/Host/scheme 与 client.host。"""
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": f"{API}/auth/register",
            "raw_path": f"{API}/auth/register".encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"testserver"), (b"origin", BROWSER.encode())],
            "client": (ip, 40000),
            "server": ("testserver", 80),
        }
    )


# ---------------------------------------------------------------------------
# c1：注册成功与即时登录
# ---------------------------------------------------------------------------
class TestC1RegisterAndImmediateLogin:
    def test_c1_register_success_returns_login_shape_and_cookie(self, client, db_session):
        # 先真实登录一个预置账号，取 login 的返回体作为“完全同形”的对照。
        _seed_user(db_session, "b0602-shape")
        login = _login(client, "b0602-shape")
        assert login.status_code == 200, login.text
        login_body = login.json()

        response = _register(client, "b0602-alice")
        assert response.status_code == 201, response.text
        body = response.json()
        assert set(body) == set(login_body), (set(body), set(login_body))
        assert set(body["user"]) == set(login_body["user"])
        assert body["user"]["username"] == "b0602-alice"
        assert body["user"]["role"] == "student"
        assert body["user"]["display_name"] == "b0602-alice"  # 空 display_name 默认取用户名
        assert body["user"]["department"] == ""
        assert body["user"]["grade"] == ""
        assert body["csrf_token"] and body["csrf_token"] != login_body["csrf_token"]
        assert body["expires_at"].endswith("Z")
        assert body["demo_mode"] is False
        assert body["model_provider"] == "mock"

        cookie_header = response.headers.get("set-cookie", "").lower()
        assert "httponly" in cookie_header
        assert "samesite=lax" in cookie_header
        assert "path=/" in cookie_header
        token = client.cookies.get(settings.session_cookie)
        assert token
        assert token not in response.text  # 会话令牌只走 HttpOnly Cookie，不回显在响应体

        db = SessionLocal()
        try:
            user = db.scalar(select(User).where(User.username == "b0602-alice"))
            assert user is not None
            assert user.role == "student"
            assert user.status == "active"
            assert _count(db, UserSession, user_id=user.id) == 1
        finally:
            db.close()
        assert _audit_count("auth.register") == 1

    def test_c1_registered_cookie_reaches_me_and_protected_endpoints(self, client):
        response = _register(client, "b0602-live")
        assert response.status_code == 201, response.text

        me = client.get(f"{API}/auth/me")
        assert me.status_code == 200, me.text
        assert me.json()["user"]["username"] == "b0602-live"
        assert me.json()["user"]["role"] == "student"

        today = client.get(f"{API}/today")
        assert today.status_code == 200, today.text
        plans = client.get(f"{API}/plans")
        assert plans.status_code == 200, plans.text
        assert plans.json() == {"items": []}

    def test_c1_role_admin_in_request_is_ignored(self, client):
        response = _register(client, "b0602-role", role="admin", status="disabled", display_name="  小明  ")
        assert response.status_code == 201, response.text
        assert response.json()["user"]["role"] == "student"
        assert response.json()["user"]["display_name"] == "小明"

        db = SessionLocal()
        try:
            user = db.scalar(select(User).where(User.username == "b0602-role"))
            assert user is not None
            assert user.role == "student"
            assert user.status == "active"
        finally:
            db.close()


# ---------------------------------------------------------------------------
# c2：校验拒绝矩阵（每条都断言三表零增量）
# ---------------------------------------------------------------------------
INVALID_USERNAMES = (
    ("", "INVALID_USERNAME"),
    ("ab", "INVALID_USERNAME"),
    ("a" * 33, "INVALID_USERNAME"),
    ("has space", "INVALID_USERNAME"),
    ("  ab  ", "INVALID_USERNAME"),
    ("中文用户", "INVALID_USERNAME"),
    ("user@example", "INVALID_USERNAME"),
    ("dot.name", "INVALID_USERNAME"),
)

RESERVED_USERNAMES = ("admin", "Administrator", "ROOT", "system", "Support", "official", "管理员")


class TestC2ValidationMatrix:
    @pytest.mark.parametrize(("username", "code"), INVALID_USERNAMES)
    def test_c2_invalid_username_rejected_zero_delta(self, client, username, code):
        before = _db_counts()
        response = _register(client, username)
        assert response.status_code == 400, response.text
        body = response.json()
        assert body["code"] == code
        assert body["message"]
        assert client.get(f"{API}/auth/me").status_code == 401
        assert _db_counts() == before

    @pytest.mark.parametrize("username", RESERVED_USERNAMES)
    def test_c2_reserved_username_rejected_zero_delta(self, client, username):
        before = _db_counts()
        response = _register(client, username, password=PASSWORD)
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "USERNAME_RESERVED"
        assert _db_counts() == before

    @pytest.mark.parametrize(
        ("username", "password"),
        (
            ("b0602-p1", "a1b2c3"),  # < 8
            ("b0602-p2", "a1" + "x" * 128),  # 130 > 128
            ("b0602-p3", "12345678"),  # 纯数字
            ("b0602-p4", "abcdefgh"),  # 纯字母
            ("weakpass1", "weakpass1"),  # 与用户名相同（含字母+数字，命中专属分支）
            ("WeakPass2", "weakpass2"),  # 仅大小写不同也算与用户名相同
            ("b0602-p5", "password"),
            ("b0602-p6", "123456789"),
            ("b0602-p7", "qwerty123"),
            ("b0602-p8", "abc123456"),
            ("b0602-p9", "admin123456"),
            ("b0602-pa", "student123456"),
        ),
    )
    def test_c2_weak_password_rejected_zero_delta(self, client, username, password):
        before = _db_counts()
        response = _register(client, username, password=password)
        assert response.status_code == 400, response.text
        body = response.json()
        assert body["code"] == "WEAK_PASSWORD"
        assert body["message"]
        assert _db_counts() == before
        assert _user_count(username) == 0

    def test_c2_duplicate_username_and_case_variant_are_409_zero_delta(self, client):
        first = _register(client, "b0602-dup")
        assert first.status_code == 201, first.text
        before = _db_counts()
        for candidate in ("b0602-dup", "B0602-DUP", "B0602-dup"):
            response = _register(client, candidate)
            assert response.status_code == 409, response.text
            body = response.json()
            assert body["code"] == "USERNAME_TAKEN"
            assert body["message"] == "该用户名已被使用"
        assert _db_counts() == before
        assert _user_count("b0602-dup") == 1


# ---------------------------------------------------------------------------
# c3：并发、节流与原子性
# ---------------------------------------------------------------------------
class TestC3ConcurrencyThrottleAtomicity:
    def test_c3_two_connections_same_username_exactly_one_success(self, monkeypatch):
        """两条真实独立连接 + barrier 同时注册同名：恰一成功、另一 409，不得 500。"""
        before = _db_counts()
        barrier = threading.Barrier(2)
        original_hash = auth_routes.hash_password

        def gated_hash(password: str, salt: str | None = None) -> str:
            # 路由在“应用层查重之后、写库之前”调用 hash；两条连接都到达这里，
            # 证明双方都通过了应用层查重（谁都没先提交），因此败者只能由 DB unique
            # 约束兜底，最终必须映射为 409 而不是 500。
            barrier.wait(timeout=10)
            return original_hash(password, salt)

        monkeypatch.setattr(auth_routes, "hash_password", gated_hash)
        outcomes: list[dict] = []

        def worker(index: int) -> None:
            db = SessionLocal()
            # 记录本次真实池连接号：两条线程必须各自持有一条独立连接。
            conn_id = id(db.connection().connection)
            try:
                try:
                    result = auth_routes.register(
                        auth_routes.RegisterInput(username="b0602-race", password=PASSWORD),
                        _bare_request(ip="203.0.113.9"),
                        Response(),
                        db,
                    )
                    outcomes.append(
                        {"index": index, "conn": conn_id, "created": True, "user_id": result["user"]["id"]}
                    )
                except AppError as exc:
                    outcomes.append(
                        {
                            "index": index,
                            "conn": conn_id,
                            "created": False,
                            "status": exc.status_code,
                            "code": exc.code,
                        }
                    )
                    db.rollback()
            except BaseException as exc:  # noqa: BLE001 - 线程内错误收集后统一断言
                outcomes.append({"index": index, "conn": conn_id, "error": f"{type(exc).__name__}: {exc}"})
            finally:
                db.close()

        threads = [threading.Thread(target=worker, args=(index,)) for index in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert not any(thread.is_alive() for thread in threads)
        assert len(outcomes) == 2, outcomes
        assert all("error" not in item for item in outcomes), outcomes
        assert len({item["conn"] for item in outcomes}) == 2, outcomes
        created = [item for item in outcomes if item["created"]]
        rejected = [item for item in outcomes if not item["created"]]
        assert len(created) == 1, outcomes
        assert len(rejected) == 1, outcomes
        assert rejected[0]["status"] == 409, outcomes
        assert rejected[0]["code"] == "USERNAME_TAKEN", outcomes

        after = _db_counts()
        assert after[0] - before[0] == 1
        assert after[1] - before[1] == 1
        assert after[2] - before[2] == 1
        assert _user_count("b0602-race") == 1

    def test_c3_case_variant_same_username_concurrent_exactly_one_success(self, monkeypatch):
        """规范化同名（RaceAlice / racealice）两条真实连接并发：恰一成功、另一 409。

        F1 整改后注册按 normalize_username 的结果入库，DB 的原样 unique 即为规范化
        unique；两线程都通过应用层查重后，败者必由 UNIQUE 兜底为 409，不得 500。
        """
        before = _db_counts()
        barrier = threading.Barrier(2)
        original_hash = auth_routes.hash_password

        def gated_hash(password: str, salt: str | None = None) -> str:
            barrier.wait(timeout=10)
            return original_hash(password, salt)

        monkeypatch.setattr(auth_routes, "hash_password", gated_hash)
        candidates = ("RaceAlice", "racealice")
        outcomes: list[dict] = []

        def worker(index: int) -> None:
            db = SessionLocal()
            conn_id = id(db.connection().connection)
            try:
                try:
                    result = auth_routes.register(
                        auth_routes.RegisterInput(username=candidates[index], password=PASSWORD),
                        _bare_request(ip="203.0.113.12"),
                        Response(),
                        db,
                    )
                    outcomes.append(
                        {
                            "index": index,
                            "conn": conn_id,
                            "created": True,
                            "user_id": result["user"]["id"],
                            "username": result["user"]["username"],
                        }
                    )
                except AppError as exc:
                    outcomes.append(
                        {
                            "index": index,
                            "conn": conn_id,
                            "created": False,
                            "status": exc.status_code,
                            "code": exc.code,
                        }
                    )
                    db.rollback()
            except BaseException as exc:  # noqa: BLE001 - 线程内错误收集后统一断言
                outcomes.append({"index": index, "conn": conn_id, "error": f"{type(exc).__name__}: {exc}"})
            finally:
                db.close()

        threads = [threading.Thread(target=worker, args=(index,)) for index in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert not any(thread.is_alive() for thread in threads)
        assert len(outcomes) == 2, outcomes
        assert all("error" not in item for item in outcomes), outcomes
        assert len({item["conn"] for item in outcomes}) == 2, outcomes
        created = [item for item in outcomes if item["created"]]
        rejected = [item for item in outcomes if not item["created"]]
        assert len(created) == 1, outcomes
        assert len(rejected) == 1, outcomes
        assert rejected[0]["status"] == 409, outcomes
        assert rejected[0]["code"] == "USERNAME_TAKEN", outcomes
        assert created[0]["username"] == "racealice", outcomes

        after = _db_counts()
        assert after[0] - before[0] == 1
        assert after[1] - before[1] == 1
        assert after[2] - before[2] == 1
        assert _user_count("racealice") == 1
        assert _user_count("RaceAlice") == 0

    def test_c3_lost_check_race_maps_unique_violation_to_409(self, monkeypatch):
        """查重通过后、提交前被另一条连接抢注：必须由 IntegrityError 兜底为 409。"""
        entered = threading.Event()
        release = threading.Event()
        original_hash = auth_routes.hash_password

        def gated_hash(password: str, salt: str | None = None) -> str:
            entered.set()
            assert release.wait(10), "主线程未在期限内写入同名用户"
            return original_hash(password, salt)

        monkeypatch.setattr(auth_routes, "hash_password", gated_hash)
        before = _db_counts()
        outcome: dict = {}

        def worker() -> None:
            db = SessionLocal()
            try:
                auth_routes.register(
                    auth_routes.RegisterInput(username="b0602-lost", password=PASSWORD),
                    _bare_request(ip="203.0.113.10"),
                    Response(),
                    db,
                )
                outcome["result"] = "created"
            except AppError as exc:
                outcome.update(status=exc.status_code, code=exc.code)
                db.rollback()
            except BaseException as exc:  # noqa: BLE001
                outcome["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                db.close()

        thread = threading.Thread(target=worker)
        thread.start()
        try:
            assert entered.wait(10), "被测请求未到达哈希阶段"
            db = SessionLocal()
            try:
                db.add(
                    User(
                        username="b0602-lost",
                        password_hash=hash_password("OtherPass123"),
                        role="student",
                        display_name="对手",
                        department="",
                        grade="",
                        status="active",
                    )
                )
                db.commit()
            finally:
                db.close()
        finally:
            release.set()
        thread.join(timeout=20)
        assert not thread.is_alive()
        assert "error" not in outcome, outcome
        assert outcome.get("result") != "created", outcome
        assert outcome.get("status") == 409, outcome
        assert outcome.get("code") == "USERNAME_TAKEN", outcome

        after = _db_counts()
        assert after[0] - before[0] == 1  # 只有主线程抢先写入的那一个
        assert after[1] == before[1]
        assert after[2] == before[2]
        assert _user_count("b0602-lost") == 1

    def test_c3_injected_session_failure_leaves_no_user(self, monkeypatch):
        """注入“User 已 flush、Session 未创建”时异常：外层 rollback，User 零残留。"""
        before = _db_counts()
        calls = {"n": 0}

        def boom(*args, **kwargs):
            calls["n"] += 1
            raise RuntimeError("injected session creation failure")

        monkeypatch.setattr(auth_routes, "create_session", boom)
        db = SessionLocal()
        try:
            with pytest.raises(RuntimeError):
                auth_routes.register(
                    auth_routes.RegisterInput(username="b0602-atomic", password=PASSWORD),
                    _bare_request(ip="203.0.113.11"),
                    Response(),
                    db,
                )
            # flush 已经执行过、create_session 抛错后，路由已 rollback：
            # 同一连接上再查也看不到 User，Session/审计同样没有残留。
            assert calls["n"] == 1
            assert db.scalar(select(User).where(User.username == "b0602-atomic")) is None
        finally:
            db.close()
        assert _db_counts() == before
        assert _user_count("b0602-atomic") == 0

    def test_c3_success_limit_429_retry_after_and_login_unaffected(self, client, db_session):
        _seed_user(db_session, "b0602-login-ok")
        for index in range(5):
            response = _register(client, f"b0602-ok{index}")
            assert response.status_code == 201, response.text

        blocked = _register(client, "b0602-ok5")
        assert blocked.status_code == 429, blocked.text
        assert blocked.json()["code"] == "RATE_LIMITED"
        retry_after = int(blocked.headers["Retry-After"])
        assert 0 < retry_after <= 3600
        assert _user_count("b0602-ok5") == 0

        # 注册成功桶超限，不得影响登录节流：同一 IP 下正常登录仍 200。
        login = _login(client, "b0602-login-ok")
        assert login.status_code == 200, login.text

    def test_c3_failure_limit_429_and_login_throttle_independent(self, client):
        # 结构性断言：注册节流与登录节流是两个独立实例。
        assert auth_routes._REGISTER_THROTTLE is not auth_routes._LOGIN_THROTTLE
        assert auth_routes._REGISTER_THROTTLE.successes is not auth_routes._LOGIN_THROTTLE

        for _ in range(20):
            response = _register(client, "b0602-bad", password="12345678")
            assert response.status_code == 400, response.text
            assert response.json()["code"] == "WEAK_PASSWORD"
        blocked = _register(client, "b0602-bad", password="12345678")
        assert blocked.status_code == 429, blocked.text
        assert blocked.json()["code"] == "RATE_LIMITED"
        assert int(blocked.headers["Retry-After"]) > 0
        assert _user_count("b0602-bad") == 0

        # 注册失败桶已满：登录侧的“不存在账号/错密码”仍按自身 401 口径，不返回 429。
        wrong = _login(client, "b0602-ghost", password="wrong-pass-1")
        assert wrong.status_code == 401, wrong.text
        assert wrong.json()["code"] == "INVALID_CREDENTIALS"


# ---------------------------------------------------------------------------
# c4：回归、安全与范围
# ---------------------------------------------------------------------------
class TestC4SecurityAndRegression:
    def test_c4_password_hash_is_pbkdf2_sha256_200k_and_verifies(self, client):
        password = "B06-02-Hash-Probe-7"
        response = _register(client, "b0602-hash", password=password)
        assert response.status_code == 201, response.text

        db = SessionLocal()
        try:
            user = db.scalar(select(User).where(User.username == "b0602-hash"))
            assert user is not None
            stored = user.password_hash
        finally:
            db.close()
        assert stored.startswith("pbkdf2_sha256$200000$")
        assert stored.count("$") == 3
        assert password not in stored
        assert verify_password(password, stored)
        assert not verify_password(password + "x", stored)

    def test_c4_password_plaintext_absent_from_response_audit_and_logs(self, client, caplog):
        password = "B06-02-Unique-Secret-9"
        with caplog.at_level(logging.DEBUG):
            response = _register(client, "b0602-secret", password=password)
            assert response.status_code == 201, response.text
            login = _login(client, "b0602-secret", password=password)
            assert login.status_code == 200, login.text

        assert password not in response.text
        assert password not in login.text
        assert password not in caplog.text

        db = SessionLocal()
        try:
            user = db.scalar(select(User).where(User.username == "b0602-secret"))
            assert user is not None
            assert password not in user.password_hash
            audit = db.scalar(select(AuditLog).where(AuditLog.action == "auth.register"))
            assert audit is not None
            assert password not in audit.detail_json
            assert user.id == audit.target_id
        finally:
            db.close()

    def test_c4_login_non_disclosure_unchanged(self, client, db_session):
        _seed_user(db_session, "b0602-real")
        _seed_user(db_session, "b0602-frozen", status="disabled")
        responses = []
        for username, password in (
            ("b0602-ghost", PASSWORD),
            ("b0602-real", "wrong-pass-1"),
            ("b0602-frozen", PASSWORD),
        ):
            response = _login(client, username, password=password)
            assert response.status_code == 401, response.text
            body = response.json()
            assert body["code"] == "INVALID_CREDENTIALS"
            responses.append({key: value for key, value in body.items() if key != "request_id"})
        assert len({json.dumps(body, sort_keys=True, ensure_ascii=False) for body in responses}) == 1

    def test_c4_registered_username_is_stored_normalized_and_login_accepts_any_case(self, client):
        """F1：入库存规范化用户名；大小写/首尾空格不同的登录都命中同一账号。"""
        response = _register(client, "RaceAlice")
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["user"]["username"] == "racealice"
        assert body["user"]["display_name"] == "RaceAlice"  # 展示名保留原始输入大小写

        db = SessionLocal()
        try:
            stored = db.scalar(select(User).where(User.username == "racealice"))
            assert stored is not None
            assert db.scalar(select(User).where(User.username == "RaceAlice")) is None
        finally:
            db.close()

        for candidate in ("racealice", "RaceAlice", "  RACEALICE  "):
            login = _login(client, candidate)
            assert login.status_code == 200, (candidate, login.text)
            assert login.json()["user"]["username"] == "racealice"

        wrong = _login(client, "RaceAlice", password="wrong-pass-1")
        assert wrong.status_code == 401, wrong.text
        assert wrong.json()["code"] == "INVALID_CREDENTIALS"

    def test_c4_public_config_requires_no_login_and_exposes_whitelist_only(self, client):
        """F2：公开配置端点未登录可读，且只含 demo_mode/model_provider 白名单字段。"""
        assert client.get(f"{API}/auth/me").status_code == 401
        response = client.get(f"{API}/auth/config")
        assert response.status_code == 200, response.text
        assert response.json() == {"demo_mode": False, "model_provider": "mock"}
        assert set(response.json()) == {"demo_mode", "model_provider"}
        assert "set-cookie" not in {key.lower() for key in response.headers}
        assert client.get(f"{API}/auth/me").status_code == 401

    def test_c4_register_origin_rejected_zero_write(self, client):
        before = _db_counts()
        response = _register(client, "b0602-origin", origin=EVIL)
        assert response.status_code == 403, response.text
        assert response.json()["code"] == "ORIGIN_REJECTED"
        assert _db_counts() == before
        assert _user_count("b0602-origin") == 0
