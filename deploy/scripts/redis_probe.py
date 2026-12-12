"""Probe the unchanged RedisBus against real Redis, using synthetic keys only."""
from __future__ import annotations

import json
import os
import threading
import time
import uuid

import redis

from app.core.redis_bus import RedisBus


def main():
    url = os.environ["REDIS_URL"]
    namespace = "m1c2-probe-" + uuid.uuid4().hex
    channel = namespace + ":events"
    initial_threads = {thread.ident for thread in threading.enumerate()}
    admin = redis.Redis.from_url(url)
    a = RedisBus(redis.Redis.from_url(url), ns=namespace)
    b = RedisBus(redis.Redis.from_url(url), ns=namespace)
    seen = []
    done = threading.Event()
    payload = {"text": "中文总线探针", "sequence": 1}

    def callback(message):
        seen.append(message)
        if len(seen) == 1:
            raise RuntimeError("synthetic callback failure")
        done.set()

    key = ("synthetic-ip", "synthetic-user")
    redis_key = a._zkey(key)
    try:
        assert admin.ping()
        b.subscribe(channel, callback)
        assert a.publish(channel, payload) == 1
        deadline = time.monotonic() + 5
        while not seen and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(seen) == 1 and seen[0] == json.dumps(payload, ensure_ascii=False)
        second = {"text": "异常后仍收到", "sequence": 2}
        assert a.publish(channel, second) == 1
        assert done.wait(5)
        assert seen == [json.dumps(payload, ensure_ascii=False), json.dumps(second, ensure_ascii=False)]
        now = time.time()
        for _ in range(3):
            a.window_hit(key, window_seconds=2, now=now)
        assert admin.type(redis_key) == b"hash"
        assert int(admin.hget(redis_key, "count")) == 3
        assert b.window_blocked(key, limit=3, window_seconds=2, now=time.time()) > 0
        ttl = admin.pttl(redis_key)
        assert ttl > 0
        deadline = time.monotonic() + 4
        while admin.exists(redis_key) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert b.window_blocked(key, limit=3, window_seconds=2, now=time.time()) == 0
        assert not admin.exists(redis_key)
        print(json.dumps({"pubsub": "PASS", "chinese_json": seen, "callback_isolation": "PASS", "hash_shared_window": "PASS", "initial_pttl": ttl, "expiry_cleanup": "PASS"}, ensure_ascii=False))
    finally:
        a.close()
        b.close()
        for name in admin.scan_iter(match=f"throttle:{namespace}:*"):
            admin.delete(name)
        admin.close()
    remaining = [thread.name for thread in threading.enumerate() if thread.ident not in initial_threads]
    assert not remaining, remaining
    print(json.dumps({"thread_cleanup": "PASS", "remaining_threads": remaining}))


if __name__ == "__main__":
    main()
