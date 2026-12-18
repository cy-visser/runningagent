"""Clips freshly fetched TrainingPeaks data to the calendar-year window and compacts race details."""

from __future__ import annotations

from datetime import date
from typing import Any

from ....shared.dates import iso_date, parse_date
from ....shared.units import as_float
from ....shared.workout_status import is_workout_completed


def window_workouts(workouts: list[dict[str, Any]], start: date, end: date) -> list[dict[str, Any]]:
    """Completed workouts dated in `[start, end]` (ids as str, dates as YYYY-MM-DD), sorted by date then id."""
    s_iso, e_iso = iso_date(start), iso_date(end)
    out = []
    for w in workouts or []:
        d_iso = str(w.get("date") or "")[:10]
        if is_workout_completed(w) and s_iso <= d_iso <= e_iso:
            out.append({**w, "date": d_iso, **({"id": str(w["id"])} if w.get("id") is not None else {})})
    return sorted(out, key=lambda w: (w["date"], str(w.get("id") or "")))


def window_events(events: list[dict[str, Any]], start: date, end: date) -> list[dict[str, Any]]:
    """TrainingPeaks events dated in `[start, end]`, sorted by date."""
    def _iso(ev: dict[str, Any]) -> str:
        d = parse_date(ev.get("eventDate") or ev.get("date"))
        return iso_date(d) if d else ""
    s_iso, e_iso = iso_date(start), iso_date(end)
    return sorted((ev for ev in events or [] if isinstance(ev, dict) and s_iso <= _iso(ev) <= e_iso), key=_iso)


def window_health(health: dict[str, list[tuple[date, float]]], start: date, end: date) -> dict[str, list[tuple[date, float]]]:
    """Dated HRV / RHR / sleep values in `[start, end]`, one per day, sorted."""
    out: dict[str, list[tuple[date, float]]] = {}
    for key in ("hrv", "rhr", "sleep"):
        by_day = {d: v for d, v in (health or {}).get(key) or [] if start <= d <= end}
        out[key] = sorted(by_day.items())
    return out


def window_daily_pmc(daily_pmc: list[dict[str, Any]], start: date, end: date) -> list[dict[str, Any]]:
    """Daily `{'date', 'ctl', 'tss'}` rows in `[start, end]` (rows without CTL dropped), sorted."""
    s_iso, e_iso = iso_date(start), iso_date(end)
    by_day: dict[str, dict[str, Any]] = {}
    for row in daily_pmc or []:
        d_str = str(row.get("date") or "")[:10]
        ctl = as_float(row.get("ctl"))
        if s_iso <= d_str <= e_iso and ctl is not None:
            by_day[d_str] = {"date": d_str, "ctl": ctl, "tss": as_float(row.get("tss")) or 0.0}
    return [by_day[d] for d in sorted(by_day)]


def compact_race_detail(detail: dict[str, Any]) -> dict[str, Any]:
    """Extracts only the lightweight fields `enrich_races_with_details` consumes."""
    metrics = detail.get("metrics") if isinstance(detail.get("metrics"), dict) else {}
    hr = as_float(detail.get("avg_hr")) or as_float(metrics.get("avg_hr")) or as_float(metrics.get("heart_rate_avg"))
    comment = str(detail.get("new_comment") or "").strip()[:120] or None
    return {
        "avg_hr": hr,
        "new_comment": comment,
        "metrics": {
            "duration_actual": as_float(metrics.get("duration_actual")),
            "distance_actual_km": as_float(metrics.get("distance_actual_km")),
        },
    }
