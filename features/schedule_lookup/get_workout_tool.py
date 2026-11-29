"""Single-workout inspection tool: pulls complete structured steps, paces, rest modes, and notes in one call."""

from datetime import date, timedelta
import re
from typing import Any, Optional

from google.adk.tools import FunctionTool, ToolContext

from ...integrations.trainingpeaks import tp_calls
from ...shared.athlete_settings import sport_thresholds
from ...shared.calendar_notes import format_day_notes
from ...shared.dates import get_today_date, iso_date, parse_date, parse_iso_timestamp
from ...shared.parallel_fetch import gather_labeled
from ...shared.sports import BIKE_SPORTS, NON_TRAINING_SPORTS, RUN_SPORTS, STRENGTH_SPORTS
from ...shared.tp_payloads import coerce_mcp_payload
from ...shared.units import as_float
from ...shared.weekly_buckets import compact_prescription
from ...shared.workout_builder import builder_summary, format_builder_steps, has_builder
from ...shared.workout_status import is_workout_completed

_EXPLICIT_REFRESH_RE = re.compile(r"\b(?:refresh|reload|re-?check|check\s+again|pull\s+up\s+again)\b", re.IGNORECASE)
_PLAN_CODE_LINE_RE = re.compile(r"^plan\s+code\s*:", re.IGNORECASE)
_SPORT_TIERS = ((RUN_SPORTS, 0), (BIKE_SPORTS, 1), (STRENGTH_SPORTS, 3))
_SPORT_FAMILIES = {"run": RUN_SPORTS, "bike": BIKE_SPORTS, "strength": STRENGTH_SPORTS}
_NON_TRAINING = {s.lower() for s in NON_TRAINING_SPORTS}


def resolve_workout_date(date_str: Optional[str] = None, today: Optional[date] = None) -> date:
    """Resolves `date_str` (`YYYY-MM-DD`, `'today'`, `'tomorrow'`, `'yesterday'`) to a `date`."""
    base = today or get_today_date()
    raw = (date_str or "").strip().lower()
    if not raw or raw == "today":
        return base
    if raw == "tomorrow":
        return base + timedelta(days=1)
    if raw == "yesterday":
        return base - timedelta(days=1)
    return parse_date(date_str) or base


def _sport_key(workout: dict) -> str:
    return (workout.get("sport") or "Run").strip().lower()


def _sport_tier(workout: dict) -> int:
    s = _sport_key(workout)
    if s in _NON_TRAINING:
        return 4
    for family, tier in _SPORT_TIERS:
        if s in family:
            return tier
    return 2


def _start_hhmm(start_time: Any) -> Optional[str]:
    raw = str(start_time or "")
    if "T" not in raw:
        return None
    hhmm = raw.split("T", 1)[1][:5]
    return hhmm if len(hhmm) == 5 and hhmm[2] == ":" and hhmm != "00:00" else None


def _start_ts(workout: dict) -> float:
    ts = parse_iso_timestamp(workout.get("start_time") or workout.get("date"))
    return ts.timestamp() if ts else 0.0


def _workout_id_str(workout: dict) -> Optional[str]:
    wid = workout.get("id") or workout.get("workout_id")
    return str(wid) if wid is not None else None


def _matches_sport(workout: dict, sport: str) -> bool:
    want = sport.strip().lower()
    s = _sport_key(workout)
    if want in _SPORT_FAMILIES:
        return s in _SPORT_FAMILIES[want]
    return s == want


def _select_workout(
    day_workouts: list[dict], sport: Optional[str], workout_id: Optional[str]
) -> tuple[Optional[dict], list[dict], bool]:
    """Returns `(primary, others, sport_matched)`."""
    if not day_workouts:
        return None, [], True
    if workout_id:
        want_id = str(workout_id).strip()
        matched = next((w for w in day_workouts if _workout_id_str(w) == want_id), None)
        if matched is not None:
            return matched, [w for w in day_workouts if w is not matched], True

    sport_matched = True
    pool = day_workouts
    if sport and sport.strip():
        filtered = [w for w in day_workouts if _matches_sport(w, sport)]
        if filtered:
            pool = filtered
        else:
            sport_matched = False

    def rank_key(w: dict) -> tuple:
        completed = is_workout_completed(w)
        tss = as_float(w.get("tss_actual" if completed else "tss_planned")) or as_float(w.get("tss")) or 0.0
        dur = as_float(w.get("duration_actual" if completed else "duration_planned")) or 0.0
        return (_sport_tier(w), -tss, -dur, _start_ts(w))

    primary = min(pool, key=rank_key)
    return primary, [w for w in day_workouts if w is not primary], sport_matched


def _format_metrics(workout: dict, *, completed: bool) -> str:
    order = ("actual", "planned") if completed else ("planned", "actual")
    dist = next((as_float(workout.get(f"distance_{k}_km")) for k in order if workout.get(f"distance_{k}_km")), None)
    dur_h = next((as_float(workout.get(f"duration_{k}")) for k in order if workout.get(f"duration_{k}")), None)
    tss = next(
        (as_float(workout.get(f"tss_{k}")) for k in order if workout.get(f"tss_{k}")),
        as_float(workout.get("tss")),
    )
    parts = ["Completed" if completed else "Planned"]
    if hhmm := _start_hhmm(workout.get("start_time")):
        parts.append(hhmm)
    if dist and dist > 0:
        parts.append(f"{round(dist, 2):g} km")
    if dur_h and dur_h > 0:
        parts.append(f"{round(dur_h * 60)}'")
    if tss and tss > 0:
        parts.append(f"TSS {round(tss)}")
    return " · ".join(parts)


def _clean_description_lines(raw_desc: Any, summary_line: Optional[str]) -> list[str]:
    lines = [ln.strip() for ln in str(raw_desc or "").splitlines() if ln.strip()]
    kept: list[str] = []
    for idx, ln in enumerate(lines):
        if _PLAN_CODE_LINE_RE.match(ln):
            continue
        if idx == 0 and summary_line and ln.casefold() == summary_line.strip().casefold():
            continue
        kept.append(ln)
    return kept


def _format_secondary(w: dict) -> str:
    sport = (w.get("sport") or "Run").strip()
    title = str(w.get("title") or sport).strip()
    wid = _workout_id_str(w)
    id_part = f" [{wid}]" if wid else ""
    completed = is_workout_completed(w)
    metrics = _format_metrics(w, completed=completed)
    presc = compact_prescription(w.get("description"))
    presc_part = f" ({presc})" if presc and presc.casefold() != title.casefold() else ""
    return f"{sport} '{title}'{id_part} · {metrics}{presc_part}"


async def get_workout(
    tool_context: ToolContext,
    date_str: Optional[str] = None,
    sport: Optional[str] = None,
    workout_id: Optional[str] = None,
    refresh: bool = False,
) -> str:
    """Single-day workout steps, paces, rest & notes (`date_str` YYYY-MM-DD/'today'; `sport` 'run'|'bike'|'strength' or `workout_id`; `refresh=True` on reload)."""
    user_content = getattr(tool_context, "user_content", None)
    user_text = " ".join(p.text for p in (user_content.parts or []) if p.text).strip() if user_content else ""
    bypass_cache = bool(refresh or _EXPLICIT_REFRESH_RE.search(user_text))
    if bypass_cache:
        tp_calls.invalidate_session_tp_cache(tool_context, include_settings=True)

    preloaded_detail: Optional[dict] = None
    if workout_id and not date_str:
        raw_det = await tp_calls.fetch_workout_detail(tool_context, str(workout_id).strip(), bypass_cache=bypass_cache)
        parsed_det = coerce_mcp_payload(raw_det) if raw_det else {}
        if isinstance(parsed_det, dict) and not parsed_det.get("isError"):
            preloaded_detail = parsed_det
            det_date = parse_date(parsed_det.get("date") or parsed_det.get("start_time"))
            if det_date:
                date_str = iso_date(det_date)

    target_date = resolve_workout_date(date_str)
    day_iso = iso_date(target_date)
    weekday = target_date.strftime("%A")

    raw = await gather_labeled({
        "workouts": tp_calls.fetch_workouts(tool_context, day_iso, day_iso, bypass_cache=bypass_cache),
        "notes": tp_calls.fetch_notes(tool_context, day_iso, day_iso, bypass_cache=bypass_cache),
        "settings": tp_calls.fetch_athlete_settings(tool_context, bypass_cache=bypass_cache),
    })

    if raw["workouts"] is None and preloaded_detail is None:
        return (
            f"Error: Could not load TrainingPeaks workout for {day_iso}. "
            "This is a data-loading failure: do NOT tell the runner no workout is scheduled. "
            "Say the workout could not be loaded and suggest trying again shortly."
        )

    all_day = [
        w for w in (raw["workouts"] or [])
        if parse_date(w.get("date") or w.get("start_time")) == target_date
        and (_sport_key(w) not in _NON_TRAINING or (workout_id and _workout_id_str(w) == str(workout_id).strip()))
    ]
    if preloaded_detail is not None and not any(
        _workout_id_str(w) == _workout_id_str(preloaded_detail) for w in all_day
    ):
        all_day.insert(0, preloaded_detail)

    day_notes = format_day_notes(raw["notes"] or [], target_date)
    header = f"### Workout ({day_iso}, {weekday})"

    if not all_day:
        lines = [header, "", f"No workout scheduled on {day_iso}."]
        if day_notes:
            lines.append(f"* Calendar notes: {' · '.join(day_notes)}")
        return "\n".join(lines)

    primary, others, sport_matched = _select_workout(all_day, sport, workout_id)
    assert primary is not None
    wid = _workout_id_str(primary)
    detail = preloaded_detail if (preloaded_detail and _workout_id_str(preloaded_detail) == wid) else None
    if detail is None and wid:
        raw_det = await tp_calls.fetch_workout_detail(tool_context, wid, bypass_cache=bypass_cache)
        parsed_det = coerce_mcp_payload(raw_det) if raw_det else {}
        if isinstance(parsed_det, dict) and not parsed_det.get("isError"):
            detail = parsed_det

    merged = {**primary, **(detail or {})}
    w_sport = (merged.get("sport") or "Run").strip()
    w_title = str(merged.get("title") or w_sport).strip()
    completed = is_workout_completed(merged)
    id_part = f" [{wid}]" if wid else ""
    metrics_str = _format_metrics(merged, completed=completed)

    lines = [header, ""]
    if not sport_matched and sport:
        lines.append(f"*(No '{sport.strip()}' workout scheduled on {day_iso}; showing the scheduled session below.)*")
    lines.append(f"* {w_sport}: '{w_title}'{id_part} · {metrics_str}")

    structured = merged.get("structured_workout")
    summary_line: Optional[str] = None
    if has_builder(structured):
        thr = sport_thresholds(raw["settings"], w_sport)
        summary_line = builder_summary(structured, thr)
        step_lines = format_builder_steps(structured, thr)
        if step_lines:
            lines.append("  Steps:")
            lines.extend(f"  {sl}" for sl in step_lines)

    desc_lines = _clean_description_lines(merged.get("description"), summary_line)
    if desc_lines:
        lines.append(f"  Description: {' | '.join(desc_lines)}")

    if others:
        lines.append(f"* Also on {day_iso}: {'; '.join(_format_secondary(o) for o in others)}")
    if day_notes:
        lines.append(f"* Calendar notes: {' · '.join(day_notes)}")
    if raw["notes"] is None:
        lines.append("\n⚠️ Calendar notes unavailable (TrainingPeaks error).")
    return "\n".join(lines)


get_workout_tool = FunctionTool(get_workout)
