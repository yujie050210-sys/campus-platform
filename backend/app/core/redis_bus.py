"""Redis 总线：PubSub + 固定窗口计数；无 REDIS_URL 内存实现。
M1-B1 建模块+Fake 单测；WS broadcast 切换与真 Redis 联调 M1-C。"""
from __future__ import annotations
import json, threading
from collections import OrderedDict
from app.core.config import settings


class MemoryBus:
    """进程内实现：publish 回调本进程订阅者；固定窗口用 OrderedDict[tuple, (start, count)]。
    语义与既有 LoginThrottle._buckets 逐字节等价（首命中开窗/追加不重置起点/
    过期即删/每次命中 move_to_end/容量满先清过期再淘汰最旧）。"""

    def __init__(self, capacity: int = 4096) -> None:
        self._lock = threading.Lock()
        self._subs: dict[str, list] = {}
        self._windows: OrderedDict[tuple, tuple[float, int]] = OrderedDict()
        self.capacity = capacity
        self._leases = {}
        self._revoked = {}
        self.pubsub_healthy = True

    def ping(self):
        return True

    def unsubscribe(self, channel, handler):
        with self._lock:
            handlers = self._subs.get(channel, [])
            if handler in handlers:
                handlers.remove(handler)
            if not handlers:
                self._subs.pop(channel, None)

    def chat_accept(self, user_id, room_id, now):
        key = ('chat', user_id, room_id)
        with self._lock:
            entry = self._windows.get(key)
            start, count = entry if entry and now-entry[0] < 10 else (now, 0)
            if count >= 5:
                return False
            self._windows[key] = (start, count+1)
            self._windows.move_to_end(key)
            self._cleanup_locked(now, 10)
            while len(self._windows) > self.capacity:
                self._windows.popitem(last=False)
            return True

    def reset_chat(self):
        with self._lock:
            for key in list(self._windows):
                if key[0] == 'chat':
                    del self._windows[key]

    def _touch(self, key, member, user_id, now, ttl):
        self._leases.setdefault(key, {})[member] = (user_id, now+ttl)

    def _count(self, key, now):
        entries = self._leases.get(key, {})
        for member, (_, expiry) in list(entries.items()):
            if expiry <= now:
                del entries[member]
        if not entries:
            self._leases.pop(key, None)
        return len({user for user, _ in entries.values()})

    def presence_touch(self, room_id, connection_id, user_id, now):
        with self._lock:
            self._count(('presence', room_id), now)
            self._touch(('presence', room_id), connection_id, user_id, now, 90)

    def presence_leave(self, room_id, connection_id):
        with self._lock:
            self._leases.get(('presence', room_id), {}).pop(connection_id.split(':',1)[-1], None)

    def presence_count(self, room_id, now):
        with self._lock:
            return self._count(('presence', room_id), now)

    def focus_touch(self, session_id, user_id, school_id, now):
        with self._lock:
            self._revoked = {k:v for k,v in self._revoked.items() if v > now}
            if self._revoked.get(session_id, 0) > now:
                return False
            for scope in (None, school_id):
                self._count(('focus', scope), now)
                self._touch(('focus', scope), session_id, user_id, now, 120)
            return True

    def focus_revoke(self, session_id, user_id, school_id, now):
        with self._lock:
            self._revoked[session_id] = now+5
            for scope in (None, school_id):
                self._leases.get(('focus', scope), {}).pop(session_id, None)

    def focus_count(self, school_id, now):
        with self._lock:
            return self._count(('focus', school_id), now)

    def publish(self, channel: str, payload: dict) -> int:
        data = json.dumps(payload, ensure_ascii=False)
        with self._lock:
            handlers = list(self._subs.get(channel, []))
        for handler in handlers:
            handler(data)
        return len(handlers)

    def subscribe(self, channel: str, handler) -> None:
        with self._lock:
            self._subs.setdefault(channel, []).append(handler)

    def window_blocked(self, key: tuple, *, limit: int, window_seconds: int, now: float) -> int:
        """只读判定；过期即删键（与既有 blocked_for 的 del 等价）。"""
        with self._lock:
            entry = self._windows.get(key)
            if entry is None:
                return 0
            started, count = entry
            if now - started >= window_seconds:
                del self._windows[key]
                return 0
            if count < limit:
                return 0
            return max(1, window_seconds - int(now - started))

    def window_consume(self, key: tuple, *, limit: int, window_seconds: int, now: float) -> int:
        """Atomically reserve one request; return zero or seconds until retry."""
        with self._lock:
            entry = self._windows.get(key)
            started, count = entry if entry and now - entry[0] < window_seconds else (now, 0)
            if count >= limit:
                return max(1, window_seconds - int(now - started))
            self._windows[key] = (started, count + 1)
            self._windows.move_to_end(key)
            if len(self._windows) > self.capacity:
                self._cleanup_locked(now, window_seconds)
                while len(self._windows) > self.capacity:
                    self._windows.popitem(last=False)
            return 0

    def window_hit(self, key: tuple, *, window_seconds: int, now: float) -> None:
        """记一次命中（首命中开窗/过期重开/追加计数/move_to_end/容量淘汰）。
        V2-1 修复：容量清理调 _cleanup_locked（无锁内部方法），绝不持锁再取锁。"""
        with self._lock:
            entry = self._windows.get(key)
            if entry is None or now - entry[0] >= window_seconds:
                self._windows[key] = (now, 1)
            else:
                self._windows[key] = (entry[0], entry[1] + 1)
            self._windows.move_to_end(key)
            if len(self._windows) > self.capacity:
                self._cleanup_locked(now, window_seconds)
                while len(self._windows) > self.capacity:
                    self._windows.popitem(last=False)

    def _cleanup_locked(self, now: float, window_seconds: int) -> None:
        """调用方已持锁；只清过期键。"""
        stale = [k for k, (s, _) in self._windows.items() if now - s >= window_seconds]
        for k in stale:
            del self._windows[k]

    def cleanup(self, now: float, *, window_seconds: int) -> None:
        with self._lock:
            self._cleanup_locked(now, window_seconds)

    def reset(self) -> None:
        with self._lock:
            self._windows.clear()

    def tracked_keys(self) -> int:
        with self._lock:
            return len(self._windows)


class RedisBus:
    """单 HASH 固定窗口；首命中设置 start/count 与 TTL，追加只递增 count。

    独立 namespace 隔离门面；命令序列非严格原子，异常由限流门面降级。
    本批使用 Fake 验证，不连接真实 Redis。
    """

    def __init__(self, client, ns: str) -> None:
        self._client = client
        self._ns = ns
        self._closed = threading.Event()
        self._subscriptions: list[tuple[object, threading.Thread]] = []
        self._handlers = {}
        self._sub_lock = threading.RLock()
        self._healthy = set()

    @property
    def pubsub_healthy(self):
        with self._sub_lock:
            return bool(self._handlers) and set(self._handlers) <= self._healthy

    def ping(self):
        return self._client.ping()

    def chat_accept(self, user_id, room_id, now):
        return bool(self._client.eval(CHAT_LUA, 1, f'rl:chat:{user_id}:{room_id}', now, 10, 5))

    def reset_chat(self):
        for name in self._client.scan_iter(match='rl:chat:*'):
            self._client.delete(name)

    def presence_touch(self, room_id, connection_id, user_id, now):
        return self._client.eval(LEASE_LUA,1,f'community:presence:room:{room_id}',now,90,f'{user_id}:{connection_id}')

    def presence_leave(self, room_id, connection_id):
        # connection_id includes its user prefix in the WS caller.
        key=f'community:presence:room:{room_id}'
        self._client.zrem(key,connection_id)

    def presence_count(self, room_id, now):
        return int(self._client.eval(COUNT_LUA,1,f'community:presence:room:{room_id}',now))

    def focus_touch(self, session_id, user_id, school_id, now):
        return bool(self._client.eval(FOCUS_LUA,3,f'focus:revoked:{session_id}',
            'focus:online:global',f'focus:online:school:{school_id}',now,f'{user_id}:{session_id}'))

    def focus_revoke(self, session_id, user_id, school_id, now):
        self._client.eval(REVOKE_FOCUS_LUA,3,f'focus:revoked:{session_id}',
            'focus:online:global',f'focus:online:school:{school_id}',f'{user_id}:{session_id}')

    def focus_count(self, school_id, now):
        key='focus:online:global' if school_id is None else f'focus:online:school:{school_id}'
        return int(self._client.eval(COUNT_LUA,1,key,now))

    def _zkey(self, key: tuple) -> str:
        import hashlib
        return f"throttle:{self._ns}:{hashlib.sha256(repr(key).encode()).hexdigest()[:16]}"

    def publish(self, channel: str, payload: dict) -> int:
        return self._client.publish(channel, json.dumps(payload, ensure_ascii=False))

    def subscribe(self, channel: str, handler) -> None:
        with self._sub_lock:
            if channel in self._handlers:
                if handler not in self._handlers[channel]: self._handlers[channel].append(handler)
                return
            self._handlers[channel]=[handler]
            registration=self._handlers[channel]
        def listen():
            delay=1
            while not self._closed.is_set():
                with self._sub_lock:
                    if self._handlers.get(channel) is not registration: return
                pubsub=None
                try:
                    pubsub=self._client.pubsub()
                    pubsub.subscribe(channel)
                    while not self._closed.is_set():
                        with self._sub_lock:
                            if self._handlers.get(channel) is not registration: return
                        message=pubsub.get_message(timeout=1)
                        if not message: continue
                        kind=message.get('type')
                        if kind in ('subscribe',b'subscribe'):
                            with self._sub_lock:
                                if self._handlers.get(channel) is registration:
                                    self._healthy.add(channel)
                            delay=1
                            continue
                        if kind not in ('message',b'message'): continue
                        data=message['data']
                        if isinstance(data,bytes): data=data.decode('utf-8')
                        with self._sub_lock:
                            handlers=list(registration) if self._handlers.get(channel) is registration else []
                        for callback in handlers:
                            try: callback(data)
                            except Exception: continue
                except Exception:
                    with self._sub_lock:
                        if self._handlers.get(channel) is not registration: return
                        self._healthy.discard(channel)
                    if self._closed.wait(delay): return
                    delay=15 if delay==8 else min(30,delay*2)
                finally:
                    if pubsub is not None:
                        try: pubsub.close()
                        except Exception: pass
                    with self._sub_lock:
                        if self._handlers.get(channel) is registration:
                            self._healthy.discard(channel)
        worker=threading.Thread(target=listen,name=f'redis-bus-{self._ns}',daemon=True)
        self._subscriptions=[item for item in self._subscriptions if item[1].is_alive()]
        self._subscriptions.append((None,worker))
        worker.start()

    def unsubscribe(self,channel,handler):
        with self._sub_lock:
            handlers=self._handlers.get(channel,[])
            if handler in handlers: handlers.remove(handler)
            if not handlers:
                self._handlers.pop(channel,None)
                self._healthy.discard(channel)

    def window_blocked(self, key: tuple, *, limit: int, window_seconds: int, now: float) -> int:
        name = self._zkey(key)
        entry = self._client.hgetall(name)
        started = entry.get(b"start", entry.get("start"))
        if started is None or now - float(started) >= window_seconds:
            self._client.delete(name)
            return 0
        if int(entry.get(b"count", entry.get("count", 0))) < limit:
            return 0
        return max(1, window_seconds - int(now - float(started)))

    def window_hit(self, key: tuple, *, window_seconds: int, now: float) -> None:
        name = self._zkey(key)
        entry = self._client.hgetall(name)
        started = entry.get(b"start", entry.get("start"))
        if started is None or now - float(started) >= window_seconds:
            self._client.hset(name, mapping={"start": repr(float(now)), "count": "1"})
            self._client.pexpire(name, window_seconds * 1000)
        else:
            self._client.hincrby(name, "count", 1)

    def window_consume(self, key: tuple, *, limit: int, window_seconds: int, now: float) -> int:
        return int(self._client.eval(WINDOW_CONSUME_LUA, 1, self._zkey(key), now, window_seconds, limit))

    def cleanup(self, now: float, *, window_seconds: int) -> None:
        for name in self._client.scan_iter(match=f"throttle:{self._ns}:*"):
            started = self._client.hget(name, "start")
            if started is None or now - float(started) >= window_seconds:
                self._client.delete(name)

    def reset(self) -> None:
        for name in self._client.scan_iter(match=f"throttle:{self._ns}:*"):
            self._client.delete(name)

    def tracked_keys(self) -> int:
        return sum(1 for _ in self._client.scan_iter(match=f"throttle:{self._ns}:*"))

    def close(self) -> None:
        self._closed.set()
        try:
            for pubsub, _ in self._subscriptions:
                if pubsub is not None: pubsub.close()
            for _, worker in self._subscriptions:
                if worker is not threading.current_thread():
                    worker.join(timeout=2)
        finally:
            self._client.close()


WINDOW_CONSUME_LUA = """
local now=tonumber(ARGV[1])
local window=tonumber(ARGV[2])
local limit=tonumber(ARGV[3])
local start=tonumber(redis.call('HGET',KEYS[1],'start') or '-1')
local count=tonumber(redis.call('HGET',KEYS[1],'count') or '0')
if start<0 or now-start>=window then
 redis.call('HSET',KEYS[1],'start',ARGV[1],'count',1)
 redis.call('PEXPIRE',KEYS[1],window*1000)
 return 0
end
if count>=limit then return math.max(1,math.ceil(window-(now-start))) end
redis.call('HINCRBY',KEYS[1],'count',1)
return 0
"""

CHAT_LUA = """
local start=tonumber(redis.call('HGET',KEYS[1],'start') or '-1')
local count=tonumber(redis.call('HGET',KEYS[1],'count') or '0')
if start<0 or tonumber(ARGV[1])-start>=tonumber(ARGV[2]) then
 redis.call('HSET',KEYS[1],'start',ARGV[1],'count',1)
 redis.call('EXPIRE',KEYS[1],ARGV[2]) return 1 end
if count>=tonumber(ARGV[3]) then return 0 end
redis.call('HINCRBY',KEYS[1],'count',1) return 1
"""
LEASE_LUA = """
redis.call('ZREMRANGEBYSCORE',KEYS[1],'-inf',ARGV[1])
redis.call('ZADD',KEYS[1],tonumber(ARGV[1])+tonumber(ARGV[2]),ARGV[3])
redis.call('EXPIRE',KEYS[1],ARGV[2]) return 1
"""
COUNT_LUA = """
redis.call('ZREMRANGEBYSCORE',KEYS[1],'-inf',ARGV[1])
local users={} local count=0
for _,member in ipairs(redis.call('ZRANGE',KEYS[1],0,-1)) do
 local user=string.match(member,'^([^:]+):')
 if user and not users[user] then users[user]=true count=count+1 end
end return count
"""
FOCUS_LUA = """
if redis.call('EXISTS',KEYS[1])~=0 then return 0 end
for i=2,3 do
 redis.call('ZREMRANGEBYSCORE',KEYS[i],'-inf',ARGV[1])
 redis.call('ZADD',KEYS[i],tonumber(ARGV[1])+120,ARGV[2])
 redis.call('EXPIRE',KEYS[i],120)
end return 1
"""
REVOKE_FOCUS_LUA = """
redis.call('SET',KEYS[1],'1','EX',5)
redis.call('ZREM',KEYS[2],ARGV[1])
redis.call('ZREM',KEYS[3],ARGV[1]) return 1
"""


_bus_singleton = None


def get_bus():
    """仅 PubSub 共用缓存；限流门面自持独立 bus。"""
    global _bus_singleton
    if _bus_singleton is None:
        if settings.redis_url:
            import redis
            _bus_singleton = RedisBus(redis.Redis.from_url(settings.redis_url,
                socket_connect_timeout=2,socket_timeout=2,health_check_interval=10), ns="pubsub")
        else:
            _bus_singleton = MemoryBus()
    return _bus_singleton


