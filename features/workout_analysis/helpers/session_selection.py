from datetime import date
import re
from typing import Optional

from ....shared.dates import monday_of, parse_date, parse_iso_timestamp
from ....shared.sports import BIKE_SPORTS, RUN_SPORTS, sport_tier
from ....shared.units import as_float
from ....shared.workout_status import is_workout_completed

_SPORT_FAMILIES = {"run": RUN_SPORTS, "bike": BIKE_SPORTS}
MAX_QUERY_CANDIDATES = 12


def _sport_key(workout: dict) -> str:
    return (workout.get("sport") or "").strip().lower()


def _start_ordinal(workout: dict) -> float:
    ts = parse_iso_timestamp(workout.get("start_time") or workout.get("date"))
    return ts.timestamp() if ts else 0.0


def select_primary_workout(
    completed: list[dict], sport: Optional[str] = None
) -> tuple[Optional[dict], list[dict]]:
    """Returns (primary, others) for a day's completed workouts.

    `sport` ('run' / 'bike') restricts the choice to that family when one exists.
    Ranking: sport tier (run > bike > other endurance > strength > non-training),
    then highest actual TSS, longest duration, latest start.
    """
    if not completed:
        return None, []
    family = _SPORT_FAMILIES.get((sport or "").strip().lower())
    pool = [w for w in completed if family and _sport_key(w) in family] or completed
    primary = min(pool, key=lambda w: (
        sport_tier(w),
        -(as_float(w.get("tss_actual")) or 0.0),
        -(as_float(w.get("duration_actual")) or 0.0),
        -_start_ordinal(w),
    ))
    return primary, [w for w in completed if w is not primary]


def format_other_sessions(others: list[dict], date_iso: str) -> str:
    """One-line disclosure of the day's other completed sessions, or '' when none."""
    items = []
    for w in others or []:
        details = [w.get("sport") or "Workout"]
        hours = as_float(w.get("duration_actual"))
        if hours:
            details.append(f"{round(hours * 60)} min")
        tss = as_float(w.get("tss_actual"))
        if tss is not None:
            details.append(f"TSS {round(tss, 1)}")
        details.append(f"id {w.get('id')}")
        items.append(f"'{w.get('title') or w.get('sport') or 'Workout'}' ({', '.join(details)})")
    if not items:
        return ""
    return (
        f"Other completed sessions on {date_iso} (not analysed): {'; '.join(items)}. "
        "Call analyze_workout(workout_id=...) to analyse one."
    )


NO_WORKOUT_PREFIX = "No completed workout"


def format_no_workout(date_iso: str, day_workouts: list[dict], recent_workouts: list[dict]) -> str:
    """Runner-facing reply for a date without a completed workout."""
    msg = f"{NO_WORKOUT_PREFIX} on {date_iso} in TrainingPeaks."
    planned = [w.get("title") or w.get("sport") or "Workout" for w in day_workouts]
    if planned:
        msg += f" Planned that day: {', '.join(planned)}."
    done = [w for w in recent_workouts if is_workout_completed(w)]
    if done:
        last = max(done, key=_start_ordinal)
        msg += f" Your most recent completed workout is {last.get('title') or last.get('sport')} on {str(last.get('date'))[:10]}."
    return msg + " If you've already trained, sync it to TrainingPeaks and ask again, or tell me which date to analyze."


def _filter_by_sport(workouts: list[dict], sport: Optional[str]) -> list[dict]:
    want = (sport or "").strip().lower()
    if not want:
        return list(workouts)
    family = _SPORT_FAMILIES.get(want)
    return [w for w in workouts if (_sport_key(w) in family if family else _sport_key(w) == want)]


def _norm_query_text(text: Optional[str]) -> str:
    """Normalizes workout titles/descriptions and queries for interval-aware matching."""
    s = str(text or "").casefold().replace("×", "x")
    s = re.sub(r"(\d)\s*x\s*\(?\s*(\d)", r"\1x\2", s)
    s = re.sub(r"(\d)\s+(km|k|m|mi|min|s)\b", r"\1\2", s)
    s = re.sub(r"(\d)km\b", r"\1k", s)
    s = re.sub(r"(\d{3,})m\b", r"\1", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _matches_term(haystack: str, needle: str) -> bool:
    if not haystack or not needle:
        return False
    left = r"(?<!\d)" if needle[0].isdigit() else r"(?<![a-z0-9])"
    right = r"(?!\d)" if needle[-1].isdigit() else ""
    return bool(re.search(f"{left}{re.escape(needle)}{right}", haystack))


def match_completed_workout(
    completed: list[dict],
    query: str,
    *,
    sport: Optional[str] = None,
    anchor_date: Optional[date] = None,
) -> Optional[dict]:
    """Matches a completed workout by normalized title/description query.

    Ranks title phrase > all title tokens > description phrase > all description tokens.
    Filters strictly by `sport` when provided. Breaks ties toward `anchor_date` (exact day,
    same ISO week, nearest day, newest) or simply newest when `anchor_date` is omitted.
    """
    norm_q = _norm_query_text(query)
    if not norm_q or not completed:
        return None
    pool = _filter_by_sport(completed, sport)
    if not pool:
        return None
    tokens = norm_q.split()
    anchor_monday = monday_of(anchor_date) if anchor_date is not None else None

    best_key: Optional[tuple] = None
    best_workout: Optional[dict] = None
    for w in pool:
        title_n = _norm_query_text(w.get("title"))
        desc_n = _norm_query_text(w.get("description"))
        if _matches_term(title_n, norm_q):
            tier = 0
        elif len(tokens) > 1 and all(_matches_term(title_n, tok) for tok in tokens):
            tier = 1
        elif _matches_term(desc_n, norm_q):
            tier = 2
        elif len(tokens) > 1 and all(_matches_term(desc_n, tok) for tok in tokens):
            tier = 3
        else:
            continue

        ord_ts = _start_ordinal(w)
        if anchor_date is not None:
            w_day = parse_date(w.get("date") or w.get("start_time"))
            if w_day is not None:
                key: tuple = (
                    tier,
                    0 if w_day == anchor_date else 1,
                    0 if monday_of(w_day) == anchor_monday else 1,
                    abs((w_day - anchor_date).days),
                    -ord_ts,
                )
            else:
                key = (tier, 2, 2, 9999, -ord_ts)
        else:
            key = (tier, -ord_ts)

        if best_key is None or key < best_key:
            best_key = key
            best_workout = w
    return best_workout


def format_no_query_match(
    query: str,
    start_iso: str,
    end_iso: str,
    completed: list[dict],
    sport: Optional[str] = None,
) -> str:
    """Non-terminal tool message listing recent completed candidates when `query` matches nothing."""
    shown = _filter_by_sport(completed, sport) or list(completed)
    if not shown:
        return f"No completed workouts found in {start_iso}..{end_iso} matching '{query}'."
    ordered = sorted(shown, key=_start_ordinal, reverse=True)[:MAX_QUERY_CANDIDATES]
    items = []
    for w in ordered:
        day = str(w.get("date") or w.get("start_time") or "")[:10]
        w_sport = (w.get("sport") or "Workout").strip()
        title = str(w.get("title") or w_sport).strip()
        wid = w.get("id") or w.get("workout_id")
        id_part = f" [{wid}]" if wid is not None else ""
        items.append(f"{day} {w_sport} '{title}'{id_part}")
    return (
        f"No completed workout matching '{query}' in {start_iso}..{end_iso}. "
        f"Completed: {'; '.join(items)}. Call analyze_workout(workout_id=...) if one matches."
    )
