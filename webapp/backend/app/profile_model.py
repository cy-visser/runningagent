"""Pydantic models and deterministic update rules for runner profiles."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from running_coach.shared.dates import parse_date
from running_coach.shared.goal_distance import resolve_goal_distance as resolve_web_goal_distance
from running_coach.shared.goal_plan import (
    KIND_SUB_GOAL,
    active_race_goal,
    all_future_goals_planned,
    blocks,
    goal_key,
    is_plan,
    next_unplanned_goal,
    normalize_timeline,
    north_star,
    planned_goals,
)
from running_coach.shared.race_time import parse_race_time

TimeOfDay = Literal["morning", "afternoon", "evening"]
# Legacy profile fields deleted on every save.
LEGACY_PROFILE_FIELDS = ("cross_training_strength", "taper_weeks")


def _parse_iso_date(raw: Optional[str], field_label: str) -> date:
    if not raw or not str(raw).strip():
        raise ValueError(f"{field_label} is required (YYYY-MM-DD).")
    text = str(raw).strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field_label} must be an ISO date (YYYY-MM-DD), got {raw!r}.") from exc


def _opt_str(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    clean = value.strip()
    return clean if clean else None


class SubGoalInput(BaseModel):
    goal: str = Field(..., min_length=2, max_length=120)
    race_name: Optional[str] = Field(default=None, max_length=160)
    start_date: str
    race_date: str
    planned: bool = False

    @model_validator(mode="after")
    def _validate_dates(self) -> "SubGoalInput":
        self.goal = self.goal.strip()
        self.race_name = _opt_str(self.race_name)
        s = _parse_iso_date(self.start_date, "Sub-goal start_date")
        r = _parse_iso_date(self.race_date, "Sub-goal race_date")
        if s > r:
            raise ValueError(f"Sub-goal '{self.goal}' start_date ({s}) cannot be after race_date ({r}).")
        self.start_date = s.isoformat()
        self.race_date = r.isoformat()
        return self


class NorthStarInput(BaseModel):
    goal: str = Field(..., min_length=2, max_length=120)
    race_name: Optional[str] = Field(default=None, max_length=160)
    start_date: Optional[str] = None
    race_date: str
    planned: bool = False

    @model_validator(mode="after")
    def _validate_dates(self) -> "NorthStarInput":
        self.goal = self.goal.strip()
        self.race_name = _opt_str(self.race_name)
        r = _parse_iso_date(self.race_date, "North-star race_date")
        self.race_date = r.isoformat()
        if self.start_date and self.start_date.strip():
            s = _parse_iso_date(self.start_date, "North-star start_date")
            if s > r:
                raise ValueError("North-star start_date cannot be after race_date.")
            self.start_date = s.isoformat()
        else:
            self.start_date = None
        return self


class PersonalRecordInput(BaseModel):
    time: Optional[str] = Field(default=None, max_length=12)
    date: Optional[str] = None
    time_s: Optional[int] = None

    @model_validator(mode="after")
    def _validate_record(self) -> "PersonalRecordInput":
        self.time = _opt_str(self.time)
        self.date = _opt_str(self.date)
        if not self.time:
            if self.date:
                raise ValueError("A personal record date requires a time.")
            self.time_s = None
            return self
        self.time, self.time_s = parse_race_time(self.time)
        if self.date:
            d = _parse_iso_date(self.date, "Personal record date")
            if d > date.today():
                raise ValueError(f"Personal record date {d} cannot be in the future.")
            self.date = d.isoformat()
        return self


class PersonalRecordsInput(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    five_k: Optional[PersonalRecordInput] = Field(default=None, alias="5k")
    ten_k: Optional[PersonalRecordInput] = Field(default=None, alias="10k")
    ten_mile: Optional[PersonalRecordInput] = Field(default=None, alias="10_mile")
    half_marathon: Optional[PersonalRecordInput] = None
    marathon: Optional[PersonalRecordInput] = None

    def to_doc(self) -> Optional[dict[str, Any]]:
        """Firestore shape `{"5k": {time, time_s, date} | None, ...}`; None when every record is empty."""
        doc: dict[str, Any] = {}
        for name, field in type(self).model_fields.items():
            rec = getattr(self, name)
            doc[field.alias or name] = (
                {"time": rec.time, "time_s": rec.time_s, "date": rec.date} if rec and rec.time else None
            )
        return doc if any(doc.values()) else None


class ShoeRotationInput(BaseModel):
    easy: Optional[str] = Field(default=None, max_length=120)
    tempo: Optional[str] = Field(default=None, max_length=120)
    interval: Optional[str] = Field(default=None, max_length=120)
    long_run: Optional[str] = Field(default=None, max_length=120)
    race: Optional[str] = Field(default=None, max_length=120)

    def to_doc(self) -> Optional[dict[str, Optional[str]]]:
        """Firestore shape `{slot: str | None}`; None when every slot is empty."""
        doc = {name: _opt_str(getattr(self, name)) for name in type(self).model_fields}
        return doc if any(doc.values()) else None


class ProfileUpdatePayload(BaseModel):
    age: Optional[str] = Field(default=None, max_length=40)
    height: Optional[str] = Field(default=None, max_length=40)
    weight: Optional[str] = Field(default=None, max_length=40)
    location: Optional[str] = Field(default=None, max_length=120)
    goal_type: Literal["single", "plan", "none"]
    training_goal: Optional[str] = Field(default=None, max_length=160)
    timeline: Optional[str] = None
    planned: bool = False  # single goal: its training plan is already in TrainingPeaks
    north_star: Optional[NorthStarInput] = None
    sub_goals: list[SubGoalInput] = Field(default_factory=list)
    personal_records: Optional[PersonalRecordsInput] = None
    injuries: Optional[str] = Field(default=None, max_length=800)
    run_time_of_day: Optional[TimeOfDay] = None
    strength_time_of_day: Optional[TimeOfDay] = None
    shoe_rotation: Optional[ShoeRotationInput] = None

    @model_validator(mode="after")
    def _validate_goal_mode(self) -> "ProfileUpdatePayload":
        for attr in ("age", "height", "weight", "location", "injuries"):
            setattr(self, attr, _opt_str(getattr(self, attr)))

        if self.goal_type == "none":
            self.training_goal = None
            self.timeline = None
            self.planned = False
            self.north_star = None
            self.sub_goals = []
        elif self.goal_type == "single":
            self.training_goal = _opt_str(self.training_goal)
            if not self.training_goal:
                raise ValueError("training_goal is required for a single goal.")
            tl = _parse_iso_date(self.timeline, "Goal timeline")
            self.timeline = tl.isoformat()
            self.north_star = None
            self.sub_goals = []
        else:
            if self.north_star is None:
                raise ValueError("north_star is required for a goal plan.")
            if not self.sub_goals:
                raise ValueError("At least one sub-goal is required for a goal plan.")
            ns_race = date.fromisoformat(self.north_star.race_date)
            for sg in self.sub_goals:
                if date.fromisoformat(sg.race_date) >= ns_race:
                    raise ValueError(
                        f"Sub-goal '{sg.goal}' ({sg.race_date}) must finish before the north-star race ({ns_race})."
                    )
            self.training_goal = None
            self.timeline = None
        return self


def _sub_goal_key(goal: Optional[str], race_date: Optional[str]) -> tuple[str, str]:
    return ((goal or "").strip().lower(), (race_date or "").strip()[:10])


def apply_profile_edit(
    existing: dict[str, Any],
    edit: ProfileUpdatePayload,
    today_iso: Optional[str] = None,
) -> tuple[dict[str, Any], list[str]]:
    """Computes `(updates, deleted_fields)` for a profile edit without touching name or email.

    - Name (`firstname`, `lastname`) and `email` are immutable.
    - Saved `sub_goals[i].result` entries survive goal-plan edits when `(goal, race_date)` matches.
    - Changing `location` deletes `latitude` and `longitude` so the agent re-geocodes.
    - Changing a single goal's target or date updates `goal_set_date` to `today_iso`.
    """
    today_str = today_iso or date.today().isoformat()
    delete_fields: list[str] = []
    if "onboarding_pending" in existing:
        delete_fields.append("onboarding_pending")
    delete_fields.extend(f for f in LEGACY_PROFILE_FIELDS if f in existing)

    old_loc = str(existing.get("location") or "").strip()
    new_loc = edit.location or ""
    if old_loc.lower() != new_loc.lower():
        for coord in ("latitude", "longitude"):
            if coord in existing:
                delete_fields.append(coord)

    updates: dict[str, Any] = {
        "age": edit.age,
        "height": edit.height,
        "weight": edit.weight,
        "location": new_loc,
        "personal_records": edit.personal_records.to_doc() if edit.personal_records else None,
        "injuries": edit.injuries,
        "run_time_of_day": edit.run_time_of_day,
        "strength_time_of_day": edit.strength_time_of_day,
        "shoe_rotation": edit.shoe_rotation.to_doc() if edit.shoe_rotation else None,
        "goal_type": edit.goal_type,
    }

    if edit.goal_type == "none":
        updates["training_goal"] = None
        updates["timeline"] = None
        for cleared in ("north_star", "sub_goals", "planned", "goal_set_date"):
            if cleared in existing:
                delete_fields.append(cleared)
    elif edit.goal_type == "single":
        goal_changed = (
            existing.get("goal_type") != "single"
            or (existing.get("training_goal") or "").strip() != (edit.training_goal or "").strip()
            or (existing.get("timeline") or "").strip()[:10] != (edit.timeline or "").strip()[:10]
        )
        updates["training_goal"] = edit.training_goal
        updates["timeline"] = edit.timeline
        updates["planned"] = edit.planned
        if goal_changed or not existing.get("goal_set_date"):
            updates["goal_set_date"] = today_str
        for plan_key in ("north_star", "sub_goals"):
            if plan_key in existing:
                delete_fields.append(plan_key)
    else:
        assert edit.north_star is not None
        saved_results = {
            _sub_goal_key(s.get("goal"), s.get("race_date")): s.get("result")
            for s in (existing.get("sub_goals") or [])
            if isinstance(s, dict) and s.get("result")
        }
        sorted_sub_goals = sorted(edit.sub_goals, key=lambda s: s.race_date)
        sub_goal_docs = [
            {
                "goal": sg.goal,
                "race_name": sg.race_name,
                "start_date": sg.start_date,
                "race_date": sg.race_date,
                "result": saved_results.get(_sub_goal_key(sg.goal, sg.race_date)),
                "planned": sg.planned,
            }
            for sg in sorted_sub_goals
        ]
        updates["north_star"] = {
            "goal": edit.north_star.goal,
            "race_name": edit.north_star.race_name,
            "start_date": edit.north_star.start_date,
            "race_date": edit.north_star.race_date,
            "planned": edit.north_star.planned,
        }
        updates["sub_goals"] = sub_goal_docs
        updates["training_goal"] = None
        updates["timeline"] = None
        if "planned" in existing:
            delete_fields.append("planned")
        if not existing.get("goal_set_date"):
            updates["goal_set_date"] = today_str

    return updates, delete_fields


def profile_state_for(profile: Optional[dict[str, Any]]) -> Literal["none", "needs_onboarding", "ready"]:
    if not profile:
        return "none"
    if profile.get("onboarding_pending"):
        return "needs_onboarding"
    if profile.get("goal_type") == "none":
        return "ready"
    has_single = bool(profile.get("training_goal") or profile.get("timeline"))
    has_plan = bool((profile.get("north_star") or {}).get("goal"))
    return "ready" if (has_single or has_plan) else "needs_onboarding"


def resolve_active_race_goal(
    profile: Optional[dict[str, Any]],
    today: Optional[date] = None,
) -> dict[str, Any]:
    """Resolves the active goal/sub-goal and cache `goal_key` using `running_coach.shared.goal_plan`."""
    ref = today or date.today()
    if not profile or profile.get("goal_type") == "none":
        return {"status": "no_goal", "goal_key": "none::", "active_goal": None, "north_star": None}

    goal, label, status = active_race_goal(profile, ref)
    kind = goal["kind"]
    clean_goal = str(goal.get("training_goal") or "").strip()
    norm_race = normalize_timeline(goal.get("timeline")) or ""
    g_key = goal_key(goal)
    r_day = parse_date(goal.get("timeline"))
    start_raw = (profile.get("north_star") or {}).get("start_date") if kind == "north_star" else goal.get("goal_set_date")
    s_day = parse_date(start_raw)
    step = total_subs = None
    ns_summary = None
    if is_plan(profile) and isinstance(profile.get("north_star"), dict):
        subs = [b for b in blocks(profile) if b["kind"] == KIND_SUB_GOAL]
        total_subs = len(subs) or None
        if kind == KIND_SUB_GOAL:
            step = next((i + 1 for i, b in enumerate(subs) if b["index"] == goal.get("index")), None)
        ns = north_star(profile)
        if ns:
            ns_summary = {"goal": ns["training_goal"], "race_name": ns["race_name"], "race_date": ns["timeline"]}

    if status == "no_goal":
        return {"status": "no_goal", "goal_key": g_key, "active_goal": None, "north_star": ns_summary}

    active_payload = {
        "kind": kind,
        "training_goal": clean_goal or None,
        "race_name": goal.get("race_name") if kind != "single" else None,
        "race_date": norm_race or None,
        "start_date": s_day.isoformat() if s_day else (str(start_raw or "").strip() or None),
        "goal_label": label,
        "planned": bool(goal.get("planned")),
        "before_start": bool(s_day and ref < s_day),
        "weeks_remaining": round(max(0.0, (r_day - ref).days / 7.0), 1) if r_day else None,
        "sub_goal_step": step,
        "sub_goal_total": total_subs,
    }
    return {"status": status, "goal_key": g_key, "active_goal": active_payload, "north_star": ns_summary}


def summarize_profile(profile: Optional[dict[str, Any]], today: Optional[date] = None) -> Optional[dict[str, Any]]:
    """Compact summary for dashboard chips and header greeting."""
    if not profile:
        return None
    ref = today or date.today()
    fn = str(profile.get("firstname") or "").strip()
    ln = str(profile.get("lastname") or "").strip()
    if profile.get("goal_type") == "none":
        goal_type: Literal["single", "plan", "none"] = "none"
    elif profile.get("goal_type") == "plan" and isinstance(profile.get("north_star"), dict):
        goal_type = "plan"
    else:
        goal_type = "single"

    resolved = resolve_active_race_goal(profile, ref)
    active = resolved["active_goal"] or {}
    nxt = next_unplanned_goal(profile, ref)
    next_unplanned = (
        {
            "goal": nxt.get("training_goal"),
            "race_name": nxt.get("race_name"),
            "kind": nxt.get("kind"),
            "window_start": nxt["window_start"].isoformat(),
            "window_end": nxt["window_end"].isoformat(),
        }
        if nxt
        else None
    )

    planned = [
        {
            "goal": g.get("training_goal"),
            "race_name": g.get("race_name"),
            "kind": g.get("kind"),
            "block_start": g["block_start"].isoformat() if g.get("block_start") else None,
            "window_start": g["window_start"].isoformat(),
            "window_end": g["window_end"].isoformat(),
            "is_active": bool(g["is_active"]),
        }
        for g in planned_goals(profile, ref)
    ]

    return {
        "firstname": fn,
        "lastname": ln,
        "full_name": f"{fn} {ln}".strip(),
        "location": profile.get("location"),
        "goal_type": goal_type,
        "active_goal": active.get("training_goal"),
        "active_goal_kind": active.get("kind"),
        "active_goal_planned": bool(active.get("planned")),
        "has_active_race_goal": resolved["status"] == "ok",
        "active_race_name": active.get("race_name"),
        "active_start_date": active.get("start_date"),
        "active_date": active.get("race_date"),
        "weeks_remaining": active.get("weeks_remaining"),
        "north_star": resolved["north_star"],
        "next_unplanned_goal": next_unplanned,
        "planned_goals": planned,
        "all_goals_planned": all_goals_planned(profile, ref),
    }


def all_goals_planned(profile: Optional[dict[str, Any]], today: Optional[date] = None) -> bool:
    """At least one goal races today or later and every such goal is planned."""
    return all_future_goals_planned(profile, today or date.today())
