from datetime import date, datetime
import re
from typing import Optional

from ....shared.calendar_notes import truncate_note
from ....shared.health_metrics import format_recovery_metrics
from ....shared.running_dynamics import FORM_FIT_WEEKS, format_late_fade_lines, format_ref_pace
from .metrics_tables import format_fitness_pmc
from .weekly_totals import format_weekly_totals


# Weather is only worth the coach's attention when it plausibly moved HR / pace.
NOTABLE_FEELS_HOT_C, NOTABLE_FEELS_COLD_C, NOTABLE_WIND_KMH, NOTABLE_PRECIP_MM = 20.0, 0.0, 20.0, 0.5
_FEELS_RE = re.compile(r"feels (-?\d+(?:\.\d+)?)\s*°C")
_WIND_RE = re.compile(r"wind (\d+(?:\.\d+)?) km/h")
_PRECIP_RE = re.compile(r"(\d+(?:\.\d+)?) mm")


def _num_match(pattern: re.Pattern, text: str) -> Optional[float]:
    m = pattern.search(text)
    return float(m.group(1)) if m else None


def _run_time_weather(snippet: Optional[str]) -> str:
    """Hourly conditions (drops the redundant `| [Day: ...]`) only when notable (hot, cold, windy or wet)."""
    text = str(snippet).split(" | [Day:", 1)[0] if snippet else ""
    feels, wind, precip = (_num_match(r, text) for r in (_FEELS_RE, _WIND_RE, _PRECIP_RE))
    notable = (
        (feels is not None and (feels > NOTABLE_FEELS_HOT_C or feels < NOTABLE_FEELS_COLD_C))
        or (wind is not None and wind >= NOTABLE_WIND_KMH)
        or (precip is not None and precip > NOTABLE_PRECIP_MM)
    )
    return text if notable else ""


def _short_date(value: object, with_time: bool = False) -> str:
    """'Tue 13 Oct' (or 'Tue 13 Oct 07:30' when a non-midnight time is known); raw text on parse failure."""
    raw = str(value or "").strip()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw
    out = dt.strftime("%a %d %b")
    if with_time and len(raw) > 10 and dt.strftime("%H:%M") != "00:00":
        out += dt.strftime(" %H:%M")
    return out


def _latest(metrics_data: dict, key: str, unit: str) -> str:
    vals = metrics_data.get(key) or []
    return f"{round(vals[-1], 1):g}{unit}" if vals else f"n/a{unit}"


def format_completed_workouts(
    workouts_past: Optional[list[dict]],
    weather_map: Optional[dict[str, str]] = None,
) -> str:
    """Formats past completed workouts across all sports with optional embedded run-time weather."""
    if workouts_past is None:
        return ""
    completed_items = []
    weather_map = weather_map or {}
    for w in workouts_past:
        sport = w.get("sport", "Workout")
        w_id = w.get("id", "")
        w_title = w.get("title") or sport
        start_time = w.get("start_time")
        time_identifier = start_time or w.get("date", "")
        time_display = _short_date(time_identifier, with_time=True)
        dist_km = round(w.get("distance_actual_km") or 0.0, 1)
        dur_hrs = w.get("duration_actual")
        dur_str = f" | Dur: {round(dur_hrs, 2)}h" if dur_hrs and isinstance(dur_hrs, (int, float)) else ""
        dist_str = f": {dist_km}km" if dist_km > 0 else ""
        actual_tss = w.get("tss_actual") or w.get("tss") or 0

        wx = _run_time_weather(weather_map.get(str(start_time))) if start_time else ""
        wx_str = f" [Weather: {wx}]" if wx else ""  # only notable conditions

        completed_items.append(
            f"- [{sport}] '{w_title}' [{w_id}] on {time_display}{dist_str}{dur_str} | TSS: {actual_tss}{wx_str}"
        )
    return "\n".join(completed_items) if completed_items else "No completed sessions found."


def format_planned_workouts(workouts_future: Optional[list[dict]]) -> str:
    """Formats upcoming scheduled workouts across all sports compactly."""
    if workouts_future is None:
        return ""
    upcoming_items = []
    for w in workouts_future:
        sport = w.get("sport", "Workout")
        w_id = w.get("id", "")
        w_title = w.get("title") or sport
        planned_km = round(w.get("distance_planned_km") or 0.0, 1)
        planned_tss = w.get("tss_planned") or 0
        date_str = str(w.get("date", ""))[:10]
        date_display = _short_date(date_str)
        dist_str = f": {planned_km}km" if planned_km > 0 else ""
        upcoming_items.append(
            f"- [{sport}] '{w_title}' [{w_id}] on {date_display}{dist_str} | Planned TSS: {planned_tss}"
        )
    return "\n".join(upcoming_items) if upcoming_items else "No upcoming workouts planned."


def format_calendar_notes(notes_list: Optional[list[dict]]) -> str:
    """Formats runner calendar notes and context compactly."""
    if notes_list is None:
        return ""
    notes_summary_list = []
    for n in notes_list:
        n_date = str(n.get("date", ""))[:10]
        date_display = _short_date(n_date)
        n_title = n.get("title") or "Note"
        n_desc = truncate_note(n.get("description") or "")
        desc_str = f" | {n_desc}" if n_desc else ""
        notes_summary_list.append(f"- {date_display}: {n_title}{desc_str}")
    return "\n".join(notes_summary_list) if notes_summary_list else "No calendar notes."


def format_checkin_dynamics(dynamics: Optional[dict]) -> str:
    """Facts-only pace-matched 4-wk form vs prior 4-wk + 14d late-run drift."""
    if not dynamics:
        return ""
    lines: list[str] = []
    now, prev = dynamics.get("now") or {}, dynamics.get("prev") or {}
    if now:
        ref = format_ref_pace(now.get("ref_pace_s"))
        bits: list[str] = []
        if now.get("gct_ms") is not None:
            delta = (
                f" ({now['gct_ms'] - prev['gct_ms']:+.0f} ms vs prior {FORM_FIT_WEEKS} wk)"
                if prev.get("gct_ms") is not None else ""
            )
            bits.append(f"GCT `{now['gct_ms']:.0f} ms`{delta}")
        if now.get("vert_ratio_pct") is not None:
            delta = (
                f" ({now['vert_ratio_pct'] - prev['vert_ratio_pct']:+.2f} pp vs prior {FORM_FIT_WEEKS} wk)"
                if prev.get("vert_ratio_pct") is not None else ""
            )
            bits.append(f"Vert Ratio `{now['vert_ratio_pct']:.1f}%`{delta}")
        if now.get("cadence") is not None:
            bits.append(f"Cadence `{now['cadence']:.0f} spm`")
        if now.get("stride_m") is not None:
            bits.append(f"Stride `{now['stride_m']:.2f} m`")
        if now.get("vert_osc_cm") is not None:
            bits.append(f"Vert Osc `{now['vert_osc_cm']:.1f} cm`")
        if bits:
            at = f" @ `{ref}`" if ref else ""
            lines.append(f"- Pace-matched form{at} (last {FORM_FIT_WEEKS} wk): " + " | ".join(bits))

    lines.extend(format_late_fade_lines(dynamics.get("late_fade"), "Late-run mechanical drift (last 14d)"))
    return "\n".join(lines)


def compile_checkin_summary(
    lookback_days: int,
    lookahead_days: int,
    workouts_past: Optional[list[dict]],
    workouts_future: Optional[list[dict]],
    metrics_data: Optional[dict],
    fitness_data: Optional[dict],
    notes_list: Optional[list[dict]],
    weather_map: Optional[dict[str, str]] = None,
    race_projection: Optional[dict] = None,
    weekly_totals: Optional[list[dict]] = None,
    recovery_baseline: Optional[str] = None,
    lt_paces: Optional[dict] = None,
    dynamics: Optional[dict] = None,
    layoff_info: Optional[tuple[date, Optional[int]]] = None,
) -> str:
    """Compiles a complete, unified Check-In Summary payload for the check-in-report skill."""
    parts = ["### Weekly Check-In Training & Physiological Report\n"]

    if fitness_data is not None:
        pmc_text = format_fitness_pmc(fitness_data, race_projection, lt_paces)
        if layoff_info and layoff_info[1]:
            pmc_text += f"- Layoff context: {layoff_info[1]} consecutive run-free days before resuming {layoff_info[0].isoformat()}.\n"
        parts.append(
            f"**1. Fitness PMC Trends, Goal Race Projection & Trajectory (Past {lookback_days} days):**\n"
            f"{pmc_text}\n"
        )

    if metrics_data is not None:
        if recovery_baseline:
            # The dated facts line already carries the 5-day vs 28-day deltas: only the latest values are added.
            recovery = (f"- Latest: {_latest(metrics_data, 'hrv', ' ms HRV')}, {_latest(metrics_data, 'rhr', ' bpm RHR')}, "
                        f"{_latest(metrics_data, 'sleep', ' h sleep')}\n"
                        f"- 5-day vs 28-day baseline, recent hard effort & load (pre-computed facts): {recovery_baseline}")
        else:
            recovery = format_recovery_metrics(metrics_data)
        parts.append(f"**2. Autonomic & Physiological Recovery Trends (Past {lookback_days} days):**\n{recovery}\n")

    if weekly_totals is not None:
        parts.append(f"**3. Weekly Totals (completed, pre-computed; do not recompute):**\n{format_weekly_totals(weekly_totals)}\n")

    if workouts_past is not None:
        parts.append(f"**4. Completed Workouts & Environmental Context (Past {lookback_days} days):**\n{format_completed_workouts(workouts_past, weather_map)}\n")

    if notes_list is not None:
        parts.append(f"**5. Calendar & Travel Notes:**\n{format_calendar_notes(notes_list)}\n")

    if workouts_future is not None:
        parts.append(f"**6. Upcoming Scheduled Workouts (Next {lookahead_days} days):**\n{format_planned_workouts(workouts_future)}\n")

    dyn_block = format_checkin_dynamics(dynamics)
    if dyn_block:
        parts.append(f"**Running Dynamics (pace-matched 4-wk vs prior 4-wk & 14d late-run drift):**\n{dyn_block}\n")

    return "\n".join(parts)
