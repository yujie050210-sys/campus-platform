#!/usr/bin/env python3
"""Standard-library, loopback-only RFC6455 probe for the campus WS contract.

Bearer credentials are read from an explicitly named environment variable and
sent only in the first JSON auth frame (HTTP compensation uses Authorization).
Evidence contains protocol metadata/counts, never tokens or business payloads.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import select
import socket
import ssl
import struct
import sys
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class ProbeError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class Closed(ProbeError):
    def __init__(self, code: int):
        self.close_code = code
        super().__init__(f"WS_CLOSED_{code}")


def safe_code(value):
    value = str(value)
    return value if re.fullmatch(r"[A-Z0-9_]{1,80}", value) else "UNKNOWN_SERVER_CODE"


def local_url(url: str, *, websocket: bool = False):
    """Reject cloud targets, URL credentials, fragments, and secret query keys."""
    try:
        parts = urlsplit(url)
        expected = {"ws", "wss"} if websocket else {"http", "https"}
        if parts.scheme not in expected or not parts.hostname or parts.username or parts.password or parts.fragment:
            raise ValueError()
        host = parts.hostname.lower()
        if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
            raise ValueError()
        addresses = socket.getaddrinfo(host, parts.port or (443 if parts.scheme in {"https", "wss"} else 80), type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(row[4][0]).is_loopback for row in addresses):
            raise ValueError()
        query = parse_qs(parts.query, keep_blank_values=True)
        if websocket and set(query) - {"room_id", "last_event_seq"}:
            raise ValueError()
        if any(any(secret in key.lower() for secret in ("token", "key", "password", "secret", "authorization")) for key in query):
            raise ValueError()
        return parts
    except (ValueError, OSError):
        raise ProbeError("LOCAL_URL_REQUIRED_NO_URL_CREDENTIALS") from None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        raise ProbeError("HTTP_REDIRECT_REJECTED")


def http_request(base_url: str, path: str, token: str = "", *, method="GET", payload=None,
                 body: bytes | None = None, content_type="application/json", timeout=10):
    base = local_url(base_url)
    if not path.startswith("/") or path.startswith("//"):
        raise ProbeError("INVALID_LOCAL_PATH")
    url = urlunsplit((base.scheme, base.netloc, path.split("?", 1)[0], path.partition("?")[2], ""))
    local_url(url)
    headers = {"Accept": "application/json", "User-Agent": "m4b3-local-synthetic-probe/1"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if body is not None:
        headers["Content-Type"] = content_type
    request = Request(url, data=body, headers=headers, method=method)
    started = time.perf_counter()
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(16 * 1024 * 1024 + 1)
            status = response.status
    except HTTPError as error:
        status = error.code
        raw = error.read(16384)
        error.close()
    if len(raw) > 16 * 1024 * 1024:
        raise ProbeError("HTTP_RESPONSE_TOO_LARGE")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        value = None
    return status, value, round((time.perf_counter() - started) * 1000, 3)


def http_base(ws_url: str) -> str:
    parts = local_url(ws_url, websocket=True)
    return urlunsplit(("https" if parts.scheme == "wss" else "http", parts.netloc, "", "", ""))


def room_url(ws_url: str, token: str, timeout: float, *, cursor: int | None = None) -> tuple[str, int]:
    parts = local_url(ws_url, websocket=True)
    if parts.path != "/ws":
        raise ProbeError("WS_PATH_MUST_BE_SLASH_WS")
    query = parse_qs(parts.query)
    if any(len(values) != 1 for values in query.values()):
        raise ProbeError("DUPLICATE_WS_PARAMETER")
    try:
        room_id = int(query["room_id"][0]) if "room_id" in query else None
        last = int(query.get("last_event_seq", ["0"])[0]) if cursor is None else cursor
        if (room_id is not None and room_id < 1) or last < 0:
            raise ValueError()
    except (ValueError, TypeError):
        raise ProbeError("INVALID_ROOM_OR_CURSOR") from None
    if room_id is None:
        status, result, _ = http_request(http_base(ws_url), "/api/v1/rooms", token, timeout=timeout)
        if status != 200 or not isinstance(result, dict) or not isinstance(result.get("items"), list):
            raise ProbeError(f"ROOM_DISCOVERY_HTTP_{status}")
        rooms = [row for row in result["items"] if row.get("is_open") and row.get("room_kind") in {"campus", "national"}]
        if not rooms:
            raise ProbeError("NO_ACCESSIBLE_NON_FEED_ROOM")
        room_id = int(rooms[0]["id"])
    return urlunsplit((parts.scheme, parts.netloc, "/ws", urlencode({"room_id": room_id, "last_event_seq": last}), "")), room_id


class WebSocket:
    def __init__(self, url: str, token: str, timeout=10):
        parts = local_url(url, websocket=True)
        self.timeout = timeout
        self.buffer = bytearray()
        self.fragments = bytearray()
        self.fragmented = False
        self.sock = socket.create_connection((parts.hostname, parts.port or (443 if parts.scheme == "wss" else 80)), timeout)
        try:
            if parts.scheme == "wss":
                self.sock = ssl.create_default_context().wrap_socket(self.sock, server_hostname=parts.hostname)
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            path = parts.path + ("?" + parts.query if parts.query else "")
            request = (f"GET {path} HTTP/1.1\r\nHost: {parts.netloc}\r\nUpgrade: websocket\r\n"
                       f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
            self.sock.sendall(request.encode("ascii"))
            while b"\r\n\r\n" not in self.buffer:
                chunk = self.sock.recv(4096)
                if not chunk:
                    raise ProbeError("WS_HANDSHAKE_EOF")
                self.buffer.extend(chunk)
                if len(self.buffer) > 32768:
                    raise ProbeError("WS_HANDSHAKE_TOO_LARGE")
            raw, remaining = bytes(self.buffer).split(b"\r\n\r\n", 1)
            self.buffer = bytearray(remaining)
            lines = raw.decode("iso-8859-1").split("\r\n")
            if len(lines[0].split()) < 2 or lines[0].split()[1] != "101":
                raise ProbeError("WS_UPGRADE_REJECTED")
            headers = {}
            for line in lines[1:]:
                name, sep, value = line.partition(":")
                if not sep or name.lower() in headers:
                    raise ProbeError("WS_BAD_HANDSHAKE_HEADERS")
                headers[name.lower()] = value.strip()
            accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()).decode("ascii")
            if (headers.get("sec-websocket-accept") != accept or headers.get("upgrade", "").lower() != "websocket"
                    or "upgrade" not in {word.strip().lower() for word in headers.get("connection", "").split(",")}
                    or "sec-websocket-extensions" in headers):
                raise ProbeError("WS_BAD_HANDSHAKE_ACCEPT")
            self.send_json({"type": "auth", "token": token})
        except BaseException:
            self.sock.close()
            raise

    def _exact(self, count: int) -> bytes:
        while len(self.buffer) < count:
            block = self.sock.recv(max(4096, count - len(self.buffer)))
            if not block:
                raise Closed(1006)
            self.buffer.extend(block)
        result = bytes(self.buffer[:count])
        del self.buffer[:count]
        return result

    def send(self, payload: bytes, opcode=1):
        if len(payload) > 8192 or (opcode >= 8 and len(payload) > 125):
            raise ProbeError("CLIENT_FRAME_TOO_LARGE")
        mask = os.urandom(4)
        size = len(payload)
        header = bytes([0x80 | opcode, 0x80 | size]) if size < 126 else bytes([0x80 | opcode, 0xFE]) + struct.pack("!H", size)
        self.sock.sendall(header + mask + bytes(value ^ mask[index % 4] for index, value in enumerate(payload)))

    def send_json(self, payload):
        self.send(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))

    def readable(self, timeout):
        pending = getattr(self.sock, "pending", lambda: 0)()
        return bool(self.buffer or pending or select.select([self.sock], [], [], timeout)[0])

    def _frame(self):
        """Remove bytes only once the entire frame is buffered (timeout-safe)."""
        while True:
            if len(self.buffer) >= 2:
                first, second = self.buffer[:2]
                length, offset = second & 127, 2
                if length == 126:
                    if len(self.buffer) < 4:
                        length = None
                    else:
                        length, offset = struct.unpack("!H", self.buffer[2:4])[0], 4
                elif length == 127:
                    if len(self.buffer) < 10:
                        length = None
                    else:
                        length, offset = struct.unpack("!Q", self.buffer[2:10])[0], 10
                if length is not None:
                    if length > 2 * 1024 * 1024:
                        raise ProbeError("SERVER_FRAME_TOO_LARGE")
                    if len(self.buffer) >= offset + length:
                        data = bytes(self.buffer[offset:offset + length])
                        del self.buffer[:offset + length]
                        return first, second, data
            block = self.sock.recv(65536)
            if not block:
                raise Closed(1006)
            self.buffer.extend(block)

    def receive_json(self, timeout=None):
        if not hasattr(self, "fragments"):
            self.fragments, self.fragmented = bytearray(), False
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while True:
            self.sock.settimeout(max(0.001, deadline - time.monotonic()))
            first, second, data = self._frame()
            fin, opcode = bool(first & 0x80), first & 15
            if first & 0x70 or second & 0x80:
                raise ProbeError("INVALID_SERVER_FRAME")
            size = len(data)
            if len(self.fragments) + size > 2 * 1024 * 1024:
                raise ProbeError("SERVER_FRAME_TOO_LARGE")
            if opcode >= 8 and (not fin or size > 125):
                raise ProbeError("INVALID_CONTROL_FRAME")
            if opcode == 8:
                raise Closed(struct.unpack("!H", data[:2])[0] if len(data) >= 2 else 1000)
            if opcode == 9:
                self.send(data, 10)
                continue
            if opcode == 10:
                continue
            if opcode == 1 and not self.fragmented:
                self.fragmented = True
            elif opcode != 0 or not self.fragmented:
                raise ProbeError("UNEXPECTED_FRAME_OPCODE")
            self.fragments.extend(data)
            if fin:
                try:
                    value = json.loads(self.fragments.decode("utf-8"))
                except (ValueError, UnicodeError):
                    raise ProbeError("INVALID_SERVER_JSON") from None
                self.fragments.clear()
                self.fragmented = False
                if not isinstance(value, dict) or not isinstance(value.get("type"), str):
                    raise ProbeError("INVALID_PROTOCOL_ENVELOPE")
                return value

    def close(self):
        try:
            self.send(struct.pack("!H", 1000), 8)
        except OSError:
            pass
        finally:
            self.sock.close()


def compensate(base_url, token, room_id, cursor, timeout, *, max_pages=100000):
    pages, count, had_more = 0, 0, False
    while pages < max_pages:
        status, result, _ = http_request(base_url, f"/api/v1/rooms/{room_id}/events?after_seq={cursor}&limit=500", token, timeout=timeout)
        if status != 200 or not isinstance(result, dict) or type(result.get("has_more")) is not bool or not isinstance(result.get("items"), list):
            raise ProbeError(f"EVENTS_HTTP_OR_SCHEMA_{status}")
        rows = result["items"]
        previous = cursor
        for item in rows:
            seq = item.get("seq")
            if type(seq) is not int or seq != cursor + 1:
                raise ProbeError("EVENT_SEQUENCE_GAP_OR_DUPLICATE")
            cursor = seq
        if result.get("through_seq") != cursor or (result["has_more"] and cursor == previous):
            raise ProbeError("INVALID_PAGINATION_WATERMARK")
        pages += 1
        count += len(rows)
        had_more |= result["has_more"]
        if not result["has_more"]:
            return {"cursor": cursor, "pages": pages, "events": count, "has_more_observed": had_more}
    raise ProbeError("PAGINATION_LIMIT_EXCEEDED")


def synchronize(ws, base_url, token, room_id, initial_cursor, timeout):
    deadline = time.monotonic() + timeout
    cursor, count, begin, end = initial_cursor, 0, None, None
    while time.monotonic() < deadline:
        event = ws.receive_json(max(0.001, deadline - time.monotonic()))
        kind = event["type"]
        if kind == "error":
            raise ProbeError("WS_PROTOCOL_ERROR_" + safe_code(event.get("code", "UNKNOWN")))
        if kind == "ping":
            ws.send_json({"type": "pong"})
        elif kind == "sync.begin":
            if begin is not None or event.get("protocol") != 1 or event.get("room_id") != room_id:
                raise ProbeError("INVALID_SYNC_BEGIN")
            begin = event
            if event.get("cursor_clamped"):
                cursor = 0
        elif kind == "event":
            seq = event.get("seq")
            if begin is None or type(seq) is not int or seq != cursor + 1:
                raise ProbeError("WS_SYNC_SEQUENCE_GAP")
            cursor, count = seq, count + 1
        elif kind == "sync.end":
            if begin is None or event.get("through_seq") != cursor or type(event.get("has_more")) is not bool:
                raise ProbeError("INVALID_SYNC_END")
            end = event
            break
    if end is None:
        raise ProbeError("SYNC_TIMEOUT")
    rest = {"events": 0, "pages": 0, "has_more_observed": False, "cursor": cursor}
    if end["has_more"]:
        rest = compensate(base_url, token, room_id, cursor, timeout)
        cursor = rest["cursor"]
    return {"cursor": cursor, "ws_events": count, "rest_events": rest["events"], "rest_pages": rest["pages"],
            "has_more_observed": bool(end["has_more"] or rest["has_more_observed"]),
            "cursor_clamped": bool(begin.get("cursor_clamped")), "degraded": begin.get("degraded"),
            "high_water": begin.get("high_water")}


def probe(url, token, timeout=10):
    actual, room_id = room_url(url, token, timeout)
    cursor = int(parse_qs(urlsplit(actual).query)["last_event_seq"][0])
    ws = WebSocket(actual, token, timeout)
    try:
        result = synchronize(ws, http_base(actual), token, room_id, cursor, timeout)
        ws.send_json({"type": "ping"})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            event = ws.receive_json(max(0.001, deadline - time.monotonic()))
            if event["type"] == "ping":
                ws.send_json({"type": "pong"})
            elif event["type"] == "error":
                raise ProbeError("WS_PROTOCOL_ERROR_" + safe_code(event.get("code", "UNKNOWN")))
            elif event["type"] == "pong":
                return {"status": "passed", "authenticated_pong": True, "room_id": room_id, **result}
        raise ProbeError("AUTHENTICATED_PONG_TIMEOUT")
    finally:
        ws.close()


def write_json(path, result):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="ws://127.0.0.1:8000/ws")
    parser.add_argument("--token-env", default="WS_TOKEN")
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    started = time.perf_counter()
    result = {"status": "blocked", "authenticated_pong": False}
    rc = 2
    try:
        if not 0 < args.timeout <= 600:
            raise ProbeError("TIMEOUT_OUT_OF_RANGE")
        local_url(args.url, websocket=True)
        token = os.environ.get(args.token_env, "").strip()
        if not token:
            raise ProbeError("TOKEN_ENV_MISSING")
        result = probe(args.url, token, args.timeout)
        rc = 0
    except ProbeError as error:
        result["code"] = error.code
    except (OSError, ValueError, TypeError):
        result.update(status="failed", code="NETWORK_OR_PROTOCOL_FAILURE")
        rc = 1
    result["elapsed_seconds"] = round(time.perf_counter() - started, 3)
    write_json(args.out, result)
    print(json.dumps(result, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
