"""Pytest configuration and shared `runner` fixture for the running_coach agent tests."""

import json
import os
import sys
from typing import Any

import pytest

PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_PARENT = os.path.dirname(PACKAGE_ROOT)

if REPO_PARENT not in sys.path:
    sys.path.insert(0, REPO_PARENT)

if "running_coach" not in sys.modules and os.path.basename(PACKAGE_ROOT) != "running_coach":
    import importlib.util

    _spec = importlib.util.spec_from_file_location(
        "running_coach",
        os.path.join(PACKAGE_ROOT, "__init__.py"),
        submodule_search_locations=[PACKAGE_ROOT],
    )
    if _spec and _spec.loader:
        _pkg = importlib.util.module_from_spec(_spec)
        sys.modules["running_coach"] = _pkg
        _spec.loader.exec_module(_pkg)

from running_coach.integrations import firestore, open_meteo, shoe_search
from running_coach.integrations.trainingpeaks import credentials, tp_calls
from running_coach.shared import dates
from running_coach.tests.fakes import CANOVA, FakeRunnerEnv


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> FakeRunnerEnv:
    monkeypatch.delenv("DEV_RUNNER_EMAIL", raising=False)
    firestore.clear_known_runners_cache()
    tp_calls.clear_session_tp_cache()

    points = []
    for idx, pt in enumerate(CANOVA["series"]):
        item = dict(pt)
        if idx == 5:
            item["PositionLat"] = 45.5152
            item["PositionLong"] = -122.6784
        points.append(item)
    data_file = tmp_path / "telemetry.json"
    data_file.write_text(json.dumps({"data": points}), encoding="utf-8")

    env = FakeRunnerEnv(data_file_path=str(data_file))

    async def fake_list_records(user_id: str, start: str, end: str) -> list[dict]:
        return [
            r for r in env.training_records.values()
            if start <= str(r.get("date") or "") <= end
        ]

    async def fake_save_record(user_id: str, workout_id: str, record: dict) -> None:
        env.training_records[str(workout_id)] = dict(record)

    async def fake_get_profile(user_id: str) -> dict | None:
        doc = env.profiles.get(user_id)
        return dict(doc) if doc else None

    async def fake_save_profile(user_id: str, profile: dict) -> None:
        env.profiles[user_id] = dict(profile)

    async def fake_update_profile(user_id: str, updates: dict) -> None:
        env.profile_updates.append((user_id, updates))
        if user_id in env.profiles:
            env.profiles[user_id].update(updates)

    async def fake_find_by_email(email: str) -> tuple[str, dict] | None:
        for rid, doc in env.profiles.items():
            if (doc.get("email") or "").lower() == email.lower():
                return rid, dict(doc)
        return None

    async def fake_has_credential(runner_id: str) -> bool:
        return runner_id in env.connected_runners

    def fake_weather_conditions(
        location: str = "",
        dates: list[str] | None = None,
        lat: Any = None,
        lon: Any = None,
        utc: bool = False,
    ) -> dict[str, str]:
        return {str(d): "12°C (feels 11°C), 70% RH, wind 11 km/h, 0.0 mm" for d in (dates or [])}

    def fake_weather_for_dates(
        location: str = "",
        dates: list[str] | None = None,
        lat: Any = None,
        lon: Any = None,
    ) -> str:
        label = location or f"{lat}, {lon}"
        lines = [f"- {d}: 12°C (feels 11°C), clear" for d in (dates or [])]
        return f"Weather for {label}:\n" + "\n".join(lines)

    def fake_conditions_at(lat: Any, lon: Any, ts: str, utc: bool = False) -> dict:
        return {"temp_c": 12.0, "feels_like_c": 11.0, "humidity_pct": 70, "wind_kph": 11.0, "precip_mm": 0.0}

    def fake_geocode(location: str) -> tuple[float, float]:
        return (45.52, -122.68)

    def fake_geocode_place(location: str) -> dict:
        return {"latitude": 45.52, "longitude": -122.68, "timezone": "America/Los_Angeles"}

    async def fake_get_volume_history(user_id: str) -> dict | None:
        doc = env.volume_history_cache.get(user_id)
        return json.loads(json.dumps(doc)) if doc else None

    async def fake_save_volume_history(user_id: str, payload: dict) -> None:
        env.volume_history_cache[user_id] = json.loads(json.dumps(payload))

    async def fake_get_race_projection(user_id: str) -> dict | None:
        doc = env.race_projection_cache.get(user_id)
        return json.loads(json.dumps(doc)) if doc else None

    async def fake_save_race_projection(user_id: str, payload: dict) -> None:
        env.race_projection_cache[user_id] = json.loads(json.dumps(payload))

    async def fake_delete_race_projection(user_id: str) -> None:
        env.race_projection_cache.pop(user_id, None)

    async def fake_get_year_review(user_id: str, year: int) -> dict | None:
        doc = env.year_review_cache.get((user_id, int(year)))
        return json.loads(json.dumps(doc)) if doc else None

    async def fake_save_year_review(user_id: str, year: int, payload: dict) -> None:
        env.year_review_cache[(user_id, int(year))] = json.loads(json.dumps(payload))

    async def fake_get_year_review_raw(user_id: str, year: int) -> dict | None:
        doc = env.year_review_raw_cache.get((user_id, int(year)))
        return json.loads(json.dumps(doc)) if doc else None

    async def fake_save_year_review_raw(user_id: str, year: int, payload: dict) -> None:
        env.year_review_raw_cache[(user_id, int(year))] = json.loads(json.dumps(payload))

    async def fake_get_year_review_index(user_id: str) -> dict | None:
        doc = env.year_review_index.get(user_id)
        return json.loads(json.dumps(doc)) if doc else None

    async def fake_upsert_year_review_index(user_id: str, entry: dict) -> None:
        existing = env.year_review_index.get(user_id) or {"years": []}
        by_year = {
            int(item["year"]): dict(item)
            for item in existing.get("years") or []
            if isinstance(item, dict) and item.get("year") is not None
        }
        yr = int(entry["year"])
        by_year[yr] = json.loads(json.dumps(entry))
        ordered = [by_year[y] for y in sorted(by_year.keys(), reverse=True)]
        env.year_review_index[user_id] = {"years": ordered, "updated_at": entry.get("updated_at")}

    async def fake_get_cached_shoe_spec(slug: str) -> dict | None:
        doc = env.shoe_specs_cache.get(slug)
        return json.loads(json.dumps(doc)) if doc else None

    async def fake_save_shoe_spec(slug: str, payload: dict) -> None:
        env.shoe_specs_cache[slug] = json.loads(json.dumps(payload))

    async def fake_lookup_shoe_specs(models: list[str], today: Any) -> dict:
        env.shoe_search_calls.append(("specs", list(models)))
        if env.shoe_search_error is not None:
            raise env.shoe_search_error
        shoes = []
        failed = []
        for m in models:
            override = env.shoe_spec_overrides.get(m) or env.shoe_spec_overrides.get(m.lower())
            if override == "FAIL":
                failed.append(m)
            elif isinstance(override, dict):
                shoes.append(json.loads(json.dumps(override)))
            else:
                shoes.append({
                    "requested_name": m,
                    "canonical_name": m,
                    "release_status": "current",
                    "superseded_by": None,
                    "summary": (
                        f"**{m}** (2026, current, daily_trainer, neutral): "
                        "Drop 10mm (lab 10.2mm) | Stack 36/26mm (lab 37.3/27.1mm) | "
                        "289g | Foam: DNA LOFT v3 | Plate: none | Ride: Protective neutral trainer."
                    ),
                    "sources": ["RunRepeat", "Doctors of Running"],
                    "search_queries": [f"{m} specs"],
                    "grounded": True,
                    "model": "gemini-3.5-flash-lite",
                })
        return {"shoes": shoes, "failed": failed}

    async def fake_discover_shoes(query: str, today: Any) -> dict:
        env.shoe_search_calls.append(("discovery", query))
        if env.shoe_search_error is not None:
            raise env.shoe_search_error
        if env.shoe_discovery_response is not None:
            return json.loads(json.dumps(env.shoe_discovery_response))
        return {
            "text": (
                "- **Saucony Endorphin Speed 5** (2026, tempo_super_trainer, neutral): "
                "Drop 8mm | Stack 36/28mm | 235g | Foam: PWRRUN PB | Plate: Winged nylon | "
                "Ride: Calf-friendly 8mm drop with lower bending stiffness."
            ),
            "sources": ["Doctors of Running", "RunRepeat"],
            "search_queries": [query],
            "grounded": True,
            "model": "gemini-3.5-flash-lite",
        }

    monkeypatch.setattr(dates, "_now", lambda: env.now)

    monkeypatch.setattr(firestore, "get_cached_volume_history", fake_get_volume_history)
    monkeypatch.setattr(firestore, "save_volume_history", fake_save_volume_history)
    monkeypatch.setattr(firestore, "get_race_projection", fake_get_race_projection)
    monkeypatch.setattr(firestore, "save_race_projection", fake_save_race_projection)
    monkeypatch.setattr(firestore, "delete_race_projection", fake_delete_race_projection)
    monkeypatch.setattr(firestore, "get_cached_year_review", fake_get_year_review)
    monkeypatch.setattr(firestore, "save_year_review", fake_save_year_review)
    monkeypatch.setattr(firestore, "get_cached_year_review_raw", fake_get_year_review_raw)
    monkeypatch.setattr(firestore, "save_year_review_raw", fake_save_year_review_raw)
    monkeypatch.setattr(firestore, "get_year_review_index", fake_get_year_review_index)
    monkeypatch.setattr(firestore, "upsert_year_review_index", fake_upsert_year_review_index)
    monkeypatch.setattr(firestore, "list_training_records", fake_list_records)
    monkeypatch.setattr(firestore, "save_training_record", fake_save_record)
    monkeypatch.setattr(firestore, "get_user_profile", fake_get_profile)
    monkeypatch.setattr(firestore, "save_user_profile", fake_save_profile)
    monkeypatch.setattr(firestore, "update_user_profile", fake_update_profile)
    monkeypatch.setattr(firestore, "find_user_profile_by_email", fake_find_by_email)
    monkeypatch.setattr(firestore, "get_cached_shoe_spec", fake_get_cached_shoe_spec)
    monkeypatch.setattr(firestore, "save_shoe_spec", fake_save_shoe_spec)

    monkeypatch.setattr(shoe_search, "lookup_shoe_specs", fake_lookup_shoe_specs)
    monkeypatch.setattr(shoe_search, "discover_shoes", fake_discover_shoes)

    monkeypatch.setattr(open_meteo, "get_weather_conditions", fake_weather_conditions)
    monkeypatch.setattr(open_meteo, "get_weather_for_dates", fake_weather_for_dates)
    monkeypatch.setattr(open_meteo, "get_conditions_at", fake_conditions_at)
    monkeypatch.setattr(open_meteo, "geocode_location", fake_geocode)
    monkeypatch.setattr(open_meteo, "geocode_place", fake_geocode_place)

    async def fake_warm_tp(runner_id: str | None) -> None:
        return None

    monkeypatch.setattr(credentials, "has_tp_credential", fake_has_credential)
    monkeypatch.setattr(tp_calls, "run_tp_tool", env.run_tp_tool)
    monkeypatch.setattr(tp_calls, "warm_runner_tp", fake_warm_tp)

    return env
