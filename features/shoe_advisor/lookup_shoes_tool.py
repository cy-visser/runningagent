"""Running shoe spec & current-year pick lookup tool for the `shoe-advisor` skill (one grounded call/lookup)."""

from __future__ import annotations

import logging
from typing import Any, Optional

from google.adk.tools import FunctionTool, ToolContext
from opentelemetry import trace

from ...integrations import shoe_search
from ...shared.dates import get_now_utc, get_today_date
from .helpers.shoe_cache import load_cached_models, persist_specs, shoe_slug
from .helpers.shoe_summary_text import format_shoe_lookup_summary

logger = logging.getLogger(__name__)

MAX_MODELS = 5
MAX_PICKS = 3
MAX_SUCCESSORS = 2

_NO_SOURCES_ERROR = (
    "Error: Live web search returned no verifiable running shoe sources right now. "
    "Do NOT guess shoe specs, drops, or release versions from memory—tell the runner "
    "you could not verify current shoe data right now."
)
_UNAVAILABLE_ERROR = (
    "Error: Live running shoe lookup is temporarily unavailable. "
    "Do NOT guess shoe specs, drops, or release versions from memory—tell the runner "
    "you could not verify current shoe data right now."
)
_SPEC_FILLER_TOKENS = frozenset({
    "spec", "specs", "specification", "specifications",
    "drop", "heel", "forefoot", "stack", "height", "weight", "mass",
    "foam", "midsole", "plate", "stiffness", "rocker", "ride", "stability",
    "review", "reviews", "lab", "runrepeat", "release", "released", "date",
    "status", "version", "model", "models", "info", "details", "data", "stats",
    "shoe", "shoes", "running", "current", "latest", "newest", "check", "verify",
    "for", "the", "of", "and", "in", "on", "mm", "g",
})

Resolved = list[tuple[dict[str, Any], bool]]


def _dedupe_models(raw: Optional[list[str]]) -> list[str]:
    by_slug: dict[str, str] = {}
    for item in raw or []:
        clean = str(item or "").strip()
        if shoe_slug(clean):
            by_slug.setdefault(shoe_slug(clean), clean)
    return list(by_slug.values())[:MAX_MODELS]


def _rotation_models(profile: dict[str, Any]) -> list[str]:
    rotation = profile.get("shoe_rotation")
    return _dedupe_models([str(v) for v in rotation.values() if v]) if isinstance(rotation, dict) else []


def _is_redundant_spec_query(query: Optional[str], models: list[str]) -> bool:
    """True when `query` only restates requested `models` plus generic spec words (no discovery intent)."""
    if not query or not models:
        return False
    model_tokens = {tok for m in models for tok in shoe_slug(m).split("_")}
    q_tokens = [tok for tok in shoe_slug(query).split("_") if tok]
    return bool(q_tokens) and all(
        tok in model_tokens or tok in _SPEC_FILLER_TOKENS or (len(tok) == 4 and tok.isdigit() and tok.startswith("20"))
        for tok in q_tokens
    )


def _name_key(name: str) -> tuple[frozenset[str], tuple[str, ...]]:
    parts = [tok for tok in shoe_slug(name).split("_") if tok]
    return frozenset(parts), tuple(tok for tok in parts if tok.isdigit())


def _same_model(a: str, b: str) -> bool:
    """Same version numbers and one name's tokens contain the other's (e.g. 'Endorphin Speed 5' ~ 'Saucony …')."""
    (ta, na), (tb, nb) = _name_key(a), _name_key(b)
    return bool(ta and tb) and na == nb and (ta <= tb or tb <= ta)


def _rec_names(rec: dict[str, Any]) -> list[str]:
    return [str(rec.get(k) or "") for k in ("requested_name", "canonical_name") if rec.get(k)]


def _match(name: str, records: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    for exact in (True, False):
        for rec in records:
            if any((shoe_slug(n) == shoe_slug(name)) if exact else _same_model(n, name) for n in _rec_names(rec)):
                return rec
    return None


def _resolve(
    names: list[str], fresh: dict[str, Any], stale: dict[str, Any], fetched: list[dict[str, Any]]
) -> tuple[Resolved, list[str], list[str]]:
    """Fresh cache -> grounded live record -> stale cache; returns `(resolved, unverified, missing)`."""
    resolved: Resolved = []
    unverified: list[str] = []
    missing: list[str] = []
    for name in names:
        live = _match(name, fetched)
        if name in fresh:
            resolved.append((fresh[name], False))
        elif live is not None and live.get("grounded"):
            resolved.append((live, False))
        elif name in stale:
            resolved.append((stale[name], True))
        else:
            (unverified if live is not None else missing).append(name)
    return resolved, unverified, missing


def _not_covered(rec: dict[str, Any], covered: list[str]) -> bool:
    return not any(_same_model(n, c) for n in _rec_names(rec) for c in covered)


async def lookup_shoes(
    tool_context: ToolContext,
    models: Optional[list[str]] = None,
    query: Optional[str] = None,
) -> str:
    """ONE call/turn: `models` ONLY for runner-named shoes (<=5; never guess picks); `query` for open picks (omit for specs; pass both to compare + get picks)."""
    profile = tool_context.state.get("user_profile") or {}
    clean_models = _dedupe_models(models)
    clean_query = (query or "").strip() or None
    if _is_redundant_spec_query(clean_query, clean_models):
        clean_query = None
    if not clean_models and not clean_query:
        clean_models = _rotation_models(profile)
    if not clean_models and not clean_query:
        return "No shoe models specified and no shoe rotation is set on the runner's profile."

    today, now_utc = get_today_date(), get_now_utc()
    fresh, stale, misses = await load_cached_models(clean_models, now_utc) if clean_models else ({}, {}, [])

    # Cached superseded primary shoe (spec-only lookups): fetch its successor in the same single call.
    successor_names: list[str] = []
    primary = fresh.get(clean_models[0]) or stale.get(clean_models[0]) if clean_models else None
    if not clean_query and primary and primary.get("release_status") == "superseded":
        sup = str(primary.get("superseded_by") or "").strip()
        if sup and not any(_same_model(sup, m) for m in clean_models):
            successor_names = [sup]
    s_fresh, s_stale, s_misses = await load_cached_models(successor_names, now_utc) if successor_names else ({}, {}, [])

    span = trace.get_current_span()
    span.set_attribute("shoe_advisor.cache_hits", len(fresh) + len(s_fresh))
    span.set_attribute("shoe_advisor.cache_misses", len(misses) + len(s_misses))
    span.set_attribute("shoe_advisor.has_query", bool(clean_query))

    result: dict[str, Any] = {}
    failed = False
    if misses or s_misses or clean_query:
        try:
            result = await shoe_search.search_shoes(misses + s_misses, clean_query, today)
        except Exception as exc:
            logger.warning("Grounded shoe lookup failed for %s / %r: %s", misses + s_misses, clean_query, exc)
            failed = True
    grounded = bool(result.get("grounded"))
    shoes = [r for r in result.get("shoes") or [] if isinstance(r, dict)]
    live_successors = [r for r in result.get("successors") or [] if isinstance(r, dict)]
    picks = [r for r in result.get("picks") or [] if isinstance(r, dict)]
    if grounded:
        await persist_specs(shoes + live_successors + picks, now_utc)

    ordered_specs, unverified, missing = _resolve(clean_models, fresh, stale, shoes)
    successor_specs, _, _ = _resolve(successor_names, s_fresh, s_stale, shoes + live_successors)
    covered = clean_models + [n for rec, _ in ordered_specs + successor_specs for n in _rec_names(rec)]
    if not clean_query and grounded:
        for rec in live_successors:
            if len(successor_specs) < MAX_SUCCESSORS and _not_covered(rec, covered):
                successor_specs.append((rec, False))
                covered += _rec_names(rec)

    discovery_specs: Resolved = []
    for rec in picks if grounded else []:
        if rec.get("release_status") in ("current", "upcoming") and _not_covered(rec, covered):
            discovery_specs.append((rec, False))
            covered += _rec_names(rec)
    discovery_specs = discovery_specs[:MAX_PICKS]

    warnings: list[str] = []
    if unverified:
        warnings.append(
            f"Live web search returned no verifiable sources for {', '.join(unverified)}; "
            "do not guess specs from memory."
        )
    if missing:
        warnings.append(f"Live lookup failed for {', '.join(missing)}; do not guess unverified specs from memory.")
    if clean_query and failed:
        warnings.append("Live current-year shoe discovery failed; do not invent recent models from memory.")
    elif clean_query and not grounded:
        warnings.append(
            f'Live web search returned no verifiable sources for "{clean_query}"; '
            "do not invent current-year models or specs from memory."
        )

    span.set_attribute("shoe_advisor.grounded", grounded)
    span.set_attribute("shoe_advisor.sources_total", len(result.get("sources") or []))
    span.set_attribute("shoe_advisor.search_queries_total", len(result.get("search_queries") or []))
    span.set_attribute("shoe_advisor.auto_successors", len(successor_specs))
    span.set_attribute("shoe_advisor.discovery_picks", len(discovery_specs))
    if result.get("model"):
        span.set_attribute("shoe_advisor.search_models", str(result["model"]))

    if not ordered_specs and not successor_specs and not discovery_specs:
        return _UNAVAILABLE_ERROR if failed else _NO_SOURCES_ERROR

    return format_shoe_lookup_summary(
        specs=ordered_specs,
        successors=successor_specs,
        discovery_query=clean_query,
        discovery_specs=discovery_specs,
        warnings=warnings,
    )


lookup_shoes_tool = FunctionTool(lookup_shoes)
