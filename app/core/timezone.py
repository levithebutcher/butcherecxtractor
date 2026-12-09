# ============================================================
# Stream Bot — Timezone Utilities
# All date/time logic MUST go through this module.
# Never use naive datetime.now() anywhere else in the codebase.
# ============================================================

from __future__ import annotations

from datetime import date, datetime, timezone, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from config.settings import get_settings


# Fallback if zoneinfo data is missing (very rare, but safe)
IST_FALLBACK = timezone(timedelta(hours=5, minutes=30), name="IST")


def get_tz() -> ZoneInfo | timezone:
    """
    Return the configured timezone object.
    Defaults to Asia/Kolkata (IST).
    """
    settings = get_settings()
    try:
        return ZoneInfo(settings.tz)
    except Exception:
        # If tzdata is missing on the VPS, fall back to fixed IST offset
        return IST_FALLBACK


def now_local() -> datetime:
    """
    Current time in the configured timezone (IST by default).
    Always timezone-aware.
    """
    return datetime.now(tz=get_tz())


def today_local() -> date:
    """
    Today's date in the configured timezone.
    Use this instead of datetime.now().date() or datetime.today().date().
    """
    return now_local().date()


def to_local(dt: datetime) -> datetime:
    """
    Convert any datetime (naive or aware) to the configured timezone.

    - If naive: assume it is already in local timezone (best guess).
    - If aware: convert properly.
    """
    tz = get_tz()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def to_utc(dt: datetime) -> datetime:
    """
    Convert any datetime to UTC. Useful for storing in DB consistently.
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=get_tz())
    return dt.astimezone(timezone.utc)


def parse_date_safe(
    value: str,
    formats: Optional[list[str]] = None,
) -> Optional[date]:
    """
    Try to parse a date string into a `date` object using common formats.
    Returns None if all formats fail.

    This is used by feed scrapers when the website gives us a string
    like "08 Dec 2026" or "2026-12-08" etc.
    """
    if not value:
        return None

    value = value.strip()

    default_formats = [
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%d %b %Y",
        "%d %B %Y",
        "%b %d, %Y",
        "%B %d, %Y",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S%z",
        "%a, %d %b %Y %H:%M:%S %z",   # RSS pubDate
        "%a, %d %b %Y %H:%M:%S %Z",
    ]
    formats = formats or default_formats

    for fmt in formats:
        try:
            dt = datetime.strptime(value, fmt)
            return to_local(dt).date()
        except (ValueError, TypeError):
            continue

    # Last resort: try dateutil if installed (it is in requirements)
    try:
        from dateutil import parser as dateutil_parser
        dt = dateutil_parser.parse(value)
        return to_local(dt).date()
    except Exception:
        return None


def parse_datetime_safe(
    value: str,
    formats: Optional[list[str]] = None,
) -> Optional[datetime]:
    """
    Same as parse_date_safe but returns a full aware datetime.
    """
    if not value:
        return None

    value = value.strip()

    default_formats = [
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S%z",
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M:%S %Z",
    ]
    formats = formats or default_formats

    for fmt in formats:
        try:
            dt = datetime.strptime(value, fmt)
            return to_local(dt)
        except (ValueError, TypeError):
            continue

    try:
        from dateutil import parser as dateutil_parser
        dt = dateutil_parser.parse(value)
        return to_local(dt)
    except Exception:
        return None


def is_today(dt: datetime | date) -> bool:
    """
    Check if the given datetime/date is today in local timezone.
    This is the core fix for the original date-mismatch problem.
    """
    if isinstance(dt, datetime):
        d = to_local(dt).date()
    else:
        d = dt
    return d == today_local()


def is_within_last_n_hours(dt: datetime, hours: int) -> bool:
    """
    Check if `dt` falls within the last `hours` hours (local timezone aware).
    Useful for incremental "new posts since last check" logic.
    """
    if dt.tzinfo is None:
        dt = to_local(dt)
    delta = now_local() - dt
    return timedelta(0) <= delta <= timedelta(hours=hours)


def format_for_user(dt: datetime) -> str:
    """
    Human-friendly format for showing in Telegram messages.
    Example: "08 Dec 2026, 03:45 PM IST"
    """
    local = to_local(dt)
    return local.strftime("%d %b %Y, %I:%M %p %Z")