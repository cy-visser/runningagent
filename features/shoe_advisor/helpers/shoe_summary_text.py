"""Compact formatter for grounded running shoe specs and current-year discovery results."""

from __future__ import annotations

from typing import Any, Optional


def format_shoe_line(spec: dict[str, Any], *, stale_fallback: bool = False) -> str:
    """Renders one grounded shoe spec record as a single compact bullet with provenance tags."""
    summary = str(spec.get("summary") or "").strip()
    if not summary:
        name = str(spec.get("canonical_name") or spec.get("requested_name") or "Unknown shoe").strip()
        summary = f"**{name}**: No verified specs found"
    sources = [str(s).strip() for s in (spec.get("sources") or []) if str(s).strip()]

    tags: list[str] = []
    if stale_fallback:
        as_of = str(spec.get("fetched_at") or "")[:10] or "cached"
        tags.append(f"stale cache {as_of}")
    if sources:
        tags.append(", ".join(sources[:4]))
    elif spec.get("grounded") or spec.get("search_queries"):
        tags.append("Google Search")
    else:
        tags.append("unverified—no live web sources")

    suffix = " ".join(f"[{t}]" for t in tags)
    return f"- {summary} {suffix}"


def _freshness_rank(spec: dict[str, Any]) -> int:
    status = str(spec.get("release_status") or "current").lower()
    if status in ("current", "released", "upcoming"):
        return 0
    if status in ("superseded", "discontinued"):
        return 1
    return 2


def format_shoe_lookup_summary(
    *,
    specs: list[tuple[dict[str, Any], bool]],
    successors: Optional[list[tuple[dict[str, Any], bool]]] = None,
    discovery_query: Optional[str] = None,
    discovery_specs: Optional[list[tuple[dict[str, Any], bool]]] = None,
    discovery_text: Optional[str] = None,
    discovery_sources: Optional[list[str]] = None,
    discovery_grounded: bool = False,
    warnings: Optional[list[str]] = None,
) -> str:
    """Formats verified specs and/or discovery picks newest-first into a compact model-facing block."""
    sections: list[str] = []

    if successors:
        lines = ["### Current-Generation Models (Newest)"]
        for record, is_stale in successors:
            lines.append(format_shoe_line(record, stale_fallback=is_stale))
        sections.append("\n".join(lines))

    if specs:
        ordered = sorted(specs, key=lambda pair: _freshness_rank(pair[0]))
        lines = ["### Verified Shoe Specs"]
        for record, is_stale in ordered:
            lines.append(format_shoe_line(record, stale_fallback=is_stale))
        sections.append("\n".join(lines))

    clean_disc = (discovery_text or "").strip()
    if discovery_query and discovery_specs:
        ordered_disc = sorted(discovery_specs, key=lambda pair: _freshness_rank(pair[0]))
        lines = [f'### Current-Year Shoe Options ("{discovery_query}")']
        for record, is_stale in ordered_disc:
            lines.append(format_shoe_line(record, stale_fallback=is_stale))
        sections.append("\n".join(lines))
    elif discovery_query and clean_disc:
        lines = [f'### Current-Year Shoe Options ("{discovery_query}")', clean_disc]
        sources = [str(s).strip() for s in (discovery_sources or []) if str(s).strip()]
        if sources:
            lines.append(f"Sources: {', '.join(sources[:5])}")
        elif discovery_grounded:
            lines.append("Sources: Google Search")
        else:
            lines.append("Warning: No live web sources returned; verify models before recommending.")
        sections.append("\n".join(lines))

    if warnings:
        sections.append("Notes: " + " ".join(warnings))

    return "\n\n".join(sections)
