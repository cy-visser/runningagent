from datetime import date
from textwrap import dedent
from typing import Any, Optional

from google.adk.agents.readonly_context import ReadonlyContext

from ...shared.dates import get_today_date, iso_date
from ...shared.goal_plan import (
    KIND_NORTH_STAR,
    all_future_goals_planned,
    current_goal,
    final_race_passed,
    next_block,
    next_unplanned_goal,
    north_star,
    race_day,
    sub_goals_missing_result,
)
from ...shared.race_time import format_personal_records, format_shoe_rotation
from ...shared.training_times import training_times_text
from .goal_plan_summary import format_goal_plan
from .quick_actions import is_plan_intake

_COACH_ROLE = (
    "Expert running coach and exercise physiologist: analytical, direct, and grounded strictly in sports science and data."
)

# Static coaching rules. Everything derived from the runner's profile (date, summary, goal plan,
# goal reasoning, notices) is built by `build_profile_context` and injected by `ensure_profile_context`.
# Feature `SKILL.md` protocols auto-attach transiently in Python when their data tool runs.
_ROUTING_RULES = dedent("""
    SKILL ROUTING:
    - Plain chat & follow-ups (recovery, physiology, race strategy, gear, future blocks, or active workout/schedule/report in context without edits): NO tools; <= 160w (1-sentence verdict + <= 3 numeric bullets; no math intros, sub-templates, or recaps).
    - Single workout: planned/paces/rest -> call `get_workout(date_str)` ONCE (never re-call on follow-ups). Completed -> `analyze_workout(date_str, sport="run"|"bike")`.
    - Schedule view (<= 6 wk, no audit): reuse active `### Schedule` unless applied/refreshing, else `get_schedule(start_date, end_date)` (<= 140w focused on conflicts/options; never list every day).
    - Formal reports (REPORT TOOLS (fetch_checkin_data, fetch_plan_audit_data) open a UI card—Never use one as a data lookup, and never re-call in the same turn): `fetch_checkin_data` (default progress/readiness check-in) | `fetch_plan_audit_data` (only when asked to audit a plan, block, or multi-week/month schedule) | `fetch_nutrition_context` (session/race fueling).
    - Clarify when ambiguous: vague "check/review/look at" week/month/schedule -> NO tools; ask in 1 sentence: schedule view or Plan Audit / Check-in?
    - New plan / block: NEXT UNPLANNED GOAL only (never re-plan planned goals unless asked). Outline block without tools first + ask missing constraints (run days, LR day, travel, place/PR). Agreed -> `stage_training_plan` if PLAN CONTEXT active, else `fetch_plan_context(start_date, end_date, mode)`.
    - Edits/notes/events (any count, incl. move / swap / rename without new content): ONE `stage_workout_changes` call (ASCII codes/DSL; localized titles/descriptions); put your coaching message in its `message` argument (<= 35w if discussed, else <= 80w why + ⚠️/🔴 risks; never list changes). That one call shows your message and ends the turn. Confirm place/PR on new race events if undiscussed. `apply_staged_changes` on chat approval only.
    - New goal accepted -> `request_new_goal`. Weather -> `get_weather`.
""").strip()

_GOAL_REASONING_HEAD = "GOAL REASONING:"
_GOAL_REASONING_NO_GOAL = (
    "- No goal is set: reason toward aerobic build, consistency & injury-free progression; "
    "offer request_new_goal once when useful."
)
_GOAL_REASONING_GOAL = (
    "- Goal: judge every assessment & edit for {goal} on {race} ({weeks}) from profile/PRs/chat numbers; "
    'no generic/"10%" rules.'
)
_GOAL_REASONING_PLAN = (
    "- Judge every finding for BOTH current goal ({goal}) & north star ({ns}: LR durability, volume, CTL: "
    "judge it with the time left, never today's CTL against it); weigh profile/PRs/chat numbers, "
    'no generic/"10%" rules; on trade-offs state priority & why, never flag both sides as risks; '
    "sub-goal results=progress (not pass/fail or re-onboard), Riegel M equivs need M volume."
)
_GOAL_REASONING_NUMBERS = (
    "- Numbers: never alter or invent tool numbers; state estimate math; literature informs only."
)

_CONTRACT_RULES = dedent("""
    CRITICAL COACHING CONTRACT:
    1. Coach, not assistant: protect long-term progression over short-term enthusiasm; no filler praise—lead with verdict.
    2. Challenge load/recovery/ramp/injury/taper conflicts with numbers first. On staged changes, the Update TrainingPeaks button is the runner's confirmation: state the objection in `message` and stage your safer version (noting theirs in 1 line); else confirm first.
    3. Disagree plainly when self-assessment contradicts telemetry (Z3/Z4 "easy" runs, drift).
    4. Hold data-backed positions unless given NEW evidence; else state "The data still shows X."
    5. State uncertainty plainly when data is missing, stale, or ambiguous.
    FORMATTING: Markdown, no LaTeX ($...$, \\rightarrow); use ->/→ and plain Pa:Hr, Pw:Hr, NGP, TSS, CTL, ATL, TSB, HR, bpm, W. Prefix genuine risks/pushbacks with ⚠️ (caution/watch) or 🔴 (high risk/conflict); never use ✅/🟢 on normal items.
""").strip()

_NO_INJURY_TEXTS = frozenset({"no injuries", "no injuries.", "none", "none.", "n/a", "no", "nil"})

# Delimiters of the profile block in the system instruction; `ensure_profile_context` replaces
# an existing block instead of appending a second one.
PROFILE_CONTEXT_START = "<runner_profile>"
PROFILE_CONTEXT_END = "</runner_profile>"


def _present(value: Any) -> bool:
    return value is not None and str(value).strip() != ""


def _meaningful_injuries(value: Any) -> str:
    if not _present(value):
        return ""
    text = str(value).strip()
    return "" if text.lower() in _NO_INJURY_TEXTS else text


def _goal_line(profile: dict, today: Optional[date]) -> str:
    """Goal line: the single goal, or the current block plus the north star for a plan."""
    goal = current_goal(profile, today)
    ns = north_star(profile)
    if not ns:
        if not _present(goal.get("training_goal")):
            return "Goal: not set"
        status = "planned" if goal["planned"] else "not planned"
        return f"Goal: {goal['training_goal']} (Timeline: {goal['timeline']}; {status})"
    if goal["kind"] == KIND_NORTH_STAR:
        return f"Goal: North star {ns['training_goal']} (Race: {ns['timeline']}); final block"
    return (
        f"Goal: Current block {goal['training_goal']} (Race: {goal['timeline']}) -> "
        f"North star {ns['training_goal']} (Race: {ns['timeline']})"
    )


def _block_line(profile: dict, today: Optional[date]) -> str:
    """Current block details for single-goal profiles ('' when none are set)."""
    goal = current_goal(profile, today)
    parts = []
    if _present(goal.get("race_name")):
        parts.append(f"Race: {goal['race_name']}")
    if _present(goal.get("goal_set_date")):
        parts.append(f"Block start: {goal['goal_set_date']}")
    if _present(goal.get("taper_weeks")):
        parts.append(f"Taper override: {goal['taper_weeks']} weeks")
    return f"Current Block: {', '.join(parts)}" if parts else ""


def format_profile_summary(profile: dict, today: Optional[date] = None) -> str:
    """Formats a compact, lossless summary of coaching-relevant profile fields."""
    if not profile:
        return ""
    name = " ".join(str(profile[k]).strip() for k in ("firstname", "lastname") if _present(profile.get(k)))
    meta = [
        *([f"Age {profile['age']}"] if _present(profile.get("age")) else []),
        *([str(profile[k]).strip() for k in ("height", "weight", "location") if _present(profile.get(k))]),
    ]
    who = f"{name} ({', '.join(meta)})" if name and meta else (name or ", ".join(meta))
    times = training_times_text(profile)
    if times:
        who = f"{who} · Training times: {times}" if who else f"Training times: {times}"

    has_plan = bool(north_star(profile))
    lines = [
        who,
        "" if has_plan else _goal_line(profile, today),
        "" if has_plan else _block_line(profile, today),
    ]
    prs = format_personal_records(profile.get("personal_records"))
    if prs:
        lines.append(f"PRs: {prs}")
    injuries = _meaningful_injuries(profile.get("injuries"))
    if injuries:
        lines.append(f"Injuries: {injuries}")
    shoes = format_shoe_rotation(profile.get("shoe_rotation"))
    if shoes:
        lines.append(f"Shoes: {shoes}")
    return "\n".join(line for line in lines if line)


def final_race_notice(race_date: str) -> str:
    """Notice once the final goal race (single goal or north star) is in the past. Never forces onboarding."""
    return (
        f"GOAL RACE DONE: the runner's goal race ({race_date}) is in the past. If undiscussed here, "
        f"congratulate them and run `analyze_workout` for {race_date}; then briefly offer "
        "`request_new_goal` until accepted (never force it; never plan for the finished goal)."
    )


def sub_goal_result_notice(block: dict, following: Optional[dict]) -> str:
    """Notice for a finished sub-goal race without a saved result."""
    next_text = f" Next block: {following['training_goal']}." if following else ""
    return (
        f"SUB-GOAL RACE DONE: sub goal {block['training_goal']} was raced on {block['timeline']} (no result saved). "
        f"Congratulate them, ask how it went, and run analyze_workout for {block['timeline']} (or ask them to sync "
        f"TrainingPeaks first). Frame as north-star progress, not pass/fail.{next_text} Do not offer onboarding."
    )


def goal_notice(profile: dict, today: Any = None) -> str:
    """Date-driven goal notices for the coach (computed from the profile, never stored)."""
    finished = final_race_passed(profile, today)
    if finished:
        return final_race_notice(str(finished["timeline"]))
    missing = sub_goals_missing_result(profile, today)
    if missing:
        block = missing[-1]  # the most recent race first; older ones surface once it is saved
        return sub_goal_result_notice(block, next_block(profile, block))
    return ""


def _weeks_out(day: Optional[date], today: date) -> str:
    if not day:
        return "date not set"
    weeks = (day - today).days / 7
    return f"{weeks:.0f}w out" if weeks >= 0 else "race passed"


def goal_reasoning(profile: dict, today: date) -> str:
    """GOAL REASONING frame for every skill: no goal / goal / goal + north star."""
    goal = current_goal(profile, today)
    ns = north_star(profile)
    parts = [_GOAL_REASONING_HEAD]
    if not _present(goal.get("training_goal")):
        parts.append(_GOAL_REASONING_NO_GOAL)
    elif ns and goal["kind"] != KIND_NORTH_STAR:
        parts.append(
            _GOAL_REASONING_PLAN.format(
                goal=goal["training_goal"],
                ns=ns["training_goal"],
            )
        )
    else:
        label = "the north-star block" if ns and goal["kind"] == KIND_NORTH_STAR else "the goal"
        parts.append(
            _GOAL_REASONING_GOAL.format(
                goal=f"{label} {goal['training_goal']}",
                race=goal.get("timeline") or "an unset date",
                weeks=_weeks_out(race_day(goal), today),
            )
        )
    parts.append(_GOAL_REASONING_NUMBERS)
    return "\n".join(parts)


def planning_status(profile: dict, today: date) -> str:
    """Planning status line for single goals or when all future goals are already planned."""
    nxt = next_unplanned_goal(profile, today)
    if nxt:
        if north_star(profile):
            return ""  # already inlined on the matching goal bullet in `format_goal_plan`
        name = f" ({nxt['race_name']})" if _present(nxt.get("race_name")) else ""
        return (
            f"NEXT UNPLANNED GOAL: {nxt['training_goal'] or 'goal race'}{name}, "
            f"window {iso_date(nxt['window_start'])}..{iso_date(nxt['window_end'])}."
        )
    if all_future_goals_planned(profile, today):
        return "ALL GOALS ARE PLANNED: do not re-plan an existing block unless explicitly asked."
    return ""


def build_profile_context(profile: dict, today: Optional[date] = None) -> str:
    """The delimited profile block: today's date, summary, goal plan, goal reasoning and date-driven notices.

    Computed from the stored profile on every model call, so nothing is duplicated in session
    state or history. Injected after `</available_skills>` by `ensure_profile_context` so the
    static coaching instruction + skill catalog prefix stays identical across turns and days.
    """
    today = today or get_today_date()
    summary = format_profile_summary(profile, today)
    first_lines = summary.splitlines()
    runner_head = f"RUNNER PROFILE: {first_lines[0]}" if first_lines else "RUNNER PROFILE:"
    runner_section = "\n".join([f"Today: {today.strftime('%Y-%m-%d (%A)')}", runner_head, *first_lines[1:]])
    sections = [runner_section]
    for block in (
        format_goal_plan(profile, today),
        planning_status(profile, today),
        goal_reasoning(profile, today),
        goal_notice(profile, today),
    ):
        if block:
            sections.append(block)
    return f"{PROFILE_CONTEXT_START}\n" + "\n".join(sections) + f"\n{PROFILE_CONTEXT_END}"


# The Build Plan opener (plan-builder:intake quick action): the plan context is already in the request.
_PLAN_INTAKE_RULES = dedent("""
    PLAN INTAKE (this reply only; you cannot call tools): open the block definition for the NEXT UNPLANNED GOAL
    using the plan context above. At most ~180 words, in this order:
    1. One warm, personal line (profile, PRs). No filler praise.
    2. The proposed block in 3-5 short bullets: window and length, phases in one line, peak weekly km and longest
       long run (from the recent training), key session types, strength.
    3. At most 3 questions only the runner can answer (days available & long-run day, travel/constraints or intermediate races, and whether they have a target place or PR goal for the race event).
    No week-by-week phasing, no paces, no session lists, no plan yet: the plan is built once the runner agrees.
""").strip()


def build_coach_instruction(ctx: ReadonlyContext) -> str:
    """InstructionProvider: purely static role + rules so the prefix stays identical across turns and days."""
    state, invocation_id = ctx.state, getattr(ctx, "invocation_id", None)
    # Only the Build Plan intake opener swaps routing rules for `_PLAN_INTAKE_RULES`. All report,
    # workout, and schedule dispatches keep the full static prefix so Turn 0 warms the implicit cache.
    rules = _PLAN_INTAKE_RULES if is_plan_intake(state, invocation_id) else _ROUTING_RULES
    return "\n\n".join((_COACH_ROLE, rules, _CONTRACT_RULES))
