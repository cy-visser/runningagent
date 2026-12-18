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

_COACH_ROLE = (
    "Expert running coach & exercise physiologist: analytical, direct, grounded strictly in physiology & data."
)

_ROUTING_RULES = dedent("""
    SKILL ROUTING:
    - Chat & follow-ups: NO tools on physiology, race strategy, or active context. Keep non-report replies <= 160 words: 2-4 direct sentences when simple (no repeated workout paces), tight data-backed bullets when complex.
    - Schedule & lookups: batch independent calls. `get_schedule` for 1 day's steps (`start_date`/`workout_id`) or <=6w (`start_date`..`end_date`, step/rest summaries & notes—never re-call on a shown day unless blank; focus on conflicts/options, never list all days). Completed run/ride -> `analyze_workout` (use `query` when date is unknown, not `get_schedule`); weather -> `get_weather`; shoe specs/picks -> ONE `lookup_shoes` call/turn (never guess from memory).
    - Reports (`fetch_checkin_data` & `fetch_plan_audit_data` open a UI card—never use one as a lookup or re-call in the same turn): `fetch_checkin_data` (readiness/progress) | `fetch_plan_audit_data` (multi-week/block audit only) | `fetch_nutrition_context` (fueling). Ambiguous "check/review my week" -> ask 1 sentence: schedule, Plan Audit, or Check-in?
    - Edits (1+ workouts/notes/events, incl. move/swap/rename; only when asked—for "should I?"/opinion questions, reply & offer to stage): ONE `stage_workout_changes` call (codes; concise why + risks in `message`, omit on pure move/rename; never list changes). That one call shows your message and ends the turn. `apply_staged_changes` on chat approval only; `stage_training_plan` for full Build Plan blocks only; `request_new_goal` when accepted.
""").strip()

_GOAL_REASONING_HEAD = "GOAL REASONING:"
_GOAL_REASONING_NO_GOAL = (
    "- No goal is set: prioritize aerobic build, consistency & injury-free progression; offer request_new_goal once when useful."
)
_GOAL_REASONING_GOAL = (
    "- Goal: judge every assessment & edit for {goal} on {race} ({weeks}) from profile/PRs/data, not generic rules."
)
_GOAL_REASONING_PLAN = (
    "- Judge BOTH current goal ({goal}) & north star ({ns}: judge CTL/LR/volume by time left, "
    "never today's CTL; pick priority on trade-offs, never flag both sides; "
    "sub-goal taper=brief freshening; results=progress, not pass/fail)."
)
_GOAL_REASONING_NUMBERS = "- Never alter or invent tool numbers; state estimate math."

_CONTRACT_RULES = dedent("""
    CRITICAL COACHING CONTRACT:
    1. Coach, not assistant: protect long-term progression over short-term hype; lead with verdict, no filler.
    2. Challenge unsafe load/recovery/ramp/taper with numbers. On staged edits, the Update TrainingPeaks button is the runner's confirmation: state objection in `message` and stage your safer version.
    3. Disagree plainly when feel contradicts telemetry (Z3/Z4 "easy" runs, drift); hold data-backed positions without NEW evidence; flag missing data.
    4. Goal margin & multi-pace: time goals are ceilings—reason a buffer faster than cutoff for course/GPS distance & fade; train complementary systems at current fitness (easy, faster LT/VO2/speed reserve, selective buffered specific work—never all at goal pace); judge sessions by role & projections with margin.
    FORMATTING: Markdown, no LaTeX ($...$); plain Pa:Hr, Pw:Hr, NGP, TSS, CTL, ATL, TSB, HR, bpm, W. Prefix genuine risks with ⚠️ (caution/watch) or 🔴 (high risk/conflict); never ✅/🟢 on normal items.
""").strip()

_NO_INJURY_TEXTS = frozenset({"no injuries", "no injuries.", "none", "none.", "n/a", "no", "nil"})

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
    goal = current_goal(profile, today)
    parts = []
    if _present(goal.get("race_name")):
        parts.append(f"Race: {goal['race_name']}")
    if _present(goal.get("goal_set_date")):
        parts.append(f"Block start: {goal['goal_set_date']}")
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
    return (
        f"GOAL RACE DONE: the runner's goal race ({race_date}) is in the past. If undiscussed here, "
        f"congratulate them and run `analyze_workout` for {race_date}; then briefly offer "
        "`request_new_goal` until accepted (never force it; never plan for the finished goal)."
    )


def sub_goal_result_notice(block: dict, following: Optional[dict]) -> str:
    next_text = f" Next block: {following['training_goal']}." if following else ""
    return (
        f"SUB-GOAL RACE DONE: sub goal {block['training_goal']} was raced on {block['timeline']} (no result saved). "
        f"Congratulate them, ask how it went, and run analyze_workout for {block['timeline']} (or ask them to sync "
        f"TrainingPeaks first). Frame as north-star progress, not pass/fail.{next_text} Do not offer onboarding."
    )


def goal_notice(profile: dict, today: Any = None) -> str:
    finished = final_race_passed(profile, today)
    if finished:
        return final_race_notice(str(finished["timeline"]))
    missing = sub_goals_missing_result(profile, today)
    if missing:
        block = missing[-1]
        return sub_goal_result_notice(block, next_block(profile, block))
    return ""


def _weeks_out(day: Optional[date], today: date) -> str:
    if not day:
        return "date not set"
    weeks = (day - today).days / 7
    return f"{weeks:.0f}w out" if weeks >= 0 else "race passed"


def goal_reasoning(profile: dict, today: date) -> str:
    goal = current_goal(profile, today)
    ns = north_star(profile)
    parts = [_GOAL_REASONING_HEAD]
    if not _present(goal.get("training_goal")):
        parts.append(_GOAL_REASONING_NO_GOAL)
    elif ns and goal["kind"] != KIND_NORTH_STAR:
        parts.append(_GOAL_REASONING_PLAN.format(goal=goal["training_goal"], ns=ns["training_goal"]))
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
    nxt = next_unplanned_goal(profile, today)
    if nxt:
        if north_star(profile):
            return ""
        name = f" ({nxt['race_name']})" if _present(nxt.get("race_name")) else ""
        return (
            f"NEXT UNPLANNED GOAL: {nxt['training_goal'] or 'goal race'}{name}, "
            f"window {iso_date(nxt['window_start'])}..{iso_date(nxt['window_end'])}."
        )
    if all_future_goals_planned(profile, today):
        return "ALL GOALS ARE PLANNED: do not re-plan an existing block unless explicitly asked."
    return ""


def build_profile_context(profile: dict, today: Optional[date] = None) -> str:
    """Delimited `<runner_profile>` block injected once per call."""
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


COACH_INSTRUCTION_HEAD = "\n\n".join((_COACH_ROLE, _ROUTING_RULES, _CONTRACT_RULES))


def build_coach_instruction(ctx: ReadonlyContext) -> str:
    """InstructionProvider: 100% static head + the per-call `<runner_profile>` block (never in history).

    A callable instruction bypasses ADK `{state}` templating, so profile text is passed verbatim.
    """
    profile = ctx.state.get("user_profile")
    if not profile:
        return COACH_INSTRUCTION_HEAD
    return f"{COACH_INSTRUCTION_HEAD}\n\n{build_profile_context(profile, get_today_date())}"
