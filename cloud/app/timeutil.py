"""All datetimes are stored as naive UTC in the database and sent to clients as ISO-8601 with 'Z'."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .config import settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.replace(microsecond=0).isoformat() + "Z"


def parse_dt(value: str | datetime) -> datetime:
    """Parse an ISO datetime. Offsets are converted to UTC; naive values are taken as UTC."""
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def local_to_utc(date_str: str, time_str: str, tz_name: str | None = None) -> datetime:
    """'2026-12-14' + '09:30' in the institution's time zone -> naive UTC."""
    tz = ZoneInfo(tz_name or settings.timezone)
    local = datetime.fromisoformat(f"{date_str.strip()}T{time_str.strip()}")
    return local.replace(tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
