"""Session-code language shared by plan-builder and workout-creator: one compact code -> an exact TP session.

Every structured run follows one uniform clause grammar: `<KIND> <CLAUSE> [+ <CLAUSE> ...]`.
- Steady kinds (`E`, `R`, `L`) have no auto warm-up/cool-down; `L` subtracts `+` segments from total run length.
- Quality kinds (`T`, `I`, `Rp`, `M`, `P`, `H`, `F`) frame `1..N` work clauses with warm-up, strides, and cool-down.
- Every token on a structured `Run` or `Bike` must be consumed—unrecognized tokens raise `CodeError` rather than
  silently dropping workout steps, paces, or recoveries.
"""

import re
from datetime import date
from typing import Any, Optional

from ..strides import ADDED, build_strides, default_strides, ensure_strides
from ..units import collapse_spaced_units, parse_length_spec
from ..workout_builder import (
    NOMINAL_SPEED_MPS,
    builder_summary,
    builder_totals,
    pace_band,
    parse_coach_structure,
)
from .pace_zones import run_band
from .strength_templates import FOCI, focus_and_phase, strength_session


class CodeError(ValueError):
    """A session code that cannot be built (the message says why, for the coach)."""


RUN_KINDS = ("E", "R", "L", "T", "I", "RP", "M", "P", "H", "F")
RACE_KINDS = ("RACE", "EVENT")
QUALITY_KINDS = ("T", "I", "RP", "M", "P", "H", "F")
STRIDE_KINDS = ("T", "I", "RP", "M", "P", "F")
WARMUP_S, COOLDOWN_S, BIKE_WARMUP_S, BIKE_COOLDOWN_S = 900, 600, 900, 600
DEFAULT_RECOVERY = {
    "T": ("s", 120), "I": ("s", 120), "RP": ("m", 200), "M": ("s", 120), "P": ("s", 120),
    "H": ("s", 90), "F": ("s", 60), "E": ("s", 60), "R": ("s", 60), "L": ("s", 120), "B": ("s", 240),
}
DEFAULT_PACE = {"T": "T", "I": "I", "RP": "Rp", "M": "M", "H": "H", "F": "I"}
PACE_ALIASES = {
    "T": "T", "I": "I", "RP": "Rp", "H": "H", "F": "I", "E": "E", "L": "L", "R": "R",
    "5K": "5K", "10K": "10K", "HM": "HM", "M": "M", "MP": "M", "HMP": "HM",
}
_EASY_ZONE_ALIASES = frozenset({
    "Z1", "Z2", "Z1-Z2", "Z1-2", "Z1/Z2",
    "H1", "H2", "H1-H2", "H1-2", "H1/H2",
    "HR1", "HR2", "HR1-HR2", "HR1-2", "HR1/HR2",
    "EASY", "REC", "RECOVERY", "AEROBIC",
})
_EASY_HR_CAP_RE = re.compile(r"^(?:HR)?(?:<|<=|≤)\d{2,3}(?:BPM)?$")
BIKE_INTENSITY = {"SS": "Sweet Spot", "T": "Threshold Ride", "VO2": "VO2 Ride", "Z3": "Tempo Ride"}
BIKE_STEADY = {"Z1": "Recovery Ride", "Z2": "Endurance Ride", "Z3": "Tempo Ride"}
CROSS_SPORTS = {
    "swim": "Swim", "walk": "Walk", "hike": "Walk", "crosstrain": "Crosstrain", "xt": "Crosstrain",
    "elliptical": "Crosstrain", "row": "Crosstrain", "yoga": "Crosstrain",
}
CROSS_TSS_PER_MIN = {"Swim": 0.8, "Walk": 0.35, "Crosstrain": 0.6}
TIMES_OF_DAY = {"am": "07:00", "mid": "13:00", "pm": "18:00"}
_KIND_ALIASES = {
    "EASY": "E", "RECOVERY": "R", "REC": "R", "LONG": "L", "LR": "L",
    "TEMPO": "T", "THRESHOLD": "T", "THR": "T",
    "INTERVAL": "I", "INTERVALS": "I", "REPS": "RP", "SPEED": "RP",
    "FARTLEK": "F",
    "MP": "M", "PACE": "P", "HILL": "H", "HILLS": "H",
    "BIKE": "B", "RIDE": "B", "CYCLING": "B",
    "STRENGTH": "S", "STR": "S", "GYM": "S", "S&C": "S",
}
_CROSS_HEAD_ALIASES = {
    "SWIM": "swim", "WALK": "walk", "HIKE": "hike", "CROSSTRAIN": "crosstrain",
    "XT": "xt", "ELLIPTICAL": "elliptical", "ROW": "row", "YOGA": "yoga",
}

SUMMARY_CHARS = 220

_TITLES = {
    "T": "Threshold", "I": "Intervals", "RP": "Speed Reps", "M": "Marathon Pace",
    "H": "Hill Reps", "F": "Fartlek",
}
_STEP_NAMES = {"T": "Threshold", "I": "VO2max", "RP": "Speed", "M": "Marathon pace", "H": "Hill", "F": "Fartlek"}
_GOAL_TITLES = {"5K": "5K Pace", "10K": "10K Pace", "HM": "HM Pace", "M": "Marathon Pace"}
_CUES = {
    "E": "Conversational and relaxed (HR zone 1-2).",
    "R": "Very easy: short, light strides; recovery is the goal.",
    "L": "Start easy and stay relaxed; fuel every 30-45' on runs over 75'.",
    "T": "Comfortably hard and even; never race the reps.",
    "I": "Hard but even reps; jog the recoveries.",
    "RP": "Fast and relaxed with good form; full recovery between reps.",
    "M": "Lock into goal pace; practise race fuelling.",
    "P": "Lock into goal pace; even splits.",
    "H": "Strong uphill effort, jog back down; effort leads, the pace is a guide.",
    "F": "Quick, relaxed pickups; float or jog the recoveries.",
    "RACE": "Race day: 10-15' easy with strides before the start.",
    "EVENT": "Controlled event effort: lock into target pace and resist racing the crowd.",
}

_BARE_RE = re.compile(r"^(\d+(?:\.\d+)?)$")
_REPS_RE = re.compile(r"^(\d+)x(.+)$")
_NESTED_RE = re.compile(r"^(?P<sets>\d+)x\((?P<inner>.+)\)(?P<tail>.*)$", re.IGNORECASE)
_NON_REP_PAREN_RE = re.compile(r"(?<!\dx)\([^)]*\)")
_PACED_PAREN_RE = re.compile(r"@|\d{1,2}:\d\d|\+|\b\d+\s*x\s*\d+", re.IGNORECASE)
_CLOCK_RE = re.compile(r"^\d{1,2}:\d\d(?:[-–—]\d{1,2}:\d\d)?(?:/km)?$", re.IGNORECASE)
_CLOCK_RANGE_RE = re.compile(r"^\d{1,2}:[0-5]\d[-–—]\d{1,2}:[0-5]\d(?:/km)?$", re.IGNORECASE)
_AMBIGUOUS_CLOCK_RE = re.compile(r"^\d{1,2}:[0-5]\d$")
_EXPLICIT_TIME_UNIT_RE = re.compile(
    r"^\d+(?:\.\d+)?(?:'\d{0,2}\"?|h\d{0,2}'?|\"|s|secs?|seconds?|mins?|minutes?)$", re.IGNORECASE
)
BARE_KM_BELOW = 50
_BARE_REC_SEC_BELOW = 100

_LEN_BODY = (
    r"\d+(?:\.\d+)?(?:'\d{0,2}\"?|h\d{0,2}'?|:[0-5]\d|\"|s|secs?|seconds?|mins?|minutes?|"
    r"hrs?|hours?|kms?|kilometers?|kilometres?|k|mi|miles?|m|meters?|metres?)?"
)
_REC_WORD_TO_PREFIX = {
    "walk": "w", "walking": "w",
    "float": "f", "floating": "f",
    "stand": "st", "standing": "st", "passive": "st",
    "jog": "r", "jogging": "r", "rec": "r", "recovery": "r", "rest": "r",
    "r": "r", "w": "w", "f": "f",
}
_REC_MODE_WORDS_RE = r"(?:walk(?:ing)?|float(?:ing)?|stand(?:ing)?|passive|jog(?:ging)?|rec(?:overy)?|rest)"
_POSTFIX_REC_RE = re.compile(
    rf"(?<!\S)(?:r|w|f|st)?(?P<len>{_LEN_BODY})\s+(?P<mode>{_REC_MODE_WORDS_RE})(?=\s|\+|\)|$)",
    re.IGNORECASE,
)
_PREFIX_REC_RE = re.compile(
    rf"(?<!\S)(?P<mode>{_REC_MODE_WORDS_RE}|[rwf])(?:\s+(?:rec(?:overy)?|rest))?\s+(?P<len>{_LEN_BODY})(?=\s|\+|\)|$)",
    re.IGNORECASE,
)
_REC_CHAIN_JOIN_RE = re.compile(
    r"(\b(?:st|[rwf])\d[^+\s)]*)(?:\s+\+\s*|\s*\+\s+)((?:st|[rwf])\d[^+\s)]*)",
    re.IGNORECASE,
)
_REC_TOKEN_RE = re.compile(r"^(?P<p>st|[rwf])(?P<len>\d.+)$", re.IGNORECASE)
_REC_META = {
    "jog": ("Jog", "JOG"),
    "walk": ("Walk", "WALK"),
    "float": ("Float", "FLOAT"),
    "stand": ("Standing", "STAND"),
}
_PREFIX_TO_KIND = {"r": "jog", "w": "walk", "f": "float", "st": "stand"}

_WU_PREFIX_RE = re.compile(rf"(?<!\S)(?:wu|warm[-]?up)=?(?:\s+)?(?P<len>{_LEN_BODY})(?=\s|\+|$)", re.IGNORECASE)
_WU_POSTFIX_RE = re.compile(rf"(?<!\S)(?P<len>{_LEN_BODY})\s+(?:wu|warm[-]?up)(?=\s|\+|$)", re.IGNORECASE)
_CD_PREFIX_RE = re.compile(rf"(?<!\S)(?:cd|cool[-]?down)=?(?:\s+)?(?P<len>{_LEN_BODY})(?=\s|\+|$)", re.IGNORECASE)
_CD_POSTFIX_RE = re.compile(rf"(?<!\S)(?P<len>{_LEN_BODY})\s+(?:cd|cool[-]?down)(?=\s|\+|$)", re.IGNORECASE)

_FIRST_REP_RE = re.compile(r"(?:^|\s|\+|\()\d+x\S+", re.IGNORECASE)
_STRIDE_WORDS = frozenset({"stride", "strides", "st"})
_RUN_ECHO_WORDS = frozenset({
    "easy", "run", "running", "recovery", "rec", "long", "aerobic", "tempo", "threshold",
    "intervals", "interval", "reps", "speed", "hills", "hill", "fartlek", "pace", "with", "at", "and",
})
_BIKE_ECHO_WORDS = frozenset({"bike", "ride", "cycling", "endurance", "recovery", "tempo", "threshold", "with", "at"})


def _is_easy_pace_tag(tag: str) -> bool:
    return tag in _EASY_ZONE_ALIASES or bool(_EASY_HR_CAP_RE.match(tag))


def _resolved_head(raw_head: str) -> str:
    up = raw_head.upper()
    if up in _CROSS_HEAD_ALIASES:
        return "X"
    return _KIND_ALIASES.get(up, up)


def _normalize_wu_cd(tail: str) -> str:
    out = _WU_PREFIX_RE.sub(lambda m: f"wu={m.group('len')}", tail)
    out = _WU_POSTFIX_RE.sub(lambda m: f"wu={m.group('len')}", out)
    out = _CD_PREFIX_RE.sub(lambda m: f"cd={m.group('len')}", out)
    return _CD_POSTFIX_RE.sub(lambda m: f"cd={m.group('len')}", out)


def _normalize_recoveries_in_text(text: str) -> str:
    out = _POSTFIX_REC_RE.sub(lambda m: f"{_REC_WORD_TO_PREFIX[m.group('mode').lower()]}{m.group('len')}", text)
    out = _PREFIX_REC_RE.sub(lambda m: f"{_REC_WORD_TO_PREFIX[m.group('mode').lower()]}{m.group('len')}", out)
    while _REC_CHAIN_JOIN_RE.search(out):
        out = _REC_CHAIN_JOIN_RE.sub(r"\1+\2", out)
    return out


def _normalize_tail_recoveries(tail: str, head: str) -> str:
    text = _normalize_wu_cd(tail) if head in RUN_KINDS else tail
    rep_m = _FIRST_REP_RE.search(text)
    if rep_m:
        # Start right after `<N>x<len>` (keep inner tokens inside `2x(...)` normalized too).
        open_paren = text.find("(", rep_m.start(), rep_m.end())
        split_at = open_paren + 1 if open_paren != -1 else rep_m.end()
        return text[:split_at] + _normalize_recoveries_in_text(text[split_at:])
    if head in QUALITY_KINDS and "+" in text:
        return _normalize_recoveries_in_text(text)
    return text


def normalize(code: Any) -> str:
    text = str(code or "")
    for src, dst in (("’", "'"), ("‘", "'"), ("′", "'"), ("″", '"'), ("“", '"'), ("”", '"'), ("×", "x")):
        text = text.replace(src, dst)
    text = re.sub(r"\b(\d+)\s*x\s*\(", r"\1x(", text, flags=re.IGNORECASE)
    head_parts = text.split(None, 1)
    raw_head = _resolved_head(head_parts[0]) if head_parts else ""
    if raw_head in RUN_KINDS or raw_head == "B":
        text = _NON_REP_PAREN_RE.sub(
            lambda m: m.group(0) if _PACED_PAREN_RE.search(m.group(0)) else " ",
            text,
        ).strip()
    else:
        text = _NON_REP_PAREN_RE.sub(" ", text).strip()
    text = re.sub(r"(?<![@+\w])(\d{1,2}:\d\d(?:[-–—]\d{1,2}:\d\d)?/km)\b", r"@\1", text, flags=re.IGNORECASE)
    parts = text.split(None, 1)
    if len(parts) == 2:
        head = _resolved_head(parts[0])
        if head in RACE_KINDS:
            tail = parts[1]
            if "@" in tail:
                before_at, at_tail = tail.split("@", 1)
                text = f"{parts[0]} {collapse_spaced_units(before_at)} @{at_tail}"
            else:
                m = re.match(r"^(\d+(?:\.\d+)?\s+[A-Za-z]+)(.*)$", tail)
                text = f"{parts[0]} {collapse_spaced_units(m[1])}{m[2]}" if m else text
        elif head in RUN_KINDS or head == "B":
            text = f"{parts[0]} {_normalize_tail_recoveries(collapse_spaced_units(parts[1]), head)}"
        else:
            text = collapse_spaced_units(text)
    else:
        text = collapse_spaced_units(text)
    text = re.sub(r"\+\s+", "+", text)
    text = re.sub(r"(?<!\S)(\+\d\S*)\s+@", r"\1@", text)
    text = re.sub(r"\s+@", " @", text)
    return " ".join(text.split())


def code_sport(code: Any) -> Optional[str]:
    """Inferred TrainingPeaks sport for a session code ('Run', 'Bike', 'Strength', 'Swim', 'Walk',
    'Crosstrain'), or None for empty / REST / unknown codes."""
    tokens = normalize(code).split()
    if not tokens:
        return None
    raw_head = tokens[0].upper()
    if raw_head in _CROSS_HEAD_ALIASES:
        return CROSS_SPORTS[_CROSS_HEAD_ALIASES[raw_head]]
    head = _KIND_ALIASES.get(raw_head, raw_head)
    if head in RUN_KINDS or head in RACE_KINDS:
        return "Run"
    if head == "B":
        return "Bike"
    if head == "S":
        return "Strength"
    if head == "X":
        words = [t.lower() for t in tokens[1:] if not re.match(r"^\d", t) and t.lower() not in TIMES_OF_DAY]
        return CROSS_SPORTS.get(" ".join(words)) or "Crosstrain"
    return None


def parse_length(token: str) -> tuple[str, float]:
    """('s', seconds) or ('m', metres) of a length token: 50', 1h30, 90", 2'30", 1:30, 10, 1k, 10mi, 400m, 200."""
    parsed = parse_length_spec(token, bare_km_below=BARE_KM_BELOW, allow_bare=True)
    if parsed is not None:
        return parsed
    hint = "; for strides use '+strides' (e.g. 'E 7 +strides')" if token.lower().startswith("st") else ""
    raise CodeError(
        f"unreadable length '{token}' (use km like 10 / 1k / 10mi / 400m, or time like 50' / 90\" / 1h30{hint})"
    )


def _parse_recovery_chain(token: str) -> Optional[list[tuple[str, tuple[str, float]]]]:
    if "@" in token:
        return None
    parts = token.split("+")
    chain: list[tuple[str, tuple[str, float]]] = []
    for part in parts:
        m = _REC_TOKEN_RE.match(part)
        if not m:
            return None
        kind = _PREFIX_TO_KIND[m.group("p").lower()]
        raw_len = m.group("len")
        if _BARE_RE.match(raw_len) and kind in ("walk", "stand") and float(raw_len) < _BARE_REC_SEC_BELOW:
            rec_len = ("s", float(raw_len))
        else:
            rec_len = parse_length(raw_len)
        chain.append((kind, rec_len))
    return chain if chain else None


def length_text(length: tuple[str, float]) -> str:
    unit, value = length
    if unit == "m":
        if value >= 1000:
            km = round(value / 1000, 1) if value % 10 else value / 1000
            return f"{km:g} km"
        return f"{value:g} m"
    if value < 60:
        return f'{value:g}"'
    minutes, seconds = divmod(int(value), 60)
    if seconds:
        return f"{minutes}'{seconds:02d}\""
    if minutes < 90:
        return f"{minutes}'"
    hours, rest = divmod(minutes, 60)
    return f"{hours}h{rest:02d}'" if rest else f"{hours}h"


def _step(name: str, cls: str, length: tuple[str, float], band: list[int]) -> dict:
    step: dict[str, Any] = {"name": name, "intensityClass": cls, "intensity_min": band[0], "intensity_max": band[1]}
    step["distance_m" if length[0] == "m" else "duration_seconds"] = round(length[1], 1)
    return step


def _positive(length: tuple[str, float], what: str) -> tuple[str, float]:
    if length[1] <= 0:
        raise CodeError(f"{what} must be > 0")
    return length


def _length_in_unit(length: tuple[str, float], band: list[int], unit: str, thr: dict) -> float:
    if length[0] == unit:
        return length[1]
    speed = (
        thr["threshold_speed"] * band[0] / 100.0
        if thr.get("threshold_speed") and band[0]
        else NOMINAL_SPEED_MPS
    )
    return float(round(length[1] * speed)) if unit == "m" else round(length[1] / speed, 1)


def _split_clause_tokens(clause: str) -> list[str]:
    out: list[str] = []
    for token in clause.split():
        if "@" in token and not token.startswith("@"):
            head, tail = token.split("@", 1)
            out += [head, "@" + tail]
        else:
            out.append(token)
    return out


def _split_plus_clauses(tail: str) -> list[str]:
    """Splits a run tail on `+` while keeping compound recovery chains (`w75s+r15s`) and `(...)` intact."""
    clauses: list[str] = []
    buf: list[str] = []
    depth = 0
    n = len(tail)
    for idx, ch in enumerate(tail):
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")" and depth > 0:
            depth -= 1
            buf.append(ch)
        elif ch == "+" and depth == 0:
            left = "".join(buf).rstrip()
            left_tok = left.rsplit(None, 1)[-1] if left else ""
            right = tail[idx + 1 :].lstrip()
            right_tok = re.split(r"[\s+)]", right, maxsplit=1)[0] if right else ""
            if left_tok and right_tok and _REC_TOKEN_RE.match(left_tok) and _REC_TOKEN_RE.match(right_tok):
                buf.append(ch)
            else:
                if left:
                    clauses.append(left)
                buf = []
        else:
            buf.append(ch)
    last = "".join(buf).strip()
    if last:
        clauses.append(last)
    return clauses


def _parse_stride_addon(tokens: list[str], full_code: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Parses a `+` strides clause (`strides`, `6 strides`, `6x20s strides`, `6x100m strides r60"`)."""
    reps = 4
    length: tuple[str, float] = ("s", 20.0)
    recoveries: list[tuple[str, tuple[str, float]]] = []
    saw_len = False
    for token in tokens:
        low = token.lower()
        if low in _STRIDE_WORDS or low in _RUN_ECHO_WORDS:
            continue
        if token.startswith("@") and _CLOCK_RE.match(token[1:]) and not saw_len:
            meta["head_clock_pace"] = low[1:].removesuffix("/km")
        elif _CLOCK_RANGE_RE.match(token) and not saw_len:
            meta["head_clock_pace"] = low.removesuffix("/km")
        elif (
            not saw_len
            and token.startswith("@")
            and (
                PACE_ALIASES.get(token[1:].upper()) in ("E", "R", "L")
                or _is_easy_pace_tag(token[1:].upper().replace("–", "-"))
            )
        ):
            meta["head_pace"] = token[1:].upper().replace("–", "-")
        elif saw_len and token.startswith("@") and (
            token[1:].upper() in ("R", "RP", "I", "5K") or _CLOCK_RE.match(token[1:])
        ):
            # build_strides() fixes stride intensity at 105-115%; don't reject explicit `@R` after `6x20"`.
            continue
        elif (rec_chain := _parse_recovery_chain(token)) is not None:
            recoveries = rec_chain
        elif not saw_len and (m := _REPS_RE.match(low)):
            reps = int(m[1])
            if reps < 1:
                raise CodeError("reps must be at least 1")
            length = _positive(parse_length(m[2]), "stride length")
            saw_len = True
        elif not saw_len and _BARE_RE.match(low):
            val = int(float(low))
            if val < 1:
                raise CodeError("reps must be at least 1")
            if val <= 20:
                reps = val
            else:
                length = ("m", float(val))
            saw_len = True
        elif not saw_len and re.match(r"^\d", token):
            length = _positive(parse_length(token), "stride length")
            saw_len = True
        elif _EXPLICIT_TIME_UNIT_RE.match(low) and not recoveries:
            recoveries = [("jog", parse_length(token))]
        else:
            raise CodeError(f"unrecognized token '{token}' in '{full_code}' (use '+strides', e.g. 'E 7 +strides')")
    return {"type": "strides", "reps": reps, "length": length, "recoveries": recoveries}


def _extract_session_meta(tokens: list[str], meta: dict[str, Any]) -> list[str]:
    rem: list[str] = []
    for tok in tokens:
        low = tok.lower()
        if low in TIMES_OF_DAY:
            meta["time"] = TIMES_OF_DAY[low]
        elif low.startswith("wu="):
            meta["wu"] = _positive(parse_length(tok[3:]), "warm-up")
        elif low.startswith("cd="):
            meta["cd"] = _positive(parse_length(tok[3:]), "cool-down")
        else:
            rem.append(tok)
    return rem


def _parse_work_clause(clause: str, is_addon: bool, full_code: str, meta: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Parses one run clause (`10`, `3x2k @T r2'`, `6x400 4:10-4:15 90"`, `2x(4x400 @4:10 w60") r3'`, `strides`)."""
    nested_m = _NESTED_RE.match(clause.strip())
    if nested_m:
        sets = int(nested_m.group("sets"))
        if sets < 1:
            raise CodeError("reps must be at least 1")
        inner_raw = nested_m.group("inner").strip()
        tail_tokens = _extract_session_meta(_split_clause_tokens(nested_m.group("tail").strip()), meta)
        set_recoveries: list[tuple[str, tuple[str, float]]] = []
        for tok in tail_tokens:
            low = tok.lower()
            if low in _RUN_ECHO_WORDS:
                continue
            if (rec_chain := _parse_recovery_chain(tok)) is not None:
                set_recoveries = rec_chain
            elif _EXPLICIT_TIME_UNIT_RE.match(low) and not set_recoveries:
                set_recoveries = [("jog", parse_length(tok))]
            else:
                raise CodeError(f"unrecognized token '{tok}' after nested set in '{full_code}'")
        inner_clauses = [
            c for c in (_parse_work_clause(sub, False, full_code, meta) for sub in _split_plus_clauses(inner_raw)) if c
        ]
        if not inner_clauses or any(c.get("type") != "work" for c in inner_clauses):
            raise CodeError(f"nested set in '{full_code}' needs work steps (e.g. 'I 2x(4x400 @4:10 w60\") r3\\'')")
        return {"type": "nested", "sets": sets, "inner": inner_clauses, "recoveries": set_recoveries}

    tokens = _extract_session_meta(_split_clause_tokens(clause), meta)
    if not tokens:
        return None
    has_stride_word = any(t.lower() in _STRIDE_WORDS for t in tokens)
    if is_addon and has_stride_word:
        return _parse_stride_addon(tokens, full_code, meta)

    out: dict[str, Any] = {
        "type": "work",
        "reps": 1,
        "main": None,
        "raw_main": None,
        "pace": None,
        "clock_pace": None,
        "recoveries": [],
    }
    if has_stride_word:
        meta["strides_specs"].append({"reps": 4, "length": ("s", 20.0), "recoveries": []})

    for token in tokens:
        low = token.lower()
        if low in _STRIDE_WORDS or low in _RUN_ECHO_WORDS:
            continue
        if token.startswith("@") and _CLOCK_RE.match(token[1:]):
            out["clock_pace"] = low[1:].removesuffix("/km")
        elif _CLOCK_RANGE_RE.match(token):
            out["clock_pace"] = low.removesuffix("/km")
        elif token.startswith("@"):
            out["pace"] = token[1:].upper()
        elif (rec_chain := _parse_recovery_chain(token)) is not None:
            out["recoveries"] = rec_chain
        elif out["main"] is None and (m := _REPS_RE.match(low)):
            reps = int(m[1])
            if reps < 1:
                raise CodeError("reps must be at least 1")
            out["reps"], out["main"], out["raw_main"] = reps, parse_length(m[2]), m[2]
        elif out["main"] is None and re.match(r"^\d", token):
            out["main"], out["raw_main"] = parse_length(token), token
        elif out["main"] is not None and has_stride_word and (m := _REPS_RE.match(low)):
            s_reps = int(m[1])
            if s_reps < 1:
                raise CodeError("reps must be at least 1")
            meta["strides_specs"][-1] = {
                "reps": s_reps,
                "length": _positive(parse_length(m[2]), "stride length"),
                "recoveries": [],
            }
        elif out["main"] is not None and _AMBIGUOUS_CLOCK_RE.match(low):
            raise CodeError(
                f"ambiguous '{token}' in '{full_code}': prefix pace with '@' (@{token}) or rest with 'r' (r{token})"
            )
        elif out["main"] is not None and out["reps"] > 1 and not out["recoveries"] and _EXPLICIT_TIME_UNIT_RE.match(low):
            out["recoveries"] = [("jog", parse_length(token))]
        else:
            hint = " — for strides write '+strides' (e.g. 'E 7 +strides')" if "st" in low else ""
            raise CodeError(
                f"unrecognized token '{token}' in '{full_code}' (keep codes simple, e.g. 'E 8', 'T 3x2k r2\\''{hint})"
            )
    if out["main"] is None:
        if has_stride_word:
            return None
        if is_addon:
            raise CodeError(f"addon '+{clause}' in '{full_code}' needs a length or '+strides' (e.g. +6@M or +strides)")
        return None
    return out


def _parse_run(code: str, kind: str) -> dict[str, Any]:
    parts = code.split(None, 1)
    tail = parts[1] if len(parts) == 2 else ""
    meta: dict[str, Any] = {"time": None, "wu": None, "cd": None, "strides_specs": []}
    work_clauses: list[dict[str, Any]] = []
    for idx, raw_clause in enumerate(_split_plus_clauses(tail)):
        parsed_clause = _parse_work_clause(raw_clause, idx > 0, code, meta)
        if parsed_clause is None:
            continue
        if parsed_clause["type"] == "strides":
            meta["strides_specs"].append(parsed_clause)
        else:
            work_clauses.append(parsed_clause)
    if work_clauses and work_clauses[0].get("type") == "work":
        if not work_clauses[0]["clock_pace"] and meta.get("head_clock_pace"):
            work_clauses[0]["clock_pace"] = meta["head_clock_pace"]
        if not work_clauses[0]["pace"] and meta.get("head_pace"):
            work_clauses[0]["pace"] = meta["head_pace"]
    return {"kind": kind, "clauses": work_clauses, **meta}


def _parse_non_run(code: str, kind: str, cross_seed: Optional[str]) -> dict[str, Any]:
    """Parser for `RACE`, `EVENT`, `B` (bike), `S` (strength), and `X` (cross-training)."""
    parsed: dict[str, Any] = {
        "kind": kind, "words": [cross_seed] if cross_seed else [], "raw_words": [],
        "strides": False, "time": None, "pace": None, "clock_pace": None, "recovery": None,
        "recoveries": [], "segments": [], "main": None, "raw_main": None, "reps": 1,
    }
    parts = code.split(None, 1)
    tail = parts[1] if len(parts) == 2 else ""
    if kind in RACE_KINDS and "+" in tail:
        raise CodeError("RACE/EVENT is a single effort without reps, recovery, +segments, or +strides")
    for token in _split_clause_tokens(tail):
        low = token.lower()
        if low in ("+strides", "+st") or (kind in RACE_KINDS and low in ("strides", "stride")):
            parsed["strides"] = True
        elif low in TIMES_OF_DAY:
            parsed["time"] = TIMES_OF_DAY[low]
        elif token.startswith("@") and _CLOCK_RE.match(token[1:]):
            parsed["clock_pace"] = low[1:].removesuffix("/km")
        elif _CLOCK_RANGE_RE.match(token) and kind not in ("S", "X"):
            parsed["clock_pace"] = low.removesuffix("/km")
        elif token.startswith("@"):
            parsed["pace"] = token[1:].upper()
        elif (rec_chain := _parse_recovery_chain(token)) is not None and kind not in ("S", "X"):
            parsed["recovery"] = rec_chain[0][1]
            parsed["recoveries"] = rec_chain
        elif re.match(r"^z[1-3]$", low) and kind not in RACE_KINDS:
            parsed["zone"] = low.upper()
        elif parsed["main"] is None and (m := _REPS_RE.match(low)):
            reps = int(m[1])
            if reps < 1:
                raise CodeError("reps must be at least 1")
            parsed["reps"], parsed["main"], parsed["raw_main"] = reps, parse_length(m[2]), m[2]
        elif parsed["main"] is None and re.match(r"^\d", token):
            parsed["main"], parsed["raw_main"] = parse_length(token), token
        else:
            if kind == "B" and low not in _BIKE_ECHO_WORDS:
                raise CodeError(f"unrecognized token '{token}' in '{code}' (use e.g. 'B 60\\' Z2' or 'B 4x8\\' @SS r4\\'')")
            if not (cross_seed and low == cross_seed and parsed["words"] == [cross_seed]):
                parsed["words"].append(low)
            parsed["raw_words"].append(token)
    if kind in ("B", "S", "X") and parsed["raw_main"] and _BARE_RE.match(parsed["raw_main"]):
        parsed["main"] = ("s", float(parsed["raw_main"]) * 60.0)
    return parsed


def _pace_key(raw_pace: Optional[str], kind: str) -> str:
    raw = raw_pace or DEFAULT_PACE.get(kind)
    if raw is None:
        raise CodeError("a race-pace session needs its pace: @5K, @10K, @HM or @M")
    key = PACE_ALIASES.get(raw.upper())
    if key is None:
        raise CodeError(f"unknown pace '@{raw}' (use @T, @I, @Rp, @H, @E, @5K, @10K, @HM or @M)")
    return key


def _build_rest_steps(
    recoveries: list[tuple[str, tuple[str, float]]],
    default_rec: tuple[str, float],
    zones: dict,
) -> list[tuple[dict, tuple[str, float], list[int]]]:
    items = recoveries or [("jog", default_rec)]
    out: list[tuple[dict, tuple[str, float], list[int]]] = []
    for rec_kind, raw_len in items:
        rec = _positive(raw_len, "recovery")
        step_name, zone_key = _REC_META.get(rec_kind, _REC_META["jog"])
        band = run_band(zones, zone_key)
        out.append((_step(step_name, "rest", rec, band), rec, band))
    return out


def _clock_band_str(clock_pace: Optional[str], zones: dict) -> Optional[list[int]]:
    if not clock_pace:
        return None
    speed = zones["thr"]["run"].get("threshold_speed")
    if not speed:
        raise CodeError("a clock pace (@4:10) needs the runner's threshold pace in TrainingPeaks; use a zone code")
    try:
        return pace_band(clock_pace, speed)
    except ValueError as exc:
        raise CodeError(str(exc)) from exc


def _build_strides_from_specs(specs: list[dict], zones: dict) -> list[dict]:
    blocks: list[dict] = []
    for spec in specs:
        rest_steps = (
            [s for s, _, _ in _build_rest_steps(spec["recoveries"], ("s", 60.0), zones)]
            if spec.get("recoveries")
            else None
        )
        blocks.append(build_strides(reps=spec.get("reps", 4), length=spec.get("length", ("s", 20.0)), rest_steps=rest_steps))
    return blocks


def _steady_run(parsed: dict, kind: str, zones: dict, allow_strides: bool = True) -> tuple[dict, str, Optional[str]]:
    clauses = parsed["clauses"]
    if not clauses or clauses[0].get("type") != "work" or clauses[0].get("main") is None:
        raise CodeError("the run needs a length")
    head = clauses[0]
    addons = clauses[1:]
    main = _positive(head["main"], "the run")
    pace_tag = head["pace"].upper().replace("–", "-") if head["pace"] else ""
    if pace_tag and PACE_ALIASES.get(pace_tag) != kind and not _is_easy_pace_tag(pace_tag):
        raise CodeError(
            "easy, recovery and long runs take no @zone (use a clock pace like L 16 @5:31-5:52; "
            "a long-run segment is +8@M or +4x4k@HM)"
        )
    zone = {"E": "E", "R": "R", "L": "L"}[kind]
    main_band = _clock_band_str(head["clock_pace"], zones) or run_band(zones, zone)
    name = {"E": "Easy", "R": "Recovery", "L": "Long run"}[kind]
    base_title = {"E": "Easy Run", "R": "Recovery Run", "L": "Long Run"}[kind]
    reps = head["reps"]
    if reps > 1:
        rest_built = _build_rest_steps(head["recoveries"], DEFAULT_RECOVERY[kind], zones)
        steps: list[dict] = [{"type": "repetition", "reps": reps, "steps": [_step(name, "active", main, main_band), *(s for s, _, _ in rest_built)]}]
        title = f"{base_title} {reps}x{length_text(main).replace(' ', '')}"
    else:
        steps = [_step(name, "active", main, main_band)]
        title = f"{base_title} {length_text(main)}"

    extra_cue = None
    if addons:
        if kind != "L":
            raise CodeError("easy and recovery runs only take +strides (use L, T, M or P for @pace segments)")
        if reps > 1:
            raise CodeError("a long run with +segments starts from a single total distance or time (e.g. L 24 +6@M)")
        thr = zones["thr"]["run"]
        seg_blocks: list[dict] = []
        seg_labels: list[str] = []
        used = 0.0
        single_finish = len(addons) == 1 and addons[0].get("type") == "work" and addons[0]["reps"] == 1
        for seg in addons:
            if seg.get("type") != "work" or seg.get("main") is None:
                raise CodeError("long-run segments need a length and @pace (e.g. +8@M or +4x4k@HM)")
            if seg["clock_pace"]:
                band = _clock_band_str(seg["clock_pace"], zones)
                pace_label = seg["clock_pace"]
            elif seg["pace"]:
                pace = PACE_ALIASES.get(seg["pace"].upper())
                if pace is None or (single_finish and pace in ("E", "L", "R")):
                    raise CodeError(
                        f"unknown long-run segment pace '@{seg['pace']}' (use @M, @HM, @10K, @T or @M:SS)"
                    )
                band = run_band(zones, pace)
                pace_label = pace
            else:
                raise CodeError("a long-run +segment needs a @pace (e.g. +8@M or +4x4k@HM)")
            seg_reps, seg_len = seg["reps"], _positive(seg["length"] if "length" in seg else seg["main"], "segment length")
            work = _step(f"@{pace_label}", "active", seg_len, band)
            if seg_reps > 1:
                rec_chain = seg["recoveries"] or head["recoveries"] or []
                rest_built = _build_rest_steps(rec_chain, DEFAULT_RECOVERY["P"], zones)
                seg_blocks.append({"type": "repetition", "reps": seg_reps, "steps": [work, *(s for s, _, _ in rest_built)]})
                used += seg_reps * (
                    _length_in_unit(seg_len, band, main[0], thr)
                    + sum(
                        0.0 if (rb == [0, 0] and main[0] == "m") else _length_in_unit(rl, rb, main[0], thr)
                        for _, rl, rb in rest_built
                    )
                )
                seg_labels.append(f"{seg_reps}x{length_text(seg_len).replace(' ', '')} @{pace_label}")
            else:
                seg_blocks.append(work)
                used += _length_in_unit(seg_len, band, main[0], thr)
                seg_labels.append(f"{length_text(seg_len).replace(' ', '')} @{pace_label}")
        if used >= main[1]:
            raise CodeError("long-run segments must be shorter than the total run")
        steps = [_step(name, "active", (main[0], main[1] - used), main_band), *seg_blocks]
        if single_finish:
            seg_len = addons[0]["main"]
            p0_label = addons[0]["clock_pace"] or PACE_ALIASES[addons[0]["pace"].upper()]
            title += f" (last {length_text(seg_len)} @{p0_label})"
            extra_cue = f"Finish the last {length_text(seg_len)} at @{p0_label}."
        else:
            title += f" ({' + '.join(seg_labels)})"
            extra_cue = f"Build into {' then '.join(seg_labels)}."

    if parsed["strides_specs"] and allow_strides:
        steps.extend(_build_strides_from_specs(parsed["strides_specs"], zones))
        title += " + strides"
    return {"steps": steps}, title, extra_cue


def _compile_work_clause(
    clause: dict,
    kind: str,
    zones: dict,
    *,
    fallback_pace: Optional[str] = None,
    fallback_clock: Optional[str] = None,
) -> tuple[dict, Optional[str], str, list[tuple[str, tuple[str, float]]]]:
    """Returns `(coach_block, resolved_pace_key, compact_label, recoveries_used)` for one work/nested clause."""
    if clause["type"] == "nested":
        sets = clause["sets"]
        inner_blocks: list[dict] = []
        inner_labels: list[str] = []
        all_recs: list[tuple[str, tuple[str, float]]] = []
        for idx, sub in enumerate(clause["inner"]):
            blk, _, lbl, recs = _compile_work_clause(
                sub, kind, zones, fallback_pace=fallback_pace, fallback_clock=fallback_clock
            )
            inner_blocks.append(blk)
            inner_labels.append(lbl)
            all_recs.extend(recs)
            if idx < len(clause["inner"]) - 1 and sub["reps"] == 1:
                between = _build_rest_steps(sub["recoveries"], DEFAULT_RECOVERY[kind], zones)
                inner_blocks.extend(s for s, _, _ in between)
        set_rest = _build_rest_steps(clause["recoveries"], DEFAULT_RECOVERY[kind], zones)
        all_recs.extend(clause["recoveries"])
        nested_block = {"type": "repetition", "reps": sets, "steps": [*inner_blocks, *(s for s, _, _ in set_rest)]}
        return nested_block, None, f"{sets}x({'+'.join(inner_labels)})", all_recs

    clock_str = clause["clock_pace"] or fallback_clock
    raw_pace = clause["pace"] or (None if clock_str else fallback_pace)
    clock = _clock_band_str(clock_str, zones)
    pace = None if (clock and kind == "P" and not raw_pace) else _pace_key(raw_pace, kind)
    reps = clause["reps"]
    main = _positive(clause["main"], "the main set")
    step_kind = (PACE_ALIASES.get((raw_pace or "").upper()) or "").upper() if raw_pace else None
    name = _STEP_NAMES.get(step_kind or kind) or (f"@{pace}" if pace else "Race pace")
    work = _step(name, "active", main, clock or run_band(zones, pace))
    len_compact = length_text(main).replace(" ", "")
    label = f"{f'{reps}x' if reps > 1 else ''}{len_compact}"
    if raw_pace and pace != DEFAULT_PACE.get(kind):
        label_suffix = f" @{pace}"
    else:
        label_suffix = ""
    if reps > 1:
        rest_built = _build_rest_steps(clause["recoveries"], DEFAULT_RECOVERY[step_kind if step_kind in DEFAULT_RECOVERY else kind], zones)
        return (
            {"type": "repetition", "reps": reps, "steps": [work, *(s for s, _, _ in rest_built)]},
            pace,
            f"{label}{label_suffix}",
            clause["recoveries"],
        )
    return work, pace, f"{label}{label_suffix}", clause["recoveries"]


def _quality_run(parsed: dict, kind: str, zones: dict) -> tuple[dict, str, list[str]]:
    clauses = parsed["clauses"]
    if not clauses:
        raise CodeError("the main set needs a length")

    is_ladder = len(clauses) > 1 and all(c["type"] == "work" and c["reps"] == 1 for c in clauses)
    explicit_paces = [c["pace"] for c in clauses if c.get("type") == "work" and c.get("pace")]
    explicit_clocks = [c["clock_pace"] for c in clauses if c.get("type") == "work" and c.get("clock_pace")]
    shared_pace = explicit_paces[0] if (is_ladder or kind == "P") and len(set(explicit_paces)) == 1 else None
    shared_clock = explicit_clocks[0] if (is_ladder or kind == "P") and not shared_pace and len(set(explicit_clocks)) == 1 else None
    ladder_recs = next((c["recoveries"] for c in reversed(clauses) if c.get("recoveries")), []) if is_ladder else []

    work_blocks: list[dict] = []
    labels: list[str] = []
    first_pace: Optional[str] = None
    rec_kinds: list[str] = []

    for idx, clause in enumerate(clauses):
        blk, pace, lbl, recs = _compile_work_clause(
            clause, kind, zones, fallback_pace=shared_pace, fallback_clock=shared_clock
        )
        if idx == 0:
            first_pace = pace
        work_blocks.append(blk)
        labels.append(lbl)
        rec_kinds.extend(rk for rk, _ in recs)
        if idx < len(clauses) - 1 and clause.get("type") == "work" and clause["reps"] == 1:
            between_chain = clause["recoveries"] or ladder_recs
            rec_kinds.extend(rk for rk, _ in between_chain)
            between = _build_rest_steps(between_chain, DEFAULT_RECOVERY[kind], zones)
            work_blocks.extend(s for s, _, _ in between)

    wu_len = parsed["wu"] or ("s", WARMUP_S)
    cd_len = parsed["cd"] or ("s", COOLDOWN_S)
    steps = [
        _step("Warm up", "warmUp", wu_len, run_band(zones, "WU")),
        *work_blocks,
        _step("Cool down", "coolDown", cd_len, run_band(zones, "WU")),
    ]

    first = clauses[0]
    if kind == "P":
        base = _GOAL_TITLES[first_pace] if first_pace else "Race Pace"
    else:
        base = "Tempo" if kind == "T" and first.get("type") == "work" and first["reps"] == 1 else _TITLES[kind]

    if len(clauses) == 1 and first["type"] == "work":
        reps_prefix = f"{first['reps']}x" if first["reps"] > 1 else ""
        main_txt = f"{reps_prefix}{length_text(first['main']).replace(' ', '')}"
        title = f"{base} {main_txt}"
        if first["pace"] and kind != "P" and first_pace != DEFAULT_PACE.get(kind):
            title += f" @{first_pace}"
    elif is_ladder:
        lens = [length_text(c["main"]).replace(" ", "") for c in clauses]
        title = f"{base} {'-'.join(lens)}"
    else:
        title = f"{base} {' + '.join(labels)}"
    return {"steps": steps}, title, rec_kinds


def _default_race_pace(km: float) -> str:
    if km <= 7.5:
        return "5K"
    if km <= 14.0:
        return "10K"
    if km <= 30.0:
        return "HM"
    return "M"


def _race(parsed: dict, zones: dict, day: Optional[date]) -> tuple[dict, str, str]:
    if parsed["reps"] > 1 or parsed["segments"] or parsed["strides"] or parsed["recovery"]:
        raise CodeError("RACE/EVENT is a single effort without reps, recovery, +segments, or +strides")
    kind = parsed["kind"]
    clock = _clock_band_str(parsed.get("clock_pace"), zones)
    races = zones.get("races") or []
    exact_goal = next((r for r in races if day and r["date"] == day.isoformat()), None)
    label = " ".join(w.strip("\"'") for w in parsed["raw_words"] if w.strip("\"'")).strip()

    if parsed["main"] is not None:
        main = _positive(parsed["main"], "event distance")
        if main[0] != "m":
            raise CodeError("RACE/EVENT needs a distance (e.g. RACE 16k @HM or EVENT 10mi @M)")
        km = main[1] / 1000.0
        if clock:
            band = clock
            controlled = kind == "EVENT"
            pace_tag = parsed["clock_pace"]
        else:
            if parsed["pace"]:
                pace = PACE_ALIASES.get(parsed["pace"].upper())
                if pace is None:
                    raise CodeError(f"unknown pace '@{parsed['pace']}' (use @5K, @10K, @HM, @M, @T, @E, or @M:SS)")
            elif kind == "EVENT":
                raise CodeError("EVENT needs a target pace (e.g. EVENT 16k @M, EVENT 15k @4:35, or EVENT 10k @E)")
            elif exact_goal:
                pace = exact_goal["pace"]
            else:
                pace = _default_race_pace(km)
            band = run_band(zones, pace)
            controlled = kind == "EVENT" or pace in ("E", "L", "R") or (pace == "M" and km < 38.0)
            pace_tag = pace

        step = _step("Event" if controlled else "Race", "active", main, band)
        if controlled:
            title = f"Event: {label} (@{pace_tag})" if label else f"Event {length_text(main)} (@{pace_tag})"
            return {"steps": [step]}, title, _CUES["EVENT"]
        title = f"Race: {label}" if label else f"Race {length_text(main)}"
        return {"steps": [step]}, title, _CUES["RACE"]

    if kind == "EVENT":
        raise CodeError("EVENT needs a distance and @pace (e.g. EVENT 16k @M Riverfront 10mi)")
    race = exact_goal or (races[-1] if races else None)
    km = (race or {}).get("km")
    if not race or not km:
        raise CodeError("RACE needs a goal race with a distance in the runner's profile, or an explicit distance (e.g. RACE 16k @HM)")
    if clock:
        band = clock
    else:
        pace = PACE_ALIASES.get(parsed["pace"].upper()) if parsed["pace"] else race["pace"]
        if pace is None:
            raise CodeError(f"unknown pace '@{parsed['pace']}' (use @5K, @10K, @HM, @M, @T, @E, or @M:SS)")
        band = run_band(zones, pace)
    step = _step("Race", "active", ("m", km * 1000), band)
    return {"steps": [step]}, f"Race: {label or race['title']}", _CUES["RACE"]


def _run_session(
    parsed: dict,
    code: str,
    zones: dict,
    day: Optional[date],
    *,
    current_builder: Optional[dict] = None,
    allow_strides: bool = True,
    include_code_footer: bool = True,
) -> dict:
    kind = parsed["kind"]
    extra_cue = None
    strides_status = None
    race_cue: Optional[str] = None
    rec_kinds: list[str] = []
    if kind in RACE_KINDS:
        structure, title, race_cue = _race(parsed, zones, day)
    elif kind in QUALITY_KINDS:
        structure, title, rec_kinds = _quality_run(parsed, kind, zones)
        if allow_strides and parsed.get("strides_specs"):
            for blk in reversed(_build_strides_from_specs(parsed["strides_specs"], zones)):
                structure["steps"].insert(1, blk)
            strides_status = ADDED
    else:
        structure, title, extra_cue = _steady_run(parsed, kind, zones, allow_strides=allow_strides)
        if parsed.get("strides_specs") and allow_strides:
            strides_status = ADDED
    thr = zones["thr"]["run"]
    native, error = parse_coach_structure(structure, "Run", thr)
    if error:
        raise CodeError(error)
    if allow_strides and kind in QUALITY_KINDS and strides_status is None:
        native, status = ensure_strides({"sport": "Run", "title": title}, native, current_builder, thr)
        strides_status = status
        if status is None and kind in STRIDE_KINDS:
            structure["steps"].insert(1, default_strides())
            native, error = parse_coach_structure(structure, "Run", thr)
            if error:
                raise CodeError(error)
            strides_status = ADDED
    base_cue = _CUES[kind]
    if rec_kinds and rec_kinds != ["jog"]:
        rec_phrase = " + ".join(dict.fromkeys(rec_kinds))
        base_cue = base_cue.replace("jog the recoveries", f"{rec_phrase} the recoveries")
    cue = race_cue or " ".join(c for c in (base_cue, extra_cue) if c)
    out = _with_totals({"sport": "Run", "kind": kind, "title": title}, native, thr, cue, code, include_code_footer)
    if strides_status:
        out["strides_added"] = strides_status
    return out


# ------------------------------------------------------------------------------
# Bike, strength, cross-training
# ------------------------------------------------------------------------------

def _need_main(parsed: dict, what: str) -> tuple[str, float]:
    if parsed["main"] is None:
        raise CodeError(f"{what} needs a length")
    return _positive(parsed["main"], what)


def _bike_session(parsed: dict, code: str, zones: dict, *, include_code_footer: bool = True) -> dict:
    main = _need_main(parsed, "the ride")
    if parsed["clock_pace"]:
        raise CodeError("rides take an intensity (Z1-Z3, @SS, @T, @VO2), not a clock pace")
    if main[0] != "s":
        raise CodeError("rides are planned in time (e.g. B 60' Z2)")
    reps = parsed["reps"]
    intensity = parsed["pace"] or (None if reps == 1 else parsed.get("zone") or "SS")
    if intensity and intensity not in BIKE_INTENSITY and intensity not in ("Z1", "Z2"):
        raise CodeError(f"unknown ride intensity '@{intensity}' (use Z1, Z2, Z3, @SS, @T or @VO2)")
    if reps > 1 and intensity not in BIKE_INTENSITY:
        raise CodeError("ride reps need an intensity: @SS, @T, @VO2 or @Z3 (a steady ride is one block, e.g. B 60' Z2)")
    bike = zones["bike"]
    if intensity in BIKE_INTENSITY and (reps > 1 or intensity != "Z3"):
        work = _step(BIKE_INTENSITY[intensity], "active", main, bike[intensity])
        if reps > 1:
            rec = _positive(parsed["recovery"] or DEFAULT_RECOVERY["B"], "recovery")
            if rec[0] != "s":
                raise CodeError("ride recoveries are in time (e.g. r4')")
            work = {"type": "repetition", "reps": reps, "steps": [work, _step("Easy", "rest", rec, bike["REC"])]}
        steps = [_step("Warm up", "warmUp", ("s", BIKE_WARMUP_S), bike["WU"]), work,
                 _step("Cool down", "coolDown", ("s", BIKE_COOLDOWN_S), bike["WU"])]
        title = f"{BIKE_INTENSITY[intensity]} {f'{reps}x' if reps > 1 else ''}{length_text(main)}"
    else:
        zone = parsed.get("zone") or intensity or "Z2"
        steps = [_step(BIKE_STEADY[zone], "active", main, bike[zone])]
        title = f"{BIKE_STEADY[zone]} {length_text(main)}"
    thr = zones["thr"]["bike"]
    native, error = parse_coach_structure({"steps": steps}, "Bike", thr)
    if error:
        raise CodeError(error)
    return _with_totals({"sport": "Bike", "kind": "B", "title": title}, native, thr,
                        "Smooth, steady cadence; this is low-impact aerobic load.", code, include_code_footer)


def _minutes(parsed: dict, what: str) -> int:
    main = _need_main(parsed, what)
    if main[0] != "s":
        raise CodeError(f"{what} is planned in time (e.g. 40')")
    minutes = round(main[1] / 60)
    if minutes < 1:
        raise CodeError(f"{what} must be at least 1 minute")
    return minutes


def _strength(parsed: dict, code: str, phase: Optional[str], *, include_code_footer: bool = True) -> dict:
    minutes = _minutes(parsed, "a strength session")
    if parsed["words"]:
        focus, effective_phase = focus_and_phase(" ".join(parsed["words"]), phase)
    else:
        focus, effective_phase = "full", phase
    if not focus:
        raise CodeError(f"strength needs a focus: {', '.join(FOCI)}")
    s = strength_session(focus, minutes, effective_phase)
    desc = f"{s['description']}\nPlan code: {code}" if include_code_footer else s["description"]
    return {"sport": "Strength", "kind": "S", "title": s["title"], "description": desc,
            "summary": s["summary"][:SUMMARY_CHARS], "exercises": s["exercises"], "load": s["load"],
            "structured_workout": None, "distance_km": None, "duration_minutes": minutes,
            "tss_planned": s["tss_planned"]}


def _cross(parsed: dict, code: str, *, include_code_footer: bool = True) -> dict:
    minutes = _minutes(parsed, "cross-training")
    sport = CROSS_SPORTS.get(" ".join(parsed["words"]))
    if not sport:
        raise CodeError("cross-training needs a sport: swim, walk or crosstrain")
    desc = f"Easy {sport.lower()}.\nPlan code: {code}" if include_code_footer else f"Easy {sport.lower()}."
    return {"sport": sport, "kind": "X", "title": f"{sport} {minutes}'", "description": desc,
            "summary": f"{minutes}' easy", "structured_workout": None, "distance_km": None,
            "duration_minutes": minutes, "tss_planned": round(minutes * CROSS_TSS_PER_MIN[sport])}


def _with_totals(
    base: dict, native: dict, thr: dict, cue: str, code: str, include_code_footer: bool = True
) -> dict:
    summary = builder_summary(native, thr)
    desc = f"{summary}\n{cue}\nPlan code: {code}" if include_code_footer else f"{summary}\n{cue}"
    return {**base, "description": desc, "summary": summary[:SUMMARY_CHARS],
            "structured_workout": native, **builder_totals(native, thr)}


def build_session(
    code: Any,
    zones: dict,
    phase: Optional[str] = None,
    day: Optional[date] = None,
    *,
    current_builder: Optional[dict] = None,
    allow_strides: bool = True,
    forced_strides: Optional[int | bool] = None,
    include_code_footer: bool = True,
) -> dict:
    """The session of one code: sport, kind, code, title, description, summary, structured_workout (runs and
    rides), distance_km / duration_minutes / tss_planned and time (from 'am' / 'mid' / 'pm', else None).

    Raises CodeError (why the code cannot be built). REST is not a session (plan_expand handles it).
    """
    text = normalize(code)
    tokens = text.split()
    if not tokens:
        raise CodeError("empty session code")
    raw_head = tokens[0].upper()
    cross_seed = _CROSS_HEAD_ALIASES.get(raw_head)
    kind = "X" if cross_seed else _KIND_ALIASES.get(raw_head, raw_head)
    if kind in RUN_KINDS or kind == "B":
        paren_m = _NON_REP_PAREN_RE.search(text)
        if paren_m:
            raise CodeError(
                f"parenthetical '{paren_m.group(0)}' contains paces or segments; "
                "use '+seg@pace' (e.g. 'L 21 +5@4:35-4:38 +10@4:26-4:28') or a JSON `structure` object"
            )
    if kind in RUN_KINDS:
        parsed = _parse_run(text, kind)
        if forced_strides and allow_strides and not parsed["strides_specs"]:
            reps = int(forced_strides) if isinstance(forced_strides, int) and not isinstance(forced_strides, bool) else 4
            parsed["strides_specs"].append({"reps": max(reps, 1), "length": ("s", 20.0), "recoveries": []})
        session = _run_session(
            parsed,
            text,
            zones,
            day,
            current_builder=current_builder,
            allow_strides=allow_strides,
            include_code_footer=include_code_footer,
        )
    elif kind in RACE_KINDS:
        parsed = _parse_non_run(text, kind, None)
        session = _run_session(
            parsed,
            text,
            zones,
            day,
            current_builder=current_builder,
            allow_strides=allow_strides,
            include_code_footer=include_code_footer,
        )
    elif kind == "B":
        parsed = _parse_non_run(text, kind, None)
        session = _bike_session(parsed, text, zones, include_code_footer=include_code_footer)
    elif kind == "S":
        parsed = _parse_non_run(text, kind, None)
        session = _strength(parsed, text, phase, include_code_footer=include_code_footer)
    elif kind == "X":
        parsed = _parse_non_run(text, kind, cross_seed)
        session = _cross(parsed, text, include_code_footer=include_code_footer)
    else:
        raise CodeError(f"unknown session type '{tokens[0]}' (E R L T I Rp M P H F RACE EVENT B S X or REST)")
    return {**session, "code": text, "time": parsed["time"]}
