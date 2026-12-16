from typing import Optional

from ....shared.athlete_settings import sport_family
from ....shared.running_dynamics import extract_session_dynamics, has_running_dynamics
from ....shared.units import fmt_clock, fmt_pace
from ....shared.workout_structure import (
    COOLDOWN_INTENSITY,
    REST_INTENSITY,
    WARMUP_INTENSITY,
    Alignment,
    ExecutedStep,
    PlannedStep,
    align_laps,
    decoupling_label,
    flatten_structure,
    is_short_step,
    lap_km,
    lap_time,
    work_block_decouplings,
)


def _fmt_length(step: PlannedStep) -> str:
    if step.open_duration:
        return "open (lap button)"
    if step.length_m is not None:
        return f"{step.length_m / 1000:.2f} km" if step.length_m >= 1000 else f"{int(step.length_m)} m"
    if step.length_s is not None:
        return f"{int(step.length_s)}s" if step.length_s < 60 else fmt_clock(step.length_s)
    return "-"


def _fmt_planned_length(ex: ExecutedStep) -> str:
    planned = _fmt_length(ex.step)
    if not is_short_step(ex):
        return planned
    if ex.step.length_m is not None and ex.dist_km is not None:
        done = f"{ex.dist_km:.2f} km" if ex.dist_km >= 1.0 else f"{round(ex.dist_km * 1000)} m"
    else:
        done = f"{int(round(ex.dur_s))}s" if ex.dur_s < 60 else fmt_clock(ex.dur_s)
    return f"{planned} ({done} done)"


def target_range(step: PlannedStep, metric: Optional[str], thr: dict) -> Optional[tuple[str, float, float]]:
    """(kind, low, high) in real units: kind 'pace' (s/km, low=fast), 'hr' (bpm) or 'power' (W)."""
    lo, hi = step.target_lo, step.target_hi
    if lo is None or hi is None:
        return None
    metric = metric or ""
    if metric == "percentOfThresholdPace" and thr.get("threshold_speed"):
        thr_pace = 1000.0 / thr["threshold_speed"]
        return ("pace", round(thr_pace / (hi / 100.0)), round(thr_pace / (lo / 100.0)))
    if metric == "percentOfThresholdHr" and thr.get("lthr"):
        return ("hr", round(thr["lthr"] * lo / 100.0), round(thr["lthr"] * hi / 100.0))
    if metric == "percentOfFtp" and thr.get("ftp"):
        return ("power", round(thr["ftp"] * lo / 100.0), round(thr["ftp"] * hi / 100.0))
    return None


def format_target(step: PlannedStep, metric: Optional[str], thr: dict) -> str:
    rng = target_range(step, metric, thr)
    if rng:
        kind, lo, hi = rng
        if kind == "pace":
            return f"{fmt_clock(lo)}–{fmt_pace(hi)}"
        return f"{int(lo)}–{int(hi)} {'bpm' if kind == 'hr' else 'W'}"
    if step.target_lo is None:
        return "no target"
    label = {"percentOfThresholdPace": "% thr pace", "percentOfThresholdHr": "% LTHR",
             "percentOfFtp": "% FTP"}.get(metric or "", f"% ({metric})")
    return f"{step.target_lo:g}–{step.target_hi:g}{label}"


def target_delta(ex: ExecutedStep, metric: Optional[str], thr: dict) -> Optional[tuple[float, str]]:
    """(signed distance to the nearest target edge, unit); 0 inside the range; None when unknown.

    Pace: negative = faster than the range. HR / power: negative = below the range.
    """
    rng = target_range(ex.step, metric, thr)
    if not rng:
        return None
    kind, lo, hi = rng
    actual, unit = {"pace": (ex.pace_s, "s/km"), "hr": (ex.hr_avg, "bpm")}.get(kind, (ex.power, "W"))
    if actual is None:
        return None
    if actual < lo:
        return actual - lo, unit
    if actual > hi:
        return actual - hi, unit
    return 0.0, unit


def format_target_delta(delta: Optional[tuple[float, str]]) -> str:
    """'0' inside the range, '-4 s/km' / '+6 bpm' / '-12 W' outside it, '' when unknown."""
    if delta is None:
        return ""
    value, unit = delta
    return "0" if round(value) == 0 else f"{round(value):+d} {unit}"


def _block_intensity(steps: list[ExecutedStep]) -> float:
    pairs = [((e.step.target_lo + e.step.target_hi) / 2, e.dur_s) for e in steps
             if e.step.target_lo is not None and e.step.target_hi is not None and e.dur_s > 0]
    total = sum(w for _, w in pairs)
    return sum(v * w for v, w in pairs) / total if total else 0.0


def _step_label(step: PlannedStep) -> str:
    if step.block_reps > 1:
        return f"{step.name} {step.rep}/{step.block_reps}"
    return step.name


def _is_short_stride_step(step: PlannedStep) -> bool:
    if step.open_duration or "stride" not in (step.name or "").lower():
        return False
    if step.length_s is not None and step.length_s <= 45:
        return True
    if step.length_m is not None and step.length_m <= 200:
        return True
    return False


def _collapsible_stride_blocks(blocks: dict[int, list[ExecutedStep]], is_bike: bool) -> set[int]:
    """Repeated short-stride blocks safe to summarize only in `Repeated blocks:` (when a main work block exists)."""
    if is_bike:
        return set()
    non_active = (WARMUP_INTENSITY, COOLDOWN_INTENSITY, REST_INTENSITY)
    has_warmup = any(e.step.intensity == WARMUP_INTENSITY for execs in blocks.values() for e in execs)
    has_main_work = any(
        e.step.intensity not in non_active
        and "stride" not in (e.step.name or "").lower()
        and (e.step.block_reps >= 2 or has_warmup or (e.step.target_hi is not None and e.step.target_hi >= 88))
        for execs in blocks.values()
        for e in execs
    )
    if not has_main_work:
        return set()
    collapsed: set[int] = set()
    for block_id, execs in blocks.items():
        if execs[0].step.block_reps < 2 or any(is_short_step(e) for e in execs):
            continue
        active = [e for e in execs if e.step.intensity not in non_active]
        if active and all(_is_short_stride_step(e.step) for e in active):
            collapsed.add(block_id)
    return collapsed


def _block_title(execs: list[ExecutedStep]) -> str:
    """Human-readable set description (e.g. '3× 2.00 km Hard / 2:30 Easy') with no internal B1/B2/B3 index."""
    seen: dict[int, PlannedStep] = {}
    for e in execs:
        seen.setdefault(e.step.pos, e.step)
    parts = [f"{_fmt_length(s)} {s.name}".strip() for s in seen.values()]
    reps = f"{execs[0].step.block_reps}× " if execs[0].step.block_reps > 1 else ""
    return f"{reps}{' / '.join(parts)}"


def format_planned_structure(steps: list[PlannedStep], metric: Optional[str], thr: dict) -> str:
    """Plan-only view (laps could not be aligned)."""
    lines, seen = [], set()
    for s in steps:
        if (s.block, s.pos) in seen:
            continue
        seen.add((s.block, s.pos))
        reps = f"{s.block_reps}× " if s.block_reps > 1 else ""
        lines.append(f"- {reps}{s.name} {_fmt_length(s)} @ {format_target(s, metric, thr)}")
    return "\n".join(lines)


def format_structured_execution(
    structured_workout: dict,
    laps: Optional[list[dict]],
    thr: dict,
    series: Optional[list[dict]],
    sport: Optional[str],
    alignment: Optional[Alignment] = None,
) -> str:
    """Planned-vs-executed section for a TP structured workout."""
    metric = structured_workout.get("primaryIntensityMetric")
    steps = flatten_structure(structured_workout)
    if not steps:
        return ""
    is_bike = sport_family(sport) == "bike"
    thr_bits = []
    if thr.get("threshold_speed") and not is_bike:
        thr_bits.append(f"threshold pace {fmt_pace(1000 / thr['threshold_speed'])}")
    if thr.get("lthr"):
        thr_bits.append(f"LTHR {int(thr['lthr'])} bpm")
    if thr.get("ftp") and is_bike:
        thr_bits.append(f"FTP {int(thr['ftp'])} W")
    header = "### Planned structure & execution" + (f" ({', '.join(thr_bits)})" if thr_bits else "")

    if alignment is None:
        alignment = align_laps(steps, laps or [])
    if alignment is None:
        return (f"{header}\nDevice laps do not line up with the planned steps; planned structure:\n"
                f"{format_planned_structure(steps, metric, thr)}")

    step_dyns = [None if is_bike else extract_session_dynamics(None, e.laps) for e in alignment.steps]
    show_rd = not is_bike and any(has_running_dynamics(d) for d in step_dyns)
    actual_col = "Power (W)" if is_bike else "Pace (/km)"
    mech_col = "Form (Cad/SL/GCT/VR)" if show_rd else "Cad"
    delta_unit = {
        "percentOfThresholdPace": "s/km",
        "percentOfThresholdHr": "bpm",
        "percentOfFtp": "W",
    }.get(metric or "")
    delta_col = f"Δ ({delta_unit})" if delta_unit else "Δ vs target"
    blocks: dict[int, list[ExecutedStep]] = {}
    for e in alignment.steps:
        blocks.setdefault(e.step.block, []).append(e)
    collapsed_blocks = _collapsible_stride_blocks(blocks, is_bike)

    lines = [header, f"|Step|Target|{actual_col}|HR|{mech_col}|{delta_col}|", "|---|---|---|---|---|---|"]
    seen_targets: set[tuple[int, int]] = set()
    for e, dyn in zip(alignment.steps, step_dyns):
        if e.step.block in collapsed_blocks:
            continue
        key = (e.step.block, e.step.pos)
        if e.step.block_reps > 1 and e.step.rep > 1 and key in seen_targets and not is_short_step(e):
            tgt_cell = "″"
        else:
            seen_targets.add(key)
            planned_s = _fmt_planned_length(e)
            tgt_raw = format_target(e.step, metric, thr)
            tgt_clean = tgt_raw.removesuffix("/km") if not is_bike else tgt_raw
            tgt_cell = f"{planned_s} @ {tgt_clean}" if tgt_clean != "no target" else planned_s

        actual = f"{round(e.power)}" if is_bike and e.power else fmt_pace(e.pace_s).removesuffix("/km")
        hr = f"{round(e.hr_avg)}/{round(e.hr_max)}" if e.hr_avg and e.hr_max else (f"{round(e.hr_avg)}" if e.hr_avg else "-")
        d = dyn or {}
        cad_v = d.get("cadence") or e.cadence
        cad_s = f"{round(cad_v)}" if cad_v else "-"
        is_non_work = (
            e.step.intensity in (WARMUP_INTENSITY, COOLDOWN_INTENSITY, REST_INTENSITY)
            or "stride" in (e.step.name or "").lower()
        )
        if show_rd and not is_non_work and has_running_dynamics(d):
            sl_s = f"{d['stride_m']:.2f}" if d.get("stride_m") else "-"
            gct_s = f"{round(d['gct_ms'])}" if d.get("gct_ms") else "-"
            vr_s = f"{d['vert_ratio_pct']:.1f}" if d.get("vert_ratio_pct") else "-"
            mech = f"{cad_s}/{sl_s}/{gct_s}/{vr_s}"
        else:
            mech = cad_s

        raw_delta = target_delta(e, metric, thr)
        if raw_delta is None:
            delta_s = ""
        elif round(raw_delta[0]) == 0:
            delta_s = "0"
        elif delta_unit and raw_delta[1] == delta_unit:
            delta_s = f"{round(raw_delta[0]):+d}"
        else:
            delta_s = f"{round(raw_delta[0]):+d} {raw_delta[1]}"
        lines.append(f"|{_step_label(e.step)}|{tgt_cell}|{actual}|{hr}|{mech}|{delta_s}|")
    for lap in alignment.extra_laps:
        lines.append(f"Extra lap (not in plan): {lap.get('Name') or 'lap'} {fmt_clock(lap_time(lap))}, {lap_km(lap):.2f} km")

    # Repeated blocks: compact rep-to-rep spread, HR drift, target hit rate, and mechanical drift.
    dyn_by_step = {id(e): d for e, d in zip(alignment.steps, step_dyns)}
    rep_lines = []
    for block_id, execs in blocks.items():
        if execs[0].step.block_reps < 2:
            continue
        is_collapsed = block_id in collapsed_blocks
        positions: dict[int, list[ExecutedStep]] = {}
        for e in execs:
            positions.setdefault(e.step.pos, []).append(e)
        summaries = []
        for p in positions.values():
            parts = []
            if is_collapsed and p[0].step.intensity not in (WARMUP_INTENSITY, COOLDOWN_INTENSITY, REST_INTENSITY):
                tgt_raw = format_target(p[0].step, metric, thr)
                if tgt_raw != "no target":
                    parts.append(f"target {tgt_raw}")
            if is_bike:
                vals = [e.power for e in p if e.power]
                if vals:
                    parts.append(f"spread {round(max(vals) - min(vals))} W")
            else:
                vals = [e.pace_s for e in p if e.pace_s]
                if vals:
                    if is_collapsed and p[0].step.intensity not in (WARMUP_INTENSITY, COOLDOWN_INTENSITY, REST_INTENSITY):
                        lo_p, hi_p = min(vals), max(vals)
                        actual_rng = fmt_pace(lo_p) if round(lo_p) == round(hi_p) else f"{fmt_clock(lo_p)}–{fmt_pace(hi_p)}"
                        parts.append(f"actual {actual_rng}")
                    parts.append(f"spread {round(max(vals) - min(vals))}s")
            hrs = [e.hr_avg for e in p if e.hr_avg]
            if len(hrs) >= 2:
                parts.append(f"HR {round(hrs[0])}→{round(hrs[-1])} ({round(hrs[-1] - hrs[0]):+d} bpm)")
            if show_rd:
                gcts = [dyn_by_step[id(e)]["gct_ms"] for e in p if (dyn_by_step[id(e)] or {}).get("gct_ms")]
                vrs = [dyn_by_step[id(e)]["vert_ratio_pct"] for e in p if (dyn_by_step[id(e)] or {}).get("vert_ratio_pct")]
                cads = [dyn_by_step[id(e)]["cadence"] for e in p if (dyn_by_step[id(e)] or {}).get("cadence")]
                if len(gcts) >= 2:
                    parts.append(f"GCT {round(gcts[0])}→{round(gcts[-1])}ms ({round(gcts[-1] - gcts[0]):+d})")
                if len(vrs) >= 2:
                    parts.append(f"VR {vrs[0]:.1f}→{vrs[-1]:.1f}%")
                if len(cads) >= 2 and abs(cads[-1] - cads[0]) >= 2:
                    parts.append(f"Cad {round(cads[0])}→{round(cads[-1])}")
            deltas = [target_delta(e, metric, thr) for e in p]
            if any(d is not None for d in deltas):
                inside = sum(1 for d in deltas if d is not None and round(d[0]) == 0)
                parts.append(f"{inside}/{len(p)} in target")
            if parts:
                summaries.append(f"{p[0].step.name}: {', '.join(parts)}")
        if summaries:
            rep_lines.append(f"- {_block_title(execs)} -> " + " | ".join(summaries))
    if rep_lines:
        lines += ["", "**Repeated blocks:**", *rep_lines]

    # Per-block decoupling for work blocks >= MIN_WORK_BLOCK_S (excl. warmup/cooldown/rest/strides).
    block_rows = work_block_decouplings(series, alignment, sport)
    if block_rows and (len(blocks) > 1 or len(block_rows) > 1):
        key_block = max(block_rows, key=lambda r: _block_intensity(r.steps)).block if len(block_rows) > 1 else None
        lines += ["", "**Decoupling per work block** (EF first vs second half):"]
        for row in block_rows:
            key = " [highest target intensity]" if row.block == key_block else ""
            lines.append(
                f"- {_block_title(row.steps)}: {decoupling_label(sport, row.t0, row.t1, row.source)}: {row.value}%{key}"
            )
    return "\n".join(lines)
