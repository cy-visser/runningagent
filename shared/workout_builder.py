"""TrainingPeaks workout builder: coach structure -> native builder, totals and summary.

The coach always writes the builder with exact numbers (rep count, rep length, recovery, targets);
nothing here scales or invents steps. Lengths are written exactly as given. Run pace targets are
converted to % of threshold pace (one decimal), the unit TrainingPeaks stores. Totals follow the
TrainingPeaks builder convention: a timed step is converted to metres at the slow end of its range
(minValue % x threshold speed), rounded per step, and block begin/end are cumulative lengths.
"""

import copy
import json
from typing import Any, Optional

from .athlete_settings import sport_family
from .sports import BIKE_SPORTS, RUN_SPORTS
from .units import as_float, fmt_clock, parse_length_spec

PACE, HR, FTP = "percentOfThresholdPace", "percentOfThresholdHr", "percentOfFtp"
METRICS = (PACE, HR, FTP)
INTENSITY_CLASSES = ("warmUp", "active", "rest", "coolDown", "other")
MAX_REPS = 100
MAX_DISTANCE_M = 100_000
MAX_DURATION_S = 86_400
# Chart geometry only, for steps no threshold pace can convert (~6:00/km).
NOMINAL_SPEED_MPS = 2.78

TIME_UNITS = {"second": 1.0, "minute": 60.0, "hour": 3600.0}
DIST_UNITS = {"meter": 1.0, "kilometer": 1000.0, "mile": 1609.344}
_DEFAULT_NAMES = {"warmUp": "Warm up", "active": "Active", "rest": "Recovery", "coolDown": "Cool down",
                  "other": "Other"}
_STEP_ZONE_BANDS: dict[str, tuple[int, int]] = {
    "R": (68, 75), "E": (75, 82), "L": (75, 83), "WU": (72, 80),
    "JOG": (65, 75), "WALK": (40, 55), "FLOAT": (78, 86), "STAND": (0, 0),
    "T": (97, 101), "I": (106, 111), "RP": (112, 120), "H": (100, 110),
}


def _rest_kind_from_name(name: Any) -> str:
    low = str(name or "").strip().lower()
    if "walk" in low:
        return "walk"
    if "float" in low:
        return "float"
    if "stand" in low or "passive" in low:
        return "stand"
    return "rec"


def needs_builder(sport: Optional[str]) -> bool:
    """Run and bike workouts always carry a TrainingPeaks builder."""
    s = (sport or "Run").strip().lower()
    return s in RUN_SPORTS or s in BIKE_SPORTS


def _exact(value: float) -> float | int:
    """Whole numbers as int (as TrainingPeaks stores them), otherwise one decimal."""
    return int(value) if float(value).is_integer() else round(value, 1)


# ------------------------------------------------------------------------------
# Pace <-> % of threshold pace
# ------------------------------------------------------------------------------

def _pace_seconds(text: str) -> Optional[float]:
    """'4:30' (min:sec per km) -> 270.0; None when not a pace."""
    parts = text.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        minutes, seconds = int(parts[0]), float(parts[1])
    except ValueError:
        return None
    total = minutes * 60 + seconds
    return total if 0 <= seconds < 60 and 90 <= total <= 1200 else None


def _clean_pace_text(pace: Any) -> str:
    text = str(pace).strip().lstrip("@").lower()
    for unit in ("min/km", "/km", "per km", "p/km"):
        text = text.replace(unit, "")
    return text.replace("–", "-").replace("—", "-").replace(" ", "")


def pace_to_percent(pace: str, threshold_speed: float) -> tuple[int, int]:
    """'4:25-4:35' or '4:30' -> (min %, max %) of threshold pace, whole %; the faster pace is the higher %.

    Raises ValueError on an unreadable pace.
    """
    text = _clean_pace_text(pace)
    bounds = [_pace_seconds(p) for p in text.split("-")]
    if not 1 <= len(bounds) <= 2 or any(b is None for b in bounds):
        raise ValueError(f"unreadable pace '{pace}' (use 'm:ss' or 'm:ss-m:ss' per km)")
    threshold_pace = 1000.0 / threshold_speed
    pcts = sorted(round(threshold_pace / b * 100.0) for b in bounds)
    return pcts[0], pcts[-1]


def pace_band(pace: str, threshold_speed: float, half_width_pct: float = 1.0) -> list[int]:
    """[min %, max %] of threshold pace for a clock pace: a range ('5:31-5:52') as given (nearest whole %),
    a single pace ('4:10') centred on itself +- `half_width_pct` (the width of a goal-pace band).

    Raises ValueError on an unreadable pace.
    """
    text = _clean_pace_text(pace)
    if "-" in text:
        return list(pace_to_percent(text, threshold_speed))
    seconds = _pace_seconds(text)
    if seconds is None:
        raise ValueError(f"unreadable pace '{pace}' (use 'm:ss' or 'm:ss-m:ss' per km)")
    pct = 1000.0 / threshold_speed / seconds * 100.0
    return [round(pct - half_width_pct), round(pct + half_width_pct)]


def _percent_to_pace(pct: float, threshold_speed: float) -> float:
    return 1000.0 / (threshold_speed * pct / 100.0)


# ------------------------------------------------------------------------------
# Coach structure -> native TrainingPeaks builder
# ------------------------------------------------------------------------------

def _resolve_step_length(raw: dict) -> tuple[Any, Any]:
    dist_m = raw.get("distance_m")
    if dist_m not in (None, "") and as_float(dist_m) is None:
        parsed_d = parse_length_spec(dist_m, allow_bare=False)
        if parsed_d and parsed_d[0] == "m":
            dist_m = parsed_d[1]
    if dist_m in (None, "") and raw.get("distance_km") not in (None, ""):
        km = as_float(raw.get("distance_km"))
        dist_m = km * 1000.0 if km is not None else raw.get("distance_km")
    if dist_m in (None, "") and raw.get("distance") not in (None, ""):
        parsed_dist = parse_length_spec(raw.get("distance"), allow_bare=False)
        if parsed_dist and parsed_dist[0] == "m":
            dist_m = parsed_dist[1]
        elif as_float(raw.get("distance")) is not None:
            dist_m = as_float(raw.get("distance"))

    dur_s = raw.get("duration_seconds")
    if dur_s not in (None, "") and as_float(dur_s) is None:
        parsed_t = parse_length_spec(dur_s, allow_bare=False)
        if parsed_t and parsed_t[0] == "s":
            dur_s = parsed_t[1]
    if dur_s in (None, "") and raw.get("duration_minutes") not in (None, ""):
        mins = as_float(raw.get("duration_minutes"))
        dur_s = mins * 60.0 if mins is not None else raw.get("duration_minutes")
    if dur_s in (None, "") and raw.get("duration") not in (None, ""):
        parsed_dur = parse_length_spec(raw.get("duration"), allow_bare=False)
        if parsed_dur and parsed_dur[0] == "s":
            dur_s = parsed_dur[1]
        elif as_float(raw.get("duration")) is not None:
            dur_s = as_float(raw.get("duration"))

    if dist_m in (None, "") and dur_s in (None, "") and isinstance(raw.get("length"), dict):
        unit = str(raw["length"].get("unit") or "").strip().lower().rstrip("s")
        val = as_float(raw["length"].get("value"))
        if val is not None:
            if unit in DIST_UNITS:
                dist_m = val * DIST_UNITS[unit]
            elif unit in TIME_UNITS:
                dur_s = val * TIME_UNITS[unit]
    return dist_m, dur_s


def _wire_step(raw: Any, metric: str, thr: dict, where: str) -> tuple[Optional[dict], Optional[str]]:
    if not isinstance(raw, dict):
        return None, f"{where} must be an object"
    cls = str(raw.get("intensityClass") or "active").strip()
    if cls not in INTENSITY_CLASSES:
        return None, f"{where}: intensityClass must be one of {', '.join(INTENSITY_CLASSES)}"

    dist_m_raw, dur_s_raw = _resolve_step_length(raw)
    has_distance = dist_m_raw not in (None, "")
    has_duration = dur_s_raw not in (None, "")
    if has_distance == has_duration:
        return None, f"{where}: give exactly one of distance_m or duration_seconds"
    value = as_float(dist_m_raw if has_distance else dur_s_raw)
    limit = MAX_DISTANCE_M if has_distance else MAX_DURATION_S
    if value is None or not 0 < value <= limit:
        return None, f"{where}: {'distance_m' if has_distance else 'duration_seconds'} must be > 0 and <= {limit}"
    length = {"value": _exact(value), "unit": "meter" if has_distance else "second"}

    lo, hi = as_float(raw.get("intensity_min")), as_float(raw.get("intensity_max"))
    if (lo is None or hi is None) and isinstance(raw.get("targets"), list) and raw["targets"]:
        first_target = raw["targets"][0]
        if isinstance(first_target, dict):
            lo, hi = as_float(first_target.get("minValue")), as_float(first_target.get("maxValue"))
    rest_kind = _rest_kind_from_name(raw.get("name")) if cls == "rest" else "rec"
    run_rest_band = {"walk": (40, 55), "float": (78, 86), "stand": (0, 0)}.get(rest_kind, (65, 75))
    default_bands = (
        {"warmUp": (50, 65), "coolDown": (50, 65), "rest": (45, 55)}
        if metric == FTP
        else {"warmUp": (72, 80), "coolDown": (72, 80), "rest": run_rest_band}
    )
    if lo is not None and hi is not None:
        pass  # exact stored % values win over a pace hint
    elif raw.get("pace") not in (None, ""):
        if metric != PACE:
            return None, f"{where}: pace targets need primaryIntensityMetric {PACE}; use intensity_min/intensity_max"
        zone_band = _STEP_ZONE_BANDS.get(str(raw["pace"]).strip().lstrip("@").upper())
        if zone_band is not None:
            lo, hi = zone_band
        else:
            if not thr.get("threshold_speed"):
                return None, (f"{where}: the runner's threshold pace is not available in TrainingPeaks to convert "
                              "the pace; use intensity_min/intensity_max (% of threshold pace)")
            try:
                lo, hi = pace_band(str(raw["pace"]), thr["threshold_speed"])
            except ValueError as e:
                return None, f"{where}: {e}"
    elif cls in default_bands:
        lo, hi = default_bands[cls]
    else:
        return None, f"{where}: needs a target: pace or intensity_min + intensity_max"
    if lo > hi:
        lo, hi = hi, lo  # a reversed range (some TrainingPeaks templates store 50/40) is still that range
    if not (0 <= lo <= 300 and 0 <= hi <= 300):
        return None, f"{where}: intensity_min/intensity_max must be within 0-300"

    targets: list[dict] = [{"minValue": round(lo), "maxValue": round(hi)}]  # whole % (no 88.9 %)
    targets += [t for t in (raw.get("extra_targets") or []) if isinstance(t, dict)]
    name = str(raw.get("name") or _DEFAULT_NAMES[cls]).strip()[:100] or _DEFAULT_NAMES[cls]
    return {
        "type": "step",
        "name": name,
        "length": length,
        "targets": targets,
        "intensityClass": cls,
        "openDuration": bool(raw.get("open_duration")),
    }, None


def _flat_steps(steps: list) -> list[dict]:
    out: list[dict] = []
    for item in steps:
        if isinstance(item, dict) and item.get("type") == "repetition":
            out += _flat_steps(item.get("steps") or [])
        elif isinstance(item, dict):
            out.append(item)
    return out


def _uses_pace_only(steps: list) -> bool:
    """True when some step targets a pace and no step gives explicit % values (pace targets are % threshold pace)."""
    flat = _flat_steps(steps)
    has_pace = any(s.get("pace") not in (None, "") for s in flat)
    has_pct = any(
        s.get("intensity_min") not in (None, "")
        or s.get("intensity_max") not in (None, "")
        or bool(s.get("targets"))
        for s in flat
    )
    return has_pace and not has_pct


def _expand_blocks(items: list, metric: str, thr: dict, prefix: str = "steps") -> tuple[Optional[list[dict]], Optional[str]]:
    blocks: list[dict] = []
    for i, item in enumerate(items, start=1):
        where = f"{prefix}[{i}]"
        if isinstance(item, dict) and item.get("type") == "repetition":
            reps = as_float(item.get("reps"))
            if reps is None or not reps.is_integer() or not 1 <= reps <= MAX_REPS:
                return None, f"{where}: reps must be a whole number from 1 to {MAX_REPS}"
            inner = item.get("steps")
            if not isinstance(inner, list) or not inner:
                return None, f"{where}: a repetition needs a non-empty `steps` list"
            if any(isinstance(s, dict) and s.get("type") == "repetition" for s in inner):
                sub_blocks, err = _expand_blocks(inner, metric, thr, f"{where}.steps")
                if err or sub_blocks is None:
                    return None, err
                if len(sub_blocks) * int(reps) > MAX_REPS * 4:
                    return None, f"{where}: unrolled nested repetitions exceed {MAX_REPS * 4} blocks"
                for _ in range(int(reps)):
                    blocks.extend(copy.deepcopy(sub_blocks))
            else:
                wire = []
                for j, s in enumerate(inner, start=1):
                    step, err = _wire_step(s, metric, thr, f"{where}.steps[{j}]")
                    if err:
                        return None, err
                    wire.append(step)
                blocks.append({"type": "repetition", "length": {"value": int(reps), "unit": "repetition"}, "steps": wire})
        else:
            step, err = _wire_step(item, metric, thr, where)
            if err:
                return None, err
            blocks.append({"type": "step", "length": {"value": 1, "unit": "repetition"}, "steps": [step]})
    return blocks, None


def parse_coach_structure(raw: Any, sport: Optional[str], thr: dict) -> tuple[Optional[dict], Optional[str]]:
    """Coach `structure` -> (native builder with exact lengths and targets plus geometry, None) or (None, error)."""
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except ValueError:
            return None, "structure is not valid JSON"
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list) or not data["steps"]:
        return None, "structure needs a non-empty `steps` list"
    is_bike = sport_family(sport) == "bike"
    metric = data.get("primaryIntensityMetric") or (FTP if is_bike else PACE)
    if not is_bike and metric != PACE and _uses_pace_only(data["steps"]):
        metric = PACE  # run pace targets are always % threshold pace; never bounce the call back for the metric
    if metric not in METRICS:
        return None, f"primaryIntensityMetric must be one of {', '.join(METRICS)}"
    if is_bike and metric == PACE:
        return None, f"bike builders use {FTP} or {HR}"

    blocks, err = _expand_blocks(data["steps"], metric, thr)
    if err or blocks is None:
        return None, err

    native = {
        "structure": blocks,
        "primaryLengthMetric": "duration" if is_bike else "distance",
        "primaryIntensityMetric": metric,
        "primaryIntensityTargetOrRange": "range",
    }
    return with_geometry(native, thr), None


# ------------------------------------------------------------------------------
# Lengths, geometry and totals
# ------------------------------------------------------------------------------

def block_reps(block: dict) -> int:
    length = block.get("length") or {}
    if length.get("unit") != "repetition":
        return 1
    return max(int(as_float(length.get("value")) or 1), 1)


def block_steps(block: dict) -> list[dict]:
    return [s for s in (block.get("steps") or []) if isinstance(s, dict)]


def step_target(step: dict) -> tuple[Optional[float], Optional[float]]:
    """(low, high) of the first target; a reversed stored range (e.g. 50/40) is read in order."""
    targets = step.get("targets") or [{}]
    first = targets[0] if isinstance(targets[0], dict) else {}
    lo, hi = as_float(first.get("minValue")), as_float(first.get("maxValue"))
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    return lo, hi


def step_length(step: dict) -> tuple[Optional[float], Optional[float]]:
    """(seconds, metres) of a native step as written (only one is set; None, None when unreadable)."""
    length = step.get("length") or {}
    unit, value = str(length.get("unit") or "").lower(), as_float(length.get("value"))
    if value is None:
        return None, None
    if unit in TIME_UNITS:
        return value * TIME_UNITS[unit], None
    if unit in DIST_UNITS:
        return None, value * DIST_UNITS[unit]
    return None, None


def step_lengths(step: dict, metric: Optional[str], thr: dict) -> tuple[Optional[float], Optional[float]]:
    """(seconds, metres) of one native step, converted like the TrainingPeaks builder: at the slow end of
    the range (minValue % x threshold speed), metres rounded per step. None when it cannot be converted."""
    length = step.get("length") or {}
    unit = str(length.get("unit") or "").lower()
    value = as_float(length.get("value"))
    if value is None:
        return None, None
    lo, hi = step_target(step)
    speed = thr["threshold_speed"] * lo / 100.0 if metric == PACE and thr.get("threshold_speed") and lo else None
    if unit in TIME_UNITS:
        seconds = value * TIME_UNITS[unit]
        if metric == PACE and lo == 0 and hi == 0:
            return seconds, 0.0
        return seconds, (round(seconds * speed) if speed else None)
    if unit in DIST_UNITS:
        metres = value * DIST_UNITS[unit]
        return (metres / speed if speed else None), metres
    return None, None


def _geometry_length(step: dict, metric: Optional[str], thr: dict, by_distance: bool) -> float:
    seconds, metres = step_lengths(step, metric, thr)
    if by_distance:
        return metres if metres is not None else (seconds or 0.0) * NOMINAL_SPEED_MPS
    return seconds if seconds is not None else (metres or 0.0) / NOMINAL_SPEED_MPS


def with_geometry(native: dict, thr: dict) -> dict:
    """Fills block begin/end (cumulative metres for 'distance', seconds for 'duration'), the chart polyline
    (x = fraction of the total length, y = maxValue / highest maxValue, as TrainingPeaks draws it) and the
    keys the MCP requires."""
    metric = native.get("primaryIntensityMetric")
    native.setdefault("primaryLengthMetric", "distance")
    native.setdefault("primaryIntensityTargetOrRange", "range")
    by_distance = native["primaryLengthMetric"] == "distance"
    if by_distance:
        native.setdefault("visualizationDistanceUnit", "kilometer")

    bars: list[tuple[float, float]] = []  # (length, maxValue) per executed step
    cumulative = 0.0
    for block in native.get("structure") or []:
        lengths = [(_geometry_length(s, metric, thr, by_distance), step_target(s)[1] or 0.0) for s in block_steps(block)]
        block["begin"] = round(cumulative)
        cumulative += sum(length for length, _ in lengths) * block_reps(block)
        block["end"] = round(cumulative)
        bars += lengths * block_reps(block)

    total = sum(length for length, _ in bars)
    peak = max((value for _, value in bars), default=0.0)
    polyline: list[list[float]] = []
    x = 0.0
    for length, value in bars:
        x0, x = x, x + length
        y = round(value / peak, 3) if peak else 0
        x0r, x1r = (round(x0 / total, 3), round(x / total, 3)) if total else (0, 0)
        polyline += [[x0r, 0], [x0r, y], [x1r, y], [x1r, 0]]
    native["polyline"] = polyline
    return native


def compact_builder(native: dict, thr: dict) -> Optional[dict]:
    """The builder without its derived geometry (chart polyline, block begin/end; about a third of its size in
    session state), or None when `restore_geometry(compact, thr)` would not reproduce `native` exactly."""
    compact = {k: v for k, v in native.items() if k != "polyline"}
    compact["structure"] = [{k: v for k, v in b.items() if k not in ("begin", "end")} for b in native.get("structure") or []]
    return compact if restore_geometry(compact, thr) == native else None


def restore_geometry(native: dict, thr: Optional[dict]) -> dict:
    """The full builder TrainingPeaks needs: a compacted one (no polyline) gets its geometry back."""
    return native if "polyline" in native else with_geometry(copy.deepcopy(native), thr or {})


def builder_totals(native: dict, thr: dict) -> dict[str, Optional[float]]:
    """distance_km / duration_minutes / tss_planned from the builder (None where not derivable).

    IF = (sum(t * mid^4) / sum(t))^(1/4) / 100 and TSS = hours * IF^2 * 100, as tp_mcp's compute_if_tss.
    """
    metric = native.get("primaryIntensityMetric")
    seconds_total, metres_total, weighted = 0.0, 0.0, 0.0
    seconds_ok = metres_ok = intensity_ok = True
    for block in native.get("structure") or []:
        reps = block_reps(block)
        for step in block_steps(block):
            seconds, metres = step_lengths(step, metric, thr)
            lo, hi = step_target(step)
            if seconds is None:
                seconds_ok = False
            else:
                seconds_total += seconds * reps
                if lo is None or hi is None:
                    intensity_ok = False
                else:
                    weighted += seconds * reps * ((lo + hi) / 2.0) ** 4
            if metres is None:
                metres_ok = False
            else:
                metres_total += metres * reps
    tss = None
    if seconds_ok and intensity_ok and seconds_total > 0:
        intensity_factor = (weighted / seconds_total) ** 0.25 / 100.0
        tss = round(seconds_total / 3600.0 * intensity_factor ** 2 * 100.0)
    return {
        "distance_km": round(metres_total / 1000.0, 2) if metres_ok and metres_total > 0 else None,
        "duration_minutes": round(seconds_total / 60.0) if seconds_ok and seconds_total > 0 else None,
        "tss_planned": tss,
    }


# ------------------------------------------------------------------------------
# Human-readable summary and the coach view of an existing builder
# ------------------------------------------------------------------------------

def _length_text(step: dict) -> str:
    length = step.get("length") or {}
    unit = str(length.get("unit") or "").lower()
    value = as_float(length.get("value")) or 0.0
    if unit in DIST_UNITS:
        metres = value * DIST_UNITS[unit]
        return f"{metres / 1000:g} km" if metres >= 1000 else f"{metres:g} m"
    seconds = value * TIME_UNITS.get(unit, 1.0)
    if seconds < 60:
        return f'{seconds:g}"'
    return f"{seconds / 60:g}'" if seconds % 60 == 0 else fmt_clock(seconds)


def _target_text(step: dict, metric: Optional[str], thr: dict) -> str:
    lo, hi = step_target(step)
    if lo is None or hi is None:
        return ""
    if metric == PACE and thr.get("threshold_speed") and lo > 0:
        fast, slow = (fmt_clock(_percent_to_pace(p, thr["threshold_speed"])) for p in (hi, lo))
        return f"{fast}/km" if fast == slow else f"{fast}–{slow}/km"
    base, unit = {HR: (thr.get("lthr"), "bpm"), FTP: (thr.get("ftp"), "W")}.get(metric or "", (None, ""))
    if base:
        low, high = round(base * lo / 100.0), round(base * hi / 100.0)
        return f"{low} {unit}" if low == high else f"{low}–{high} {unit}"
    return f"{lo:g}–{hi:g}%"


def main_target_text(native: Optional[dict], thr: dict) -> str:
    """Target of the builder's main work: the active step with the most total time (reps included),
    e.g. '4:08–4:12/km' for 4x1.2k intervals or '5:31–5:52/km' for a long run; '' when unknown."""
    if not isinstance(native, dict):
        return ""
    metric = native.get("primaryIntensityMetric")
    best, best_len = None, 0.0
    for block in native.get("structure") or []:
        reps = block_reps(block)
        for step in block_steps(block):
            if step.get("intensityClass") != "active":
                continue
            total = _geometry_length(step, metric, thr, by_distance=False) * reps
            if total > best_len:
                best, best_len = step, total
    return _target_text(best, metric, thr) if best else ""


def _rest_label_for_step(step: dict, metric: Optional[str]) -> str:
    """Derives the rest summary label from the numeric target band first (100% language-independent across
    localized step `name`s like 'Wandelpauze', 'Marche', 'ウォーク'), falling back to `name` only on custom metrics."""
    lo, hi = step_target(step)
    if metric == PACE and lo is not None and hi is not None:
        if lo == 0 and hi == 0:
            return "stand"
        if hi <= 58:
            return "walk"
        if lo >= 76:
            return "float"
        return "jog"
    return {"walk": "walk", "float": "float", "stand": "stand"}.get(
        _rest_kind_from_name(step.get("name")), "rec"
    )


_REST_DISPLAY_NAMES = {
    "stand": "Standing",
    "walk": "Walk",
    "float": "Float",
    "jog": "Jog",
    "rec": "Recovery",
}


def _detailed_step_text(step: dict, metric: Optional[str], thr: dict) -> str:
    cls = str(step.get("intensityClass") or "active")
    length = _length_text(step)
    target = _target_text(step, metric, thr)
    if cls == "warmUp":
        return f"Warm up (warmUp): {length}" + (f" @ {target}" if target else "")
    if cls == "coolDown":
        return f"Cool down (coolDown): {length}" + (f" @ {target}" if target else "")
    if cls == "rest":
        rest_code = _rest_label_for_step(step, metric)
        rest_name = _REST_DISPLAY_NAMES.get(rest_code, "Recovery")
        if rest_code == "stand":
            return f"{length} {rest_name} (rest, 0 m)"
        return f"{length} {rest_name} (rest)" + (f" @ {target}" if target else "")
    raw_name = str(step.get("name") or "").strip()
    label = raw_name if raw_name and raw_name.lower() not in ("active", "other") else cls.capitalize()
    return f"{length} {label} ({cls})" + (f" @ {target}" if target else "")


def format_builder_steps(native: dict, thr: dict) -> list[str]:
    """Full step-by-step lines with explicit WU/active/rest/CD targets for single-workout inspection."""
    metric = native.get("primaryIntensityMetric")
    lines: list[str] = []
    for block in native.get("structure") or []:
        texts = [_detailed_step_text(s, metric, thr) for s in block_steps(block)]
        if not texts:
            continue
        reps = block_reps(block)
        inner = " / ".join(texts)
        idx = len(lines) + 1
        lines.append(f"{idx}. {reps}× ({inner})" if reps > 1 else f"{idx}. {inner}")
    return lines


def _step_text(step: dict, metric: Optional[str], thr: dict) -> str:
    cls = step.get("intensityClass")
    length = _length_text(step)
    if cls == "warmUp":
        return f"{length} WU"
    if cls == "coolDown":
        return f"{length} CD"
    target = _target_text(step, metric, thr)
    if cls == "rest":
        rest_label = _rest_label_for_step(step, metric)
        return f"{length} {rest_label}" + (f" @ {target}" if target and metric != PACE else "")
    return f"{length} @ {target}" if target else length


def builder_summary(native: dict, thr: dict) -> str:
    """"15' WU · 5× (12' @ 4:25–4:35/km / 2' rec) · 10' CD"."""
    metric = native.get("primaryIntensityMetric")
    parts = []
    for block in native.get("structure") or []:
        texts = [_step_text(s, metric, thr) for s in block_steps(block)]
        if not texts:
            continue
        reps = block_reps(block)
        inner = " / ".join(texts)
        parts.append(f"{reps}× ({inner})" if reps > 1 and len(texts) > 1 else (f"{reps}× {inner}" if reps > 1 else inner))
    return " · ".join(parts)


def _coach_step(step: dict, metric: Optional[str], thr: dict) -> dict:
    length = step.get("length") or {}
    unit = str(length.get("unit") or "").lower()
    value = as_float(length.get("value")) or 0.0
    out: dict[str, Any] = {"name": step.get("name"), "intensityClass": step.get("intensityClass") or "active"}
    if unit in DIST_UNITS:
        out["distance_m"] = _exact(value * DIST_UNITS[unit])
    else:
        out["duration_seconds"] = _exact(value * TIME_UNITS.get(unit, 1.0))
    lo, hi = step_target(step)
    out["intensity_min"], out["intensity_max"] = lo, hi
    if metric == PACE and thr.get("threshold_speed") and lo:
        out["pace"] = _target_text(step, metric, thr).removesuffix("/km")  # read-only hint
    extra = [t for t in (step.get("targets") or [])[1:] if isinstance(t, dict)]
    if extra:
        out["extra_targets"] = extra
    if step.get("openDuration"):
        out["open_duration"] = True
    return out


def coach_structure_from(native: dict, thr: dict) -> dict:
    """An existing TrainingPeaks builder in the coach's format: exact lengths (s / m) and exact stored
    intensity_min/max (plus a read-only `pace` hint), so untouched steps round-trip unchanged."""
    metric = native.get("primaryIntensityMetric")
    steps: list[dict] = []
    for block in native.get("structure") or []:
        inner = [_coach_step(s, metric, thr) for s in block_steps(block)]
        reps = block_reps(block)
        if reps > 1 or len(inner) > 1:
            steps.append({"type": "repetition", "reps": reps, "steps": inner})
        elif inner:
            steps.append(inner[0])
    return {"primaryIntensityMetric": metric, "steps": steps}


def has_builder(native: Any) -> bool:
    return isinstance(native, dict) and bool(native.get("structure"))
