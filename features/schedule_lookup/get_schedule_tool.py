"""Lightweight TrainingPeaks schedule view tool across 1 to 6 weeks (no report card, no SKILL.md)."""

from datetime import date, timedelta
import re
from typing import Optional

from google.adk.tools import FunctionTool, ToolContext

from ...integrations.trainingpeaks import tp_calls
from ...shared.calendar_notes import add_notes_to_weeks
from ...shared.dates import get_today_date, iso_date, monday_of, parse_date
from ...shared.parallel_fetch import gather_labeled
from ...shared.weekly_buckets import build_week_buckets, format_week_sessions

MAX_SCHEDULE_DAYS = 42  # <= 6 weeks; full blocks use fetch_plan_audit_data + plan-audit
_EXPLICIT_REFRESH_RE = re.compile(r"\b(?:refresh|reload|re-?check|check\s+again|pull\s+up\s+again)\b", re.IGNORECASE)


def resolve_schedule_window(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> tuple[date, date, bool]:
    """Resolves `(q_start, q_end, clamped)` using `get_schedule`'s ISO-week default and 6-week cap."""
    today_date = get_today_date()
    q_start = parse_date(start_date) or monday_of(today_date)
    q_end = parse_date(end_date) or (q_start + timedelta(days=6))
    if q_end < q_start:
        q_start, q_end = q_end, q_start
    max_end = q_start + timedelta(days=MAX_SCHEDULE_DAYS - 1)
    clamped = q_end > max_end
    if clamped:
        q_end = max_end
    return q_start, q_end, clamped


def _format_schedule_week_header(w: dict) -> str:
    start: date = w["start_date"]
    end: date = w["end_date"]
    km = round(w.get("total_distance_km") or 0.0, 1)
    tss = round(w.get("total_tss") or 0.0)
    splits = [f"{w.get('easy_count', 0)}E/{w.get('quality_count', 0)}Q"]
    if w.get("bike_count"):
        splits.append(f"{w['bike_count']} Bike")
    if w.get("strength_count"):
        splits.append(f"{w['strength_count']} Str")
    if w.get("other_sport_count"):
        splits.append(f"{w['other_sport_count']} Oth")
    lr_km = round(w.get("long_km") or 0.0, 1)
    lr_part = f" · LR {lr_km:g} km" if lr_km > 0 else ""
    return f"* **{iso_date(start)} – {end.strftime('%b %d')}**: {km} km · TSS {tss} · {', '.join(splits)}{lr_part}"


async def get_schedule(
    tool_context: ToolContext,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    refresh: bool = False,
) -> str:
    """1-6w workout & note schedule view (default current Mon-Sun; YYYY-MM-DD `start_date`/`end_date`; `refresh=True` on reload)."""
    q_start, q_end, clamped = resolve_schedule_window(start_date, end_date)
    user_content = getattr(tool_context, "user_content", None)
    user_text = " ".join(p.text for p in (user_content.parts or []) if p.text).strip() if user_content else ""
    bypass_cache = bool(refresh or _EXPLICIT_REFRESH_RE.search(user_text))
    if bypass_cache:
        tp_calls.invalidate_session_tp_cache(tool_context, include_settings=True)

    start_str, end_str = iso_date(q_start), iso_date(q_end)
    raw = await gather_labeled({
        "workouts": tp_calls.fetch_workouts(tool_context, start_str, end_str, bypass_cache=bypass_cache),
        "calendar notes": tp_calls.fetch_notes(tool_context, start_str, end_str, bypass_cache=bypass_cache),
    })

    if raw["workouts"] is None:
        return (
            f"Error: Could not load TrainingPeaks workouts for {start_str} to {end_str}. "
            "This is a data-loading failure: do NOT tell the runner the calendar is empty. "
            "Say the calendar could not be loaded and suggest trying again shortly."
        )

    weeks = build_week_buckets(raw["workouts"], q_start, q_end)
    add_notes_to_weeks(weeks, raw["calendar notes"] or [])

    lines = [f"### Schedule ({start_str} – {end_str})", ""]
    for w in weeks.values():
        lines.append(_format_schedule_week_header(w))
        sessions_line = format_week_sessions(
            w.get("session_items") or [],
            show_prescriptions=True,
            force_planned_ids=True,
        )
        lines.append(f"  Sessions: {sessions_line}" if sessions_line else "  Sessions: none scheduled")
        if w.get("notes"):
            lines.append(f"  Notes: {' · '.join(w['notes'])}")
    if clamped:
        lines.append(f"\n*(Capped to {MAX_SCHEDULE_DAYS} days ending {end_str}.)*")
    if raw["calendar notes"] is None:
        lines.append("\n⚠️ Calendar notes unavailable (TrainingPeaks error).")
    return "\n".join(lines)


get_schedule_tool = FunctionTool(get_schedule)
