"""Behavioural test for profile routing, profile safety guards, and re-onboarding merge."""

import asyncio

import pytest

from running_coach.coach.onboarding import profile_creation
from running_coach.coach.onboarding.onboarding_agent import OnboardingAnswers
from running_coach.coach import profile_router
from running_coach.shared.session_state import AUTH_EMAIL_STATE_KEY
from running_coach.tests.fakes import EMAIL, FakeContext


def _route(ctx: FakeContext) -> str:
    asyncio.run(profile_router.profile_router._func(ctx))
    return ctx.route


def test_router_outcomes_profile_guards_and_sub_goal_result_preservation(runner):
    # Web-authenticated known runner -> COACHING.
    assert _route(FakeContext(state={AUTH_EMAIL_STATE_KEY: EMAIL}, user_id=f"web_{EMAIL}")) == profile_router.ROUTE_COACHING

    # Bare-email session.user_id without user:auth_email is NOT trusted -> NOT_LINKED.
    assert _route(FakeContext(user_id=EMAIL)) == profile_router.ROUTE_NOT_LINKED

    # Unknown web email -> NOT_LINKED.
    assert _route(FakeContext(state={AUTH_EMAIL_STATE_KEY: "stranger@x.com"})) == profile_router.ROUTE_NOT_LINKED

    # Pending onboarding -> ONBOARDING.
    runner.profiles["jane_doe"] = {
        "firstname": "Jane",
        "lastname": "Doe",
        "email": "jane@x.com",
        "onboarding_pending": True,
    }
    runner.connected_runners.add("jane_doe")
    assert _route(FakeContext(state={AUTH_EMAIL_STATE_KEY: "jane@x.com"})) == profile_router.ROUTE_ONBOARDING

    # Missing TrainingPeaks credential -> TP_NOT_CONNECTED.
    runner.connected_runners.remove("cyrille_visser")
    assert _route(FakeContext(state={AUTH_EMAIL_STATE_KEY: EMAIL})) == profile_router.ROUTE_TP_NOT_CONNECTED

    # Profile creation guards: empty name and email takeover are rejected.
    no_name = FakeContext(state={"temp_onboarding_data": {}, "onboarding_answers": {}})
    assert asyncio.run(profile_creation.create_profile_step(no_name)) == profile_creation.PROFILE_NO_NAME

    conflict = FakeContext(state={
        "temp_onboarding_data": {"firstname": "Cyrille", "lastname": "Visser", "email": "attacker@x.com"},
        "onboarding_answers": {"goal_type": "single", "training_goal": "Sub-20 5K", "timeline": "2027-06-01"},
    })
    assert asyncio.run(profile_creation.create_profile_step(conflict)) == profile_creation.PROFILE_EMAIL_CONFLICT

    # Re-onboarding preserves previously saved sub-goal race results.
    saved = {"time": "20:45", "time_s": 1245, "workout_id": "w_race_5k"}
    merged = profile_creation.merge_profile_data(
        answers={
            "goal_type": "plan",
            "north_star_goal": "Sub-3:15 Marathon",
            "north_star_race_date": "2028-04-23",
            "sub_goals": [
                {"goal": "Sub-43 10K", "start_date": "2027-02-15", "race_date": "2027-05-02"},
                {"goal": "Sub-21 5K", "start_date": "2026-08-01", "race_date": "2026-10-20"},
            ],
        },
        temp_data={
            "firstname": "Cyrille",
            "lastname": "Visser",
            "sub_goals": [{"goal": "sub-21 5k", "race_date": "2026-10-20", "result": saved}],
        },
    )
    assert [s["goal"] for s in merged["sub_goals"]] == ["Sub-21 5K", "Sub-43 10K"]
    assert merged["sub_goals"][0]["result"] == saved
    assert "taper_weeks" not in OnboardingAnswers.model_fields
    assert "taper_weeks" not in merged and "taper_weeks" not in merged["north_star"]
    assert all("taper_weeks" not in s for s in merged["sub_goals"])


def test_re_onboarding_drops_legacy_key_events_and_router_uses_parallel_email_cache(runner, monkeypatch):
    from running_coach.integrations import firestore

    runner.profiles["cyrille_visser"]["key_events"] = [
        {"date": "2026-10-20", "type": "race", "summary": "Amsterdam 5K: finished in 20:45", "source": "workout_analysis"}
    ]
    ctx = FakeContext(state={
        "temp_onboarding_data": {"firstname": "Cyrille", "lastname": "Visser", "email": EMAIL},
        "onboarding_answers": {"goal_type": "single", "training_goal": "Sub-3:20 Marathon", "timeline": "2027-04-11"},
    })
    assert asyncio.run(profile_creation.create_profile_step(ctx)) == profile_creation.PROFILE_SAVED
    stored = runner.profiles["cyrille_visser"]
    assert stored["training_goal"] == "Sub-3:20 Marathon" and "key_events" not in stored

    # Turn 1 resolves email via find_user_profile_by_email and caches email -> runner_id;
    # Turn 2 hits the parallel get_user_profile(runner_id) + has_tp_credential(runner_id) fast path (0 email queries).
    email_queries = 0
    orig_find = firestore.find_user_profile_by_email

    async def counting_find(email: str):
        nonlocal email_queries
        email_queries += 1
        return await orig_find(email)

    monkeypatch.setattr(firestore, "find_user_profile_by_email", counting_find)
    firestore.clear_known_runners_cache()

    web_ctx1 = FakeContext(state={AUTH_EMAIL_STATE_KEY: EMAIL})
    web_ctx1.state.pop("user_profile", None)
    assert _route(web_ctx1) == profile_router.ROUTE_COACHING and email_queries == 1

    runner.profiles["cyrille_visser"]["training_goal"] = "Sub-3:15 Marathon"
    web_ctx2 = FakeContext(state={AUTH_EMAIL_STATE_KEY: EMAIL})
    web_ctx2.state.pop("user_profile", None)
    assert _route(web_ctx2) == profile_router.ROUTE_COACHING and email_queries == 1  # point-read fast path, zero index queries
    assert web_ctx2.state["user_profile"]["training_goal"] == "Sub-3:15 Marathon"  # fresh profile edits still reloaded!


def test_onboarding_stores_training_times_and_drops_the_legacy_strength_text():
    answers = {"goal_type": "single", "training_goal": "Sub-3:20 Marathon", "timeline": "2027-04-11",
               "run_time_of_day": "morning", "strength_time_of_day": "evening"}
    legacy = {"firstname": "Cyrille", "lastname": "Visser", "cross_training_strength": "2x cycling + 1x strength"}
    merged = profile_creation.merge_profile_data(answers=answers, temp_data=legacy)
    assert (merged["run_time_of_day"], merged["strength_time_of_day"]) == ("morning", "evening")
    assert "cross_training_strength" not in merged

    # Re-onboarding for a new goal keeps (and normalises) the times already on the profile.
    again = profile_creation.merge_profile_data(
        answers={"goal_type": "single", "training_goal": "Sub-1:25 HM", "timeline": "2027-09-12"},
        temp_data={"firstname": "Cyrille", "lastname": "Visser", "run_time_of_day": "Afternoon",
                   "strength_time_of_day": "pm"},
    )
    assert (again["run_time_of_day"], again["strength_time_of_day"]) == ("afternoon", "evening")
    prefill = profile_creation.onboarding_prefill(merged)
    assert prefill["run_time_of_day"] == "morning" and "cross_training_strength" not in prefill


def test_dev_runner_email_is_local_only_and_never_masks_missing_runner_cookie(monkeypatch):
    from running_coach.integrations import config
    from running_coach.integrations.trainingpeaks import credentials

    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("APP_URL", raising=False)
    monkeypatch.setenv("DEV_RUNNER_EMAIL", "  Dev@Example.com ")
    assert config.dev_runner_email() == "dev@example.com"

    monkeypatch.setenv("K_SERVICE", "running-coach")
    assert config.dev_runner_email() is None

    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.setenv("APP_URL", "https://reasoning-engine.example.run.app")
    assert config.dev_runner_email() is None

    monkeypatch.delenv("APP_URL", raising=False)
    runner_calls: list[str] = []
    email_calls: list[str] = []

    async def fake_get_runner_cookie(runner_id: str) -> str | None:
        runner_calls.append(runner_id)
        return None

    async def fake_get_cookie_for_email(email: str) -> str | None:
        email_calls.append(email)
        return "dev-cookie"

    monkeypatch.setattr(credentials, "get_runner_tp_cookie", fake_get_runner_cookie)
    monkeypatch.setattr(credentials, "get_tp_cookie_for_email", fake_get_cookie_for_email)

    # Known runner missing a cookie must NOT fall back to DEV_RUNNER_EMAIL's cookie.
    known_state = {"user_profile": {"firstname": "Jane", "lastname": "Doe", "email": "jane@x.com"}}
    with pytest.raises(credentials.TrainingPeaksNotConnected):
        asyncio.run(credentials.resolve_tp_cookie(known_state))
    assert runner_calls == ["jane_doe"]
    assert email_calls == []

    # Absent runner_id still resolves via DEV_RUNNER_EMAIL locally, and fails closed on Cloud Run.
    assert asyncio.run(credentials.resolve_tp_cookie({})) == "dev-cookie"
    assert email_calls == ["dev@example.com"]

    monkeypatch.setenv("K_SERVICE", "running-coach")
    with pytest.raises(credentials.TrainingPeaksNotConnected):
        asyncio.run(credentials.resolve_tp_cookie({}))
    assert email_calls == ["dev@example.com"]
