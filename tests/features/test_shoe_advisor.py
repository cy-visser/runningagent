"""Behavioural tests for `features/shoe_advisor` and `integrations/shoe_search` (one grounded JSON call)."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from running_coach.features.shoe_advisor import lookup_shoes_tool
from running_coach.features.shoe_advisor.helpers.shoe_cache import SHOE_CACHE_SCHEMA_VERSION, shoe_slug
from running_coach.features.shoe_advisor.lookup_shoes_tool import lookup_shoes
from running_coach.integrations import shoe_search

REAL_FETCH = shoe_search.fetch_grounded_payload


def _shoe(name: str, **fields) -> dict:
    base = {
        "requested_name": name, "canonical_name": name, "year": 2026, "release_status": "current",
        "category": "race_supershoe", "support": "neutral", "heel_stack_mm": 39, "forefoot_stack_mm": 33,
        "lab_heel_stack_mm": 38.1, "lab_forefoot_stack_mm": 31.8, "weight_g": 190,
        "foam": "Lightstrike Pro", "plate": "Carbon rods",
    }
    return {**base, **fields}


def _cached(name: str, now_utc, *, age_days: int = 0, version: int = SHOE_CACHE_SCHEMA_VERSION, **fields) -> dict:
    doc = {
        "schema_version": version, "fetched_at": (now_utc - timedelta(days=age_days)).isoformat(),
        "requested_name": name, "canonical_name": name, "release_status": "current", "core_specs": True,
        "summary": f"**{name}** (2026, current): Drop 10mm | Stack 37/27mm | 289g", "sources": ["RunRepeat"],
    }
    return {**doc, **fields}


def test_lookup_renders_specs_caches_canonical_and_alias_and_reuses_on_repeat(runner):
    runner.shoe_search_payload = {"shoes": [_shoe("Adios Pro 5", canonical_name="Adidas Adizero Adios Pro 5")]}
    ctx = runner.ctx()

    first = asyncio.run(lookup_shoes(ctx, models=["Adios Pro 5"]))
    assert runner.shoe_search_calls == [(["Adios Pro 5"], None)]
    assert first == (
        "### Verified Shoe Specs\n"
        "- **Adidas Adizero Adios Pro 5** (2026, current, race_supershoe, neutral): Drop 6mm (lab 6.3mm) | "
        "Stack 39/33mm (lab 38.1/31.8mm) | 190g | Foam: Lightstrike Pro | Plate: Carbon rods "
        "[RunRepeat, Doctors of Running]"
    )
    canonical = runner.shoe_specs_cache["adidas_adizero_adios_pro_5"]
    assert canonical["schema_version"] == SHOE_CACHE_SCHEMA_VERSION == 5
    assert canonical["core_specs"] is True and canonical["specs"]["drop_mm"] == 6.0
    assert "adios_pro_5" in runner.shoe_specs_cache

    # Repeat lookups by alias or canonical name hit Firestore: zero extra live calls.
    second = asyncio.run(lookup_shoes(ctx, models=["Adios Pro 5"]))
    third = asyncio.run(lookup_shoes(ctx, models=["Adidas Adizero Adios Pro 5"]))
    assert len(runner.shoe_search_calls) == 1
    assert "Drop 6mm (lab 6.3mm)" in second and "Drop 6mm (lab 6.3mm)" in third


def test_drop_is_computed_in_python_and_implausible_numbers_are_dropped():
    specs = shoe_search.build_specs({
        "heel_stack_mm": 39.5, "forefoot_stack_mm": 33, "drop_mm": 4,  # brand drop ignored: 39.5 − 33 = 6.5
        "lab_heel_stack_mm": 36.2, "lab_forefoot_stack_mm": 30.1, "weight_g": 9.6,  # oz-looking weight rejected
        "energy_return_pct": 38,  # HA durometer misread as ER% rejected
    })
    assert specs == {"heel_mm": 39.5, "forefoot_mm": 33.0, "lab_heel_mm": 36.2, "lab_forefoot_mm": 30.1,
                     "drop_mm": 6.5, "lab_drop_mm": 6.1}
    assert not shoe_search.has_core_specs(specs)

    # Reported drop is only used when the brand stack is unknown; non-numeric junk is ignored.
    assert shoe_search.build_specs({"drop_mm": 8, "heel_stack_mm": "Max", "weight_g": 232}) == {
        "drop_mm": 8.0, "weight_g": 232.0,
    }

    rec = shoe_search.build_record(
        {"canonical_name": "ASICS Magic Speed 4", "release_status": "superseded", "superseded_by": "Magic Speed 5",
         "year": 2024, "drop_mm": 8, "energy_return_pct": 71.5, "foam": "FF Turbo+ (HA 22)", "sources": ["runrepeat.com"]},
        sources=["Doctors of Running"], queries=["magic speed 5"], model="m",
    )
    assert rec["superseded_by"] == "ASICS Magic Speed 5"  # brand prefixed so it slugs correctly
    assert rec["summary"] == (
        "**ASICS Magic Speed 4** (2024, superseded by ASICS Magic Speed 5): Drop 8mm | "
        "Foam: FF Turbo+ (HA 22), ER 71.5%"
    )
    assert rec["sources"] == ["RunRepeat"] and rec["grounded"] and not rec["core_specs"]


def test_parse_json_object_is_strict():
    assert shoe_search.parse_json_object('```json\n{"shoes": [{"canonical_name": "X"}]}\n```') == {
        "shoes": [{"canonical_name": "X"}]
    }
    for bad in ("", "Here are the shoes: Brooks Ghost 18", '{"shoes": [}', "[1, 2]"):
        with pytest.raises(shoe_search.ShoeSearchError):
            shoe_search.parse_json_object(bad)


def test_ttl_legacy_schema_stale_fallback_and_outage(runner):
    now_utc = runner.now.replace(tzinfo=timezone.utc)
    cache = runner.shoe_specs_cache
    cache["brooks_ghost_18"] = _cached("Brooks Ghost 18", now_utc, age_days=20)  # complete: 30d TTL -> fresh
    cache["sparse_racer_1"] = _cached("Sparse Racer 1", now_utc, age_days=10, core_specs=False)  # 7d -> expired
    cache["proto_racer_x"] = _cached("Proto Racer X", now_utc, age_days=10, release_status="upcoming")  # 7d
    cache["old_doc_1"] = _cached("Old Doc 1", now_utc, version=4)  # previous schema -> miss

    ctx = runner.ctx()
    models = ["Brooks Ghost 18", "Proto Racer X", "Sparse Racer 1", "Old Doc 1"]
    asyncio.run(lookup_shoes(ctx, models=models))
    assert runner.shoe_search_calls == [(["Proto Racer X", "Sparse Racer 1", "Old Doc 1"], None)]
    assert cache["old_doc_1"]["schema_version"] == SHOE_CACHE_SCHEMA_VERSION

    # Ungrounded refresh never reaches the coach or cache: expired grounded cache is served as stale.
    cache["proto_racer_x"]["fetched_at"] = (now_utc - timedelta(days=35)).isoformat()
    runner.shoe_search_payload = {"shoes": [_shoe("Proto Racer X", foam="Hallucinated"), _shoe("Asics Megablast")]}
    runner.shoe_search_sources = []
    out = asyncio.run(lookup_shoes(ctx, models=["Proto Racer X", "Asics Megablast"]))
    assert "**Proto Racer X**" in out and "[stale cache" in out and "Hallucinated" not in out
    assert "no verifiable sources for Asics Megablast" in out
    assert shoe_slug("Asics Megablast") not in cache

    # Grounded response that omits a requested shoe -> explicit "do not guess" note.
    runner.shoe_search_sources = ["RunRepeat"]
    runner.shoe_search_payload = {"shoes": [_shoe("Asics Megablast")]}
    partial = asyncio.run(lookup_shoes(ctx, models=["Asics Megablast", "Missing Shoe 3"]))
    assert "**Asics Megablast**" in partial and "Live lookup failed for Missing Shoe 3" in partial

    # Full outage with no cache -> explicit Error telling the coach not to guess.
    runner.shoe_search_error = shoe_search.ShoeSearchError("429 throttled")
    no_cache = asyncio.run(lookup_shoes(ctx, models=["Brand New Shoe 99"]))
    assert no_cache.startswith("Error: Live running shoe lookup is temporarily unavailable.")
    assert "Do NOT guess" in no_cache

    # Ungrounded with nothing to fall back to -> "no verifiable sources" error.
    runner.shoe_search_error = None
    runner.shoe_search_sources = []
    assert asyncio.run(lookup_shoes(ctx, models=["Ghost Shoe 7"])).startswith(
        "Error: Live web search returned no verifiable"
    )


def test_superseded_primary_lists_newest_successor_first(runner):
    now_utc = runner.now.replace(tzinfo=timezone.utc)
    runner.shoe_search_payload = {
        "shoes": [_shoe("Adidas Adizero EVO SL", year=2024, release_status="superseded",
                        superseded_by="Adizero EVO SL 2")],
        "successors": [_shoe("Adidas Adizero EVO SL 2", requested_name="", heel_stack_mm=40, forefoot_stack_mm=34)],
    }
    out = asyncio.run(lookup_shoes(runner.ctx(), models=["Adidas Adizero EVO SL"]))
    assert len(runner.shoe_search_calls) == 1
    newest, specs = out.split("### Verified Shoe Specs")
    assert newest.startswith("### Current-Generation Models (Newest)\n- **Adidas Adizero EVO SL 2** (2026, current")
    assert "(2024, superseded by Adidas Adizero EVO SL 2," in specs
    assert "adidas_adizero_evo_sl_2" in runner.shoe_specs_cache

    # Cached superseded primary + uncached successor: successor fetched in the single call.
    runner.shoe_specs_cache.pop("adidas_adizero_evo_sl_2")
    runner.shoe_specs_cache["nike_vaporfly_3"] = _cached(
        "Nike Vaporfly 3", now_utc, release_status="superseded", superseded_by="Nike Vaporfly 4"
    )
    runner.shoe_search_calls.clear()
    runner.shoe_search_payload = {"shoes": [_shoe("Nike Vaporfly 4")]}
    out = asyncio.run(lookup_shoes(runner.ctx(), models=["Nike Vaporfly 3"]))
    assert runner.shoe_search_calls == [(["Nike Vaporfly 4"], None)]
    assert out.startswith("### Current-Generation Models (Newest)\n- **Nike Vaporfly 4**")


def test_query_picks_share_the_single_call_dedupe_and_skip_superseded(runner, monkeypatch):
    now_utc = runner.now.replace(tzinfo=timezone.utc)
    runner.shoe_specs_cache["brooks_ghost_18"] = _cached("Brooks Ghost 18", now_utc)
    runner.shoe_search_payload = {
        "shoes": [_shoe("Adios Pro 5")],
        "picks": [
            _shoe("Brooks Ghost 18"),  # already requested
            _shoe("ASICS Magic Speed 4", release_status="superseded", superseded_by="ASICS Magic Speed 5"),
            _shoe("ASICS Magic Speed 5", heel_stack_mm=44, forefoot_stack_mm=36),
            _shoe("Endorphin Speed 5", canonical_name="Saucony Endorphin Speed 5"),
        ],
    }
    attrs: dict[str, object] = {}
    monkeypatch.setattr(
        lookup_shoes_tool.trace, "get_current_span",
        lambda: SimpleNamespace(set_attribute=lambda k, v: attrs.__setitem__(k, v)),
    )
    out = asyncio.run(lookup_shoes(runner.ctx(), models=["Brooks Ghost 18", "Adios Pro 5"], query="fast tempo shoes"))
    assert runner.shoe_search_calls == [(["Adios Pro 5"], "fast tempo shoes")]
    specs, options = out.split('### Current-Year Shoe Options ("fast tempo shoes")')
    assert "**Brooks Ghost 18**" in specs and "**Adios Pro 5**" in specs
    assert "**ASICS Magic Speed 5**" in options and "Drop 8mm (lab 6.3mm)" in options
    assert "**Saucony Endorphin Speed 5**" in options
    assert "Magic Speed 4" not in options and "Brooks Ghost 18" not in options
    assert "asics_magic_speed_5" in runner.shoe_specs_cache
    assert attrs["shoe_advisor.cache_hits"] == 1 and attrs["shoe_advisor.discovery_picks"] == 2
    assert attrs["shoe_advisor.grounded"] is True and attrs["shoe_advisor.search_models"] == "gemini-3.5-flash-lite"

    # Ungrounded picks are withheld with a warning.
    runner.shoe_search_sources = []
    out = asyncio.run(lookup_shoes(runner.ctx(), models=["Brooks Ghost 18"], query="cheap racers"))
    assert "Current-Year Shoe Options" not in out
    assert 'no verifiable sources for "cheap racers"' in out


def test_query_normalisation_and_rotation_default(runner):
    ctx = runner.ctx()
    # Query that only restates the named shoe + spec words is dropped (spec-only lookup).
    asyncio.run(lookup_shoes(ctx, models=["Adidas Adizero EVO SL 2"], query="Adidas Adizero EVO SL 2 2026 specs drop"))
    assert runner.shoe_search_calls == [(["Adidas Adizero EVO SL 2"], None)]
    assert not lookup_shoes_tool._is_redundant_spec_query(
        "alternatives to Saucony Endorphin Speed 5", ["Saucony Endorphin Speed 5"]
    )

    # Query-only lookup: default fake pick is rendered.
    runner.shoe_search_calls.clear()
    out = asyncio.run(lookup_shoes(ctx, query="calf-friendly marathon racers"))
    assert runner.shoe_search_calls == [([], "calf-friendly marathon racers")]
    assert "**Saucony Endorphin Speed 5**" in out and "Drop 8mm" in out

    # No args -> distinct shoes from the runner's rotation; empty rotation -> guidance, zero calls.
    runner.shoe_search_calls.clear()
    rot_out = asyncio.run(lookup_shoes(ctx))
    assert runner.shoe_search_calls == [(["Superblast 2", "Takumi Sen"], None)]
    assert "Superblast 2" in rot_out and "Takumi Sen" in rot_out
    runner.shoe_search_calls.clear()
    assert "No shoe models specified" in asyncio.run(lookup_shoes(runner.ctx(profile={"firstname": "Alex"})))
    assert runner.shoe_search_calls == []


class _FakeGenai:
    """Stands in for `genai.Client`; `responses[model]` is a list of texts or exceptions, consumed in order."""

    def __init__(self, responses: dict, grounded: dict):
        self.responses, self.grounded, self.calls = responses, grounded, []

    def __call__(self, **_kwargs):
        fake = self

        class _Models:
            async def generate_content(self, *, model, contents, config):
                fake.calls.append((model, contents, config))
                item = fake.responses[model].pop(0)
                if isinstance(item, Exception):
                    raise item
                meta = SimpleNamespace(
                    grounding_chunks=[SimpleNamespace(web=SimpleNamespace(title="runrepeat.com", uri=None))]
                    if fake.grounded.get(model) else [],
                    web_search_queries=[],
                )
                return SimpleNamespace(text=item, candidates=[SimpleNamespace(grounding_metadata=meta)])

        class _Aio:
            models = _Models()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

        return SimpleNamespace(aio=_Aio())


def test_fetch_uses_schema_with_search_and_fails_over_on_malformed_or_ungrounded(runner, monkeypatch):
    monkeypatch.setattr(shoe_search, "fetch_grounded_payload", REAL_FETCH)
    monkeypatch.setenv("ONBOARDING_MODEL", "lite")
    monkeypatch.setenv("COACH_FALLBACK_MODEL", "fb")
    good = json.dumps({"shoes": [_shoe("Brooks Ghost 18")]})

    fake = _FakeGenai({"lite": ["not json at all"], "fb": [good]}, grounded={"fb": True})
    monkeypatch.setattr(shoe_search.genai, "Client", fake)
    res = asyncio.run(shoe_search.search_shoes(["Brooks Ghost 18"], None, date(2026, 9, 1)))
    assert [c[0] for c in fake.calls] == ["lite", "fb"]
    cfg = fake.calls[0][2]
    assert cfg.tools[0].google_search is not None
    assert cfg.response_mime_type == "application/json" and cfg.response_json_schema == shoe_search.RESPONSE_SCHEMA
    assert '["Brooks Ghost 18"]' in fake.calls[0][1] and "2026-09-01" in fake.calls[0][1]
    assert res["model"] == "fb" and res["grounded"] and res["shoes"][0]["sources"] == ["RunRepeat"]

    # Primary skipped Google Search -> fallback consulted; if both ungrounded, the ungrounded payload is returned.
    fake = _FakeGenai({"lite": [good], "fb": [good]}, grounded={})
    monkeypatch.setattr(shoe_search.genai, "Client", fake)
    res = asyncio.run(shoe_search.search_shoes(["Brooks Ghost 18"], None, date(2026, 9, 1)))
    assert len(fake.calls) == 2 and res["model"] == "lite" and not res["grounded"]
    assert res["shoes"][0]["sources"] == [] and not res["shoes"][0]["grounded"]

    # Malformed JSON on both models -> graceful error text from the tool, nothing cached.
    fake = _FakeGenai({"lite": ['{"shoes": [}'], "fb": [TimeoutError()]}, grounded={"lite": True})
    monkeypatch.setattr(shoe_search.genai, "Client", fake)
    out = asyncio.run(lookup_shoes(runner.ctx(), models=["Brooks Ghost 18"]))
    assert out.startswith("Error: Live running shoe lookup is temporarily unavailable.")
    assert runner.shoe_specs_cache == {}
