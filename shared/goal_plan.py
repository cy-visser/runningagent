"""Goal plans: a single goal race, or a north star with dated sub-goal training blocks."""

from datetime import date, timedelta
from typing import Any, Optional

from .dates import get_today_date, monday_of, parse_date
from .goal_distance import resolve_goal_distance

GOAL_TYPE_SINGLE = "single"
GOAL_TYPE_PLAN = "plan"
GOAL_TYPE_NONE = "none"

KIND_SINGLE = "single"
KIND_SUB_GOAL = "sub_goal"
KIND_NORTH_STAR = "north_star"
KIND_NONE = "none"


def normalize_timeline(timeline: Optional[str]) -> Optional[str]:
    """Returns the goal date as ISO (YYYY-MM-DD) when parseable, else the raw value."""
    parsed = parse_date(timeline) if timeline else None
    return parsed.isoformat() if parsed else timeline


def is_plan(profile: Optional[dict]) -> bool:
    """True when the runner set a north star with sub goals."""
    return (profile or {}).get("goal_type") == GOAL_TYPE_PLAN


def is_no_goal(profile: Optional[dict]) -> bool:
    """True when the runner explicitly has no active goal set."""
    return (profile or {}).get("goal_type") == GOAL_TYPE_NONE


def _iso(day: Optional[date]) -> Optional[date | str]:
    return day.isoformat() if day else None


def race_day(block: dict) -> Optional[date]:
    return parse_date(block.get("timeline"))


def _block(kind: str, data: dict, index: Optional[int] = None, start: Optional[str] = None) -> dict:
    return {
        "kind": kind,
        "index": index,
        "training_goal": data.get("goal"),
        "race_name": data.get("race_name"),
        "goal_set_date": start or data.get("start_date"),
        "timeline": data.get("race_date"),
        "result": data.get("result"),
        "planned": bool(data.get("planned")),
    }


def blocks(profile: Optional[dict]) -> list[dict]:
    """Training blocks of a plan in race order: sub goals, then the north star.

    The north-star block starts on its own start_date, or the day after the last sub-goal race.
    Each sub-goal block keeps `index`, its position in the stored `sub_goals` list.
    """
    if not is_plan(profile):
        return []
    subs = [(i, s) for i, s in enumerate(profile.get("sub_goals") or []) if isinstance(s, dict)]
    subs.sort(key=lambda pair: parse_date(pair[1].get("race_date")) or date.max)
    out = [_block(KIND_SUB_GOAL, s, index=i) for i, s in subs]

    north_star_data = profile.get("north_star") or {}
    if north_star_data:
        start = north_star_data.get("start_date")
        if not start and out:
            last_race = race_day(out[-1])
            start = _iso(last_race + timedelta(days=1)) if last_race else None
        out.append(_block(KIND_NORTH_STAR, north_star_data, start=start))
    return out


def _single_goal(profile: dict) -> dict:
    if is_no_goal(profile):
        return {
            "kind": KIND_NONE,
            "index": None,
            "training_goal": None,
            "race_name": None,
            "goal_set_date": None,
            "timeline": None,
            "result": None,
            "planned": False,
        }
    return {
        "kind": KIND_SINGLE,
        "index": None,
        "training_goal": profile.get("training_goal"),
        "race_name": profile.get("race_name"),
        "goal_set_date": profile.get("goal_set_date"),
        "timeline": profile.get("timeline"),
        "result": None,
        "planned": bool(profile.get("planned")),
    }


def current_goal(profile: Optional[dict], today: Optional[date] = None) -> dict:
    """The goal that drives training now, with single-goal profile keys.

    Single goal: the profile's own fields. Plan: the first block whose race is today or
    later (the last block once every race has passed). `before_start` is True between
    blocks, i.e. before the active block's start date.
    """
    profile = profile or {}
    today = today or get_today_date()
    all_blocks = blocks(profile)
    if not all_blocks:
        return {**_single_goal(profile), "before_start": False}
    active = next((b for b in all_blocks if (race_day(b) or date.max) >= today), all_blocks[-1])
    start = parse_date(active["goal_set_date"])
    return {**active, "before_start": bool(start and today < start)}


def goal_key(block: Optional[dict]) -> str:
    """Canonical cache key '{kind}:{training_goal}:{timeline}' for an active goal block."""
    if not block:
        return ""
    kind = str(block.get("kind") or "").strip()
    goal = str(block.get("training_goal") or "").strip().lower()
    tl = normalize_timeline(block.get("timeline")) or ""
    return f"{kind}:{goal}:{tl}"


def active_race_goal(profile: Optional[dict], today: Optional[date] = None) -> tuple[dict, Optional[str], str]:
    """Resolves `(goal_block, goal_label, status)` for Race Predictor.

    `status` is `'ok'` when an upcoming supported race goal (single, sub-goal or north star) is active;
    otherwise `'no_goal'`, `'race_passed'` or `'non_race_goal'`.
    """
    today = today or get_today_date()
    goal = current_goal(profile, today)
    goal_text = str(goal.get("training_goal") or "").strip()
    if is_no_goal(profile) or not goal_text:
        return goal, None, "no_goal"
    if final_race_passed(profile, today) is not None:
        return goal, None, "race_passed"
    label = resolve_goal_distance(goal_text)
    if not label:
        return goal, None, "non_race_goal"
    return goal, label, "ok"


def goal_list(profile: Optional[dict]) -> list[dict]:
    """Every goal in race order: the plan's blocks, or the single goal (when it has a target)."""
    profile = profile or {}
    if is_no_goal(profile):
        return []
    if is_plan(profile):
        return blocks(profile)
    single = _single_goal(profile)
    return [single] if single["training_goal"] or single["timeline"] else []


def snap_new_block_start(start: date, end: Optional[date] = None) -> date:
    """Snaps a weekend (Sat/Sun) new-block start date forward to Monday when `end` allows it."""
    if start.weekday() < 5:
        return start
    next_mon = start + timedelta(days=7 - start.weekday())
    return next_mon if end is None or next_mon <= end else start


def next_unplanned_goal(profile: Optional[dict], today: Optional[date] = None) -> Optional[dict]:
    """The first goal (race order) racing today or later that is not planned, with its block window
    (`window_start`, `window_end` = race day), or None.

    window_start: the goal's own start date if still ahead, else the day after the previous goal's
    race if still ahead, else next Monday (never after the race). Weekend start dates snap to Monday.
    """
    today = today or get_today_date()
    goals = goal_list(profile)
    for i, goal in enumerate(goals):
        race = race_day(goal)
        if not race or race < today or goal["planned"]:
            continue
        next_monday = today + timedelta(days=7 - today.weekday())
        own = parse_date(goal.get("goal_set_date"))
        prev_race = race_day(goals[i - 1]) if i > 0 else None
        after_prev = prev_race + timedelta(days=1) if prev_race else None
        start = next((d for d in (own, after_prev) if d and d > today), next_monday)
        start = snap_new_block_start(start, race)
        return {**goal, "window_start": min(start, race), "window_end": race}
    return None


def planned_goals(profile: Optional[dict], today: Optional[date] = None) -> list[dict]:
    """Every planned goal (race order) racing today or later, with its remaining window
    (`block_start`, `window_start`, `window_end` = race day, `is_active`). No weekend snap."""
    today = today or get_today_date()
    goals = goal_list(profile)
    out: list[dict] = []
    for i, goal in enumerate(goals):
        race = race_day(goal)
        if not race or race < today or not goal["planned"]:
            continue
        own = parse_date(goal.get("goal_set_date"))
        prev_race = race_day(goals[i - 1]) if i > 0 else None
        after_prev = prev_race + timedelta(days=1) if prev_race else None
        block_start = own or after_prev
        window_start = min(max(block_start, today) if block_start else today, race)
        out.append({
            **goal,
            "block_start": block_start,
            "window_start": window_start,
            "window_end": race,
            "is_active": block_start is None or block_start <= today,
        })
    return out


def all_future_goals_planned(profile: Optional[dict], today: Optional[date] = None) -> bool:
    """True when there is at least one goal racing today or later and every such goal is planned."""
    today = today or get_today_date()
    future = [g for g in goal_list(profile) if (race_day(g) or date.min) >= today]
    return bool(future) and all(g["planned"] for g in future)


def planned_update(
    profile: Optional[dict], start: date, end: date, *, planned: bool = True
) -> Optional[dict]:
    """Firestore update setting `planned` on every goal whose race falls in [start, end]
    (None when nothing changes)."""
    profile = profile or {}
    target = bool(planned)
    if is_no_goal(profile):
        return None
    if not is_plan(profile):
        race = parse_date(profile.get("timeline"))
        if race and start <= race <= end and bool(profile.get("planned")) != target:
            return {"planned": target}
        return None
    update: dict[str, Any] = {}
    subs = [dict(s) if isinstance(s, dict) else s for s in profile.get("sub_goals") or []]
    for s in subs:
        race = parse_date(s.get("race_date")) if isinstance(s, dict) else None
        if race and start <= race <= end and bool(s.get("planned")) != target:
            s["planned"] = target
            update["sub_goals"] = subs
    ns = dict(profile.get("north_star") or {})
    race = parse_date(ns.get("race_date"))
    if race and start <= race <= end and bool(ns.get("planned")) != target:
        update["north_star"] = {**ns, "planned": target}
    return update or None


def goal_race_dates(profile: Optional[dict]) -> set[date]:
    """Race days of every goal: the single goal's timeline, or each sub goal and the north star."""
    profile = profile or {}
    if is_no_goal(profile):
        return set()
    if is_plan(profile):
        days = {race_day(b) for b in blocks(profile)}
    else:
        days = {parse_date(profile.get("timeline"))}
    return {d for d in days if d}


def north_star(profile: Optional[dict]) -> Optional[dict]:
    """The north-star block of a plan, or None."""
    all_blocks = blocks(profile)
    if all_blocks and all_blocks[-1]["kind"] == KIND_NORTH_STAR:
        return all_blocks[-1]
    return None


def final_race_passed(profile: Optional[dict], today: Optional[date] = None) -> Optional[dict]:
    """The final goal (single goal or north star) when its race date is in the past, else None.

    Sub-goal races never count: they are steps of the plan, not its end.
    """
    if is_no_goal(profile):
        return None
    today = today or get_today_date()
    goal = current_goal(profile, today)
    if goal["kind"] == KIND_SUB_GOAL:
        return None
    r_day = race_day(goal)
    return goal if r_day and today > r_day else None


def sub_goals_missing_result(profile: Optional[dict], today: Optional[date] = None) -> list[dict]:
    """Sub-goal blocks whose race date has passed but that have no saved result."""
    today = today or get_today_date()
    return [
        b for b in blocks(profile)
        if b["kind"] == KIND_SUB_GOAL and not b["result"]
        and (race_day(b) or date.max) < today
    ]


def sub_goal_for_date(profile: Optional[dict], day: Any) -> Optional[dict]:
    """The sub-goal block whose race is on `day`, or None."""
    target = parse_date(day)
    if not target:
        return None
    return next(
        (b for b in blocks(profile) if b["kind"] == KIND_SUB_GOAL and race_day(b) == target),
        None,
    )


def next_block(profile: Optional[dict], block: dict) -> Optional[dict]:
    """The block after `block` in race order, or None."""
    all_blocks = blocks(profile)
    for i, b in enumerate(all_blocks):
        if b["kind"] == block.get("kind") and b["index"] == block.get("index") \
                and b["timeline"] == block.get("timeline"):
            return all_blocks[i + 1] if i + 1 < len(all_blocks) else None
    return None


def prev_block(profile: Optional[dict], block: dict) -> Optional[dict]:
    """The block before `block` in race order, or None."""
    prev = None
    for b in blocks(profile):
        if all(b.get(k) == block.get(k) for k in ("kind", "index", "timeline", "training_goal")):
            return prev
        prev = b
    return None


def block_on_date(profile: Optional[dict], day: date) -> dict:
    """Active goal block on `day` with resolved distance label, start, race and weeks_to_race."""
    goal = current_goal(profile, day)
    label = resolve_goal_distance(goal.get("training_goal"))
    monday = monday_of(day)
    race = race_day(goal)
    start = parse_date(goal.get("goal_set_date"))
    if not start:
        prev = prev_block(profile, goal)
        prev_race = race_day(prev) if prev else None
        start = prev_race + timedelta(days=1) if prev_race else None
    weeks_to_race = (monday_of(race) - monday).days // 7 if race else None
    return {"goal": goal, "label": label, "race": race, "start": start, "weeks_to_race": weeks_to_race}
