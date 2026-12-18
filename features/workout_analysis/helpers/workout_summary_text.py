from typing import Any, Optional

from ....shared.running_dynamics import extract_lap_dynamics
from ....shared.sports import BIKE_SPORTS
from ....shared.units import as_float, pace_seconds, to_km
from ....shared.workout_structure import MIN_WORK_BLOCK_S

# Lap NGP is only shown next to raw pace when they differ by at least this much.
NGP_MIN_DIFF_S = 3.0
# Device laps listed one per row; the rest are summarised in one line (auto-laps of a long run add no signal).
MAX_LAP_ROWS = 12

# "No value" placeholders TrainingPeaks sends instead of a number (e.g. VAM '--').
_PLACEHOLDERS = {"", "-", "--", "n/a", "na", "null", "none"}

_RAW_DYNAMICS_CHANNELS = {
    "GroundContactTime", "ContactTime", "GCT", "StanceTime",
    "GroundContactTimeBalance", "GCTBalance", "ContactTimeBalance", "Balance",
    "VerticalOscillation", "VertOsc",
    "StrideLength", "StepLength",
    "VerticalRatio",
}
ALLOWED_DATA_CHANNELS = {
    "HeartRate", "Pace", "Power", "Cadence", "Speed", "Torque",
    *_RAW_DYNAMICS_CHANNELS,
    "Altitude", "Elevation", "Grade", "VAM",
}


def _clean(value: Any) -> Optional[Any]:
    """Returns the raw value for display, or None when it is missing or a placeholder."""
    if value is None:
        return None
    if isinstance(value, str) and value.strip().lower() in _PLACEHOLDERS:
        return None
    return value


def _get_metric_val(totals: dict, *keys: str) -> Optional[Any]:
    """Extracts a metric value from totals dictionary supporting objects {value, unit} or direct scalars."""
    for k in keys:
        if k in totals:
            val = totals[k]
            if isinstance(val, dict):
                return val.get("value")
            return val
    for k in keys:
        for tk, tv in totals.items():
            if tk.lower() == k.lower():
                if isinstance(tv, dict):
                    return tv.get("value")
                return tv
    return None


def _get_metric_unit(totals: dict, *keys: str) -> Optional[str]:
    """Returns the unit of the first matching {value, unit} totals entry, if any."""
    for k in keys:
        val = totals.get(k)
        if isinstance(val, dict):
            return val.get("unit")
    return None


def _format_pace(pace_val: Any) -> str:
    """Formats pace given in seconds per km (or decimal min per km) into M:SS/km format."""
    secs = pace_seconds(pace_val)
    if secs is None:
        return ""
    total = int(round(secs))
    return f"{total // 60}:{total % 60:02d}/km"


def _format_duration(dur_seconds: Any) -> str:
    """Formats duration seconds into human-readable hours, minutes, and seconds."""
    if dur_seconds is None:
        return ""
    try:
        s_total = float(dur_seconds)
        if s_total <= 0:
            return ""
        hours = int(s_total // 3600)
        rem = s_total % 3600
        mins = int(rem // 60)
        secs = int(round(rem % 60))
        if hours > 0:
            return f"{hours}h {mins:02d}m {secs:02d}s" if secs else f"{hours}h {mins:02d}m"
        return f"{mins}m {secs:02d}s" if secs else f"{mins}m"
    except (ValueError, TypeError):
        return str(dur_seconds)


def format_workout_analysis(
    data: Optional[dict],
    title: Optional[str] = None,
    sport: Optional[str] = None,
    include_laps: bool = True,
    decoupling_override: Optional[str] = None,
    suppress_raw_dynamics: bool = False,
) -> str:
    """Sanitizes and formats raw TrainingPeaks workout analysis directly into a token-efficient text summary.

    decoupling_override: pre-computed windowed Pa:Hr/Pw:Hr line (first minutes and warm-up/cool-down
    excluded). It replaces TP's whole-session values; '' omits them (window too short); None keeps
    TP's values, labelled as whole-session.
    include_laps: False when a structured-execution section already covers the laps.
    """
    if not data or not isinstance(data, dict):
        return "No analysis data returned."

    w_id = data.get("workoutId", "")
    totals = data.get("totals", {})
    channels = data.get("dataChannels", [])
    laps = data.get("lapData", [])

    header_parts = [f"[{w_id}]"]
    if title:
        header_parts.append(title)
    if sport:
        header_parts.append(f"({sport})")
    lines = [f"### Workout Analysis {' '.join(header_parts)}"]

    if totals:
        dist_val = _get_metric_val(totals, "Distance", "distance", "TotalDistance")
        dist_km = to_km(dist_val, _get_metric_unit(totals, "Distance", "distance", "TotalDistance"))
        dist_str = f"Distance: {round(dist_km, 2)}km" if dist_km is not None else ""

        dur_val = _clean(_get_metric_val(totals, "Duration", "duration", "Moving time", "Moving Time", "Elapsed time"))
        dur_str = ""
        if dur_val is not None:
            dur_str = f"Duration: {_format_duration(dur_val)}"

        # Pace: graded (NGP) when available, otherwise the raw average
        ngp_val = _get_metric_val(totals, "NGP", "NormalizedGradedPace")
        avg_pace_val = _get_metric_val(totals, "Pace", "AveragePace")
        if ngp_val:
            pace_str = f"NGP: {_format_pace(ngp_val)}"
        elif avg_pace_val:
            pace_str = f"Avg Pace: {_format_pace(avg_pace_val)}"
        else:
            pace_str = ""

        # Mechanical work (bike power meters)
        energy_val = as_float(_get_metric_val(totals, "Energy", "Work", "TotalWork"))
        energy_str = f"Work: {round(energy_val)}kJ" if energy_val is not None and energy_val > 0 else ""

        rtss = as_float(_get_metric_val(totals, "rTSS", "rTss"))
        tss = as_float(_get_metric_val(totals, "TSS", "tss"))
        hrtss = as_float(_get_metric_val(totals, "hrTSS", "hrTss"))
        tss_parts = []
        if rtss is not None:
            tss_parts.append(f"rTSS: {round(rtss, 1)}")
        if tss is not None and tss != rtss:
            tss_parts.append(f"TSS: {round(tss, 1)}")
        if hrtss is not None:
            tss_parts.append(f"hrTSS: {round(hrtss, 1)}")
        tss_str = " | ".join(tss_parts)

        rif = as_float(_get_metric_val(totals, "rIF", "rIf"))
        if_val = as_float(_get_metric_val(totals, "IF", "intensityFactor"))
        if_str = ""
        if rif is not None:
            if_str = f"rIF: {round(rif, 2)}"
        elif if_val is not None:
            if_str = f"IF: {round(if_val, 2)}"

        np_val = as_float(_get_metric_val(totals, "NP", "NormalizedPower"))
        np_str = f"NP: {round(np_val, 0)}W" if np_val is not None else ""

        # Decoupling & Efficiency
        pahr = _clean(_get_metric_val(totals, "Pa:Hr", "PaHr", "PacePulseDecoupling"))
        pwhr = _clean(_get_metric_val(totals, "Pw:Hr", "PwHr", "PowerPulseDecoupling"))
        ef = _clean(_get_metric_val(totals, "EF", "EfficiencyFactor"))
        decoup_parts = []
        if decoupling_override is not None:
            if decoupling_override:
                decoup_parts.append(decoupling_override)
        else:
            if pahr is not None:
                decoup_parts.append(f"Pa:Hr (whole session, incl. warm-up): {pahr}%")
            if pwhr is not None:
                decoup_parts.append(f"Pw:Hr (whole session, incl. warm-up): {pwhr}%")
        if ef is not None:
            decoup_parts.append(f"EF: {ef}")
        decoup_str = " | ".join(decoup_parts)

        el_gain = _clean(_get_metric_val(totals, "El. Gain", "ElevationGain", "TotalAscent"))
        el_loss = _clean(_get_metric_val(totals, "El. Loss", "ElevationLoss", "TotalDescent"))
        el_str = ""
        if el_gain is not None or el_loss is not None:
            g = f"+{el_gain}m" if el_gain is not None else ""
            l = f"-{el_loss}m" if el_loss is not None else ""
            el_str = f"Elevation: {' / '.join(filter(None, [g, l]))}"

        # Vertical Ascent Rate (VAM) & Average Grade
        vam_val = as_float(_get_metric_val(totals, "VAM", "AverageVam"))
        vam_str = f"VAM: {int(round(vam_val))}m/h" if (vam_val is not None and vam_val > 0) else ""

        grade_val = as_float(_get_metric_val(totals, "Grade", "AverageGrade"))
        grade_str = f"Grade: {round(grade_val, 1)}%" if (grade_val is not None and grade_val != 0) else ""

        summary_parts = [p for p in [dist_str, dur_str, pace_str, tss_str, if_str, np_str, energy_str, decoup_str, el_str, vam_str, grade_str] if p]
        if summary_parts:
            lines.append("Totals: " + " | ".join(summary_parts))

    if isinstance(channels, list) and channels:
        ch_items = []
        redundant = {"Elevation", "Altitude", "Pace", "Speed"} if totals else set()
        allowed_ch = (
            (ALLOWED_DATA_CHANNELS - _RAW_DYNAMICS_CHANNELS - {"Cadence"} - redundant)
            if suppress_raw_dynamics
            else (ALLOWED_DATA_CHANNELS - redundant)
        )
        for ch in channels:
            if isinstance(ch, dict) and ch.get("identifier") in allowed_ch:
                name = ch.get("name") or ch.get("identifier")
                unit = ch.get("unit", "")
                avg_val = _clean(ch.get("average"))
                min_val = _clean(ch.get("min"))
                max_val = _clean(ch.get("max"))
                if avg_val is not None:
                    if name == "Power" and unit == "watts":
                        unit = "W"
                    elif name == "Pace" and unit == "min/km":
                        avg_val_str = _format_pace(avg_val)
                        ch_items.append(f"{name}: Avg {avg_val_str}")
                        continue
                    elif name in ("Elevation", "Altitude") and unit == "m":
                        range_str = f" (Min {min_val}m, Max {max_val}m)" if (min_val is not None and max_val is not None) else ""
                        ch_items.append(f"Elevation: Avg {avg_val}m{range_str}")
                        continue

                    max_str = f" (Max {max_val}{unit})" if max_val is not None else ""
                    ch_items.append(f"{name}: Avg {avg_val}{unit}{max_str}")
        if ch_items:
            lines.append("Channels: " + " | ".join(ch_items))

    if include_laps and isinstance(laps, list) and laps:
        lines.extend(_format_laps_table(laps, is_bike=(sport or "").strip().lower() in BIKE_SPORTS))

    return "\n".join(lines)


def _format_laps_table(laps: list[Any], *, is_bike: bool) -> list[str]:
    """Formats unaligned device laps as a compact Markdown table, omitting empty columns and short-lap decoupling."""
    rows: list[dict[str, Any]] = []
    saw_pa_hr = False
    saw_pw_hr = False
    for idx, lap in enumerate(laps, start=1):
        if not isinstance(lap, dict):
            continue
        raw_label = str(lap.get("Name") or lap.get("lapNumber") or lap.get("lapIndex") or idx).strip()
        label = raw_label[4:].strip() if raw_label.lower().startswith("lap ") else raw_label

        dur_s = as_float(lap.get("TotalTimerTime", lap.get("TotalMovingTime", lap.get("TotalElapsedTime", lap.get("duration_seconds", lap.get("duration", 0))))))
        dur_str = f"{round(dur_s / 60.0, 1)}m" if dur_s else ""

        lap_km = to_km(lap.get("TotalDistance", lap.get("distance_km", lap.get("Distance", lap.get("distance")))))
        dist_str = f"{round(lap_km, 2)}km" if lap_km else ""

        raw_s = pace_seconds(lap.get("AveragePace"))
        ngp_s = pace_seconds(lap.get("NormalizedGradedPace"))
        pace_str = ""
        if raw_s is not None:
            pace_str = _format_pace(raw_s).removesuffix("/km")
            if ngp_s is not None and abs(raw_s - ngp_s) >= NGP_MIN_DIFF_S:
                pace_str += f" (NGP {_format_pace(ngp_s).removesuffix('/km')})"
        elif ngp_s is not None:
            pace_str = f"NGP {_format_pace(ngp_s).removesuffix('/km')}"

        ascent = lap.get("TotalAscent")
        descent = lap.get("TotalDescent")
        ascent_n = as_float(ascent) or 0.0
        descent_n = as_float(descent) or 0.0
        elev_str = f"+{ascent if ascent_n else 0}/-{descent if descent_n else 0}m" if (ascent_n > 0 or descent_n > 0) else ""

        lap_grade = lap.get("AverageGrade")
        lap_grade_n = as_float(lap_grade)
        grade_str = f"{lap_grade}%" if (lap_grade_n is not None and lap_grade_n != 0) else ""

        lap_vam = as_float(lap.get("AverageVam"))
        vam_str = f"{int(round(lap_vam))}" if (lap_vam is not None and lap_vam >= 50) else ""

        avg_hr = _clean(lap.get("AverageHeartRate"))
        max_hr = _clean(lap.get("MaximumHeartRate"))
        hr_str = f"{avg_hr}/{max_hr}" if (avg_hr and max_hr) else f"{avg_hr}" if avg_hr else ""

        pwr = _clean(lap.get("AveragePower")) or _clean(lap.get("NormalizedPower"))
        pwr_str = f"{pwr}" if pwr else ""

        cad = _clean(lap.get("AverageCadence"))
        cad_str = f"{cad}" if cad else ""

        decoup_str = ""
        if dur_s is not None and dur_s >= MIN_WORK_BLOCK_S:
            pw_hr = _clean(lap.get("PowerPulseDecoupling"))
            pa_hr = _clean(lap.get("PacePulseDecoupling"))
            if is_bike and pw_hr is not None:
                decoup_str, saw_pw_hr = f"{pw_hr}%", True
            elif pa_hr is not None:
                decoup_str, saw_pa_hr = f"{pa_hr}%", True
            elif pw_hr is not None:
                decoup_str, saw_pw_hr = f"{pw_hr}%", True

        lap_dyn = {} if is_bike else extract_lap_dynamics(lap)
        gct_str = f"{lap_dyn['gct_ms']:.0f}ms" if lap_dyn.get("gct_ms") is not None else ""
        bal_str = f"{lap_dyn['gct_balance']:.1f}%" if lap_dyn.get("gct_balance") is not None else ""
        stride_str = f"{lap_dyn['stride_m']:.2f}m" if lap_dyn.get("stride_m") is not None else ""
        vr_str = f"{lap_dyn['vert_ratio_pct']:.1f}%" if lap_dyn.get("vert_ratio_pct") is not None else ""
        has_rd = bool(gct_str or bal_str or stride_str or vr_str)

        rows.append({
            "lap": label,
            "dist": dist_str,
            "dur": dur_str,
            "pace": pace_str,
            "elev": elev_str,
            "grade": grade_str,
            "vam": vam_str,
            "hr": hr_str,
            "pwr": pwr_str,
            "cad": cad_str,
            "sl": stride_str,
            "gct": gct_str,
            "vr": vr_str,
            "bal": bal_str,
            "has_rd": has_rd,
            "decoup": decoup_str,
            "_raw": (lap_km or 0.0, dur_s or 0.0, as_float(avg_hr)),
        })

    if not rows:
        return []
    rows, rest = rows[:MAX_LAP_ROWS], rows[MAX_LAP_ROWS:]

    show_rd = not is_bike and any(r["has_rd"] for r in rows)
    show_bal = show_rd and any(r["bal"] for r in rows)
    for r in rows:
        if show_rd and r["has_rd"]:
            parts = [r["cad"] or "-", r["sl"] or "-", r["gct"] or "-", r["vr"] or "-"]
            if show_bal:
                parts.append(r["bal"] or "-")
            r["form"] = "·".join(parts)
        else:
            r["form"] = r["cad"]

    form_header = (
        "Form (Cad · SL · GCT · VR · Bal)" if show_bal
        else "Form (Cad · SL · GCT · VR)" if show_rd
        else ("Cad (rpm)" if is_bike else "Cad (spm)")
    )
    decoup_header = "Pw:Hr" if (saw_pw_hr and not saw_pa_hr) else "Pa:Hr"
    candidates = [
        ("dist", "Dist"),
        ("dur", "Dur"),
        ("pace", "Pace (/km)"),
        ("elev", "Elev"),
        ("grade", "Grade"),
        ("vam", "VAM (m/h)"),
        ("hr", "HR (bpm)"),
        ("pwr", "Pwr (W)"),
        ("form", form_header),
        ("decoup", decoup_header),
    ]
    cols = [("lap", "Lap"), *((key, header) for key, header in candidates if any(r[key] for r in rows))]
    out = [
        "Laps Breakdown:",
        "| " + " | ".join(header for _, header in cols) + " |",
        "|" + "|".join("---" for _ in cols) + "|",
    ]
    for r in rows:
        out.append("| " + " | ".join(r[key] or "-" for key, _ in cols) + " |")
    if rest:
        out.append(_rest_of_laps_line([r["_raw"] for r in rest]))
    return out


def _rest_of_laps_line(raw: list[tuple[float, float, Optional[float]]]) -> str:
    """'+18 more laps: 18.0 km in 1h 30m (avg 5:00/km, avg HR 151)' for the laps beyond MAX_LAP_ROWS."""
    km, secs = sum(r[0] for r in raw), sum(r[1] for r in raw)
    hr_weight = sum(r[1] for r in raw if r[2])
    avg_hr = sum(r[2] * r[1] for r in raw if r[2]) / hr_weight if hr_weight else None
    parts = [p for p in (
        _format_pace(secs / km) if km and secs else "",
        f"HR {round(avg_hr)}" if avg_hr else "",
    ) if p]
    totals = " in ".join(p for p in (f"{km:.1f} km" if km else "", _format_duration(secs)) if p)
    detail = f" (avg {', avg '.join(parts)})" if parts else ""
    return f"+{len(raw)} more laps: {totals}{detail}"
