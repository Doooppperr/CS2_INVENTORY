from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .models import BEIJING_TIMEZONE, utcnow

# 早晚沿用旧槽键：已有批次不重复，早间 R2 同时提供日报基线。
SCHEDULED_ROUNDS = ((7, "R2", "daily"), (14, "R3", "daily_light"), (21, "R5", "daily_light"))


def scheduled_slot_key(now: datetime | None = None) -> str | None:
    """返回北京时间当日最近已到的槽位；首轮前不跨日补扫。"""
    value = now or utcnow()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    local = value.astimezone(BEIJING_TIMEZONE)
    for hour, suffix, _ in reversed(SCHEDULED_ROUNDS):
        if local.hour >= hour:
            return f"{local.date().isoformat()}-{suffix}"
    return None


BASE_TIMES = tuple(f"{hour:02d}:00" for hour, _, _ in SCHEDULED_ROUNDS)


def as_utc(value: datetime) -> datetime:
    # SQLite returns naive datetimes even with timezone=True.
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def extra_slots(*, after: datetime, started_at: datetime, interval_minutes: int | None,
                times: list[str], expires_at: datetime | None):
    """Yield strictly future UTC minutes, keeping the original phase across restarts."""
    start = as_utc(started_at).replace(second=0, microsecond=0)
    after = max(start, as_utc(after))
    end = as_utc(expires_at) if expires_at else None
    if interval_minutes:
        step = timedelta(minutes=interval_minutes)
        slot = start + ((after - start) // step + 1) * step
        while end is None or slot < end:
            if slot.astimezone(BEIJING_TIMEZONE).strftime("%H:%M") not in BASE_TIMES:
                yield slot
            elif interval_minutes == 1440:
                return  # Every occurrence coincides with a base round.
            slot += step
        return
    minutes = sorted({int(t[:2]) * 60 + int(t[3:]) for t in times if t not in BASE_TIMES})
    if minutes:
        midnight = after.astimezone(BEIJING_TIMEZONE).replace(hour=0, minute=0, second=0, microsecond=0)
        while end is None or midnight < end:
            for minute in minutes:
                slot = midnight + timedelta(minutes=minute)
                if slot > after and (end is None or slot < end):
                    yield as_utc(slot)
            midnight += timedelta(days=1)
