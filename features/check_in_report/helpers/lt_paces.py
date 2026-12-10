from datetime import date, timedelta
from typing import Optional

from ....shared.hr_pace_fit import LT_FIT_WEEKS, lt_paces


def checkin_lt_paces(
    records: list[dict],
    today: date,
    lthr: Optional[float],
    lt1_hr: Optional[float],
    *,
    threshold_speed: Optional[float] = None,
    layoff_info: Optional[tuple[date, Optional[int]]] = None,
) -> Optional[dict]:
    """Check-in strictly interpolated LT1/LT2: current 4-week window vs previous non-overlapping one.

    Suppresses `prev` when a >= 10-day layoff separates it from the current window, and returns
    None when the current window has no observed LT1 or LT2 fit.
    """
    now = lt_paces(records, today, lthr, lt1_hr, threshold_speed=threshold_speed)
    if now["lt1_pace_s"] is None and now["lt2_pace_s"] is None:
        return None
    prev_end = today - timedelta(weeks=LT_FIT_WEEKS)
    layoff_suppressed = bool(layoff_info and layoff_info[1] and prev_end < layoff_info[0])
    prev = (
        {"lt1_pace_s": None, "lt2_pace_s": None}
        if layoff_suppressed
        else lt_paces(records, prev_end, lthr, lt1_hr, threshold_speed=threshold_speed)
    )
    return {
        "lt1_hr": lt1_hr,
        "lthr": lthr,
        "now": now,
        "prev": prev,
        "layoff_days": layoff_info[1] if layoff_suppressed else None,
    }
