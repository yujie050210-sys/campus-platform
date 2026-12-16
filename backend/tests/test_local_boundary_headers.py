"""Boundary-level rejections retain the local security response headers."""
import asyncio
import pytest

from app.auth.local_http import LocalBoundary


@pytest.mark.parametrize("headers,expected_status", [
    ([(b"host", b"localhost:8000")], 400),
    ([(b"host", b"127.0.0.1:8000"), (b"origin", b"https://evil.example")], 403),
])
def test_boundary_rejection_includes_nosniff_and_referrer_policy(headers, expected_status):
    messages = []

    async def app(scope, receive, send):
        raise AssertionError("rejected request must not reach the wrapped app")

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/v1/system/bootstrap",
        "raw_path": b"/api/v1/system/bootstrap",
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
    }
    asyncio.run(LocalBoundary(app, port=8000)(scope, receive, send))

    response = next(message for message in messages if message["type"] == "http.response.start")
    headers = {name.decode("latin-1").lower(): value.decode("latin-1")
               for name, value in response["headers"]}
    assert response["status"] == expected_status
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "no-referrer"
