"""Observed steady-lap speed-vs-HR regression and strictly interpolated LT1/LT2 paces."""

from datetime import date, timedelta
from statistics import median
from typing import Optional

from .dates import parse_date
from .goal_projection.predictor import (
    HEAT_CONFOUND_C,
    INTERVAL_EF_MAX_REP_S,
    MIN_WEEK_RUNS_FOR_STEP,
    SPECIFIC_REQ,
    THRESHOLD_MIN_SEG_S,
    WIND_CONFOUND_KMH,
    coalesce_steady_laps,
    effective_window_start,
    extract_interval_reps,
    normalized_laps,
    run_aerobic_ef,
)
from .running_dynamics import MIN_RUN_CADENCE
from .session_codes.pace_zones import RUN_ZONES
from .sports import RUN_SPORTS, is_race_title
from .units import as_float

STEADY_LAP_MIN_S = THRESHOLD_MIN_SEG_S
STEADY_MIN_HR = 0.70
MIN_RUN_SPEED_RATIO = RUN_ZONES["R"][0] / 100.0   # 0.68 of threshold speed; excludes walking splits
MIN_REGRESSION_POINTS = 5
MIN_HR_SPREAD = 0.08
MIN_FIT_R2 = 0.35                                 # statistical goodness-of-fit floor against flat HR noise
LT_FIT_WEEKS = 4


def is_run(record: dict) -> bool:
    return str(record.get("sport") or "").lower() in RUN_SPORTS


def is_hot(record: dict) -> bool:
    feels = as_float((record.get("weather") or {}).get("feels_like_c"))
    return feels is not None and feels > HEAT_CONFOUND_C


def is_windy(record: dict) -> bool:
    wind = as_float((record.get("weather") or {}).get("wind_kmh"))
    return wind is not None and wind >= WIND_CONFOUND_KMH


def is_race_record(record: dict) -> bool:
    return record.get("kind") == "race" or is_race_title(str(record.get("title") or ""))


def is_interval_session(
    raw_laps: list[dict[str, float]], lthr: Optional[float], threshold_speed: Optional[float]
) -> bool:
    """True when a run has >= 2 short fast interval reps (excludes drifted post-VO2 cool-downs)."""
    reps = [
        r for r in extract_interval_reps(raw_laps, SPECIFIC_REQ["5K"], lthr, threshold_speed)
        if r["duration_s"] <= INTERVAL_EF_MAX_REP_S
    ]
    return len(reps) >= 2


def week_aerobic_ef(
    runs: list[dict], lthr: Optional[float], threshold_speed: Optional[float]
) -> tuple[Optional[float], Optional[float], bool, Optional[str]]:
    """Returns `(aerobic_ef, clean_easy_ef, ef_confounded, ef_confound_reason)` for one ISO week."""
    clean_efs: list[float] = []
    all_efs: list[float] = []
    hot_count = windy_count = 0
    for r in runs:
        if is_race_record(r):
            continue
        rec_thr = as_float((r.get("thresholds") or {}).get("threshold_speed")) or threshold_speed
        raw = normalized_laps(r.get("laps"))
        if raw and is_interval_session(raw, lthr, rec_thr):
            continue
        ef = run_aerobic_ef(r)
        if ef is None:
            continue
        all_efs.append(ef)
        hot, windy = is_hot(r), is_windy(r)
        hot_count += hot
        windy_count += windy
        if not hot and not windy:
            clean_efs.append(ef)

    if not all_efs:
        return None, None, False, None

    reasons: list[str] = []
    if clean_efs:
        clean_med = round(float(median(clean_efs)), 3)
        aerobic_med = clean_med
    else:
        clean_med = None
        aerobic_med = round(float(median(all_efs)), 3)
        if windy_count:
            reasons.append("wind ≥ 20 km/h")
        if hot_count:
            reasons.append("feels like > 20 °C")

    if len(runs) < MIN_WEEK_RUNS_FOR_STEP:
        reasons.append("< 2 runs")

    return aerobic_med, clean_med, bool(reasons), (", ".join(reasons) if reasons else None)


def steady_lap_points(
    summaries: list[dict],
    lthr: Optional[float],
    threshold_speed: Optional[float] = None,
) -> list[tuple[float, float, float, Optional[date]]]:
    """`(hr, speed_ms, duration_s, date)` for clean steady running laps (>= 6 min, >= 70% LTHR).

    Excludes non-runs, races, hot (> 20 C feels-like) or windy (>= 20 km/h) runs, interval
    sessions (whose cool-downs drift high), warm-up/cool-down edges, and walking splits
    (cadence < 130 spm when recorded, or speed < 68% of threshold speed). Adjacent steady
    auto-laps are coalesced before applying the 6-minute floor.
    """
    if not lthr or lthr <= 0:
        return []
    pts: list[tuple[float, float, float, Optional[date]]] = []
    for s in summaries:
        if s.get("sport") and not is_run(s):
            continue
        if is_race_record(s):
            continue
        if is_hot(s) or is_windy(s):
            continue
        rec_thr = as_float((s.get("thresholds") or {}).get("threshold_speed")) or threshold_speed
        raw_laps = normalized_laps(s.get("laps"))
        if not raw_laps or is_interval_session(raw_laps, lthr, rec_thr):
            continue
        ed = parse_date(s.get("date"))
        for seg in coalesce_steady_laps(raw_laps):
            if seg["duration_s"] < STEADY_LAP_MIN_S or seg["hr"] < STEADY_MIN_HR * lthr:
                continue
            if seg["cadence"] > 0 and seg["cadence"] < MIN_RUN_CADENCE:
                continue
            if rec_thr and seg["speed_ms"] < MIN_RUN_SPEED_RATIO * rec_thr:
                continue
            pts.append((seg["hr"], seg["speed_ms"], seg["duration_s"], ed))
    return pts


def fit_speed_vs_hr(pts: list[tuple], lthr: float) -> Optional[dict]:
    """Duration-weighted linear fit `speed = my + slope * (hr - mx)`; None when poorly conditioned."""
    if len(pts) < MIN_REGRESSION_POINTS:
        return None
    hrs = [p[0] for p in pts]
    if (max(hrs) - min(hrs)) < MIN_HR_SPREAD * lthr:
        return None
    w_sum = sum(p[2] for p in pts)
    if w_sum <= 0:
        return None
    mx = sum(p[0] * p[2] for p in pts) / w_sum
    my = sum(p[1] * p[2] for p in pts) / w_sum
    sxx = sum(p[2] * (p[0] - mx) ** 2 for p in pts)
    syy = sum(p[2] * (p[1] - my) ** 2 for p in pts)
    sxy = sum(p[2] * (p[0] - mx) * (p[1] - my) for p in pts)
    if sxx <= 0 or syy <= 0 or sxy <= 0:
        return None
    r_squared = (sxy * sxy) / (sxx * syy)
    if r_squared < MIN_FIT_R2:
        return None
    return {
        "mx": mx,
        "my": my,
        "slope": sxy / sxx,
        "hr_min": min(hrs),
        "hr_max": max(hrs),
        "n": len(pts),
        "r_squared": round(r_squared, 3),
    }


def lt_paces(
    records: list[dict],
    week_end: date,
    lthr: Optional[float],
    lt1_hr: Optional[float],
    *,
    threshold_speed: Optional[float] = None,
) -> dict:
    """Strictly interpolated pace (s/km) at LT1 HR and LTHR over clean steady running laps.

    Uses the LT_FIT_WEEKS rolling window ending `week_end`, clipped after any >= 10 run-free-day
    layoff. Returns None when the trailing 7 days have no completed run or when the target HR falls
    outside the observed fitted range `[hr_min, hr_max]` (zero extrapolation).
    """
    out: dict[str, Optional[float]] = {"lt1_pace_s": None, "lt2_pace_s": None}
    if not lthr:
        return out
    runs = [r for r in records if is_run(r) and (d := parse_date(r.get("date"))) and d <= week_end]
    run_dates = [d for r in runs if (d := parse_date(r.get("date"))) is not None]
    recent_cutoff = week_end - timedelta(days=6)
    if not any(d >= recent_cutoff for d in run_dates):
        return out
    eff_start, _ = effective_window_start(run_dates, week_end, LT_FIT_WEEKS * 7)
    start_iso, end_iso = eff_start.isoformat(), week_end.isoformat()
    window = [r for r in runs if r.get("laps") and start_iso <= (r.get("date") or "") <= end_iso]
    fit = fit_speed_vs_hr(steady_lap_points(window, lthr, threshold_speed=threshold_speed), lthr)
    if not fit:
        return out
    for key, hr in (("lt1", lt1_hr), ("lt2", lthr)):
        if not hr or not (fit["hr_min"] <= hr <= fit["hr_max"]):
            continue
        speed = fit["my"] + fit["slope"] * (hr - fit["mx"])
        if speed > 0:
            out[f"{key}_pace_s"] = 1000.0 / speed
    return out
