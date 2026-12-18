"""Single source of truth for sport sets and workout-title classification."""

import re
from typing import Any, Iterable, Optional

from .dates import parse_iso_timestamp
from .workout_status import is_workout_completed

RUN_SPORTS = {"run", "running", "trail run", "treadmill"}
BIKE_SPORTS = {"bike", "cycling", "mtnbike", "gravel", "virtualride"}
STRENGTH_SPORTS = {"strength", "gym", "weighttraining", "s&c"}
# Calendar placeholders that carry no training load.
NON_TRAINING_SPORTS = {"DayOff", "Other"}

RACE_RE = re.compile(r"\b(race|parkrun|time[- ]?trial|tt|wedstrijd)\b", re.IGNORECASE)
_MARATHON_RACE_RE = re.compile(r"\b(?:half[\s-]+)?marathon\b", re.IGNORECASE)
_NOT_MARATHON_RACE_RE = re.compile(
    r"\b(pace|mp|hmp|long|easy|recovery|tempo|threshold|interval|taper|tune[- ]?up|"
    r"shake[- ]?out|run|block|build|training|plan|prep|sim\w*|workout|week)\b",
    re.IGNORECASE,
)
# Titles that mention "race" without being one (race-pace blocks, shakeouts, ...).
NOT_RACE_RE = re.compile(
    r"\brace[- ]?(pace|week|prep|specific|sim\w*)\b|\b(pre|post)[- ]?race\b|^event\b",
    re.IGNORECASE,
)
# Short neuromuscular stride add-ons (<= 30 s or <= 150 m) do not turn an easy run into quality.
_STRIDE_CLAUSE_RE = re.compile(
    r"(?:\+\s*)?\b\d+\s*[x×]\s*(?:"
    r"(?:[1-2]?\d|30)\s*(?:(?:s|sec(?:onds?)?)\b|\")"
    r"|(?:[1-9]\d|1[0-4]\d|150)\s*m\b"
    r")(?:\s+strides?\b)?",
    re.IGNORECASE,
)
QUALITY_RE = re.compile(
    r"(interval|tempo|threshold|speed|reps|\bmp\b|marathon pace|race pace|canova|"
    r"progression|hills?\b|fartlek|vo2|\bpush\b|\d+\s*x\s*\d+|@(?:5k|10k|hm|hmp|m|mp|t|i|rp|h)\b)",
    re.IGNORECASE,
)


def is_race_title(title: str) -> bool:
    """True when the title names an actual race or time trial."""
    title = title or ""
    if NOT_RACE_RE.search(title):
        return False
    if RACE_RE.search(title):
        return True
    return bool(_MARATHON_RACE_RE.search(title)) and not _NOT_MARATHON_RACE_RE.search(title)


# A structured step targeting at least this % of threshold (pace or HR) for >= 60 s makes the run quality.
QUALITY_TARGET_PCT = 87.0
QUALITY_MIN_STEP_S = 60.0


def _to_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def has_quality_interval(intervals: Optional[Iterable[Any]]) -> bool:
    """True when any structured work step lasts >= 60 s at >= 87% of threshold (pace or HR)."""
    for item in intervals or ():
        if not isinstance(item, dict):
            continue
        dur = _to_float(item.get("duration_s"))
        target = item.get("target")
        if dur is None or dur < QUALITY_MIN_STEP_S or not isinstance(target, dict):
            continue
        lo, hi = _to_float(target.get("lo")), _to_float(target.get("hi"))
        if lo is not None and hi is not None and (lo + hi) / 2.0 >= QUALITY_TARGET_PCT:
            return True
    return False


def is_quality_title(title: str) -> bool:
    """True for races and structured intensity sessions (intervals, tempo, reps, ...)."""
    title = title or ""
    if is_race_title(title):
        return True
    cleaned = _STRIDE_CLAUSE_RE.sub(" ", title)
    return bool(QUALITY_RE.search(cleaned))


_SPORT_TIERS = ((RUN_SPORTS, 0), (BIKE_SPORTS, 1), (STRENGTH_SPORTS, 3))
_NON_TRAINING_LOWER = {s.lower() for s in NON_TRAINING_SPORTS}


def sport_tier(workout: dict, *, default_sport: str = "") -> int:
    """Priority tier when ranking same-day workouts (run=0, bike=1, other=2, strength=3, non-training=4)."""
    sport = (workout.get("sport") or default_sport).strip().lower()
    if sport in _NON_TRAINING_LOWER:
        return 4
    for family, tier in _SPORT_TIERS:
        if sport in family:
            return tier
    return 2


_SPORT_FAMILIES = {"run": RUN_SPORTS, "bike": BIKE_SPORTS, "strength": STRENGTH_SPORTS}


def select_primary_workout(
    workouts: list[dict], sport: Optional[str] = None
) -> tuple[Optional[dict], list[dict], bool]:
    """(primary, others, sport_matched) of one day's workouts, shared by the schedule and workout analysis.

    `sport` ('run' | 'bike' | 'strength' or a sport name) narrows the choice when such a workout exists
    (sport_matched is False when none does). Ranking: sport tier (run > bike > other > strength >
    non-training), highest TSS, longest duration (actual when completed, else planned), earliest start.
    """
    if not workouts:
        return None, [], True
    want = (sport or "").strip().lower()

    def sport_of(w: dict) -> str:
        return (w.get("sport") or "Run").strip().lower()

    pool = [w for w in workouts if (sport_of(w) in _SPORT_FAMILIES[want] if want in _SPORT_FAMILIES
                                    else sport_of(w) == want)] if want else workouts

    def rank(w: dict) -> tuple:
        kind = "actual" if is_workout_completed(w) else "planned"
        tss = _to_float(w.get(f"tss_{kind}")) or _to_float(w.get("tss")) or 0.0
        ts = parse_iso_timestamp(w.get("start_time") or w.get("date"))
        return (sport_tier(w, default_sport="Run"), -tss, -(_to_float(w.get(f"duration_{kind}")) or 0.0),
                ts.timestamp() if ts else 0.0)

    primary = min(pool or workouts, key=rank)
    return primary, [w for w in workouts if w is not primary], bool(pool) or not want
