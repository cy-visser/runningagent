"""Behavioural test for planned / unplanned goals: which goal Build Plan targets, the coach's profile block,
automatic marking when a plan is fully applied, and re-onboarding."""

import asyncio
import copy
from datetime import date

from running_coach.coach.coaching.goal_plan_summary import format_goal_plan
from running_coach.coach.coaching.instruction import build_profile_context
from running_coach.coach.onboarding import profile_creation
from running_coach.features.plan_builder.apply_training_plan_tool import apply_training_plan
from running_coach.features.plan_builder.stage_training_plan_tool import stage_training_plan
from running_coach.shared.goal_plan import (
    all_future_goals_planned,
    next_unplanned_goal,
    planned_goals,
    planned_update,
)
from running_coach.tests.fakes import PLAN_PROFILE, SINGLE_PROFILE

TODAY = date(2026, 10, 27)  # a Tuesday; the 5K sub goal (2026-10-20) is past


def _plan(**planned) -> dict:
    """PLAN_PROFILE with planned flags: sub0 / sub1 / ns."""
    p = copy.deepcopy(PLAN_PROFILE)
    for i in (0, 1):
        p["sub_goals"][i]["planned"] = planned.get(f"sub{i}", False)
    p["north_star"]["planned"] = planned.get("ns", False)
    return p


def test_next_unplanned_goal_skips_past_and_planned_goals_with_its_block_window():
    nxt = next_unplanned_goal(_plan(), TODAY)                       # 5K is past -> the 10K, own start ahead
    assert (nxt["training_goal"], nxt["window_start"], nxt["window_end"]) == (
        "Sub-43 10K", date(2026, 11, 16), date(2027, 2, 14))
    nxt = next_unplanned_goal(_plan(sub1=True), TODAY)              # 10K planned -> north star after the 10K race
    assert (nxt["training_goal"], nxt["window_start"], nxt["window_end"]) == (
        "Sub-3:15 Marathon", date(2027, 2, 15), date(2028, 4, 16))
    assert next_unplanned_goal(_plan(sub1=True, ns=True), TODAY) is None

    # The block already started (own start in the past): next Monday.
    late = next_unplanned_goal(_plan(), date(2026, 12, 2))
    assert late["window_start"] == date(2026, 12, 7)

    single = next_unplanned_goal(SINGLE_PROFILE, TODAY)             # goal_set_date is past -> next Monday
    assert (single["window_start"], single["window_end"]) == (date(2026, 11, 2), date(2026, 12, 6))
    assert next_unplanned_goal({**SINGLE_PROFILE, "planned": True}, TODAY) is None

    # A future block configured with a Sunday 1st-of-the-month start (2027-08-01) snaps to Monday 2027-08-02.
    aug_sun = {**SINGLE_PROFILE, "goal_set_date": "2027-08-01", "timeline": "2027-10-31"}
    assert (next_unplanned_goal(aug_sun, TODAY)["window_start"], next_unplanned_goal(aug_sun, TODAY)["window_end"]) == (
        date(2027, 8, 2), date(2027, 10, 31)
    )


def test_all_future_goals_planned_needs_at_least_one_future_goal():
    assert not all_future_goals_planned(_plan(sub1=True), TODAY)
    assert all_future_goals_planned(_plan(sub1=True, ns=True), TODAY)   # the past 5K does not count
    assert all_future_goals_planned({**SINGLE_PROFILE, "planned": True}, TODAY)
    assert not all_future_goals_planned({**SINGLE_PROFILE, "planned": True}, date(2027, 1, 1))  # race passed
    assert not all_future_goals_planned({}, TODAY)


def test_planned_update_marks_goals_racing_inside_the_window():
    update = planned_update(_plan(), date(2026, 11, 16), date(2027, 2, 14))
    assert [s.get("planned") for s in update["sub_goals"]] == [False, True] and "north_star" not in update
    both = planned_update(_plan(), date(2026, 11, 16), date(2028, 4, 30))
    assert both["sub_goals"][1]["planned"] and both["north_star"]["planned"]
    assert planned_update(_plan(sub1=True), date(2026, 11, 16), date(2027, 2, 14)) is None  # nothing changes
    assert planned_update(SINGLE_PROFILE, date(2026, 11, 2), date(2026, 12, 6)) == {"planned": True}
    assert planned_update(SINGLE_PROFILE, date(2026, 11, 2), date(2026, 11, 30)) is None

    # planned=False clears only currently-planned goals racing in [start, end] (keeping the goal itself).
    unmark = planned_update(_plan(sub1=True, ns=True), date(2026, 12, 1), date(2027, 2, 14), planned=False)
    assert [s["planned"] for s in unmark["sub_goals"]] == [False, False] and "north_star" not in unmark
    assert planned_update(_plan(sub1=False), date(2026, 12, 1), date(2027, 2, 14), planned=False) is None
    assert planned_update({**SINGLE_PROFILE, "planned": True}, date(2026, 11, 2), date(2026, 12, 6), planned=False) == {
        "planned": False
    }
    assert planned_update(SINGLE_PROFILE, date(2026, 11, 2), date(2026, 12, 6), planned=False) is None


def test_planned_goals_clamps_active_block_without_weekend_snap_and_handles_missing_start():
    # Past 5K (sub0) is ignored; sub1 (2026-11-16..2027-02-14) is in progress on Sat 2026-12-05 -> clamped to Sat (no snap).
    sat = date(2026, 12, 5)
    got = planned_goals(_plan(sub0=True, sub1=True, ns=True), sat)
    assert [(g["training_goal"], g["block_start"], g["window_start"], g["window_end"], g["is_active"]) for g in got] == [
        ("Sub-43 10K", date(2026, 11, 16), sat, date(2027, 2, 14), True),
        ("Sub-3:15 Marathon", date(2027, 2, 15), date(2027, 2, 15), date(2028, 4, 16), False),
    ]
    # Single planned goal without goal_set_date starts at today and is active.
    no_start = {**SINGLE_PROFILE, "goal_set_date": None, "planned": True}
    sg = planned_goals(no_start, TODAY)
    assert len(sg) == 1 and (sg[0]["block_start"], sg[0]["window_start"], sg[0]["is_active"]) == (None, TODAY, True)
    assert planned_goals(SINGLE_PROFILE, TODAY) == []


def test_profile_block_and_goal_plan_table_show_the_planning_status():
    block = build_profile_context(_plan(), TODAY)
    assert "- Sub-43 10K (Winter 10K): 2026-11-16..2027-02-14 (16w) | next, NEXT UNPLANNED GOAL" in block
    plan_sub1 = format_goal_plan(_plan(sub1=True), TODAY)
    assert "- Sub-43 10K (Winter 10K): 2026-11-16..2027-02-14 (16w) | next, planned" in plan_sub1
    assert "->" not in plan_sub1
    assert "NEXT UNPLANNED GOAL (window 2027-02-15..2028-04-16)" in plan_sub1
    done = build_profile_context(_plan(sub1=True, ns=True), TODAY)
    assert "ALL GOALS ARE PLANNED" in done and "NEXT UNPLANNED GOAL" not in done
    assert "(Timeline: 2026-12-06; planned)" in build_profile_context({**SINGLE_PROFILE, "planned": True}, TODAY)


def test_later_planned_blocks_collapse_in_goal_plan():
    multi = copy.deepcopy(PLAN_PROFILE)
    multi["sub_goals"].extend([
        {"goal": "Sub-1:32 HM", "start_date": "2027-03-01", "race_date": "2027-05-16", "planned": True},
        {"goal": "Sub-59:30 10M", "start_date": "2027-06-01", "race_date": "2027-09-19", "planned": True},
    ])
    multi["sub_goals"][1]["planned"] = True
    rendered = format_goal_plan(multi, TODAY)
    assert "- Later planned blocks: Sub-1:32 HM (2027-03-01..2027-05-16) · Sub-59:30 10M (2027-06-01..2027-09-19)" in rendered


def test_fully_applying_a_plan_marks_the_goals_it_covers_as_planned(runner):
    ctx = runner.ctx()
    plan = {"start_date": "2027-01-25", "weeks": [
        {"week": n, "phase": "taper", "days": {"Tue": "E 8", "Sun": "L 14"}} for n in (1, 2, 3)]}
    staged_id = __import__("json").loads(asyncio.run(stage_training_plan(ctx, plan)))["staged_id"]
    for week in (1, 2):
        asyncio.run(apply_training_plan(ctx, staged_id, week))
    assert not runner.profiles["alex_runner"]["sub_goals"][1].get("planned")   # not done yet
    asyncio.run(apply_training_plan(ctx, staged_id, 3))                           # last week: 25 Jan -> 14 Feb
    assert ctx.state["applied_training_plan"]["done"]
    assert runner.profiles["alex_runner"]["sub_goals"][1]["planned"] is True   # the 10K races on 14 Feb
    assert not runner.profiles["alex_runner"]["north_star"].get("planned")
    assert ctx.state["user_profile"]["sub_goals"][1]["planned"] is True


def test_custom_bridge_and_midweek_start_do_not_mark_surrounding_goals_planned(runner):
    # Mid-week start (Thu 2027-02-11) after an earlier-in-the-same-ISO-week race (Tue 2027-02-09) must NOT mark it.
    profile = copy.deepcopy(PLAN_PROFILE)
    profile["sub_goals"] = [
        {"goal": "Sub-43 10K", "race_name": "Winter 10K", "start_date": "2026-11-16", "race_date": "2027-02-09", "planned": False},
        {"goal": "Sub-1:35 Half Marathon", "race_name": "Summer HM", "start_date": "2027-03-29", "race_date": "2027-06-12", "planned": False},
        {"goal": "Sub-1:34 Half Marathon", "race_name": "Autumn HM", "start_date": "2027-08-02", "race_date": "2027-10-31", "planned": False},
    ]
    runner.profiles["alex_runner"] = copy.deepcopy(profile)
    ctx = runner.ctx(profile=copy.deepcopy(profile))
    mid_plan = {
        "start_date": "2027-02-11",
        "end_date": "2027-02-14",
        "weeks": [{"week": 1, "phase": "recovery", "days": {"Thu": "R 5", "Sun": "E 8"}}],
    }
    mid_id = __import__("json").loads(asyncio.run(stage_training_plan(ctx, mid_plan)))["staged_id"]
    asyncio.run(apply_training_plan(ctx, mid_id, 1))
    assert ctx.state["applied_training_plan"]["done"]
    assert runner.profiles["alex_runner"]["sub_goals"][0]["planned"] is False

    # Bridge block strictly between Summer HM (2027-06-12) and Autumn HM (2027-08-02..2027-10-31).
    bridge_plan = {
        "start_date": "2027-06-14",
        "end_date": "2027-06-27",
        "weeks": [
            {"week": 1, "phase": "post-race recovery", "days": {"Wed": "R 5", "Sat": "E 8"}},
            {"week": 2, "phase": "base", "days": {"Tue": "E 8", "Sun": "L 14"}},
        ],
    }
    bridge_id = __import__("json").loads(asyncio.run(stage_training_plan(ctx, bridge_plan)))["staged_id"]
    asyncio.run(apply_training_plan(ctx, bridge_id, 1))
    asyncio.run(apply_training_plan(ctx, bridge_id, 2))
    assert ctx.state["applied_training_plan"]["done"]
    assert [s["planned"] for s in runner.profiles["alex_runner"]["sub_goals"]] == [False, False, False]
    assert not runner.profiles["alex_runner"]["north_star"].get("planned")


def test_re_onboarding_keeps_planned_flags_of_unchanged_goals():
    merged = profile_creation.merge_profile_data(
        answers={
            "goal_type": "plan",
            "north_star_goal": "Sub-3:15 Marathon",
            "north_star_race_date": "2028-04-16",
            "sub_goals": [
                {"goal": "Sub-43 10K", "start_date": "2026-11-16", "race_date": "2027-02-14"},
                {"goal": "Sub-1:30 HM", "start_date": "2027-03-01", "race_date": "2027-05-02"},
            ],
        },
        temp_data={
            "firstname": "Alex", "lastname": "Runner",
            "sub_goals": [{"goal": "Sub-43 10K", "race_date": "2027-02-14", "planned": True}],
            "north_star": {"goal": "Sub-3:15 Marathon", "race_date": "2028-04-16", "planned": True},
        },
    )
    assert [s["planned"] for s in merged["sub_goals"]] == [True, False]
    assert merged["north_star"]["planned"] is True
