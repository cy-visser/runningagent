import logging
import os
import re
from contextvars import ContextVar, Token
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

DateLike = Union[str, date, datetime, None]

ISO_DATE_FMT = "%Y-%m-%d"
ISO_DATETIME_FMT = "%Y-%m-%dT%H:%M:%S"
ISO_DATETIME_NO_SECONDS_FMT = "%Y-%m-%dT%H:%M"


def zone_or_none(name: Any) -> Optional[ZoneInfo]:
    """`ZoneInfo(name)` for a valid IANA name, else None."""
    if not isinstance(name, str) or not name.strip():
        return None
    try:
        return ZoneInfo(name.strip())
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning("Unknown timezone %r", name)
        return None


DEFAULT_RUNNER_TZ = zone_or_none(os.getenv("RUNNER_DEFAULT_TZ", "Europe/Amsterdam")) or zone_or_none(
    "Europe/Amsterdam"
) or timezone.utc
# The runner's timezone for this run ("today" is the runner's local date, not the container's UTC date);
# set per turn by `coach/runner_timezone.RunnerTimezonePlugin` from `user_profile["timezone"]`.
_runner_tz: ContextVar[Any] = ContextVar("runner_tz", default=DEFAULT_RUNNER_TZ)

_now = datetime.now


def set_runner_timezone(name: Any) -> Token:
    """Sets the runner timezone for the current context (unknown/missing names fall back to the default)."""
    return _runner_tz.set(zone_or_none(name) or DEFAULT_RUNNER_TZ)


def reset_runner_timezone(token: Token) -> None:
    _runner_tz.reset(token)


def runner_timezone() -> Any:
    return _runner_tz.get()


def _local_now() -> datetime:
    """Current wall-clock time in the runner's timezone.

    Tests monkeypatch `_now`: naive values are taken as runner-local wall clock, aware values are converted.
    """
    if _now is datetime.now:
        return datetime.now(_runner_tz.get())
    dt = _now()
    return dt.astimezone(_runner_tz.get()) if dt.tzinfo is not None else dt


def get_now_utc() -> datetime:
    """Returns current UTC datetime (uses monkeypatched `_now()` when overridden in tests)."""
    dt = datetime.now(timezone.utc) if _now is datetime.now else _now()
    return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def get_today_date() -> date:
    """Returns today's date in the runner's timezone."""
    return _local_now().date()


def get_today_str(with_weekday: bool = False) -> str:
    """Returns the runner-local date formatted as YYYY-MM-DD or YYYY-MM-DD (Weekday)."""
    fmt = "%Y-%m-%d (%A)" if with_weekday else ISO_DATE_FMT
    return _local_now().strftime(fmt)


def iso_date(day: Any) -> str:
    """Formats a date/datetime as YYYY-MM-DD."""
    return day.strftime(ISO_DATE_FMT)


def monday_of(day: date) -> date:
    """Monday of the ISO week containing `day`."""
    return day - timedelta(days=day.weekday())


def parse_iso_timestamp(timestamp_input: DateLike) -> Optional[datetime]:
    """Safely parses an ISO date or timestamp into a datetime object.

    Accepts 'YYYY-MM-DD', 'YYYY-MM-DDTHH:MM[:SS]', space-separated timestamps,
    and fractional seconds. Returns None if nothing parseable is found.
    """
    if timestamp_input is None:
        return None
    if isinstance(timestamp_input, datetime):
        return timestamp_input
    if isinstance(timestamp_input, date):
        return datetime(timestamp_input.year, timestamp_input.month, timestamp_input.day)

    raw = str(timestamp_input).strip()
    if not raw:
        return None

    # Normalise separators and drop fractional seconds / timezone suffixes.
    ts = raw.replace(" ", "T").split(".")[0]
    for fmt in (ISO_DATETIME_FMT, ISO_DATETIME_NO_SECONDS_FMT):
        try:
            return datetime.strptime(ts, fmt)
        except ValueError:
            continue

    # Fall back to the leading date component (e.g. '2026-09-15T14:30:00+02:00').
    try:
        return datetime.strptime(ts[:10], ISO_DATE_FMT)
    except ValueError:
        return None


# Unambiguous month-name formats accepted as a fallback (e.g. free-text goal dates).
# Numeric d/m/y vs m/d/y is deliberately NOT supported: it is ambiguous.
_TEXT_DATE_FMTS = ("%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y")
_ORDINAL_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.IGNORECASE)


def _parse_text_date(raw: str) -> Optional[date]:
    """Parses month-name dates like 'November 1st, 2026' or '1 Nov 2026'."""
    cleaned = _ORDINAL_RE.sub(r"\1", raw.replace(",", " ").replace(".", " "))
    cleaned = " ".join(cleaned.split())
    for fmt in _TEXT_DATE_FMTS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def parse_date(date_input: DateLike) -> Optional[date]:
    """Safely parses a date string, date, or datetime into a date object.

    ISO formats are tried first, then unambiguous month-name dates.
    """
    if isinstance(date_input, datetime):
        return date_input.date()
    if isinstance(date_input, date):
        return date_input
    parsed = parse_iso_timestamp(date_input)
    if parsed:
        return parsed.date()
    if isinstance(date_input, str) and date_input.strip():
        return _parse_text_date(date_input.strip())
    return None


def format_display_date(date_input: DateLike) -> str:
    """Formats a date into 'Friday, Aug 07, 2026' or returns the raw string on fallback."""
    if date_input is None:
        return ""
    if isinstance(date_input, (datetime, date)):
        return date_input.strftime("%A, %b %d, %Y")

    d_str = str(date_input).strip()
    parsed_dt = parse_iso_timestamp(d_str)
    if not parsed_dt:
        return d_str
    # Only surface the time component when the input actually carried one.
    if len(d_str) > 10 and ("T" in d_str or " " in d_str):
        return parsed_dt.strftime("%A, %b %d, %Y at %H:%M:%S")
    return parsed_dt.strftime("%A, %b %d, %Y")


def iso_week_key(date_input: DateLike) -> Optional[str]:
    """Returns the canonical ISO week bucket key for a date, e.g. '2026-W37'."""
    d = parse_date(date_input)
    if not d:
        return None
    iso_year, iso_week, _ = d.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"
