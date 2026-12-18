"""Firestore read-through cache (grounded-only, status/completeness-based TTL) for running shoe specs."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import re
from typing import Any, Optional

from ....integrations import firestore

logger = logging.getLogger(__name__)

# v5 stores records built from one structured (JSON) grounded call: rendered summary + validated numeric specs.
SHOE_CACHE_SCHEMA_VERSION = 5
RELEASED_TTL_DAYS = 30
SHORT_TTL_DAYS = 7

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_DIGIT_RE = re.compile(r"\d")


def _is_unversioned_alias(requested_name: str, canonical_name: str) -> bool:
    """True when an unversioned line (e.g. 'Brooks Hyperion Elite') resolved to a numbered version."""
    return not _DIGIT_RE.search(requested_name) and bool(_DIGIT_RE.search(canonical_name))


def shoe_slug(name: str) -> str:
    """Normalizes a running shoe model name into a stable Firestore document ID."""
    return _NON_ALNUM_RE.sub("_", str(name or "").strip().lower()).strip("_")


def _parse_iso_utc(raw: Any) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def ttl_days_for(record: dict[str, Any]) -> int:
    """30d TTL for complete named-source released/superseded shoes; 7d for upcoming, query-only, or sparse docs."""
    if (
        record.get("release_status") == "upcoming"
        or not record.get("sources")
        or not record.get("core_specs")
    ):
        return SHORT_TTL_DAYS
    return RELEASED_TTL_DAYS


def is_valid_cached_doc(doc: Optional[dict[str, Any]]) -> bool:
    """True only for current-schema docs with a non-empty summary and live sources or search queries."""
    return (
        isinstance(doc, dict)
        and doc.get("schema_version") == SHOE_CACHE_SCHEMA_VERSION
        and bool(str(doc.get("summary") or "").strip())
        and bool(doc.get("sources") or doc.get("search_queries"))
    )


def is_cache_fresh(doc: Optional[dict[str, Any]], now_utc: datetime) -> bool:
    """True when `doc` is a valid grounded current-schema doc within its TTL."""
    if not is_valid_cached_doc(doc):
        return False
    fetched = _parse_iso_utc(doc.get("fetched_at"))  # type: ignore[union-attr]
    if fetched is None:
        return False
    ref = now_utc if now_utc.tzinfo is not None else now_utc.replace(tzinfo=timezone.utc)
    return (ref - fetched) <= timedelta(days=ttl_days_for(doc))  # type: ignore[arg-type]


def is_cacheable(record: dict[str, Any]) -> bool:
    """Only cache search-backed results (named sources or live web_search_queries) with known status."""
    return (
        bool(str(record.get("canonical_name") or "").strip())
        and bool(str(record.get("summary") or "").strip())
        and bool(record.get("sources") or record.get("search_queries"))
        and record.get("release_status") != "unknown"
    )


async def _safe_read_spec(slug: str) -> Optional[dict[str, Any]]:
    if not slug:
        return None
    try:
        return await firestore.get_cached_shoe_spec(slug)
    except Exception as exc:
        logger.warning("Ignoring Firestore shoe cache read error for %s: %s", slug, exc)
        return None


async def load_cached_models(
    models: list[str],
    now_utc: datetime,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[str]]:
    """Checks Firestore cache for `models`; returns `(fresh_by_name, stale_by_name, misses)`."""
    slugs = [shoe_slug(m) for m in models]
    docs = await asyncio.gather(*(_safe_read_spec(s) for s in slugs))
    fresh: dict[str, dict[str, Any]] = {}
    stale: dict[str, dict[str, Any]] = {}
    misses: list[str] = []
    for name, doc in zip(models, docs):
        if is_cache_fresh(doc, now_utc):
            fresh[name] = doc  # type: ignore[assignment]
        else:
            if is_valid_cached_doc(doc):
                stale[name] = doc  # type: ignore[assignment]
            misses.append(name)
    return fresh, stale, misses


async def _safe_write_spec(slug: str, payload: dict[str, Any]) -> None:
    if not slug:
        return
    try:
        await firestore.save_shoe_spec(slug, payload)
    except Exception as exc:
        logger.warning("Ignoring Firestore shoe cache write error for %s: %s", slug, exc)


async def persist_specs(records: list[dict[str, Any]], now_utc: datetime) -> None:
    """Best-effort writes grounded shoe specs under canonical and requested alias slugs."""
    ref = now_utc if now_utc.tzinfo is not None else now_utc.replace(tzinfo=timezone.utc)
    fetched_at = ref.isoformat()
    writes: dict[str, dict[str, Any]] = {}
    for rec in records:
        if not isinstance(rec, dict) or not is_cacheable(rec):
            continue
        sources = list(dict.fromkeys(str(s).strip() for s in (rec.get("sources") or []) if str(s).strip()))
        queries = list(dict.fromkeys(str(q).strip() for q in (rec.get("search_queries") or []) if str(q).strip()))
        doc: dict[str, Any] = {
            "schema_version": SHOE_CACHE_SCHEMA_VERSION,
            "requested_name": str(rec.get("requested_name") or "").strip(),
            "canonical_name": str(rec.get("canonical_name") or "").strip(),
            "release_status": str(rec.get("release_status") or "current"),
            "summary": str(rec.get("summary") or "").strip(),
            "specs": dict(rec.get("specs") or {}),
            "core_specs": bool(rec.get("core_specs")),
            "sources": sources,
            "fetched_at": fetched_at,
        }
        if not sources and queries:
            doc["search_queries"] = queries[:5]
        superseded_by = str(rec.get("superseded_by") or "").strip()
        if superseded_by:
            doc["superseded_by"] = superseded_by
        canonical_slug = shoe_slug(doc["canonical_name"])
        if canonical_slug:
            writes[canonical_slug] = doc
        requested_slug = shoe_slug(doc["requested_name"])
        if (
            requested_slug
            and requested_slug != canonical_slug
            and not _is_unversioned_alias(doc["requested_name"], doc["canonical_name"])
        ):
            writes[requested_slug] = doc
    if writes:
        await asyncio.gather(*(_safe_write_spec(slug, payload) for slug, payload in writes.items()))
