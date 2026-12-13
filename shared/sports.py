"""Single source of truth for sport sets and workout-title classification."""

import re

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
