"""WebSocket：同源 Cookie 鉴权、高水位补齐、事件广播、心跳与限流。

首版只部署一个 API 进程，连接表保存在进程内（与实施计划一致）。
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select

from app.auth.service import origin_allowed, resolve_session
from app.community import service as chat
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.db.models import ChatRoom, RoomEvent, UserSession

router = APIRouter()


@dataclass(eq=False)
class Connection:
    """按对象身份区分连接：同一用户可能有多个标签页，不能用字段值判等。"""

    websocket: WebSocket
    user_id: int
    session_id: int
    room_id: int
    syncing: bool = True
    buffer: list[dict] = field(default_factory=list)
    closed: bool = False


class Hub:
    def __init__(self) -> None:
        self.rooms: dict[int, set[Connection]] = {}
        self.loop: asyncio.AbstractEventLoop | None = None

    def register(self, connection: Connection) -> None:
        self.rooms.setdefault(connection.room_id, set()).add(connection)

    def unregister(self, connection: Connection) -> None:
        self.rooms.get(connection.room_id, set()).discard(connection)
        connection.closed = True

    def online(self, room_id: int) -> int:
        return len({c.user_id for c in self.rooms.get(room_id, set()) if not c.closed})

    def drop_user(self, user_id: int) -> list[Connection]:
        targets = [
            c for connections in self.rooms.values() for c in connections if c.user_id == user_id and not c.closed
        ]
        for item in targets:
            item.closed = True
        return targets


hub = Hub()


async def broadcast(room_id: int, payload: dict, exclude: Connection | None = None) -> None:
    dead: list[Connection] = []
    for connection in list(hub.rooms.get(room_id, set())):
        if connection is exclude or connection.closed:
            continue
        if connection.syncing:
            connection.buffer.append(payload)
            continue
        try:
            await connection.websocket.send_text(json.dumps(payload, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            dead.append(connection)
    for connection in dead:
        hub.unregister(connection)
    await broadcast_presence(room_id)


async def broadcast_presence(room_id: int) -> None:
    payload = {"type": "presence", "online": hub.online(room_id), "server_time": chat.clock.now().isoformat()}
    for connection in list(hub.rooms.get(room_id, set())):
        if connection.closed:
            continue
        if connection.syncing:
            continue
        try:
            await connection.websocket.send_text(json.dumps(payload, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            hub.unregister(connection)


def close_user_connections(user_id: int) -> None:
    targets = hub.drop_user(user_id)
    if not targets:
        return
    loop = hub.loop
    if loop is None or loop.is_closed():
        return

    async def _close() -> None:
        for connection in targets:
            try:
                await connection.websocket.close(code=4001, reason="session revoked")
            except Exception:  # noqa: BLE001
                pass
            hub.unregister(connection)

    try:
        asyncio.run_coroutine_threadsafe(_close(), loop)
    except RuntimeError:
        pass


def _auth(websocket: WebSocket):
    db = SessionLocal()
    try:
        user, session = resolve_session(db, websocket.cookies.get(settings.session_cookie))
        return db, user, session
    except AppError:
        db.close()
        raise


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    hub.loop = asyncio.get_running_loop()
    origin = websocket.headers.get("origin")
    if not origin_allowed(origin, websocket.headers.get("host")):
        await websocket.close(code=4003)
        return

    try:
        db, user, session = _auth(websocket)
    except AppError:
        await websocket.close(code=4001)
        return

    try:
        room_id = int(websocket.query_params.get("room_id", "1"))
        last_seq = int(websocket.query_params.get("last_event_seq", "0") or 0)
    except ValueError:
        db.close()
        await websocket.close(code=4000)
        return

    room = db.get(ChatRoom, room_id)
    if room is None or not room.is_open:
        db.close()
        await websocket.close(code=4004)
        return
    if chat.active_restriction(db, user.id) is not None:
        await websocket.send_text(json.dumps({"type": "error", "code": "RESTRICTED", "message": "你已被限制发言"}, ensure_ascii=False))
        db.close()
        await websocket.close(code=4003)
        return

    await websocket.accept()
    connection = Connection(websocket=websocket, user_id=user.id, session_id=session.id, room_id=room_id)
    hub.register(connection)

    high_water = db.scalar(select(func.max(RoomEvent.seq)).where(RoomEvent.room_id == room_id)) or 0
    await websocket.send_text(
        json.dumps(
            {"type": "sync.begin", "protocol": 1, "high_water": high_water, "room_id": room_id},
            ensure_ascii=False,
        )
    )
    payload = chat.list_events(type("A", (), {"user_id": user.id})(), db, room_id, last_seq)  # type: ignore[arg-type]
    for event in payload["items"]:
        await websocket.send_text(json.dumps({"type": "event", "event": event}, ensure_ascii=False))
    through = payload["through_seq"]
    await websocket.send_text(json.dumps({"type": "sync.end", "through_seq": through}, ensure_ascii=False))

    connection.syncing = False
    seen: set[int] = set()
    for buffered in sorted(connection.buffer, key=lambda item: item.get("seq", 0)):
        seq = buffered.get("seq", 0)
        if seq <= through or seq in seen:
            continue
        seen.add(seq)
        await websocket.send_text(json.dumps(buffered, ensure_ascii=False))
    connection.buffer.clear()
    await broadcast_presence(room_id)

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_text(json.dumps({"type": "error", "code": "BAD_JSON"}, ensure_ascii=False))
                continue

            kind = data.get("type")
            if kind == "ping":
                await websocket.send_text(json.dumps({"type": "pong", "server_time": chat.clock.now().isoformat()}))
                continue
            if kind != "message.create":
                continue

            # 每次发送前重新校验会话有效性
            active = db.get(UserSession, session.id)
            if active is None or active.revoked_at is not None:
                await websocket.send_text(json.dumps({"type": "error", "code": "UNAUTHORIZED"}, ensure_ascii=False))
                await websocket.close(code=4001)
                break

            actor = type(
                "A",
                (),
                {
                    "user_id": user.id,
                    "role": user.role,
                    "session_id": session.id,
                    "status": user.status,
                    "username": user.username,
                    "display_name": user.display_name,
                    "department": user.department,
                    "grade": user.grade,
                },
            )()
            client_id = str(data.get("client_message_id") or "")[:64]
            if not client_id:
                await websocket.send_text(json.dumps({"type": "error", "code": "CLIENT_ID_REQUIRED"}, ensure_ascii=False))
                continue
            try:
                view, replayed = chat.persist_message(
                    actor, db, room_id, data.get("text", ""), data.get("reply_to"), client_id
                )
            except AppError as exc:
                await websocket.send_text(
                    json.dumps(
                        {"type": "error", "code": exc.code, "message": exc.message, "client_message_id": client_id},
                        ensure_ascii=False,
                    )
                )
                if exc.code == "FORBIDDEN":
                    await websocket.close(code=4003)
                    break
                continue

            event = db.scalar(
                select(RoomEvent)
                .where(RoomEvent.room_id == room_id, RoomEvent.message_id == view["id"])
                .order_by(RoomEvent.seq.desc())
            )
            envelope = {
                "type": "event",
                "seq": event.seq if event else 0,
                "event": chat.event_view(db, event) if event else None,
            }
            await broadcast(room_id, envelope, exclude=connection)
            await websocket.send_text(json.dumps(envelope, ensure_ascii=False))
            await websocket.send_text(
                json.dumps(
                    {"type": "message.ack", "client_message_id": client_id, "message": view, "replayed": replayed},
                    ensure_ascii=False,
                )
            )
    except WebSocketDisconnect:
        pass
    finally:
        hub.unregister(connection)
        db.close()
        await broadcast_presence(room_id)
