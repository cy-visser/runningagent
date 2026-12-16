"""Behavioural tests for `features/shoe_advisor` and `integrations/shoe_search`."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta, timezone
from types import SimpleNamespace

from google.genai import types
from google.genai.errors import APIError
import pytest

from running_coach.features.shoe_advisor import lookup_shoes_tool
from running_coach.features.shoe_advisor.helpers.shoe_cache import (
    SHOE_CACHE_SCHEMA_VERSION,
    shoe_slug,
)
from running_coach.features.shoe_advisor.lookup_shoes_tool import lookup_shoes
from running_coach.integrations import shoe_search


def test_lookup_shoes_caches_canonical_and_alias_and_reuses_on_repeat(runner):
    runner.shoe_spec_overrides["Adios Pro 5"] = {
        "requested_name": "Adios Pro 5",
        "canonical_name": "Adidas Adizero Adios Pro 5",
        "release_status": "current",
        "summary": (
            "**Adidas Adizero Adios Pro 5** (2026, current, race_supershoe, neutral): "
            "Drop 6mm (lab 6.3mm) | Stack 39/33mm | 190g | "
            "Foam: Lightstrike Pro | Plate: Carbon rods | Ride: Responsive racer."
        ),
        "sources": ["RunRepeat", "Doctors of Running"],
        "grounded": True,
        "model": "gemini-3.5-flash-lite",
    }

    ctx = runner.ctx()
    first = asyncio.run(lookup_shoes(ctx, models=["Adios Pro 5"]))
    assert len(runner.shoe_search_calls) == 1
    assert "### Verified Shoe Specs" in first
    assert "**Adidas Adizero Adios Pro 5**" in first
    assert "Drop 6mm (lab 6.3mm)" in first
    assert "[RunRepeat, Doctors of Running]" in first

    # Both canonical and requested alias slugs were cached under v4.
    assert SHOE_CACHE_SCHEMA_VERSION == 4
    assert runner.shoe_specs_cache["adidas_adizero_adios_pro_5"]["schema_version"] == SHOE_CACHE_SCHEMA_VERSION
    assert "adios_pro_5" in runner.shoe_specs_cache

    # Repeat lookup by alias or canonical name hits Firestore cache with zero live search calls.
    second = asyncio.run(lookup_shoes(ctx, models=["Adios Pro 5"]))
    third = asyncio.run(lookup_shoes(ctx, models=["Adidas Adizero Adios Pro 5"]))
    assert len(runner.shoe_search_calls) == 1
    assert "Drop 6mm (lab 6.3mm)" in second
    assert "Drop 6mm (lab 6.3mm)" in third


def test_lookup_shoes_ignores_legacy_cache_fails_closed_on_ungrounded_and_aggregates_span(runner, monkeypatch):
    now_utc = runner.now.replace(tzinfo=timezone.utc)
    # Legacy v1/v2/v3 docs must all be ignored as misses under v4.
    runner.shoe_specs_cache["brooks_ghost_18"] = {
        "schema_version": 3,
        "fetched_at": now_utc.isoformat(),
        "requested_name": "Brooks Ghost 18",
        "canonical_name": "Brooks Ghost 18",
        "release_status": "current",
        "summary": "**Brooks Ghost 18** (2025, current): Drop 12mm | Stack 37/25mm | 289g",
        "sources": ["RunRepeat"],
    }
    runner.shoe_spec_overrides["Ungrounded Shoe 1"] = {
        "requested_name": "Ungrounded Shoe 1",
        "canonical_name": "Ungrounded Shoe 1",
        "release_status": "current",
        "summary": "**Ungrounded Shoe 1** (2026, current): Drop 4mm | Fake EnergyRim",
        "sources": [],
        "search_queries": [],
        "grounded": False,
        "model": "gemini-3.5-flash-lite",
    }
    runner.shoe_spec_overrides["Adios Pro 5"] = {
        "requested_name": "Adios Pro 5",
        "canonical_name": "Adidas Adizero Adios Pro 5",
        "release_status": "current",
        "summary": "**Adidas Adizero Adios Pro 5** (2026, current, racing, neutral): Drop 4mm | 175g",
        "sources": [],
        "search_queries": ["Adidas Adios Pro 5 specs", "Adidas Adios Pro 6 release date"],
        "grounded": True,
        "model": "gemini-3.5-flash-lite",
    }
    runner.shoe_spec_overrides["Imaginary Shoe 99"] = {
        "requested_name": "Imaginary Shoe 99",
        "canonical_name": "Imaginary Shoe 99",
        "release_status": "unknown",
        "summary": "**Imaginary Shoe 99** (unknown): Not found",
        "sources": ["RunRepeat"],
        "search_queries": ["Imaginary Shoe 99"],
        "grounded": True,
        "model": "gemini-3.5-flash-lite",
    }
    runner.shoe_discovery_response = {
        "text": "- **Hallucinated Racer 9** (2026): Drop 4mm | Fake EnergyRim",
        "sources": [],
        "search_queries": [],
        "grounded": False,
        "model": "gemini-3.5-flash-lite",
    }

    recorded_attrs: dict[str, object] = {}

    class FakeSpan:
        def set_attribute(self, key: str, value: object) -> None:
            recorded_attrs[key] = value

    monkeypatch.setattr(lookup_shoes_tool.trace, "get_current_span", lambda: FakeSpan())

    out = asyncio.run(
        lookup_shoes(
            runner.ctx(),
            models=["Brooks Ghost 18", "Adios Pro 5", "Ungrounded Shoe 1", "Imaginary Shoe 99"],
            query="2026 marathon super shoe",
        )
    )
    assert runner.shoe_search_calls == [
        ("specs", ["Brooks Ghost 18", "Adios Pro 5", "Ungrounded Shoe 1", "Imaginary Shoe 99"]),
        ("discovery", "2026 marathon super shoe"),
    ]
    assert "Drop 10mm (lab 10.2mm)" in out
    # Search-query-backed chunkless result IS surfaced with [Google Search] AND cached for 7d (short TTL).
    assert "**Adidas Adizero Adios Pro 5**" in out
    assert "[Google Search]" in out
    assert shoe_slug("Adidas Adizero Adios Pro 5") in runner.shoe_specs_cache
    assert runner.shoe_specs_cache[shoe_slug("Adidas Adizero Adios Pro 5")]["sources"] == []
    assert runner.shoe_specs_cache[shoe_slug("Adidas Adizero Adios Pro 5")]["search_queries"] == [
        "Adidas Adios Pro 5 specs",
        "Adidas Adios Pro 6 release date",
    ]
    # Fail-closed: truly ungrounded (0 chunks AND 0 queries) NEVER reaches the coach or cache.
    assert "Fake EnergyRim" not in out
    assert "Hallucinated Racer 9" not in out
    assert "no verifiable sources for Ungrounded Shoe 1" in out
    assert 'no verifiable sources for "2026 marathon super shoe"' in out
    # Ghost 18 upgraded to v3 grounded cache; ungrounded & unknown were NOT written to cache.
    assert runner.shoe_specs_cache["brooks_ghost_18"]["schema_version"] == SHOE_CACHE_SCHEMA_VERSION
    assert shoe_slug("Ungrounded Shoe 1") not in runner.shoe_specs_cache
    assert shoe_slug("Imaginary Shoe 99") not in runner.shoe_specs_cache
    # Aggregated OTel attributes reflect all 5 live calls accurately with zero overwrite race.
    assert recorded_attrs["shoe_advisor.cache_hits"] == 0
    assert recorded_attrs["shoe_advisor.cache_misses"] == 4
    assert recorded_attrs["shoe_advisor.grounded_calls"] == 3
    assert recorded_attrs["shoe_advisor.ungrounded_calls"] == 2
    assert recorded_attrs["shoe_advisor.sources_total"] == 3
    assert recorded_attrs["shoe_advisor.search_queries_total"] == 4
    assert recorded_attrs["shoe_advisor.auto_successors"] == 0
    assert recorded_attrs["shoe_advisor.search_models"] == "gemini-3.5-flash-lite"

    # Repeat lookup within 7d hits cache with [Google Search] provenance and zero live calls; expired at 10d.
    runner.shoe_search_calls.clear()
    cached_ap5 = asyncio.run(lookup_shoes(runner.ctx(), models=["Adios Pro 5"]))
    assert runner.shoe_search_calls == []
    assert "[Google Search]" in cached_ap5
    runner.shoe_specs_cache[shoe_slug("Adios Pro 5")]["fetched_at"] = (now_utc - timedelta(days=10)).isoformat()
    asyncio.run(lookup_shoes(runner.ctx(), models=["Adios Pro 5"]))
    assert runner.shoe_search_calls == [("specs", ["Adios Pro 5"])]

    # If ALL requested lookups return ungrounded with no cache -> explicit Error telling coach not to guess.
    all_ungrounded = asyncio.run(lookup_shoes(runner.ctx(), models=["Ungrounded Shoe 1"]))
    assert all_ungrounded.startswith("Error:")
    assert "Do NOT guess" in all_ungrounded


def test_lookup_shoes_auto_follows_superseded_newest_first_and_skips_unversioned_cache_alias(runner, monkeypatch):
    # Unversioned line ("Brooks Hyperion Elite") resolves Brooks Hyperion Elite 6 and caches ONLY versioned slug.
    runner.shoe_spec_overrides["Brooks Hyperion Elite"] = {
        "requested_name": "Brooks Hyperion Elite",
        "canonical_name": "Brooks Hyperion Elite 6",
        "release_status": "current",
        "superseded_by": None,
        "summary": "**Brooks Hyperion Elite 6** (2026, current, racing, neutral): Drop 7mm (lab 10.6mm) | 192g",
        "sources": ["RunRepeat"],
        "search_queries": ["Brooks Hyperion Elite latest 2026"],
        "grounded": True,
        "model": "gemini-3.5-flash-lite",
    }
    out_unversioned = asyncio.run(lookup_shoes(runner.ctx(), models=["Brooks Hyperion Elite"]))
    assert "**Brooks Hyperion Elite 6**" in out_unversioned
    assert "brooks_hyperion_elite_6" in runner.shoe_specs_cache
    assert "brooks_hyperion_elite" not in runner.shoe_specs_cache

    # Superseded models auto-follow their newest successor (deduped across 4/4 PB/5) and render newest FIRST.
    runner.shoe_specs_cache.clear()
    runner.shoe_search_calls.clear()
    runner.shoe_spec_overrides.clear()
    for ver, sup_text in (("4", "Hyperion Elite 6"), ("4 PB", "Hyperion Elite 6"), ("5", "Brooks Hyperion Elite 6")):
        name = f"Brooks Hyperion Elite {ver}"
        runner.shoe_spec_overrides[name] = {
            "requested_name": name,
            "canonical_name": name,
            "release_status": "superseded",
            "superseded_by": "Brooks Hyperion Elite 6",
            "summary": f"**{name}** (2025, superseded by {sup_text}, racing, neutral): Drop 8mm",
            "sources": ["RunRepeat"],
            "search_queries": [name],
            "grounded": True,
            "model": "gemini-3.5-flash-lite",
        }
    runner.shoe_spec_overrides["Brooks Hyperion Elite 6"] = {
        "requested_name": "Brooks Hyperion Elite 6",
        "canonical_name": "Brooks Hyperion Elite 6",
        "release_status": "current",
        "superseded_by": None,
        "summary": "**Brooks Hyperion Elite 6** (2026, current, racing, neutral): Drop 7mm (lab 10.6mm) | 192g",
        "sources": ["RunRepeat"],
        "search_queries": ["Brooks Hyperion Elite 6"],
        "grounded": True,
        "model": "gemini-3.5-flash-lite",
    }

    recorded_attrs: dict[str, object] = {}

    class FakeSpan:
        def set_attribute(self, key: str, value: object) -> None:
            recorded_attrs[key] = value

    monkeypatch.setattr(lookup_shoes_tool.trace, "get_current_span", lambda: FakeSpan())

    out = asyncio.run(
        lookup_shoes(
            runner.ctx(),
            models=["Brooks Hyperion Elite 4", "Brooks Hyperion Elite 4 PB", "Brooks Hyperion Elite 5"],
        )
    )
    assert runner.shoe_search_calls == [
        ("specs", ["Brooks Hyperion Elite 4", "Brooks Hyperion Elite 4 PB", "Brooks Hyperion Elite 5"]),
        ("specs", ["Brooks Hyperion Elite 6"]),
    ]
    assert "### Current-Generation Models (Newest)" in out
    assert out.index("### Current-Generation Models (Newest)") < out.index("### Verified Shoe Specs")
    assert out.index("**Brooks Hyperion Elite 6**") < out.index("**Brooks Hyperion Elite 4**")
    assert recorded_attrs["shoe_advisor.auto_successors"] == 1

    # Target-only gating: when `query` IS set OR primary `models[0]` is `current`, skip Wave-2 auto-successor!
    runner.shoe_specs_cache.clear()
    runner.shoe_search_calls.clear()
    with_query = asyncio.run(
        lookup_shoes(runner.ctx(), models=["Brooks Hyperion Elite 4"], query="2026 carbon racer")
    )
    assert runner.shoe_search_calls == [
        ("specs", ["Brooks Hyperion Elite 4"]),
        ("discovery", "2026 carbon racer"),
        ("specs", ["Saucony Endorphin Speed 5"]),
    ]
    assert "### Current-Generation Models (Newest)" not in with_query
    assert "Brooks Hyperion Elite 6" not in with_query

    runner.shoe_specs_cache.clear()
    runner.shoe_search_calls.clear()
    current_primary = asyncio.run(
        lookup_shoes(runner.ctx(), models=["Brooks Hyperion Elite 6", "Brooks Hyperion Elite 4"])
    )
    assert runner.shoe_search_calls == [("specs", ["Brooks Hyperion Elite 6", "Brooks Hyperion Elite 4"])]
    assert "### Current-Generation Models (Newest)" not in current_primary

    # When the newest successor is ALREADY in `models`, no redundant auto-successor call happens.
    runner.shoe_search_calls.clear()
    runner.shoe_spec_overrides["Adidas Adios Pro 4"] = {
        "requested_name": "Adidas Adios Pro 4",
        "canonical_name": "Adidas Adizero Adios Pro 4",
        "release_status": "superseded",
        "superseded_by": "Adidas Adizero Adios Pro 5",
        "summary": "**Adidas Adizero Adios Pro 4** (2024, superseded by Adidas Adizero Adios Pro 5): Drop 6mm",
        "sources": ["RunRepeat"],
        "search_queries": ["Adios Pro 4"],
        "grounded": True,
        "model": "gemini-3.5-flash-lite",
    }
    runner.shoe_spec_overrides["Adidas Adios Pro 5"] = {
        "requested_name": "Adidas Adios Pro 5",
        "canonical_name": "Adidas Adizero Adios Pro 5",
        "release_status": "current",
        "superseded_by": None,
        "summary": "**Adidas Adizero Adios Pro 5** (2026, current): Drop 4mm (lab 5.6mm)",
        "sources": ["RunRepeat"],
        "search_queries": ["Adios Pro 5"],
        "grounded": True,
        "model": "gemini-3.5-flash-lite",
    }
    both = asyncio.run(lookup_shoes(runner.ctx(), models=["Adidas Adios Pro 4", "Adidas Adios Pro 5"]))
    assert runner.shoe_search_calls == [("specs", ["Adidas Adios Pro 4", "Adidas Adios Pro 5"])]
    assert "### Current-Generation Models (Newest)" not in both
    # Even within Verified Shoe Specs, current models sort ahead of superseded models.
    assert both.index("**Adidas Adizero Adios Pro 5**") < both.index("**Adidas Adizero Adios Pro 4**")


def test_lookup_shoes_respects_ttl_partial_failure_and_stale_v3_fallback(runner):
    now_utc = runner.now.replace(tzinfo=timezone.utc)
    # Current complete v3 cached 25 days ago -> fresh (30d TTL).
    runner.shoe_specs_cache["brooks_ghost_18"] = {
        "schema_version": SHOE_CACHE_SCHEMA_VERSION,
        "fetched_at": (now_utc - timedelta(days=25)).isoformat(),
        "requested_name": "Brooks Ghost 18",
        "canonical_name": "Brooks Ghost 18",
        "release_status": "current",
        "summary": "**Brooks Ghost 18** (2026, current): Drop 10mm | Stack 37.3/25.1mm | 289g",
        "sources": ["RunRepeat"],
    }
    # Sparse v3 doc missing Stack/Weight cached 10 days ago -> expired (7d short TTL).
    runner.shoe_specs_cache["sparse_racer_1"] = {
        "schema_version": SHOE_CACHE_SCHEMA_VERSION,
        "fetched_at": (now_utc - timedelta(days=10)).isoformat(),
        "requested_name": "Sparse Racer 1",
        "canonical_name": "Sparse Racer 1",
        "release_status": "current",
        "summary": "**Sparse Racer 1** (2026, current): Drop 8mm",
        "sources": ["RunRepeat"],
    }
    # Upcoming v3 cached 10 days ago -> expired (7d TTL).
    runner.shoe_specs_cache["proto_racer_x"] = {
        "schema_version": SHOE_CACHE_SCHEMA_VERSION,
        "fetched_at": (now_utc - timedelta(days=10)).isoformat(),
        "requested_name": "Proto Racer X",
        "canonical_name": "Proto Racer X",
        "release_status": "upcoming",
        "summary": "**Proto Racer X** (2027, upcoming): Drop 8mm | Stack 40/32mm | 195g",
        "sources": ["Doctors of Running"],
    }

    ctx = runner.ctx()
    res = asyncio.run(lookup_shoes(ctx, models=["Brooks Ghost 18", "Proto Racer X", "Sparse Racer 1"]))
    assert runner.shoe_search_calls == [("specs", ["Proto Racer X", "Sparse Racer 1"])]
    assert "Drop 10mm" in res

    # Partial failure AND ungrounded refresh both fall back to stale v3 grounded cache.
    runner.shoe_specs_cache["proto_racer_x"]["fetched_at"] = (now_utc - timedelta(days=35)).isoformat()
    runner.shoe_spec_overrides["Proto Racer X"] = {
        "requested_name": "Proto Racer X",
        "canonical_name": "Proto Racer X",
        "release_status": "current",
        "summary": "**Proto Racer X** (2027, current): Drop 2mm Hallucinated",
        "sources": [],
        "grounded": False,
        "model": "gemini-4-hydrogen",
    }
    runner.shoe_search_calls.clear()
    partial = asyncio.run(lookup_shoes(ctx, models=["Proto Racer X", "Asics Megablast"]))
    assert "Proto Racer X" in partial and "stale cache" in partial
    assert "Hallucinated" not in partial
    assert "Asics Megablast" in partial and "[RunRepeat, Doctors of Running]" in partial

    # Full outage with NO cached entry -> explicit Error telling coach not to guess.
    runner.shoe_search_error = shoe_search.ShoeSearchError("429 throttled")
    no_cache = asyncio.run(lookup_shoes(ctx, models=["Brand New Shoe 99"]))
    assert no_cache.startswith("Error:")
    assert "Do NOT guess" in no_cache


def test_lookup_shoes_runs_live_discovery_alongside_cached_models_and_defaults_to_rotation(runner):
    now_utc = runner.now.replace(tzinfo=timezone.utc)
    runner.shoe_specs_cache["brooks_ghost_18"] = {
        "schema_version": SHOE_CACHE_SCHEMA_VERSION,
        "fetched_at": now_utc.isoformat(),
        "requested_name": "Brooks Ghost 18",
        "canonical_name": "Brooks Ghost 18",
        "release_status": "current",
        "summary": "**Brooks Ghost 18** (2026, current): Drop 10mm | Stack 37.3/25.1mm | 289g",
        "sources": ["RunRepeat"],
    }
    ctx = runner.ctx()
    out = asyncio.run(
        lookup_shoes(
            ctx,
            models=["Brooks Ghost 18"],
            query="calf-friendly 8-10mm drop marathon racers",
        )
    )
    # First discovery hydrates Saucony Endorphin Speed 5 through canonical per-shoe lookup and caches it.
    assert runner.shoe_search_calls == [
        ("discovery", "calf-friendly 8-10mm drop marathon racers"),
        ("specs", ["Saucony Endorphin Speed 5"]),
    ]
    assert "### Verified Shoe Specs" in out
    assert "### Current-Year Shoe Options" in out
    assert "Saucony Endorphin Speed 5" in out
    assert "[RunRepeat, Doctors of Running]" in out
    assert "saucony_endorphin_speed_5" in runner.shoe_specs_cache

    # Repeat discovery with the same candidate hits Firestore cache (0 extra per-shoe live calls!).
    runner.shoe_search_calls.clear()
    repeat_out = asyncio.run(
        lookup_shoes(
            ctx,
            models=["Brooks Ghost 18"],
            query="calf-friendly 8-10mm drop marathon racers",
        )
    )
    assert runner.shoe_search_calls == [("discovery", "calf-friendly 8-10mm drop marathon racers")]
    assert "Saucony Endorphin Speed 5" in repeat_out

    # Calling with no args defaults to distinct shoes in user_profile.shoe_rotation.
    runner.shoe_search_calls.clear()
    rot_out = asyncio.run(lookup_shoes(ctx))
    assert runner.shoe_search_calls == [("specs", ["Superblast 2", "Takumi Sen"])]
    assert "Superblast 2" in rot_out and "Takumi Sen" in rot_out

    # No args + empty rotation -> concise guidance, zero search calls.
    runner.shoe_search_calls.clear()
    empty_out = asyncio.run(lookup_shoes(runner.ctx(profile={"firstname": "Alex"})))
    assert runner.shoe_search_calls == []
    assert "No shoe models specified" in empty_out


def test_shoe_search_sanitizer_and_widget_source_filter():
    # Reconciles lab drop (39.9 - 29.3 = 10.6mm != 7.6mm) and strips garbled ER 38.0% (< 45%).
    garbled_he6 = (
        "**Brooks Hyperion Elite 6** (2026, current, road_racing, neutral): "
        "Drop 7mm (lab 7.6mm) | Stack 40/33mm (lab 39.9/29.3mm) | 193g | "
        "DNA Gold PEBA (ER 38.0%) | Carbon SpeedVault+ plate"
    )
    cleaned_he6 = shoe_search._sanitize_spec_summary(garbled_he6)
    assert "Drop 7mm (lab 10.6mm)" in cleaned_he6
    assert "ER 38.0%" not in cleaned_he6
    assert "()" not in cleaned_he6

    # Strips empty segments (`| Wg |`), `--mm`, `Asker C ~X`, `lab H/F unverified`, and literal `/stiffness`.
    messy_nb = (
        "**New Balance FuelCell SuperComp Elite v6** (2026, current, racing, neutral): "
        "Drop 8mm (lab 8.0mm) | Stack 40/32mm (lab 38.5/--mm) | Wg | "
        "Foam (Infinion A-TPU, Asker C ~X, ER 80.4%) | Carbon plate/stiffness"
    )
    cleaned_nb = shoe_search._sanitize_spec_summary(messy_nb)
    assert "(lab 38.5mm heel)" in cleaned_nb
    assert "| Wg |" not in cleaned_nb
    assert "Asker C ~X" not in cleaned_nb
    assert "ER 80.4%" in cleaned_nb
    assert "plate/stiffness" not in cleaned_nb and "Carbon plate" in cleaned_nb

    # Keeps mathematically consistent lab drop untouched.
    good_ap4 = (
        "**Adidas Adios Pro 4** (2025, superseded by Adios Pro 5, racing, neutral): "
        "Drop 6mm (lab 8.1mm) | Stack 39/33mm (lab 36.6/28.5mm) | 200g"
    )
    assert shoe_search._sanitize_spec_summary(good_ap4) == good_ap4

    # Filters Google clock/weather widget titles from sources.
    assert shoe_search._friendly_source_label("Current time information in Copenhagen, DK.", None) is None
    assert shoe_search._friendly_source_label("irunfar.com", None) == "irunfar.com"


def test_shoe_search_lite_first_chunk_retries_error_failover_and_superseded_parsing(monkeypatch):
    monkeypatch.setenv("ONBOARDING_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("COACH_FALLBACK_MODEL", "gemini-4-hydrogen")

    assert shoe_search.SPEC_MAX_OUTPUT_TOKENS == 1024
    assert shoe_search.DISCOVERY_MAX_OUTPUT_TOKENS == 512

    recorded_calls: list[tuple[str, types.GenerateContentConfig, str]] = []
    ghost_429_done = {"done": False}
    he4_empty_count = {"n": 0}
    disc_calls = {"n": 0}

    def _chunk(title: str, uri: str = "https://vertexaisearch.cloud.google.com/redirect"):
        return SimpleNamespace(web=SimpleNamespace(title=title, uri=uri))

    grounded_meta = SimpleNamespace(
        grounding_chunks=[
            _chunk("Current time information in Copenhagen, DK."),
            _chunk("runrepeat.com"),
            _chunk("doctorsofrunning.com"),
            _chunk("www.runrepeat.com"),
        ],
        web_search_queries=["running shoe specs"],
    )
    chunkless_search_meta = SimpleNamespace(
        grounding_chunks=[],
        web_search_queries=["Adidas Adios Pro 5 specs", "Adidas Adios Pro 6 release date"],
    )
    truly_ungrounded_meta = SimpleNamespace(grounding_chunks=[], web_search_queries=[])

    class FakeModels:
        async def generate_content(self, *, model: str, contents: str, config: types.GenerateContentConfig):
            recorded_calls.append((model, config, contents))
            if model == "gemini-3.5-flash-lite" and "Ghost 18" in contents and not ghost_429_done["done"]:
                ghost_429_done["done"] = True
                raise APIError(429, {"error": {"message": "rate limited"}})
            if "Hyperion Elite 4 PB" in contents:
                he4_empty_count["n"] += 1
                if he4_empty_count["n"] == 1:
                    # 0 chunks AND 0 queries on attempt 1 -> retries once on gemini-3.5-flash-lite (LOW).
                    return SimpleNamespace(
                        text="**Brooks Hyperion Elite 4 PB** (2025, superseded by Hyperion Elite 6): Drop 8mm",
                        candidates=[SimpleNamespace(grounding_metadata=truly_ungrounded_meta)],
                    )
                return SimpleNamespace(
                    text=(
                        "**Brooks Hyperion Elite 4 PB** (2025, superseded by Hyperion Elite 6, racing, neutral): "
                        "Drop 8mm (lab 8.0mm) | Stack 40/32mm | 205g"
                    ),
                    candidates=[SimpleNamespace(grounding_metadata=grounded_meta)],
                )
            if "Adios Pro 5" in contents:
                # 0 chunks BUT web_search_queries is non-empty -> returns immediately in 1 call (no wasted retry!).
                return SimpleNamespace(
                    text="**Adidas Adizero Adios Pro 5** (2026, current, racing, neutral): Drop 4mm | Stack 39/35mm | 175g",
                    candidates=[SimpleNamespace(grounding_metadata=chunkless_search_meta)],
                )
            if "chunkless discovery" in contents:
                # Discovery 0 chunks WITH web_search_queries -> returns immediately in 1 call (no 18s MEDIUM retry!).
                return SimpleNamespace(
                    text="Saucony Endorphin Pro 5\nBrooks Hyperion Elite 6",
                    candidates=[SimpleNamespace(grounding_metadata=chunkless_search_meta)],
                )
            if "marathon racers" in contents:
                disc_calls["n"] += 1
                if disc_calls["n"] == 1:
                    # Discovery 0 chunks AND 0 queries -> retries once on gemini-3.5-flash-lite at LOW (max=512).
                    return SimpleNamespace(
                        text="Adidas Adizero Adios Pro 5",
                        candidates=[SimpleNamespace(grounding_metadata=truly_ungrounded_meta)],
                    )
                return SimpleNamespace(
                    text="Brooks Hyperion Elite 6\nNike Alphafly 4",
                    candidates=[SimpleNamespace(grounding_metadata=grounded_meta)],
                )
            text = "- **Brooks Ghost 18** (2026, current, daily_trainer, neutral): Drop 10mm | Stack 37.3/25.1mm | 289g"
            return SimpleNamespace(text=text, candidates=[SimpleNamespace(grounding_metadata=grounded_meta)])

    class FakeClient:
        def __init__(self, **kwargs):
            self.aio = self

        async def __aenter__(self):
            return SimpleNamespace(models=FakeModels())

        async def __aexit__(self, *args):
            return None

    monkeypatch.setattr(shoe_search.genai, "Client", FakeClient)

    res = asyncio.run(
        shoe_search.lookup_shoe_specs(
            ["Brooks Ghost 18", "Brooks Hyperion Elite 4 PB", "Adios Pro 5"],
            date(2026, 12, 13),
        )
    )
    assert res["failed"] == []
    by_req = {s["requested_name"]: s for s in res["shoes"]}
    # Ghost 18 hit 429 on 3.5-flash-lite -> error failover to gemini-4-hydrogen (widget source filtered out!).
    assert by_req["Brooks Ghost 18"]["model"] == "gemini-4-hydrogen"
    assert by_req["Brooks Ghost 18"]["sources"] == ["RunRepeat", "Doctors of Running"]
    # Hyperion Elite 4 PB had 0 chunks AND 0 queries -> retried on 3.5-flash-lite and normalized successor.
    assert by_req["Brooks Hyperion Elite 4 PB"]["model"] == "gemini-3.5-flash-lite"
    assert by_req["Brooks Hyperion Elite 4 PB"]["release_status"] == "superseded"
    assert by_req["Brooks Hyperion Elite 4 PB"]["superseded_by"] == "Brooks Hyperion Elite 6"
    # Adios Pro 5 had 0 chunks WITH web_search_queries -> 1 call only (no wasted retry!), grounded=True!
    ap5_calls = [c for c in recorded_calls if "Adios Pro 5" in c[2]]
    assert len(ap5_calls) == 1
    assert by_req["Adios Pro 5"]["model"] == "gemini-3.5-flash-lite"
    assert by_req["Adios Pro 5"]["grounded"] is True
    assert by_req["Adios Pro 5"]["sources"] == []
    assert len(by_req["Adios Pro 5"]["search_queries"]) == 2

    # Discovery with web_search_queries returns in 1 LOW call (no 18s MEDIUM retry!) and parses candidate names.
    disc_q_start = len(recorded_calls)
    disc_q = asyncio.run(shoe_search.discover_shoes("chunkless discovery 2026", date(2026, 12, 13)))
    assert disc_q["grounded"] is True
    assert disc_q["candidates"] == ["Saucony Endorphin Pro 5", "Brooks Hyperion Elite 6"]
    assert [(m, c.thinking_config.thinking_level, c.max_output_tokens) for m, c, _ in recorded_calls[disc_q_start:]] == [
        ("gemini-3.5-flash-lite", types.ThinkingLevel.LOW, 512),
    ]

    # Discovery with 0 chunks AND 0 queries retries once on 3.5-flash-lite at LOW (512).
    disc_start = len(recorded_calls)
    disc = asyncio.run(shoe_search.discover_shoes("2026 marathon racers", date(2026, 12, 13)))
    assert disc["grounded"] is True
    assert disc["model"] == "gemini-3.5-flash-lite"
    assert disc["candidates"] == ["Brooks Hyperion Elite 6", "Nike Alphafly 4"]
    disc_attempts = recorded_calls[disc_start:]
    assert [(m, c.thinking_config.thinking_level, c.max_output_tokens) for m, c, _ in disc_attempts] == [
        ("gemini-3.5-flash-lite", types.ThinkingLevel.LOW, 512),
        ("gemini-3.5-flash-lite", types.ThinkingLevel.LOW, 512),
    ]

    # Every call includes search-forcing system_instruction, plain text (no schema/temp), and google_search.
    for _, cfg, _ in recorded_calls:
        assert cfg.system_instruction and "google_search" in cfg.system_instruction
        assert cfg.response_schema is None
        assert cfg.response_mime_type is None
        assert cfg.temperature is None
        assert any(t.google_search is not None for t in (cfg.tools or []))

    # Empty text on primary triggers error failover to gemini-4-hydrogen instead of immediately raising.
    class EmptyThenFallbackModels:
        async def generate_content(self, *, model: str, contents: str, config):
            if model == "gemini-3.5-flash-lite":
                return SimpleNamespace(text="", candidates=[SimpleNamespace(grounding_metadata=grounded_meta)])
            return SimpleNamespace(
                text="- **Brooks Hyperion Elite 6** (2026, racing, neutral): Drop 7mm",
                candidates=[SimpleNamespace(grounding_metadata=grounded_meta)],
            )

    class EmptyThenFallbackClient(FakeClient):
        async def __aenter__(self):
            return SimpleNamespace(models=EmptyThenFallbackModels())

    monkeypatch.setattr(shoe_search.genai, "Client", EmptyThenFallbackClient)
    rescued = asyncio.run(shoe_search.discover_shoes("2026 marathon racers", date(2026, 12, 13)))
    assert rescued["model"] == "gemini-4-hydrogen" and "Hyperion Elite 6" in rescued["text"]

    # Exhausting both models raises ShoeSearchError.
    class AlwaysTimeoutModels:
        async def generate_content(self, *, model: str, contents: str, config):
            raise TimeoutError()

    class AlwaysTimeoutClient(FakeClient):
        async def __aenter__(self):
            return SimpleNamespace(models=AlwaysTimeoutModels())

    monkeypatch.setattr(shoe_search.genai, "Client", AlwaysTimeoutClient)
    with pytest.raises(shoe_search.ShoeSearchError):
        asyncio.run(shoe_search.discover_shoes("2026 marathon racers", date(2026, 12, 13)))


def test_lookup_shoes_drops_redundant_spec_query_and_hydrates_and_upgrades_discovery(runner, monkeypatch):
    now_utc = runner.now.replace(tzinfo=timezone.utc)
    # 1. Redundant model-spec query is dropped when `models` already names the shoe (saves discovery call + tokens).
    runner.shoe_spec_overrides["Adidas Adizero EVO SL 2"] = {
        "requested_name": "Adidas Adizero EVO SL 2",
        "canonical_name": "Adidas Adizero EVO SL 2",
        "release_status": "current",
        "summary": (
            "**Adidas Adizero EVO SL 2** (2026, current, daily trainer, stable_neutral): "
            "Drop 6mm (lab 6.9mm) | Stack 39/33mm (lab 37.2/30.3mm) | 220g | Lightstrike Pro"
        ),
        "sources": ["RunRepeat"],
        "search_queries": ["Adidas Adizero EVO SL 2"],
        "grounded": True,
        "model": "gemini-3.5-flash-lite",
    }
    res_named = asyncio.run(
        lookup_shoes(
            runner.ctx(),
            models=["Adidas Adizero EVO SL 2"],
            query="Adidas Adizero EVO SL 2 specs drop stack weight foam",
        )
    )
    assert runner.shoe_search_calls == [("specs", ["Adidas Adizero EVO SL 2"])]
    assert "### Current-Year Shoe Options" not in res_named
    assert "Drop 6mm (lab 6.9mm)" in res_named

    # Non-redundant open or alternative queries are preserved.
    assert lookup_shoes_tool._is_redundant_spec_query(
        "Adidas Adizero EVO SL 2 2026 specs drop stack weight", ["Adidas Adizero EVO SL 2"]
    )
    assert not lookup_shoes_tool._is_redundant_spec_query(
        "alternatives to Saucony Endorphin Speed 5", ["Saucony Endorphin Speed 5"]
    )
    assert not lookup_shoes_tool._is_redundant_spec_query(
        "low calf load fast carbon marathon race shoe", ["Asics Metaspeed Edge Tokyo"]
    )

    # 2. Discovery candidates hydrate from Firestore cache, dedupe against `models`, and auto-upgrade superseded picks.
    runner.shoe_search_calls.clear()
    runner.shoe_specs_cache["brooks_ghost_18"] = {
        "schema_version": SHOE_CACHE_SCHEMA_VERSION,
        "fetched_at": now_utc.isoformat(),
        "requested_name": "Brooks Ghost 18",
        "canonical_name": "Brooks Ghost 18",
        "release_status": "current",
        "summary": "**Brooks Ghost 18** (2026, current, daily trainer, neutral): Drop 10mm (lab 12.2mm) | Stack 37.3/25.1mm | 289g",
        "sources": ["RunRepeat"],
    }
    runner.shoe_specs_cache["adidas_adizero_adios_pro_5"] = {
        "schema_version": SHOE_CACHE_SCHEMA_VERSION,
        "fetched_at": now_utc.isoformat(),
        "requested_name": "Adidas Adizero Adios Pro 5",
        "canonical_name": "Adidas Adizero Adios Pro 5",
        "release_status": "current",
        "summary": "**Adidas Adizero Adios Pro 5** (2026, current, racing, neutral): Drop 4mm (lab 5.6mm) | Stack 39/35mm (lab 35.6/30.0mm) | 177g",
        "sources": ["RunRepeat"],
    }
    runner.shoe_discovery_response = {
        "candidates": ["Brooks Ghost 18", "Adidas Adizero Adios Pro 5", "Asics Magic Speed 4"],
        "text": "",
        "sources": ["RunRepeat"],
        "search_queries": ["2026 tempo and marathon shoes"],
        "grounded": True,
        "model": "gemini-3.5-flash-lite",
    }
    runner.shoe_spec_overrides["Asics Magic Speed 4"] = {
        "requested_name": "Asics Magic Speed 4",
        "canonical_name": "ASICS Magic Speed 4",
        "release_status": "superseded",
        "superseded_by": "ASICS Magic Speed 5",
        "summary": "**ASICS Magic Speed 4** (2024, superseded by Magic Speed 5, tempo, neutral): Drop 8mm | Stack 43.5/35.5mm | 242g",
        "sources": ["RunRepeat"],
        "search_queries": ["Asics Magic Speed 5 release date"],
        "grounded": True,
        "model": "gemini-3.5-flash-lite",
    }
    runner.shoe_spec_overrides["ASICS Magic Speed 5"] = {
        "requested_name": "ASICS Magic Speed 5",
        "canonical_name": "ASICS Magic Speed 5",
        "release_status": "current",
        "superseded_by": None,
        "summary": "**ASICS Magic Speed 5** (2026, current, tempo, neutral): Drop 8mm (lab 8.2mm) | Stack 44/36mm | 232g",
        "sources": ["RunRepeat"],
        "search_queries": ["ASICS Magic Speed 5 specs"],
        "grounded": True,
        "model": "gemini-3.5-flash-lite",
    }

    recorded_attrs: dict[str, object] = {}

    class FakeSpan:
        def set_attribute(self, key: str, value: object) -> None:
            recorded_attrs[key] = value

    monkeypatch.setattr(lookup_shoes_tool.trace, "get_current_span", lambda: FakeSpan())
    out = asyncio.run(
        lookup_shoes(runner.ctx(), models=["Brooks Ghost 18"], query="fast 2026 marathon and tempo shoes")
    )
    # Ghost 18 deduped, Adios Pro 5 served from Firestore cache (0 live calls), Magic Speed 4 auto-upgraded to Magic Speed 5!
    assert runner.shoe_search_calls == [
        ("discovery", "fast 2026 marathon and tempo shoes"),
        ("specs", ["Asics Magic Speed 4"]),
        ("specs", ["ASICS Magic Speed 5"]),
    ]
    assert recorded_attrs["shoe_advisor.discovery_hydrated"] == 2
    assert "### Current-Year Shoe Options" in out
    options_section = out.split("### Current-Year Shoe Options", 1)[1]
    assert "**Adidas Adizero Adios Pro 5**" in options_section
    assert "Drop 4mm (lab 5.6mm)" in options_section
    assert "**ASICS Magic Speed 5**" in options_section
    assert "Magic Speed 4" not in options_section
    assert "Brooks Ghost 18" not in options_section
    assert "asics_magic_speed_5" in runner.shoe_specs_cache


def test_shoe_search_completeness_retry_discovery_sanitizer_and_prompts(monkeypatch):
    # Sanitizer strips non-numeric Stack placeholders (`Stack Max/Max`, `Stack Max/High`) and `unverified` segments.
    messy_disc = (
        "- **Adidas Adizero Adios Pro 5** (2026, Race Day, Neutral): Drop unverified | Stack Max/Max | "
        "Weight unverified | Lightstrike Pro Evo | EnergyRim Carbon\n"
        "- **Adidas Adizero Boston 13** (2026, Tempo, Neutral): Drop 7mm | Stack Max/High | 240g | Lightstrike Pro"
    )
    cleaned_disc = shoe_search._sanitize_discovery_text(messy_disc)
    assert "Stack Max/Max" not in cleaned_disc
    assert "Stack Max/High" not in cleaned_disc
    assert "unverified" not in cleaned_disc.lower()
    assert "240g" in cleaned_disc and "Drop 7mm" in cleaned_disc

    # Candidate parser handles plain names, bullets, numbered lines, bolded specs, hyphenated names, and skips headers.
    parsed = shoe_search.parse_discovery_candidates(
        "Here are the top 3:\n"
        "1. ASICS Gel-Nimbus 28 - plush daily\n"
        "- **Saucony Endorphin Speed 6** (2026, tempo): Drop 8mm\n"
        "Adidas Adizero EVO SL 2\n"
        "Sources: RunRepeat\n",
        limit=3,
    )
    assert parsed == ["ASICS Gel-Nimbus 28", "Saucony Endorphin Speed 6", "Adidas Adizero EVO SL 2"]

    # Completeness retry fires once when a grounded current shoe omits numeric Stack/Weight.
    meta = SimpleNamespace(
        grounding_chunks=[SimpleNamespace(web=SimpleNamespace(title="runrepeat.com", uri="https://runrepeat.com"))],
        web_search_queries=["Adidas Adizero Boston 13 specs"],
    )
    calls = {"n": 0}

    class SparseThenCompleteModels:
        async def generate_content(self, *, model: str, contents: str, config):
            calls["n"] += 1
            if calls["n"] == 1:
                return SimpleNamespace(
                    text="**Adidas Adizero Boston 13** (2025, current, tempo, neutral): Drop 6mm | Stack Max/High",
                    candidates=[SimpleNamespace(grounding_metadata=meta)],
                )
            return SimpleNamespace(
                text="**Adidas Adizero Boston 13** (2025, current, tempo, neutral): Drop 6mm (lab 6.0mm) | Stack 36/30mm (lab 34.3/28.3mm) | 260g | Lightstrike Pro",
                candidates=[SimpleNamespace(grounding_metadata=meta)],
            )

    class SparseClient:
        def __init__(self, **kwargs):
            self.aio = self

        async def __aenter__(self):
            return SimpleNamespace(models=SparseThenCompleteModels())

        async def __aexit__(self, *args):
            return None

    monkeypatch.setattr(shoe_search.genai, "Client", SparseClient)
    res = asyncio.run(shoe_search.lookup_shoe_specs(["Adidas Adizero Boston 13"], date(2026, 12, 13)))
    assert calls["n"] == 2
    rec = res["shoes"][0]
    assert shoe_search.has_core_specs(rec["summary"])
    assert "Stack 36/30mm (lab 34.3/28.3mm)" in rec["summary"]
    assert "260g" in rec["summary"]

    # Sanitizer strips `(lab --mm)`, `(lab --/--mm)`, and literal echoed template placeholders.
    messy_v4 = (
        "**Puma Deviate Nitro Elite 4** (2026, current, racing, neutral): Drop 8mm (lab --mm) | "
        "Stack 40/32mm (lab --/--mm) | 170g | Nitro Elite foam | Carbon plate | "
        "Mechanics: rocker, base width, torsional stability"
    )
    cleaned_v4 = shoe_search._sanitize_spec_summary(messy_v4)
    assert "(lab --" not in cleaned_v4
    assert "Mechanics: rocker, base width" not in cleaned_v4
    assert "Drop 8mm | Stack 40/32mm | 170g" in cleaned_v4

    # Prompts enforce objective mechanics + successor/RunRepeat lab checks; docstring forbids guessed models; SKILL.md enforces consistency.
    single_prompt = shoe_search._build_single_spec_prompt("Adidas Adizero EVO SL", date(2026, 12, 13))
    assert "successor" in single_prompt and "RunRepeat lab measurements" in single_prompt
    assert "ONLY objective specs" in single_prompt and "never invent subjective calf-load verdicts" in single_prompt
    disc_prompt = shoe_search._build_discovery_prompt("tempo shoe", date(2026, 12, 13))
    assert "EVO SL 2" in disc_prompt and "3 shoe model names" in disc_prompt
    assert "ONLY for runner-named shoes" in (lookup_shoes.__doc__ or "")
    assert "never guess picks" in (lookup_shoes.__doc__ or "")
    from running_coach.coach.coaching.model_callbacks import get_skill_instructions
    skill_text = get_skill_instructions("shoe-advisor") or ""
    assert 'never write "unverified"' in skill_text
    assert "never reject one full-carbon shoe for plate rigidity while recommending another" in skill_text


def test_shoe_search_normalizes_brand_word_in_drop_without_retry(monkeypatch):
    from running_coach.features.shoe_advisor.helpers.shoe_cache import ttl_days_for

    # Trace 5e87a7#01: `Drop Asics 5mm` normalizes before lab-drop reconciliation and core-spec scoring.
    raw = (
        "**Asics Metaspeed Edge Tokyo** (2025, current, racing, neutral): "
        "Drop Asics 5mm (lab 5mm) | Stack 39.5/34.5mm (lab 38.9/32.0mm) | 170g | FF Leap"
    )
    cleaned = shoe_search._sanitize_spec_summary(raw)
    assert "Drop 5mm (lab 6.9mm)" in cleaned
    assert shoe_search.has_core_specs(cleaned)
    assert "Drop 6mm (lab 6.2mm)" in shoe_search._sanitize_spec_summary("Drop New Balance 6mm (lab 6.2mm)")
    assert "Drop lab 5mm" in shoe_search._sanitize_spec_summary("Drop lab 5mm")

    # Prompts no longer use `<brand>` inside `Drop ...mm`.
    for prompt in (
        shoe_search._build_single_spec_prompt("Asics Metaspeed Edge Tokyo", date(2026, 12, 13)),
        shoe_search._build_completeness_retry_prompt("Asics Metaspeed Edge Tokyo", "partial", date(2026, 12, 13)),
    ):
        assert "Drop <X>mm (lab <Y>mm)" in prompt
        assert "Drop <brand>mm" not in prompt

    # Zero completeness retries and full 30-day TTL when the model emits `Drop Asics 5mm (lab 6.9mm)`.
    meta = SimpleNamespace(
        grounding_chunks=[SimpleNamespace(web=SimpleNamespace(title="runrepeat.com", uri="https://runrepeat.com"))],
        web_search_queries=["Asics Metaspeed Edge Tokyo runrepeat"],
    )
    calls = {"n": 0}

    class BrandDropModels:
        async def generate_content(self, *, model: str, contents: str, config):
            calls["n"] += 1
            return SimpleNamespace(
                text=(
                    "**Asics Metaspeed Edge Tokyo** (2025, current, racing, neutral): "
                    "Drop Asics 5mm (lab 6.9mm) | Stack 39.5/34.5mm (lab 38.9/32.0mm) | 170g | FF Leap"
                ),
                candidates=[SimpleNamespace(grounding_metadata=meta)],
            )

    class BrandDropClient:
        def __init__(self, **kwargs):
            self.aio = self

        async def __aenter__(self):
            return SimpleNamespace(models=BrandDropModels())

        async def __aexit__(self, *args):
            return None

    monkeypatch.setattr(shoe_search.genai, "Client", BrandDropClient)
    res = asyncio.run(shoe_search.lookup_shoe_specs(["Asics Metaspeed Edge Tokyo"], date(2026, 12, 13)))
    assert calls["n"] == 1
    rec = res["shoes"][0]
    assert "Drop 5mm (lab 6.9mm)" in rec["summary"]
    assert shoe_search.has_core_specs(rec["summary"])
    assert ttl_days_for(rec) == 30
