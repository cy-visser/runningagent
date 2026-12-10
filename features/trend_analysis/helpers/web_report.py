from __future__ import annotations

from datetime import date
from typing import Any, Optional

from ....shared.web_report_payload import (
    REPORT_DATA_VERSION,
    iso_or_none as _iso,
    round_or_none as _opt_round,
)

TREND_REPORT_STATE_KEY = "trend_report_data"


def _build_dynamics_payload(dynamics: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not dynamics:
        return None
    bands = [
        {
            "band": b["band"],
            "minutes": int(b.get("minutes") or 0),
            "pace_s": _opt_round(b.get("pace_s"), 1) or 0.0,
            "cadence": _opt_round(b.get("cadence"), 1),
            "stride_m": _opt_round(b.get("stride_m"), 3),
            "gct_ms": _opt_round(b.get("gct_ms"), 1),
            "vert_osc_cm": _opt_round(b.get("vert_osc_cm"), 2),
            "vert_ratio_pct": _opt_round(b.get("vert_ratio_pct"), 2),
        }
        for b in (dynamics.get("bands") or [])
    ]
    ref_pace_s = _opt_round(dynamics.get("ref_pace_s"), 1)
    sm = dynamics.get("speed_modulation")
    fade = dynamics.get("late_fade")
    if ref_pace_s is None and not bands and not fade:
        return None
    return {
        "ref_pace_s": ref_pace_s,
        "bands": bands,
        "speed_modulation": sm,
        "late_fade": fade,
    }


def trend_report_data(
    start: date,
    today: date,
    rows: Optional[list[dict[str, Any]]],
    progress: Optional[list[dict[str, Any]]],
    levels: Optional[list[dict[str, Any]]],
    outlook: Optional[dict[str, Any]],
    key_run_label: Optional[str] = None,
    goal_progress: Optional[dict[str, Any]] = None,
    paces: Optional[list[tuple[str, str]]] = None,
    paces_note: Optional[str] = None,
    progress_basis: Optional[dict[str, Any]] = None,
    dynamics: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Structured long-horizon trend payload (`trend_report_data`) stored in session state."""
    gp = goal_progress or {}
    weeks_payload = [
        {
            "week": _iso(r.get("week")),
            "complete": bool(r.get("complete")),
            "is_layoff": bool(r.get("is_layoff")),
            "km": _opt_round(r.get("km"), 1) or 0.0,
            "tss": _opt_round(r.get("tss"), 1) or 0.0,
            "runs": int(r.get("runs") or 0),
            "quality": int(r.get("quality") or 0),
            "long_km": _opt_round(r.get("long_km"), 1) or 0.0,
            "ctl": _opt_round(r.get("ctl"), 1),
            "tsb": _opt_round(r.get("tsb"), 1),
            "hrv": _opt_round(r.get("hrv"), 1),
            "hrv_delta_pct": _opt_round(r.get("hrv_delta_pct"), 1),
            "rhr": _opt_round(r.get("rhr"), 1),
            "rhr_delta": _opt_round(r.get("rhr_delta"), 1),
            "sleep_h": _opt_round(r.get("sleep_h"), 2),
            "aerobic_ef": _opt_round(r.get("aerobic_ef"), 3),
            "ef_confounded": bool(r.get("ef_confounded")),
            "ef_confound_reason": r.get("ef_confound_reason"),
            "lt1_pace_s": _opt_round(r.get("lt1_pace_s"), 0),
            "lt2_pace_s": _opt_round(r.get("lt2_pace_s"), 0),
            "key_decoupling": _opt_round(r.get("key_decoupling"), 1),
            "rd_gct_ms": _opt_round(r.get("rd_gct_ms"), 1),
            "rd_vert_ratio_pct": _opt_round(r.get("rd_vert_ratio_pct"), 2),
            "rd_vert_osc_cm": _opt_round(r.get("rd_vert_osc_cm"), 2),
            "rd_cadence": _opt_round(r.get("rd_cadence"), 1),
            "rd_stride_m": _opt_round(r.get("rd_stride_m"), 3),
            "rd_fade_runs": int(r.get("rd_fade_runs") or 0),
            "rd_fade_checked": int(r.get("rd_fade_checked") or 0),
        }
        for r in (rows or [])
    ]

    progress_payload = [
        {
            "label": p.get("label"),
            "first": p.get("first"),
            "latest": p.get("latest"),
            "best": p.get("best"),
            "change": p.get("change"),
            "arrow": p.get("arrow"),
            "higher_is_better": bool(p.get("higher_is_better")),
        }
        for p in (progress or [])
    ]

    levels_payload = [
        {
            "level": int(lv.get("level") or 0),
            "weeks": int(lv.get("weeks") or 0),
            "streak": int(lv.get("streak") or 0),
            "tolerated_share": _opt_round(lv.get("tolerated_share"), 2) or 0.0,
            "hrv_delta_pct": _opt_round(lv.get("hrv_delta_pct"), 1),
            "rhr_delta": _opt_round(lv.get("rhr_delta"), 1),
            "rpe": _opt_round(lv.get("rpe"), 1),
            "proven": bool(lv.get("proven")),
        }
        for lv in (levels or [])
    ]

    out_raw = outlook or {}
    outlook_payload = {
        "proven_km": int(out_raw["proven_km"]) if out_raw.get("proven_km") is not None else None,
        "max_km": _opt_round(out_raw.get("max_km"), 1) or 0.0,
        "current_km": _opt_round(out_raw.get("current_km"), 1) or 0.0,
        "targets": [
            {
                "target": int(t.get("target") or 0),
                "status": t.get("status"),
                "gap_km": _opt_round(t.get("gap_km"), 1) or 0.0,
            }
            for t in (out_raw.get("targets") or [])
        ],
    }

    return {
        "version": REPORT_DATA_VERSION,
        "window": {"start": _iso(start), "end": _iso(today)},
        "weeks": weeks_payload,
        "progress": progress_payload,
        "progress_basis": progress_basis,
        "levels": levels_payload,
        "outlook": outlook_payload,
        "key_run_label": key_run_label,
        "goal": gp.get("goal"),
        "north_star": gp.get("north_star"),
        "paces": [{"name": name, "pace": pace} for name, pace in (paces or [])],
        "paces_note": paces_note,
        "dynamics": _build_dynamics_payload(dynamics),
    }
