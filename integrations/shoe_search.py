"""Fast plain-text Google-Search-grounded running shoe specs and discovery via Vertex AI Gemini."""

from __future__ import annotations

import asyncio
from datetime import date
import logging
import re
from typing import Any, Optional
import urllib.parse

from google import genai
from google.genai import types
from google.genai.errors import APIError

from .config import coach_fallback_model, onboarding_model

logger = logging.getLogger(__name__)

SHOE_SEARCH_TIMEOUT_S = 18.0
SPEC_MAX_OUTPUT_TOKENS = 1024
DISCOVERY_MAX_OUTPUT_TOKENS = 512
FALLBACK_MAX_OUTPUT_TOKENS = 2048

_SEARCH_SYSTEM_INSTRUCTION = (
    "You are a live web-search running shoe verifier. ALWAYS invoke google_search before answering—"
    "never answer from training memory. Always prioritize the newest current-generation release "
    "available today and omit any metric not confirmed in live search results."
)

_RETRY_OPTIONS = types.HttpRetryOptions(
    attempts=2, initial_delay=1.0, exp_base=2, http_status_codes=[429, 503]
)
_KNOWN_SOURCE_LABELS = {
    "runrepeat.com": "RunRepeat",
    "doctorsofrunning.com": "Doctors of Running",
    "believeintherun.com": "Believe in the Run",
    "roadtrailrun.com": "Road Trail Run",
    "runningwarehouse.com": "Running Warehouse",
    "runnersworld.com": "Runner's World",
    "solereview.com": "Solereview",
    "runtesters.com": "RunTesters",
    "supwell.com": "Supwell",
}
_CANONICAL_RE = re.compile(r"^\*\*([^*]+)\*\*(?:\s*\(([^)]*)\))?")
_SUPERSEDED_BY_RE = re.compile(r"superseded\s+by\s+([^,;)—–|]+)", re.IGNORECASE)
_IGNORED_SOURCE_PHRASES = (
    "current time information",
    "local time in",
    "weather in ",
    "time in ",
)
_ER_RE = re.compile(r"\bER\s*~?\s*(\d+(?:\.\d+)?)\s*%[a-zA-Z]*", re.IGNORECASE)
_LAB_STACK_RE = re.compile(r"\blab\s+(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*mm\b", re.IGNORECASE)
_LAB_DROP_RE = re.compile(
    r"(Drop\s+\d+(?:\.\d+)?\s*mm\s*\(\s*lab\s+)(\d+(?:\.\d+)?)(\s*mm\s*\))",
    re.IGNORECASE,
)
_LAB_HALF_MISSING_RE = re.compile(r"\(\s*lab\s+(\d+(?:\.\d+)?)\s*/\s*--\s*mm\s*\)", re.IGNORECASE)
_LAB_EMPTY_PLACEHOLDER_RE = re.compile(
    r"\(\s*lab\s+(?:--(?:\s*/\s*--)?|n/?a|tbd)\s*(?:mm)?\s*\)",
    re.IGNORECASE,
)
_ASKER_PLACEHOLDER_RE = re.compile(r"\bAsker\s*C\s*~?\s*X\b", re.IGNORECASE)
_UNVERIFIED_PAREN_RE = re.compile(r"\(\s*lab\s+(?:H/F\s+)?unverified\s*\)", re.IGNORECASE)
_EMPTY_SEGMENT_RE = re.compile(
    r"^(?:Wg|Weight|Foam|Plate(?:/stiffness)?|Ride|Mechanics|Geometry|Stack|Drop)\s*:?\s*$",
    re.IGNORECASE,
)
_NON_NUMERIC_STACK_RE = re.compile(
    r"^Stack\s+(?:H/F(?:\s*mm)?|[A-Za-z]+(?:\s*/\s*[A-Za-z]+)?)$",
    re.IGNORECASE,
)
_UNVERIFIED_SEGMENT_RE = re.compile(
    r"^(?:(?:Drop|Stack|Weight|Wg|Foam|Plate(?:/stiffness)?|Ride|Mechanics|Geometry)\s*:?\s*)?"
    r"(?:unverified|unknown|n/?a|tbd|--)(?:\s*mm|\s*g)?$",
    re.IGNORECASE,
)
_ECHOED_TEMPLATE_SEGMENT_RE = re.compile(
    r"^(?:Mechanics|Geometry|Ride)\s*:\s*rocker\s*,\s*(?:heel/forefoot\s+)?base\s+width\b.*$",
    re.IGNORECASE,
)
_DROP_BRAND_WORD_RE = re.compile(
    r"\b(Drop\s+)(?:(?!lab\b)[A-Za-z]+\s+){1,2}(\d+(?:\.\d+)?\s*mm)\b",
    re.IGNORECASE,
)
_CORE_DROP_RE = re.compile(r"\bDrop\s+\d", re.IGNORECASE)
_CORE_STACK_RE = re.compile(r"\bStack[^|]*\d+(?:\.\d+)?\s*/\s*\d+", re.IGNORECASE)
_CORE_WEIGHT_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:g|oz)\b", re.IGNORECASE)
_LEADING_LIST_RE = re.compile(r"^(?:[-*•]+|\d+[.)])\s+")
_BOLD_NAME_RE = re.compile(r"^\*\*([^*]+)\*\*")
_TRAILING_META_SPLIT_RE = re.compile(r"\s*(?:\(|:|\|)|\s+(?:-|—|–)\s+")


class ShoeSearchError(RuntimeError):
    """Raised when grounded shoe search fails across primary and fallback models."""


def _is_ignored_source(label: str) -> bool:
    low = label.strip().lower()
    return any(phrase in low for phrase in _IGNORED_SOURCE_PHRASES)


def _friendly_source_label(title: Optional[str], uri: Optional[str]) -> Optional[str]:
    candidates: list[str] = []
    raw_title = str(title or "").strip()
    if raw_title and not _is_ignored_source(raw_title):
        candidates.append(raw_title)
    if uri:
        host = (urllib.parse.urlparse(uri).hostname or "").lower().removeprefix("www.")
        if host and "vertexaisearch.cloud.google.com" not in host and not _is_ignored_source(host):
            candidates.append(host)
    if not candidates:
        return None
    for raw in candidates:
        low = raw.lower().removeprefix("www.")
        if low in _KNOWN_SOURCE_LABELS:
            return _KNOWN_SOURCE_LABELS[low]
        for domain, label in _KNOWN_SOURCE_LABELS.items():
            if domain in low:
                return label
    return candidates[0].removeprefix("www.")[:60]


def _extract_sources(response: Any, limit: int = 5) -> list[str]:
    """Extracts deduplicated web source labels from Vertex AI grounding metadata."""
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return []
    metadata = getattr(candidates[0], "grounding_metadata", None)
    chunks = getattr(metadata, "grounding_chunks", None) or []
    seen: set[str] = set()
    sources: list[str] = []
    for chunk in chunks:
        web = getattr(chunk, "web", None)
        if not web:
            continue
        label = _friendly_source_label(getattr(web, "title", None), getattr(web, "uri", None))
        if not label:
            continue
        key = label.lower()
        if key not in seen:
            seen.add(key)
            sources.append(label)
            if len(sources) >= limit:
                break
    return sources


def _extract_search_queries(response: Any) -> list[str]:
    """Extracts deduplicated Google Search queries executed by Vertex AI grounding."""
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return []
    metadata = getattr(candidates[0], "grounding_metadata", None)
    raw_queries = getattr(metadata, "web_search_queries", None) or []
    seen: set[str] = set()
    queries: list[str] = []
    for q in raw_queries:
        clean = str(q or "").strip()
        if not clean:
            continue
        key = clean.lower()
        if key not in seen:
            seen.add(key)
            queries.append(clean)
    return queries


def _make_config(
    max_output_tokens: int,
    *,
    thinking_level: types.ThinkingLevel = types.ThinkingLevel.LOW,
) -> types.GenerateContentConfig:
    """Plain-text Google Search config (no response_schema, no temperature) for reliable grounding."""
    return types.GenerateContentConfig(
        system_instruction=_SEARCH_SYSTEM_INSTRUCTION,
        tools=[types.Tool(google_search=types.GoogleSearch())],
        thinking_config=types.ThinkingConfig(thinking_level=thinking_level),
        max_output_tokens=max_output_tokens,
    )


def _should_failover(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, ShoeSearchError)):
        return True
    if isinstance(exc, APIError):
        return exc.code in (429, 500, 502, 503, 504)
    return False


def _clean_single_line(raw: str) -> str:
    lines = [ln.strip() for ln in str(raw or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    joined = " ".join(lines)
    return re.sub(r"^[-*•]\s+", "", joined).strip()


def _sanitize_spec_summary(line: str) -> str:
    """Strips garbled lab metrics (ER < 45%, leaked placeholders) and reconciles lab drop arithmetic."""
    out = _clean_single_line(line)
    if not out:
        return ""

    # Strip impossible Energy Return values (< 45% is always a misread HA durometer / stiffness).
    def _filter_er(match: re.Match[str]) -> str:
        try:
            val = float(match.group(1))
        except ValueError:
            return ""
        return match.group(0) if val >= 45.0 else ""

    out = _ER_RE.sub(_filter_er, out)
    out = _ASKER_PLACEHOLDER_RE.sub("", out)
    out = _LAB_HALF_MISSING_RE.sub(r"(lab \1mm heel)", out)
    out = _LAB_EMPTY_PLACEHOLDER_RE.sub("", out)
    out = _UNVERIFIED_PAREN_RE.sub("", out)
    out = re.sub(r"\bplate/stiffness\b", "plate", out, flags=re.IGNORECASE)
    out = _DROP_BRAND_WORD_RE.sub(r"\1\2", out)

    # Reconcile lab drop against lab heel/forefoot stack when both are present and inconsistent (> 1mm).
    stack_match = _LAB_STACK_RE.search(out)
    if stack_match:
        heel = float(stack_match.group(1))
        forefoot = float(stack_match.group(2))
        if heel > forefoot >= 10.0:
            expected_drop = round(heel - forefoot, 1)

            def _fix_drop(drop_match: re.Match[str]) -> str:
                reported = float(drop_match.group(2))
                if abs(expected_drop - reported) > 1.0:
                    return f"{drop_match.group(1)}{expected_drop:.1f}{drop_match.group(3)}"
                return drop_match.group(0)

            out = _LAB_DROP_RE.sub(_fix_drop, out, count=1)

    # Clean orphaned commas, empty parens, and empty pipe segments (e.g. `| Wg |`).
    out = re.sub(r"\(\s*[,;:\s]*\)", "", out)
    out = re.sub(r"\(\s*[,;]+\s*", "(", out)
    out = re.sub(r"\s*[,;]+\s*\)", ")", out)
    out = re.sub(r",\s*,+", ", ", out)

    # Separate `**Name** (...): ` header before filtering pipe segments so segment 0 is sanitized too.
    def _keep_segment(seg: str) -> bool:
        return bool(
            seg
            and not _EMPTY_SEGMENT_RE.match(seg)
            and not _NON_NUMERIC_STACK_RE.match(seg)
            and not _UNVERIFIED_SEGMENT_RE.match(seg)
            and not _ECHOED_TEMPLATE_SEGMENT_RE.match(seg)
        )

    header_match = re.match(r"^(\*\*[^*]+\*\*(?:\s*\([^)]*\))?\s*:\s*)(.*)$", out)
    if header_match:
        header_prefix, body = header_match.group(1).strip(), header_match.group(2)
        kept_segments = [seg for seg in (s.strip() for s in body.split("|")) if _keep_segment(seg)]
        out = f"{header_prefix} {' | '.join(kept_segments)}".strip() if kept_segments else header_prefix.rstrip(": ")
    else:
        kept_segments = [seg for seg in (s.strip() for s in out.split("|")) if _keep_segment(seg)]
        out = " | ".join(kept_segments)
    return re.sub(r"\s{2,}", " ", out).strip()


def _core_spec_score(summary: str) -> int:
    text = str(summary or "")
    return (
        int(bool(_CORE_DROP_RE.search(text)))
        + int(bool(_CORE_STACK_RE.search(text)))
        + int(bool(_CORE_WEIGHT_RE.search(text)))
    )


def has_core_specs(summary: str) -> bool:
    """True when a spec summary includes numeric drop, heel/forefoot stack, and weight."""
    return _core_spec_score(summary) == 3


def _sanitize_discovery_text(raw: str) -> str:
    """Sanitizes each line of fallback discovery text while keeping `- ` bullet formatting."""
    cleaned_lines: list[str] = []
    for raw_line in str(raw or "").splitlines():
        sanitized = _sanitize_spec_summary(raw_line)
        if sanitized:
            cleaned_lines.append(f"- {sanitized}")
    return "\n".join(cleaned_lines)


def parse_discovery_candidates(raw: str, limit: int = 3) -> list[str]:
    """Extracts up to `limit` unique shoe model names from candidate-only or bulleted discovery text."""
    seen: set[str] = set()
    out: list[str] = []
    for raw_line in str(raw or "").splitlines():
        line = _LEADING_LIST_RE.sub("", raw_line.strip()).strip()
        if not line:
            continue
        if line.lower().startswith(("sources:", "note:", "notes:", "warning:", "here are", "top ", "best ")):
            continue
        bold = _BOLD_NAME_RE.match(line)
        if bold:
            name = bold.group(1).strip()
        else:
            name = _TRAILING_META_SPLIT_RE.split(line, maxsplit=1)[0].strip()
        name = name.strip("*`'\".,; ")
        if not name or len(name) > 80 or len(name.split()) > 9:
            continue
        key = re.sub(r"[^a-z0-9]+", "", name.lower())
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(name)
        if len(out) >= limit:
            break
    return out


def _normalize_successor_name(raw_successor: str, canonical: str) -> Optional[str]:
    clean = re.sub(r"^the\s+", "", raw_successor.strip(), flags=re.IGNORECASE).strip(" .,;:*`'\"")
    if not clean or "<" in clean or ">" in clean or clean.lower() in ("newer", "newer model", "unknown"):
        return None
    canonical_tokens = canonical.split()
    if len(canonical_tokens) >= 2:
        brand = canonical_tokens[0]
        if not clean.lower().startswith(brand.lower() + " ") and clean.lower() != brand.lower():
            clean = f"{brand} {clean}"
    if clean.lower() == canonical.lower():
        return None
    return clean


def _parse_header(line: str, fallback_name: str) -> tuple[str, str, Optional[str]]:
    """Extracts `(canonical_name, release_status, superseded_by)` from `**Name** (year, status, ...)`."""
    match = _CANONICAL_RE.match(line)
    canonical = (match.group(1).strip() if match else fallback_name) or fallback_name
    raw_meta = (match.group(2) or "") if match else ""
    meta = raw_meta.lower()
    superseded_by: Optional[str] = None
    if "superseded" in meta:
        status = "superseded"
        sup_match = _SUPERSEDED_BY_RE.search(raw_meta)
        if sup_match:
            superseded_by = _normalize_successor_name(sup_match.group(1), canonical)
    elif any(tok in meta for tok in ("upcoming", "unreleased", "rumored", "announced")):
        status = "upcoming"
    elif "discontinued" in meta:
        status = "discontinued"
    elif any(tok in meta for tok in ("unknown", "not found")):
        status = "unknown"
    else:
        status = "current"
    return canonical, status, superseded_by


def extract_superseded_by(summary: str, fallback_name: str = "") -> Optional[str]:
    """Parses normalized `superseded_by` successor model name from a formatted spec summary line."""
    _, _, successor = _parse_header(str(summary or "").strip(), fallback_name)
    return successor


async def _invoke_once(
    aclient: Any,
    *,
    model_name: str,
    prompt: str,
    max_output_tokens: int,
    thinking_level: types.ThinkingLevel,
    timeout_s: float,
) -> tuple[str, list[str], list[str]]:
    cfg = _make_config(max_output_tokens, thinking_level=thinking_level)
    response = await asyncio.wait_for(
        aclient.models.generate_content(
            model=model_name,
            contents=prompt,
            config=cfg,
        ),
        timeout=timeout_s,
    )
    text = (getattr(response, "text", None) or "").strip()
    if not text:
        raise ShoeSearchError(f"Empty grounded shoe response from {model_name}")
    return text, _extract_sources(response), _extract_search_queries(response)


async def _call_grounded(
    aclient: Any,
    prompt: str,
    *,
    max_output_tokens: int,
    timeout_s: float = SHOE_SEARCH_TIMEOUT_S,
) -> tuple[str, list[str], list[str], str]:
    """Runs fast LOW-thinking search on `onboarding_model`; retries once only if 0 chunks AND 0 queries."""
    primary = onboarding_model()
    fallback = coach_fallback_model()

    # Step 1: Primary call on gemini-3.5-flash-lite (LOW).
    try:
        text, sources, queries = await _invoke_once(
            aclient,
            model_name=primary,
            prompt=prompt,
            max_output_tokens=max_output_tokens,
            thinking_level=types.ThinkingLevel.LOW,
            timeout_s=timeout_s,
        )
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        if fallback != primary and _should_failover(exc):
            logger.warning(
                "Shoe search failed on %s (%s); failing over to %s",
                primary,
                detail,
                fallback,
            )
            try:
                fb_text, fb_sources, fb_queries = await _invoke_once(
                    aclient,
                    model_name=fallback,
                    prompt=prompt,
                    max_output_tokens=FALLBACK_MAX_OUTPUT_TOKENS,
                    thinking_level=types.ThinkingLevel.LOW,
                    timeout_s=timeout_s,
                )
            except Exception as fb_exc:
                fb_detail = f"{type(fb_exc).__name__}: {fb_exc}" if str(fb_exc) else type(fb_exc).__name__
                raise ShoeSearchError(
                    f"Grounded shoe search failed on {primary} ({detail}) and {fallback} ({fb_detail})"
                ) from fb_exc
            if not fb_sources and not fb_queries:
                logger.warning("Grounded shoe search on %s returned 0 chunks and 0 search queries", fallback)
            return fb_text, fb_sources, fb_queries, fallback
        raise ShoeSearchError(f"Grounded shoe search failed on {primary}: {detail}") from exc

    if sources or queries:
        return text, sources, queries, primary

    # Step 2: Retry once at LOW on primary only when Google Search genuinely skipped (0 chunks AND 0 queries).
    best = (text, sources, queries, primary)
    logger.warning("Shoe search on %s skipped Google Search (0 chunks, 0 queries); retrying once (LOW)", primary)
    try:
        r_text, r_sources, r_queries = await _invoke_once(
            aclient,
            model_name=primary,
            prompt=prompt,
            max_output_tokens=max_output_tokens,
            thinking_level=types.ThinkingLevel.LOW,
            timeout_s=timeout_s,
        )
    except Exception as retry_exc:
        logger.warning("Ungrounded retry failed on %s (%s)", primary, type(retry_exc).__name__)
        return best

    if r_sources or r_queries:
        return r_text, r_sources, r_queries, primary
    logger.warning("Grounded shoe search on %s returned 0 chunks and 0 search queries after retry", primary)
    return best


def _build_single_spec_prompt(model: str, today: date) -> str:
    return (
        f"Today is {today.isoformat()}. Run web searches for {model}: "
        f"(1) check whether a newer generation/successor (e.g. v2, 4, v5, v6) was released by {today.isoformat()}, AND "
        "(2) get RunRepeat lab measurements + official specs (also Doctors of Running, Believe in the Run, Road Trail Run). "
        "If no version number is given in the input, output ONLY the NEWEST released generation; "
        "if a version IS given, output that version and mark `superseded by <Newer>` if a newer one exists.\n"
        "Output ONLY ONE compact line (<=36 words, no intro/outro):\n"
        "**Canonical Name** (<year>, current|superseded by <Newer>|upcoming|discontinued|unknown, "
        "<category>, neutral|stable_neutral|stability): Drop <X>mm (lab <Y>mm) | Stack <H>/<F>mm "
        "(lab <H>/<F>mm) | <weight>g | <foam & verified HA/ER%> | <plate/rods & verified stiffness N> | "
        "Mechanics: <rocker, base width, torsional stability>\n"
        "Rules: report ONLY objective specs, lab measurements, and physical geometry/flex (never invent subjective "
        "calf-load verdicts or copy template words literally); omit unverified fields (never print '--mm', 'unverified', "
        "'Max/Max', or empty labels); never confuse HA durometer with ER% energy return; "
        "ensure lab drop equals lab heel minus lab forefoot."
    )


def _build_completeness_retry_prompt(model: str, partial_summary: str, today: date) -> str:
    return (
        f"Today is {today.isoformat()}. Search official brand specs and RunRepeat lab measurements for {model} "
        "specifically to verify its numeric heel-to-toe drop (mm), heel/forefoot stack height (mm), and weight (g). "
        f"Previous partial line was missing core numbers: {partial_summary}\n"
        "Output ONLY ONE compact line (<=36 words, no intro/outro) in the exact format:\n"
        "**Canonical Name** (<year>, current|superseded by <Newer>|upcoming|discontinued|unknown, "
        "<category>, neutral|stable_neutral|stability): Drop <X>mm (lab <Y>mm) | Stack <H>/<F>mm "
        "(lab <H>/<F>mm) | <weight>g | <foam & verified HA/ER%> | <plate/rods & verified stiffness N> | "
        "Mechanics: <rocker, base width, torsional stability>\n"
        "Rules: report ONLY objective specs, lab measurements, and physical geometry/flex (never invent subjective "
        "calf-load verdicts or copy template words literally); omit unverified fields (never print '--mm', 'unverified', "
        "'Max/Max', or empty labels); never confuse HA durometer with ER% energy return; "
        "ensure lab drop equals lab heel minus lab forefoot."
    )


def _build_discovery_prompt(query: str, today: date) -> str:
    return (
        f"Today is {today.isoformat()}. Search the web (RunRepeat, Doctors of Running, Believe in the Run, "
        f"Road Trail Run) for the 3 best CURRENT-GENERATION running shoes available in {today.year} "
        f"matching: {query}.\n"
        f"CRITICAL: Pick ONLY the highest released version of every line as of {today.isoformat()}—"
        "including v2 of unnumbered models (e.g. never list EVO SL if EVO SL 2 is out, or v4/v5 if v6 is out). "
        "Exclude superseded models.\n"
        "Output ONLY 3 shoe model names, one per line, newest first, no bullets/numbers/extra text."
    )


async def lookup_shoe_specs(models: list[str], today: date) -> dict[str, Any]:
    """Fans out one fast grounded search per shoe model in parallel."""
    clean = [m.strip() for m in models if m and m.strip()]
    if not clean:
        return {"shoes": [], "failed": []}

    http_options = types.HttpOptions(retry_options=_RETRY_OPTIONS)
    async with genai.Client(http_options=http_options).aio as aclient:

        async def _fetch_one(name: str) -> dict[str, Any]:
            raw_text, sources, queries, model_used = await _call_grounded(
                aclient,
                _build_single_spec_prompt(name, today),
                max_output_tokens=SPEC_MAX_OUTPUT_TOKENS,
            )
            summary = _sanitize_spec_summary(raw_text)
            if not summary:
                raise ShoeSearchError(f"Empty summary for {name}")
            canonical, status, superseded_by = _parse_header(summary, name)

            # One targeted completeness retry if a released/superseded shoe missed core numeric Drop/Stack/Weight.
            if (sources or queries) and status in ("current", "superseded") and not has_core_specs(summary):
                logger.info("Shoe spec for %r missing core metrics (%s); running completeness retry", canonical, summary)
                try:
                    r_text, r_sources, r_queries, r_model = await _call_grounded(
                        aclient,
                        _build_completeness_retry_prompt(canonical, summary, today),
                        max_output_tokens=SPEC_MAX_OUTPUT_TOKENS,
                    )
                except Exception as exc:
                    logger.warning("Completeness retry failed for %r: %s", canonical, exc)
                else:
                    r_summary = _sanitize_spec_summary(r_text)
                    if r_summary and (r_sources or r_queries) and _core_spec_score(r_summary) > _core_spec_score(summary):
                        summary = r_summary
                        sources = list(dict.fromkeys([*r_sources, *sources]))[:5]
                        queries = list(dict.fromkeys([*r_queries, *queries]))
                        model_used = r_model
                        canonical, status, superseded_by = _parse_header(summary, canonical)

            return {
                "requested_name": name,
                "canonical_name": canonical,
                "release_status": status,
                "superseded_by": superseded_by,
                "summary": summary,
                "sources": sources,
                "search_queries": queries,
                "grounded": bool(sources or queries),
                "model": model_used,
            }

        results = await asyncio.gather(*(_fetch_one(m) for m in clean), return_exceptions=True)

    shoes: list[dict[str, Any]] = []
    failed: list[str] = []
    last_exc: Optional[Exception] = None
    for name, res in zip(clean, results):
        if isinstance(res, Exception):
            logger.warning("Grounded shoe lookup failed for %r: %s", name, res)
            failed.append(name)
            last_exc = res
        else:
            shoes.append(res)

    if not shoes and last_exc is not None:
        raise ShoeSearchError(f"All shoe lookups failed: {last_exc}") from last_exc
    return {"shoes": shoes, "failed": failed}


async def discover_shoes(query: str, today: date) -> dict[str, Any]:
    """Runs a fast grounded candidate-only discovery search on `onboarding_model`."""
    clean = (query or "").strip()
    if not clean:
        return {"candidates": [], "text": "", "sources": [], "search_queries": [], "grounded": False, "model": ""}

    http_options = types.HttpOptions(retry_options=_RETRY_OPTIONS)
    async with genai.Client(http_options=http_options).aio as aclient:
        text, sources, queries, model_used = await _call_grounded(
            aclient,
            _build_discovery_prompt(clean, today),
            max_output_tokens=DISCOVERY_MAX_OUTPUT_TOKENS,
        )
    candidates = parse_discovery_candidates(text, limit=3)
    return {
        "candidates": candidates,
        "text": _sanitize_discovery_text(text),
        "sources": sources,
        "search_queries": queries,
        "grounded": bool(sources or queries),
        "model": model_used,
    }
