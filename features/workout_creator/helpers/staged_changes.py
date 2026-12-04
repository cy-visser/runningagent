"""Staged workout / note changes: schema, resolution against TrainingPeaks and confirmation tables.

The coach never writes to TrainingPeaks directly. `stage_workout_changes` resolves each proposed
change (create or update, which workout it replaces) against ONE fetch of the planned calendar and
stores the set in session state; the web app shows it with an "Update TrainingPeaks" button.
`apply_staged_changes` writes the set in code, and the confirmation is rendered here, without an LLM.
"""

from datetime import date
import re
from typing import Any, Optional

from ....shared.athlete_settings import sport_family, sport_thresholds
from ....shared.dates import get_today_date, iso_date, parse_date
from ....shared.goal_plan import current_goal, goal_list, race_day
from ....shared.race_events import (
    event_date_iso,
    event_snapshot,
    format_event_summary,
    is_running_event,
    match_event_for_date,
    normalize_event_spec,
)
from ....shared.session_codes.pace_zones import resolve_zones
from ....shared.session_codes.session_codes import (
    CodeError,
    build_session,
    code_sport,
    normalize as normalize_code,
)
from ....shared.sports import RUN_SPORTS
from ....shared.strides import ADDED, build_strides, ensure_strides, is_quality_run, strides_index
from ....shared.units import as_float
from ....shared.workout_builder import (
    builder_summary,
    builder_totals,
    coach_structure_from,
    has_builder,
    main_target_text,
    needs_builder,
    parse_coach_structure,
)
from ....shared.workout_status import is_workout_completed
from ....shared.workout_upsert import (
    ACTION_CREATE,
    ACTION_DELETE,
    ACTION_UPDATE,
    KIND_EVENT,
    KIND_NOTE,
    KIND_WORKOUT,
)

# Persisted session state (read by apply_staged_changes and forwarded to the web card).
STAGED_CHANGES_STATE_KEY = "staged_workout_changes"
# Set when a staged set is applied; the web marks that card as applied.
APPLIED_CHANGES_STATE_KEY = "applied_workout_changes"

# What a Run/Bike/coded change needs before it can be staged (internal marker, removed by finalize_builders).
BUILDER_COACH = "coach"      # the coach sent a structure: convert it exactly
BUILDER_CODE = "code"        # the coach sent a compact session code: compile it in Python
BUILDER_MISSING = "missing"  # new workout without a structure: back to the coach
BUILDER_CHECK = "check"      # distance/duration changed without a structure: fetch the current builder

_NUMERIC_FIELDS = ("duration_minutes", "distance_km", "tss_planned")
_TOTAL_FIELDS = ("distance_km", "duration_minutes")
# Card detail line when a workout has no builder: the description, cut to this many characters.
DESCRIPTION_SUMMARY_CHARS = 140
DISTANCE_TOL_KM = 0.05
DURATION_TOL_MIN = 1.0
# Coach totals further than this from the builder totals are reported back (the builder wins).
TOTALS_NOTE_REL = 0.05
# Beyond this the builder and the coach disagree on the session: it goes back to the coach.
TOTALS_BLOCK_REL = 0.10


_WHOLE_FIELDS = ("duration_minutes", "tss_planned")


def _number(value: Any, field: Optional[str] = None) -> Optional[float]:
    """Whole numbers for duration and TSS (`field` in _WHOLE_FIELDS), one decimal otherwise (distance)."""
    try:
        if value is None or value == "":
            return None
        return round(float(value)) if field in _WHOLE_FIELDS else round(float(value), 1)
    except (TypeError, ValueError):
        return None


def _totals_changed(change: dict, planned_km: Any, planned_hours: Any) -> bool:
    """True when the change sets a distance (not for bike: builders are timed) or duration that differs
    from the planned workout's."""
    distance = change.get("distance_km")
    if distance is not None and sport_family(change.get("sport")) != "bike":
        old = as_float(planned_km)
        if old is None or abs(distance - old) > DISTANCE_TOL_KM:
            return True
    duration = change.get("duration_minutes")
    if duration is not None:
        old = as_float(planned_hours)
        if old is None or abs(duration - old * 60.0) > DURATION_TOL_MIN:
            return True
    return False


def _mark_update_builder(change: dict, existing: Optional[dict]) -> None:
    """An update without a structure keeps the builder unless its distance/duration changes."""
    if change.get("builder") != BUILDER_MISSING:
        return
    no_totals = change.get("duration_minutes") is None and (
        change.get("distance_km") is None or sport_family(change.get("sport")) == "bike")
    if no_totals or (existing is not None and not _totals_changed(
        change, existing.get("distance_planned_km"), existing.get("duration_planned")
    )):
        change.pop("builder")  # move, rename or description edit: TrainingPeaks keeps the builder
    else:
        change["builder"] = BUILDER_CHECK


def _same_sport_planned(workouts: list[dict], day: str, sport: str) -> list[dict]:
    """Planned (not completed) workouts of `sport` on ISO date `day`."""
    sport_lower = sport.strip().lower()
    return [
        w for w in workouts
        if iso_date(parse_date(w.get("date") or w.get("start_time"))) == day
        and not is_workout_completed(w)
        and (w.get("sport") or "").strip().lower() == sport_lower
    ]


def staged_dates(raw_changes: list[dict]) -> list[date]:
    """Parsed target and source (`from_date_str`) dates of the raw changes (unparseable dates are skipped)."""
    raw_vals = (
        val
        for c in raw_changes
        for val in (c.get("date_str") or c.get("date"), c.get("from_date_str"))
        if val
    )
    return [d for d in (parse_date(str(v)) for v in raw_vals) if d]


def description_summary(text: Any) -> Optional[str]:
    """First non-empty line of a workout description, cut to DESCRIPTION_SUMMARY_CHARS (card detail line)."""
    line = next((ln.strip() for ln in str(text or "").splitlines() if ln.strip()), "")
    if not line:
        return None
    return line if len(line) <= DESCRIPTION_SUMMARY_CHARS else line[: DESCRIPTION_SUMMARY_CHARS - 1].rstrip() + "…"


def existing_from_detail(detail: Optional[dict]) -> Optional[dict]:
    """A `tp_get_workout` payload in the `tp_get_workouts` list shape (planned values top level)."""
    if not detail:
        return None
    metrics = detail.get("metrics") or {}
    out = dict(detail)
    for key in ("distance_planned_km", "duration_planned", "tss_planned"):
        if out.get(key) is None and metrics.get(key) is not None:
            out[key] = metrics[key]
    return out


def replaces_snapshot(existing: Optional[dict]) -> Optional[dict]:
    """The planned values of the workout an update replaces (Current column of the web card), or None."""
    if not existing:
        return None
    hours = as_float(existing.get("duration_planned"))
    day = parse_date(existing.get("date") or existing.get("start_time"))
    snapshot = {
        "title": existing.get("title"),
        "date": iso_date(day) if day else None,
        "sport": existing.get("sport"),
        "distance_km": _number(existing.get("distance_planned_km")),
        "duration_minutes": _number(hours * 60.0, "duration_minutes") if hours else None,
        "tss_planned": _number(existing.get("tss_planned"), "tss_planned"),
    }
    summary = description_summary(existing.get("description"))
    if summary:
        snapshot["description_summary"] = summary
    return snapshot


def _inherit_unchanged(change: dict) -> None:
    """An update shows the session it keeps: the title and planned totals the coach did not set come
    from the current workout. They are listed in `inherited` and never written (TrainingPeaks keeps them)."""
    snapshot = change.get("replaces")
    if not snapshot:
        return
    inherited = []
    if not change.get("title") and snapshot.get("title"):
        change["title"] = snapshot["title"]
        inherited.append("title")
    for field in _NUMERIC_FIELDS:
        if change.get(field) is None and snapshot.get(field) is not None:
            change[field] = snapshot[field]
            inherited.append(field)
    if inherited:
        change["inherited"] = inherited
    if not change.get("description") and snapshot.get("description_summary"):
        change["description_summary"] = snapshot["description_summary"]


def _item_day(item: dict) -> Optional[str]:
    day = parse_date(item.get("date") or item.get("start_time"))
    return iso_date(day) if day else None


def _title_matches(items: list[dict], title: str) -> list[dict]:
    """Items whose title contains `title` (case-insensitive); all items when none does."""
    needle = title.lower()
    narrowed = [i for i in items if needle and needle in str(i.get("title") or "").lower()]
    return narrowed or items


def _is_completed(target: dict, listed: Optional[dict]) -> bool:
    """Calendar entry first, then the `tp_get_workout` flag, then its recorded actuals."""
    if listed:
        return is_workout_completed(listed)
    if "completed" in target:
        return bool(target["completed"])
    return is_workout_completed(target) or is_workout_completed(target.get("metrics") or {})


def _delete_note(day: Optional[str], title: str, notes: list[dict]) -> tuple[Optional[dict], Optional[dict]]:
    """(staged note delete, problem): the single note on `day` (narrowed by title)."""
    matches = _title_matches([n for n in notes if _item_day(n) == day], title)
    if not day or not matches:
        return None, {"reason": "note_not_found", "date_str": day, "title": title}
    if len(matches) > 1:
        return None, {"reason": "ambiguous_note", "date_str": day, "title": title,
                      "candidates": [{"title": n.get("title")} for n in matches]}
    note = matches[0]
    return {"kind": KIND_NOTE, "action": ACTION_DELETE, "note_id": str(note.get("id") or ""), "date": day,
            "title": note.get("title") or "Note", "description_summary": description_summary(note.get("description"))}, None


def _delete_workout(
    raw: dict, day: Optional[str], title: str, workouts: list[dict], by_id: dict, details_by_id: dict
) -> tuple[Optional[dict], Optional[dict]]:
    """(staged workout delete, problem): the workout by id, else the single planned one on `day`
    (optionally of `sport`, narrowed by title). Completed workouts are never deleted."""
    workout_id = str(raw.get("workout_id") or "").strip()
    sport = str(raw.get("sport") or "").strip().lower()
    if workout_id:
        detail = existing_from_detail(details_by_id.get(workout_id))
        target = {**(by_id.get(workout_id) or {}), **{k: v for k, v in (detail or {}).items() if v is not None}}
        if not target:
            return None, {"reason": "workout_not_found", "workout_id": workout_id, "title": title}
        target.setdefault("id", workout_id)
    else:
        on_day = [w for w in workouts if _item_day(w) == day
                  and (not sport or str(w.get("sport") or "").strip().lower() == sport)]
        planned = _title_matches([w for w in on_day if not is_workout_completed(w)], title)
        if not planned:
            reason = "cannot_delete_completed" if on_day else "workout_not_found"
            return None, {"reason": reason, "date_str": day, "sport": raw.get("sport"), "title": title}
        if len(planned) > 1:
            return None, {"reason": "needs_workout_id", "date_str": day, "sport": raw.get("sport"),
                          "title": title or "Planned workout",
                          "candidates": [{"workout_id": str(w.get("id") or ""), "title": w.get("title"),
                                          "sport": w.get("sport")} for w in planned]}
        target = planned[0]
    if _is_completed(target, by_id.get(str(target["id"]))):
        return None, {"reason": "cannot_delete_completed", "workout_id": str(target["id"]), "title": target.get("title")}
    snapshot = replaces_snapshot(target) or {}
    return {"kind": KIND_WORKOUT, "action": ACTION_DELETE, "workout_id": str(target["id"]),
            "date": snapshot.get("date") or day or "", "sport": target.get("sport"),
            "title": target.get("title") or "Planned workout", "replaces": snapshot}, None


def _delete_event(
    raw: dict, day: Optional[str], title: str, events: list[dict]
) -> tuple[Optional[dict], Optional[dict]]:
    """(staged event delete, problem): event by id or single matching running event on `day`."""
    ev_id = str(raw.get("event_id") or "").strip()
    if ev_id:
        match = next((e for e in events if str(e.get("id") or "") == ev_id), None)
        if not match:
            return None, {"reason": "event_not_found", "event_id": ev_id, "date_str": day, "title": title}
        return {
            "kind": KIND_EVENT, "action": ACTION_DELETE, "event_id": ev_id,
            "date": event_date_iso(match) or day or "", "name": match.get("name") or title or "Event",
            "title": match.get("name") or title or "Event",
            "replaces": event_snapshot(match),
            "description_summary": format_event_summary(match),
        }, None
    on_day = [e for e in events if is_running_event(e) and event_date_iso(e) == day]
    matches = _title_matches([{"title": e.get("name"), "_ev": e} for e in on_day], title)
    if not day or not matches:
        return None, {"reason": "event_not_found", "date_str": day, "title": title}
    if len(matches) > 1:
        return None, {"reason": "ambiguous_event", "date_str": day, "title": title,
                      "candidates": [{"event_id": str(m["_ev"].get("id") or ""), "name": m["title"]} for m in matches]}
    ev = matches[0]["_ev"]
    return {
        "kind": KIND_EVENT, "action": ACTION_DELETE, "event_id": str(ev.get("id") or ""),
        "date": day, "name": ev.get("name") or "Event", "title": ev.get("name") or "Event",
        "replaces": event_snapshot(ev),
        "description_summary": format_event_summary(ev),
    }, None


def _block_goal_for_event_date(profile: Optional[dict], day_iso: str) -> Optional[dict]:
    d = parse_date(day_iso)
    if not d or not profile:
        return None
    for block in goal_list(profile):
        if race_day(block) == d:
            return block
    cur = current_goal(profile, d)
    r = race_day(cur)
    return cur if r and r >= d else None


def resolve_changes(
    raw_changes: list[dict],
    workouts: list[dict],
    details_by_id: Optional[dict[str, dict]] = None,
    notes: Optional[list[dict]] = None,
    events: Optional[list[dict]] = None,
    profile: Optional[dict] = None,
) -> tuple[list[dict], list[dict]]:
    """Resolves raw coach changes against the planned calendar (workouts, notes, and race events)."""
    details_by_id = details_by_id or {}
    events_list = events or []
    by_id = {str(w.get("id")): w for w in workouts if w.get("id") is not None}
    staged: list[dict] = []
    problems: list[dict] = []
    for raw in raw_changes:
        if not isinstance(raw, dict):
            problems.append({"reason": "invalid", "change": raw})
            continue
        raw_date = str(raw.get("date_str") or raw.get("date") or raw.get("eventDate") or "")
        day = parse_date(raw_date)
        title = str(raw.get("title") or raw.get("name") or "").strip()
        raw_kind = str(raw.get("kind") or "").strip().lower()
        kind = KIND_NOTE if raw_kind == KIND_NOTE else (KIND_EVENT if raw_kind == KIND_EVENT else KIND_WORKOUT)
        raw_code = normalize_code(raw.get("code"))
        is_delete = bool(raw.get("delete")) or raw_code.upper() == "REST"
        if is_delete:
            day_str = iso_date(day) if day else None
            if kind == KIND_NOTE:
                change, problem = _delete_note(day_str, title, notes or [])
            elif kind == KIND_EVENT:
                change, problem = _delete_event(raw, day_str, title, events_list)
            else:
                change, problem = _delete_workout(raw, day_str, title, workouts, by_id, details_by_id)
            staged.extend([change] if change else [])
            problems.extend([problem] if problem else [])
            continue
        if not day:
            problems.append({"reason": "invalid_date", "date_str": raw_date, "title": title})
            continue
        # Keep a time of day when one was given (TrainingPeaks accepts YYYY-MM-DDTHH:MM:SS).
        date_value = raw_date if len(raw_date) > 10 and "T" in raw_date else iso_date(day)
        change: dict[str, Any] = {"kind": kind, "action": ACTION_CREATE, "date": date_value, "title": title}
        if raw.get("description"):
            change["description"] = str(raw["description"])

        if kind == KIND_NOTE:
            change["title"] = title or "Note"
            staged.append(change)
            continue

        if kind == KIND_EVENT:
            day_iso = iso_date(day)
            block_goal = _block_goal_for_event_date(profile, day_iso)
            norm_ev, err = normalize_event_spec(raw, block_goal=block_goal)
            if err or not norm_ev:
                problems.append({"reason": "invalid_event", "date_str": day_iso, "title": title, "why": err})
                continue
            ev_id = str(norm_ev.get("event_id") or "").strip()
            existing_ev = None
            if ev_id:
                existing_ev = next((e for e in events_list if str(e.get("id") or "") == ev_id), None)
                if existing_ev is None:
                    problems.append({"reason": "event_not_found", "event_id": ev_id, "date_str": day_iso, "title": norm_ev["name"]})
                    continue
            elif not raw.get("create"):
                existing_ev = match_event_for_date(events_list, day_iso, norm_ev["name"])
            ev_change: dict[str, Any] = {
                **norm_ev,
                "kind": KIND_EVENT,
                "action": ACTION_UPDATE if existing_ev else ACTION_CREATE,
                "title": norm_ev["name"],
                "event_id": str(existing_ev.get("id") or "") if existing_ev else None,
                "description_summary": format_event_summary(norm_ev),
            }
            if existing_ev:
                ev_change["replaces_title"] = existing_ev.get("name")
                ev_change["replaces"] = event_snapshot(existing_ev)
            staged.append(ev_change)
            continue

        inferred_sport = code_sport(raw_code) if raw_code else None
        explicit_sport = str(raw.get("sport") or inferred_sport or "").strip()
        sport = explicit_sport or "Run"
        change.update({"sport": sport, "workout_id": None})
        if title:
            change["_coach_title"] = True
        for field in _NUMERIC_FIELDS:
            change[field] = _number(raw.get(field), field)
        if raw.get("structure") not in (None, "", {}):
            change["structure"] = raw["structure"]
            change["builder"] = BUILDER_COACH
        elif raw_code:
            change["code"] = raw_code
            change["builder"] = BUILDER_CODE
        elif needs_builder(sport):
            change["builder"] = BUILDER_MISSING
        if raw.get("strides") is False:
            change["strides"] = False  # the runner asked to drop strides: never keep or add them
        elif raw.get("strides"):
            change["strides"] = raw["strides"]

        workout_id = str(raw.get("workout_id") or "").strip()
        from_raw = str(raw.get("from_date_str") or "").strip()
        if workout_id:
            existing = by_id.get(workout_id)
            detail = existing_from_detail(details_by_id.get(workout_id))
            if detail:  # richer (description, builder) and found whatever its date
                existing = {**(existing or {}), **{k: v for k, v in detail.items() if v is not None}}
            if existing is None and not raw.get("create") and not from_raw and (raw.get("code") or raw.get("structure")):
                fallback = _same_sport_planned(workouts, iso_date(day), sport)
                if len(fallback) == 1:
                    existing = fallback[0]
                    workout_id = str(existing.get("id") or "")
            if existing is None:  # never stage a blind update over a workout we could not read
                problems.append({"reason": "workout_not_found", "workout_id": workout_id,
                                 "date_str": iso_date(day), "sport": sport, "title": title})
                continue
            resolved_sport = str(existing.get("sport") or sport).strip() if not explicit_sport else sport
            change.update({"action": ACTION_UPDATE, "workout_id": workout_id,
                           "sport": resolved_sport or sport,
                           "replaces_title": existing.get("title"),
                           "replaces": replaces_snapshot(existing)})
            if not needs_builder(change["sport"]) and change.get("builder") == BUILDER_MISSING:
                change.pop("builder", None)
            _mark_update_builder(change, existing)
        elif from_raw and not raw.get("create"):
            from_day = parse_date(from_raw)
            if not from_day:
                problems.append({"reason": "invalid_date", "date_str": from_raw, "title": title})
                continue
            from_iso = iso_date(from_day)
            planned = [
                w for w in workouts
                if _item_day(w) == from_iso
                and not is_workout_completed(w)
                and (not explicit_sport or str(w.get("sport") or "").strip().lower() == explicit_sport.lower())
            ]
            if len(planned) > 1 and title:
                planned = _title_matches(planned, title)
            if not planned:
                problems.append({
                    "reason": "workout_not_found", "date_str": from_iso,
                    "sport": explicit_sport or None, "title": title,
                })
                continue
            if len(planned) > 1:
                problems.append({
                    "reason": "needs_workout_id", "date_str": from_iso,
                    "sport": explicit_sport or None, "title": title or f"Planned {sport}",
                    "candidates": [
                        {"workout_id": str(w.get("id") or ""), "title": w.get("title"), "sport": w.get("sport")}
                        for w in planned
                    ],
                })
                continue
            source = planned[0]
            resolved_sport = str(source.get("sport") or sport).strip() or sport
            change.update({
                "action": ACTION_UPDATE, "workout_id": str(source.get("id") or ""),
                "sport": resolved_sport,
                "replaces_title": source.get("title"),
                "replaces": replaces_snapshot(source),
            })
            if not needs_builder(resolved_sport) and change.get("builder") == BUILDER_MISSING:
                change.pop("builder", None)
            _mark_update_builder(change, source)
        elif not raw.get("create"):
            candidates = _same_sport_planned(workouts, iso_date(day), sport)
            if len(candidates) > 1:
                problems.append({
                    "reason": "needs_workout_id", "date_str": iso_date(day), "sport": sport,
                    "title": title or f"Planned {sport}",
                    "candidates": [{"workout_id": str(w.get("id") or ""), "title": w.get("title")} for w in candidates],
                })
                continue
            if candidates:
                change.update({"action": ACTION_UPDATE, "workout_id": str(candidates[0].get("id") or ""),
                               "replaces_title": candidates[0].get("title"),
                               "replaces": replaces_snapshot(candidates[0])})
                _mark_update_builder(change, candidates[0])
        # The builder rules above see only the coach's values; the card then shows the session it keeps.
        _inherit_unchanged(change)
        change["title"] = change["title"] or f"Planned {change['sport']}"
        if change.get("description"):
            change["description_summary"] = description_summary(change["description"])
        staged.append(change)
    staged.sort(key=lambda c: (c["date"], c["kind"]))
    return staged, problems


def is_edit_only(changes: list[dict]) -> bool:
    """True when every change only moves, renames or re-describes an existing workout: same builder and
    no planned total set by the coach (the runner asked for it; nothing to explain)."""
    def edit(c: dict) -> bool:
        inherited = set(c.get("inherited") or ())
        return (
            c.get("kind") == KIND_WORKOUT and c.get("action") == ACTION_UPDATE and not c.get("structured_workout")
            and all(c.get(f) is None or f in inherited for f in _NUMERIC_FIELDS)
        )
    return bool(changes) and all(edit(c) for c in changes)


# ------------------------------------------------------------------------------
# Workout builder (exact, never scaled)
# ------------------------------------------------------------------------------

def _needs_structure(change: dict, why: str, current: Optional[dict] = None) -> dict:
    return {
        "reason": "needs_structure", "why": why, "date_str": change["date"][:10], "sport": change.get("sport"),
        "title": change.get("title"), "workout_id": change.get("workout_id"), "current_structure": current,
    }


def _totals_mismatch(change: dict, totals: dict) -> Optional[str]:
    """Why the builder does not match the coach's own distance / duration (> TOTALS_BLOCK_REL), else None."""
    inherited = set(change.get("inherited") or ())
    units = {"distance_km": "km", "duration_minutes": "min"}
    for field in _TOTAL_FIELDS:
        builder, coach = totals.get(field), None if field in inherited else change.get(field)
        if builder is not None and coach and abs(builder - coach) > TOTALS_BLOCK_REL * max(builder, coach):
            return (f"the steps add up to {round(builder, 1):g} {units[field]} but you stated {coach:g} {units[field]}: "
                    "fix the steps (or the stated total and title) and stage again")
    return None


def _apply_builder(change: dict, native: dict, thr: dict, notes: list[dict], note_totals: Optional[dict] = None) -> None:
    """Attaches the native builder; distance / duration / TSS follow it (the coach's numbers are reported
    back when they differ by more than TOTALS_NOTE_REL from `note_totals`, the coach's own builder, which
    defaults to `native`; values inherited from the current workout are not the coach's and are simply
    replaced)."""
    totals = builder_totals(native, thr)
    compared = note_totals or totals
    inherited = set(change.get("inherited") or ())
    for field in (*_TOTAL_FIELDS, "tss_planned"):
        value = totals[field]
        if value is None:
            continue
        coach = None if field in inherited else change.get(field)
        own = compared.get(field)
        if field in _TOTAL_FIELDS and coach is not None and own is not None and abs(own - coach) > TOTALS_NOTE_REL * max(own, coach):
            notes.append({"date": change["date"][:10], "title": change.get("title"), "field": field,
                          "coach": coach, "builder": own})
        change[field] = value
        inherited.discard(field)
    _set_inherited(change, inherited)
    change["structured_workout"] = native
    change["structure_summary"] = builder_summary(native, thr)
    main_pace = main_target_text(native, thr)
    if main_pace:
        change["main_pace"] = main_pace
    else:
        change.pop("main_pace", None)


def _set_inherited(change: dict, inherited: set[str]) -> None:
    kept = [f for f in ("title", *_NUMERIC_FIELDS) if f in inherited]
    if kept:
        change["inherited"] = kept
    else:
        change.pop("inherited", None)


def _show_current_builder(change: dict, detail: Optional[dict], thr: dict) -> None:
    """Card detail of an update: the current workout's builder summary (Current column) and, when the
    change keeps that builder, on the proposed side too. Also the current main pace for the result line."""
    current = (detail or {}).get("structured_workout")
    if not change.get("replaces") or not has_builder(current):
        return
    current_pace = main_target_text(current, thr)
    if current_pace:
        change["replaces"]["main_pace"] = current_pace
    summary = builder_summary(current, thr)
    if not summary:
        return
    change["replaces"]["structure_summary"] = summary
    if not change.get("structured_workout"):
        change.setdefault("structure_summary", summary)


_HR_OR_ZONE_NOTE_RE = re.compile(
    r"\s*\((?:HR\s*[<≤>≥=]?\s*\d+[^)]*|Z[1-5](?:\s*[-–]\s*Z?[1-5])?)\)",
    re.IGNORECASE,
)
_STRIDE_SUFFIX_RE = re.compile(
    r"\s*\+\s*(?:\d+\s*[x×]\s*\d+(?:\.\d+)?(?:\"|'|s|secs?|seconds?|m|meters?)?\s*)?strides\b.*$",
    re.IGNORECASE,
)
_DIST_FIRST_STEADY_RE = re.compile(
    r"^(?P<num>\d+(?:\.\d+)?)\s*(?P<u_km>k|kms?|kilometers?|kilometres?|mi|miles?)\s+"
    r"(?:aerobic\s+)?(?P<kind>easy|recovery|long)\s+run$",
    re.IGNORECASE,
)
_KIND_FIRST_STEADY_RE = re.compile(
    r"^(?:aerobic\s+)?(?P<kind>easy|recovery|long)\s+run\s+"
    r"(?P<num>\d+(?:\.\d+)?)\s*(?P<u_km>k|kms?|kilometers?|kilometres?|mi|miles?)$",
    re.IGNORECASE,
)
_STEADY_TITLES = {"easy": "Easy Run", "recovery": "Recovery Run", "long": "Long Run"}


def normalize_run_title(title: Any, *, force_steady_strides_suffix: bool = False) -> str:
    """Normalizes Run titles ('10km Easy Run (HR <135) + 6x20s Strides' -> 'Easy Run 10 km + strides')
    while leaving custom interval/workout names ('Pyramid Ladder', '2x(4x400m) Track Sets') untouched."""
    raw = " ".join(str(title or "").split())
    if not raw:
        return raw
    cleaned = _HR_OR_ZONE_NOTE_RE.sub("", raw).strip()
    has_stride_suffix = bool(_STRIDE_SUFFIX_RE.search(cleaned))
    base = _STRIDE_SUFFIX_RE.sub("", cleaned).strip()

    m = _DIST_FIRST_STEADY_RE.match(base) or _KIND_FIRST_STEADY_RE.match(base)
    is_steady = m is not None or base.lower() in ("easy run", "recovery run", "long run")
    if m:
        unit = "mi" if m.group("u_km").lower().startswith("mi") else "km"
        val = float(m.group("num"))
        base = f"{_STEADY_TITLES[m.group('kind').lower()]} {val:g} {unit}"

    if has_stride_suffix or (force_steady_strides_suffix and is_steady):
        return f"{base} + strides"
    return base


def _is_unapplied_revert(change: dict, prev: dict) -> bool:
    """True when `change` merely restores a previously-staged unapplied workout back to TrainingPeaks."""
    if change.get("kind") != KIND_WORKOUT or change.get("action") != ACTION_UPDATE:
        return False
    replaces = change.get("replaces") or {}
    if not replaces or str(change.get("date") or "")[:10] != replaces.get("date") or "T" in str(change.get("date") or ""):
        return False
    native = change.get("structured_workout")
    if not native or is_quality_run(native, change.get("title")) or strides_index(native) is not None or change.get("strides_added"):
        return False
    if replaces.get("main_pace") and change.get("main_pace") and replaces["main_pace"] != change["main_pace"]:
        return False

    rep_km, new_km = as_float(replaces.get("distance_km")), as_float(change.get("distance_km"))
    rep_min, new_min = as_float(replaces.get("duration_minutes")), as_float(change.get("duration_minutes"))
    if rep_km is not None and new_km is not None:
        if abs(new_km - rep_km) > 0.25:
            return False
    elif rep_min is not None and new_min is not None:
        if abs(new_min - rep_min) > 2.0:
            return False
    else:
        return False

    norm_rep = normalize_run_title(replaces.get("title") or "").casefold()
    norm_new = normalize_run_title(change.get("title") or "").casefold()
    if norm_rep != norm_new and norm_rep not in ("easy run", "recovery run", "long run"):
        return False

    prev_native = prev.get("structured_workout")
    prev_had_strides = bool(prev.get("strides_added")) or (strides_index(prev_native) is not None if prev_native else False)
    prev_km = as_float(prev.get("distance_km"))
    changed_vs_prev = (
        prev.get("action") != ACTION_UPDATE
        or prev_had_strides
        or (prev_km is not None and new_km is not None and abs(prev_km - new_km) > 0.25)
        or normalize_run_title(prev.get("title") or "").casefold() != norm_new
    )
    return changed_vs_prev


def drop_reverted_staged_updates(staged: list[dict], prev_staged: Optional[dict]) -> tuple[list[dict], list[str]]:
    """Strips redundant updates that only undo an unapplied edit from `prev_staged` back to TrainingPeaks."""
    prev_items = (prev_staged or {}).get("changes") if isinstance(prev_staged, dict) else None
    if not prev_items:
        return staged, []
    prev_by_wid = {
        str(c["workout_id"]): c
        for c in prev_items
        if isinstance(c, dict) and c.get("kind") == KIND_WORKOUT and c.get("workout_id")
    }
    if not prev_by_wid:
        return staged, []
    kept: list[dict] = []
    reverted_dates: list[str] = []
    for change in staged:
        wid = str(change.get("workout_id") or "")
        prev = prev_by_wid.get(wid)
        if prev is not None and _is_unapplied_revert(change, prev):
            reverted_dates.append(str(change.get("date") or "")[:10])
        else:
            kept.append(change)
    return kept, reverted_dates


def finalize_builders(
    staged: list[dict],
    settings_raw: Any,
    details_by_id: dict[str, dict],
    *,
    profile: Optional[dict] = None,
    today: Optional[date] = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    """Applies the workout-builder rules to resolved changes.

    - A compact session `code` compiles in Python into exact builder, paces, strides, description and totals.
    - A coach `structure` becomes the exact native builder; distance / duration / TSS follow it.
    - A Run/Bike create without `code` or `structure` goes back to the coach (`missing`).
    - A Run/Bike update whose distance/duration changes without `code` or `structure` goes back to the coach with
      the builder that is in TrainingPeaks now (`current_structure`, exact), so it edits only what changes.
    - Moves, renames and description edits keep the existing builder.
    Updates whose current workout was read show its builder summary on the card.
    Returns (changes ready to stage, needs_structure problems, totals notes).
    """
    ready: list[dict] = []
    needs: list[dict] = []
    notes: list[dict] = []
    zones_by_date: dict[Optional[date], dict] = {}
    today_d = today or get_today_date()
    for change in staged:
        if change.get("action") == ACTION_DELETE or change.get("kind") in (KIND_NOTE, KIND_EVENT):
            ready.append(change)
            continue
        marker = change.pop("builder", None)
        raw_structure = change.pop("structure", None)
        raw_code = change.pop("code", None)
        coach_titled = bool(change.pop("_coach_title", False))
        thr = sport_thresholds(settings_raw, change.get("sport"))
        if change.get("workout_id"):
            _show_current_builder(change, details_by_id.get(str(change["workout_id"])), thr)
        if marker == BUILDER_CODE:
            target_day = parse_date(change["date"])
            zones = zones_by_date.get(target_day)
            if zones is None:
                zones = resolve_zones(settings_raw, profile, today_d, target_date=target_day)
                zones_by_date[target_day] = zones
            current = (details_by_id.get(str(change.get("workout_id"))) or {}).get("structured_workout")
            raw_strides_opt = change.get("strides")
            forced_strides = raw_strides_opt if raw_strides_opt not in (None, False) else None
            try:
                built = build_session(
                    raw_code,
                    zones,
                    day=target_day,
                    current_builder=current if has_builder(current) else None,
                    allow_strides=raw_strides_opt is not False,
                    forced_strides=forced_strides,
                    include_code_footer=False,
                )
            except CodeError as exc:
                needs.append(_needs_structure(change, f"invalid code '{raw_code}': {exc}"))
                continue
            inherited = set(change.get("inherited") or ())
            change["sport"] = built["sport"]
            if built.get("time") and "T" not in str(change.get("date") or ""):
                change["date"] = f"{change['date'][:10]}T{built['time']}:00"
            if not coach_titled or str(built.get("kind") or "").upper() not in ("RACE", "EVENT"):
                change["title"] = built["title"]
                inherited.discard("title")
            if not change.get("description") and built.get("description"):
                change["description"] = built["description"]
                change["description_summary"] = description_summary(built["description"])
            if built.get("strides_added"):
                change["strides_added"] = built["strides_added"]
            if str(built.get("kind") or "").upper() == "RACE":
                change["tags"] = "race"
            if built.get("structured_workout"):
                for f in _NUMERIC_FIELDS:
                    change[f] = None
                _set_inherited(change, inherited)
                thr_built = sport_thresholds(settings_raw, built["sport"])
                _apply_builder(change, built["structured_workout"], thr_built, notes)
            else:
                for f in _NUMERIC_FIELDS:
                    if built.get(f) is not None:
                        change[f] = built[f]
                        inherited.discard(f)
                _set_inherited(change, inherited)
        elif marker == BUILDER_COACH:
            native, error = parse_coach_structure(raw_structure, change.get("sport"), thr)
            if error:
                needs.append(_needs_structure(change, f"invalid: {error}"))
                continue
            current = (details_by_id.get(str(change.get("workout_id"))) or {}).get("structured_workout")
            final, strides = ensure_strides(change, native, current if has_builder(current) else None, thr)
            raw_strides_opt = change.get("strides")
            if (
                raw_strides_opt not in (None, False)
                and strides_index(final) is None
                and str(change.get("sport") or "Run").strip().lower() in RUN_SPORTS
            ):
                s_reps = int(raw_strides_opt) if isinstance(raw_strides_opt, int) and not isinstance(raw_strides_opt, bool) else 4
                coach_copy = coach_structure_from(final, thr)
                coach_copy["steps"].append(build_strides(reps=max(s_reps, 1)))
                with_strides, s_err = parse_coach_structure(coach_copy, change.get("sport"), thr)
                if not s_err and with_strides is not None:
                    final, strides = with_strides, ADDED
            native_totals = builder_totals(native, thr)
            mismatch = _totals_mismatch(change, native_totals)
            if mismatch and final is not native:
                if _totals_mismatch(change, builder_totals(final, thr)) is None:
                    mismatch = None
            if mismatch:
                needs.append(_needs_structure(change, mismatch))
                continue
            if strides:
                change["strides_added"] = strides  # "kept" (from the current builder) or "added" (default)
            if str(change.get("sport") or "Run").strip().lower() in RUN_SPORTS and change.get("title"):
                norm_title = normalize_run_title(
                    change["title"],
                    force_steady_strides_suffix=strides_index(final) is not None,
                )
                if norm_title != change["title"]:
                    change["title"] = norm_title
                    inherited_now = set(change.get("inherited") or ())
                    inherited_now.discard("title")
                    _set_inherited(change, inherited_now)
            _apply_builder(change, final, thr, notes, note_totals=native_totals)
        elif marker == BUILDER_MISSING:
            needs.append(_needs_structure(change, "missing"))
            continue
        elif marker == BUILDER_CHECK:
            detail = details_by_id.get(str(change.get("workout_id")))
            if detail is None:
                needs.append(_needs_structure(change, "distance/duration changed (the current builder could not be read)"))
                continue
            metrics = detail.get("metrics") or {}
            if not _totals_changed(change, metrics.get("distance_planned_km"), metrics.get("duration_planned")):
                ready.append(change)  # same totals after all: TrainingPeaks keeps the builder
                continue
            current = detail.get("structured_workout")
            if has_builder(current):
                needs.append(_needs_structure(change, "distance/duration changed", coach_structure_from(current, thr)))
            else:
                needs.append(_needs_structure(change, "missing"))
            continue
        ready.append(change)
    return ready, needs, notes


# ------------------------------------------------------------------------------
# Coded confirmation text
# ------------------------------------------------------------------------------

def _display_date(value: str) -> str:
    day = parse_date(value)
    return day.strftime("%a %d %b") if day else value


def _fmt(value: Any, unit: str = "", field: Optional[str] = None) -> str:
    num = _number(value, field)
    if num is None:
        return "–"
    text = f"{num:g}"
    return f"{text} {unit}".strip()


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _cell(text: Any) -> str:
    return str(text or "").replace("|", "/").replace("\n", " ").strip() or "–"


def change_label(change: dict) -> str:
    """'Created', 'Updated', 'Moved' (an update whose current workout is on another date) or 'Deleted'."""
    if change.get("action") == ACTION_DELETE:
        return "Deleted"
    if change.get("action") != ACTION_UPDATE:
        return "Created"
    before = (change.get("replaces") or {}).get("date")
    return "Moved" if before and before != str(change.get("date") or "")[:10] else "Updated"


def workout_metrics(values: dict, show_sport: bool) -> str:
    """'10 km · 61 min · TSS 68' (sport first for non-run sessions); '' when nothing is known."""
    parts = [str(values["sport"])] if show_sport and values.get("sport") else []
    if _number(values.get("distance_km")):
        parts.append(_fmt(values["distance_km"], "km"))
    if _number(values.get("duration_minutes")):
        parts.append(_fmt(values["duration_minutes"], "min", "duration_minutes"))
    if _number(values.get("tss_planned")) is not None:
        parts.append(f"TSS {_fmt(values['tss_planned'], field='tss_planned')}")
    return " · ".join(parts)


def compact_staged_line(change: dict) -> str:
    """Compact one-line summary of a staged item for the LLM tool response (web UI reads state directly)."""
    if change.get("kind") == KIND_NOTE:
        verb = "deleted" if change.get("action") == ACTION_DELETE else "created"
        nid = f' [{change["note_id"]}]' if change.get("note_id") else ""
        return f'{verb} {str(change.get("date") or "")[:10]} note "{change.get("title") or "Note"}"{nid}'
    if change.get("kind") == KIND_EVENT:
        verb = change_label(change).lower()
        eid = f' [{change["event_id"]}]' if change.get("event_id") else ""
        summary = change.get("description_summary") or format_event_summary(change)
        tail = f" ({summary})" if summary else ""
        return f'{verb} {str(change.get("date") or "")[:10]} event "{change.get("title") or change.get("name") or "Event"}"{tail}{eid}'
    label = change_label(change).lower()
    before_date = (change.get("replaces") or {}).get("date")
    when = f"{before_date}->{change['date']}" if label == "moved" and before_date else str(change.get("date") or "")
    sport = change.get("sport") or "Workout"
    title = change.get("title") or sport
    wid = f' [{change["workout_id"]}]' if change.get("workout_id") else ""
    if change.get("action") == ACTION_DELETE:
        return f'{label} {when} {sport} "{title}"{wid}'
    metrics = workout_metrics(change, show_sport=False)
    pace = change.get("main_pace")
    if pace:
        before = (change.get("replaces") or {}).get("main_pace")
        pace_part = f"main {pace}" + (f", was {before}" if before and before != pace else "")
        metrics = f"{metrics} · {pace_part}" if metrics else pace_part
    metrics_part = f" ({metrics})" if metrics else ""
    return f'{label} {when} {sport} "{title}"{metrics_part}{wid}'


MAX_APPLIED_PREVIEW_ITEMS = 12


def compact_applied_item(item: dict) -> dict[str, Any]:
    """Minimal structured outcome dict for LLM history (UI table uses `confirmation_text`)."""
    day = str(item.get("date") or "")[:10]
    out: dict[str, Any] = {
        "action": item.get("action"),
        "date": day,
        "title": item.get("title") or item.get("name"),
        "ok": bool(item.get("ok")),
    }
    kind = item.get("kind")
    if kind in (KIND_NOTE, KIND_EVENT):
        out["kind"] = kind
    elif item.get("sport"):
        out["sport"] = item["sport"]
    before_date = (item.get("replaces") or {}).get("date")
    if item.get("action") == ACTION_UPDATE and before_date and str(before_date)[:10] != day:
        out["from_date"] = str(before_date)[:10]
    item_id = item.get("id") or item.get("workout_id") or item.get("note_id") or item.get("event_id")
    if item_id:
        out["id"] = str(item_id)
    if not item.get("ok") and item.get("error"):
        out["error"] = str(item["error"])
    return out


def compact_applied_payload(results: list[dict], remaining: int) -> dict[str, Any]:
    """Structured `apply_staged_changes` tool return, bounded to `MAX_APPLIED_PREVIEW_ITEMS` per ok/failed bucket."""
    ok_items = [r for r in results if r.get("ok")]
    failed_items = [r for r in results if not r.get("ok")]
    shown = [
        *(compact_applied_item(r) for r in ok_items[:MAX_APPLIED_PREVIEW_ITEMS]),
        *(compact_applied_item(r) for r in failed_items[:MAX_APPLIED_PREVIEW_ITEMS]),
    ]
    payload: dict[str, Any] = {
        "success": not remaining and bool(ok_items),
        "partial": bool(remaining and ok_items),
        "applied": len(ok_items),
        "remaining": remaining,
        "results": shown,
    }
    truncated_ok = max(0, len(ok_items) - MAX_APPLIED_PREVIEW_ITEMS)
    truncated_failed = max(0, len(failed_items) - MAX_APPLIED_PREVIEW_ITEMS)
    if truncated_ok or truncated_failed:
        counts: dict[str, int] = {}
        for r in ok_items:
            act = str(r.get("action") or "update")
            counts[act] = counts.get(act, 0) + 1
        dates = sorted(str(r.get("date") or "")[:10] for r in results if str(r.get("date") or "")[:10])
        payload["truncated"] = truncated_ok + truncated_failed
        payload["counts"] = counts
        if dates:
            payload["window"] = f"{dates[0]}..{dates[-1]}"
    return payload


def _workout_cell(title: Any, values: dict) -> str:
    sport = str(values.get("sport") or "")
    metrics = workout_metrics(values, show_sport=sport.lower() != "run")
    return f"**{_cell(title)}**" + (f" · {metrics}" if metrics else "")


def _before_cell(change: dict) -> str:
    if change.get("action") not in (ACTION_UPDATE, ACTION_DELETE):
        return "–"
    before = change.get("replaces") or {}
    cell = _workout_cell(before.get("title") or change.get("replaces_title") or "Existing workout", before)
    if change_label(change) == "Moved":
        cell += f" ({_display_date(before['date'])})"
    return cell


MAX_CONFIRMATION_TABLE_ROWS = 15


def confirmation_text(results: list[dict]) -> str:
    """Markdown confirmation of an applied staged set: summary line, applied table, events, notes, failures."""
    applied = [r for r in results if r.get("ok")]
    failed = [r for r in results if not r.get("ok")]
    workouts = [r for r in applied if r.get("kind") not in (KIND_NOTE, KIND_EVENT)]
    events = [r for r in applied if r.get("kind") == KIND_EVENT]
    notes = [r for r in applied if r.get("kind") == KIND_NOTE]
    deleted = sum(1 for r in workouts if r.get("action") == ACTION_DELETE)

    if not applied:
        lines = ["⚠️ **TrainingPeaks was not updated.**"]
    else:
        counts = [c for c in (
            workouts and _plural(len(workouts), "workout") + (f" ({deleted} deleted)" if deleted else ""),
            events and _plural(len(events), "race event"),
            notes and _plural(len(notes), "note"),
        ) if c]
        lines = [f"✅ **TrainingPeaks updated:** {' and '.join(counts)}."]

    if workouts:
        lines += ["", "| Change | Date | Before | After |", "|---|---|---|---|"]
        for r in workouts[:MAX_CONFIRMATION_TABLE_ROWS]:
            after = "–" if r.get("action") == ACTION_DELETE else _workout_cell(r.get("title"), r)
            lines.append(f"| {change_label(r)} | {_display_date(r['date'])} | {_before_cell(r)} | {after} |")
        extra = len(workouts) - MAX_CONFIRMATION_TABLE_ROWS
        if extra > 0:
            lines.append(f"\n*…and {extra} more workouts updated in TrainingPeaks.*")
    for r in events:
        action = r.get("action")
        verb = "🗑️ Race event removed" if action == ACTION_DELETE else ("🏆 Race event updated" if action == ACTION_UPDATE else "🏆 Race event created")
        summary = r.get("description_summary") or format_event_summary(r)
        tail = f" ({summary})" if summary else ""
        lines += ["", f"{verb}: {_display_date(r['date'])} · **{_cell(r.get('title') or r.get('name'))}**{tail}"]
    for r in notes:
        verb = "🗑️ Note removed" if r.get("action") == ACTION_DELETE else "📝 Note added"
        lines += ["", f"{verb}: {_display_date(r['date'])} · {_cell(r.get('title'))}"]
    if failed:
        lines += ["", "⚠️ **Not saved (still staged — press Update TrainingPeaks to retry):**"]
        lines += [
            f"- {_display_date(r['date'])} {_cell(r.get('sport') or ('Event' if r.get('kind') == KIND_EVENT else 'Note'))} "
            f"\"{_cell(r.get('title') or r.get('name'))}\": {_cell(r.get('error') or 'unknown error')}"
            for r in failed[:MAX_CONFIRMATION_TABLE_ROWS]
        ]
        if len(failed) > MAX_CONFIRMATION_TABLE_ROWS:
            lines.append(f"- …and {len(failed) - MAX_CONFIRMATION_TABLE_ROWS} more failed items.")
    return "\n".join(lines)
