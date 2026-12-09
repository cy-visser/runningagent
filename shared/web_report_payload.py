"""Shared schema version and primitive coercion helpers for web UI report payloads."""

from datetime import date
from typing import Any, Callable, Optional

REPORT_DATA_VERSION = 1


def iso_or_none(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    return text[:10] if len(text) >= 10 else (text or None)


def round_or_none(value: Any, digits: int = 1) -> Optional[float]:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return round(num, digits)


def schedule_report_payload(
    q_start: date,
    q_end: date,
    weeks: Optional[list[dict[str, Any]]],
    format_long_run: Optional[Callable[[dict[str, Any]], Optional[str]]] = None,
) -> dict[str, Any]:
    """Structured weekly schedule payload shared by `audit_report_data` and `schedule_data`."""
    weeks_payload = [
        {
            "week": iso_or_none(w.get("start_date")),
            "date_range": w.get("date_range"),
            "km": round_or_none(w.get("total_distance_km"), 1) or 0.0,
            "tss": round_or_none(w.get("total_tss"), 0) or 0.0,
            "easy": int(w.get("easy_count") or 0),
            "quality": int(w.get("quality_count") or 0),
            "bike": int(w.get("bike_count") or 0),
            "strength": int(w.get("strength_count") or 0),
            "long_run": (format_long_run(w) or None) if format_long_run else None,
            "vs_prior_pct": w.get("vs_prior_pct"),
            "notes": list(w.get("notes") or []),
            "sessions": [
                {
                    "date": iso_or_none(s.get("date")),
                    "time": s.get("time"),
                    "sport": s.get("sport") or "Run",
                    "title": s.get("title") or (s.get("sport") or "Run"),
                    "category": s.get("category") or "easy",
                    "km": round_or_none(s.get("km"), 1) or 0.0,
                    "minutes": round(float(s.get("minutes") or 0.0)),
                    "tss": round_or_none(s.get("tss"), 0) or 0.0,
                    "completed": bool(s.get("completed")),
                    "description": s.get("description"),
                }
                for s in sorted(
                    w.get("session_items") or [],
                    key=lambda item: (iso_or_none(item.get("date")) or "", str(item.get("time") or "")),
                )
            ],
        }
        for w in (weeks or [])
    ]
    return {
        "version": REPORT_DATA_VERSION,
        "window": {"start": iso_or_none(q_start), "end": iso_or_none(q_end)},
        "weeks": weeks_payload,
    }
