"""Behavioural test for the nutrition planner feature (`fetch_nutrition_context`)."""

import asyncio

from running_coach.features.nutrition_planner.fetch_nutrition_context_tool import (
    fetch_nutrition_context,
)


def test_nutrition_planner_surfaces_biometrics_upcoming_sessions_and_forecast(runner):
    out = asyncio.run(fetch_nutrition_context(runner.ctx(), days_forward=3))

    assert "Weight:" not in out and "see RUNNER PROFILE" in out  # biometrics live in the instruction
    assert "**1. Upcoming Training Sessions (Next 3 Days; fueling ranges pre-computed):**" in out
    assert "Portland, OR" in out and "12°C" in out


def test_nutrition_skips_sessions_completed_today_and_precomputes_fueling_ranges(runner):
    runner.workouts.append({"id": "today-done", "date": str(runner.today), "start_time": f"{runner.today}T07:00:00",
                            "title": "Morning Easy 8k", "sport": "Run", "type": "completed",
                            "distance_actual_km": 8.0, "duration_actual": 0.75, "tss_actual": 45.0,
                            "distance_planned_km": 8.0, "duration_planned": 0.75, "tss_planned": 45.0})
    runner.workouts.append({"id": "long-sat", "date": "2026-10-29", "title": "Long Run 24k", "sport": "Run",
                            "type": "planned", "distance_planned_km": 24.0, "duration_planned": 2.0,
                            "tss_planned": 130.0})
    out = asyncio.run(fetch_nutrition_context(runner.ctx(), days_forward=2))
    upcoming = out.split("**1. Upcoming", 1)[1].split("**2.", 1)[0]
    assert "Morning Easy 8k" not in upcoming
    # 72 kg runner, 2 h long run: carbs 60-90 g/h -> 120-180 g, fluid 400-800 ml/h -> 800-1600 ml.
    long_line = next(l for l in upcoming.splitlines() if "Long Run 24k" in l)
    assert "carbs during 120-180 g" in long_line and "fluid 800-1600 ml" in long_line
    assert "Daily carbs" in upcoming and "504-720 g (7-10 g/kg)" in upcoming
