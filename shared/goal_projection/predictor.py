"""Evidence-gated, effort-based race predictor (zero Riegel cross-distance extrapolation).

Unlocks a finish-time estimate only when all 5 goal-derived Evidence Categories are met inside
the rolling window (6 weeks for 5K/10K, 8 weeks for 10 Mile/Half Marathon/Marathon, clipped after
any >= 10 consecutive run-free days layoff), or immediately on a same-distance race/time trial
(+-5% km). Once unlocked in the current block with no subsequent layoff, planned taper weeks stay
unlocked even as volume tapers down.

Every completed run drives weekly progression via Friel's Efficiency Factor (EF = speed m/min / HR),
matched within aerobic, threshold, and interval (+-50% rep duration) tiers using asymmetric rules:
lower effort (>= 2 runs) improves projected speed (capped at +3%/wk); higher effort holds flat on
partial, windy (>= 20 km/h), warm (> 20 C feels-like), low-readiness, recovery-window, taper, or
single dip weeks, stepping slower only after 2+ consecutive unconfounded build weeks (-3%/wk cap).
"""

from __future__ import annotations

from datetime import date, timedelta
from statistics import median
from typing import Any, Optional

from google.adk.tools import ToolContext

from ..athlete_settings import extract_thresholds
from ..dates import iso_date, monday_of, parse_date
from ..goal_distance import (
    DISTANCE_PROFILES,
    parse_target_time_minutes,
    resolve_goal_distance,
    resolve_target_peak_ctl,
)
from ..goal_plan import current_goal, goal_race_dates, race_day
from ..health_metrics import HEALTH_BASELINE_DAYS
from ..race_equivalents import format_gap, goal_target_s
from ..sports import is_race_title
from ..units import fmt_pace, format_seconds_hms
from .goal_trajectory import resolve_taper_weeks
from .health_flag import HRV_DROP, RHR_RISE, SLEEP_DROP_H, health_readiness, recent_hard_effort
from .projection_evidence import (
    _num,
    classify_run,
    completed_runs,
    load_workout_summaries,
    select_for_analysis,
)

# Rolling window lengths (weeks).
WINDOW_WEEKS_BY_LABEL: dict[str, int] = {
    "5K": 6,
    "10K": 6,
    "10 Mile": 8,
    "Half Marathon": 8,
    "Marathon": 8,
}
CONSISTENCY_REQUIRED_WEEKS: dict[str, int] = {
    "5K": 4,
    "10K": 4,
    "10 Mile": 6,
    "Half Marathon": 6,
    "Marathon": 6,
}

# Coggan CTL = daily avg rTSS; weekly rTSS = 7 * CTL; rTSS/hr = 100 * IF^2.
COGGAN_TYPICAL_IF = 0.83
# Midpoint of RUN_ZONES["E"] (75-82%) / RUN_ZONES["L"] (75-83%) in pace_zones.py.
EASY_LONG_SPEED_FRACTION = 0.79
DANIELS_LONG_RUN_SHARE = 0.30
SHORT_LONG_RUN_DIST_FLOOR = 0.85
MEAN_RUN_DURATION_HOURS = 1.2
CONSISTENCY_KM_SHARE = 0.70
MARATHON_SPECIFIC_LR_SHARE = 0.80
FALLBACK_TRAIN_KPH = 9.5
MAX_HISTORY_LOOKBACK_DAYS = 224  # 24-week marathon block + 8-week rolling window

# Anchor threshold -> race speed ratio for 5K / 10K (also reused in goal-derived volume).
ANCHOR_VLT2_RATIO: dict[str, float] = {
    "5K": 1.05,
    "10K": 1.00,
}

# Structural minimums for Categories 4 (Threshold Blocks) and 5 (Race-Specific Work).
THRESHOLD_HR_BAND = (0.93, 1.02)
THRESHOLD_MIN_SEG_S = 360.0
THRESHOLD_MIN_SEG_KM = 1.5
THRESHOLD_MIN_SPEED_RATIO = 0.85
THRESHOLD_REQ: dict[str, tuple[int, float]] = {
    "5K": (2, 30.0),
    "10K": (2, 45.0),
    "10 Mile": (3, 60.0),
    "Half Marathon": (3, 75.0),
    "Marathon": (3, 105.0),
}

SPECIFIC_REQ: dict[str, dict[str, Any]] = {
    "5K": {
        "mode": "interval",
        "label": "5K work",
        "unit": "sessions",
        "min_sessions": 2,
        "min_session_km": 2.0,
        "min_rep_km": 0.40,
        "min_rep_s": 85.0,
        "min_speed_ratio": 0.95,
        "min_hr_with_speed": 0.88,
        "min_hr_only": 0.91,
    },
    "10K": {
        "mode": "interval",
        "label": "10K work",
        "unit": "sessions",
        "min_sessions": 2,
        "min_session_km": 3.0,
        "min_rep_km": 0.80,
        "min_rep_s": 180.0,
        "min_speed_ratio": 0.95,
        "min_hr_with_speed": 0.88,
        "min_hr_only": 0.91,
    },
    "10 Mile": {
        "mode": "block",
        "label": "10M pace blocks",
        "unit": "sessions",
        "min_sessions": 2,
        "min_session_km": 6.0,
        "min_block_km": 2.0,
        "hr_band": (0.92, 1.00),
        "min_speed_ratio": 0.85,
    },
    "Half Marathon": {
        "mode": "block",
        "label": "HM pace blocks",
        "unit": "sessions",
        "min_sessions": 2,
        "min_session_km": 8.0,
        "min_block_km": 2.0,
        "hr_band": (0.90, 0.98),
        "min_speed_ratio": 0.85,
    },
    "Marathon": {
        "mode": "block",
        "label": "MP long runs",
        "unit": "long runs",
        "min_sessions": 2,
        "min_session_km": 8.0,
        "min_block_km": 3.0,
        "hr_band": (0.85, 0.93),
        "min_speed_ratio": 0.80,
    },
}

CATEGORY_COLORS: dict[str, str] = {
    "volume": "#0ea5e9",
    "consistency": "#8b5cf6",
    "long_run": "#10b981",
    "threshold": "#f97316",
    "specific": "#ec4899",
}

# Gordon et al. (2017) Table 2 / Doherty et al. (2020) Marathon minimum evidence floors & frequency.
_MARATHON_TIERS: tuple[tuple[float, int, int], ...] = (
    (180.0, 32, 6),
    (210.0, 31, 5),
    (240.0, 30, 4),
)
_MARATHON_DEFAULT_TIER = (30, 4)
_MARATHON_NOVICE_TIER = (24, 3)

# Lap parsing, layoff truncation, direct-race match, and asymmetric weekly EF bounds.
RAW_PACE_BELOW_S = 240.0        # bypass short-lap TrainingPeaks NGP spikes
EDGE_TRIM_PACE_RATIO = 1.05     # strip warm-up / drifted cool-down >= 5% slower than neighbor
COALESCE_SPEED_TOL = 0.06       # merge contiguous steady auto-laps within +-6% speed
COALESCE_HR_TOL_BPM = 10.0
LAYOFF_RUN_FREE_DAYS = 10
DIRECT_RACE_TOL = 0.05
INTERVAL_EF_MAX_REP_S = 420.0
INTERVAL_DUR_MATCH_TOL = 0.50
MAX_WEEKLY_EF_STEP = 0.03
MIN_IMPROVE_DELTA = 0.0005
MIN_WEEK_RUNS_FOR_STEP = 2
DECLINE_STREAK_WEEKS = 2
WIND_CONFOUND_KMH = 20.0
HEAT_CONFOUND_C = 20.0


def window_weeks_for(goal_label: Optional[str]) -> int:
    """Rolling evidence window length in weeks (6 for 5K/10K, 8 for 10M-Marathon)."""
    return WINDOW_WEEKS_BY_LABEL.get(goal_label or "", 8)


def required_history_start(profile: dict, today: date) -> date:
    """Earliest calendar date needed to evaluate the active block timeline plus its rolling window."""
    goal = current_goal(profile, today)
    label = resolve_goal_distance(goal.get("training_goal"))
    window_days = window_weeks_for(label) * 7
    block_start = parse_date(goal.get("goal_set_date"))
    anchor = min(today, block_start) if block_start else today
    raw_start = anchor - timedelta(days=window_days)
    earliest = today - timedelta(days=MAX_HISTORY_LOOKBACK_DAYS)
    return max(raw_start, earliest)


def _lt2_speed_ratio(goal_label: str) -> float:
    if goal_label in ANCHOR_VLT2_RATIO:
        return ANCHOR_VLT2_RATIO[goal_label]
    return float(DISTANCE_PROFILES[goal_label]["ratios"]["moderate"])


def resolve_category_targets(
    goal_text: Optional[str],
    goal_label: str,
    median_speed_ms: Optional[float] = None,
) -> dict[str, Any]:
    """Derives the 5 Evidence Category minimum unlock floors strictly from the target goal."""
    goal_km = float(DISTANCE_PROFILES[goal_label]["km"])
    lookup = goal_text or goal_label
    _, (ctl_lo, _) = resolve_target_peak_ctl(lookup)
    hours_per_week = (7.0 * ctl_lo) / (100.0 * (COGGAN_TYPICAL_IF ** 2))
    target_mins = parse_target_time_minutes(goal_text)

    if target_mins and target_mins > 0:
        goal_kph = goal_km / (target_mins / 60.0)
        avg_train_kph = EASY_LONG_SPEED_FRACTION * (goal_kph / _lt2_speed_ratio(goal_label))
    elif median_speed_ms and median_speed_ms > 0:
        avg_train_kph = median_speed_ms * 3.6
    else:
        avg_train_kph = FALLBACK_TRAIN_KPH

    weekly_km = max(1, round(hours_per_week * avg_train_kph))
    display_goal = (goal_text or goal_label).strip()
    if goal_label == "Marathon":
        if target_mins is None:
            long_run_km, runs_per_week = _MARATHON_DEFAULT_TIER
        else:
            long_run_km, runs_per_week = next(
                ((lr, freq) for max_m, lr, freq in _MARATHON_TIERS if target_mins <= max_m),
                _MARATHON_NOVICE_TIER,
            )
        source = (
            f"Targets derived from {display_goal} "
            f"(CTL {round(ctl_lo)}, Coggan rTSS · Gordon 2017 / Doherty 2020 min LR & freq)"
        )
    else:
        long_run_km = round(max(SHORT_LONG_RUN_DIST_FLOOR * goal_km, DANIELS_LONG_RUN_SHARE * weekly_km))
        runs_per_week = max(3, min(6, round(hours_per_week / MEAN_RUN_DURATION_HOURS)))
        source = (
            f"Targets derived from {display_goal} "
            f"(CTL {round(ctl_lo)}, Coggan rTSS · Daniels 30% min LR)"
        )

    thr_sessions, thr_minutes = THRESHOLD_REQ[goal_label]
    spec = dict(SPECIFIC_REQ[goal_label])
    if goal_label == "Marathon":
        spec["min_run_km"] = round(MARATHON_SPECIFIC_LR_SHARE * long_run_km, 1)

    return {
        "goal_label": goal_label,
        "goal_km": goal_km,
        "window_weeks": window_weeks_for(goal_label),
        "ctl_lo": round(ctl_lo),
        "hours_per_week": round(hours_per_week, 1),
        "weekly_km": weekly_km,
        "consistency_weeks": CONSISTENCY_REQUIRED_WEEKS[goal_label],
        "consistency_runs_per_week": runs_per_week,
        "long_run_km": long_run_km,
        "threshold_sessions": thr_sessions,
        "threshold_minutes": thr_minutes,
        "specific": spec,
        "source": source,
    }


def effective_window_start(run_dates: list[date], as_of: date, window_days: int) -> tuple[date, Optional[int]]:
    """Returns `(effective_start, layoff_days)` clipped after the newest >= 10 run-free-day gap."""
    raw_start = as_of - timedelta(days=window_days - 1)
    ordered = sorted({d for d in run_dates if raw_start <= d <= as_of})
    if not ordered:
        return raw_start, None
    trailing_gap = (as_of - ordered[-1]).days
    if trailing_gap >= LAYOFF_RUN_FREE_DAYS:
        return as_of + timedelta(days=1), trailing_gap
    for idx in range(len(ordered) - 1, 0, -1):
        run_free = (ordered[idx] - ordered[idx - 1]).days - 1
        if run_free >= LAYOFF_RUN_FREE_DAYS:
            return max(raw_start, ordered[idx]), run_free
    return raw_start, None


def _seg_speed_ms(seg: dict) -> Optional[float]:
    dur = _num(seg.get("duration_s")) or 0.0
    dist_km = _num(seg.get("distance_km")) or 0.0
    pace_s = _num(seg.get("pace_s"))
    ngp_s = _num(seg.get("ngp_s"))
    speed_ms = _num(seg.get("speed_ms"))
    if dur < RAW_PACE_BELOW_S:
        if pace_s and pace_s > 0:
            return 1000.0 / pace_s
        if dist_km > 0 and dur > 0:
            return dist_km * 1000.0 / dur
        if ngp_s and ngp_s > 0:
            return 1000.0 / ngp_s
        return speed_ms if speed_ms and speed_ms > 0 else None
    ref_pace = ngp_s if (ngp_s and ngp_s > 0) else (pace_s if (pace_s and pace_s > 0) else None)
    if ref_pace:
        return 1000.0 / ref_pace
    if speed_ms and speed_ms > 0:
        return speed_ms
    if dist_km > 0 and dur > 0:
        return dist_km * 1000.0 / dur
    return None


def normalized_laps(laps: Optional[list[dict]]) -> list[dict[str, float]]:
    """Parses raw laps with short-lap raw pace and strips clearly slower warm-up/cool-down edges."""
    parsed: list[dict[str, float]] = []
    for lap in laps or []:
        if not isinstance(lap, dict):
            continue
        dur = _num(lap.get("duration_s")) or 0.0
        if dur <= 0:
            continue
        speed = _seg_speed_ms(lap)
        dist_km = _num(lap.get("distance_km"))
        if (dist_km is None or dist_km <= 0) and speed and speed > 0:
            dist_km = speed * dur / 1000.0
        if not speed or speed <= 0 or not dist_km or dist_km <= 0:
            continue
        hr = _num(lap.get("hr"))
        cad = _num(lap.get("cadence"))
        parsed.append({
            "duration_s": dur,
            "distance_km": dist_km,
            "speed_ms": speed,
            "hr": hr if (hr and hr > 0) else 0.0,
            "cadence": cad if (cad and cad > 0) else 0.0,
        })
    if len(parsed) >= 2:
        first, nxt = parsed[0], parsed[1]
        if (1.0 / first["speed_ms"]) >= EDGE_TRIM_PACE_RATIO * (1.0 / nxt["speed_ms"]):
            parsed = parsed[1:]
    if len(parsed) >= 2:
        prev, last = parsed[-2], parsed[-1]
        if (1.0 / last["speed_ms"]) >= EDGE_TRIM_PACE_RATIO * (1.0 / prev["speed_ms"]):
            parsed = parsed[:-1]
    return parsed


def coalesce_steady_laps(laps: list[dict[str, float]]) -> list[dict[str, float]]:
    """Merges adjacent steady laps (e.g. 1 km auto-laps inside a continuous block)."""
    merged: list[dict[str, float]] = []
    for lap in laps:
        if not merged:
            merged.append(dict(lap))
            continue
        cur = merged[-1]
        same_pace = abs(lap["speed_ms"] / cur["speed_ms"] - 1.0) <= COALESCE_SPEED_TOL
        same_hr = (
            cur["hr"] > 0 and lap["hr"] > 0 and abs(lap["hr"] - cur["hr"]) <= COALESCE_HR_TOL_BPM
        ) or (cur["hr"] == 0 and lap["hr"] == 0)
        if same_pace and same_hr:
            total_dur = cur["duration_s"] + lap["duration_s"]
            total_km = cur["distance_km"] + lap["distance_km"]
            weighted_speed = (cur["speed_ms"] * cur["duration_s"] + lap["speed_ms"] * lap["duration_s"]) / total_dur
            weighted_hr = (cur["hr"] * cur["duration_s"] + lap["hr"] * lap["duration_s"]) / total_dur
            weighted_cad = (
                (cur["cadence"] * cur["duration_s"] + lap["cadence"] * lap["duration_s"]) / total_dur
                if cur["cadence"] > 0 and lap["cadence"] > 0
                else (cur["cadence"] or lap["cadence"])
            )
            cur.update({
                "duration_s": total_dur,
                "distance_km": total_km,
                "speed_ms": weighted_speed,
                "hr": weighted_hr,
                "cadence": weighted_cad,
            })
        else:
            merged.append(dict(lap))
    return merged


def extract_threshold_blocks(
    coalesced: list[dict[str, float]], lthr: Optional[float], threshold_speed: Optional[float]
) -> list[dict[str, float]]:
    if not lthr or lthr <= 0:
        return []
    lo_hr, hi_hr = THRESHOLD_HR_BAND[0] * lthr, THRESHOLD_HR_BAND[1] * lthr
    out = []
    for seg in coalesced:
        if seg["duration_s"] < THRESHOLD_MIN_SEG_S and seg["distance_km"] < THRESHOLD_MIN_SEG_KM:
            continue
        if not (lo_hr <= seg["hr"] <= hi_hr):
            continue
        if threshold_speed and seg["speed_ms"] < THRESHOLD_MIN_SPEED_RATIO * threshold_speed:
            continue
        out.append(seg)
    return out


def extract_interval_reps(
    raw_laps: list[dict[str, float]],
    spec: dict[str, Any],
    lthr: Optional[float],
    threshold_speed: Optional[float],
) -> list[dict[str, float]]:
    out = []
    for seg in raw_laps:
        if seg["distance_km"] < spec["min_rep_km"] and seg["duration_s"] < spec["min_rep_s"]:
            continue
        if threshold_speed and threshold_speed > 0:
            if seg["speed_ms"] < spec["min_speed_ratio"] * threshold_speed:
                continue
            if lthr and lthr > 0 and seg["hr"] > 0 and seg["hr"] < spec["min_hr_with_speed"] * lthr:
                continue
        elif lthr and lthr > 0:
            if seg["hr"] < spec["min_hr_only"] * lthr:
                continue
        else:
            continue
        out.append(seg)
    return out


def _extract_pace_blocks(
    coalesced: list[dict[str, float]],
    run_km: float,
    spec: dict[str, Any],
    lthr: Optional[float],
    threshold_speed: Optional[float],
) -> list[dict[str, float]]:
    if not lthr or lthr <= 0:
        return []
    if run_km < float(spec.get("min_run_km") or 0.0):
        return []
    lo_hr, hi_hr = spec["hr_band"][0] * lthr, spec["hr_band"][1] * lthr
    min_ratio = float(spec["min_speed_ratio"])
    out = []
    for seg in coalesced:
        if seg["distance_km"] < spec["min_block_km"]:
            continue
        if not (lo_hr <= seg["hr"] <= hi_hr):
            continue
        if threshold_speed and seg["speed_ms"] < min_ratio * threshold_speed:
            continue
        out.append(seg)
    return out


def _weighted_ef(segs: list[dict[str, float]]) -> Optional[float]:
    hr_segs = [s for s in segs if s["hr"] > 0 and s["duration_s"] > 0 and s["speed_ms"] > 0]
    total_dur = sum(s["duration_s"] for s in hr_segs)
    if total_dur <= 0:
        return None
    speed = sum(s["speed_ms"] * s["duration_s"] for s in hr_segs) / total_dur
    hr = sum(s["hr"] * s["duration_s"] for s in hr_segs) / total_dur
    return (speed * 60.0) / hr if hr > 0 else None


def run_aerobic_ef(summary: dict) -> Optional[float]:
    recorded = _num(summary.get("ef"))
    if recorded and recorded > 0:
        return recorded
    laps = summary.get("laps") or []
    hr_dur, hr_sum, spd_sum = 0.0, 0.0, 0.0
    for lap in laps:
        dur = _num(lap.get("duration_s")) or 0.0
        hr = _num(lap.get("hr")) or 0.0
        spd = _seg_speed_ms(lap) or 0.0
        if dur > 0 and hr > 0 and spd > 0:
            hr_dur += dur
            hr_sum += hr * dur
            spd_sum += spd * dur
    if hr_dur > 0:
        return ((spd_sum / hr_dur) * 60.0) / (hr_sum / hr_dur)
    avg_hr = _num(summary.get("avg_hr"))
    km = _num(summary.get("distance_km"))
    dur = _num(summary.get("duration_s"))
    if avg_hr and avg_hr > 0 and km and km > 0 and dur and dur > 0:
        return ((km * 1000.0 / dur) * 60.0) / avg_hr
    return None


def _prepare_runs(
    workouts: list[dict],
    summaries: list[dict],
    goal_label: str,
    spec: dict[str, Any],
    lthr: Optional[float],
    threshold_speed: Optional[float],
    race_dates: set[date],
) -> list[dict[str, Any]]:
    """Merges completed workouts with lap summaries and extracts per-run block evidence and EF."""
    by_id = {str(s.get("workout_id") or ""): s for s in summaries if s.get("workout_id")}
    by_date_title = {
        (str(s.get("date") or "")[:10], str(s.get("title") or "").strip().lower()): s
        for s in summaries
        if s.get("date")
    }
    used_summary_ids: set[str] = set()
    rows: list[tuple[Optional[dict], Optional[dict]]] = []

    for w in workouts:
        wid = str(w.get("id") or "")
        d = parse_date(w.get("date") or w.get("start_time"))
        if d is None:
            continue
        title = str(w.get("title") or "")
        s = by_id.get(wid) if wid else None
        if s is None:
            s = by_date_title.get((d.isoformat(), title.strip().lower()))
        if s and s.get("workout_id"):
            used_summary_ids.add(str(s["workout_id"]))
        rows.append((w, s))

    for s in summaries:
        wid = str(s.get("workout_id") or "")
        if wid and wid in used_summary_ids:
            continue
        if parse_date(s.get("date")) is None:
            continue
        rows.append((None, s))

    five_k_spec = SPECIFIC_REQ["5K"]
    prepared: list[dict[str, Any]] = []
    for w, s in rows:
        base = w or s or {}
        d = parse_date(base.get("date") or base.get("start_time") or (s or {}).get("date"))
        if d is None:
            continue
        title = str((w or {}).get("title") or (s or {}).get("title") or "Run")
        dist_km = _num((w or {}).get("distance_actual_km")) or _num((s or {}).get("distance_km")) or 0.0
        dur_h = _num((w or {}).get("duration_actual"))
        dur_s = (dur_h * 3600.0) if (dur_h and dur_h > 0) else (_num((s or {}).get("duration_s")) or 0.0)
        if dist_km <= 0 and dur_s <= 0:
            continue
        wid = str((w or {}).get("id") or (s or {}).get("workout_id") or f"{d.isoformat()}:{title}")
        kind = (s or {}).get("session_kind") or classify_run(
            (w or {}) | {"title": title, "date": d.isoformat(), "distance_actual_km": dist_km},
            goal_label,
            s,
            race_dates=race_dates,
        )
        is_race = kind == "race" or d in race_dates or is_race_title(title)

        raw_laps = normalized_laps((s or {}).get("laps"))
        coalesced = coalesce_steady_laps(raw_laps)
        thr_blocks = extract_threshold_blocks(coalesced, lthr, threshold_speed) if not is_race else []
        if is_race:
            spec_segs: list[dict[str, float]] = []
        elif spec["mode"] == "interval":
            # Prefer unmerged raw laps so equal short reps stay separated; also include merged steady tempos.
            reps = extract_interval_reps(raw_laps, spec, lthr, threshold_speed)
            merged_reps = extract_interval_reps(coalesced, spec, lthr, threshold_speed)
            spec_segs = reps if sum(r["distance_km"] for r in reps) >= sum(r["distance_km"] for r in merged_reps) else merged_reps
        else:
            spec_segs = _extract_pace_blocks(coalesced, dist_km, spec, lthr, threshold_speed)

        interval_ef_reps = [
            r for r in extract_interval_reps(raw_laps, five_k_spec, lthr, threshold_speed)
            if r["duration_s"] <= INTERVAL_EF_MAX_REP_S and r["hr"] > 0
        ] if not is_race else []

        tier: Optional[str] = None
        ef: Optional[float] = None
        rep_dur_s: Optional[float] = None
        if is_race:
            tier = "race"
            ef = run_aerobic_ef(s) if s else None
        elif len(interval_ef_reps) >= 2:
            tier = "interval"
            ef = _weighted_ef(interval_ef_reps)
            rep_dur_s = float(median(r["duration_s"] for r in interval_ef_reps))
        elif thr_blocks:
            tier = "threshold"
            ef = _weighted_ef(thr_blocks)
        elif s:
            ef = run_aerobic_ef(s)
            if ef is not None:
                tier = "aerobic"

        if ef is None and s and not is_race:
            ef = run_aerobic_ef(s)
            if ef is not None:
                tier = "aerobic"

        prepared.append({
            "workout_id": wid,
            "date": d,
            "title": title,
            "kind": "race" if is_race else kind,
            "is_race": is_race,
            "distance_km": dist_km,
            "duration_s": dur_s,
            "weather": (s or {}).get("weather") if isinstance((s or {}).get("weather"), dict) else {},
            "context": (s or {}).get("context") if isinstance((s or {}).get("context"), dict) else {},
            "thr_blocks": thr_blocks,
            "thr_min": sum(b["duration_s"] for b in thr_blocks) / 60.0,
            "spec_segs": spec_segs,
            "spec_km": sum(b["distance_km"] for b in spec_segs),
            "tier": tier,
            "ef": round(ef, 4) if ef is not None else None,
            "rep_dur_s": round(rep_dur_s, 1) if rep_dur_s is not None else None,
        })

    prepared.sort(key=lambda r: (r["date"], r["workout_id"]))
    return prepared


def _same_distance_race(runs: list[dict[str, Any]], goal_km: float) -> Optional[dict[str, Any]]:
    lo_km, hi_km = (1.0 - DIRECT_RACE_TOL) * goal_km, (1.0 + DIRECT_RACE_TOL) * goal_km
    matches = [
        r for r in runs
        if r["is_race"] and lo_km <= r["distance_km"] <= hi_km and r["duration_s"] > 0
    ]
    return matches[-1] if matches else None


def _evaluate_window(
    runs: list[dict[str, Any]],
    as_of: date,
    targets: dict[str, Any],
) -> dict[str, Any]:
    """Evaluates the 5 goal-derived Evidence Categories and direct race shortcut as of `as_of`."""
    window_weeks = int(targets["window_weeks"])
    window_days = window_weeks * 7
    eff_start, layoff_days = effective_window_start([r["date"] for r in runs], as_of, window_days)
    active = [r for r in runs if eff_start <= r["date"] <= as_of]

    total_km = sum(r["distance_km"] for r in active)
    avg_weekly_km = total_km / window_weeks
    target_km = float(targets["weekly_km"])
    vol_pct = min(100, round(avg_weekly_km / target_km * 100)) if target_km > 0 else 100
    vol_met = avg_weekly_km >= target_km

    # Consistency: distinct ISO weeks meeting >= 70% weekly_km AND minimum runs/week.
    by_week: dict[date, list[dict[str, Any]]] = {}
    for r in active:
        by_week.setdefault(monday_of(r["date"]), []).append(r)
    min_week_km = CONSISTENCY_KM_SHARE * target_km
    min_runs_wk = int(targets["consistency_runs_per_week"])
    req_weeks = int(targets["consistency_weeks"])
    consistent_weeks = sum(
        1 for w_runs in by_week.values()
        if len(w_runs) >= min_runs_wk and sum(r["distance_km"] for r in w_runs) >= min_week_km
    )
    cons_pct = min(100, round(consistent_weeks / req_weeks * 100)) if req_weeks > 0 else 100
    cons_met = consistent_weeks >= req_weeks

    # Long run minimum unlock floor (never a training cap).
    longest_km = max((r["distance_km"] for r in active), default=0.0)
    target_lr = float(targets["long_run_km"])
    lr_pct = min(100, round(longest_km / target_lr * 100)) if target_lr > 0 else 100
    lr_met = longest_km >= target_lr

    # Threshold blocks.
    thr_runs = [r for r in active if r["thr_blocks"]]
    thr_sessions = len(thr_runs)
    thr_min = sum(r["thr_min"] for r in thr_runs)
    req_thr_s = int(targets["threshold_sessions"])
    req_thr_m = float(targets["threshold_minutes"])
    thr_pct = min(
        100,
        round(min(thr_sessions / req_thr_s, thr_min / req_thr_m) * 100),
    )
    thr_met = thr_sessions >= req_thr_s and thr_min >= req_thr_m

    # Race-specific work.
    spec = targets["specific"]
    min_spec_km = float(spec["min_session_km"])
    req_spec_s = int(spec["min_sessions"])
    spec_runs = [r for r in active if r["spec_km"] >= min_spec_km]
    spec_sessions = len(spec_runs)
    spec_pct = min(100, round(spec_sessions / req_spec_s * 100))
    spec_met = spec_sessions >= req_spec_s

    categories = [
        {
            "key": "volume",
            "label": "Weekly km",
            "color": CATEGORY_COLORS["volume"],
            "current": round(avg_weekly_km, 1),
            "target": round(target_km, 1),
            "unit": "km/wk",
            "display": f"{avg_weekly_km:.1f} / {int(target_km)} km/wk",
            "detail": f"Rolling {window_weeks}-wk avg",
            "pct": vol_pct,
            "met": vol_met,
        },
        {
            "key": "consistency",
            "label": "Consistency",
            "color": CATEGORY_COLORS["consistency"],
            "current": consistent_weeks,
            "target": req_weeks,
            "unit": "wk",
            "display": f"{consistent_weeks} / {req_weeks} wk",
            "detail": f"≥ {min_runs_wk} runs & ≥ {round(min_week_km)} km/wk",
            "pct": cons_pct,
            "met": cons_met,
        },
        {
            "key": "long_run",
            "label": "Long run",
            "color": CATEGORY_COLORS["long_run"],
            "current": round(longest_km, 1),
            "target": round(target_lr, 1),
            "unit": "km",
            "display": f"{longest_km:.1f} / ≥ {int(target_lr)} km",
            "detail": "Min unlock floor",
            "pct": lr_pct,
            "met": lr_met,
        },
        {
            "key": "threshold",
            "label": "Threshold",
            "color": CATEGORY_COLORS["threshold"],
            "current": thr_sessions,
            "target": req_thr_s,
            "unit": "sessions",
            "display": f"{thr_sessions}/{req_thr_s} · {round(thr_min)}/{int(req_thr_m)} min",
            "detail": "93–102% LTHR blocks",
            "pct": thr_pct,
            "met": thr_met,
        },
        {
            "key": "specific",
            "label": spec["label"],
            "color": CATEGORY_COLORS["specific"],
            "current": spec_sessions,
            "target": req_spec_s,
            "unit": spec["unit"],
            "display": f"{spec_sessions} / {req_spec_s} {spec['unit']}",
            "detail": f"≥ {min_spec_km:g} km/session"
            + (f" on ≥ {spec['min_run_km']:g} km run" if spec.get("min_run_km") else ""),
            "pct": spec_pct,
            "met": spec_met,
        },
    ]

    direct = _same_distance_race(active, float(targets["goal_km"]))
    return {
        "effective_start": eff_start,
        "layoff_days": layoff_days,
        "active_runs": active,
        "thr_runs": thr_runs,
        "spec_runs": spec_runs,
        "direct_race": direct,
        "categories": categories,
        "met_count": sum(1 for c in categories if c["met"]),
    }


def _resolve_anchor(
    goal_label: str,
    window_eval: dict[str, Any],
    week_label: str,
) -> Optional[tuple[float, str, str]]:
    """3-rung starting anchor (no cross-distance Riegel, no blend weights).

    Returns `(speed_ms, unlocked_by, summary_text)` or None.
    """
    direct = window_eval["direct_race"]
    if direct is not None:
        speed = (direct["distance_km"] * 1000.0) / direct["duration_s"]
        return (
            speed,
            "direct_race",
            f"Anchored on {direct['title']} ({direct['date'].strftime('%d %b')}, "
            f"{direct['distance_km']:.2f} km in {format_seconds_hms(direct['duration_s'])})",
        )

    if goal_label in ("10 Mile", "Half Marathon", "Marathon"):
        blocks = [b for r in window_eval["spec_runs"] for b in r["spec_segs"]]
        total_km = sum(b["distance_km"] for b in blocks)
        if total_km <= 0:
            return None
        speed = sum(b["speed_ms"] * b["distance_km"] for b in blocks) / total_km
        n_runs = len(window_eval["spec_runs"])
        return (
            speed,
            "categories",
            f"Anchored {week_label} on {n_runs} qualifying {SPECIFIC_REQ[goal_label]['label']} "
            f"({total_km:.1f} km @ {fmt_pace(1000.0 / speed)})",
        )

    thr_blocks = [b for r in window_eval["thr_runs"] for b in r["thr_blocks"]]
    total_dur = sum(b["duration_s"] for b in thr_blocks)
    if total_dur <= 0:
        return None
    v_lt2 = sum(b["speed_ms"] * b["duration_s"] for b in thr_blocks) / total_dur
    ratio = ANCHOR_VLT2_RATIO[goal_label]
    n_runs = len(window_eval["thr_runs"])
    return (
        v_lt2 * ratio,
        "categories",
        f"Anchored {week_label} on {n_runs} threshold sessions "
        f"(vLT2 {fmt_pace(1000.0 / v_lt2)} × {ratio:.2f})",
    )


def _merge_dated_metrics(
    dated_metrics: Optional[dict[str, list[tuple[date, float]]]],
    runs: list[dict[str, Any]],
) -> dict[str, list[tuple[date, float]]]:
    """Combines TP daily recovery series with per-run `context` snapshots for full-block history."""
    merged: dict[str, dict[date, float]] = {"hrv": {}, "rhr": {}, "sleep": {}}
    for r in runs:
        ctx = r.get("context") or {}
        d = r["date"]
        for dst, src in (("hrv", "hrv"), ("rhr", "rhr"), ("sleep", "sleep_h")):
            val = _num(ctx.get(src))
            if val is not None:
                merged[dst][d] = val
    for key in ("hrv", "rhr", "sleep"):
        for d, val in (dated_metrics or {}).get(key) or []:
            if d is not None and val is not None:
                merged[key][d] = float(val)
    return {k: sorted(v.items()) for k, v in merged.items() if v}


def _week_readiness_flags(
    metrics: dict[str, list[tuple[date, float]]],
    w_mon: date,
    w_end: date,
) -> list[str]:
    if not metrics:
        return []
    base_start = w_mon - timedelta(days=HEALTH_BASELINE_DAYS)

    def avg_range(key: str, start: date, end: date) -> Optional[float]:
        vals = [v for d, v in metrics.get(key) or [] if start <= d <= end]
        return sum(vals) / len(vals) if vals else None

    flags: list[str] = []
    hrv_w, hrv_b = avg_range("hrv", w_mon, w_end), avg_range("hrv", base_start, w_mon - timedelta(days=1))
    if hrv_w is not None and hrv_b and (hrv_w / hrv_b - 1.0) <= -HRV_DROP:
        flags.append(f"HRV {(hrv_w / hrv_b - 1.0) * 100:.0f}%")
    rhr_w, rhr_b = avg_range("rhr", w_mon, w_end), avg_range("rhr", base_start, w_mon - timedelta(days=1))
    if rhr_w is not None and rhr_b is not None and (rhr_w - rhr_b) >= RHR_RISE:
        flags.append(f"RHR {rhr_w - rhr_b:+.0f} bpm")
    sl_w, sl_b = avg_range("sleep", w_mon, w_end), avg_range("sleep", base_start, w_mon - timedelta(days=1))
    if sl_w is not None and sl_b is not None and (sl_b - sl_w) >= SLEEP_DROP_H:
        flags.append(f"sleep {sl_w:.1f}h")
    return flags


def _week_confound_reason(
    week_runs: list[dict[str, Any]],
    w_mon: date,
    w_end: date,
    metrics: dict[str, list[tuple[date, float]]],
    workouts: list[dict],
    daily_pmc: Optional[list[dict]],
    race_dates: set[date],
    is_taper: bool,
) -> Optional[str]:
    if len(week_runs) < MIN_WEEK_RUNS_FOR_STEP:
        return "partial week (< 2 runs)"
    if is_taper:
        return "taper week"
    winds = [w for r in week_runs if (w := _num(r["weather"].get("wind_kmh"))) is not None]
    if winds and sum(1 for w in winds if w >= WIND_CONFOUND_KMH) * 2 >= len(winds):
        return f"windy week ({round(max(winds))} km/h)"
    temps = [t for r in week_runs if (t := _num(r["weather"].get("feels_like_c"))) is not None]
    if temps and sum(1 for t in temps if t > HEAT_CONFOUND_C) * 2 >= len(temps):
        return f"warm week ({round(max(temps))} °C)"
    effort = recent_hard_effort(workouts, w_end, daily_pmc, race_dates)
    if effort and effort["date"] < w_mon:
        return f"recovery after {effort['title']}"
    flags = _week_readiness_flags(metrics, w_mon, w_end)
    if flags:
        return f"low readiness ({', '.join(flags)})"
    return None


def _week_display_ef(week_runs: list[dict[str, Any]]) -> Optional[float]:
    for tier in ("aerobic", "threshold", "interval"):
        vals = [r["ef"] for r in week_runs if r["tier"] == tier and r["ef"] is not None]
        if vals:
            return round(float(median(vals)), 3)
    return None


def _seed_tier_baselines(active_runs: list[dict[str, Any]]) -> dict[str, Any]:
    baselines: dict[str, Any] = {"aerobic": None, "threshold": None, "interval": []}
    for tier in ("aerobic", "threshold"):
        by_wk: dict[date, list[float]] = {}
        for r in active_runs:
            if r["tier"] == tier and r["ef"] is not None:
                by_wk.setdefault(monday_of(r["date"]), []).append(r["ef"])
        if by_wk:
            latest_wk = max(by_wk)
            baselines[tier] = float(median(by_wk[latest_wk]))
    by_dur: list[tuple[float, float]] = [
        (r["rep_dur_s"], r["ef"])
        for r in active_runs
        if r["tier"] == "interval" and r["ef"] is not None and r["rep_dur_s"]
    ]
    baselines["interval"] = by_dur
    return baselines


def _match_interval_baseline(
    entries: list[tuple[float, float]], rep_dur_s: float
) -> Optional[int]:
    best_idx, best_diff = None, None
    for idx, (base_dur, _) in enumerate(entries):
        if (1.0 - INTERVAL_DUR_MATCH_TOL) * base_dur <= rep_dur_s <= (1.0 + INTERVAL_DUR_MATCH_TOL) * base_dur:
            diff = abs(rep_dur_s - base_dur)
            if best_diff is None or diff < best_diff:
                best_idx, best_diff = idx, diff
    return best_idx


def _compute_tier_delta(
    week_runs: list[dict[str, Any]], baselines: dict[str, Any]
) -> tuple[Optional[float], list[tuple[str, Any, float]]]:
    """Observation-count-weighted EF delta across matched tiers plus pending baseline updates."""
    weighted_sum = 0.0
    total_obs = 0
    updates: list[tuple[str, Any, float]] = []

    for tier in ("aerobic", "threshold"):
        vals = [r["ef"] for r in week_runs if r["tier"] == tier and r["ef"] is not None]
        if not vals:
            continue
        cur_ef = float(median(vals))
        base_ef = baselines.get(tier)
        if base_ef and base_ef > 0:
            weighted_sum += (cur_ef / base_ef - 1.0) * len(vals)
            total_obs += len(vals)
        updates.append((tier, None, cur_ef))

    iv_runs = [
        r for r in week_runs
        if r["tier"] == "interval" and r["ef"] is not None and r["rep_dur_s"]
    ]
    for r in iv_runs:
        idx = _match_interval_baseline(baselines["interval"], r["rep_dur_s"])
        if idx is not None:
            base_ef = baselines["interval"][idx][1]
            if base_ef > 0:
                weighted_sum += (r["ef"] / base_ef - 1.0)
                total_obs += 1
            updates.append(("interval_replace", (idx, r["rep_dur_s"]), r["ef"]))
        else:
            updates.append(("interval_add", r["rep_dur_s"], r["ef"]))

    if total_obs == 0:
        return None, updates
    return weighted_sum / total_obs, updates


def _apply_baseline_updates(baselines: dict[str, Any], updates: list[tuple[str, Any, float]], *, seed_only: bool) -> None:
    for kind, meta, ef in updates:
        if kind in ("aerobic", "threshold"):
            if not seed_only or baselines.get(kind) is None:
                baselines[kind] = ef
        elif kind == "interval_add":
            baselines["interval"].append((meta, ef))
        elif kind == "interval_replace" and not seed_only:
            idx, rep_dur_s = meta
            if 0 <= idx < len(baselines["interval"]):
                baselines["interval"][idx] = (rep_dur_s, ef)


def _block_week_mondays(block_start: date, block_end: date) -> list[date]:
    cur = monday_of(block_start)
    last = monday_of(max(block_start, block_end))
    out: list[date] = []
    while cur <= last:
        out.append(cur)
        cur += timedelta(days=7)
    return out


def _build_effort_summary(
    active_runs: list[dict[str, Any]],
    latest_timeline_point: Optional[dict[str, Any]],
    anchor_week_label: Optional[str],
    anchor_speed_ms: Optional[float],
    current_speed_ms: Optional[float],
) -> dict[str, Any]:
    held_reason = (
        latest_timeline_point["status"].removeprefix("Held flat · ")
        if latest_timeline_point and latest_timeline_point.get("held")
        else None
    )
    by_wk: dict[date, list[float]] = {}
    for r in active_runs:
        if r["tier"] == "aerobic" and r["ef"] is not None:
            by_wk.setdefault(monday_of(r["date"]), []).append(r["ef"])
    if not by_wk:
        for r in active_runs:
            if r["ef"] is not None:
                by_wk.setdefault(monday_of(r["date"]), []).append(r["ef"])

    if not by_wk:
        return {
            "current_ef": None,
            "baseline_ef": None,
            "delta_pct": None,
            "direction": "flat",
            "held_reason": held_reason,
            "label": "No heart-rate runs in window yet",
        }

    ordered_wks = sorted(by_wk)
    base_wk, cur_wk = ordered_wks[0], ordered_wks[-1]
    base_ef = round(float(median(by_wk[base_wk])), 3)
    cur_ef = round(float(median(by_wk[cur_wk])), 3)
    ef_delta_pct = round((cur_ef / base_ef - 1.0) * 100.0, 1) if base_ef > 0 and len(ordered_wks) >= 2 else 0.0
    iso_base = f"W{base_wk.isocalendar()[1]}"
    iso_cur = f"W{cur_wk.isocalendar()[1]}"

    if anchor_speed_ms and current_speed_ms and anchor_week_label:
        prog_pct = round((current_speed_ms / anchor_speed_ms - 1.0) * 100.0, 1)
        direction = "up" if prog_pct > 0.1 else ("down" if prog_pct < -0.1 else "flat")
        base_text = f"Efficiency {prog_pct:+.1f}% since {anchor_week_label}"
        delta_pct = prog_pct
    else:
        direction = "up" if ef_delta_pct > 0.1 else ("down" if ef_delta_pct < -0.1 else "flat")
        base_text = f"EF {ef_delta_pct:+.1f}% since {iso_base}" if len(ordered_wks) >= 2 else f"Baseline EF {cur_ef:.3f}"
        delta_pct = ef_delta_pct

    label = f"{base_text} · {iso_cur} {held_reason}" if held_reason else base_text
    return {
        "current_ef": cur_ef,
        "baseline_ef": base_ef,
        "delta_pct": delta_pct,
        "direction": direction,
        "held_reason": held_reason,
        "label": label,
    }


def _build_sessions_audit(
    window_eval: dict[str, Any],
    targets: dict[str, Any],
) -> list[dict[str, Any]]:
    min_spec_km = float(targets["specific"]["min_session_km"])
    target_lr = float(targets["long_run_km"])
    direct = window_eval["direct_race"]
    direct_id = direct["workout_id"] if direct else None
    spec_label = targets["specific"]["label"]

    audit: list[dict[str, Any]] = []
    for r in sorted(window_eval["active_runs"], key=lambda x: x["date"], reverse=True):
        cats = ["Volume", "Consistency"]
        notes: list[str] = [f"{r['distance_km']:.1f} km"]
        if r["workout_id"] == direct_id:
            cats.append("Direct race")
            notes.append(f"race {format_seconds_hms(r['duration_s'])}")
        if r["distance_km"] >= target_lr:
            cats.append("Long run")
        if r["thr_blocks"]:
            cats.append("Threshold")
            notes.append(f"{round(r['thr_min'])} min threshold")
        if r["spec_km"] >= min_spec_km:
            cats.append(spec_label)
            notes.append(f"{r['spec_km']:.1f} km {spec_label.lower()}")
        if r["ef"] is not None:
            notes.append(f"EF {r['ef']:.3f} ({r['tier']})")
        wind = _num(r["weather"].get("wind_kmh"))
        if wind is not None and wind >= WIND_CONFOUND_KMH:
            notes.append(f"wind {round(wind)} km/h")
        audit.append({
            "workout_id": r["workout_id"],
            "date": r["date"].isoformat(),
            "title": r["title"],
            "kind": r["kind"],
            "distance_km": round(r["distance_km"], 2),
            "ef": round(r["ef"], 3) if r["ef"] is not None else None,
            "tier": r["tier"],
            "used": True,
            "categories": cats,
            "detail": " · ".join(notes),
        })
    return audit


def predict_race(
    goal_label: str,
    profile: dict,
    workouts: Optional[list[dict]],
    summaries: list[dict],
    fitness_data: Optional[dict],
    settings_raw: Any,
    dated_metrics: Optional[dict[str, list[tuple[date, float]]]],
    today: date,
) -> dict[str, Any]:
    """Pure deterministic race predictor returning the canonical v3 prediction dict."""
    active_goal = current_goal(profile, today)
    goal_text = active_goal.get("training_goal")
    goal_km = float(DISTANCE_PROFILES[goal_label]["km"])
    goal_s = goal_target_s(goal_text)
    r_day = race_day(active_goal)
    race_dates = set(goal_race_dates(profile))

    thresholds = extract_thresholds(settings_raw)
    lthr = _num(thresholds.get("lthr"))
    threshold_speed = _num(thresholds.get("threshold_speed"))

    all_completed = completed_runs(workouts, required_history_start(profile, today), today)
    speeds = [
        (km * 1000.0) / (h * 3600.0)
        for w in all_completed
        if (km := _num(w.get("distance_actual_km"))) and km > 0
        and (h := _num(w.get("duration_actual"))) and h > 0
    ]
    median_speed = float(median(speeds)) if speeds else None
    targets = resolve_category_targets(goal_text, goal_label, median_speed_ms=median_speed)
    runs = _prepare_runs(all_completed, summaries, goal_label, targets["specific"], lthr, threshold_speed, race_dates)
    metrics = _merge_dated_metrics(dated_metrics, runs)
    daily_pmc = (fitness_data or {}).get("history")

    window_weeks = int(targets["window_weeks"])
    block_start = parse_date(active_goal.get("goal_set_date")) or (monday_of(today) - timedelta(weeks=window_weeks - 1))
    block_end = r_day or today
    mondays = _block_week_mondays(block_start, block_end)
    taper_weeks = resolve_taper_weeks(goal_text, active_goal.get("kind"))
    taper_start = (r_day - timedelta(days=round(taper_weeks * 7))) if (r_day and taper_weeks > 0) else None
    today_mon = monday_of(today)

    runs_by_week: dict[date, list[dict[str, Any]]] = {}
    for r in runs:
        runs_by_week.setdefault(monday_of(r["date"]), []).append(r)

    unlocked: Optional[dict[str, Any]] = None
    timeline: list[dict[str, Any]] = []
    latest_eval: Optional[dict[str, Any]] = None
    latest_point: Optional[dict[str, Any]] = None
    prev_display_ef: Optional[float] = None

    for idx, w_mon in enumerate(mondays, start=1):
        w_sun = w_mon + timedelta(days=6)
        w_label = f"W{idx}"
        is_taper = bool(taper_start and w_sun > taper_start)
        is_current = w_mon == today_mon
        is_future = w_mon > today_mon

        if is_future:
            timeline.append({
                "week_index": idx,
                "week_label": w_label,
                "week_start": w_mon.isoformat(),
                "week_end": w_sun.isoformat(),
                "estimate_s": None,
                "pace_s_per_km": None,
                "km": 0.0,
                "runs": 0,
                "ef": None,
                "ef_delta_pct": None,
                "met_count": None,
                "is_taper": is_taper,
                "is_current": False,
                "is_future": True,
                "held": False,
                "status": "Taper week (upcoming)" if is_taper else "Upcoming week",
            })
            continue

        week_as_of = min(w_sun, today)
        w_eval = _evaluate_window(runs, week_as_of, targets)
        w_runs = [r for r in runs_by_week.get(w_mon, []) if r["date"] <= week_as_of]
        w_km = round(sum(r["distance_km"] for r in w_runs), 1)
        disp_ef = _week_display_ef(w_runs)
        disp_delta_pct = (
            round((disp_ef / prev_display_ef - 1.0) * 100.0, 1)
            if disp_ef is not None and prev_display_ef and prev_display_ef > 0
            else None
        )
        held = False
        status_note = ""

        # A >= 10-day zero-run layoff after the previous unlock clears the curve cleanly.
        if unlocked is not None and w_eval["effective_start"] > unlocked["last_as_of"]:
            unlocked = None

        direct = w_eval["direct_race"]
        new_race_this_week = bool(direct is not None and w_mon <= direct["date"] <= week_as_of)
        all_met = w_eval["met_count"] == len(w_eval["categories"])

        if new_race_this_week:
            anchor = _resolve_anchor(goal_label, w_eval, w_label)
            if anchor:
                spd, by, summary_txt = anchor
                unlocked = {
                    "speed_ms": spd,
                    "anchor_speed_ms": spd,
                    "anchor_week": w_label,
                    "unlocked_by": by,
                    "anchor_summary": summary_txt,
                    "baselines": _seed_tier_baselines(w_eval["active_runs"]),
                    "down_streak": [],
                    "last_as_of": week_as_of,
                }
                status_note = summary_txt
        elif unlocked is None:
            if direct is not None or all_met:
                anchor = _resolve_anchor(goal_label, w_eval, w_label)
                if anchor:
                    spd, by, summary_txt = anchor
                    unlocked = {
                        "speed_ms": spd,
                        "anchor_speed_ms": spd,
                        "anchor_week": w_label,
                        "unlocked_by": by,
                        "anchor_summary": summary_txt,
                        "baselines": _seed_tier_baselines(w_eval["active_runs"]),
                        "down_streak": [],
                        "last_as_of": week_as_of,
                    }
                    status_note = f"5/5 met · {summary_txt}" if by == "categories" else summary_txt
            if unlocked is None:
                confound = _week_confound_reason(
                    w_runs, w_mon, week_as_of, metrics, all_completed, daily_pmc, race_dates, is_taper
                )
                held = bool(disp_delta_pct is not None and disp_delta_pct < 0 and confound)
                status_note = (
                    f"Held flat · {confound}"
                    if held
                    else f"Building evidence ({w_eval['met_count']}/5 categories)"
                )
        else:
            # Already unlocked: planned taper weeks preserve unlock even as volume tapers down.
            if not is_taper and direct is None and not all_met:
                unlocked = None
                status_note = f"Re-building evidence ({w_eval['met_count']}/5 categories)"
            else:
                if is_taper and direct is None and not all_met:
                    unlocked["unlocked_by"] = "taper_hold"
                unlocked["last_as_of"] = week_as_of
                tier_delta, updates = _compute_tier_delta(w_runs, unlocked["baselines"])
                confound = _week_confound_reason(
                    w_runs, w_mon, week_as_of, metrics, all_completed, daily_pmc, race_dates, is_taper
                )
                if tier_delta is None:
                    _apply_baseline_updates(unlocked["baselines"], updates, seed_only=True)
                    held = True
                    reason = confound or "no comparable heart-rate runs"
                    status_note = f"Held flat · {reason}"
                elif tier_delta >= MIN_IMPROVE_DELTA and len(w_runs) >= MIN_WEEK_RUNS_FOR_STEP:
                    step = min(tier_delta, MAX_WEEKLY_EF_STEP)
                    prev_s = round(goal_km * 1000.0 / unlocked["speed_ms"])
                    unlocked["speed_ms"] *= 1.0 + step
                    new_s = round(goal_km * 1000.0 / unlocked["speed_ms"])
                    _apply_baseline_updates(unlocked["baselines"], updates, seed_only=False)
                    unlocked["down_streak"] = []
                    prefix = "Taper fresh legs" if is_taper else f"Less effort ({step * 100:+.1f}% EF)"
                    status_note = f"{prefix} → −{format_seconds_hms(max(0, prev_s - new_s))}"
                elif tier_delta <= -MIN_IMPROVE_DELTA:
                    if confound:
                        _apply_baseline_updates(unlocked["baselines"], updates, seed_only=True)
                        unlocked["down_streak"] = []
                        held = True
                        status_note = f"Held flat · {confound}"
                    else:
                        unlocked["down_streak"].append(tier_delta)
                        if len(unlocked["down_streak"]) >= DECLINE_STREAK_WEEKS:
                            mean_drop = max(-MAX_WEEKLY_EF_STEP, sum(unlocked["down_streak"]) / len(unlocked["down_streak"]))
                            prev_s = round(goal_km * 1000.0 / unlocked["speed_ms"])
                            unlocked["speed_ms"] *= 1.0 + mean_drop
                            new_s = round(goal_km * 1000.0 / unlocked["speed_ms"])
                            _apply_baseline_updates(unlocked["baselines"], updates, seed_only=False)
                            unlocked["down_streak"] = []
                            status_note = (
                                f"2-wk higher effort ({mean_drop * 100:.1f}% EF) → "
                                f"+{format_seconds_hms(max(0, new_s - prev_s))}"
                            )
                        else:
                            _apply_baseline_updates(unlocked["baselines"], updates, seed_only=True)
                            held = True
                            status_note = "Held flat · 1-wk effort dip"
                else:
                    _apply_baseline_updates(unlocked["baselines"], updates, seed_only=True)
                    unlocked["down_streak"] = []
                    status_note = "Taper steady" if is_taper else "Steady effort"

        if disp_ef is not None and not held:
            prev_display_ef = disp_ef

        est_s = round(goal_km * 1000.0 / unlocked["speed_ms"]) if unlocked else None
        point = {
            "week_index": idx,
            "week_label": w_label,
            "week_start": w_mon.isoformat(),
            "week_end": w_sun.isoformat(),
            "estimate_s": est_s,
            "pace_s_per_km": round(est_s / goal_km, 1) if est_s else None,
            "km": w_km,
            "runs": len(w_runs),
            "ef": disp_ef,
            "ef_delta_pct": disp_delta_pct,
            "met_count": w_eval["met_count"],
            "is_taper": is_taper,
            "is_current": is_current,
            "is_future": False,
            "held": held,
            "status": status_note,
        }
        timeline.append(point)
        latest_eval = w_eval
        latest_point = point

    # If today precedes block_start (upcoming block), evaluate current evidence snapshot as of today.
    if latest_eval is None:
        latest_eval = _evaluate_window(runs, today, targets)

    fit = fitness_data or {}
    days_to_race = float((r_day - today).days) if r_day else None
    effort = recent_hard_effort(all_completed, today, daily_pmc, race_dates)
    health = health_readiness(
        metrics or None, today, days_to_race, fit.get("tsb_end"), fit.get("atl_end"), fit.get("ctl_end"), effort
    )
    readiness_text = f"{health['flag']} {health['detail']}" if health.get("detail") and health["detail"] != "no health data" else None

    est_s = round(goal_km * 1000.0 / unlocked["speed_ms"]) if unlocked else None
    goal_s_int = round(goal_s) if goal_s else None
    gap_s = (est_s - goal_s_int) if (est_s is not None and goal_s_int is not None) else None
    status = "ready" if est_s is not None else "insufficient_data"
    effort_summary = _build_effort_summary(
        latest_eval["active_runs"],
        latest_point,
        unlocked["anchor_week"] if unlocked else None,
        unlocked["anchor_speed_ms"] if unlocked else None,
        unlocked["speed_ms"] if unlocked else None,
    )
    sessions_audit = _build_sessions_audit(latest_eval, targets)

    drivers: list[tuple[str, str, str]] = []
    if unlocked:
        anchor_s = round(goal_km * 1000.0 / unlocked["anchor_speed_ms"])
        drivers.append(("Anchor", unlocked["anchor_summary"], format_seconds_hms(anchor_s)))
        drivers.append(("Effort trend", effort_summary["label"], format_seconds_hms(est_s)))
    for cat in latest_eval["categories"]:
        drivers.append((cat["label"], f"{cat['display']} ({cat['detail']})", "met" if cat["met"] else f"{cat['pct']}%"))

    return {
        "status": status,
        "goal_label": goal_label,
        "estimate_s": est_s,
        "pace_s_per_km": round(est_s / goal_km, 1) if est_s else None,
        "goal_s": goal_s_int,
        "gap_s": gap_s,
        "unlocked_by": unlocked["unlocked_by"] if unlocked else None,
        "anchor_summary": unlocked["anchor_summary"] if unlocked else None,
        "targets_source": targets["source"],
        "window_weeks": window_weeks,
        "effective_start": latest_eval["effective_start"].isoformat(),
        "layoff_days": latest_eval["layoff_days"],
        "met_count": latest_eval["met_count"],
        "total_categories": len(latest_eval["categories"]),
        "categories": latest_eval["categories"],
        "effort_summary": effort_summary,
        "timeline": timeline,
        "taper_weeks": taper_weeks,
        "readiness": readiness_text,
        "sessions_used_count": len(sessions_audit),
        "sessions_audit": sessions_audit,
        "drivers": drivers,
    }


async def build_goal_prediction(
    tool_context: ToolContext,
    goal_label: Optional[str],
    profile: dict,
    workouts: Optional[list[dict]],
    fitness_data: Optional[dict],
    settings_raw: Any,
    dated_metrics: Optional[dict[str, list[tuple[date, float]]]],
    today: date,
    *,
    refresh_cache: bool = False,
    training_records: Optional[list[dict]] = None,
) -> dict[str, Any]:
    """Loads training-log-first lap summaries and computes the evidence-based goal prediction."""
    if not goal_label or goal_label not in DISTANCE_PROFILES:
        return {"goal_label": goal_label, "status": "insufficient_data", "projection": None}
    history_start = required_history_start(profile, today)
    runs = completed_runs(workouts, history_start, today)
    records_by_id = {
        str(r.get("workout_id")): r
        for r in (training_records or [])
        if isinstance(r, dict) and r.get("workout_id")
    }
    race_dates = set(goal_race_dates(profile))
    picked = select_for_analysis(runs, goal_label, records_by_id=records_by_id, race_dates=race_dates)
    summaries = await load_workout_summaries(
        tool_context,
        picked,
        refresh=refresh_cache,
        training_records=training_records,
        goal_label=goal_label,
        race_dates=race_dates,
    )
    prediction = predict_race(
        goal_label, profile, runs, summaries, fitness_data, settings_raw, dated_metrics, today
    )
    return {
        "goal_label": goal_label,
        "status": prediction["status"],
        "key_sessions_count": len(picked),
        "projection": prediction,
    }


def format_prediction_evidence(projection: Optional[dict]) -> str:
    """Compact factual summary appended to the coach's Trend goal-context line."""
    if not projection:
        return ""
    parts = [f"{projection.get('met_count', 0)}/{projection.get('total_categories', 5)} categories"]
    if projection.get("anchor_summary"):
        parts.append(str(projection["anchor_summary"]))
    eff = (projection.get("effort_summary") or {}).get("label")
    if eff:
        parts.append(str(eff))
    if projection.get("layoff_days"):
        parts.append(f"post-{projection['layoff_days']}d layoff")
    return "; ".join(parts)


def format_prediction_row(
    projection: Optional[dict], goal_label: Optional[str], weeks_str: str = ""
) -> str:
    """Single markdown table row for the Check-in fitness summary table."""
    if not projection or not goal_label:
        return ""
    win = projection.get("window_weeks") or window_weeks_for(goal_label)
    goal_s = projection.get("goal_s")
    target_col = f"Goal: `{format_seconds_hms(goal_s)}`{weeks_str}" if goal_s else (weeks_str.strip() or "-")
    est_s = projection.get("estimate_s")
    if est_s is None:
        missing = [c["label"] for c in (projection.get("categories") or []) if not c.get("met")]
        note = f"Building evidence (`{projection.get('met_count', 0)}/5` in {win} wk)"
        if missing:
            note += f" | missing: {', '.join(missing)}"
        if projection.get("layoff_days"):
            note += f" | reset after {projection['layoff_days']}d layoff"
        return f"| **{goal_label} Prediction** | `Locked` | {target_col} | {note} |\n"
    gap = format_gap(projection.get("gap_s")) if projection.get("gap_s") is not None else "-"
    pace = fmt_pace(projection.get("pace_s_per_km"))
    eff_label = (projection.get("effort_summary") or {}).get("label") or ""
    progress = f"Gap: `{gap}`" + (f" | {eff_label}" if eff_label else "")
    return f"| **{goal_label} Prediction** | `{format_seconds_hms(est_s)}` (`{pace}`) | {target_col} | {progress} |\n"


def format_drivers_table(projection: Optional[dict]) -> str:
    """Compact markdown breakdown of anchor, effort trend, and the 5 Evidence Categories."""
    drivers = (projection or {}).get("drivers") or []
    if not drivers:
        return ""
    lines = [
        "**Prediction evidence:**",
        "| Category | Evidence | Status |",
        "|---|---|---|",
    ]
    for row in drivers:
        if isinstance(row, dict):
            name, ev, imp = row.get("driver", ""), row.get("evidence", ""), row.get("implied", "")
        elif isinstance(row, (list, tuple)) and len(row) == 3:
            name, ev, imp = row
        else:
            continue
        lines.append(f"| {name} | {ev} | {imp} |")
    return "\n".join(lines)
