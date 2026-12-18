"""Runner-local "today" (B5): `shared/dates.py` ContextVar timezone, its per-run plugin, and geocoded timezones."""

import asyncio
from datetime import date, datetime, timezone
from typing import AsyncGenerator

from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types

from running_coach.agent import app
from running_coach.coach import profile_lookup
from running_coach.coach.coaching.coaching_agent import coaching_agent
from running_coach.integrations import open_meteo
from running_coach.shared import dates
from running_coach.shared.session_state import AUTH_EMAIL_STATE_KEY
from running_coach.tests.fakes import EMAIL


def test_today_is_the_runner_local_date_not_the_container_utc_date(monkeypatch):
    monkeypatch.setattr(dates, "_now", lambda: datetime(2026, 12, 18, 23, 30, tzinfo=timezone.utc))

    async def scenario(tz: str | None) -> tuple[date, str, datetime]:
        dates.set_runner_timezone(tz)
        return dates.get_today_date(), dates.get_today_str(with_weekday=True), dates.get_now_utc()

    assert asyncio.run(scenario("Europe/Amsterdam"))[:2] == (date(2026, 12, 19), "2026-12-19 (Saturday)")
    assert asyncio.run(scenario(None))[0] == date(2026, 12, 19)  # default RUNNER_DEFAULT_TZ = Europe/Amsterdam
    today, _, now_utc = asyncio.run(scenario("America/Los_Angeles"))
    assert today == date(2026, 12, 18) and now_utc == datetime(2026, 12, 18, 23, 30, tzinfo=timezone.utc)
    assert asyncio.run(scenario("Not/AZone"))[0] == date(2026, 12, 19)  # invalid -> default

    # Naive test-hook values stay runner wall clock (existing fixtures).
    monkeypatch.setattr(dates, "_now", lambda: datetime(2026, 10, 27, 23, 30))
    assert asyncio.run(scenario("Pacific/Auckland"))[0] == date(2026, 10, 27)


def test_plugin_sets_the_runner_timezone_from_the_profile_for_the_whole_run(runner, monkeypatch):
    seen: list[str] = []

    class TzSpyLlm(BaseLlm):
        async def generate_content_async(
            self, llm_request: LlmRequest, stream: bool = False
        ) -> AsyncGenerator[LlmResponse, None]:
            seen.append(str(dates.runner_timezone()))
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="ok")]))

    monkeypatch.setattr(coaching_agent, "model", TzSpyLlm(model="fake"))
    runner.profiles["alex_runner"]["timezone"] = "Pacific/Auckland"

    async def scenario() -> None:
        r = InMemoryRunner(app=app)
        s = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")
        for text in ("Hi", "And tomorrow?"):
            async for _ in r.run_async(
                user_id="web_runner",
                session_id=s.id,
                state_delta={AUTH_EMAIL_STATE_KEY: EMAIL},
                new_message=types.Content(role="user", parts=[types.Part(text=text)]),
            ):
                pass

    asyncio.run(scenario())
    # Turn 1 of a brand-new session runs before the profile is in state (default tz); turn 2 uses the profile.
    assert seen == [str(dates.DEFAULT_RUNNER_TZ), "Pacific/Auckland"]


def test_geocoding_stores_the_timezone_and_never_caches_transient_failures(monkeypatch):
    # No `runner` fixture: the real geocoder runs against a fake HTTP layer.
    open_meteo._geocode_city.cache_clear()
    calls: list[str] = []
    responses = [OSError("timeout"), {"results": [{"latitude": 52.37, "longitude": 4.89, "timezone": "Europe/Amsterdam"}]}]

    def fake_fetch(url: str) -> dict:
        calls.append(url)
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(open_meteo, "_fetch_json", fake_fetch)
    assert open_meteo.geocode_location("Amsterdam, NL") is None  # transient failure...
    assert open_meteo.geocode_place("Amsterdam, NL") == {
        "latitude": 52.37, "longitude": 4.89, "timezone": "Europe/Amsterdam"
    }  # ...is retried, then cached
    assert open_meteo.geocode_location("Amsterdam") == (52.37, 4.89)
    assert len(calls) == 2
    open_meteo._geocode_city.cache_clear()

    # Backfill: coordinates already cached but no timezone -> fetch once and store only the timezone.
    updates: list[tuple[str, dict]] = []

    async def fake_update(user_id: str, upd: dict) -> None:
        updates.append((user_id, upd))

    monkeypatch.setattr(profile_lookup.firestore, "update_user_profile", fake_update)
    monkeypatch.setattr(
        open_meteo, "geocode_place", lambda loc: {"latitude": 1.0, "longitude": 2.0, "timezone": "Europe/Amsterdam"}
    )
    profile = {"location": "Amsterdam", "latitude": 52.37, "longitude": 4.89}
    asyncio.run(profile_lookup._ensure_cached_coordinates("u1", profile))
    assert updates == [("u1", {"timezone": "Europe/Amsterdam"})] and profile["latitude"] == 52.37
    asyncio.run(profile_lookup._ensure_cached_coordinates("u1", profile))
    assert len(updates) == 1  # nothing left to backfill
