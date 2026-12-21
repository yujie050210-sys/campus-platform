"""每日打卡：以 Asia/Shanghai 自然日为准，每人每天一条。"""
from __future__ import annotations

from datetime import date, timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.service import Actor
from app.core.clock import clock, iso
from app.core.errors import invalid
from app.core.idempotency import _ensure_outer_transaction, remember, replay
from app.db.models import DailyCheckin
from app.study.service import _next_sync_seq, _sync_write_guard

# D7：连续打卡最多回看 366 个自然日，不再全表拉取全部历史。
MAX_STREAK_DAYS = 366


def _today_record(db: Session, user_id: int, today: date) -> DailyCheckin | None:
    return db.scalar(
        select(DailyCheckin).where(
            DailyCheckin.user_id == user_id, DailyCheckin.local_date == today
        )
    )


def checkin_view(record: DailyCheckin) -> dict:
    return {
        "id": record.id,
        "local_date": record.local_date.isoformat(),
        "note": record.note,
        "share_note": False,
        "created_at": iso(record.created_at),
    }


def today_checkin(actor: Actor, db: Session) -> dict | None:
    record = _today_record(db, actor.user_id, clock.local_date())
    return checkin_view(record) if record else None


def check_in(actor: Actor, db: Session, note: str, share_note: bool, key: str | None) -> dict:
    _sync_write_guard(db, actor.user_id)
    share_note = False
    payload = {"note": note, "share_note": False}
    # 每个自然日是一个独立的打卡资源：目标进幂等指纹（同 key 换日期 → 409）。
    today = clock.local_date()
    target = f"checkin:{today.isoformat()}"
    cached = replay(db, key, actor.user_id, "checkin.create", payload, target=target)
    if cached:
        return cached
    if len(note) > 1000:
        raise invalid("心得最多 1000 字")
    existing = _today_record(db, actor.user_id, today)
    if existing is not None:
        result = {"checkin": checkin_view(existing), "created": False, "streak": get_streak(actor, db)}
        # 已经 claim 过就必须 finish：否则成功响应会留下 result 为空的 active 行，
        # 同 key 重试永远 409 MUTATION_IN_PROGRESS（且无后台会补写结果）。
        remember(db, key, actor.user_id, "checkin.create", payload, result, target=target)
        db.flush()
        return result
    record = DailyCheckin(
        client_uuid=str(uuid4()), sync_seq=_next_sync_seq(db, actor.user_id)[0],
        user_id=actor.user_id,
        local_date=today,
        note=note.strip(),
        share_note=bool(share_note),
    )
    # 两端同时首次打卡时，唯一约束 uq_checkin_user_day 只允许一个 INSERT 成功。
    # SAVEPOINT 让失败方回滚到插入前再读胜者记录，不把整个外层事务打成 failed，
    # 也不在 service 里 commit/rollback（事务仍由路由统一拥有）。
    _ensure_outer_transaction(db)
    try:
        with db.begin_nested():
            db.add(record)
            db.flush()
    except IntegrityError:
        existing = _today_record(db, actor.user_id, today)
        if existing is None:
            # 不是本日唯一约束冲突（或对手尚未提交到这个连接可见），保留原始错误。
            raise
        result = {"checkin": checkin_view(existing), "created": False, "streak": get_streak(actor, db)}
        remember(db, key, actor.user_id, "checkin.create", payload, result, target=target)
        db.flush()
        return result
    result = {"checkin": checkin_view(record), "created": True, "streak": get_streak(actor, db)}
    remember(db, key, actor.user_id, "checkin.create", payload, result, target=target)
    db.flush()
    return result


def get_streak(actor: Actor, db: Session, today: date | None = None) -> int:
    """今天未打卡、昨天有记录时，返回截至昨日的连续天数。"""
    today = today or clock.local_date()
    earliest = today - timedelta(days=MAX_STREAK_DAYS)
    days = set(
        db.scalars(
            select(DailyCheckin.local_date)
            .where(
                DailyCheckin.user_id == actor.user_id,
                DailyCheckin.local_date >= earliest,
                DailyCheckin.local_date <= today,
            )
            .order_by(DailyCheckin.local_date.desc())
            .limit(MAX_STREAK_DAYS)
        ).all()
    )
    if not days:
        return 0
    cursor = today if today in days else today - timedelta(days=1)
    streak = 0
    while cursor in days and streak < MAX_STREAK_DAYS:
        streak += 1
        cursor -= timedelta(days=1)
    return streak
