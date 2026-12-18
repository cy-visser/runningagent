"""Behavioural test for the plan-builder BFF contract: apply quick-action validation and plan events."""

from __future__ import annotations

import ast
from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.events import TurnEventTranslator
from app.plan_defaults import build_plan_defaults, defaults_window
from app.profile_model import summarize_profile
from conftest import EMAIL, build_test_app

STAGED_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"


def test_plan_builder_apply_action_and_events_and_no_build_action():
    # Plan events: staged plan -> "plan_staged" (backend-only spec/zones stripped); apply progress -> "plan_applied".
    week = {"week": 1, "start": "2026-11-30", "phase": "base", "rows": []}
    staged = {"version": 1, "staged_id": STAGED_ID, "title": "Plan", "weeks": [week],
              "spec": {"weeks": []}, "zones": {"E": "5:30"}}
    tr = TurnEventTranslator()
    assert tr.feed({"author": "coaching_agent", "actions": {"stateDelta": {"staged_training_plan": staged}},
                    "content": {"parts": [{"functionResponse": {"name": "stage_training_plan", "response": {}}}]}}) == [
        ("plan_staged", {"version": 1, "staged_id": STAGED_ID, "title": "Plan", "weeks": [week]}),
        ("tool", {"name": "stage_training_plan", "label": "Building your plan", "state": "done"}),
    ]
    applied = {"staged_id": STAGED_ID, "total_weeks": 24, "weeks_done": [1], "created": 5, "updated": 1,
               "deleted": 0, "failed": 0, "failed_weeks": [], "done": False}
    assert TurnEventTranslator().feed({"author": "coaching_agent", "actions": {
        "skipSummarization": True, "stateDelta": {"applied_training_plan": applied}}}) == [("plan_applied", applied)]
    assert TurnEventTranslator().feed({"author": "coaching_agent", "content": {"parts": [
        {"functionCall": {"name": "fetch_plan_context"}}]}}) == [
        ("tool", {"name": "fetch_plan_context", "label": "Reading your training history", "state": "start"})]

    # Quick actions: plan-builder:apply is validated and forwarded as {skill, args}. The Build Plan button is a
    # plain chat turn, so a plan-builder action no longer exists and is rejected.
    app, _, agent = build_test_app()
    headers = {"X-Goog-IAP-JWT-Assertion": "valid-jwt"}
    with TestClient(app) as client:
        apply = client.post("/api/chat", headers=headers, json={
            "message": "Apply plan week 3", "session_id": "sess-new-1",
            "action": {"skill": "plan-builder:apply", "staged_id": STAGED_ID, "week": 3}})
        assert apply.status_code == 200
        assert agent.calls[0]["quick_action"] == {"skill": "plan-builder:apply", "args": {"staged_id": STAGED_ID, "week": 3}}

        # Build Plan: plan-builder:intake without arguments (the agent computes the window from the profile).
        intake = client.post("/api/chat", headers=headers, json={
            "message": "I'd like to build a new training plan", "action": {"skill": "plan-builder:intake"}})
        assert intake.status_code == 200
        assert agent.calls[1]["quick_action"] == {"skill": "plan-builder:intake", "args": {}}

        # Build Plan: plan-builder:intake with a custom window (both dates required, <= 52 ISO weeks after snap).
        custom = client.post("/api/chat", headers=headers, json={
            "message": "I'd like to build a custom training block from 2027-06-14 to 2027-07-20.",
            "action": {"skill": "plan-builder:intake", "start_date": "2027-06-14", "end_date": "2027-07-20"}})
        assert custom.status_code == 200
        assert agent.calls[2]["quick_action"] == {
            "skill": "plan-builder:intake",
            "args": {"start_date": "2027-06-14", "end_date": "2027-07-20"},
        }
        # Sunday 2027-06-13 snaps to Monday 2027-06-14 -> 52 ISO weeks ending 2028-06-11 is accepted.
        max_ok = client.post("/api/chat", headers=headers, json={
            "message": "x",
            "action": {"skill": "plan-builder:intake", "start_date": "2027-06-13", "end_date": "2028-06-11"}})
        assert max_ok.status_code == 200

        # Update active plan: mode="overhaul" accepted when both dates are provided (no weekend snap).
        overhaul = client.post("/api/chat", headers=headers, json={
            "message": "Update plan",
            "action": {"skill": "plan-builder:intake", "start_date": "2027-06-14", "end_date": "2027-07-20", "mode": "overhaul"}})
        assert overhaul.status_code == 200
        assert agent.calls[4]["quick_action"] == {
            "skill": "plan-builder:intake",
            "args": {"start_date": "2027-06-14", "end_date": "2027-07-20", "mode": "overhaul"},
        }

        # Delete active plan: plan-builder:delete forwards dates + delete_events (default False).
        delete_ok = client.post("/api/chat", headers=headers, json={
            "message": "Delete plan",
            "action": {"skill": "plan-builder:delete", "start_date": "2027-06-14", "end_date": "2027-07-20"}})
        assert delete_ok.status_code == 200
        assert agent.calls[5]["quick_action"] == {
            "skill": "plan-builder:delete",
            "args": {"start_date": "2027-06-14", "end_date": "2027-07-20", "delete_events": False},
        }
        delete_ev = client.post("/api/chat", headers=headers, json={
            "message": "Delete plan",
            "action": {"skill": "plan-builder:delete", "start_date": "2027-06-14", "end_date": "2027-07-20", "delete_events": True}})
        assert delete_ev.status_code == 200
        assert agent.calls[6]["quick_action"]["args"]["delete_events"] is True

        for bad in (
            {"skill": "plan-builder", "start_date": "2026-11-30", "end_date": "2027-05-16"},
            {"skill": "plan-builder:intake", "start_date": "2026-11-30"},
            {"skill": "plan-builder:intake", "end_date": "2027-07-20"},
            {"skill": "plan-builder:intake", "start_date": "2027-07-20", "end_date": "2027-06-14"},
            {"skill": "plan-builder:intake", "start_date": "2027-02-30", "end_date": "2027-03-10"},
            {"skill": "plan-builder:intake", "start_date": "2027-06-14", "end_date": "2028-06-12"},
            {"skill": "plan-builder:intake", "mode": "overhaul"},
            {"skill": "plan-builder:intake", "start_date": "2027-06-13", "end_date": "2028-06-11", "mode": "overhaul"},
            {"skill": "plan-builder:intake", "start_date": "2027-06-14", "end_date": "2027-07-20", "mode": "delete"},
            {"skill": "plan-builder:delete", "start_date": "2027-06-14"},
            {"skill": "plan-builder:delete", "start_date": "2027-07-20", "end_date": "2027-06-14"},
            {"skill": "plan-builder:delete", "start_date": "2027-06-13", "end_date": "2028-06-11"},
            {"skill": "plan-builder:delete", "start_date": "2027-06-14", "end_date": "2027-07-20", "extra": 1},
            {"skill": "plan-builder:apply", "staged_id": STAGED_ID},
            {"skill": "plan-builder:apply", "staged_id": STAGED_ID, "week": 0},
            {"skill": "plan-builder:apply", "staged_id": STAGED_ID, "week": 53},
            {"skill": "plan-builder:apply", "staged_id": "nope", "week": 1},
            {"skill": "plan-apply", "staged_id": STAGED_ID, "week": 1},
        ):
            assert client.post("/api/chat", json={"message": "x", "action": bad}, headers=headers).status_code == 422, bad
        assert len(agent.calls) == 7

    # The dashboard summary exposes active_start_date so Audit Plan can audit planned blocks from their start date.
    single = {"goal_type": "single", "training_goal": "Sub-3:20", "timeline": "2027-05-16", "goal_set_date": "2026-11-05"}
    today = date(2026, 11, 11)
    single_summary = summarize_profile(single, today)
    assert single_summary["active_start_date"] == "2026-11-05"
    assert single_summary["next_unplanned_goal"] == {
        "goal": "Sub-3:20",
        "race_name": None,
        "kind": "single",
        "window_start": "2026-11-16",
        "window_end": "2027-05-16",
    }

    # all_goals_planned: at least one future goal and every future goal planned.
    assert single_summary["all_goals_planned"] is False
    single_done = summarize_profile({**single, "planned": True}, today)
    assert single_done["all_goals_planned"] is True and single_done["next_unplanned_goal"] is None
    assert summarize_profile({**single, "planned": True}, date(2027, 6, 1))["all_goals_planned"] is False  # race passed
    plan = {"goal_type": "plan", "north_star": {"goal": "Sub-3:15", "race_date": "2028-04-16", "planned": True},
            "sub_goals": [{"goal": "5K", "race_date": "2026-10-20"},                       # past: ignored
                          {"goal": "10K", "race_name": "Winter 10K", "start_date": "2026-11-23", "race_date": "2027-02-14", "planned": False}]}
    plan_summary = summarize_profile(plan, today)
    assert plan_summary["all_goals_planned"] is False
    assert plan_summary["next_unplanned_goal"] == {
        "goal": "10K",
        "race_name": "Winter 10K",
        "kind": "sub_goal",
        "window_start": "2026-11-23",
        "window_end": "2027-02-14",
    }
    plan["sub_goals"][1]["planned"] = True
    plan_done = summarize_profile(plan, today)
    assert plan_done["all_goals_planned"] is True and plan_done["next_unplanned_goal"] is None
    assert [g["goal"] for g in plan_done["planned_goals"]] == ["10K", "Sub-3:15"]
    assert plan_done["planned_goals"][0]["is_active"] is False
    mid_summary = summarize_profile(plan, date(2026, 12, 10))
    assert mid_summary["planned_goals"][0] == {
        "goal": "10K",
        "race_name": "Winter 10K",
        "kind": "sub_goal",
        "block_start": "2026-11-23",
        "window_start": "2026-12-10",
        "window_end": "2027-02-14",
        "is_active": True,
    }


def test_build_plan_defaults_derives_schedule_spacing_and_pr_targets():
    today = date(2026, 12, 17)  # Thu; 12 complete weeks = 2026-09-21..2026-12-13
    assert defaults_window(today) == (date(2026, 9, 21), date(2026, 12, 13))

    records = [
        # Older marathon-block weeks (Thu threshold + Sun MP long run -> 2 easy days between)
        {"date": "2026-10-13", "sport": "Run", "title": "Easy 8k", "kind": "easy", "distance_km": 8.0},
        {"date": "2026-10-14", "sport": "Run", "title": "Easy 8k", "kind": "easy", "distance_km": 8.0},
        {"date": "2026-10-15", "sport": "Run", "title": "Threshold 3x2km", "kind": "quality", "distance_km": 12.0},
        # Stale legacy kind="quality" on easy + strides (must NOT create a 0-day gap!)
        {"date": "2026-10-16", "sport": "Run", "title": "6km Easy Run + 4x 15 sec", "kind": "quality", "distance_km": 6.5,
         "work_intervals": [{"duration_s": 1800, "target": {"lo": 74.0, "hi": 79.0}},
                            {"duration_s": 15, "target": {"lo": 105.0, "hi": 115.0}}]},
        {"date": "2026-10-18", "sport": "Run", "title": "Long Run 24km (10k @ MP)", "kind": "long", "distance_km": 24.0},
        # Marathon race week (stale kind="long" on a race title -> excluded from quality spacing)
        {"date": "2026-10-27", "sport": "Run", "title": "Easy 6k", "distance_km": 6.0},
        {"date": "2026-11-01", "sport": "Run", "title": "Autumn City Marathon", "kind": "long", "distance_km": 42.2},
        # 0-run recovery week with 4 bikes (must NOT inflate bike_per_week!)
        *[{"date": f"2026-11-0{d}", "sport": "Bike", "title": "Spin"} for d in (3, 4, 5, 6)],
        # Post-break current block (last 6 calendar weeks): W1 has Tue, W2 has Tue + Fri
        {"date": "2026-12-01", "sport": "Run", "title": "Intervals 6x400m", "kind": "quality", "distance_km": 8.0},
        {"date": "2026-12-02", "sport": "Run", "title": "Easy 7k", "distance_km": 7.0},
        {"date": "2026-12-03", "sport": "Run", "title": "Easy 7k", "distance_km": 7.0},
        {"date": "2026-12-04", "sport": "Run", "title": "Easy 6k", "distance_km": 6.0},
        {"date": "2026-12-06", "sport": "Run", "title": "Long Run 12k", "kind": "long", "distance_km": 12.0},
        {"date": "2026-12-01", "sport": "Strength", "title": "S&C"},
        {"date": "2026-12-08", "sport": "Run", "title": "Intervals 6x600m", "kind": "quality", "distance_km": 9.0},
        {"date": "2026-12-09", "sport": "Run", "title": "Easy 8k", "distance_km": 8.0},
        {"date": "2026-12-10", "sport": "Run", "title": "Easy 8k", "distance_km": 8.0},
        # Structured non-title quality run (>= 60s @ >= 87%)
        {"date": "2026-12-11", "sport": "Run", "title": "Morning Workout", "distance_km": 10.0,
         "work_intervals": [{"duration_s": 480, "target": {"lo": 96.0, "hi": 100.0}}]},
        {"date": "2026-12-13", "sport": "Run", "title": "Long Run 14k", "kind": "long", "distance_km": 14.0},
        {"date": "2026-12-08", "sport": "Strength", "title": "S&C"},
        {"date": "2026-12-10", "sport": "Bike", "title": "Z2 Ride"},
        {"date": "2026-12-12", "sport": "Bike", "title": "Z2 Ride"},
        # Current incomplete week (outside window) must be ignored.
        {"date": "2026-12-15", "sport": "Run", "title": "Easy 50k", "distance_km": 50.0},
    ]
    # volume_history raises peak_week_km to 72.0 and tests max() merge on strength (0.5 avg -> half-up 1).
    vh = {"weeks": [{"week": "2026-10-12", "week_km": 72.0, "strength_count": 0, "bike_count": 0}]}
    profile = {
        "goal_type": "plan",
        "strength_time_of_day": "PM",
        "personal_records": {
            "half_marathon": {"time": "1:37:10", "time_s": 5830},
            "5k": {"time": "20:30", "time_s": 1230},
        },
        "sub_goals": [
            {"goal": "Sub-21 5K", "race_name": "Winter 5K", "race_date": "2027-02-07"},
            {"goal": "Sub-1:34 Half Marathon", "race_name": "Autumn HM", "race_date": "2027-10-31"},
        ],
        "north_star": {"goal": "Sub-3:15 Marathon", "race_name": "Spring City Marathon", "race_date": "2028-04-16"},
    }

    res = build_plan_defaults(profile, records, vh, today=today)
    h = res["history"]
    assert h["source"] == "training_log"
    assert h["active_weeks"] == 4
    assert h["run_days"] == ["Tue", "Wed", "Thu", "Fri", "Sun"]
    assert h["long_run_day"] == "Sun" and h["long_run_day_weeks"] == 4
    assert h["quality_days"] == ["Tue", "Fri"] and h["quality_weeks"] == 2
    assert h["quality_spacing_days"] == 2 and h["quality_spacing_samples"] == 4
    # 2 strength / 4 active weeks = 0.5 -> half-up 1 (not banker's 0); 2 bike / 4 = 0.5 -> 1 (0-run week ignored).
    assert (h["strength_avg"], h["strength_per_week"]) == (0.5, 1)
    assert (h["bike_avg"], h["bike_per_week"]) == (0.5, 1)
    assert h["peak_week_km"] == 72.0
    assert h["strength_time_of_day"] == "evening"

    by_date = {g["race_date"]: g for g in res["goal_targets"]}
    assert by_date["2027-02-07"]["suggested_pr"] is False
    assert by_date["2027-10-31"]["suggested_pr"] is True
    assert by_date["2027-10-31"]["distance_label"] == "HM"
    assert by_date["2028-04-16"]["suggested_pr"] is None

    # Cross-week Fri + Mon quality rhythm still yields spacing=2; shifted Thu is skipped when spacing=2.
    cross_records = []
    for wk_offset in range(4):
        mon = date(2026, 11, 16) + timedelta(weeks=wk_offset)
        cross_records.extend([
            {"date": mon.isoformat(), "sport": "Run", "title": "Intervals 5x1k", "distance_km": 10.0},
            {"date": (mon + timedelta(days=2)).isoformat(), "sport": "Run", "title": "Long Run 18k", "distance_km": 18.0},
            {"date": (mon + timedelta(days=4)).isoformat(), "sport": "Run", "title": "Threshold 3x2k", "distance_km": 10.0},
        ])
    cross = build_plan_defaults({}, cross_records, None, today=today)["history"]
    assert cross["quality_spacing_days"] == 2 and cross["quality_days"] == ["Mon", "Fri"]

    # volume_history-only fallback (with 2.5 -> half-up 3) and empty fallback.
    vh_only = build_plan_defaults(
        {},
        [],
        {"weeks": [
            {"week": "2026-11-30", "week_km": 45.0, "strength_count": 2, "bike_count": 0},
            {"week": "2026-12-07", "week_km": 52.4, "strength_count": 3, "bike_count": 1},
            {"week": "2026-01-05", "week_km": 99.0, "strength_count": 4, "bike_count": 4},  # outside 12w
        ]},
        today=today,
    )["history"]
    assert vh_only["source"] == "volume_history" and vh_only["active_weeks"] == 2
    assert vh_only["run_days"] == [] and vh_only["long_run_day"] is None and vh_only["quality_spacing_days"] is None
    assert vh_only["strength_per_week"] == 3 and vh_only["bike_per_week"] == 1 and vh_only["peak_week_km"] == 52.4

    empty = build_plan_defaults({}, [], None, today=today)["history"]
    assert empty["source"] == "none" and empty["active_weeks"] == 0 and empty["peak_week_km"] is None


def test_plan_builder_defaults_endpoint_and_404():
    app, store, _ = build_test_app()
    headers = {"X-Goog-IAP-JWT-Assertion": "valid-jwt"}
    with TestClient(app) as client:
        store.users.clear()
        assert client.get("/api/plan-builder/defaults", headers=headers).status_code == 404

        store.users["alex_runner"] = {"email": EMAIL, "firstname": "Alex", "lastname": "Runner", "goal_type": "none"}
        _, win_end = defaults_window(date.today())
        store.training_logs["alex_runner"] = [
            {"date": (win_end - timedelta(days=5)).isoformat(), "sport": "Run", "title": "Intervals 5x1k", "distance_km": 10.0},
            {"date": (win_end - timedelta(days=2)).isoformat(), "sport": "Run", "title": "Threshold 3x2k", "distance_km": 10.0},
            {"date": win_end.isoformat(), "sport": "Run", "title": "Long Run 16k", "distance_km": 16.0},
        ]
        resp = client.get("/api/plan-builder/defaults", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["history"]["source"] == "training_log"
        assert body["history"]["run_days"] == ["Tue", "Fri", "Sun"]
        assert body["history"]["quality_days"] == ["Tue", "Fri"]
        assert body["history"]["quality_spacing_days"] == 2


def test_webapp_dockerfile_copies_every_imported_shared_module():
    repo_root = Path(__file__).resolve().parents[3]
    dockerfile = (repo_root / "webapp" / "Dockerfile").read_text(encoding="utf-8")
    copied = {
        token.removeprefix("shared/").removesuffix(".py")
        for line in dockerfile.splitlines()
        if line.strip().startswith("COPY ") and "./running_coach/shared/" in line
        for token in line.split()
        if token.startswith("shared/") and token.endswith(".py")
    }
    needed: set[str] = set()
    for py in sorted((repo_root / "webapp" / "backend" / "app").rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith("running_coach.shared."):
                    needed.add(node.module.split(".")[2])
                elif node.module == "running_coach.shared":
                    needed.update(alias.name for alias in node.names)
    # Also ensure copied shared modules have all their relative sibling imports copied.
    queue = list(needed)
    while queue:
        mod = queue.pop()
        mod_path = repo_root / "shared" / f"{mod}.py"
        assert mod_path.is_file(), f"Missing shared module {mod_path}"
        tree = ast.parse(mod_path.read_text(encoding="utf-8"), filename=str(mod_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module:
                dep = node.module.split(".")[0]
                if dep not in needed:
                    needed.add(dep)
                    queue.append(dep)
    missing = sorted(needed - copied)
    assert not missing, f"webapp/Dockerfile is missing shared/ modules: {missing}"
