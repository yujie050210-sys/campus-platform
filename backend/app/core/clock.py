"""可替换时钟。所有持久时间 UTC，学习日期按 Asia/Shanghai 派生。"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo

    LOCAL_TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - 缺 tzdata 时退化为固定 +08:00
    LOCAL_TZ = timezone(timedelta(hours=8))


class Clock:
    """测试可注入固定时间；生产使用系统时间。"""

    def now(self) -> datetime:
        return datetime.now(timezone.utc).replace(tzinfo=timezone.utc)

    def local_date(self, moment: datetime | None = None) -> date:
        moment = moment or self.now()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(LOCAL_TZ).date()

    def local_midnight(self, day: date) -> datetime:
        return datetime(day.year, day.month, day.day, tzinfo=LOCAL_TZ).astimezone(timezone.utc)


class FixedClock(Clock):
    def __init__(self, moment: datetime) -> None:
        self._moment = moment

    def now(self) -> datetime:
        return self._moment

    def advance(self, **kwargs) -> None:
        self._moment = self._moment + timedelta(**kwargs)


clock = Clock()


def to_local(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(LOCAL_TZ)


def iso(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def as_utc(moment: datetime) -> datetime:
    """库里存的是 UTC 朴素时间，内部比较前统一补上时区，避免 naive/aware 混用。"""
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def split_intervals_by_local_date(intervals: list[tuple[datetime, datetime]]) -> dict[date, int]:
    """把 UTC 区间按 Asia/Shanghai 自然日切开并汇总秒数。"""
    result: dict[date, int] = {}
    for raw_start, raw_end in intervals:
        start = as_utc(raw_start)
        end = as_utc(raw_end)
        if end <= start:
            continue
        cursor = start
        while cursor < end:
            local_cursor = to_local(cursor)
            day = local_cursor.date()
            next_midnight = datetime(day.year, day.month, day.day, tzinfo=LOCAL_TZ) + timedelta(days=1)
            boundary = next_midnight.astimezone(timezone.utc)
            segment_end = min(end, boundary)
            seconds = int((segment_end - cursor).total_seconds())
            if seconds > 0:
                result[day] = result.get(day, 0) + seconds
            cursor = segment_end
    return result
