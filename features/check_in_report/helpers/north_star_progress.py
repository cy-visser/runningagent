from typing import Any, Optional

from ....shared.goal_plan import north_star

GOAL_PLAN_POINTER = (
    "- Goal-plan table (sub goals and saved race results): see GOAL PLAN in your instructions; "
    "it is not repeated here."
)


def north_star_progress(profile: dict, race_projection: Optional[dict], today_date: Any) -> str:
    """'North Star Progress' check-in section (goal plans only; no cross-distance Riegel conversion)."""
    if not north_star(profile):
        return ""
    return f"### North Star Progress\n{GOAL_PLAN_POINTER}"
