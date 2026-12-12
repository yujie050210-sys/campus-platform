"""WebSocket：同源 Cookie 鉴权、高水位补齐、事件广播、心跳与限流。

每个 worker 保留本地连接；Redis 传递提示，数据库事件负责权威补洞。

会话边界（B02-02）：
- 连接时用 ``validate_session_now`` 取当前 Actor，并要求学生角色（管理员不继承学生权限）；
- 运行期动作（ping、message.create、缓冲发送、广播）实时按 ``token_hash`` 校验；
  首同步逐页校验并仅在本次握手/页内复用快照，presence 每轮批量校验；
  失效即 4001，角色不再是学生即 4003；
- 每次受保护的 DB 访问都在 await 网络之前结束；连接生命周期内不缓存 Actor/ORM 对象，
  也不持有写事务；
- 定向收尾只发 ``{"type":"error"}`` 帧并立即关闭传输（即使失效由其它连接的广播发现、
  本连接协程仍阻塞在 receive），绝不夹带房间业务内容或 presence。
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import time
from uuid import uuid4
from dataclasses import dataclass, field
from datetime import datetime

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select
from starlette.websockets import WebSocketState

from app.auth import service as auth_service
from app.auth.service import Actor, origin_allowed, token_hash as hash_token, validate_session_now
from app.community import service as chat
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.db.models import ChatRoom, RoomEvent, User, UserSession

router = APIRouter()

CLOSE_SESSION = 4001
CLOSE_FORBIDDEN = 4003

# 定向收尾帧：只说明关闭原因，不含任何房间业务内容或 presence。
_SESSION_CLOSED = {"type": "error", "code": "UNAUTHORIZED", "message": "登录已失效，请重新登录"}
_ROLE_DENIED = {"type": "error", "code": "FORBIDDEN", "message": "当前账号不能使用学生交流室"}


@dataclass(eq=False)
class Connection:
    """按对象身份区分连接：同一用户可能有多个标签页，不能用字段值判等。"""

    websocket: WebSocket
    user_id: int
    session_id: int
    token_hash: str
    room_id: int
    syncing: bool = True
    buffer: list[dict] = field(default_factory=list)
    closed: bool = False
    close_code: int = 0
    last_sent_seq: int = 0
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    catchup_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    connection_id: str = field(default_factory=lambda: uuid4().hex)
    last_seen: float = field(default_factory=time.monotonic)
    school_id: int | None = None
    room_kind: str = "campus"
    loop: object = None
    pending_send: object = None


@dataclass(frozen=True)
class _SyncValidation:
    """只在当前握手/同步页内流转；不保存到 Connection 或运行期广播。"""

    actor: Actor
    expires_at: datetime


class Hub:
    def __init__(self) -> None:
        self.rooms: dict[int, set[Connection]] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self.presence_at: dict[int, float] = {}

    def register(self, connection: Connection) -> None:
        self.rooms.setdefault(connection.room_id, set()).add(connection)
        connection.loop = asyncio.get_running_loop()
        runtime = _runtimes.get(connection.loop)
        if runtime:
            runtime.subscribe_room(connection.room_id)
        _touch_presence(connection)

    def unregister(self, connection: Connection) -> None:
        self.rooms.get(connection.room_id, set()).discard(connection)
        connection.closed = True
        try:
            from app.core.redis_bus import get_bus
            get_bus().presence_leave(connection.room_id, f'{connection.user_id}:{connection.connection_id}')
        except Exception:
            pass
        if not self.rooms.get(connection.room_id):
            self.rooms.pop(connection.room_id, None)
            for runtime in list(_runtimes.values()):
                runtime.unsubscribe_room(connection.room_id)

    def online(self, room_id: int, valid_ids: set[int] | None = None) -> int:
        items = {c.user_id for c in self.rooms.get(room_id, set()) if not c.closed}
        if valid_ids is not None:
            items &= valid_ids
        try:
            from app.core.redis_bus import get_bus
            return get_bus().presence_count(room_id,chat.clock.now().timestamp())
        except Exception:
            return len(items)

    def drop_user(self, user_id: int) -> list[Connection]:
        targets = [
            c for connections in self.rooms.values() for c in connections if c.user_id == user_id and not c.closed
        ]
        for item in targets:
            item.closed = True
        return targets

    def snapshot(self, room_id: int) -> list[Connection]:
        return [c for c in self.rooms.get(room_id, set()) if not c.closed]


hub = Hub()
logger = logging.getLogger(__name__)
_ORIGIN = f'api-{os.getpid()}-{uuid4().hex}'
_runtimes = {}


def bus_ready():
    from app.core.redis_bus import get_bus, RedisBus
    try:
        bus=get_bus()
        return isinstance(bus,RedisBus) and bool(bus.ping() and bus.pubsub_healthy)
    except Exception:
        return False


def _room_kind(room_id):
    with SessionLocal() as db:
        return db.scalar(select(ChatRoom.room_kind).where(ChatRoom.id==room_id)) or 'campus'


def _event_for_viewer(room_id,seq,viewer_id):
    with SessionLocal() as db:
        event=db.scalar(select(RoomEvent).where(RoomEvent.room_id==room_id,RoomEvent.seq==seq))
        return chat.event_view(db,event,viewer_id) if event else None


def _sync_page(token,room_id,cursor,limit,high_water=None):
    with SessionLocal() as db:
        try:
            actor=validate_session_now(db,token)
            if actor.role!='student':
                raise AppError('FORBIDDEN','当前账号不能使用学生交流室',403)
            page=chat.list_events(actor,db,room_id,cursor,limit)
            if high_water is not None:
                page['items']=[e for e in page['items'] if e['seq']<=high_water]
                page['through_seq']=page['items'][-1]['seq'] if page['items'] else cursor
                session=db.get(UserSession,actor.session_id)
                page['_validated']=_SyncValidation(actor,session.expires_at)
            return page
        finally:
            db.rollback()


def _touch_presence(connection):
    from app.core.redis_bus import get_bus
    try:
        get_bus().presence_touch(connection.room_id,connection.connection_id,connection.user_id,chat.clock.now().timestamp())
    except Exception:
        pass


def presence_view(room_id,school_id,room_kind):
    from app.core.redis_bus import get_bus, RedisBus
    scope=None if room_kind.startswith('national') else (school_id or 3442)
    now=chat.clock.now().timestamp()
    try:
        bus=get_bus()
        online=bus.presence_count(room_id,now)
        focus=bus.focus_count(scope,now)
        degraded=not isinstance(bus,RedisBus) or not bus.pubsub_healthy
        if degraded: focus=None
    except Exception:
        online,focus,degraded=hub.online(room_id),None,True
    return {'online':online,'focus_online':focus,'focus_scope':'national' if scope is None else 'campus',
            'degraded':degraded,'server_time':chat.clock.now().isoformat()}


async def _catch_up(connection, through_seq=None):
    if connection.closed or connection.syncing: return
    async with connection.catchup_lock:
        if connection.closed or (through_seq is not None and through_seq <= connection.last_sent_seq): return
        try:
            page=await asyncio.to_thread(_sync_page,connection.token_hash,connection.room_id,connection.last_sent_seq,500)
            if page['has_more']:
                await _guarded_send(connection,{'type':'sync.resync_required','reason':'gap'})
                return
            for event in page['items']:
                if await _guarded_send(connection,{'type':'event','seq':event['seq'],'event':event},projected=True) is None: return
        except AppError:
            await _require(connection)


async def _revoke(payload,loop):
    async def apply(conn):
        reason=payload.get('reason','session')
        if reason=='restriction':
            try:
                await asyncio.wait_for(_guarded_send(conn,{'type':'error','code':'FORBIDDEN','message':'你已被限制在讨论室发言'}),2)
            except TimeoutError:
                await _refuse(conn,{'type':'error','code':'FORBIDDEN'},4003)
        elif reason=='school':
            if conn.room_kind in ('campus','campus_feed') and conn.school_id==payload.get('school_id'):
                await _refuse(conn,{'type':'error','code':'NOT_FOUND'},4004)
        else:
            await _refuse(conn,_SESSION_CLOSED,4001)
    tasks=[]
    for connections in list(hub.rooms.values()):
        for conn in list(connections):
            if conn.closed or conn.loop is not loop or conn.user_id!=payload.get('user_id'): continue
            if payload.get('session_id') is not None and conn.session_id!=payload['session_id']: continue
            tasks.append(apply(conn))
    if tasks:
        await asyncio.gather(*tasks,return_exceptions=True)


def _dispatch_revoke(payload):
    for loop in {c.loop for items in list(hub.rooms.values()) for c in list(items) if c.loop and not c.closed}:
        if loop.is_closed(): continue
        asyncio.run_coroutine_threadsafe(_revoke(payload,loop),loop)


def notify_room_event(room_id,seq,event_type,message_id):
    payload={'v':1,'room_id':room_id,'seq':seq,'event_type':event_type,'message_id':message_id,
             'origin':_ORIGIN,'ts':chat.clock.now().isoformat()}
    for runtime in list(_runtimes.values()):
        runtime.enqueue(payload)
    try:
        from app.core.redis_bus import get_bus
        get_bus().publish(f'community:room:{room_id}',payload)
    except Exception:
        logger.warning('community_event_publish_failed',exc_info=True)


class CommunityRuntime:
    """One event-loop consumer; Redis listener callbacks never access asyncio objects directly."""
    def __init__(self,loop):
        from app.core.redis_bus import get_bus
        self.loop=loop
        self.bus=get_bus()
        self.queue=asyncio.Queue(maxsize=1024)
        self.rooms=set()
        self.handler=self.receive
        self.tasks=[]
        self.last_presence={}

    def receive(self,raw):
        try:
            payload=json.loads(raw)
            if not isinstance(payload,dict) or payload.get('origin')==_ORIGIN: return
            if 'reason' in payload and 'user_id' in payload:
                if not self.loop.is_closed():
                    self.loop.call_soon_threadsafe(lambda:self.loop.create_task(_revoke(payload,self.loop)))
            else:
                self.enqueue(payload)
        except (ValueError,TypeError): pass

    def enqueue(self,payload):
        def put():
            try: self.queue.put_nowait(payload)
            except asyncio.QueueFull:
                for room_id in list(self.rooms):
                    for conn in hub.snapshot(room_id):
                        if conn.loop is self.loop:
                            self.loop.create_task(_refuse(conn,{'type':'sync.resync_required','reason':'backpressure'},1013))
        if not self.loop.is_closed(): self.loop.call_soon_threadsafe(put)

    def subscribe_room(self,room_id):
        if room_id not in self.rooms:
            self.rooms.add(room_id)
            self.bus.subscribe(f'community:room:{room_id}',self.handler)

    def unsubscribe_room(self,room_id):
        if room_id in self.rooms:
            self.rooms.remove(room_id)
            self.bus.unsubscribe(f'community:room:{room_id}',self.handler)

    async def consume(self):
        while True:
            payload=await self.queue.get()
            try:
                if 'reason' in payload and 'user_id' in payload:
                    await _revoke(payload,self.loop)
                    continue
                room_id=payload.get('room_id')
                for conn in hub.snapshot(room_id):
                    if conn.loop is not self.loop: continue
                    if conn.syncing:
                        conn.buffer.append({'type':'event','seq':payload['seq']})
                        if len(conn.buffer)>1000 or len(json.dumps(conn.buffer).encode())>2*1024*1024:
                            await _refuse(conn,{'type':'sync.resync_required','reason':'backpressure'},1013)
                    else:
                        await _catch_up(conn,payload.get('seq'))
            except Exception as exc:
                logger.error('community_consumer_failed type=%s',type(exc).__name__)

    async def reconcile(self):
        was_healthy=False
        elapsed=0
        while True:
            await asyncio.sleep(1)
            try:
                elapsed+=1
                if elapsed % 5 == 0:
                    for room_id in list(self.rooms):
                        await broadcast_presence(room_id)
                healthy=await asyncio.to_thread(bus_ready)
                if elapsed<settings.ws_reconcile_interval_seconds and (not healthy or was_healthy):
                    was_healthy=healthy
                    continue
                was_healthy=healthy
                elapsed=0
                peers=[conn for room_id in list(self.rooms) for conn in hub.snapshot(room_id) if conn.loop is self.loop]
                valid,water=await _validate_connections(peers)
                for conn in valid:
                    await _catch_up(conn,water.get(conn.room_id,0))
            except Exception as exc:
                logger.error('community_reconcile_failed type=%s',type(exc).__name__)


async def start_community_runtime():
    loop=asyncio.get_running_loop()
    if loop in _runtimes: return
    runtime=CommunityRuntime(loop)
    _runtimes[loop]=runtime
    runtime.bus.subscribe('community:revoke:user',runtime.handler)
    runtime.tasks=[asyncio.create_task(runtime.consume()),asyncio.create_task(runtime.reconcile())]


async def stop_community_runtime():
    runtime=_runtimes.pop(asyncio.get_running_loop(),None)
    if runtime is None: return
    runtime.bus.unsubscribe('community:revoke:user',runtime.handler)
    for room_id in list(runtime.rooms): runtime.unsubscribe_room(room_id)
    for task in runtime.tasks: task.cancel()
    await asyncio.gather(*runtime.tasks,return_exceptions=True)


def _current(token_hash_value: str) -> Actor:
    """短事务读当前会话身份；判定后立即结束事务再关 Session，不把锁带去 await。

    任何失效/禁用/不存在都抛 401。``rollback`` 是结束只读事务的显式手段：SQLite 下
    读事务会持有共享锁，若带到下一次 await 之后的写操作就可能互相等锁。
    """
    db = SessionLocal()
    try:
        actor = validate_session_now(db, token_hash_value)
        db.rollback()
        return actor
    finally:
        db.close()


def _stored_csrf(token_hash_value: str) -> str | None:
    db = SessionLocal()
    try:
        return db.scalar(select(UserSession.csrf_token).where(UserSession.token_hash == token_hash_value))
    finally:
        db.close()


def _student_or_none(token_hash_value: str) -> Actor | None:
    """同步返回当前学生 Actor；失效/非学生返回 None（调用方决定收尾方式）。"""
    try:
        actor = _current(token_hash_value)
    except AppError:
        return None
    return actor if actor.role == "student" else None


def _handshake_room_verdict(room_id: int, user_id: int, school_id: int | None) -> str:
    """握手房间/限制判定：短事务内读→判定→结束事务并关 Session，再返回判定结果。

    调用方随后在**不持有任何 DB 资源**的条件下 await 网络（冻结条款：每次短期 DB
    访问结束、释放 Session/事务后再 await 网络）。``rollback`` 显式结束只读事务，
    不把 SQLite 共享锁带去网络等待。返回 ``ok`` / ``room_unavailable`` / ``restricted``。
    """
    db = SessionLocal()
    try:
        room = db.get(ChatRoom, room_id)
        allowed = room is not None and room.is_open and (
            (room.room_kind in ("campus","campus_feed") and room.school_id == (school_id or 3442)) or
            (room.room_kind in ("national","national_feed") and room.school_id is None))
        if not allowed:
            verdict = "room_unavailable"
        elif chat.active_restriction(db, user_id) is not None:
            verdict = "restricted"
        else:
            verdict = "ok"
        db.rollback()
        return verdict
    finally:
        db.close()


def _room_allowed(room, school_id):
    return room is not None and room.is_open and (
        (room.room_kind in ('campus','campus_feed') and room.school_id==(school_id or 3442)) or
        (room.room_kind in ('national','national_feed') and room.school_id is None))


def _handshake(token, origin_valid, csrf, require_csrf, raw_room, raw_seq):
    """握手全部 DB 判定在同一短 Session；返回快照后才允许 await 网络。"""
    with SessionLocal() as db:
        try:
            actor=validate_session_now(db,token)
            if not origin_valid:
                return None,None,None,CLOSE_FORBIDDEN,None,None
            if require_csrf:
                stored=db.scalar(select(UserSession.csrf_token).where(UserSession.token_hash==token))
                if not csrf or not stored or not hmac.compare_digest(csrf,stored):
                    return None,None,None,CLOSE_FORBIDDEN,None,None
            if actor.role!='student':
                return None,None,None,CLOSE_FORBIDDEN,None,None
            try:
                room_id,last_seq=int(raw_room),int(raw_seq or 0)
            except ValueError:
                return None,None,None,4000,None,None
            room=db.get(ChatRoom,room_id)
            if not _room_allowed(room,actor.school_id):
                return None,None,None,4004,None,None
            if chat.active_restriction(db,actor.user_id) is not None:
                return None,None,None,'restricted',None,None
            session=db.get(UserSession,actor.session_id)
            return (actor,(room_id,last_seq),room.room_kind,None,room.last_seq or 0,
                    _SyncValidation(actor,session.expires_at))
        finally:
            db.rollback()


def _check_current(token,room_id):
    # Runtime validation uses the same fresh validate_session_now contract;
    # unlike the handshake, an existing mute remains a business-send denial.
    with SessionLocal() as db:
        try:
            actor=validate_session_now(db,token)
            if actor.role!='student': return actor,CLOSE_FORBIDDEN
            room=db.get(ChatRoom,room_id)
            return actor,None if _room_allowed(room,actor.school_id) else 4004
        finally:
            db.rollback()


def _batch_current(connections):
    """一个 Session、两条固定 SELECT；不按连接重开会话或放大 token×room。"""
    if not connections: return {},{}
    with SessionLocal() as db:
        try:
            rows=db.execute(select(UserSession,User).join(User,User.id==UserSession.user_id).where(
                UserSession.token_hash.in_({conn.token_hash for conn in connections}))).all()
            rooms={room.id:room for room in db.scalars(select(ChatRoom).where(
                ChatRoom.id.in_({conn.room_id for conn in connections}))).all()}
            sessions={session.token_hash:(session,user) for session,user in rows}
            now=chat.clock.now().replace(tzinfo=None)
            result={}
            for conn in connections:
                item=sessions.get(conn.token_hash)
                if item is None:
                    result[conn]=(None,CLOSE_SESSION,None)
                    continue
                session,user=item
                if session.revoked_at is not None or session.expires_at<=now or user.status!='active':
                    result[conn]=(None,CLOSE_SESSION,None)
                    continue
                actor=Actor(user.id,user.role,session.id,user.status,user.username,user.display_name,
                            user.department,user.grade,user.school_id)
                code=CLOSE_FORBIDDEN if actor.role!='student' else None
                if code is None and not _room_allowed(rooms.get(conn.room_id),actor.school_id): code=4004
                result[conn]=(actor,code,session.expires_at)
            return result,{key:room.last_seq for key,room in rooms.items()}
        finally:
            db.rollback()


async def _validate_connections(connections):
    verdicts,water=await asyncio.to_thread(_batch_current,connections)
    valid={}
    refused=[]
    for conn,(actor,code,expires_at) in verdicts.items():
        if conn.closed: continue
        if code is not None:
            payload=_SESSION_CLOSED if code==CLOSE_SESSION else _ROLE_DENIED if code==CLOSE_FORBIDDEN else {'type':'error','code':'NOT_FOUND'}
            refused.append(_refuse(conn,payload,code))
        else:
            valid[conn]=(actor,expires_at)
    if refused:
        await asyncio.gather(*refused)
    return valid,water


async def _refuse(connection: Connection, payload: dict, code: int) -> None:
    """定向收尾：只发一帧错误信封并立即关闭传输，不含业务内容/presence；幂等。

    失效可能由**其它**连接的广播发现，而本连接自己的协程仍阻塞在 ``receive_text``；
    若把 close 留给该协程的 ``_closing``，客户端不发送任何帧时传输会一直半开。
    因此这里标记 + 注销后直接完成错误帧与 close（恰好一次，由 ``closed`` 标记保证）；
    owner 协程随后醒来时 ``_closing`` 只做 hub/presence 清理，不再二次 close。
    """
    if connection.closed:
        return
    connection.closed = True
    connection.close_code = code
    hub.unregister(connection)
    pending=connection.pending_send
    if pending is not None and not pending.done():
        pending.cancel()
        await asyncio.gather(pending,return_exceptions=True)
    try:
        await asyncio.wait_for(connection.websocket.send_text(json.dumps(payload, ensure_ascii=False)), timeout=1)
    except Exception:  # noqa: BLE001
        pass
    try:
        await asyncio.wait_for(connection.websocket.close(code=code), timeout=1)
    except Exception:  # noqa: BLE001
        pass


def _close_payload_and_code(actor: Actor | None) -> tuple[dict, int]:
    return (_SESSION_CLOSED, CLOSE_SESSION) if actor is None else (_ROLE_DENIED, CLOSE_FORBIDDEN)


def _is_closed(connection: Connection) -> bool:
    return connection.closed or connection.websocket.application_state != WebSocketState.CONNECTED


async def _require(current: Connection) -> Actor | None:
    """按当前会话判定；失败已把连接定向收尾，返回 None 让调用方停止。"""
    try:
        actor,code = await asyncio.to_thread(_check_current,current.token_hash,current.room_id)
    except AppError:
        await _refuse(current, _SESSION_CLOSED, CLOSE_SESSION)
        return None
    if code == CLOSE_FORBIDDEN:
        await _refuse(current, _ROLE_DENIED, CLOSE_FORBIDDEN)
        return None
    if code == 4004:
        await _refuse(current,{"type":"error","code":"NOT_FOUND"},4004)
        return None
    return actor


async def _guarded_send(connection: Connection, payload: dict, *, projected=False, validated=None) -> Actor | None:
    """锁内校验后发送；异步加载事件后复验，可信同步投影不重复读取。

    presence 可复用本轮局部批校验；首同步帧可复用当前握手/页的校验，
    均在锁内核对关闭状态和到期时刻。运行期业务帧仍取当前会话。
    """
    actor=None
    try:
        async with connection.send_lock:
            if _is_closed(connection): return None
            sync_proof=isinstance(validated,_SyncValidation) and (
                payload.get('type') in {'sync.begin','sync.end','presence'} or
                (payload.get('type')=='event' and projected))
            if sync_proof or (payload.get('type')=='presence' and validated is not None):
                actor,expires_at=(validated.actor,validated.expires_at) if sync_proof else validated
                now=(auth_service.clock if sync_proof else chat.clock).now().replace(tzinfo=None)
                if expires_at<=now:
                    await _refuse(connection,_SESSION_CLOSED,CLOSE_SESSION)
                    return None
            else:
                actor=await _require(connection)
            if actor is None or _is_closed(connection): return None
            seq=payload.get("seq",payload.get("event",{}).get("seq",0) if isinstance(payload.get("event"),dict) else 0)
            if payload.get("type")=="event":
                if seq <= connection.last_sent_seq: return actor
                if not projected:
                    event=await asyncio.to_thread(_event_for_viewer,connection.room_id,seq,actor.user_id)
                    if event is None: return actor
                    payload={"type":"event","seq":seq,"event":event}
                    # Event loading yielded to revocation; repeat the fresh check.
                    if await _require(connection) is None: return None
            if _is_closed(connection): return None
            pending=asyncio.create_task(connection.websocket.send_text(json.dumps(payload,ensure_ascii=False)))
            connection.pending_send=pending
            try:
                await asyncio.wait_for(pending,timeout=5)
            except asyncio.CancelledError:
                if connection.closed: return None
                raise
            finally:
                if connection.pending_send is pending: connection.pending_send=None
            if payload.get("type")=="event": connection.last_sent_seq=max(connection.last_sent_seq,seq)
    except TimeoutError:
        await _closing(connection,1013,connection.room_id)
        return None
    except WebSocketDisconnect:
        hub.unregister(connection)
        return None
    except Exception as exc:
        if not isinstance(exc,RuntimeError) or not _is_closed(connection):
            logger.error('community_send_failed type=%s',type(exc).__name__)
        hub.unregister(connection)
        return None
    return actor


async def _safe_presence(room_id: int) -> None:
    """收尾用的 presence 广播：任何异常都不允许打断连接清理与 close。

    客户端已断开时，对残留连接写 presence 会抛错；收尾阶段只做尽力而为。
    """
    try:
        await broadcast_presence(room_id)
    except Exception:  # noqa: BLE001 - 收尾阶段尽力而为
        pass


async def _closing(connection: Connection, code: int, room_id: int) -> None:
    """单点收尾：注销 → 尽力广播在线人数 → 必要时恰好一次 close；绝不再读帧。

    ``_refuse`` 可能已经发过错误信封并关闭传输（记下关闭码）；这里沿用该码，
    且只在传输仍 CONNECTED 时才 close，避免向已关闭连接二次写帧。
    失败/断连路径用 ``code``（默认正常关闭 1000）。
    """
    if connection.closed and connection.close_code:
        code = connection.close_code
    connection.closed = True
    hub.unregister(connection)
    await _safe_presence(room_id)
    if connection.websocket.application_state == WebSocketState.CONNECTED:
        try:
            await connection.websocket.close(code=code)
        except Exception:  # noqa: BLE001
            pass


async def broadcast(room_id: int, payload: dict, exclude: Connection | None = None) -> None:
    """推送业务事件；同步中的连接先进缓冲，失效/非学生连接被定向收尾且不收业务内容。"""
    for connection in hub.snapshot(room_id):
        if connection is exclude:
            continue
        if connection.syncing:
            if await _require(connection) is None:
                continue
            connection.buffer.append(payload)
            if len(connection.buffer)>1000 or sum(len(json.dumps(x,ensure_ascii=False).encode()) for x in connection.buffer)>2*1024*1024:
                await _refuse(connection,{"type":"sync.resync_required","reason":"backpressure"},1013)
            continue
        if payload.get('type') == 'event':
            await _catch_up(connection,payload.get('seq'))
        else:
            await _guarded_send(connection, payload)


async def _join_presence(connection, *, validated=None):
    """Join only requires a first frame for this connection, not a room-wide sweep."""
    payload={'type':'presence',**await asyncio.to_thread(presence_view,connection.room_id,
                        connection.school_id,connection.room_kind)}
    await _guarded_send(connection,payload,validated=validated)


async def broadcast_presence(room_id: int, *, force=False) -> None:
    """在线人数只统计当前会话仍有效的学生；失效连接不计数、不收帧。"""
    now=time.monotonic()
    if not force and now-hub.presence_at.get(room_id,0)<5:
        return
    hub.presence_at[room_id]=now
    try:
        counted,_=await _validate_connections(hub.snapshot(room_id))
        first=next(iter(counted),None)
        payload={"type":"presence",**await asyncio.to_thread(presence_view,room_id,first.school_id if first else None,
                        first.room_kind if first else "campus")}
        await asyncio.gather(*(_guarded_send(connection,payload,validated=proof)
            for connection,proof in counted.items() if not connection.syncing))
    except Exception as exc:
        logger.error('community_presence_failed type=%s',type(exc).__name__)
        raise


def close_user_connections(user_id: int, *, reason="session", school_id=None, session_id=None) -> None:
    payload={"v":1,"user_id":user_id,"reason":reason,"school_id":school_id,"session_id":session_id,"origin":_ORIGIN}
    _dispatch_revoke(payload)
    try:
        from app.core.redis_bus import get_bus
        get_bus().publish("community:revoke:user",payload)
    except Exception:
        logger.warning("community_revoke_publish_failed",exc_info=True)


def _accept_message(
    connection: Connection, data: dict, client_id: str
) -> tuple[dict | None, dict | None, dict | None] | None:
    """在短事务内重查当前会话并落库；返回 (envelope, ack, error)。

    返回 None 表示会话/角色已失效（由调用方定向收尾）。业务拒绝（限流、空消息等）
    返回 (None, None, error)，由调用方回错并按需关闭。
    """
    db = SessionLocal()
    try:
        current = validate_session_now(db, connection.token_hash)
        if current.role != "student":
            return None, None, {"type": "error", "code": "FORBIDDEN", "client_message_id": client_id}
        try:
            view, replayed = chat.persist_message(
                current, db, connection.room_id, data.get("text", ""), data.get("reply_to"), client_id
            )
        except AppError as exc:
            return None, None, {"type": "error", "code": exc.code, "message": exc.message, "client_message_id": client_id}
        event = db.scalar(
            select(RoomEvent)
            .where(RoomEvent.room_id == connection.room_id, RoomEvent.message_id == view["id"])
            .order_by(RoomEvent.seq.desc())
        )
        envelope = {"type": "event", "seq": event.seq if event else 0, "event": chat.event_view(db, event, current.user_id) if event else None}
        ack = {"type": "message.ack", "client_message_id": client_id, "message": view, "replayed": replayed}
        # 视图已物化成 dict：显式结束只读事务，避免在后续 await 期间继续占锁。
        db.rollback()
        return envelope, ack, None
    except AppError:
        return None
    finally:
        db.close()


def _origin_ok(websocket: WebSocket) -> bool:
    """Origin 头列表必须恰好一个且严格合法；重复/多值一律拒绝。"""
    origins = websocket.headers.getlist("origin")
    if len(origins) != 1:
        return False
    return origin_allowed(
        origins[0],
        websocket.headers.get("host"),
        websocket.url.scheme,
    )


def _nonbrowser_csrf_ok(websocket: WebSocket, token_hash_value: str) -> bool:
    """无 Origin 的显式非浏览器客户端：必须携带与该会话匹配的 CSRF 头。"""
    header = websocket.headers.get("x-csrf-token", "")
    stored = _stored_csrf(token_hash_value)
    return bool(header) and bool(stored) and hmac.compare_digest(header, stored)


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    accepted = False
    hub.loop = asyncio.get_running_loop()
    origins = websocket.headers.getlist("origin")

    raw = websocket.cookies.get(settings.session_cookie)
    first_frame = not raw
    if not raw:
        await websocket.accept()
        accepted = True
        try:
            frame = await asyncio.wait_for(websocket.receive_text(), timeout=5)
            if len(frame.encode("utf-8")) > 8192:
                await websocket.close(code=1009)
                return
            data = json.loads(frame)
            if not isinstance(data, dict) or data.get("type") != "auth":
                raise ValueError("auth frame required")
            raw = data.get("token")
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("token required")
        except (ValueError, TimeoutError, WebSocketDisconnect):
            await websocket.close(code=CLOSE_SESSION)
            return
    token_hash_value = hash_token(raw)

    # 任何"带 Origin"的请求（含重复/多值）都必须恰好一个合法来源放行；
    # 只有完全无 Origin 的显式非浏览器客户端才走 CSRF 头契约。
    try:
        actor,query,room_kind,verdict,high_water,validated=await asyncio.to_thread(_handshake,token_hash_value,
            not origins or _origin_ok(websocket),websocket.headers.get('x-csrf-token',''),
            not origins and not first_frame,websocket.query_params.get('room_id','1'),
            websocket.query_params.get('last_event_seq','0'))
    except AppError:
        await websocket.close(code=CLOSE_SESSION)
        return
    except Exception as exc:
        logger.error('community_handshake_failed type=%s',type(exc).__name__)
        raise
    if verdict == "restricted":
        # ASGI 协议：accept 之前只允许 accept/close，直接 send_text 会抛 RuntimeError
        # （已真实复现：客户端收不到 RESTRICTED 帧也收不到 4003）。此处已通过认证/
        # Origin/CSRF/学生角色检查，accept 后不注册 hub、不发任何业务内容或 presence，
        # 只发限制信封并立即关闭 4003，安全与关闭语义不变。
        if not accepted:
            await websocket.accept()
        await websocket.send_text(
            json.dumps({"type": "error", "code": "RESTRICTED", "message": "你已被限制发言"}, ensure_ascii=False)
        )
        await websocket.close(CLOSE_FORBIDDEN)
        return
    if verdict is not None:
        await websocket.close(code=verdict)
        return
    room_id,last_seq=query

    if not accepted:
        await websocket.accept()
    connection = Connection(
        websocket=websocket,
        user_id=actor.user_id,
        session_id=actor.session_id,
        token_hash=token_hash_value,
        room_id=room_id,
    )
    if sum(len(items) for items in hub.rooms.values()) >= 500:
        await websocket.close(code=1013)
        return
    connection.school_id=actor.school_id or 3442
    connection.room_kind=room_kind
    hub.register(connection)

    try:
        raw_cursor=max(0,last_seq)
        clamped=raw_cursor>high_water
        cursor=0 if clamped else raw_cursor
        connection.last_sent_seq=cursor
        if await _guarded_send(connection,{"type":"sync.begin","protocol":1,"room_id":room_id,
            "high_water":high_water,"cursor_clamped":clamped,"degraded":not await asyncio.to_thread(bus_ready)},validated=validated) is None:
            return
        for _ in range(20):
            page=await asyncio.to_thread(_sync_page,connection.token_hash,room_id,cursor,500,high_water)
            validated=page['_validated']
            for event in page["items"]:
                if await _guarded_send(connection,{"type":"event","seq":event["seq"],"event":event},projected=True,validated=validated) is None:
                    return
            cursor=page["through_seq"]
            if not page["items"] or cursor>=high_water: break
        has_more=cursor<high_water
        if await _guarded_send(connection,{"type":"sync.end","through_seq":cursor,"has_more":has_more},validated=validated) is None:
            return
        connection.syncing=False
        if not has_more:
            for item in sorted(connection.buffer,key=lambda x:x.get("seq",0)):
                if item.get("seq",0)>cursor:
                    await _guarded_send(connection,item)
        connection.buffer.clear()
        await _join_presence(connection,validated=validated)
        hub.presence_at.setdefault(room_id,time.monotonic())
        await broadcast_presence(room_id)
    except AppError as exc:
        code=CLOSE_FORBIDDEN if exc.code=='FORBIDDEN' else 4004 if exc.code=='NOT_FOUND' else CLOSE_SESSION
        payload=_ROLE_DENIED if code==CLOSE_FORBIDDEN else {'type':'error','code':'NOT_FOUND'} if code==4004 else _SESSION_CLOSED
        await _refuse(connection,payload,code)
        return
    except BaseException as exc:
        if isinstance(exc,Exception): logger.error('community_sync_failed type=%s',type(exc).__name__)
        await _closing(connection,1000,room_id)
        raise
    finally:
        if connection.closed:
            await _closing(connection,connection.close_code or 1000,room_id)

    try:
        while not connection.closed:
            try:
                raw_frame = await asyncio.wait_for(websocket.receive_text(),timeout=25)
            except TimeoutError:
                if time.monotonic()-connection.last_seen>=90:
                    await _closing(connection,1001,room_id)
                    break
                if await _guarded_send(connection,{"type":"ping"}) is None: break
                continue
            connection.last_seen=time.monotonic()
            if len(raw_frame.encode("utf-8"))>8192:
                await _closing(connection,1009,room_id)
                break
            _touch_presence(connection)
            try:
                data = json.loads(raw_frame)
            except json.JSONDecodeError:
                if await _guarded_send(connection, {"type": "error", "code": "BAD_JSON"}) is None:
                    break
                continue

            if not isinstance(data,dict):
                await _guarded_send(connection,{"type":"error","code":"BAD_JSON"})
                continue
            kind = data.get("type")
            if kind == "pong":
                if await _require(connection) is None: break
                continue
            if kind == "ping":
                pong = {"type": "pong", "server_time": chat.clock.now().isoformat()}
                if await _guarded_send(connection, pong) is None:
                    break
                continue
            if kind != "message.create":
                continue

            client_id = str(data.get("client_message_id") or "")[:64]
            if not client_id:
                if await _guarded_send(connection, {"type": "error", "code": "CLIENT_ID_REQUIRED"}) is None:
                    break
                continue

            outcome = await asyncio.to_thread(_accept_message, connection, data, client_id)
            if outcome is None:
                await _refuse(connection, _SESSION_CLOSED, CLOSE_SESSION)
                break
            envelope, ack, error = outcome
            if envelope is None:
                if await _guarded_send(connection, error) is None:
                    break
                continue

            await broadcast(room_id, envelope, exclude=connection)
            # 广播可能已经因会话失效把本连接定向收尾：之后绝不再补 event/ack。
            if connection.closed:
                break
            await _catch_up(connection,envelope.get('seq'))
            if connection.closed: break
            if await _guarded_send(connection, ack) is None:
                break
    except WebSocketDisconnect:
        pass
    except RuntimeError as exc:
        # A concurrent revoke can close ASGI between the loop guard and receive.
        if not _is_closed(connection):
            logger.error('community_receive_failed type=%s',type(exc).__name__)
            raise
    except Exception as exc:
        logger.error('community_receive_failed type=%s',type(exc).__name__)
        raise
    finally:
        await _closing(connection, 1000, room_id)
