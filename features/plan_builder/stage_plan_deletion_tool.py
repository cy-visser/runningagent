"""Internal zero-LLM tool that stages a preview of upcoming planned workouts to delete from TrainingPeaks.

Registered via `InternalTool` (never shown to the LLM) and invoked by the `plan-builder:delete` quick
action. Nothing is deleted here: it stages a `mode="delete"` `staged_training_plan` payload carrying
an exact allowlist of previewed workout/event IDs, which `apply_training_plan` removes week by week
only after the runner confirms in the UI.
"""

import json
import uuid
from datetime import timedelta
from typing import Any

from google.adk.tools import FunctionTool, ToolContext

from ...integrations.trainingpeaks import tp_calls
from ...shared.dates import get_today_date, iso_date, monday_of, parse_date
from ...shared.goal_plan import goal_list, race_day
from ...shared.parallel_fetch import gather_labeled
from ...shared.race_events import event_date_iso, event_priority, format_event_summary, is_running_event
from ...shared.ui_channel import reply
from ...shared.workout_upsert import ACTION_DELETE, KIND_EVENT
from .helpers.plan_diff import ACTION_KEEP, diff_week
from .helpers.plan_expand import MAX_WEEKS, MODE_DELETE, block_goal_for_plan, expand_week
from .helpers.plan_summary_text import (
    CALENDAR_UNAVAILABLE_TEXT,
    PAST_DELETE_WINDOW_TEXT,
    delete_staged_text,
    nothing_to_delete_text,
)
from .helpers.web_payload import STAGED_PLAN_STATE_KEY, staged_plan_payload, week_payload


def _error_reply(tool_context: ToolContext, message: str, reason: str) -> str:
    reply(tool_context, f"⚠️ {message}")
    return json.dumps({"staged": 0, "reason": reason}, ensure_ascii=False, separators=(",", ":"))


def _event_row(ev: dict[str, Any], ev_date: str, delete_events: bool) -> dict[str, Any]:
    ev_id = str(ev.get("id") or "").strip() or None
    action = ACTION_DELETE if (delete_events and ev_id) else ACTION_KEEP
    return {
        "date": ev_date,
        "name": str(ev.get("name") or "Race Event"),
        "kind": KIND_EVENT,
        "action": action,
        "event_id": ev_id,
        "event_type": ev.get("event_type") or ev.get("eventType"),
        "priority": ev.get("priority") or event_priority(ev),
        "summary": format_event_summary(ev),
    }


async def stage_plan_deletion(
    tool_context: ToolContext,
    start_date: str,
    end_date: str,
    delete_events: bool = False,
) -> str:
    """Stages a read-only deletion preview for uncompleted planned Run, Strength, and Bike workouts."""
    start = parse_date(str(start_date or "").strip())
    end = parse_date(str(end_date or "").strip())
    if start is None or end is None:
        return _error_reply(tool_context, "Please provide valid YYYY-MM-DD start and end dates.", "invalid_dates")
    if end < start:
        return _error_reply(
            tool_context,
            f"End date ({iso_date(end)}) must be on or after start date ({iso_date(start)}).",
            "invalid_range",
        )

    today = get_today_date()
    if end < today:
        reply(tool_context, PAST_DELETE_WINDOW_TEXT)
        return json.dumps({"staged": 0, "reason": "past_window"}, ensure_ascii=False, separators=(",", ":"))

    effective_start = max(start, today)
    w1_mon = monday_of(effective_start)
    n_weeks = (monday_of(end) - w1_mon).days // 7 + 1
    if n_weeks > MAX_WEEKS:
        return _error_reply(
            tool_context,
            f"Deletion window cannot exceed {MAX_WEEKS} ISO weeks (selected: {n_weeks}).",
            "window_too_long",
        )

    start_s, end_s = iso_date(effective_start), iso_date(end)
    remove_events = bool(delete_events)
    raw = await gather_labeled({
        "workouts": tp_calls.fetch_workouts(tool_context, start_s, end_s, bypass_cache=True),
        "events": tp_calls.fetch_events(tool_context, start_s, end_s, bypass_cache=True),
    })
    workouts = raw.get("workouts")
    events = raw.get("events")
    if workouts is None or (remove_events and events is None):
        reply(tool_context, CALENDAR_UNAVAILABLE_TEXT)
        return json.dumps({"staged": 0, "reason": "calendar_unavailable"}, ensure_ascii=False, separators=(",", ":"))

    event_rows = sorted(
        (
            _event_row(ev, ev_d, remove_events)
            for ev in (events or [])
            if isinstance(ev, dict) and is_running_event(ev)
            and (ev_d := event_date_iso(ev)) and start_s <= ev_d <= end_s
        ),
        key=lambda r: (r["date"], r["name"]),
    )
    delete_event_ids = sorted({r["event_id"] for r in event_rows if r["action"] == ACTION_DELETE and r["event_id"]})
    events_kept = sum(1 for r in event_rows if r["action"] == ACTION_KEEP)

    profile = tool_context.state.get("user_profile") or {}
    unmarks_goals = [
        str(g.get("training_goal") or g.get("race_name") or iso_date(r_day))
        for g in goal_list(profile)
        if g.get("planned") and (r_day := race_day(g)) is not None and effective_start <= r_day <= end
    ]

    kept_spec_weeks: list[dict[str, Any]] = []
    payload_weeks: list[dict[str, Any]] = []
    delete_workout_ids: set[str] = set()
    for i in range(1, n_weeks + 1):
        mon = w1_mon + timedelta(weeks=i - 1)
        wk_start_s, wk_end_s = iso_date(mon), iso_date(mon + timedelta(days=6))
        spec_week = {"week": i, "phase": "", "focus": "", "days": {}}
        expanded = expand_week(spec_week, mon, {}, effective_start, None, end)
        changes = [
            c for c in diff_week(expanded, workouts, MODE_DELETE)
            if c["action"] == ACTION_DELETE and c.get("workout_id")
        ]
        has_del_event = any(
            r["action"] == ACTION_DELETE and wk_start_s <= r["date"] <= wk_end_s
            for r in event_rows
        )
        if not changes and not has_del_event:
            continue
        delete_workout_ids.update(str(c["workout_id"]) for c in changes)
        kept_spec_weeks.append(spec_week)
        payload_weeks.append(week_payload(expanded, changes))

    if not payload_weeks:
        reply(tool_context, nothing_to_delete_text(start_s, end_s, unmarks_goals))
        return json.dumps({"staged": 0, "reason": "empty"}, ensure_ascii=False, separators=(",", ":"))

    block_goal = block_goal_for_plan(profile, effective_start, end)
    title = (
        str(block_goal["training_goal"])
        if block_goal and block_goal.get("training_goal")
        else f"Planned block · {start_s} → {end_s}"
    )
    spec: dict[str, Any] = {
        "start_date": start_s,
        "end_date": end_s,
        "mode": MODE_DELETE,
        "title": title,
        "weeks": kept_spec_weeks,
        "events": [],
        "delete_events": remove_events,
        "delete_workout_ids": sorted(delete_workout_ids),
        "delete_event_ids": delete_event_ids,
    }
    staged_id = str(uuid.uuid4())
    staged = staged_plan_payload(
        staged_id, spec, {}, payload_weeks, title, events=event_rows, unmarks_goals=unmarks_goals
    )
    tool_context.state[STAGED_PLAN_STATE_KEY] = staged
    reply(
        tool_context,
        delete_staged_text(staged["totals"], events_deleted=len(delete_event_ids), events_kept=events_kept),
    )
    return json.dumps({
        "staged_id": staged_id,
        "mode": MODE_DELETE,
        "total_weeks": len(payload_weeks),
        "delete_workouts": len(delete_workout_ids),
        "delete_events": len(delete_event_ids),
        "kept_events": events_kept,
    }, ensure_ascii=False, separators=(",", ":"))


stage_plan_deletion_tool = FunctionTool(stage_plan_deletion)
