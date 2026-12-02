"""Behavioural test for profile edit validation, saved result preservation, and coordinate invalidation."""

from __future__ import annotations

from pydantic import ValidationError
import pytest

from app.profile_model import ProfileUpdatePayload, apply_profile_edit


def test_profile_single_goal_edit_plan_result_preservation_and_ordering_validation():
    # Single-goal change sets goal_set_date and clears cached coords on location change
    existing_single = {
        "firstname": "Cyrille",
        "lastname": "Visser",
        "email": "cyrille@cyvisser.altostrat.com",
        "location": "Utrecht",
        "latitude": 52.09,
        "longitude": 5.12,
        "goal_type": "single",
        "training_goal": "Sub-3:30 Marathon",
        "timeline": "2026-11-01",
        "goal_set_date": "2026-06-01",
    }
    single_payload = ProfileUpdatePayload(
        location="Amsterdam",
        goal_type="single",
        training_goal="Sub-3:20 Marathon",
        timeline="2027-04-11",
        shoe_rotation={"easy": "Superblast 2"},
    )
    updates, deleted = apply_profile_edit(existing_single, single_payload, today_iso="2026-11-05")
    assert "firstname" not in updates and "email" not in updates
    assert updates["goal_set_date"] == "2026-11-05"
    assert set(deleted) == {"latitude", "longitude"}

    # Plan edit preserves sub-goal results and sorts sub-goals chronologically
    saved_res = {"time": "20:42", "time_s": 1242}
    existing_plan = {
        "firstname": "Cyrille",
        "lastname": "Visser",
        "email": "cyrille@cyvisser.altostrat.com",
        "goal_type": "plan",
        "sub_goals": [{"goal": "Sub-21 5K", "race_date": "2027-02-07", "result": saved_res}],
    }
    plan_payload = ProfileUpdatePayload(
        goal_type="plan",
        north_star={"goal": "Sub-3:15 Marathon", "race_name": "London", "race_date": "2028-04-23"},
        sub_goals=[
            {"goal": "Sub-43 10K", "start_date": "2027-02-15", "race_date": "2027-05-02"},
            {"goal": "Sub-21 5K", "start_date": "2026-11-30", "race_date": "2027-02-07"},
        ],
    )
    plan_updates, _ = apply_profile_edit(existing_plan, plan_payload, today_iso="2026-11-05")
    assert [s["goal"] for s in plan_updates["sub_goals"]] == ["Sub-21 5K", "Sub-43 10K"]
    assert plan_updates["sub_goals"][0]["result"] == saved_res
    assert plan_updates["sub_goals"][1]["result"] is None

    # Rejects sub-goal scheduled after north-star race date
    with pytest.raises(ValidationError):
        ProfileUpdatePayload(
            goal_type="plan",
            north_star={"goal": "Sub-3:15 Marathon", "race_date": "2027-04-01"},
            sub_goals=[{"goal": "Sub-21 5K", "start_date": "2027-03-01", "race_date": "2027-05-01"}],
        )


def test_profile_edit_round_trips_planned_flags():
    existing = {"goal_type": "plan", "north_star": {"goal": "Sub-3:15", "race_date": "2028-04-23"},
                "sub_goals": [{"goal": "Sub-43 10K", "race_date": "2027-02-14", "result": None}], "planned": True}
    payload = ProfileUpdatePayload(
        goal_type="plan",
        north_star={"goal": "Sub-3:15", "race_date": "2028-04-23", "planned": True},
        sub_goals=[{"goal": "Sub-43 10K", "start_date": "2026-11-16", "race_date": "2027-02-14", "planned": True},
                   {"goal": "Sub-1:30 HM", "start_date": "2027-03-01", "race_date": "2027-05-02"}],
    )
    updates, deleted = apply_profile_edit(existing, payload, today_iso="2026-11-11")
    assert [s["planned"] for s in updates["sub_goals"]] == [True, False]
    assert updates["north_star"]["planned"] is True
    assert "planned" in deleted  # a stale single-goal flag is removed when switching to a plan

    single = ProfileUpdatePayload(goal_type="single", training_goal="Sub-3:20", timeline="2027-04-11", planned=True)
    updates, _ = apply_profile_edit({"goal_type": "single"}, single, today_iso="2026-11-11")
    assert updates["planned"] is True


def test_profile_edit_saves_training_times_and_deletes_legacy_fields():
    existing = {"goal_type": "single", "training_goal": "Sub-3:20", "timeline": "2027-04-11",
                "cross_training_strength": "2x cycling + 1x strength", "taper_weeks": 2.0}
    payload = ProfileUpdatePayload(goal_type="single", training_goal="Sub-3:20", timeline="2027-04-11",
                                   run_time_of_day="morning", strength_time_of_day="evening")
    updates, deleted = apply_profile_edit(existing, payload, today_iso="2026-11-11")
    assert (updates["run_time_of_day"], updates["strength_time_of_day"]) == ("morning", "evening")
    assert {"cross_training_strength", "taper_weeks"} <= set(deleted)
    assert "cross_training_strength" not in updates and "taper_weeks" not in updates

    _, clean = apply_profile_edit({"goal_type": "single"}, payload, today_iso="2026-11-11")
    assert "cross_training_strength" not in clean and "taper_weeks" not in clean

    # Legacy taper_weeks inside north_star / sub_goals or extra incoming JSON keys are scrubbed on save
    plan_payload = ProfileUpdatePayload.model_validate({
        "goal_type": "plan",
        "taper_weeks": 2.0,
        "north_star": {"goal": "Sub-3:15 Marathon", "race_date": "2028-04-23", "taper_weeks": 3.0},
        "sub_goals": [{"goal": "Sub-21 5K", "start_date": "2026-11-30", "race_date": "2027-02-07", "taper_weeks": 1.0}],
    })
    plan_updates, plan_deleted = apply_profile_edit({"goal_type": "plan", "taper_weeks": 2.0}, plan_payload, today_iso="2026-11-11")
    assert "taper_weeks" in plan_deleted and "taper_weeks" not in plan_updates
    assert "taper_weeks" not in plan_updates["north_star"]
    assert "taper_weeks" not in plan_updates["sub_goals"][0]

    with pytest.raises(ValidationError):
        ProfileUpdatePayload(goal_type="single", training_goal="Sub-3:20", timeline="2027-04-11",
                             run_time_of_day="noon")


def test_profile_store_hides_internal_coordinates():
    import asyncio
    from app.profiles import INTERNAL_PROFILE_FIELDS, ProfileStore

    assert INTERNAL_PROFILE_FIELDS == ("latitude", "longitude")
    store = ProfileStore(settings=None, client=object())  # type: ignore[arg-type]

    async def find_by_email(email: str):
        return "cyrille_visser", {
            "firstname": "Cyrille",
            "lastname": "Visser",
            "email": email,
            "location": "Amsterdam",
            "latitude": 52.37,
            "longitude": 4.89,
            "goal_type": "single",
            "training_goal": "Sub-3:20 Marathon",
        }

    store.find_by_email = find_by_email  # type: ignore[method-assign]
    _, clean = asyncio.run(store.get_clean_profile("cyrille@example.com"))
    assert "latitude" not in clean and "longitude" not in clean
    assert clean["training_goal"] == "Sub-3:20 Marathon"


def test_summarize_profile_exposes_active_start_date_for_planned_blocks():
    from datetime import date
    from app.profile_model import summarize_profile

    summary = summarize_profile(
        {
            "firstname": "Cyrille",
            "lastname": "Visser",
            "goal_type": "plan",
            "north_star": {"goal": "Sub-3:20 Marathon", "race_date": "2028-04-23", "planned": False},
            "sub_goals": [
                {
                    "goal": "Sub-21 5K",
                    "race_name": "5k Twiskemolenloop",
                    "start_date": "2026-11-30",
                    "race_date": "2027-02-07",
                    "planned": True,
                }
            ],
        },
        today=date(2026, 12, 2),
    )
    assert summary is not None
    assert summary["active_goal"] == "Sub-21 5K"
    assert summary["active_goal_planned"] is True
    assert summary["active_start_date"] == "2026-11-30"
    assert summary["active_date"] == "2027-02-07"
