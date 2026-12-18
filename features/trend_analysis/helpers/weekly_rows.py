from datetime import date, timedelta
import re
from typing import Optional

from ....shared.calendar_notes import truncate_note
from ....shared.dates import parse_date
from ....shared.goal_projection.predictor import LAYOFF_RUN_FREE_DAYS
from ....shared.goal_projection.projection_evidence import QUALITY_MIN_LAP_S, record_has_quality
from ....shared.health_metrics import HEALTH_BASELINE_DAYS
from ....shared.hr_pace_fit import is_race_record, is_run, lt_paces, week_aerobic_ef
from ....shared.running_dynamics import form_at_speed
from ....shared.sports import NON_TRAINING_SPORTS, RUN_SPORTS
from ....shared.units import as_float, fmt_clock, fmt_or_dash, mean_or_none, median_or_none
from ....shared.workout_status import is_workout_completed

SHORT_GOALS = frozenset({"5K", "10K"})   # key run = tempo/threshold steps (longer goals: the long run)
NIGGLE_RE = re.compile(r"\b(pain|painful|sore|soreness|niggle|tight|tightness|calf|achilles|knee|shin|injur\w*)\b",
                       re.IGNORECASE)

# The coach sees weekly rows and comments for the most recent weeks only; progress, capacity,
# pacing and patterns are computed over the full window, and the web charts show every week.
LLM_RECENT_WEEKS = 8
LLM_MAX_COMMENTS = 8          # non-niggle comments shown (niggle / pain comments are always kept)

# Key-run Pa:Hr: which sessions carry the goal-specific durability signal.
KEY_BAND_PCT = (87.0, 102.0)                     # tempo/marathon + threshold bands (% threshold pace)
KEY_REP_MIN_S = 300                              # 5K/10K: shorter reps are too noisy for Pa:Hr
KEY_BLOCK_MIN_S = 600                            # HM/marathon: race-specific blocks inside the long run
TEMPO_TITLE_RE = re.compile(r"tempo|threshold|cruise|\blt\b", re.IGNORECASE)


def llm_comments(rows: list[dict], recent_weeks: int = LLM_RECENT_WEEKS, max_recent: int = LLM_MAX_COMMENTS) -> list[str]:
    """Athlete comments for the coach: niggle comments (injury context) from any week plus the latest
    `max_recent` other comments from the recent weeks; repeated texts appear once (latest date, count)."""
    cutoff = len(rows) - recent_weeks
    latest: dict[str, tuple[str, int, bool]] = {}   # text -> (latest dated line, count, niggle)
    for i, r in enumerate(rows):
        for c in r["comments"]:
            day, _, text = c.partition(": ")
            niggle = bool(NIGGLE_RE.search(text))
            if i < cutoff and not niggle:
                continue
            key = text.strip().casefold()
            _, n, _ = latest.pop(key, ("", 0, niggle))
            latest[key] = (c, n + 1, niggle)       # re-insert: dict order = latest occurrence
    items = list(latest.values())
    others = [it for it in items if not it[2]][-max_recent:]
    return [
        truncate_note(line) + (f" (x{n})" if n > 1 else "")
        for line, n, niggle in items if niggle or (line, n, niggle) in others
    ]


def _window(dated: list[tuple[date, float]], start: date, end: date) -> list[float]:
    return [v for d, v in dated if start <= d <= end]


def _layoff_spans(run_dates: list[date], end: date) -> list[tuple[date, date]]:
    """Inclusive `[gap_start, gap_end]` date spans of >= LAYOFF_RUN_FREE_DAYS consecutive run-free days."""
    ordered = sorted(set(run_dates))
    if not ordered:
        return []
    spans: list[tuple[date, date]] = []
    for prev_d, next_d in zip(ordered, ordered[1:]):
        if (next_d - prev_d).days - 1 >= LAYOFF_RUN_FREE_DAYS:
            spans.append((prev_d + timedelta(days=1), next_d - timedelta(days=1)))
    if (end - ordered[-1]).days >= LAYOFF_RUN_FREE_DAYS:
        spans.append((ordered[-1] + timedelta(days=1), end))
    return spans


def key_run_label(goal_label: Optional[str]) -> str:
    return "tempo/threshold" if goal_label in SHORT_GOALS else "long run / race-pace blocks"


def _key_steps(record: dict, min_s: float) -> list[dict]:
    """Work steps targeted in the tempo/threshold bands (% threshold pace), >= min_s, with Pa:Hr."""
    out = []
    for iv in record.get("work_intervals") or []:
        target = iv.get("target") or {}
        if target.get("metric") != "percentOfThresholdPace" or target.get("lo") is None or target.get("hi") is None:
            continue
        mid = (target["lo"] + target["hi"]) / 2
        if (KEY_BAND_PCT[0] <= mid < KEY_BAND_PCT[1] and (iv.get("duration_s") or 0) >= min_s
                and iv.get("decoupling") is not None):
            out.append(iv)
    return out


def _has_pace_targets(record: dict) -> bool:
    return any(
        (iv.get("target") or {}).get("metric") == "percentOfThresholdPace"
        and (iv.get("duration_s") or 0) >= QUALITY_MIN_LAP_S
        for iv in record.get("work_intervals") or []
    )


def _weighted_decoupling(steps: list[dict]) -> Optional[float]:
    total = sum(s["duration_s"] for s in steps)
    return sum(s["decoupling"] * s["duration_s"] for s in steps) / total if total else None


def key_run_decoupling(record: dict, goal_label: Optional[str]) -> Optional[float]:
    """Pa:Hr % of a goal-specific key session, or None when the run is not a key session."""
    if not is_run(record) or is_race_record(record):
        return None
    if goal_label in SHORT_GOALS:
        if not record_has_quality(record):
            return None
        steps = _key_steps(record, KEY_REP_MIN_S)
        if steps:
            return _weighted_decoupling(steps)
        if not _has_pace_targets(record) and TEMPO_TITLE_RE.search(record.get("title") or ""):
            return record.get("session_decoupling")
        return None
    if record.get("kind") != "long":
        return None
    steps = _key_steps(record, KEY_BLOCK_MIN_S)
    return _weighted_decoupling(steps) if steps else record.get("session_decoupling")


def _tp_week_volume(workouts: list[dict], week: date, week_end: date) -> dict:
    """Completed running km, all-sport TSS, run count and longest run from the TrainingPeaks list."""
    done = [
        w for w in workouts
        if is_workout_completed(w) and (w.get("sport") or "") not in NON_TRAINING_SPORTS
        and week.isoformat() <= str(w.get("date") or "")[:10] <= week_end.isoformat()
    ]
    run_kms = [as_float(w.get("distance_actual_km")) or 0.0
               for w in done if str(w.get("sport") or "").lower() in RUN_SPORTS]
    return {
        "km": sum(run_kms),
        "tss": sum(as_float(w.get("tss_actual")) or 0.0 for w in done),
        "runs": len(run_kms),
        "long_km": max(run_kms, default=0.0),
    }


def weekly_rows(
    records: list[dict], daily_pmc: list[dict], dated_metrics: dict, start: date, end: date,
    unrecorded_dates: Optional[list[str]] = None, goal_label: Optional[str] = None,
    lthr: Optional[float] = None, lt1_hr: Optional[float] = None,
    ref_speed_ms: Optional[float] = None, threshold_speed: Optional[float] = None,
    workouts: Optional[list[dict]] = None,
) -> list[dict]:
    """One row per ISO week (Monday) from `start` to `end`.

    Weekly km / TSS / runs / long run come from the TrainingPeaks `workouts` list when given (always
    complete), else from the training log; `volume_complete` is False only for the current week.
    `complete` (lap-based markers) is also False for weeks with completed workouts not yet in
    the training log (`unrecorded`). `aerobic_ef` reflects all non-race, non-interval runs using
    calm/cool runs when available and flags `ef_confounded` otherwise.
    """
    pmc = {str(r.get("date", ""))[:10]: r for r in daily_pmc or []}
    metrics = dated_metrics or {}
    all_run_dates = [
        d for r in records
        if is_run(r) and (d := parse_date(r.get("date"))) is not None and d <= end
    ]
    layoffs = _layoff_spans(all_run_dates, end)
    rows = []
    week = start - timedelta(days=start.weekday())
    while week <= end:
        week_end = week + timedelta(days=6)
        recs = [r for r in records if week.isoformat() <= (r.get("date") or "") <= week_end.isoformat()]
        runs = [r for r in recs if is_run(r)]
        vol = _tp_week_volume(workouts, week, week_end) if workouts is not None else {
            "km": sum(r.get("distance_km") or 0 for r in runs),
            "tss": sum(r.get("tss") or 0 for r in recs),
            "runs": len(runs),
            "long_km": max((r.get("distance_km") or 0 for r in runs), default=0.0),
        }
        aerobic_ef, clean_ef, ef_confounded, ef_reason = week_aerobic_ef(runs, lthr, threshold_speed)
        is_layoff = not vol["runs"] and any(s <= week_end and e >= week for s, e in layoffs)
        key_decs = [d for d in (key_run_decoupling(r, goal_label) for r in runs) if d is not None]
        comments = [f"{r['date']}: {r['athlete']['comment']}" for r in recs
                    if (r.get("athlete") or {}).get("comment")]
        last_pmc = next((pmc[d.isoformat()] for d in (week_end - timedelta(days=i) for i in range(7))
                         if d.isoformat() in pmc), {})
        base_start, base_end = week - timedelta(days=HEALTH_BASELINE_DAYS), week - timedelta(days=1)
        health = {}
        for key in ("hrv", "rhr", "sleep"):
            now = mean_or_none(_window(metrics.get(key, []), week, min(week_end, end)))
            base = mean_or_none(_window(metrics.get(key, []), base_start, base_end))
            health[key] = now
            health[f"{key}_base"] = base
        unrecorded = sum(week.isoformat() <= d[:10] <= week_end.isoformat() for d in unrecorded_dates or [])
        capped_end = min(week_end, end)
        form = form_at_speed(records, capped_end, ref_speed_ms) if (ref_speed_ms and runs) else None
        fades = [r["late_drift"] for r in runs if isinstance(r.get("late_drift"), dict)]
        rows.append({
            "week": week,
            "complete": week_end <= end and not unrecorded,
            "volume_complete": week_end <= end and (workouts is not None or not unrecorded),
            "unrecorded": unrecorded,
            "is_layoff": is_layoff,
            "km": round(vol["km"], 1),
            "tss": round(vol["tss"], 1),
            "runs": vol["runs"],
            "quality": sum(is_race_record(r) or record_has_quality(r) for r in runs),
            "long_km": round(vol["long_km"], 1),
            "ctl": last_pmc.get("ctl"),
            "tsb": last_pmc.get("tsb"),
            "hrv": health["hrv"],
            "hrv_delta_pct": (health["hrv"] / health["hrv_base"] - 1) * 100
            if health["hrv"] and health["hrv_base"] else None,
            "rhr": health["rhr"],
            "rhr_delta": health["rhr"] - health["rhr_base"] if health["rhr"] and health["rhr_base"] else None,
            "sleep_h": health["sleep"],
            "sleep_delta_min": (health["sleep"] - health["sleep_base"]) * 60
            if health["sleep"] and health["sleep_base"] else None,
            "aerobic_ef": aerobic_ef,
            "easy_ef": clean_ef,
            "ef_confounded": ef_confounded,
            "ef_confound_reason": ef_reason,
            "key_decoupling": median_or_none(key_decs),
            "key_sessions": len(key_decs),
            **lt_paces(records, capped_end, lthr, lt1_hr, threshold_speed=threshold_speed),
            "rd_gct_ms": form["gct_ms"] if form else None,
            "rd_vert_ratio_pct": form["vert_ratio_pct"] if form else None,
            "rd_vert_osc_cm": form["vert_osc_cm"] if form else None,
            "rd_cadence": form["cadence"] if form else None,
            "rd_stride_m": form["stride_m"] if form else None,
            "rd_fade_runs": sum(1 for f in fades if f.get("fatigue_flag")),
            "rd_fade_checked": len(fades),
            "rpe": mean_or_none([(r.get("athlete") or {}).get("rpe") for r in recs]),
            "niggle": any(NIGGLE_RE.search(c) for c in comments),
            "comments": comments,
        })
        week += timedelta(days=7)
    return rows


def _ef(r: dict) -> str:
    val = r.get("aerobic_ef")
    return f"{val:.2f}{'*' if r.get('ef_confounded') else ''}" if val is not None else "-"


def _lt(r: dict, key: str) -> str:
    pace = r.get(f"{key}_pace_s")
    return fmt_clock(pace) if pace else "-"


_WEEKLY_COLUMNS = (
    ("km", lambda r: f"{r['km']:.0f}"),
    ("TSS", lambda r: f"{r['tss']:.0f}"),
    ("Runs (Q)", lambda r: f"{r['runs']} ({r['quality']})"),
    ("Long km", lambda r: f"{r['long_km']:.0f}"),
    ("CTL", lambda r: fmt_or_dash(r["ctl"], "{:.1f}")),
    ("EF", _ef),
    ("HRV Δ", lambda r: fmt_or_dash(r["hrv_delta_pct"], "{:+.0f}", "%")),
    ("RHR Δ", lambda r: fmt_or_dash(r["rhr_delta"], "{:+.0f}")),
    ("Sleep", lambda r: fmt_or_dash(r["sleep_h"], "{:.1f}", "h")),
    ("LT1", lambda r: _lt(r, "lt1")),
    ("LT2", lambda r: _lt(r, "lt2")),
    ("Key Pa:Hr", lambda r: fmt_or_dash(r.get("key_decoupling"), "{:.1f}", "%")),
    ("RPE", lambda r: fmt_or_dash(r["rpe"], "{:.1f}")),
    ("Niggle", lambda r: "yes" if r["niggle"] else ""),
)


def format_weekly_table(rows: list[dict]) -> str:
    """Weekly rows for the coach; columns empty in every shown week are dropped."""
    cells = [[fn(r) for _, fn in _WEEKLY_COLUMNS] for r in rows]
    keep = [i for i in range(len(_WEEKLY_COLUMNS)) if any(c[i] not in ("-", "") for c in cells)]
    lines = ["| Week | " + " | ".join(_WEEKLY_COLUMNS[i][0] for i in keep) + " |",
             "|---|" + "---|" * len(keep)]
    for r, c in zip(rows, cells):
        tag = (" (layoff)" if r.get("is_layoff") else
               f" ({r['unrecorded']} unrecorded)" if r.get("unrecorded") else
               "" if r["complete"] else " (partial)")
        lines.append(f"| {r['week'].isoformat()}{tag} | " + " | ".join(c[i] for i in keep) + " |")
    lines += ["", "EF = median aerobic efficiency (m/min per bpm; * = windy, warm, or < 2 runs). "
              "LT1/LT2 = strictly interpolated pace at top of zone 2 / at LTHR (rolling 4-wk calm/cool fit; "
              "no extrapolation)."]
    return "\n".join(lines)
