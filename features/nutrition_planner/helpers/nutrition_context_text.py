"""Formats upcoming training demands with pre-computed fueling ranges and the forecast for nutrition planning."""

import re
from typing import Any, Optional

from ....shared.dates import format_display_date, parse_date
from ....shared.sports import NON_TRAINING_SPORTS
from ....shared.units import as_float

# Fueling rules (also the ranges the nutrition-planner skill cites); Python does the arithmetic.
INTRA_CARBS_G_H = (60, 90)          # during long / hard sessions
INTRA_CARBS_MIN_H = 1.25            # shorter sessions need no carbs during
FLUID_ML_H = (400, 800)
DAILY_CARBS_G_KG = {False: (5, 7), True: (7, 10)}   # by "a day with >= 1 h of training"
HEAVY_DAY_H = 1.0
_WEIGHT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(kg|kgs|lb|lbs|pounds?)?", re.IGNORECASE)


def weight_kg(profile: Optional[dict]) -> Optional[float]:
    """Body weight in kg from the free-text profile field ('72 kg', '160 lb'), or None."""
    m = _WEIGHT_RE.search(str((profile or {}).get("weight") or ""))
    if not m:
        return None
    value = float(m.group(1))
    return round(value * 0.4536, 1) if (m.group(2) or "").lower().startswith(("lb", "pound")) else value


def _hours(w: dict) -> float:
    return as_float(w.get("duration_planned")) or 0.0


def _session_fueling(hours: float) -> str:
    if hours <= 0:
        return ""
    fluid = f"fluid {round(FLUID_ML_H[0] * hours)}-{round(FLUID_ML_H[1] * hours)} ml"
    if hours < INTRA_CARBS_MIN_H:
        return f" | Fuel: no carbs needed during; {fluid}"
    return f" | Fuel: carbs during {round(INTRA_CARBS_G_H[0] * hours)}-{round(INTRA_CARBS_G_H[1] * hours)} g; {fluid}"


def format_nutrition_context_summary(
    upcoming_workouts: list[dict],
    weather_forecast: Optional[str] = None,
    days_forward: int = 3,
    profile: Optional[dict[str, Any]] = None,
) -> str:
    """Formats upcoming training demands, per-session / per-day fueling ranges and the forecast.

    Weight, age and goal are not repeated: they are in RUNNER PROFILE in the coach instruction.
    """
    lines = ["### Athlete Nutrition & Fueling Context (biometrics and goal: see RUNNER PROFILE)\n"]
    lines.append(f"**1. Upcoming Training Sessions (Next {days_forward} Days; fueling ranges pre-computed):**")
    sessions = [w for w in upcoming_workouts or [] if (w.get("sport") or "Run") not in NON_TRAINING_SPORTS]
    kg = weight_kg(profile)
    by_day: dict[str, list[dict]] = {}
    for w in sessions:
        by_day.setdefault(str(parse_date(w.get("date") or w.get("start_time")) or ""), []).append(w)
    for day, day_sessions in by_day.items():
        for w in day_sessions:
            sport = w.get("sport", "Run")
            title = w.get("title") or sport
            date_str = format_display_date(w.get("date") or w.get("start_time"))
            dist = w.get("distance_planned_km") or 0.0
            hours = _hours(w)
            dur_str = f"{round(hours * 60)} min" if hours > 0 else "n/a"
            tss = w.get("tss_planned") or 0
            lines.append(f"- [{sport}] '{title}' on {date_str} | Distance: {dist}km | Duration: {dur_str} "
                         f"| Planned TSS: {tss}{_session_fueling(hours)}")
        if kg:
            lo, hi = DAILY_CARBS_G_KG[sum(_hours(w) for w in day_sessions) >= HEAVY_DAY_H]
            lines.append(f"  - Daily carbs {day}: {round(lo * kg)}-{round(hi * kg)} g ({lo}-{hi} g/kg)")
    if not sessions:
        lines.append(f"No planned sessions in the next {days_forward} days.")
    lines.append("")

    if weather_forecast:
        lines.append(f"**2. Local Climate & Weather Forecast:**\n{weather_forecast}\n")

    return "\n".join(lines)
