"""Tool that turns the coach's session-code plan into exact sessions, diffs them with the calendar and stages them."""

import json
import logging
import uuid
from typing import Any, Optional

from google.adk.tools import FunctionTool, ToolContext
from opentelemetry import trace

from ...integrations.trainingpeaks import tp_calls
from ...shared.dates import get_today_date, iso_date, parse_date
from ...shared.parallel_fetch import gather_labeled
from ...shared.session_state import count_invocation_attempts, wrote_text_this_turn
from ...shared.training_times import default_session_times
from ...shared.ui_channel import reply
from ...shared.workout_upsert import ACTION_DELETE, CALENDAR_UNAVAILABLE_TEXT
from ...shared.session_codes.pace_zones import resolve_zones
from .helpers.plan_context_text import PLAN_CONTEXT_STATE_KEY, TEMP_PLAN_EVENTS_KEY, TEMP_PLAN_WORKOUTS_KEY
from .helpers.plan_diff import diff_events, diff_week
from .helpers.plan_expand import (
    MODE_DELETE,
    block_goal_for_plan,
    effective_plan_end,
    expand_plan,
    merge_weeks,
    normalize_plan,
    plan_window,
    resolve_plan_events,
)
from .helpers.plan_summary_text import (
    ERRORS_MESSAGE,
    give_up_text,
    staged_reply,
)
from .helpers.web_payload import STAGED_PLAN_STATE_KEY, staged_plan_payload, week_payload

logger = logging.getLogger(__name__)

# Rejected (errors) staging attempts allowed in one turn before the app stops the retries.
MAX_PLAN_ATTEMPTS = 2
_ATTEMPTS_STATE_KEY = "temp:plan_attempts"
MAX_ERRORS_SHOWN = 20


def _rejected(tool_context: ToolContext, errors: list[dict]) -> str:
    result: dict[str, Any] = {"staged": 0, "errors": errors[:MAX_ERRORS_SHOWN], "message": ERRORS_MESSAGE}
    if len(errors) > MAX_ERRORS_SHOWN:
        result["more_errors"] = len(errors) - MAX_ERRORS_SHOWN
    if count_invocation_attempts(tool_context, _ATTEMPTS_STATE_KEY) >= MAX_PLAN_ATTEMPTS:
        result["give_up"] = True
        reply(tool_context, give_up_text(errors))  # stops the retries
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def _title(spec: dict, profile: dict, weeks: int) -> str:
    if spec.get("title"):
        return spec["title"]
    start = parse_date(spec.get("start_date")) or plan_window(spec)[0]
    goal = block_goal_for_plan(profile, start, effective_plan_end(spec))
    unit = "week" if weeks == 1 else "weeks"
    if goal and goal.get("training_goal"):
        return f"{goal['training_goal']} · {weeks} {unit}"
    return f"Training block · {weeks} {unit}"


async def stage_training_plan(
    tool_context: ToolContext, plan: dict[str, Any], message: str = "", base_staged_id: str = ""
) -> str:
    """Stages a full multi-week block after Build Plan context (`plan`, `message`, optional `base_staged_id`); use `stage_workout_changes` for edits to an existing plan."""
    state = tool_context.state
    profile = state.get("user_profile") or {}
    today = get_today_date()
    context = state.get(PLAN_CONTEXT_STATE_KEY) or {}
    base: Optional[dict] = None
    if base_staged_id:
        base = state.get(STAGED_PLAN_STATE_KEY)
        if (
            not isinstance(base, dict)
            or base.get("mode") == MODE_DELETE
            or (base_staged_id != "current" and base.get("staged_id") != base_staged_id)
        ):
            return json.dumps({"staged": 0, "message": (
                "base_staged_id is not the current staged plan: stage the full plan without base_staged_id.")},
                ensure_ascii=False, separators=(",", ":"))
        defaults = {
            "start_date": base["spec"]["start_date"],
            "end_date": base["spec"].get("end_date"),
            "mode": base["spec"]["mode"],
        }
    else:
        defaults = {
            "start_date": context.get("start_date"),
            "end_date": context.get("end_date"),
            "mode": context.get("mode"),
        }
    spec, errors = normalize_plan(plan, defaults)
    if base and not errors:
        spec = merge_weeks(base["spec"], spec)
    if not errors and not spec["weeks"]:
        errors.append({"week": None, "day": None, "code": None, "why": "the plan has no weeks"})
    if errors:
        return _rejected(tool_context, errors)
    if not base:
        # A plan edit keeps the times it was staged with (merge_weeks keeps the base spec's keys).
        spec["times"] = default_session_times(profile)

    start, _ = plan_window(spec)
    end = effective_plan_end(spec)
    start_s, end_s = iso_date(start), iso_date(end)
    target_end = parse_date(spec.get("end_date")) or end
    cached_end = context.get("end_date")
    cached_zones = (
        context.get("zones")
        if isinstance(context.get("zones"), dict)
        and context.get("today") == iso_date(today)
        and (not cached_end or cached_end == iso_date(target_end))
        else None
    )
    cached_w = state.get(TEMP_PLAN_WORKOUTS_KEY)
    reuse_workouts = (
        cached_w["workouts"]
        if isinstance(cached_w, dict)
        and isinstance(cached_w.get("workouts"), list)
        and str(cached_w.get("start") or "") <= start_s
        and str(cached_w.get("end") or "") >= end_s
        else None
    )
    cached_e = state.get(TEMP_PLAN_EVENTS_KEY)
    reuse_events = (
        cached_e["events"]
        if isinstance(cached_e, dict)
        and isinstance(cached_e.get("events"), list)
        and str(cached_e.get("start") or "") <= start_s
        and str(cached_e.get("end") or "") >= end_s
        else None
    )
    fetches: dict[str, Any] = {}
    if reuse_workouts is None:
        fetches["workouts"] = tp_calls.fetch_workouts(tool_context, start_s, end_s)
    if reuse_events is None:
        fetches["events"] = tp_calls.fetch_events(tool_context, start_s, end_s)
    if not base and cached_zones is None:
        fetches["settings"] = tp_calls.fetch_athlete_settings(tool_context)
    raw = await gather_labeled(fetches) if fetches else {}
    workouts = reuse_workouts if reuse_workouts is not None else raw.get("workouts")
    existing_events = reuse_events if reuse_events is not None else (raw.get("events") or [])
    if workouts is None:
        # Never diff against a calendar we could not read: that would create duplicates.
        reply(tool_context, CALENDAR_UNAVAILABLE_TEXT)
        return json.dumps(
            {"staged": 0, "message": "The calendar could not be read; the runner was told to retry."},
            ensure_ascii=False, separators=(",", ":"),
        )
    # A plan edit keeps the zones it was staged with, so unchanged weeks expand identically.
    zones = (
        base["zones"]
        if base
        else (cached_zones or resolve_zones(raw.get("settings"), profile, today, target_date=target_end))
    )

    weeks, errors = expand_plan(spec, zones, today)
    resolved_events, event_errors = resolve_plan_events(spec, profile, today)
    errors.extend(event_errors)
    if errors:
        return _rejected(tool_context, errors)
    spec["events"] = resolved_events

    diffs = [diff_week(w, workouts, spec["mode"]) for w in weeks]
    # Apply deletes only these previewed workouts (as the deletion preview does).
    spec["delete_workout_ids"] = sorted(
        {d["workout_id"] for week_diffs in diffs for d in week_diffs if d["action"] == ACTION_DELETE and d.get("workout_id")})
    payload_weeks = [week_payload(w, d) for w, d in zip(weeks, diffs)]
    payload_events = diff_events(resolved_events, existing_events)
    staged_id = str(uuid.uuid4())
    staged = staged_plan_payload(
        staged_id, spec, zones, payload_weeks, _title(spec, profile, len(weeks)), events=payload_events
    )
    state[STAGED_PLAN_STATE_KEY] = staged

    wrote_text = wrote_text_this_turn(tool_context)
    text = "" if wrote_text else (message or "").strip()
    if not text and not wrote_text:
        trace.get_current_span().set_attribute("coach.staged_without_message", True)
    reply(tool_context, staged_reply(text, staged["totals"]))  # one call: message + coded line end the turn
    totals = staged["totals"]
    return json.dumps({
        "staged_id": staged_id,
        "total_weeks": totals["weeks"],
        "sessions": totals["sessions"],
        "events": len(payload_events),
        "counts": {k: totals[k] for k in ("create", "update", "delete", "keep")},
        "message": "Staged. The runner sees the plan card with Apply to TrainingPeaks; the turn has ended.",
    }, ensure_ascii=False, separators=(",", ":"))


stage_training_plan_tool = FunctionTool(stage_training_plan)
