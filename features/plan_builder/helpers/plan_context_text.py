"""Compact plan context for the coach (~1-2k tokens for 24 weeks): goal, constraints, zones, recent training,
and the planned calendar of the window summarised per ISO week (no full workout dumps)."""

from datetime import date, timedelta
from typing import Any, Optional

from ....shared.calendar_notes import truncate_note
from ....shared.dates import iso_date, monday_of, parse_date
from ....shared.goal_plan import KIND_NORTH_STAR, KIND_SUB_GOAL, goal_list, north_star, race_day
from ....shared.long_run_facts import (
    LONG_RUN_HISTORY_WEEKS,
    format_history,
    format_volume_history_facts,
    format_weekly_km_history,
)
from ....shared.race_events import event_date_iso, format_event_summary, is_running_event
from ....shared.session_state import PLAN_CONTEXT_STATE_KEY
from ....shared.workout_status import is_workout_completed
from ....shared.session_codes.pace_zones import zone_table_text
from .plan_diff import MANAGED_SPORTS, sport_name
from .plan_expand import MAX_WEEKS, block_goal_for_plan

TEMP_PLAN_WORKOUTS_KEY = "temp:plan_workouts"
TEMP_PLAN_EVENTS_KEY = "temp:plan_events"
FREQUENCY_WEEKS = 8
PRECEDING_RACE_LOOKBACK_DAYS = 42
NOTE_CHARS = 60
_SPORT_SHORT = {"Run": "Run", "Bike": "Bike", "Strength": "Str"}


def _goal_role_tag(profile: dict, goal: dict) -> str:
    kind = goal.get("kind")
    if kind == KIND_SUB_GOAL:
        ns = north_star(profile)
        if ns and ns.get("training_goal"):
            ns_when = f" on {ns['timeline']}" if ns.get("timeline") else ""
            return f" (stepping-stone sub-goal -> North Star {ns['training_goal']}{ns_when})"
        return " (stepping-stone sub-goal)"
    if kind == KIND_NORTH_STAR:
        return " (North Star destination A-race)"
    return " (main goal A-race)"


def _goal_label(goal: dict) -> str:
    title = str(goal.get("training_goal") or "Goal race").strip()
    name = str(goal.get("race_name") or "").strip()
    return f"{title} ({name})" if name and name.casefold() != title.casefold() else title


def _next_goal_line(profile: dict, goal: dict) -> str:
    role = _goal_role_tag(profile, goal)
    g_start = parse_date(goal.get("goal_set_date"))
    race_str = goal.get("timeline") or "unset date"
    when = f"starts {iso_date(g_start)}, race {race_str}" if g_start else f"race {race_str}"
    return f"Next goal block: {_goal_label(goal)} — {when}{role}."


def _goal_lines(
    profile: dict, start: date, end: date, *, capped_goal: Optional[dict] = None
) -> list[str]:
    goals = goal_list(profile)
    in_window = [b for b in goals if (d := race_day(b)) and start <= d <= end]
    next_goal = next((b for b in goals if (d := race_day(b)) and d > end), None)
    lines: list[str] = []
    if in_window:
        goal = block_goal_for_plan(profile, start, end) or in_window[-1]
        race = race_day(goal)
        if goal.get("training_goal"):
            weeks = f", race in W{(monday_of(race) - monday_of(start)).days // 7 + 1}" if race else ""
            role = _goal_role_tag(profile, goal)
            lines.append(f"Target block: {goal['training_goal']} on {goal.get('timeline') or 'unset date'}{role}{weeks}")
        sub_races = [b for b in in_window if race_day(b) != race]
        if sub_races:
            lines.append("Sub-races in window: " + " · ".join(f"{b['timeline']} {b['training_goal']}" for b in sub_races))
        if race and end > monday_of(race) + timedelta(days=6) and next_goal and next_goal.get("training_goal"):
            lines.append(_next_goal_line(profile, next_goal))
        return lines

    if capped_goal and capped_goal.get("training_goal"):
        role = _goal_role_tag(profile, capped_goal)
        lines.append(
            f"Target block: {capped_goal['training_goal']} on {capped_goal.get('timeline') or 'unset date'}{role} "
            f"(window capped at {MAX_WEEKS} weeks; race is outside window)"
        )
        return lines

    next_start = parse_date(next_goal.get("goal_set_date")) if next_goal else None
    inside_next = bool(next_goal and next_goal.get("training_goal") and (next_start is None or next_start <= end))
    if inside_next and next_goal:
        role = _goal_role_tag(profile, next_goal)
        lines.append(
            f"Target block: Custom window (no goal race in window; no race taper) — "
            f"inside {_goal_label(next_goal)} block (race {next_goal.get('timeline') or 'unset date'}{role})."
        )
    else:
        lines.append("Target block: Custom block (no goal race in window; no race taper).")

    prior = [b for b in goals if (d := race_day(b)) and 0 < (start - d).days <= PRECEDING_RACE_LOOKBACK_DAYS]
    if prior:
        prev = prior[-1]
        prev_day = race_day(prev)
        gap_days = (start - prev_day).days if prev_day else 0
        lines.append(
            f"Preceding goal race: {_goal_label(prev)} on {prev.get('timeline')} "
            f"({gap_days}d before start — factor in post-race recovery)."
        )
    if next_goal and next_goal.get("training_goal") and not inside_next:
        lines.append(_next_goal_line(profile, next_goal))
    return lines


def _recent_lines(history_entries: list[dict], fitness: Optional[dict]) -> list[str]:
    km = format_weekly_km_history(history_entries) or "–"
    vol_facts = format_volume_history_facts(history_entries)
    vol_suffix = f" ({vol_facts})" if vol_facts else ""
    lines = [f"- Running km/week, last {len(history_entries)} weeks (oldest first): {km}{vol_suffix}"]
    longs = format_history(history_entries[-LONG_RUN_HISTORY_WEEKS:])
    if longs:
        lines.append(f"- Long runs, last {LONG_RUN_HISTORY_WEEKS} weeks: {longs}")
    if fitness:
        lines.append("- Today: " + " · ".join(f"{k.upper()} {round(v)}" for k, v in fitness.items() if v is not None))
    recent = history_entries[-FREQUENCY_WEEKS:]
    if recent:
        strength = sum(int(e.get("strength_count") or 0) for e in recent) / len(recent)
        bike = sum(int(e.get("bike_count") or 0) for e in recent) / len(recent)
        lines.append(f"- Last {len(recent)} weeks: strength {strength:.1f}/week · bike {bike:.1f}/week")
    return lines


def _session_text(w: dict, with_ids: bool) -> str:
    day = parse_date(w.get("date") or w.get("start_time"))
    sport = sport_name(w.get("sport"))
    km = w.get("distance_planned_km")
    text = f"{day.strftime('%a')} {_SPORT_SHORT.get(sport, sport)} '{w.get('title') or sport}'"
    if km:
        text += f" {float(km):g} km"
    elif w.get("duration_planned"):
        text += f" {round(float(w['duration_planned']) * 60)}'"
    if with_ids and w.get("id"):
        text += f" [{w['id']}]"
    return text


def _done_text(w: dict) -> str:
    day = parse_date(w.get("date") or w.get("start_time"))
    sport = sport_name(w.get("sport"))
    km = w.get("distance_actual_km") or w.get("distance_planned_km")
    dur = w.get("duration_actual") or w.get("duration_planned")
    text = f"{day.strftime('%a')} {_SPORT_SHORT.get(sport, sport)}"
    if km:
        text += f" {float(km):g} km"
    elif dur:
        text += f" {round(float(dur) * 60)}'"
    return text


def _flush_empty_run(lines: list[str], run: list[tuple[int, date]]) -> None:
    if len(run) == 1:
        w_num, w_start = run[0]
        lines.append(f"W{w_num} {iso_date(w_start)}: nothing planned")
    elif len(run) >= 2:
        first_w, first_d = run[0]
        last_w, last_d = run[-1]
        lines.append(f"W{first_w}–W{last_w} ({iso_date(first_d)} → {iso_date(last_d)}): nothing planned")
    run.clear()


def _calendar_lines(
    workouts: list[dict], notes: list[dict], start: date, end: date, n_weeks: int, overhaul: bool
) -> list[str]:
    lines: list[str] = []
    empty_run: list[tuple[int, date]] = []
    monday = monday_of(start)
    for i in range(n_weeks):
        w_start, w_end = monday + timedelta(weeks=i), monday + timedelta(weeks=i, days=6)
        eff_start, eff_end = max(w_start, start), min(w_end, end)
        planned = sorted(
            (w for w in workouts if not is_workout_completed(w)
             and (d := parse_date(w.get("date") or w.get("start_time"))) and eff_start <= d <= eff_end),
            key=lambda w: str(w.get("start_time") or w.get("date")))
        done: list[dict] = []
        if overhaul:
            body = " · ".join(_session_text(w, True) for w in planned) or "nothing planned"
            done = sorted(
                (w for w in workouts if is_workout_completed(w)
                 and (d := parse_date(w.get("date") or w.get("start_time"))) and eff_start <= d <= eff_end),
                key=lambda w: str(w.get("start_time") or w.get("date")),
            )
            if done:
                body += f" | already done: {', '.join(_done_text(w) for w in done)}"
        else:
            sports = [sport_name(w.get("sport")) for w in planned]
            run_km = sum(float(w.get("distance_planned_km") or 0) for w in planned if sport_name(w.get("sport")) == "Run")
            parts = [f"{sports.count(s)} {s.lower()}" + (f" {run_km:.0f} km" if s == "Run" and run_km else "")
                     for s in MANAGED_SPORTS if sports.count(s)]
            others = len(sports) - sum(sports.count(s) for s in MANAGED_SPORTS)
            parts += [f"{others} other"] if others else []
            body = ", ".join(parts) or "nothing planned"
        week_notes = [truncate_note(n.get("title") or "Note", NOTE_CHARS) for n in notes
                      if (d := parse_date(n.get("date"))) and eff_start <= d <= eff_end]
        partial = (
            f" (partial, {eff_start.strftime('%a')}–{eff_end.strftime('%a')})"
            if (eff_start > w_start or eff_end < w_end) else ""
        )
        if not planned and not done and not week_notes and not partial:
            empty_run.append((i + 1, eff_start))
            continue
        _flush_empty_run(lines, empty_run)
        lines.append(
            f"W{i + 1} {iso_date(eff_start)}{partial}: {body}"
            + (f" | notes: {'; '.join(week_notes)}" if week_notes else "")
        )
    _flush_empty_run(lines, empty_run)
    return lines


def _preceding_planned_line(
    workouts: Optional[list[dict]], preceding_start: Optional[date], w1_mon: date
) -> str:
    """One compact line summarizing planned weekly run km and longest run before W1 (empty when none exist)."""
    if not workouts or not preceding_start or preceding_start >= w1_mon:
        return ""
    cur = monday_of(preceding_start)
    parts: list[str] = []
    has_any = False
    while cur < w1_mon:
        wk_end = cur + timedelta(days=6)
        planned = [
            w for w in workouts
            if not is_workout_completed(w)
            and (d := parse_date(w.get("date") or w.get("start_time")))
            and cur <= d <= wk_end
        ]
        if planned:
            has_any = True
            run_kms = [
                float(w.get("distance_planned_km") or 0)
                for w in planned
                if sport_name(w.get("sport")) == "Run"
            ]
            total_km = sum(run_kms)
            longest = max(run_kms, default=0.0)
            if total_km > 0:
                lr = f" (LR {longest:.0f})" if longest > 0 else ""
                parts.append(f"{iso_date(cur)}: {total_km:.0f} km{lr}")
            else:
                parts.append(f"{iso_date(cur)}: {len(planned)} sessions (0 run km)")
        else:
            parts.append(f"{iso_date(cur)}: none")
        cur += timedelta(weeks=1)
    if not has_any:
        return ""
    return "PRECEDING PLANNED WEEKS (before W1): " + " · ".join(parts)


def _events_section(
    events: Optional[list[dict]], start: date, end: date, *, has_goal_race: bool = True
) -> str:
    if events is None:
        return "EVENTS IN WINDOW: unavailable (TrainingPeaks error); staging reads them again."
    s_iso, e_iso = iso_date(start), iso_date(end)
    running = [
        ev for ev in events
        if is_running_event(ev) and (d := event_date_iso(ev)) and s_iso <= d <= e_iso
    ]
    if not running:
        if has_goal_race:
            return "EVENTS IN WINDOW: none (include race events in plan['events'] for the goal race and any intermediate races)."
        return (
            "EVENTS IN WINDOW: none (no goal race in window; leave plan['events'] empty "
            "unless the runner adds a race/event in this window)."
        )
    running.sort(key=lambda ev: event_date_iso(ev) or "")
    lines = ["EVENTS IN WINDOW:"]
    for ev in running:
        summary = format_event_summary(ev)
        ev_id = f" [event_id={ev['id']}]" if ev.get("id") is not None else ""
        lines.append(f"- {event_date_iso(ev)} {ev.get('name') or 'Event'}" + (f" ({summary})" if summary else "") + ev_id)
    return "\n".join(lines)


def plan_context_text(
    profile: dict, start: date, end: date, mode: str, zones: dict,
    history_entries: Optional[list[dict]], workouts: Optional[list[dict]], notes: Optional[list[dict]],
    fitness: Optional[dict],
    events: Optional[list[dict]] = None,
    *,
    capped_goal: Optional[dict] = None,
    preceding_start: Optional[date] = None,
) -> str:
    w1_mon = monday_of(start)
    last_mon = monday_of(end)
    n_weeks = (last_mon - w1_mon).days // 7 + 1
    if start > w1_mon:
        w1_end = min(end, w1_mon + timedelta(days=6))
        w1_desc = (
            f"W1 partial: {start.strftime('%a')} {iso_date(start)} → {w1_end.strftime('%a')} {iso_date(w1_end)}; "
            f"days before {iso_date(start)} are skipped — scale W1 volume proportionally"
        )
    else:
        w1_desc = f"W1 = week of {iso_date(w1_mon)}"
    if end < last_mon + timedelta(days=6):
        if n_weeks == 1 and start > w1_mon:
            w1_desc += f"; days after {iso_date(end)} are skipped"
        elif n_weeks == 1:
            w1_desc = (
                f"W1 partial: {start.strftime('%a')} {iso_date(start)} → {end.strftime('%a')} {iso_date(end)}; "
                f"days after {iso_date(end)} are skipped — scale W1 volume proportionally"
            )
        else:
            w1_desc += (
                f"; W{n_weeks} partial: {last_mon.strftime('%a')} {iso_date(last_mon)} → "
                f"{end.strftime('%a')} {iso_date(end)}; days after {iso_date(end)} are skipped "
                f"— scale W{n_weeks} volume proportionally"
            )
    has_goal_race = block_goal_for_plan(profile, start, end) is not None
    head = f"PLAN CONTEXT ({mode}): {iso_date(start)} → {iso_date(end)} · {n_weeks} weeks ({w1_desc})."
    sections = [head, "\n".join(_goal_lines(profile, start, end, capped_goal=capped_goal)),
                "ZONES (each code resolves to these; the app builds every session):\n" + zone_table_text(zones)]
    if history_entries is None:
        sections.append("RECENT TRAINING: unavailable (TrainingPeaks error).")
    else:
        sections.append("RECENT TRAINING (completed):\n" + "\n".join(_recent_lines(history_entries, fitness)))
    preceding_line = _preceding_planned_line(workouts, preceding_start, w1_mon)
    if preceding_line:
        sections.append(preceding_line)
    sections.append(_events_section(events, start, end, has_goal_race=has_goal_race))
    if workouts is None:
        sections.append("CALENDAR IN WINDOW: unavailable (TrainingPeaks error); staging reads it again.")
    else:
        label = "planned, per ISO week" + (", with [workout_id]" if mode == "overhaul" else "")
        sections.append(f"CALENDAR IN WINDOW ({label}):\n" + "\n".join(
            _calendar_lines(workouts, notes or [], start, end, n_weeks, mode == "overhaul")))
    return "\n\n".join(s for s in sections if s)


def latest_fitness(raw_daily: Any) -> Optional[dict]:
    """{'ctl', 'atl', 'tsb'} of the latest PMC day with a CTL, or None."""
    rows = [d for d in raw_daily or [] if isinstance(d, dict) and d.get("ctl") is not None]
    if not rows:
        return None
    last = rows[-1]
    return {"ctl": last.get("ctl"), "atl": last.get("atl"), "tsb": last.get("tsb")}
