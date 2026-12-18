"""Numeric coercion and distance/pace/duration unit conversions."""

import re
from typing import Any, Optional

# Unit heuristics for MCP values that arrive without (reliable) units.
METERS_IF_ABOVE = 100.0        # distances above this are metres (no lap is 100+ km)
PACE_SECONDS_IF_ABOVE = 30.0   # paces above this are s/km (nobody runs 30 min/km)
_KM_PER_UNIT = {
    "m": 0.001,
    "meter": 0.001,
    "meters": 0.001,
    "metre": 0.001,
    "metres": 0.001,
    "km": 1.0,
    "kilometer": 1.0,
    "kilometers": 1.0,
    "kilometre": 1.0,
    "kilometres": 1.0,
    "mi": 1.609344,
    "mile": 1.609344,
    "miles": 1.609344,
}


def as_float(value: Any) -> Optional[float]:
    """Best-effort float from a raw MCP value; placeholders like '--', None and bools -> None."""
    if isinstance(value, dict):
        value = value.get("value")
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def to_km(value: Any, unit: Optional[str] = None) -> Optional[float]:
    """Distance in km from a value in m/km/mi; guesses metres vs km when `unit` is unknown."""
    v = as_float(value)
    if v is None:
        return None
    factor = _KM_PER_UNIT.get(str(unit or "").strip().lower())
    if factor is not None:
        return v * factor
    return v / 1000.0 if v > METERS_IF_ABOVE else v


def pace_seconds(value: Any) -> Optional[float]:
    """Pace in s/km from a value in s/km or decimal min/km; None when not positive."""
    v = as_float(value)
    if not v or v <= 0:
        return None
    return v if v > PACE_SECONDS_IF_ABOVE else v * 60.0


def format_seconds_hms(seconds: Optional[float]) -> str:
    """Formats seconds as H:MM:SS (>= 1h) or M:SS."""
    if seconds is None:
        return "-"
    total = int(round(abs(seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_clock(seconds: Optional[float]) -> str:
    """Seconds -> 'M:SS' or 'H:MM:SS'."""
    if seconds is None:
        return "-"
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_pace(pace_s: Optional[float]) -> str:
    return f"{fmt_clock(pace_s)}/km" if pace_s else "-"


_H_SPEC_RE = re.compile(r"^(\d+(?:\.\d+)?)(?:h|hrs?|hours?)(?:(\d{1,2})(?:'|m|mins?|minutes?)?)?$", re.IGNORECASE)
_MIN_SEC_SPEC_RE = re.compile(
    r"^(\d+)(?:'|mins?|minutes?)(\d{1,2})(?:\"|s|secs?|seconds?)?$", re.IGNORECASE
)
_MIN_SPEC_RE = re.compile(r"^(\d+(?:\.\d+)?)(?:'|mins?|minutes?)$", re.IGNORECASE)
_CLOCK_DUR_RE = re.compile(r"^(\d{1,2}):([0-5]\d)$")
_SEC_SPEC_RE = re.compile(r"^(\d+(?:\.\d+)?)(?:\"|s|secs?|seconds?)$", re.IGNORECASE)
_KM_SPEC_RE = re.compile(r"^(\d+(?:\.\d+)?)(?:k|kms?|kilometers?|kilometres?)$", re.IGNORECASE)
_MI_SPEC_RE = re.compile(r"^(\d+(?:\.\d+)?)(?:mi|miles?)$", re.IGNORECASE)
_M_SPEC_RE = re.compile(r"^(\d+(?:\.\d+)?)(?:m|meters?|metres?)$", re.IGNORECASE)
_BARE_SPEC_RE = re.compile(r"^(\d+(?:\.\d+)?)$")

_SPACED_UNIT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:h|hrs?|hours?)\s+(\d{1,2})\s*(?:'|mins?|minutes?|m)\b", re.IGNORECASE), r"\1h\2'"),
    (re.compile(r"(\d+)\s*'\s+(\d{1,2})\s*\"", re.IGNORECASE), r"\1'\2\""),
    (re.compile(r"(\d+(?:\.\d+)?)\s+(?:seconds?|secs?|sec|s)\b", re.IGNORECASE), r"\1s"),
    (re.compile(r"(\d+(?:\.\d+)?)\s+(?:minutes?|mins?|min)\b", re.IGNORECASE), r"\1min"),
    (re.compile(r"(\d+(?:\.\d+)?)\s+(?:hours?|hrs?|hr|h)\b", re.IGNORECASE), r"\1h"),
    (re.compile(r"(\d+(?:\.\d+)?)\s+(?:meters?|metres?)\b", re.IGNORECASE), r"\1m"),
    (re.compile(r"\b([5-9]\d|\d{3,}(?:\.\d+)?)\s+m\b", re.IGNORECASE), r"\1m"),
    (re.compile(r"(\d+(?:\.\d+)?)\s+(?:kilometers?|kilometres?|kms?|km|k)\b", re.IGNORECASE), r"\1km"),
    (re.compile(r"(\d+(?:\.\d+)?)\s+(?:miles?|mi)\b", re.IGNORECASE), r"\1mi"),
)


def collapse_spaced_units(text: str) -> str:
    """Joins `<number> <unit>` pairs (`30 sec` -> `30s`, `2 mins` -> `2min`, `400 meters` -> `400m`)."""
    out = text
    for pattern, repl in _SPACED_UNIT_RULES:
        out = pattern.sub(repl, out)
    return out


def parse_length_spec(
    token: Any, *, bare_km_below: float = 50.0, allow_bare: bool = True
) -> Optional[tuple[str, float]]:
    """Parses any time or distance token into `('s', seconds)` or `('m', metres)`; `None` when unreadable."""
    t = collapse_spaced_units(str(token or "").strip()).lower()
    if not t:
        return None
    if m := _H_SPEC_RE.match(t):
        return "s", float(m[1]) * 3600.0 + int(m[2] or 0) * 60.0
    if m := _MIN_SEC_SPEC_RE.match(t):
        return "s", int(m[1]) * 60.0 + int(m[2])
    if m := _MIN_SPEC_RE.match(t):
        return "s", float(m[1]) * 60.0
    if m := _CLOCK_DUR_RE.match(t):
        return "s", int(m[1]) * 60.0 + int(m[2])
    if m := _SEC_SPEC_RE.match(t):
        return "s", float(m[1])
    if m := _KM_SPEC_RE.match(t):
        return "m", float(m[1]) * 1000.0
    if m := _MI_SPEC_RE.match(t):
        return "m", round(float(m[1]) * 1609.344, 1)
    if m := _M_SPEC_RE.match(t):
        return "m", float(m[1])
    if allow_bare and (m := _BARE_SPEC_RE.match(t)):
        value = float(m[1])
        return "m", value * 1000.0 if value < bare_km_below else value
    return None


def longest_streak(flags: list[bool]) -> int:
    """Length of the longest contiguous run of truthy entries in `flags`."""
    best = cur = 0
    for active in flags:
        cur = cur + 1 if active else 0
        if cur > best:
            best = cur
    return best


def mean_or_none(values: list) -> Optional[float]:
    """Mean of the non-None values, or None."""
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def median_or_none(values: list) -> Optional[float]:
    """Median of the non-None values, or None."""
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    mid = len(vals) // 2
    return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2


def fmt_or_dash(value: Optional[float], fmt: str = "{:.0f}", suffix: str = "") -> str:
    """`fmt.format(value) + suffix`, or '-' when the value is missing (table cells)."""
    return fmt.format(value) + suffix if value is not None else "-"
