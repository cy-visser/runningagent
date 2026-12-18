"""Compact formatter for grounded running shoe specs and current-year picks."""

from __future__ import annotations

from typing import Any, Optional

_FRESHNESS_RANK = {"current": 0, "released": 0, "upcoming": 0, "superseded": 1, "discontinued": 1}


def format_shoe_line(spec: dict[str, Any], *, stale_fallback: bool = False) -> str:
    """Renders one grounded shoe spec record as a single compact bullet with provenance tags."""
    summary = str(spec.get("summary") or "").strip()
    if not summary:
        name = str(spec.get("canonical_name") or spec.get("requested_name") or "Unknown shoe").strip()
        summary = f"**{name}**: No verified specs found"
    sources = [str(s).strip() for s in (spec.get("sources") or []) if str(s).strip()]
    tags: list[str] = []
    if stale_fallback:
        tags.append(f"stale cache {str(spec.get('fetched_at') or '')[:10] or 'cached'}")
    if sources:
        tags.append(", ".join(sources[:4]))
    elif spec.get("grounded") or spec.get("search_queries"):
        tags.append("Google Search")
    else:
        tags.append("unverified—no live web sources")
    return f"- {summary} " + " ".join(f"[{t}]" for t in tags)


def _section(title: str, records: list[tuple[dict[str, Any], bool]], *, sort: bool = True) -> str:
    if sort:
        records = sorted(records, key=lambda pair: _FRESHNESS_RANK.get(str(pair[0].get("release_status")).lower(), 2))
    return "\n".join([title, *(format_shoe_line(rec, stale_fallback=stale) for rec, stale in records)])


def format_shoe_lookup_summary(
    *,
    specs: list[tuple[dict[str, Any], bool]],
    successors: Optional[list[tuple[dict[str, Any], bool]]] = None,
    discovery_query: Optional[str] = None,
    discovery_specs: Optional[list[tuple[dict[str, Any], bool]]] = None,
    warnings: Optional[list[str]] = None,
) -> str:
    """Formats verified specs, newest successors and query picks newest-first into a compact model-facing block."""
    sections: list[str] = []
    if successors:
        sections.append(_section("### Current-Generation Models (Newest)", successors, sort=False))
    if specs:
        sections.append(_section("### Verified Shoe Specs", specs))
    if discovery_query and discovery_specs:
        sections.append(_section(f'### Current-Year Shoe Options ("{discovery_query}")', discovery_specs))
    if warnings:
        sections.append("Notes: " + " ".join(warnings))
    return "\n\n".join(sections)
