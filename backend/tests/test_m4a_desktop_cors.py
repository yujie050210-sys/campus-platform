"""M4-A 桌面 Origin 的最小 CORS 合并契约（冻结 v1.3 §3.1 / §8.3 / V5）。

只使用合成账号、合成文档与进程临时 SQLite/文件目录；不读真实数据、不访问网络。
断言走真实 ``CORSMiddleware`` 的预检与实际响应，而不是只比较配置字符串。
"""
from __future__ import annotations

import hashlib

import pytest

from app.auth.service import hash_password
from app.core.storage import storage
from app.db.models import Document, DocumentVersion, User

API = "/api/v1"
PASSWORD = "m4a-desktop-cors-password-2026"

WEB_ORIGIN = "http://testserver"
DESKTOP_HTTP = "http://tauri.localhost"
DESKTOP_HTTPS = "https://tauri.localhost"
DESKTOP_ORIGINS = (DESKTOP_HTTP, DESKTOP_HTTPS)

# 冻结的 6 个 expose_headers，顺序与 main.py 完全一致。
EXPOSE_HEADERS = (
    "X-Request-Id, Accept-Ranges, Content-Range, Content-Length, ETag, Content-Disposition"
)

# 桌面 REST/SSE/PDF 实际会携带的请求头（§3.2 传输矩阵）。
PREFLIGHT_REQUEST_HEADERS = (
    "authorization,content-type,x-client-mode,x-csrf-token,"
    "x-request-id,x-idempotency-key,range,if-range"
)

# 非精确来源：空值/路径/后缀/子域/非默认端口/单头多值。桌面 Origin 必须逐字匹配。
BAD_ORIGINS = (
    "null",
    "http://tauri.localhost/path",
    "http://tauri.localhost.evil.example",
    "http://sub.tauri.localhost",
    "http://tauri.localhost:8000",
    "http://tauri.localhost, https://evil.example",
)


@pytest.fixture
def account(db_session):
    user = User(
        username="m4a-cors-student",
        password_hash=hash_password(PASSWORD),
        role="student",
        display_name="M4-A 合成学生",
        department="人工智能学院",
        grade="2023级",
        status="active",
    )
    db_session.add(user)
    db_session.commit()
    return user


def _login(client, *, origin: str, desktop: bool = False):
    headers = {"Origin": origin}
    if desktop:
        headers["X-Client-Mode"] = "desktop"
    return client.post(
        f"{API}/auth/login",
        json={"username": "m4a-cors-student", "password": PASSWORD},
        headers=headers,
    )


def _desktop_token(client) -> str:
    response = _login(client, origin=DESKTOP_HTTP, desktop=True)
    assert response.status_code == 200, response.text
    token = response.json().get("session_token")
    assert token, "桌面登录必须返回 session_token"
    return token


def _preflight(client, path: str, origin: str, *, method: str = "POST", request_headers: str = PREFLIGHT_REQUEST_HEADERS):
    return client.options(
        path,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": request_headers,
        },
    )


def _assert_exact_cors(response, origin: str) -> None:
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers["access-control-allow-credentials"] == "true"
    assert response.headers["access-control-expose-headers"] == EXPOSE_HEADERS


def _synthetic_pdf(db_session, owner: User):
    """合成个人 PDF：只写进程临时存储，不解析、不读真实文件。"""
    raw = b"%PDF-1.7\nsynthetic m4a desktop cors range payload\n"
    key = storage.put_bytes(raw, suffix=".pdf")
    document = Document(
        title="M4-A 合成 Range 文档",
        category="synthetic",
        scope="personal",
        owner_id=owner.id,
        status="active",
    )
    db_session.add(document)
    db_session.flush()
    version = DocumentVersion(
        document_id=document.id,
        version_no=1,
        status="ready",
        file_name="synthetic.pdf",
        file_path=key,
        file_hash=hashlib.sha256(raw).hexdigest(),
        file_type="pdf",
        parser_version="v1",
    )
    db_session.add(version)
    db_session.commit()
    return document, version, raw


# ---------------------------------------------------------------------------
# 预检：仅逐字放行两个 Tauri Origin
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("origin", DESKTOP_ORIGINS)
def test_preflight_allows_exact_desktop_origins(client, origin):
    response = _preflight(client, f"{API}/auth/login", origin)

    assert response.status_code == 200, response.text
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers["access-control-allow-credentials"] == "true"
    methods = {item.strip() for item in response.headers["access-control-allow-methods"].split(",")}
    assert "POST" in methods
    # allow_headers=["*"] 时中间件原样回显请求头。
    assert response.headers["access-control-allow-headers"] == PREFLIGHT_REQUEST_HEADERS
    assert "origin" in response.headers["vary"].lower()


@pytest.mark.parametrize("origin", DESKTOP_ORIGINS)
def test_range_preflight_allows_range_headers(client, origin):
    response = _preflight(
        client, f"{API}/library/1/file", origin, method="GET", request_headers="range,if-range"
    )

    assert response.status_code == 200, response.text
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers["access-control-allow-headers"] == "range,if-range"


# ---------------------------------------------------------------------------
# 实际请求：GET / POST / Range 都回显精确 Origin 与 6 个 expose_headers
# ---------------------------------------------------------------------------
def test_actual_desktop_get_echoes_exact_origin_and_expose_headers(client, account):
    token = _desktop_token(client)
    response = client.get(
        f"{API}/auth/me",
        headers={"Origin": DESKTOP_HTTPS, "Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["user"]["username"] == account.username
    _assert_exact_cors(response, DESKTOP_HTTPS)
    assert response.headers["x-request-id"]


def test_actual_desktop_post_login_echoes_exact_origin_and_expose_headers(client, account):
    response = _login(client, origin=DESKTOP_HTTP, desktop=True)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["session_token"] and body["csrf_token"]
    assert body["user"]["username"] == account.username
    _assert_exact_cors(response, DESKTOP_HTTP)


def test_actual_desktop_range_get_echoes_exact_origin_and_expose_headers(client, db_session, account):
    token = _desktop_token(client)
    document, version, raw = _synthetic_pdf(db_session, account)
    etag = f'"v{version.id}-{version.file_hash}"'

    response = client.get(
        f"{API}/library/{document.id}/file",
        params={"version": version.id},
        headers={
            "Origin": DESKTOP_HTTP,
            "Authorization": f"Bearer {token}",
            "Range": "bytes=0-3",
            "If-Range": etag,
        },
    )

    assert response.status_code == 206, response.text
    assert response.content == raw[:4]
    assert response.headers["content-range"] == f"bytes 0-3/{len(raw)}"
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["etag"] == etag
    _assert_exact_cors(response, DESKTOP_HTTP)


# ---------------------------------------------------------------------------
# 恶意/非法来源：中间件不回声 ACAO，应用层写入口拒绝
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("origin", BAD_ORIGINS)
def test_preflight_rejects_non_exact_desktop_origins(client, origin):
    response = _preflight(client, f"{API}/auth/login", origin)

    assert response.status_code == 400, (origin, response.text)
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize("origin", BAD_ORIGINS)
def test_actual_write_rejects_non_exact_desktop_origins(client, account, origin):
    login = _login(client, origin=origin, desktop=True)

    assert login.status_code == 403, (origin, login.text)
    assert login.json()["code"] == "ORIGIN_REJECTED"
    assert "access-control-allow-origin" not in login.headers
    # 被拒绝的登录不得留下会话。
    assert client.get(f"{API}/auth/me").status_code == 401


def test_duplicate_origin_headers_are_rejected(client, account):
    # 先取得一个合法桌面会话，证明拒绝只针对重复来源而非会话本身。
    token = _desktop_token(client)

    duplicate_headers = [
        [("Origin", DESKTOP_HTTP), ("Origin", "http://evil.example")],
        [("Origin", "http://evil.example"), ("Origin", DESKTOP_HTTP)],
        [("Origin", DESKTOP_HTTP), ("Origin", DESKTOP_HTTPS)],
    ]
    for headers in duplicate_headers:
        me = client.get(
            f"{API}/auth/me",
            headers=[*headers, ("Authorization", f"Bearer {token}")],
        )
        assert me.status_code == 403, (headers, me.text)
        assert me.json()["code"] == "ORIGIN_REJECTED"

        login = client.post(
            f"{API}/auth/login",
            json={"username": "m4a-cors-student", "password": PASSWORD},
            headers=headers,
        )
        assert login.status_code == 403, (headers, login.text)
        assert login.json()["code"] == "ORIGIN_REJECTED"


# ---------------------------------------------------------------------------
# Web Cookie 回归：原来源仍正常，写操作仍要求 CSRF
# ---------------------------------------------------------------------------
def test_web_cookie_flow_still_works_and_requires_csrf(client, account):
    preflight = _preflight(client, f"{API}/auth/login", WEB_ORIGIN)
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == WEB_ORIGIN

    login = _login(client, origin=WEB_ORIGIN)
    assert login.status_code == 200, login.text
    body = login.json()
    # Web 登录绝不返回桌面 session_token。
    assert "session_token" not in body
    assert body["csrf_token"]
    _assert_exact_cors(login, WEB_ORIGIN)

    me = client.get(f"{API}/auth/me", headers={"Origin": WEB_ORIGIN})
    assert me.status_code == 200
    _assert_exact_cors(me, WEB_ORIGIN)

    # 无 CSRF 的写操作仍被拒绝，且不产生副作用。
    blocked = client.post(
        f"{API}/plans",
        json={"title": "无 CSRF 写入", "goal": ""},
        headers={"Origin": WEB_ORIGIN},
    )
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "CSRF_INVALID"

    allowed = client.post(
        f"{API}/plans",
        json={"title": "带 CSRF 写入", "goal": ""},
        headers={"Origin": WEB_ORIGIN, "X-CSRF-Token": body["csrf_token"]},
    )
    assert allowed.status_code == 200, allowed.text
