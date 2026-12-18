"""Pure Firestore-backed prefill defaults for the two-step Build Plan modal (0 LLM / 0 TP calls)."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, timedelta
import math
from statistics import mean, median
from typing import Any, Optional

from running_coach.shared.dates import monday_of, parse_date
from running_coach.shared.goal_distance import parse_target_time_minutes, resolve_goal_distance
from running_coach.shared.goal_plan import goal_list, race_day
from running_coach.shared.race_time import PR_DISTANCES, normalize_personal_records
from running_coach.shared.sports import (
    BIKE_SPORTS,
    RUN_SPORTS,
    STRENGTH_SPORTS,
    has_quality_interval,
    is_quality_title,
    is_race_title,
)
from running_coach.shared.training_times import normalize_time_of_day
from running_coach.shared.units import as_float, format_seconds_hms

WEEKDAYS: tuple[str, ...] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# Matches shared.long_run_facts.VOLUME_HISTORY_WEEKS (survives taper + race + recovery).
HISTORY_WEEKS = 12
RECENT_QUALITY_WEEKS = 6
MAX_CROSS_PER_WEEK = 4
MAX_QUALITY_DAYS = 3
MAX_SPACING_GAP_DAYS = 4
MAX_SPACING_PREFILL = 3

_PR_BY_LABEL: dict[str, tuple[str, str]] = {
    label: (key, short) for key, label, short in PR_DISTANCES
}


def _round_half_up(value: float) -> int:
    """Explicit half-up rounding (avoids Python banker's rounding on .5 values)."""
    return math.floor(value + 0.5)


def _clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, value))


def _circular_gap(a: int, b: int) -> int:
    """Days strictly between weekday indices `a` and `b` around a 7-day week (Tue=1, Fri=4 -> 2)."""
    diff = abs(a - b) % 7
    return min(diff, 7 - diff) - 1


def defaults_window(today: date) -> tuple[date, date]:
    """Last `HISTORY_WEEKS` complete ISO weeks strictly before `monday_of(today)`."""
    end = monday_of(today) - timedelta(days=1)
    return end - timedelta(weeks=HISTORY_WEEKS) + timedelta(days=1), end


def is_true_quality_run(record: dict[str, Any]) -> bool:
    """Re-evaluates whether a stored run record is a true (non-race, non-stride) quality session.

    Older `training_log` docs recorded before stride-stripping in `shared.sports` can carry a stale
    `kind="quality"` on easy-plus-strides runs (or `kind="long"` on a marathon), so we classify
    from title and structured `work_intervals` at read time. Quality long runs count as True so
    spacing captures e.g. Thu threshold -> Sun marathon-pace long run.
    """
    title = str(record.get("title") or "")
    if record.get("kind") == "race" or is_race_title(title):
        return False
    return is_quality_title(title) or has_quality_interval(record.get("work_intervals"))


def _volume_history_by_week(
    volume_history: Optional[dict[str, Any]], start: date, end: date
) -> dict[date, dict[str, float]]:
    if not isinstance(volume_history, dict):
        return {}
    raw_weeks = volume_history.get("weeks")
    if not isinstance(raw_weeks, list):
        return {}
    out: dict[date, dict[str, float]] = {}
    for entry in raw_weeks:
        if not isinstance(entry, dict):
            continue
        wk_raw = parse_date(entry.get("week"))
        if not wk_raw:
            continue
        wk = monday_of(wk_raw)
        if not (start <= wk <= end):
            continue
        out[wk] = {
            "week_km": max(0.0, as_float(entry.get("week_km")) or 0.0),
            "strength_count": float(max(0, int(as_float(entry.get("strength_count")) or 0))),
            "bike_count": float(max(0, int(as_float(entry.get("bike_count")) or 0))),
        }
    return out


def _derive_quality_spacing(quality_dates: set[date]) -> tuple[Optional[int], Optional[int], int]:
    """Returns `(prefill_spacing_1_to_3, raw_median_gap, sample_count)` from nearest-neighbor gaps."""
    ordered = sorted(quality_dates)
    nn_gaps: list[int] = []
    for idx, dt in enumerate(ordered):
        neighbors: list[int] = []
        if idx > 0:
            neighbors.append((dt - ordered[idx - 1]).days - 1)
        if idx + 1 < len(ordered):
            neighbors.append((ordered[idx + 1] - dt).days - 1)
        if neighbors:
            gap = min(neighbors)
            if gap <= MAX_SPACING_GAP_DAYS:
                nn_gaps.append(gap)
    if not nn_gaps:
        return None, None, 0
    raw = _round_half_up(median(nn_gaps))
    prefill = min(MAX_SPACING_PREFILL, raw) if raw >= 1 else None
    return prefill, raw, len(nn_gaps)


def _derive_quality_days(
    weeks: dict[date, dict[str, Any]],
    active: list[date],
    recent_start: date,
    run_days: list[int],
    lr_day: int,
    raw_spacing: Optional[int],
) -> tuple[list[int], int]:
    """Spacing-aware preferred non-LR quality weekdays from the current (recent 6w) block."""
    recent_cal = [wk for wk in active if wk >= recent_start]
    q_weeks = [wk for wk in recent_cal if weeks[wk]["q_days"] - {lr_day}]
    if not q_weeks:
        q_weeks = [wk for wk in active[-RECENT_QUALITY_WEEKS:] if weeks[wk]["q_days"] - {lr_day}]
    if not q_weeks:
        return [], 0

    q_count = _clamp(
        _round_half_up(median(len(weeks[wk]["q_days"] - {lr_day}) for wk in q_weeks)),
        1,
        MAX_QUALITY_DAYS,
    )
    min_freq = 2 if len(q_weeks) >= 4 else 1
    allowed = set(run_days) - {lr_day}
    freq: Counter[int] = Counter()
    last_seen: dict[int, date] = {}
    for wk in q_weeks:
        for wd in weeks[wk]["q_days"] & allowed:
            freq[wd] += 1
            if wd not in last_seen or wk > last_seen[wd]:
                last_seen[wd] = wk

    candidates = [wd for wd, count in freq.items() if count >= min_freq]
    candidates.sort(
        key=lambda wd: (freq[wd], last_seen[wd], _circular_gap(wd, lr_day) >= 1, -wd),
        reverse=True,
    )
    min_gap = raw_spacing if raw_spacing is not None else 1
    chosen: list[int] = []
    for wd in candidates:
        if len(chosen) >= q_count:
            break
        if all(_circular_gap(wd, prev) >= min_gap for prev in chosen):
            chosen.append(wd)
    chosen.sort()
    return chosen, len(q_weeks)


def _goal_targets(profile: dict[str, Any], today: date) -> list[dict[str, Any]]:
    """PR comparison defaults for every upcoming goal in `profile`."""
    prs = normalize_personal_records(profile.get("personal_records")) or {}
    out: list[dict[str, Any]] = []
    for goal in goal_list(profile):
        r_day = race_day(goal)
        if not r_day or r_day < today:
            continue
        goal_text = str(goal.get("training_goal") or "").strip()
        dist_label = resolve_goal_distance(goal_text)
        pr_meta = _PR_BY_LABEL.get(dist_label) if dist_label else None
        short_label = pr_meta[1] if pr_meta else dist_label
        pr_entry = prs.get(pr_meta[0]) if pr_meta else None
        pr_s = as_float(pr_entry.get("time_s")) if isinstance(pr_entry, dict) else None
        pr_time = str(pr_entry.get("time")) if isinstance(pr_entry, dict) and pr_entry.get("time") else None
        target_mins = parse_target_time_minutes(goal_text)
        target_s = round(target_mins * 60) if target_mins and target_mins > 0 else None
        target_time = format_seconds_hms(target_s) if target_s else None
        suggested_pr: Optional[bool] = (
            target_s < pr_s if (target_s is not None and pr_s is not None and pr_s > 0) else None
        )
        out.append({
            "goal": goal_text or None,
            "race_name": goal.get("race_name") or None,
            "race_date": r_day.isoformat(),
            "distance_label": short_label,
            "target_time": target_time,
            "pr_time": pr_time,
            "suggested_pr": suggested_pr,
        })
    return out


def build_plan_defaults(
    profile: Optional[dict[str, Any]],
    training_records: Optional[list[dict[str, Any]]],
    volume_history: Optional[dict[str, Any]],
    *,
    today: Optional[date] = None,
) -> dict[str, Any]:
    """Derives Step 2 Build Plan defaults from the last 12 complete ISO weeks + profile PRs."""
    ref = today or date.today()
    prof = profile or {}
    start, end = defaults_window(ref)
    recent_start = end - timedelta(weeks=RECENT_QUALITY_WEEKS) + timedelta(days=1)
    strength_tod = normalize_time_of_day(prof.get("strength_time_of_day"))

    weeks: dict[date, dict[str, Any]] = defaultdict(
        lambda: {
            "run_days": set(),
            "longest": {},
            "q_days": set(),
            "week_km": 0.0,
            "strength_count": 0,
            "bike_count": 0,
        }
    )
    quality_dates: set[date] = set()

    for rec in training_records or ():
        if not isinstance(rec, dict):
            continue
        dt = parse_date(rec.get("date"))
        if not dt or not (start <= dt <= end):
            continue
        sport = str(rec.get("sport") or "").strip().lower()
        wk = monday_of(dt)
        bucket = weeks[wk]
        if sport in RUN_SPORTS:
            wd = dt.weekday()
            km = max(0.0, as_float(rec.get("distance_km")) or 0.0)
            dur = max(0.0, as_float(rec.get("duration_s")) or 0.0)
            bucket["run_days"].add(wd)
            bucket["week_km"] += km
            if (km, dur) > bucket["longest"].get(wd, (-1.0, -1.0)):
                bucket["longest"][wd] = (km, dur)
            if is_true_quality_run(rec):
                bucket["q_days"].add(wd)
                quality_dates.add(dt)
        elif sport in STRENGTH_SPORTS:
            bucket["strength_count"] += 1
        elif sport in BIKE_SPORTS:
            bucket["bike_count"] += 1

    vh_by_week = _volume_history_by_week(volume_history, start, end)
    for wk, vh in vh_by_week.items():
        bucket = weeks[wk]
        bucket["week_km"] = max(bucket["week_km"], vh["week_km"])
        bucket["strength_count"] = max(bucket["strength_count"], int(vh["strength_count"]))
        bucket["bike_count"] = max(bucket["bike_count"], int(vh["bike_count"]))

    peak_raw = max((b["week_km"] for b in weeks.values()), default=0.0)
    peak_week_km = round(peak_raw, 1) if peak_raw > 0 else None

    active = sorted(wk for wk, b in weeks.items() if len(b["run_days"]) >= 2)
    if not active:
        active = sorted(wk for wk, b in weeks.items() if len(b["run_days"]) >= 1)

    if active:
        last6_active = set(active[-RECENT_QUALITY_WEEKS:])
        lr_counts: Counter[int] = Counter()
        lr_recent: Counter[int] = Counter()
        for wk in active:
            longest = weeks[wk]["longest"]
            wd = max(longest, key=lambda d: (longest[d], d == 6, d == 5, -d))
            lr_counts[wd] += 1
            if wk in last6_active:
                lr_recent[wd] += 1
        lr_day = max(lr_counts, key=lambda d: (lr_counts[d], lr_recent[d], d == 6, d == 5, -d))

        k = _clamp(_round_half_up(median(len(weeks[wk]["run_days"]) for wk in active)), 1, 7)
        rd_12 = Counter(d for wk in active for d in weeks[wk]["run_days"])
        rd_6 = Counter(d for wk in active if wk in last6_active for d in weeks[wk]["run_days"])
        ranked = sorted(range(7), key=lambda d: (rd_12[d], rd_6[d], -d), reverse=True)
        run_days = ranked[:k]
        if lr_day not in run_days:
            run_days[-1] = lr_day
        run_days.sort()

        spacing, raw_spacing, spacing_samples = _derive_quality_spacing(quality_dates)
        q_days, q_weeks = _derive_quality_days(weeks, active, recent_start, run_days, lr_day, raw_spacing)

        str_avg = mean(weeks[wk]["strength_count"] for wk in active)
        bike_avg = mean(weeks[wk]["bike_count"] for wk in active)
        history = {
            "source": "training_log",
            "window_start": start.isoformat(),
            "window_end": end.isoformat(),
            "active_weeks": len(active),
            "run_days": [WEEKDAYS[d] for d in run_days],
            "long_run_day": WEEKDAYS[lr_day],
            "long_run_day_weeks": lr_counts[lr_day],
            "quality_days": [WEEKDAYS[d] for d in q_days],
            "quality_weeks": q_weeks,
            "quality_spacing_days": spacing,
            "quality_spacing_samples": spacing_samples,
            "strength_per_week": _clamp(_round_half_up(str_avg), 0, MAX_CROSS_PER_WEEK),
            "strength_avg": round(str_avg, 1),
            "bike_per_week": _clamp(_round_half_up(bike_avg), 0, MAX_CROSS_PER_WEEK),
            "bike_avg": round(bike_avg, 1),
            "peak_week_km": peak_week_km,
            "strength_time_of_day": strength_tod,
        }
    else:
        vh_active = [vh for vh in vh_by_week.values() if vh["week_km"] > 0]
        if vh_active:
            str_avg = mean(vh["strength_count"] for vh in vh_active)
            bike_avg = mean(vh["bike_count"] for vh in vh_active)
            history = {
                "source": "volume_history",
                "window_start": start.isoformat(),
                "window_end": end.isoformat(),
                "active_weeks": len(vh_active),
                "run_days": [],
                "long_run_day": None,
                "long_run_day_weeks": 0,
                "quality_days": [],
                "quality_weeks": 0,
                "quality_spacing_days": None,
                "quality_spacing_samples": 0,
                "strength_per_week": _clamp(_round_half_up(str_avg), 0, MAX_CROSS_PER_WEEK),
                "strength_avg": round(str_avg, 1),
                "bike_per_week": _clamp(_round_half_up(bike_avg), 0, MAX_CROSS_PER_WEEK),
                "bike_avg": round(bike_avg, 1),
                "peak_week_km": peak_week_km,
                "strength_time_of_day": strength_tod,
            }
        else:
            history = {
                "source": "none",
                "window_start": start.isoformat(),
                "window_end": end.isoformat(),
                "active_weeks": 0,
                "run_days": [],
                "long_run_day": None,
                "long_run_day_weeks": 0,
                "quality_days": [],
                "quality_weeks": 0,
                "quality_spacing_days": None,
                "quality_spacing_samples": 0,
                "strength_per_week": 0,
                "strength_avg": None,
                "bike_per_week": 0,
                "bike_avg": None,
                "peak_week_km": None,
                "strength_time_of_day": strength_tod,
            }

    return {"history": history, "goal_targets": _goal_targets(prof, ref)}
