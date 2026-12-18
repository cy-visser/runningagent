"""Running shoe spec & current-year discovery lookup tool for the `shoe-advisor` skill."""

from __future__ import annotations

import asyncio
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
MAX_AUTO_SUCCESSORS = 2
MAX_DISCOVERY_CANDIDATES = 3

_SPEC_FILLER_TOKENS = frozenset({
    "spec", "specs", "specification", "specifications",
    "drop", "heel", "forefoot", "stack", "height", "weight", "mass",
    "foam", "midsole", "plate", "stiffness", "rocker", "ride", "stability",
    "review", "reviews", "lab", "runrepeat", "release", "released", "date",
    "status", "version", "model", "models", "info", "details", "data", "stats",
    "shoe", "shoes", "running", "current", "latest", "newest", "check", "verify",
    "for", "the", "of", "and", "in", "on", "mm", "g",
})


def _dedupe_models(raw: Optional[list[str]]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in raw or []:
        clean = str(item or "").strip()
        if not clean:
            continue
        key = shoe_slug(clean)
        if key and key not in seen:
            seen.add(key)
            out.append(clean)
            if len(out) >= MAX_MODELS:
                break
    return out


def _rotation_models(profile: dict[str, Any]) -> list[str]:
    rotation = profile.get("shoe_rotation")
    if not isinstance(rotation, dict):
        return []
    return _dedupe_models([str(v) for v in rotation.values() if v])


def _match_fetched_record(
    requested: str,
    fetched: list[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    req_slug = shoe_slug(requested)
    for rec in fetched:
        if shoe_slug(str(rec.get("requested_name") or "")) == req_slug:
            return rec
    for rec in fetched:
        if shoe_slug(str(rec.get("canonical_name") or "")) == req_slug:
            return rec
    return None


def _is_grounded_record(rec: dict[str, Any]) -> bool:
    return bool(rec.get("grounded") and (rec.get("sources") or rec.get("search_queries")))


def _name_tokens_and_nums(name: str) -> tuple[set[str], tuple[str, ...]]:
    parts = [tok for tok in shoe_slug(name).split("_") if tok]
    nums = tuple(tok for tok in parts if tok.isdigit())
    return set(parts), nums


def _is_covered_model(candidate: str, covered: list[tuple[set[str], tuple[str, ...]]]) -> bool:
    cand_tokens, cand_nums = _name_tokens_and_nums(candidate)
    if not cand_tokens:
        return True
    for existing_tokens, existing_nums in covered:
        if cand_nums == existing_nums and (cand_tokens <= existing_tokens or existing_tokens <= cand_tokens):
            return True
    return False


def _is_redundant_spec_query(query: Optional[str], models: list[str]) -> bool:
    """True when `query` only restates requested `models` plus generic spec words (no discovery intent)."""
    if not query or not models:
        return False
    q_tokens = [tok for tok in shoe_slug(query).split("_") if tok]
    if not q_tokens:
        return False
    model_tokens = {tok for m in models for tok in shoe_slug(m).split("_") if tok}
    intent_tokens = [
        tok
        for tok in q_tokens
        if tok not in model_tokens
        and tok not in _SPEC_FILLER_TOKENS
        and not (len(tok) == 4 and tok.isdigit() and tok.startswith("20"))
    ]
    return len(intent_tokens) == 0


def _build_covered_entries(
    requested_models: list[str],
    *spec_lists: list[tuple[dict[str, Any], bool]],
) -> list[tuple[set[str], tuple[str, ...]]]:
    covered: list[tuple[set[str], tuple[str, ...]]] = []
    for name in requested_models:
        entry = _name_tokens_and_nums(name)
        if entry[0]:
            covered.append(entry)
    for specs in spec_lists:
        for rec, _ in specs:
            for key in ("canonical_name", "requested_name"):
                entry = _name_tokens_and_nums(str(rec.get(key) or ""))
                if entry[0]:
                    covered.append(entry)
    return covered


def _record_superseded_by(rec: dict[str, Any]) -> str:
    sup = str(rec.get("superseded_by") or "").strip()
    if not sup:
        fallback = str(rec.get("canonical_name") or rec.get("requested_name") or "")
        sup = shoe_search.extract_superseded_by(str(rec.get("summary") or ""), fallback) or ""
    return sup


def _extract_auto_successors(
    ordered_specs: list[tuple[dict[str, Any], bool]],
    requested_models: list[str],
) -> list[str]:
    """Finds up to `MAX_AUTO_SUCCESSORS` unique current-gen successors not already covered."""
    covered = _build_covered_entries(requested_models, ordered_specs)
    out: list[str] = []
    for rec, _ in ordered_specs:
        sup = _record_superseded_by(rec)
        if not sup or _is_covered_model(sup, covered):
            continue
        out.append(sup)
        covered.append(_name_tokens_and_nums(sup))
        if len(out) >= MAX_AUTO_SUCCESSORS:
            break
    return out


async def _resolve_cached_or_live(
    names: list[str],
    today: Any,
    now_utc: Any,
    tally_fn: Any,
    *,
    label: str,
) -> list[tuple[dict[str, Any], bool]]:
    """Resolves `names` via Firestore cache first, fetching misses in parallel and persisting grounded specs."""
    if not names:
        return []
    fresh, stale, misses = await load_cached_models(names, now_utc)
    fetched: list[dict[str, Any]] = []
    if misses:
        try:
            res = await shoe_search.lookup_shoe_specs(misses, today)
        except Exception as exc:
            logger.warning("%s lookup failed for %s: %s", label, misses, exc)
        else:
            if isinstance(res, dict):
                fetched = [r for r in (res.get("shoes") or []) if isinstance(r, dict)]
                for rec in fetched:
                    tally_fn(rec)
                if fetched:
                    await persist_specs(fetched, now_utc)

    resolved: list[tuple[dict[str, Any], bool]] = []
    for name in names:
        if name in fresh:
            resolved.append((fresh[name], False))
            continue
        matched = _match_fetched_record(name, fetched)
        if matched is not None and _is_grounded_record(matched):
            resolved.append((matched, False))
            continue
        if name in stale:
            resolved.append((stale[name], True))
    return resolved


async def _hydrate_discovery_candidates(
    raw_candidates: list[str],
    *,
    clean_models: list[str],
    ordered_specs: list[tuple[dict[str, Any], bool]],
    successor_specs: list[tuple[dict[str, Any], bool]],
    today: Any,
    now_utc: Any,
    tally_fn: Any,
) -> list[tuple[dict[str, Any], bool]]:
    """Hydrates discovered model names through the canonical `shoe_specs` cache/verifier, upgrading superseded picks."""
    base_covered = _build_covered_entries(clean_models, ordered_specs, successor_specs)
    covered = list(base_covered)
    candidates: list[str] = []
    for cand in raw_candidates:
        clean = str(cand or "").strip()
        if not clean or _is_covered_model(clean, covered):
            continue
        candidates.append(clean)
        covered.append(_name_tokens_and_nums(clean))
        if len(candidates) >= MAX_DISCOVERY_CANDIDATES:
            break
    if not candidates:
        return []

    hydrated = await _resolve_cached_or_live(
        candidates, today, now_utc, tally_fn, label="Discovery hydration"
    )
    if not hydrated:
        return []

    # Auto-upgrade any superseded discovery candidate so recommendations are always current-generation.
    upgrade_targets: list[str] = []
    upgrade_seen: list[tuple[set[str], tuple[str, ...]]] = _build_covered_entries(
        clean_models, ordered_specs, successor_specs, hydrated
    )
    for rec, _ in hydrated:
        if str(rec.get("release_status") or "").lower() != "superseded":
            continue
        sup = _record_superseded_by(rec)
        if sup and not _is_covered_model(sup, upgrade_seen):
            upgrade_targets.append(sup)
            upgrade_seen.append(_name_tokens_and_nums(sup))

    upgraded_by_name: dict[str, tuple[dict[str, Any], bool]] = {}
    if upgrade_targets:
        upgraded_list = await _resolve_cached_or_live(
            upgrade_targets, today, now_utc, tally_fn, label="Discovery successor upgrade"
        )
        for target in upgrade_targets:
            for pair in upgraded_list:
                rec = pair[0]
                if shoe_slug(str(rec.get("requested_name") or "")) == shoe_slug(target) or shoe_slug(
                    str(rec.get("canonical_name") or "")
                ) == shoe_slug(target):
                    upgraded_by_name[shoe_slug(target)] = pair
                    break

    final_specs: list[tuple[dict[str, Any], bool]] = []
    final_covered = list(base_covered)
    for rec, is_stale in hydrated:
        chosen_rec, chosen_stale = rec, is_stale
        if str(rec.get("release_status") or "").lower() == "superseded":
            sup = _record_superseded_by(rec)
            if not sup:
                continue
            sup_slug = shoe_slug(sup)
            if sup_slug in upgraded_by_name:
                chosen_rec, chosen_stale = upgraded_by_name[sup_slug]
            elif _is_covered_model(sup, final_covered):
                continue
            else:
                continue
        if str(chosen_rec.get("release_status") or "").lower() == "unknown":
            continue
        cname = str(chosen_rec.get("canonical_name") or chosen_rec.get("requested_name") or "")
        if not cname or _is_covered_model(cname, final_covered):
            continue
        final_specs.append((chosen_rec, chosen_stale))
        final_covered.append(_name_tokens_and_nums(cname))
    return final_specs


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

    today = get_today_date()
    now_utc = get_now_utc()

    fresh_map, stale_map, misses = (
        await load_cached_models(clean_models, now_utc)
        if clean_models
        else ({}, {}, [])
    )

    span = trace.get_current_span()
    span.set_attribute("shoe_advisor.cache_hits", len(fresh_map))
    span.set_attribute("shoe_advisor.cache_misses", len(misses))
    span.set_attribute("shoe_advisor.has_query", bool(clean_query))

    tasks: dict[str, Any] = {}
    if misses:
        tasks["specs"] = shoe_search.lookup_shoe_specs(misses, today)
    if clean_query:
        tasks["discovery"] = shoe_search.discover_shoes(clean_query, today)

    results: dict[str, Any] = {}
    if tasks:
        keys = list(tasks.keys())
        raw = await asyncio.gather(*(tasks[k] for k in keys), return_exceptions=True)
        results = dict(zip(keys, raw))

    warnings: list[str] = []
    ordered_specs: list[tuple[dict[str, Any], bool]] = []
    fetched_list: list[dict[str, Any]] = []
    failed_models: set[str] = set()
    grounded_calls = 0
    ungrounded_calls = 0
    sources_total = 0
    search_queries_total = 0
    models_used: set[str] = set()

    def _tally_spec_record(rec: dict[str, Any]) -> None:
        nonlocal grounded_calls, ungrounded_calls, sources_total, search_queries_total
        if rec.get("model"):
            models_used.add(str(rec["model"]))
        if _is_grounded_record(rec):
            grounded_calls += 1
            sources_total += len(rec.get("sources") or [])
            search_queries_total += len(rec.get("search_queries") or [])
        else:
            ungrounded_calls += 1

    specs_res = results.get("specs")
    if isinstance(specs_res, Exception):
        logger.warning("Grounded shoe spec lookup failed for %s: %s", misses, specs_res)
        failed_models.update(misses)
    elif isinstance(specs_res, dict):
        fetched_list = [r for r in (specs_res.get("shoes") or []) if isinstance(r, dict)]
        failed_models.update(str(m) for m in (specs_res.get("failed") or []))
        for rec in fetched_list:
            _tally_spec_record(rec)

    if fetched_list:
        await persist_specs(fetched_list, now_utc)

    missing_unresolved: list[str] = []
    unverified_models: list[str] = []
    for name in clean_models:
        if name in fresh_map:
            ordered_specs.append((fresh_map[name], False))
            continue
        matched = _match_fetched_record(name, fetched_list)
        if matched is not None and _is_grounded_record(matched):
            ordered_specs.append((matched, False))
            continue
        if name in stale_map:
            ordered_specs.append((stale_map[name], True))
            continue
        if matched is not None:
            unverified_models.append(name)
        else:
            missing_unresolved.append(name)

    if unverified_models:
        warnings.append(
            f"Live web search returned no verifiable sources for {', '.join(unverified_models)}; "
            "do not guess specs from memory."
        )
    if failed_models and missing_unresolved:
        warnings.append(
            f"Live lookup failed for {', '.join(missing_unresolved)}; do not guess unverified specs from memory."
        )

    # Auto-successor hop fires ONLY when `query` is omitted AND the primary target (`models[0]`) is superseded.
    primary_superseded = (
        not clean_query
        and bool(ordered_specs)
        and str(ordered_specs[0][0].get("release_status") or "").lower() == "superseded"
    )
    successor_names = _extract_auto_successors(ordered_specs, clean_models) if primary_superseded else []
    successor_specs = await _resolve_cached_or_live(
        successor_names, today, now_utc, _tally_spec_record, label="Auto-successor"
    )

    discovery_specs: list[tuple[dict[str, Any], bool]] = []
    discovery_text: Optional[str] = None
    discovery_sources: list[str] = []
    discovery_grounded = False
    disc_res = results.get("discovery")
    if isinstance(disc_res, Exception):
        logger.warning("Grounded shoe discovery failed for %r: %s", clean_query, disc_res)
        warnings.append("Live current-year shoe discovery failed; do not invent recent models from memory.")
    elif isinstance(disc_res, dict):
        if disc_res.get("model"):
            models_used.add(str(disc_res["model"]))
        disc_sources = [str(s).strip() for s in (disc_res.get("sources") or []) if str(s).strip()]
        disc_queries = [str(q).strip() for q in (disc_res.get("search_queries") or []) if str(q).strip()]
        if disc_res.get("grounded") and (disc_sources or disc_queries):
            grounded_calls += 1
            sources_total += len(disc_sources)
            search_queries_total += len(disc_queries)
            raw_disc_text = str(disc_res.get("text") or "").strip() or None
            discovery_sources = disc_sources
            discovery_grounded = True
            raw_candidates = [
                str(c).strip() for c in (disc_res.get("candidates") or []) if str(c).strip()
            ] or shoe_search.parse_discovery_candidates(raw_disc_text or "", limit=MAX_DISCOVERY_CANDIDATES)
            if raw_candidates:
                discovery_specs = await _hydrate_discovery_candidates(
                    raw_candidates,
                    clean_models=clean_models,
                    ordered_specs=ordered_specs,
                    successor_specs=successor_specs,
                    today=today,
                    now_utc=now_utc,
                    tally_fn=_tally_spec_record,
                )
            # Only fall back to raw bullet text if hydration yielded nothing AND text carries actual specs (not bare names).
            if not discovery_specs and raw_disc_text and (":" in raw_disc_text or "Drop" in raw_disc_text):
                if not raw_candidates or not all(
                    _is_covered_model(c, _build_covered_entries(clean_models, ordered_specs, successor_specs))
                    for c in raw_candidates
                ):
                    discovery_text = raw_disc_text
        else:
            ungrounded_calls += 1
            warnings.append(
                f'Live web search returned no verifiable sources for "{clean_query}"; '
                "do not invent current-year models or specs from memory."
            )

    span.set_attribute("shoe_advisor.grounded_calls", grounded_calls)
    span.set_attribute("shoe_advisor.ungrounded_calls", ungrounded_calls)
    span.set_attribute("shoe_advisor.sources_total", sources_total)
    span.set_attribute("shoe_advisor.search_queries_total", search_queries_total)
    span.set_attribute("shoe_advisor.auto_successors", len(successor_specs))
    span.set_attribute("shoe_advisor.discovery_hydrated", len(discovery_specs))
    if models_used:
        span.set_attribute("shoe_advisor.search_models", ",".join(sorted(models_used)))

    if not ordered_specs and not successor_specs and not discovery_specs and not discovery_text:
        if unverified_models or (isinstance(disc_res, dict) and not discovery_text):
            return (
                "Error: Live web search returned no verifiable running shoe sources right now. "
                "Do NOT guess shoe specs, drops, or release versions from memory—tell the runner "
                "you could not verify current shoe data right now."
            )
        return (
            "Error: Live running shoe lookup is temporarily unavailable. "
            "Do NOT guess shoe specs, drops, or release versions from memory—tell the runner "
            "you could not verify current shoe data right now."
        )

    return format_shoe_lookup_summary(
        specs=ordered_specs,
        successors=successor_specs or None,
        discovery_query=clean_query,
        discovery_specs=discovery_specs or None,
        discovery_text=None if discovery_specs else discovery_text,
        discovery_sources=discovery_sources,
        discovery_grounded=discovery_grounded,
        warnings=warnings or None,
    )


lookup_shoes_tool = FunctionTool(lookup_shoes)
