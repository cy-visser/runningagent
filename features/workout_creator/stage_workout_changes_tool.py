"""Tool that stages proposed workout / note changes (1 to 150+ items) for the "Update TrainingPeaks" button."""

import asyncio
import json
import logging
import uuid
from datetime import date
from typing import Any, Optional, Union

from google.adk.tools import FunctionTool, ToolContext
from opentelemetry import trace

from ...integrations.trainingpeaks import tp_calls
from ...shared.athlete_settings import sport_thresholds
from ...shared.dates import get_today_date, iso_date, parse_date
from ...shared.session_codes.session_codes import code_sport, normalize as normalize_code
from ...shared.session_state import count_invocation_attempts, wrote_text_this_turn
from ...shared.sports import RUN_SPORTS
from ...shared.tp_payloads import coerce_mcp_payload
from ...shared.ui_channel import reply
from ...shared.workout_builder import compact_builder, needs_builder
from ...shared.workout_upsert import CALENDAR_UNAVAILABLE_TEXT, run_throttled
from .helpers.compact_changes import expand_change_entries
from .helpers.staged_changes import (
    BUILDER_CHECK,
    BUILDER_COACH,
    KIND_EVENT,
    KIND_NOTE,
    KIND_WORKOUT,
    STAGED_CHANGES_STATE_KEY,
    change_label,
    compact_staged_line,
    drop_reverted_staged_updates,
    finalize_builders,
    is_edit_only,
    resolve_changes,
    staged_dates,
)

logger = logging.getLogger(__name__)

_AMBIGUOUS_MESSAGE = (
    "Some changes were not staged: ask the runner which item to change or delete for each `ambiguous` entry and "
    "stage the full set again with its workout_id (a note: its exact title), or +create / create=true to add a session."
)
_NOT_FOUND_MESSAGE = (
    "Some changes were not staged: the `not_found` items do not exist in TrainingPeaks. Use the [workout_id] of the "
    "planned session from this conversation, or date_str + sport (or from_date_str + sport to move; note: date_str + "
    "title), and stage the full set again."
)
_REFUSED_MESSAGE = "Completed workouts are never deleted: tell the runner which `refused` entries stay."
_NEEDS_RETRY_TAIL = (
    "Ready items and `message` from this turn are kept automatically—re-send ONLY the `needs_structure` entries "
    "(omit `message` and distance_km/duration_minutes) and do not ask the runner."
)
_NEEDS_CODE_FIX_MESSAGE = (
    "Nothing was staged: fix the session `code` for each `needs_structure` entry "
    "(e.g. 'E 8 +strides', 'T 2x15\\' r2\\'', 'L 22 +6@M', 'RACE 15k @4:35 Name', 'B 60\\' Z2'). "
    + _NEEDS_RETRY_TAIL
)
_STRUCTURE_SCHEMA_HINT = (
    "Nothing was staged: every Run/Bike workout you create, or whose distance/duration you change, needs a session "
    "`code` (e.g. 'E 8 +strides', 'T 2x15\\' r2\\'', 'L 22 +6@M', 'RACE 15k @4:35 Name', 'B 60\\' Z2') or complete `structure` "
    "(when `current_structure` is given and only one step changes, copy untouched blocks verbatim). "
    'Fallback `structure` schema (only for custom WU/CD, ladders, or `current_structure` edits): '
    '{"steps":[step|{"type":"repetition","reps":N,"steps":[work,rest]}]} '
    '(primaryIntensityMetric: omit for run pace; "percentOfThresholdHr"|bike "percentOfFtp"); '
    'step={"name","intensityClass":"warmUp"|"active"|"rest"|"coolDown"|"other","distance_m"|"duration_seconds",'
    '"pace":"M:SS-M:SS"|"intensity_min"+"intensity_max"}. '
)
_NEEDS_STRUCTURE_MESSAGE = _STRUCTURE_SCHEMA_HINT + _NEEDS_RETRY_TAIL
# Rejected (needs_structure) staging attempts allowed in one turn before the app stops the retries.
MAX_NEEDS_STRUCTURE_ATTEMPTS = 3
MAX_STAGED_PREVIEW_LINES = 12
_ATTEMPTS_STATE_KEY = "temp:needs_structure_attempts"
_TP_CACHE_STATE_KEY = "temp:staging_tp_cache"
_READY_DRAFT_STATE_KEY = "temp:staging_ready_draft"


def staged_text(staged: int) -> str:
    noun = "change" if staged == 1 else "changes"
    return f"📋 {staged} {noun} staged. Review them below and press **Update TrainingPeaks** to apply."


def builder_not_staged_text(needs_structure: list[dict]) -> str:
    lines = ["⚠️ **Nothing was staged:** I could not write an exact workout builder for:"]
    lines += [f"- {n.get('date_str')} · {n.get('title')}: {n.get('why')}" for n in needs_structure]
    lines += ["", "Ask me again, ideally with the exact session (reps, lengths, target paces)."]
    return "\n".join(lines)


def staged_reply(tool_context: ToolContext, message: str, staged: list[dict]) -> str:
    """The turn's closing reply: the coach's message (if not already written as text) + the coded line."""
    text = (message or "").strip()
    if wrote_text_this_turn(tool_context):
        text = ""  # already shown above the table; never twice
    elif not text and not is_edit_only(staged):
        # Content changes without reasoning: still one call (no follow-up), but visible in traces.
        trace.get_current_span().set_attribute("coach.staged_without_message", True)
    line = staged_text(len(staged))
    return f"{text}\n\n{line}" if text else line


def _slot_key(item: dict) -> tuple:
    wid = str(item.get("workout_id") or "").strip()
    if wid:
        return ("wid", wid)
    day = str(item.get("date") or item.get("date_str") or "")[:10]
    kind = str(item.get("kind") or KIND_WORKOUT).strip().lower()
    if kind == KIND_NOTE:
        return ("note", day, str(item.get("title") or "").strip().lower())
    if kind == KIND_EVENT:
        return ("event", day, str(item.get("name") or item.get("title") or "").strip().lower())
    inferred = code_sport(item.get("code")) if item.get("code") else None
    sport = str(item.get("sport") or inferred or "run").strip().lower()
    from_day = str(item.get("from_date_str") or "")[:10]
    if from_day:
        return ("move", from_day, day, sport)
    return ("slot", day, sport)


async def _planned_workouts(tool_context: ToolContext, days: list[date], cache: dict) -> Optional[list[dict]]:
    if not days:
        return []
    start_s, end_s = iso_date(min(days)), iso_date(max(days))
    if (
        isinstance(cache.get("workouts"), list)
        and str(cache.get("w_start") or "") <= start_s
        and str(cache.get("w_end") or "") >= end_s
    ):
        return cache["workouts"]
    try:
        workouts = await tp_calls.fetch_workouts(tool_context, min(days), max(days))
        cache.update({"workouts": workouts, "w_start": start_s, "w_end": end_s})
        return workouts
    except Exception as e:  # None: never diff against a calendar we could not read (apply would duplicate)
        logger.warning("Planned workouts unavailable for staging: %s", e)
        return None


async def _planned_notes(tool_context: ToolContext, days: list[date], cache: dict) -> list[dict]:
    if not days:
        return []
    start_s, end_s = iso_date(min(days)), iso_date(max(days))
    if (
        isinstance(cache.get("notes"), list)
        and str(cache.get("n_start") or "") <= start_s
        and str(cache.get("n_end") or "") >= end_s
    ):
        return cache["notes"]
    try:
        notes = await tp_calls.fetch_notes(tool_context, min(days), max(days))
        cache.update({"notes": notes, "n_start": start_s, "n_end": end_s})
        return notes
    except Exception as e:  # the note delete is then reported back as not found
        logger.warning("Calendar notes unavailable for staging: %s", e)
        return []


async def _planned_events(tool_context: ToolContext, days: list[date], cache: dict) -> Optional[list[dict]]:
    if not days:
        return []
    start_s, end_s = iso_date(min(days)), iso_date(max(days))
    if (
        isinstance(cache.get("events"), list)
        and str(cache.get("e_start") or "") <= start_s
        and str(cache.get("e_end") or "") >= end_s
    ):
        return cache["events"]
    try:
        events = await tp_calls.fetch_events(tool_context, min(days), max(days))
        cache.update({"events": events, "e_start": start_s, "e_end": end_s})
        return events
    except Exception as e:  # None: an existing event would be created twice
        logger.warning("Calendar events unavailable for staging: %s", e)
        return None


async def _athlete_settings(tool_context: ToolContext, wanted: bool, cache: dict) -> Any:
    if not wanted:
        return None
    if cache.get("has_settings"):
        return cache.get("settings")
    try:
        settings = await tp_calls.fetch_athlete_settings(tool_context)
        cache.update({"has_settings": True, "settings": settings})
        return settings
    except Exception as e:  # pace targets then cannot be converted; those changes go back to the coach
        logger.warning("Athlete settings unavailable for staging: %s", e)
        return None


async def _current_workout(tool_context: ToolContext, workout_id: str) -> tuple[str, Optional[dict]]:
    try:
        data = coerce_mcp_payload(await tp_calls.fetch_workout_detail(tool_context, workout_id))
    except Exception as e:  # never write over a builder we could not read
        logger.warning("Workout %s unavailable for staging: %s", workout_id, e)
        return workout_id, None
    return workout_id, (data if isinstance(data, dict) and not data.get("isError") else None)


async def _current_workouts(tool_context: ToolContext, workout_ids: list[str], cache: dict) -> dict[str, dict]:
    cached_details: dict[str, dict] = cache.setdefault("details", {})
    missing = [w for w in dict.fromkeys(workout_ids) if w not in cached_details]
    if missing:
        pairs = await run_throttled(missing, lambda w: _current_workout(tool_context, w))
        cached_details.update({w: d for w, d in pairs if d})
    return {w: cached_details[w] for w in dict.fromkeys(workout_ids) if w in cached_details}


def _compact_needs_structure(entries: list[dict]) -> list[dict]:
    """Drops redundant `reason` and null `current_structure` keys to keep retry payloads lean."""
    return [
        {
            k: v
            for k, v in entry.items()
            if not (k == "reason" and v == "needs_structure") and not (k == "current_structure" and v is None)
        }
        for entry in entries
    ]


def _needs_structure_message(entries: list[dict]) -> str:
    code_only = all(
        (why := str(n.get("why") or "")).startswith("invalid code ")
        and "`structure`" not in why
        and n.get("current_structure") is None
        for n in entries
    )
    return _NEEDS_CODE_FIX_MESSAGE if code_only else _NEEDS_STRUCTURE_MESSAGE


def _compact_for_state(change: dict, settings_raw: Any) -> dict:
    """Session state keeps builders without their derived geometry (restored at apply, see workout_upsert)."""
    native = change.get("structured_workout")
    if not isinstance(native, dict) or "polyline" not in native:
        return change
    thr = {"threshold_speed": sport_thresholds(settings_raw, change.get("sport")).get("threshold_speed")}
    compact = compact_builder(native, thr)
    return {**change, "structured_workout": compact, "builder_thr": thr} if compact else change


def _preview_staged_lines(staged: list[dict]) -> list[str]:
    lines = [compact_staged_line(c) for c in staged[:MAX_STAGED_PREVIEW_LINES]]
    extra = len(staged) - MAX_STAGED_PREVIEW_LINES
    if extra > 0:
        lines.append(f"... +{extra} more staged on the runner's card")
    return lines


async def stage_workout_changes(
    tool_context: ToolContext, changes: list[Union[str, dict[str, Any]]], message: str = ""
) -> str:
    """Stages workout/note/event edits; why in `message` (omit on move/rename).
`changes`: '2026-12-01: I 6x400 @4:10-4:15 w90"; delete strength' | '2026-12-25 -> 2026-12-26: run' | 'delete id=<wid>' | '2026-12-19: note Title | Text' | '2026-10-31: event B RunningRoad 10k Name | goal=42:30' (or {"date_str","title","structure":{"steps":[{"name","intensityClass":"warmUp|active|rest|coolDown","distance_m"|"duration_seconds","pace"}]}}).
Codes: E (+strides),R,L (+seg@pace),T,I,Rp,M,P,H,F,RACE,EVENT,REST,B (Z2|@SS|@T|@VO2),S (heavy-lower|full|core-hips|plyo|mobility),X (swim|walk); r2'|w90"; am|mid|pm; +create,-strides."""
    invocation = getattr(tool_context, "invocation_id", None)
    saved_cache = tool_context.state.get(_TP_CACHE_STATE_KEY)
    tp_cache: dict[str, Any] = (
        dict(saved_cache)
        if isinstance(saved_cache, dict) and saved_cache.get("invocation") == invocation
        else {"invocation": invocation, "details": {}}
    )
    tp_cache["details"] = dict(tp_cache.get("details") or {})

    saved_draft = tool_context.state.get(_READY_DRAFT_STATE_KEY)
    draft = saved_draft if isinstance(saved_draft, dict) and saved_draft.get("invocation") == invocation else None

    raw = expand_change_entries(changes)
    workout_raw = [c for c in raw if str(c.get("kind") or KIND_WORKOUT).lower() not in (KIND_NOTE, KIND_EVENT)]
    event_raw = [c for c in raw if str(c.get("kind") or "").lower() == KIND_EVENT]
    note_deletes = [c for c in raw if str(c.get("kind") or "").lower() == KIND_NOTE and c.get("delete")]
    days = staged_dates(workout_raw)
    event_days = staged_dates(event_raw)
    wants_settings = any(
        not c.get("delete")
        and (
            parse_date(str(c.get("date_str") or c.get("date") or "")) is not None
            or bool(str(c.get("workout_id") or "").strip())
        )
        and normalize_code(c.get("code")).upper() != "REST"
        and (
            bool(c.get("structure"))
            or needs_builder(code_sport(c.get("code")) or c.get("sport"))
            or (not c.get("sport") and not c.get("code") and bool(c.get("from_date_str") or c.get("workout_id")))
        )
        for c in workout_raw
    )
    # Explicit ids are read with the calendar (throttled): a move to another date still knows the session it moves.
    explicit_ids = [
        str(c["workout_id"]).strip()
        for c in workout_raw
        if str(c.get("workout_id") or "").strip() and not c.get("code")
    ]
    workouts, settings_raw, details, notes, existing_events = await asyncio.gather(
        _planned_workouts(tool_context, days, tp_cache),
        _athlete_settings(tool_context, wants_settings, tp_cache),
        _current_workouts(tool_context, explicit_ids, tp_cache),
        _planned_notes(tool_context, staged_dates(note_deletes), tp_cache),
        _planned_events(tool_context, event_days, tp_cache),
    )
    if workouts is None or existing_events is None:
        reply(tool_context, CALENDAR_UNAVAILABLE_TEXT)
        return json.dumps({"staged": 0, "reason": "calendar_unavailable"}, ensure_ascii=False, separators=(",", ":"))

    profile = tool_context.state.get("user_profile") or {}
    staged, problems = resolve_changes(raw, workouts, details, notes, events=existing_events, profile=profile)
    # `BUILDER_CODE` builds deterministic workouts/strides directly from the code (zero per-workout tp_get_workout
    # calls, scaling cleanly to 150+ workouts); only custom `structure`, totals checks, or moves fetch details.
    to_check = [str(c["workout_id"]) for c in staged
                if c.get("workout_id") and str(c["workout_id"]) not in details
                and (c.get("builder") == BUILDER_CHECK
                     or (c.get("builder") == BUILDER_COACH
                         and str(c.get("sport") or "").lower() in RUN_SPORTS)
                     or (change_label(c) == "Moved" and needs_builder(c.get("sport"))))]
    if to_check:
        details = {**details, **await _current_workouts(tool_context, to_check, tp_cache)}
    staged, needs_structure, totals_notes = finalize_builders(
        staged, settings_raw, details, profile=profile, today=get_today_date()
    )
    staged = [_compact_for_state(c, settings_raw) for c in staged]

    if draft and draft.get("ready"):
        touched = {_slot_key(c) for c in (*staged, *needs_structure, *problems)}
        kept = [prev for prev in draft["ready"] if _slot_key(prev) not in touched]
        if kept:
            staged = sorted([*kept, *staged], key=lambda c: (c["date"], c["kind"]))
            kept_dates = {c["date"][:10] for c in kept}
            kept_notes = [n for n in (draft.get("totals_notes") or []) if n.get("date") in kept_dates]
            totals_notes = [*kept_notes, *totals_notes]
        if not message and draft.get("message"):
            message = draft["message"]
        all_days = [d for d in (parse_date(c.get("date")) for c in staged) if d]
        days = sorted({*days, *all_days})

    not_found = [p for p in problems if p.get("reason") in ("workout_not_found", "note_not_found", "event_not_found")]
    refused = [p for p in problems if p.get("reason") == "cannot_delete_completed"]
    ambiguous = [p for p in problems if p not in not_found and p not in refused]

    result: dict[str, Any] = {"staged": 0}
    if needs_structure:
        # Never stage a partial set the runner could apply: keep ready items in temp draft and re-stage only fixes.
        result.update({
            "needs_structure": _compact_needs_structure(needs_structure),
            "ready": len(staged),
            "message": _needs_structure_message(needs_structure),
        })
        if count_invocation_attempts(tool_context, _ATTEMPTS_STATE_KEY) >= MAX_NEEDS_STRUCTURE_ATTEMPTS:
            result["give_up"] = True
            tool_context.state[_TP_CACHE_STATE_KEY] = None
            tool_context.state[_READY_DRAFT_STATE_KEY] = None
            reply(tool_context, builder_not_staged_text(needs_structure))  # stops the retries
        else:
            tool_context.state[_TP_CACHE_STATE_KEY] = tp_cache
            tool_context.state[_READY_DRAFT_STATE_KEY] = {
                "invocation": invocation,
                "ready": staged,
                "totals_notes": totals_notes,
                "message": message,
            }
    else:
        tool_context.state[_TP_CACHE_STATE_KEY] = tp_cache if problems else None
        tool_context.state[_READY_DRAFT_STATE_KEY] = None
        prev_staged = tool_context.state.get(STAGED_CHANGES_STATE_KEY)
        staged, reverted_dates = drop_reverted_staged_updates(staged, prev_staged)
        if reverted_dates:
            result["reverted_untouched"] = reverted_dates
        if staged:
            staged_id = str(uuid.uuid4())
            tool_context.state[STAGED_CHANGES_STATE_KEY] = {"staged_id": staged_id, "changes": staged}
            result.update({
                "staged": len(staged),
                "staged_id": staged_id,
                "changes": _preview_staged_lines(staged),
                "message": "Staged (unapplied; re-staging replaces this card—omit untouched TP dates).",
            })
            if totals_notes:
                result["totals_from_builder"] = totals_notes
            strides = [c["date"][:10] for c in staged[:MAX_STAGED_PREVIEW_LINES] if c.get("strides_added")]
            if strides:
                result["strides_added"] = strides
            if not problems:
                # One model call: the coach's message (unless already written as text) + the coded line end the turn.
                reply(tool_context, staged_reply(tool_context, message, staged))
        elif reverted_dates and not problems:
            tool_context.state[STAGED_CHANGES_STATE_KEY] = None
            result["message"] = "Cleared unapplied staged edits; workouts remain as currently planned in TrainingPeaks."
    messages = [result["message"]] if needs_structure else []
    if ambiguous:
        result["ambiguous"] = ambiguous
        messages.append(_AMBIGUOUS_MESSAGE)
    if not_found:
        result["not_found"] = not_found
        messages.append(_NOT_FOUND_MESSAGE)
    if refused:
        result["refused"] = refused
        messages.append(_REFUSED_MESSAGE)
    if messages:
        result["message"] = " ".join(messages)
    if not staged and not problems and not needs_structure and not result.get("reverted_untouched"):
        result["message"] = "No changes given; nothing staged."
    all_window_days = sorted({*days, *event_days})
    if all_window_days:
        result["window"] = f"{iso_date(min(all_window_days))}..{iso_date(max(all_window_days))}"
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


stage_workout_changes_tool = FunctionTool(stage_workout_changes)
