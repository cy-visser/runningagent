from datetime import date, timedelta
import re
from typing import Optional

from ....shared.calendar_notes import format_day_notes
from ....shared.dates import monday_of, parse_date, parse_iso_timestamp
from ....shared.sports import (
    BIKE_SPORTS,
    NON_TRAINING_SPORTS,
    RUN_SPORTS,
    STRENGTH_SPORTS,
    is_quality_title,
    sport_tier,
)
from ....shared.units import as_float
from ....shared.workout_status import is_workout_completed

_SPORT_FAMILIES = {"run": RUN_SPORTS, "bike": BIKE_SPORTS}
_NON_TRAINING_LOWER = frozenset(s.lower() for s in NON_TRAINING_SPORTS)
_LONG_TITLE_RE = re.compile(r"\blong\s+(?:run|ride)\b", re.IGNORECASE)
_LIGHT_STRENGTH_RE = re.compile(r"\b(mobility|stretch|yoga|foam|activation|light)\b", re.IGNORECASE)
LONG_RUN_HOURS = 1.5
LONG_BIKE_HOURS = 2.0
MIN_STRENGTH_HOURS = 0.33
HARD_PRIOR_TSS_X_CTL = 1.5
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


def _local_hhmm(start_time: Optional[str]) -> Optional[str]:
    text = str(start_time or "")
    if "T" not in text:
        return None
    hhmm = text.split("T", 1)[1][:5]
    return hhmm if len(hhmm) == 5 and hhmm != "00:00" else None


def _format_prior_day_items(day_workouts: list[dict]) -> str:
    if not day_workouts:
        return "No completed sessions."
    items: list[str] = []
    tss_vals: list[float] = []
    for w in sorted(day_workouts, key=_start_ordinal):
        details = [str(w.get("sport") or "Workout").strip()]
        hhmm = _local_hhmm(w.get("start_time"))
        if hhmm:
            details.append(hhmm)
        dist_km = as_float(w.get("distance_actual_km"))
        if dist_km is not None and dist_km > 0:
            details.append(f"{dist_km:.1f} km")
        hours = as_float(w.get("duration_actual"))
        if hours is not None and hours > 0:
            mins = round(hours * 60)
            if mins > 0:
                details.append(f"{mins} min")
        tss = as_float(w.get("tss_actual"))
        if tss is not None:
            details.append(f"TSS {round(tss)}")
            tss_vals.append(tss)
        title = str(w.get("title") or w.get("sport") or "Workout").strip()
        items.append(f"'{title}' ({', '.join(details)})")
    line = "; ".join(items)
    if len(tss_vals) >= 2:
        line += f" — total TSS {round(sum(tss_vals))}"
    return line


def format_prior_training(workouts: Optional[list[dict]], workout_date: date, *, days: int = 1) -> str:
    """Compact factual summary of completed training before `workout_date`, or '' when unavailable."""
    if workouts is None or days < 1:
        return ""
    by_day: dict[date, list[dict]] = {}
    for w in workouts:
        if not isinstance(w, dict) or not is_workout_completed(w):
            continue
        if _sport_key(w) in _NON_TRAINING_LOWER:
            continue
        d = parse_date(w.get("date") or w.get("start_time"))
        if d is not None:
            by_day.setdefault(d, []).append(w)
    prior_days = [workout_date - timedelta(days=offset) for offset in range(days, 0, -1)]
    if days == 1:
        d = prior_days[0]
        return f"**Prior-day training ({d.isoformat()}, {d.strftime('%a')}):** {_format_prior_day_items(by_day.get(d, []))}"
    lines = [f"**Prior training ({days} days):**"]
    for d in prior_days:
        lines.append(f"- {d.isoformat()} ({d.strftime('%a')}): {_format_prior_day_items(by_day.get(d, []))}")
    return "\n".join(lines)


def _pmc_row(daily_pmc: Optional[list[dict]], workout_date: date) -> Optional[dict]:
    if not daily_pmc:
        return None
    iso = workout_date.isoformat()
    return next((r for r in daily_pmc if isinstance(r, dict) and str(r.get("date", ""))[:10] == iso), None)


def is_hard_prior_day(
    workouts: Optional[list[dict]],
    workout_date: date,
    daily_pmc: Optional[list[dict]] = None,
) -> bool:
    """True when completed training on `workout_date - 1 day` explains an acute single-day HRV dip."""
    if not workouts:
        return False
    prior_day = workout_date - timedelta(days=1)
    total_tss = 0.0
    for w in workouts:
        if not isinstance(w, dict) or not is_workout_completed(w):
            continue
        sport = _sport_key(w)
        if sport in _NON_TRAINING_LOWER:
            continue
        if parse_date(w.get("date") or w.get("start_time")) != prior_day:
            continue
        title = str(w.get("title") or "").strip()
        hours = as_float(w.get("duration_actual"))
        tss = as_float(w.get("tss_actual"))
        if tss is not None:
            total_tss += tss
        if sport in STRENGTH_SPORTS:
            if not _LIGHT_STRENGTH_RE.search(title) and (hours is None or hours >= MIN_STRENGTH_HOURS):
                return True
            continue
        if is_quality_title(title) or _LONG_TITLE_RE.search(title):
            return True
        if sport in RUN_SPORTS and hours is not None and hours >= LONG_RUN_HOURS:
            return True
        if sport in BIKE_SPORTS and hours is not None and hours >= LONG_BIKE_HOURS:
            return True
    row = _pmc_row(daily_pmc, workout_date)
    ctl = as_float(row.get("ctl")) if row else None
    return bool(ctl is not None and ctl > 0 and total_tss >= HARD_PRIOR_TSS_X_CTL * ctl)


def format_recent_notes(notes: Optional[list[dict]], start_day: date, end_day: date) -> str:
    """Compact bullet list of non-trivial calendar notes in `start_day..end_day`, or '' when none."""
    if not notes or end_day < start_day:
        return ""
    clean = [n for n in notes if isinstance(n, dict)]
    lines: list[str] = []
    for offset in range((end_day - start_day).days + 1):
        day = start_day + timedelta(days=offset)
        for entry in format_day_notes(clean, day):
            lines.append(f"- {day.isoformat()} ({day.strftime('%a')}): {entry}")
    if not lines:
        return ""
    return "**Calendar notes:**\n" + "\n".join(lines)


def format_pmc_line(daily_pmc: Optional[list[dict]], workout_date: date) -> str:
    """Single-line CTL/ATL/TSB summary for `workout_date`, or '' when missing."""
    row = _pmc_row(daily_pmc, workout_date)
    if not row:
        return ""
    ctl = as_float(row.get("ctl"))
    atl = as_float(row.get("atl"))
    tsb = as_float(row.get("tsb"))
    parts: list[str] = []
    if ctl is not None:
        parts.append(f"CTL {ctl:.1f}")
    if atl is not None:
        parts.append(f"ATL {atl:.1f}")
    if tsb is not None:
        parts.append(f"TSB {tsb:+.1f}")
    if not parts:
        return ""
    ratio = f" (ATL:CTL {atl / ctl:.2f})" if (atl is not None and ctl is not None and ctl > 0) else ""
    return f"- Load (PMC): {' | '.join(parts)}{ratio}"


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
