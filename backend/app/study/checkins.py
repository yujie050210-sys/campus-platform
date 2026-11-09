"""每日打卡：以 Asia/Shanghai 自然日为准，每人每天一条。"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.service import Actor
from app.core.clock import clock, iso
from app.core.errors import invalid
from app.core.idempotency import remember, replay
from app.db.models import DailyCheckin


def checkin_view(record: DailyCheckin) -> dict:
    return {
        "id": record.id,
        "local_date": record.local_date.isoformat(),
        "note": record.note,
        "share_note": record.share_note,
        "created_at": iso(record.created_at),
    }


def today_checkin(actor: Actor, db: Session) -> dict | None:
    record = db.scalar(
        select(DailyCheckin).where(
            DailyCheckin.user_id == actor.user_id, DailyCheckin.local_date == clock.local_date()
        )
    )
    return checkin_view(record) if record else None


def check_in(actor: Actor, db: Session, note: str, share_note: bool, key: str | None) -> dict:
    payload = {"note": note, "share_note": share_note}
    cached = replay(db, key, actor.user_id, "checkin.create", payload)
    if cached:
        return cached
    if len(note) > 1000:
        raise invalid("心得最多 1000 字")
    existing = db.scalar(
        select(DailyCheckin).where(
            DailyCheckin.user_id == actor.user_id, DailyCheckin.local_date == clock.local_date()
        )
    )
    if existing is not None:
        result = {"checkin": checkin_view(existing), "created": False, "streak": get_streak(actor, db)}
        return result
    record = DailyCheckin(
        user_id=actor.user_id,
        local_date=clock.local_date(),
        note=note.strip(),
        share_note=bool(share_note),
    )
    db.add(record)
    db.flush()
    result = {"checkin": checkin_view(record), "created": True, "streak": get_streak(actor, db)}
    remember(db, key, actor.user_id, "checkin.create", payload, result)
    db.commit()
    return result


def get_streak(actor: Actor, db: Session, today: date | None = None) -> int:
    """今天未打卡、昨天有记录时，返回截至昨日的连续天数。"""
    today = today or clock.local_date()
    days = set(
        db.scalars(
            select(DailyCheckin.local_date).where(DailyCheckin.user_id == actor.user_id)
        ).all()
    )
    if not days:
        return 0
    cursor = today if today in days else today - timedelta(days=1)
    streak = 0
    while cursor in days:
        streak += 1
        cursor -= timedelta(days=1)
    return streak
