"""Behavioural test for the nutrition planner feature (`fetch_nutrition_context`)."""

import asyncio

from running_coach.features.nutrition_planner.fetch_nutrition_context_tool import (
    fetch_nutrition_context,
)


def test_nutrition_planner_surfaces_biometrics_upcoming_sessions_and_forecast(runner):
    out = asyncio.run(fetch_nutrition_context(runner.ctx(), days_forward=3))

    assert "Weight:" not in out and "see RUNNER PROFILE" in out  # biometrics live in the instruction
    assert "**1. Upcoming Training Sessions (Next 3 Days):**" in out
    assert "Portland, OR" in out and "12°C" in out
