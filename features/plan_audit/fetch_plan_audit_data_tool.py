"""Plan audit tool for the `plan-audit` skill."""

from datetime import timedelta
from typing import Optional

from google.adk.tools import FunctionTool, ToolContext

from ...integrations.trainingpeaks import tp_calls
from ...shared.calendar_notes import add_notes_to_weeks
from ...shared.dates import get_today_date, iso_date, monday_of, parse_date
from ...shared.long_run_facts import get_or_fetch_volume_history, read_cached_volume_history
from ...shared import ui_channel
from ...shared.parallel_fetch import gather_labeled
from ...shared.runner_identity import profile_user_id
from ...shared.skill_protocol import PLAN_AUDIT_SKILL, with_protocol
from ...shared.tp_payloads import coerce_mcp_payload
from ...shared.weekly_buckets import build_week_buckets
from ...shared.workout_status import split_missed
from .helpers.audit_summary_text import format_events_audit_section, format_plan_audit_summary
from .helpers.long_run_annotations import (
    annotate_long_runs,
    annotate_week_over_week,
    format_goal_context,
)
from .helpers.web_report import AUDIT_REPORT_STATE_KEY, audit_report_data


async def fetch_plan_audit_data(
    tool_context: ToolContext,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    weeks_forward: int = 4,
    weeks_back: int = 1,
) -> str:
    """Multi-week plan audit report (YYYY-MM-DD `start_date`/`end_date`; default 1w back + 4w ahead)."""
    profile = tool_context.state.get("user_profile") or {}
    user_id = profile_user_id(profile)
    today_date = get_today_date()
    q_start = parse_date(start_date) or (today_date - timedelta(weeks=max(0, weeks_back)))
    q_end = parse_date(end_date) or (today_date + timedelta(weeks=weeks_forward))
    start_str, end_str = iso_date(q_start), iso_date(q_end)
    # The ISO week before the first audited week: the reference for its week-over-week change.
    prior_start = monday_of(q_start) - timedelta(weeks=1)
    prior_end = q_start - timedelta(days=1)

    raw = await gather_labeled({
        "workouts": tp_calls.fetch_workouts(tool_context, iso_date(prior_start), end_str),
        "events": tp_calls.fetch_events(tool_context, start_str, end_str),
        "volume cache": read_cached_volume_history(user_id),
        "calendar notes": tp_calls.fetch_notes(tool_context, start_str, end_str),
        "fitness PMC": tp_calls.fetch_fitness(tool_context, iso_date(today_date - timedelta(days=7)), iso_date(today_date)),
    })

    if raw["workouts"] is None:
        # Never audit an empty list in place of data we could not load: the coach would report an
        # empty schedule. (gather_labeled has logged the TrainingPeaks error.)
        return (f"Error: Could not load the TrainingPeaks workouts for {start_str} to {end_str}, so the "
                "schedule cannot be audited. This is a data-loading failure: do NOT tell the runner the "
                "schedule is empty. Say the data could not be loaded and suggest trying again shortly.")
    all_workouts = raw["workouts"]
    # Past sessions never executed are missed: they must not count as done volume in any week.
    done_or_planned, _ = split_missed(all_workouts, today_date)
    weeks = build_week_buckets(done_or_planned, q_start, q_end)
    # A window starting mid-week makes its first week partial: no week-over-week change for it.
    prior_km = None
    if q_start.weekday() == 0:
        prior_weeks = build_week_buckets(done_or_planned, prior_start, prior_end)
        prior_km = sum(w["total_distance_km"] or 0.0 for w in prior_weeks.values())
    add_notes_to_weeks(weeks, raw["calendar notes"] or [])
    week_list = annotate_long_runs(list(weeks.values()), profile)
    annotate_week_over_week(week_list, prior_km)
    if q_start.weekday() != 0 and len(week_list) >= 2:
        first_full = build_week_buckets(done_or_planned, monday_of(q_start), week_list[0]["end_date"])
        first_full_km = sum(w["total_distance_km"] or 0.0 for w in first_full.values())
        annotate_week_over_week(week_list[1:], first_full_km)
    history_entries = await get_or_fetch_volume_history(
        tool_context,
        profile,
        today_date,
        cached_doc=raw["volume cache"],
        prefetched_workouts=all_workouts,
        prefetched_start=prior_start,
    )
    ui_channel.report(tool_context, AUDIT_REPORT_STATE_KEY, audit_report_data(q_start, q_end, week_list))
    daily = coerce_mcp_payload(raw["fitness PMC"]).get("daily_data") or [] if raw["fitness PMC"] else []
    ctl = next((d.get("ctl") for d in reversed(daily) if d.get("ctl") is not None), None)
    goal_context = format_goal_context(ctl, history_entries)
    events_section = format_events_audit_section(raw["events"], all_workouts, profile, q_start, q_end)
    summary = format_plan_audit_summary(week_list, goal_context=goal_context, events_section=events_section)
    if raw["calendar notes"] is None:
        summary += ("\n\n⚠️ Calendar notes unavailable (TrainingPeaks error): travel, illness or other "
                    "calendar notes for this window are not shown above.")
    return with_protocol(summary, PLAN_AUDIT_SKILL)


fetch_plan_audit_data_tool = FunctionTool(fetch_plan_audit_data)
