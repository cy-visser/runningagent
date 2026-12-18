"""Plan context tool for the `plan-builder` skill: everything the coach needs to plan a block in one call."""

from datetime import date, timedelta

from google.adk.tools import FunctionTool, ToolContext

from ...integrations.trainingpeaks import tp_calls
from ...shared.dates import get_today_date, iso_date, monday_of, parse_date
from ...shared.goal_plan import current_goal, next_unplanned_goal, race_day, snap_new_block_start
from ...shared.long_run_facts import get_or_fetch_volume_history, read_cached_volume_history
from ...shared.parallel_fetch import gather_labeled
from ...shared.runner_identity import profile_user_id
from ...shared.tp_payloads import coerce_mcp_payload
from ...shared.session_codes.pace_zones import resolve_zones
from .helpers.plan_context_text import (
    PLAN_CONTEXT_STATE_KEY,
    TEMP_PLAN_EVENTS_KEY,
    TEMP_PLAN_WORKOUTS_KEY,
    latest_fitness,
    plan_context_text,
)
from .helpers.plan_expand import MAX_WEEKS, MODES

DEFAULT_WEEKS = 12
PRECEDING_PLANNED_WEEKS = 4
PRECEDING_MIN_LEAD_WEEKS = 2


def resolve_plan_context_window(
    profile: dict, today: date, start_date: str = "", end_date: str = "", mode: str = "new"
) -> tuple[date, date, str]:
    """Resolves `(start, end, mode)` using the same defaults and weekend snapping as `fetch_plan_context`."""
    mode = mode if mode in MODES else "new"
    raw_start = str(start_date or "").strip()
    raw_end = str(end_date or "").strip()
    parsed_start = parse_date(raw_start) if raw_start else None
    if raw_start and parsed_start is None:
        raise ValueError(f"start_date must be a valid YYYY-MM-DD date (got {raw_start!r}).")
    parsed_end = parse_date(raw_end) if raw_end else None
    if raw_end and parsed_end is None:
        raise ValueError(f"end_date must be a valid YYYY-MM-DD date (got {raw_end!r}).")
    target = next_unplanned_goal(profile, today)
    default_start = target["window_start"] if target else monday_of(today) + timedelta(weeks=1)
    start = parsed_start or default_start
    race = target["window_end"] if target and not raw_start else race_day(current_goal(profile, start))
    end = parsed_end or (race if race and race > start else start + timedelta(weeks=DEFAULT_WEEKS, days=-1))
    if end < start:
        raise ValueError(f"end_date ({iso_date(end)}) must be on or after start_date ({iso_date(start)}).")
    if mode == "new":
        start = snap_new_block_start(start, end)
    end = min(end, monday_of(start) + timedelta(weeks=MAX_WEEKS, days=-1))
    return start, end, mode


async def fetch_plan_context(
    tool_context: ToolContext, start_date: str = "", end_date: str = "", mode: str = "new"
) -> str:
    """Loads zones, history, and calendar to build or overhaul a plan.

    Args:
        start_date: YYYY-MM-DD start (default: next unplanned goal start).
        end_date: YYYY-MM-DD end (default: race date or 12w).
        mode: 'new' or 'overhaul' (unlisted planned sessions removed).
    """
    profile = tool_context.state.get("user_profile") or {}
    user_id = profile_user_id(profile)
    today = get_today_date()
    try:
        start, end, mode = resolve_plan_context_window(profile, today, start_date, end_date, mode)
    except ValueError as exc:
        return f"Error: {exc}"

    capped_goal = None
    if not str(end_date or "").strip():
        target = next_unplanned_goal(profile, today) if not str(start_date or "").strip() else None
        candidate = target or current_goal(profile, start)
        cand_race = race_day(candidate) if candidate else None
        if cand_race and cand_race > end:
            capped_goal = candidate

    w1_mon = monday_of(start)
    today_mon = monday_of(today)
    preceding_start = (
        max(today_mon + timedelta(weeks=1), w1_mon - timedelta(weeks=PRECEDING_PLANNED_WEEKS))
        if w1_mon > today_mon + timedelta(weeks=PRECEDING_MIN_LEAD_WEEKS)
        else None
    )
    fetch_w_start = preceding_start or w1_mon
    w_start, w_end = iso_date(w1_mon), iso_date(end)
    fetch_w_start_s = iso_date(fetch_w_start)
    raw = await gather_labeled({
        "settings": tp_calls.fetch_athlete_settings(tool_context),
        "volume cache": read_cached_volume_history(user_id),
        "workouts": tp_calls.fetch_workouts(tool_context, fetch_w_start_s, w_end),
        "events": tp_calls.fetch_events(tool_context, w_start, w_end),
        "notes": tp_calls.fetch_notes(tool_context, w_start, w_end),
        "fitness": tp_calls.fetch_fitness(tool_context, iso_date(today - timedelta(days=7)), iso_date(today)),
    })
    history_entries = await get_or_fetch_volume_history(
        tool_context,
        profile,
        today,
        cached_doc=raw["volume cache"],
        prefetched_workouts=raw["workouts"],
        prefetched_start=fetch_w_start if raw["workouts"] is not None else None,
    )
    fitness = latest_fitness(coerce_mcp_payload(raw["fitness"]).get("daily_data")) if raw["fitness"] else None
    zones = resolve_zones(raw["settings"], profile, today, target_date=end)
    tool_context.state[PLAN_CONTEXT_STATE_KEY] = {
        "start_date": iso_date(start),
        "end_date": iso_date(end),
        "mode": mode,
        "today": iso_date(today),
        "zones": zones,
    }
    if raw["workouts"] is not None:
        tool_context.state[TEMP_PLAN_WORKOUTS_KEY] = {
            "start": fetch_w_start_s,
            "end": w_end,
            "workouts": raw["workouts"],
        }
    if raw["events"] is not None:
        tool_context.state[TEMP_PLAN_EVENTS_KEY] = {
            "start": w_start,
            "end": w_end,
            "events": raw["events"],
        }
    return plan_context_text(
        profile, start, end, mode, zones, history_entries, raw["workouts"],
        raw["notes"], fitness, events=raw["events"],
        capped_goal=capped_goal, preceding_start=preceding_start,
    )


fetch_plan_context_tool = FunctionTool(fetch_plan_context)
