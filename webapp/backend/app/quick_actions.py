"""Validated dashboard quick actions forwarded to the agent as per-turn `temp:` state.

Only these feature buttons send an action; typed chat messages never do, so they keep the agent's
full routing and tool calling. Contract with `coach/coaching/quick_actions.py` is checked in
`tests/test_structure.py`.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from running_coach.shared.dates import monday_of
from running_coach.shared.goal_plan import snap_new_block_start

QUICK_ACTION_STATE_KEY = "temp:quick_action"
# Message part carrying the action (Agent Runtime's /api/run_sse drops state_delta): prefix + JSON.
QUICK_ACTION_PART_PREFIX = "[[running_coach:quick_action]]"
QUICK_ACTION_SKILLS = (
    "check-in-report", "check-in-report:project", "trend-analysis", "year-review", "plan-audit", "workout-analysis",
    "workout-creator", "plan-builder:intake", "plan-builder:apply", "plan-builder:delete",
)

IsoDate = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
MAX_PLAN_WEEKS = 52


class _Action(BaseModel):
    model_config = ConfigDict(extra="forbid")

    def to_state(self) -> dict[str, Any]:
        """`{"skill", "args"}` with only the arguments that were set."""
        args = self.model_dump(exclude={"skill"}, exclude_none=True)
        return {"skill": self.skill, "args": args}  # type: ignore[attr-defined]


class CheckinAction(_Action):
    skill: Literal["check-in-report"]


class ProjectRaceAction(_Action):
    """Internal zero-LLM evidence-based race prediction calculation writing to Firestore."""

    skill: Literal["check-in-report:project"]
    refresh_analysis_cache: Optional[bool] = None


class TrendAction(_Action):
    skill: Literal["trend-analysis"]
    weeks: int = Field(26, ge=6, le=52)


class YearReviewAction(_Action):
    """Internal zero-LLM calendar-year Annual Review calculation writing to Firestore."""

    skill: Literal["year-review"]
    year: Optional[int] = Field(default=None, ge=2000, le=2100)
    force_full: Optional[bool] = None


class AuditAction(_Action):
    skill: Literal["plan-audit"]
    start_date: Optional[IsoDate] = None
    end_date: Optional[IsoDate] = None


class WorkoutAction(_Action):
    skill: Literal["workout-analysis"]
    date_str: Union[Literal["today"], IsoDate] = "today"
    sport: Literal["run", "bike"] = "run"


class ApplyStagedAction(_Action):
    """'Update TrainingPeaks' button: applies the staged workout changes in code (no LLM call)."""

    skill: Literal["workout-creator"]
    staged_id: str = Field(..., pattern=r"^[0-9a-f-]{36}$")


def _validate_plan_window(start_s: str, end_s: str, *, snap_weekend: bool, label: str) -> None:
    try:
        start = date.fromisoformat(start_s)
        end = date.fromisoformat(end_s)
    except ValueError as exc:
        raise ValueError("start_date and end_date must be valid YYYY-MM-DD calendar dates.") from exc
    if end < start:
        raise ValueError("end_date must be on or after start_date.")
    effective_start = snap_new_block_start(start, end) if snap_weekend else start
    n_weeks = (monday_of(end) - monday_of(effective_start)).days // 7 + 1
    if n_weeks > MAX_PLAN_WEEKS:
        raise ValueError(f"{label} cannot exceed {MAX_PLAN_WEEKS} ISO weeks.")


class PlanIntakeAction(_Action):
    """'Build Plan' / 'Update Plan' button: the agent reads plan context in code and stages a draft
    plan directly from the runner's structured brief. Omit both dates to use the next unplanned goal."""

    skill: Literal["plan-builder:intake"]
    start_date: Optional[IsoDate] = None
    end_date: Optional[IsoDate] = None
    mode: Optional[Literal["new", "overhaul"]] = None

    @model_validator(mode="after")
    def _validate_window(self) -> "PlanIntakeAction":
        if (self.start_date is None) != (self.end_date is None):
            raise ValueError("start_date and end_date must be provided together.")
        if self.start_date is None or self.end_date is None:
            if self.mode == "overhaul":
                raise ValueError("start_date and end_date are required when mode is 'overhaul'.")
            return self
        _validate_plan_window(
            self.start_date,
            self.end_date,
            snap_weekend=(self.mode or "new") == "new",
            label="Custom plan window",
        )
        return self


class PlanDeleteAction(_Action):
    """'Preview Deletion' button: stages a zero-LLM preview of uncompleted planned workouts to remove."""

    skill: Literal["plan-builder:delete"]
    start_date: IsoDate
    end_date: IsoDate
    delete_events: bool = False

    @model_validator(mode="after")
    def _validate_window(self) -> "PlanDeleteAction":
        _validate_plan_window(self.start_date, self.end_date, snap_weekend=False, label="Plan window")
        return self


class PlanApplyAction(_Action):
    """One week of the staged plan written to TrainingPeaks in code (silent per-week apply loop, no LLM)."""

    skill: Literal["plan-builder:apply"]
    staged_id: str = Field(..., pattern=r"^[0-9a-f-]{36}$")
    week: int = Field(..., ge=1, le=52)


QuickAction = Annotated[
    Union[CheckinAction, ProjectRaceAction, TrendAction, YearReviewAction, AuditAction, WorkoutAction,
          ApplyStagedAction, PlanIntakeAction, PlanDeleteAction, PlanApplyAction],
    Field(discriminator="skill"),
]
