"""Local learning-day boundaries."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


def zone(name: str) -> ZoneInfo:
    return ZoneInfo(name)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("datetime must be timezone-aware")
    return value.astimezone(ZoneInfo("UTC"))


def day_end(now: datetime, timezone_name: str, rollover_hour: int) -> datetime:
    """End of the local day that contains `now` (the next rollover boundary)."""
    local = as_utc(now).astimezone(zone(timezone_name))
    boundary = local.replace(hour=rollover_hour, minute=0, second=0, microsecond=0)
    if local >= boundary:
        boundary += timedelta(days=1)
    return boundary.astimezone(ZoneInfo("UTC"))


def parse_iso(value: str) -> datetime:
    return as_utc(datetime.fromisoformat(value))


def iso(value: datetime) -> str:
    return as_utc(value).isoformat()
