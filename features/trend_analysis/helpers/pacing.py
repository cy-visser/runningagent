"""Observed post-layoff pacing evidence (duration-weighted Z2 IQR, 93-102% LTHR threshold blocks)."""

from datetime import date
from statistics import median
from typing import Optional

from ....shared.dates import parse_date
from ....shared.goal_projection.predictor import (
    ANCHOR_VLT2_RATIO,
    coalesce_steady_laps,
    effective_window_start,
    extract_threshold_blocks,
    normalized_laps,
)
from ....shared.hr_pace_fit import (
    fit_speed_vs_hr,
    is_run,
    steady_lap_points,
)
from ....shared.sports import is_race_title
from ....shared.units import fmt_pace

PACING_WEEKS = 6
MIN_EASY_LAPS = 3

# Intent bands by the step target midpoint (% of threshold pace).
BANDS = (("easy", 0, 80), ("steady", 80, 87), ("marathon", 87, 93), ("threshold", 93, 102), ("vo2", 102, 1000))
WORKOUT_BANDS = ("marathon", "threshold", "vo2")
MIN_REP_S = 60                      # shorter reps (strides) are neuromuscular, not pace work
PACE_RATIOS = (
    ("Marathon", 0.91),
    ("Threshold", ANCHOR_VLT2_RATIO["10K"]),
    ("5K / VO2max", ANCHOR_VLT2_RATIO["5K"]),
)
# LTHR evidence: the highest average HR of any lap or step of >= 20 min (a lower bound for LTHR).
LTHR_EVIDENCE_MIN_S = 20 * 60


def _weighted_quantile(pairs: list[tuple[float, float]], q: float) -> float:
    ordered = sorted(pairs, key=lambda x: x[0])
    total = sum(w for _, w in ordered)
    cutoff = q * total
    acc = 0.0
    for val, w in ordered:
        acc += w
        if acc >= cutoff:
            return val
    return ordered[-1][0]


def recent_runs(
    records: list[dict], today: date, weeks: int = PACING_WEEKS
) -> tuple[list[dict], date, Optional[int]]:
    """Run records with laps inside the last `weeks` weeks, clipped after any >= 10-day layoff."""
    all_runs = [r for r in records if is_run(r) and (d := parse_date(r.get("date"))) and d <= today]
    run_dates = [d for r in all_runs if (d := parse_date(r.get("date"))) is not None]
    eff_start, layoff_days = effective_window_start(run_dates, today, weeks * 7)
    start_iso, end_iso = eff_start.isoformat(), today.isoformat()
    selected = [r for r in all_runs if r.get("laps") and start_iso <= (r.get("date") or "") <= end_iso]
    return selected, eff_start, layoff_days


def hr_pace_model(
    runs: list[dict], lthr: Optional[float], threshold_speed: Optional[float] = None
) -> Optional[dict]:
    """Weighted speed-vs-HR fit over clean steady running laps (calm, non-hot, no walks/races)."""
    if not lthr:
        return None
    return fit_speed_vs_hr(steady_lap_points(runs, lthr, threshold_speed=threshold_speed), lthr)


def easy_pace_range(
    runs: list[dict],
    zones: list[dict],
    lthr: Optional[float],
    threshold_speed: Optional[float] = None,
) -> Optional[dict]:
    """Duration-weighted IQR (25th-75th pct) of observed calm, non-hot steady laps inside TP HR zone 2."""
    if len(zones) < 2 or not zones[1].get("min") or not zones[1].get("max") or not lthr:
        return None
    z2 = zones[1]
    pts = steady_lap_points(runs, lthr, threshold_speed=threshold_speed)
    z2_pairs = [(1000.0 / spd, dur) for hr, spd, dur, _ in pts if z2["min"] <= hr <= z2["max"] and spd > 0]
    if len(z2_pairs) < MIN_EASY_LAPS:
        return None
    return {
        "hr_lo": z2["min"],
        "hr_hi": z2["max"],
        "fast_s": _weighted_quantile(z2_pairs, 0.25),
        "median_s": _weighted_quantile(z2_pairs, 0.50),
        "slow_s": _weighted_quantile(z2_pairs, 0.75),
        "laps": len(z2_pairs),
        "minutes": round(sum(d for _, d in z2_pairs) / 60.0),
    }


def slope_s_per_pct_lthr(model: Optional[dict], lthr: Optional[float]) -> Optional[float]:
    """Pace change (s/km, negative = faster) for +1% LTHR around the model's mean HR."""
    if not model or not lthr:
        return None
    base, faster = model["my"], model["my"] + model["slope"] * 0.01 * lthr
    return 1000.0 / faster - 1000.0 / base if base > 0 and faster > 0 else None


def easy_discipline(runs: list[dict], zones: list[dict]) -> Optional[dict]:
    """Share of easy-run lap time above the zone-2 ceiling, and median easy-run HR as %LTHR."""
    if len(zones) < 2 or not zones[1].get("max"):
        return None
    easy = [r for r in runs if r.get("kind") == "easy"]
    total = above = 0.0
    for r in easy:
        for lap in r["laps"]:
            d = lap.get("duration_s") or 0
            total += d
            above += d if (lap.get("hr") or 0) > zones[1]["max"] else 0
    pcts = [r["pct_lthr"] for r in easy if r.get("pct_lthr")]
    if not total:
        return None
    return {
        "runs": len(easy),
        "above_z2_pct": round(above / total * 100, 1),
        "median_pct_lthr": round(median(pcts) * 100, 1) if pcts else None,
    }


def threshold_estimate(
    runs: list[dict], lthr: Optional[float], tp_speed: Optional[float]
) -> Optional[dict]:
    """Observed threshold blocks (93-102% LTHR, >= 6 min or >= 1.5 km) kept distinct from TP setting."""
    if not lthr and not tp_speed:
        return None
    total_s = weighted = 0.0
    sessions = 0
    latest: Optional[date] = None
    for r in runs:
        if r.get("kind") == "race" or is_race_title(str(r.get("title") or "")):
            continue
        blocks = extract_threshold_blocks(coalesce_steady_laps(normalized_laps(r.get("laps"))), lthr, tp_speed)
        if not blocks:
            continue
        sessions += 1
        d = parse_date(r.get("date"))
        if d:
            latest = max(latest, d) if latest else d
        for b in blocks:
            total_s += b["duration_s"]
            weighted += b["speed_ms"] * b["duration_s"]
    observed = (weighted / total_s) if total_s > 0 else None
    diff = (observed / tp_speed - 1.0) if (observed and tp_speed) else None
    return {
        "observed_speed": observed,
        "tp_speed": tp_speed,
        "diff_pct": diff,
        "sessions": sessions,
        "minutes": round(total_s / 60.0),
        "latest": latest.isoformat() if latest else None,
    }


def lthr_evidence(runs: list[dict], lthr: Optional[float]) -> Optional[dict]:
    """Highest average HR over any run lap or structured step >= 20 min (lower bound for LTHR)."""
    if not lthr:
        return None
    best = None
    for r in runs:
        if not is_run(r):
            continue
        for item in [*(r.get("laps") or []), *(r.get("work_intervals") or [])]:
            hr, d = item.get("hr"), item.get("duration_s") or 0
            if hr and d >= LTHR_EVIDENCE_MIN_S and (best is None or hr > best["best_hr"]):
                best = {"best_hr": hr, "duration_s": d, "date": r.get("date"), "title": r.get("title") or ""}
    if best is None:
        return {"lthr": lthr, "best_hr": None, "best_pct": None}
    return {"lthr": lthr, **best, "best_pct": best["best_hr"] / lthr}


def intent_band(pct: Optional[float]) -> Optional[str]:
    if pct is None:
        return None
    return next(name for name, lo, hi in BANDS if lo <= pct < hi)


def _target_slow_end(interval: dict, threshold_speed: Optional[float]) -> Optional[float]:
    lo = (interval.get("target") or {}).get("lo")
    return 1000.0 / threshold_speed / (lo / 100.0) if lo and threshold_speed else None


def _target_fast_end(interval: dict, threshold_speed: Optional[float]) -> Optional[float]:
    hi = (interval.get("target") or {}).get("hi")
    return 1000.0 / threshold_speed / (hi / 100.0) if hi and threshold_speed else None


def workout_calibration(runs: list[dict]) -> dict[str, dict]:
    """Per workout band: sessions, reps, pace hit rate, median %LTHR / decoupling / pace / HR."""
    groups: dict[str, list[tuple[str, dict, Optional[float]]]] = {}
    fast_ends: dict[str, list[float]] = {}
    for r in runs:
        thr_speed = (r.get("thresholds") or {}).get("threshold_speed")
        for iv in r.get("work_intervals") or []:
            target = iv.get("target") or {}
            if (target.get("metric") != "percentOfThresholdPace" or target.get("lo") is None
                    or (iv.get("duration_s") or 0) < MIN_REP_S):
                continue
            band = intent_band((target["lo"] + target["hi"]) / 2)
            if band in WORKOUT_BANDS:
                groups.setdefault(band, []).append((r["workout_id"], iv, _target_slow_end(iv, thr_speed)))
                fast = _target_fast_end(iv, thr_speed)
                if fast:
                    fast_ends.setdefault(band, []).append(fast)
    out = {}
    for band, items in groups.items():
        judged = [(iv, slow) for _, iv, slow in items if iv.get("pace_s") and slow]
        pcts = [iv["pct_lthr"] for _, iv, _ in items if iv.get("pct_lthr")]
        decs = [iv["decoupling"] for _, iv, _ in items if iv.get("decoupling") is not None]
        paces = [iv["pace_s"] for _, iv, _ in items if iv.get("pace_s")]
        hrs = [iv["hr"] for _, iv, _ in items if iv.get("hr")]
        slows = [slow for _, _, slow in items if slow]
        out[band] = {
            "sessions": len({wid for wid, _, _ in items}),
            "reps": len(items),
            "hit_rate": round(sum(iv["pace_s"] <= slow + 0.5 for iv, slow in judged) / len(judged), 2) if judged else None,
            "median_pct_lthr": median(pcts) if pcts else None,
            "median_decoupling": median(decs) if decs else None,
            "median_pace_s": median(paces) if paces else None,
            "median_hr": median(hrs) if hrs else None,
            "target_fast_s": median(fast_ends[band]) if fast_ends.get(band) else None,
            "target_slow_s": median(slows) if slows else None,
        }
    return out


def training_paces(observed_threshold_speed: Optional[float], easy: Optional[dict]) -> list[tuple[str, str]]:
    """Observed pace rows only: Z2 easy IQR, plus threshold-derived rows strictly when threshold blocks exist."""
    rows: list[tuple[str, str]] = []
    if easy:
        rows.append((
            f"Easy (Z2 {int(easy['hr_lo'])}-{int(easy['hr_hi'])} bpm)",
            f"{fmt_pace(easy['fast_s'])[:-3]}–{fmt_pace(easy['slow_s'])}",
        ))
    if observed_threshold_speed:
        rows += [(name, fmt_pace(1000.0 / (observed_threshold_speed * ratio))) for name, ratio in PACE_RATIOS]
    return rows


def _build_paces_note(thr: Optional[dict], eff_start: date, layoff_days: Optional[int]) -> Optional[str]:
    since = eff_start.strftime("%d %b")
    suffix = f" (since {since}, post-{layoff_days}d layoff)" if layoff_days else f" (last {PACING_WEEKS} wk, since {since})"
    if not thr:
        return None
    if thr["observed_speed"]:
        return f"Observed Z2 IQR & {thr['minutes']} min of 93–102% LTHR threshold blocks{suffix}"
    if thr["tp_speed"]:
        return f"TP setting: {fmt_pace(1000.0 / thr['tp_speed'])} — no threshold blocks (93–102% LTHR) observed{suffix}"
    return None


def analyse_pacing(records: list[dict], thresholds: dict, zones: list[dict], today: date) -> dict:
    runs, eff_start, layoff_days = recent_runs(records, today)
    lthr, tp_speed = thresholds.get("lthr"), thresholds.get("threshold_speed")
    model = hr_pace_model(runs, lthr, threshold_speed=tp_speed)
    easy = easy_pace_range(runs, zones, lthr, threshold_speed=tp_speed)
    thr = threshold_estimate(runs, lthr, tp_speed)
    cal = workout_calibration(runs)
    lthr_check = lthr_evidence([r for r in records if is_run(r) and r.get("laps")], lthr)
    return {
        "runs": len(runs),
        "effective_start": eff_start.isoformat(),
        "layoff_days": layoff_days,
        "model": model,
        "easy": easy,
        "discipline": easy_discipline(runs, zones),
        "threshold": thr,
        "lthr_check": lthr_check,
        "calibration": cal,
        "slope_s_per_pct": slope_s_per_pct_lthr(model, lthr),
        "paces": training_paces(thr["observed_speed"] if thr else None, easy),
        "paces_note": _build_paces_note(thr, eff_start, layoff_days),
    }


def _pct(v: Optional[float]) -> str:
    return f"{v * 100:.0f}%" if v is not None else "-"


def _target_range(c: dict) -> str:
    fast, slow = c.get("target_fast_s"), c.get("target_slow_s")
    if fast and slow:
        return f"{fmt_pace(fast)[:-3]}–{fmt_pace(slow)}"
    return fmt_pace(slow or fast) if (slow or fast) else "-"


def format_pacing_tables(p: dict) -> str:
    lines = []
    if p["paces"]:
        lines += [f"**Observed training paces** (since {p['effective_start']}):", "",
                  "| Pace | Observed |", "|---|---|"]
        lines += [f"| {name} | {pace} |" for name, pace in p["paces"]]
        if p.get("paces_note"):
            lines += ["", f"_{p['paces_note']}_"]
    elif p.get("paces_note"):
        lines.append(f"**Observed training paces:** {p['paces_note']}.")
    if p["calibration"]:
        lines += ["", f"**Workout calibration** (structured steps since {p['effective_start']}; target range = median "
                  "target pace range from the threshold in use then; pace hit = share of reps at or faster than "
                  "the slow end of the target):", "",
                  "| Band | Sessions (reps) | Target range | Pace hit | Median pace | Median HR | Median %LTHR "
                  "| Median Pa:Hr |",
                  "|---|---|---|---|---|---|---|---|"]
        for band in WORKOUT_BANDS:
            c = p["calibration"].get(band)
            if not c:
                continue
            dec = f"{c['median_decoupling']:.1f}%" if c["median_decoupling"] is not None else "-"
            pace = fmt_pace(c["median_pace_s"]) if c["median_pace_s"] else "-"
            hr = f"{c['median_hr']:.0f} bpm" if c["median_hr"] else "-"
            lines.append(f"| {band.capitalize()} | {c['sessions']} ({c['reps']}) | {_target_range(c)} "
                         f"| {_pct(c['hit_rate'])} | {pace} | {hr} | {_pct(c['median_pct_lthr'])} | {dec} |")
    return "\n".join(lines)


def format_pacing_details(p: dict) -> str:
    layoff_txt = f" (clipped after {p['layoff_days']}-day layoff)" if p.get("layoff_days") else ""
    lines = [f"Pacing evidence: {p['runs']} runs with laps since {p['effective_start']}{layoff_txt}."]
    m = p.get("model")
    if m:
        slope = p.get("slope_s_per_pct")
        slope_txt = f"; ≈ {slope:+.1f} s/km per +1% LTHR around {fmt_pace(1000.0 / m['my'])}" if slope else ""
        lines.append(f"- HR->pace fit: {m['n']} calm/cool steady laps (R²={m['r_squared']:.2f}), observed HR range "
                     f"{m['hr_min']:.0f}-{m['hr_max']:.0f} bpm{slope_txt}")
    e = p["easy"]
    if e:
        lines.append(
            f"- Easy pace (observed TP zone 2 {int(e['hr_lo'])}-{int(e['hr_hi'])} bpm, "
            f"{e['laps']} steady laps / {e['minutes']} min, calm & non-hot): "
            f"{fmt_pace(e['fast_s'])} to {fmt_pace(e['slow_s'])} (median {fmt_pace(e['median_s'])})"
        )
    else:
        lines.append(f"- Easy pace: fewer than {MIN_EASY_LAPS} calm/cool steady laps inside zone 2")
    d = p["discipline"]
    if d:
        lines.append(f"- Easy-run discipline: {d['runs']} easy runs, {d['above_z2_pct']}% of lap time above zone 2, "
                     f"median avg HR {d['median_pct_lthr']}% LTHR")
    lc = p.get("lthr_check")
    if lc:
        if lc["best_hr"]:
            evidence = (f"best 20+ min effort {lc['best_hr']:.0f} bpm ({lc['best_pct'] * 100:.1f}%), "
                        f"{lc['duration_s'] / 60:.0f} min, {lc['date']} '{lc['title']}'")
        else:
            evidence = "no lap or step of 20+ min with HR"
        lines.append(f"- LTHR check: TP LTHR {lc['lthr']:.0f} bpm; {evidence}")
    t = p["threshold"]
    if t:
        if t["observed_speed"] and t["tp_speed"]:
            pace_diff = t["tp_speed"] / t["observed_speed"] - 1.0
            lines.append(
                f"- Threshold (93-102% LTHR): observed {fmt_pace(1000.0 / t['observed_speed'])} over "
                f"{t['sessions']} sessions / {t['minutes']} min (latest {t['latest']}) vs TP setting "
                f"{fmt_pace(1000.0 / t['tp_speed'])} (pace diff {pace_diff * 100:+.1f}%)"
            )
        elif t["observed_speed"]:
            lines.append(
                f"- Threshold (93-102% LTHR): observed {fmt_pace(1000.0 / t['observed_speed'])} over "
                f"{t['sessions']} sessions / {t['minutes']} min (latest {t['latest']})"
            )
        elif t["tp_speed"]:
            lines.append(
                f"- Threshold (93-102% LTHR): no threshold blocks observed since {p['effective_start']} "
                f"(TP setting {fmt_pace(1000.0 / t['tp_speed'])}, unverified)"
            )
    return "\n".join(lines)
