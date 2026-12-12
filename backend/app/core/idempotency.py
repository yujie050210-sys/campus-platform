"""幂等键工具：原子 claim/finish + 兼容 replay/remember 包装（B03-02）。

claim 在 SAVEPOINT 内插入 active 行并 flush，靠复合主键唯一约束做原子认领；
撞唯一约束时回滚到 SAVEPOINT 重读，按指纹/状态/过期/结果判定（并发对手尚未写
结果 → MUTATION_IN_PROGRESS，绝不空跑第二次业务）。真实在途 claim 未提交时本方
INSERT 会等锁到超时（SQLite ``database is locked``、PG 55P03/40P01、MySQL
1205/1213），同属“对手在途”语义：回滚到 SAVEPOINT 后重读，仍看不到就 409，绝不
降级成 200 或空跑第二次业务。finish 在同一外层事务内写 result_json，不再新增行。
replay/remember 保留为兼容包装（新增可选 ``target`` 关键字参数，既有位置调用形状
不变）；完整业务 CAS 由 study/service 的 SQL 条件更新承担。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.core import db_locks
from app.core.clock import clock
from app.core.errors import conflict
from app.db.models import MutationRecord

def _is_lock_contention(exc: BaseException) -> bool:
    """统一委托双引擎锁分类。"""
    return db_locks.is_lock_contention(exc)


def _hash(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _fingerprint(payload: Any, target: str | None) -> str:
    # 资源目标 ID 必须进指纹：同 key 换目标 → MUTATION_KEY_CONFLICT。
    return _hash({"payload": payload, "target": target})


def _refs(target: str | None) -> str:
    return json.dumps([target] if target else [], ensure_ascii=False)


def _now_naive() -> datetime:
    return clock.now().replace(tzinfo=None)


@dataclass
class Claim:
    kind: str  # "new" | "replay"
    result: dict | None


def _judge_existing(record: MutationRecord, fingerprint: str) -> Claim:
    """已存在记录的判定顺序（冻结 §2.2 第 3 条）。"""
    if record.request_hash != fingerprint:
        raise conflict("同一幂等键提交了不同内容", "MUTATION_KEY_CONFLICT")
    if record.status != "active":
        raise conflict("幂等键已失效，请重新发起", "MUTATION_KEY_INVALID")
    if record.expires_at is not None and record.expires_at <= _now_naive():
        raise conflict("幂等键已过期，请重新发起", "MUTATION_KEY_EXPIRED")
    if record.result_json:  # 非空 = 已写结果
        return Claim("replay", json.loads(record.result_json))
    # 已认领但尚未写结果（并发对手进行中）：不得空跑第二次业务。
    raise conflict("该幂等键正在处理中，请稍后重试", "MUTATION_IN_PROGRESS")


def _ensure_outer_transaction(db: Session) -> None:
    """确保 SAVEPOINT 之前 DBAPI 层已有真实外层事务。

    pysqlite 旧式事务处理把 BEGIN 推迟到首条 DML，而 SAVEPOINT 不是 DML：若无
    外层 BEGIN，SAVEPOINT 会成为最外层事务，SQLite 中 RELEASE 最外层 SAVEPOINT
    即提交，claim 行将逃逸外层 rollback（业务失败仍残留幂等行）。这里仅在 SQLite
    且 DBAPI 尚未开启事务时补一条 BEGIN，使 SAVEPOINT 真正嵌套、RELEASE 只合并
    不提交，外层 commit/rollback 仍由 HTTP 路由统一掌控。幂等：已有事务则不动。
    """
    connection = db.connection()
    if connection.dialect.name != "sqlite":
        return
    dbapi = connection.connection.dbapi_connection
    if not dbapi.in_transaction:
        connection.exec_driver_sql("BEGIN")


def claim(
    db: Session,
    key: str | None,
    user_id: int,
    action: str,
    payload: Any,
    *,
    target: str | None = None,
    expires_at: datetime | None = None,
) -> Claim:
    if not key:
        return Claim("new", None)
    fingerprint = _fingerprint(payload, target)
    record = db.get(MutationRecord, (user_id, action, key))
    if record is not None:
        return _judge_existing(record, fingerprint)

    # 不存在 → SAVEPOINT 内插入 active 行（result_json 空 = 尚未写结果）。
    _ensure_outer_transaction(db)
    savepoint = db.begin_nested()
    try:
        db.add(
            MutationRecord(
                key=key,
                user_id=user_id,
                action=action,
                request_hash=fingerprint,
                result_json="",
                status="active",
                expires_at=expires_at,
                resource_refs_json=_refs(target),
            )
        )
        db.flush()
        savepoint.commit()
    except IntegrityError:
        savepoint.rollback()
        record = db.get(MutationRecord, (user_id, action, key))
        if record is None:
            raise conflict("该幂等键正在处理中，请稍后重试", "MUTATION_IN_PROGRESS")
        return _judge_existing(record, fingerprint)
    except OperationalError as exc:
        # 对手 claim 已写入但外层未提交时，本连接 INSERT 会等到锁超时才失败。语义上
        # 同样属于“对手在途”，必须按冻结 §2.2 第 3 条判定，而不是 500。
        if not _is_lock_contention(exc):
            raise
        savepoint.rollback()
        return _judge_existing(_reread_after_lock(db, user_id, action, key), fingerprint)
    return Claim("new", None)


def _reread_after_lock(db: Session, user_id: int, action: str, key: str) -> MutationRecord:
    """锁等待回滚 SAVEPOINT 后重读该键；读不到（含读也被锁住）即视为对手仍持锁。"""
    try:
        record = db.get(MutationRecord, (user_id, action, key))
    except OperationalError as exc:
        if not _is_lock_contention(exc):
            raise
        record = None
    if record is None:
        raise conflict("该幂等键正在处理中，请稍后重试", "MUTATION_IN_PROGRESS")
    return record


def finish(
    db: Session,
    key: str | None,
    user_id: int,
    action: str,
    payload: Any,
    result: dict,
    *,
    target: str | None = None,
) -> None:
    if not key:
        return
    fingerprint = _fingerprint(payload, target)
    record = db.get(MutationRecord, (user_id, action, key))
    if record is None:
        # 兼容独立 remember（无先行 claim）：按旧语义建行并写结果。
        db.add(
            MutationRecord(
                key=key,
                user_id=user_id,
                action=action,
                request_hash=fingerprint,
                result_json=json.dumps(result, ensure_ascii=False, default=str),
                status="active",
                resource_refs_json=_refs(target),
            )
        )
        db.flush()
        return
    if record.result_json:
        # 已写结果：去重 no-op，保留首次结果（不覆盖）。
        return
    record.result_json = json.dumps(result, ensure_ascii=False, default=str)
    db.flush()


def replay(
    db: Session,
    key: str | None,
    user_id: int,
    action: str,
    payload: Any,
    *,
    target: str | None = None,
) -> dict | None:
    """兼容包装：claim 的 replay 结果；kind=="new" 返回 None。

    ``target`` 为新增可选关键字参数：带资源 ID 的 action 必须传，使
    ``sha256({"payload","target"})`` 真正绑定目标（同 key 换目标 → 409）。
    """
    claimed = claim(db, key, user_id, action, payload, target=target)
    return claimed.result if claimed.kind == "replay" else None


def remember(
    db: Session,
    key: str | None,
    user_id: int,
    action: str,
    payload: Any,
    result: dict,
    *,
    target: str | None = None,
) -> None:
    """兼容包装：finish。``target`` 用法同 ``replay``，须与 claim 时一致。"""
    finish(db, key, user_id, action, payload, result, target=target)