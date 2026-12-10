"""Goal race distance, target finish time, and signed gap formatting helpers."""

from typing import Optional

from .goal_distance import DISTANCE_PROFILES, parse_target_time_minutes, resolve_goal_distance
from .units import format_seconds_hms


def goal_km(goal_text: Optional[str]) -> Optional[float]:
    """Race distance in km for a goal string ('Sub-21 5K' -> 5.0), or None."""
    label = resolve_goal_distance(goal_text)
    return DISTANCE_PROFILES[label]["km"] if label in DISTANCE_PROFILES else None


def goal_target_s(goal_text: Optional[str]) -> Optional[float]:
    """Target finish time in seconds from a goal string, or None."""
    minutes = parse_target_time_minutes(goal_text)
    return minutes * 60.0 if minutes else None


def format_gap(delta_s: Optional[float]) -> str:
    """'+6:30 slower' / '-1:05 faster' / 'on target' for an estimate-minus-target delta."""
    if delta_s is None:
        return "-"
    if abs(delta_s) < 1:
        return "on target"
    sign, word = ("+", "slower") if delta_s > 0 else ("-", "faster")
    return f"{sign}{format_seconds_hms(abs(delta_s))} {word}"
