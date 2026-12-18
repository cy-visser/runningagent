"""Opaque runner ids for new profiles; legacy (name-derived) ids keep working without migration."""

import asyncio

from running_coach.coach.onboarding import profile_creation
from running_coach.shared.runner_identity import new_runner_id, profile_user_id
from running_coach.tests.fakes import FakeContext


def test_legacy_profile_keeps_name_derived_id():
    assert profile_user_id({"firstname": "Alex", "lastname": "Runner"}) == "alex_runner"
    assert profile_user_id({}) is None


def test_new_profile_uses_its_opaque_runner_id():
    rid = new_runner_id(202)
    assert rid.startswith("r_") and "alex" not in rid and rid == new_runner_id(202)
    assert profile_user_id({"firstname": "Alex", "lastname": "Runner", "runner_id": rid}) == rid


def test_two_runners_with_the_same_name_do_not_conflict():
    a, b = new_runner_id(1001), new_runner_id(1002)
    assert a != b
    assert profile_user_id({"firstname": "John", "lastname": "Smith", "runner_id": a}) != \
        profile_user_id({"firstname": "John", "lastname": "Smith", "runner_id": b})
    assert new_runner_id(None) != new_runner_id(None)  # no athlete id: random, still not name-based


def test_onboarding_saves_a_new_runner_under_its_opaque_id(runner):
    rid = new_runner_id(4242)
    email = "john@example.com"
    runner.profiles[rid] = {"firstname": "John", "lastname": "Smith", "email": email, "runner_id": rid,
                            "onboarding_pending": True}
    ctx = FakeContext(state={
        "user_profile": dict(runner.profiles[rid]),
        "temp_onboarding_data": {"firstname": "John", "lastname": "Smith", "email": email},
        "onboarding_answers": {"goal_type": "single", "training_goal": "Sub-20 5K", "timeline": "2027-06-01"},
    })
    assert asyncio.run(profile_creation.create_profile_step(ctx)) == profile_creation.PROFILE_SAVED
    assert "john_smith" not in runner.profiles
    assert runner.profiles[rid]["runner_id"] == rid and runner.profiles[rid]["training_goal"] == "Sub-20 5K"
