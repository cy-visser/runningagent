"""One Google-Search-grounded Gemini call per shoe lookup, returning structured JSON specs."""

from __future__ import annotations

import asyncio
from datetime import date
import json
import logging
from typing import Any, Optional
import urllib.parse

from google import genai
from google.genai import types

from .config import coach_fallback_model, onboarding_model

logger = logging.getLogger(__name__)

SHOE_SEARCH_TIMEOUT_S = 25.0
MAX_OUTPUT_TOKENS = 4096
MAX_PICKS = 3
MAX_SUCCESSORS = 2

_SYSTEM_INSTRUCTION = (
    "You are a live web-search running shoe verifier. ALWAYS invoke google_search before answering—"
    "never answer from training memory. Prioritize the newest generation released as of today and omit "
    "any field not confirmed in live search results."
)
_RETRY_OPTIONS = types.HttpRetryOptions(attempts=2, initial_delay=1.0, exp_base=2, http_status_codes=[429, 503])
_KNOWN_SOURCE_LABELS = {
    "runrepeat.com": "RunRepeat",
    "doctorsofrunning.com": "Doctors of Running",
    "believeintherun.com": "Believe in the Run",
    "roadtrailrun.com": "Road Trail Run",
    "runningwarehouse.com": "Running Warehouse",
    "runnersworld.com": "Runner's World",
    "solereview.com": "Solereview",
    "runtesters.com": "RunTesters",
}
_IGNORED_SOURCE_PHRASES = ("current time information", "local time in", "weather in ", "time in ")
_STATUSES = ["current", "superseded", "upcoming", "discontinued", "unknown"]

_NUM = {"type": "number"}
_STR = {"type": "string"}
_SHOE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "requested_name": _STR,
        "canonical_name": _STR,
        "year": {"type": "integer"},
        "release_status": {"type": "string", "enum": _STATUSES},
        "superseded_by": _STR,
        "category": _STR,
        "support": _STR,
        "heel_stack_mm": _NUM,
        "forefoot_stack_mm": _NUM,
        "drop_mm": _NUM,
        "lab_heel_stack_mm": _NUM,
        "lab_forefoot_stack_mm": _NUM,
        "weight_g": _NUM,
        "foam": _STR,
        "energy_return_pct": _NUM,
        "plate": _STR,
        "mechanics": _STR,
        "sources": {"type": "array", "items": _STR},
    },
    "required": ["canonical_name", "release_status"],
}
RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "shoes": {"type": "array", "items": _SHOE_SCHEMA},
        "successors": {"type": "array", "items": _SHOE_SCHEMA},
        "picks": {"type": "array", "items": _SHOE_SCHEMA},
    },
    "required": ["shoes"],
}


class ShoeSearchError(RuntimeError):
    """Raised when the grounded shoe search fails or returns unparseable JSON on every model."""


def _friendly_source_label(title: Any, uri: Optional[str] = None) -> Optional[str]:
    candidates = [str(title or "").strip()]
    if uri:
        host = (urllib.parse.urlparse(uri).hostname or "").lower().removeprefix("www.")
        if "vertexaisearch.cloud.google.com" not in host:
            candidates.append(host)
    candidates = [c for c in candidates if c and not any(p in c.lower() for p in _IGNORED_SOURCE_PHRASES)]
    for raw in candidates:
        low = raw.lower().removeprefix("www.")
        for domain, label in _KNOWN_SOURCE_LABELS.items():
            if domain in low or low == label.lower():
                return label
    return candidates[0].removeprefix("www.")[:60] if candidates else None


def _dedupe(items: Any, limit: int = 5) -> list[str]:
    return list(dict.fromkeys(s for s in (str(i or "").strip() for i in items or []) if s))[:limit]


def _grounding(response: Any) -> tuple[list[str], list[str]]:
    """Returns deduplicated `(source_labels, web_search_queries)` from Vertex AI grounding metadata."""
    candidates = getattr(response, "candidates", None) or []
    metadata = getattr(candidates[0], "grounding_metadata", None) if candidates else None
    labels = [
        _friendly_source_label(getattr(c.web, "title", None), getattr(c.web, "uri", None))
        for c in getattr(metadata, "grounding_chunks", None) or []
        if getattr(c, "web", None)
    ]
    return _dedupe(labels), _dedupe(getattr(metadata, "web_search_queries", None), limit=10)


def parse_json_object(text: str) -> dict[str, Any]:
    """Strictly parses the first `{` .. last `}` block of `text` (tolerates code fences); raises ShoeSearchError."""
    raw = str(text or "")
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ShoeSearchError("Grounded shoe response contained no JSON object")
    try:
        payload = json.loads(raw[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ShoeSearchError(f"Malformed grounded shoe JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ShoeSearchError("Grounded shoe JSON is not an object")
    return payload


def build_prompt(models: list[str], query: Optional[str], today: date) -> str:
    iso = today.isoformat()
    parts = [
        f"Today is {iso}. Use google_search (RunRepeat lab tests, Doctors of Running, Believe in the Run, "
        "Road Trail Run, official brand pages) and return ONLY a JSON object "
        '{"shoes": [...], "successors": [...], "picks": [...]}.'
    ]
    if models:
        parts.append(
            f"`shoes`: one entry per requested shoe {json.dumps(models)} (echo it as `requested_name`). If no "
            "version number is given, describe the NEWEST released generation; if a version is given, describe "
            f"that version and check whether a newer generation was released by {iso}: if so set release_status "
            "`superseded` and `superseded_by` to the successor's full name"
            + (" AND add the successor's own specs to `successors`." if not query else ".")
        )
    if query:
        parts.append(
            f"`picks`: the {MAX_PICKS} best CURRENT-GENERATION running shoes available in {today.year} matching: "
            f"{query}. Only the highest released version of every line as of {iso} (e.g. never EVO SL if EVO SL 2 "
            "is out, or v4/v5 if v6 is out); exclude superseded models and shoes already listed in `shoes`."
        )
    parts.append(
        "Fields: brand heel/forefoot stack and drop from the brand; `lab_*` from RunRepeat lab measurements; "
        "weight in grams (US M9); foam name with verified HA durometer in `foam` (never confuse HA with "
        "`energy_return_pct`); plate/rods with verified stiffness in `plate`; `mechanics` = rocker, base width, "
        "torsional stability. Objective specs only, no subjective verdicts; OMIT any field not confirmed by "
        "search results; list the review/lab sites you used in `sources`."
    )
    return "\n".join(parts)


def _make_config() -> types.GenerateContentConfig:
    """Google Search grounding + JSON schema (Vertex AI Gemini accepts a schema alongside built-in tools)."""
    return types.GenerateContentConfig(
        system_instruction=_SYSTEM_INSTRUCTION,
        tools=[types.Tool(google_search=types.GoogleSearch())],
        response_mime_type="application/json",
        response_json_schema=RESPONSE_SCHEMA,
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
        max_output_tokens=MAX_OUTPUT_TOKENS,
    )


async def fetch_grounded_payload(
    models: list[str], query: Optional[str], today: date
) -> tuple[dict[str, Any], list[str], list[str], str]:
    """ONE grounded call -> `(payload, sources, search_queries, model)`; fails over to the fallback model on
    error, malformed JSON, or a response that skipped Google Search (0 chunks AND 0 queries)."""
    prompt = build_prompt(models, query, today)
    ungrounded: Optional[tuple[dict[str, Any], list[str], list[str], str]] = None
    errors: list[str] = []
    async with genai.Client(http_options=types.HttpOptions(retry_options=_RETRY_OPTIONS)).aio as aclient:
        for model_name in dict.fromkeys([onboarding_model(), coach_fallback_model()]):
            try:
                response = await asyncio.wait_for(
                    aclient.models.generate_content(model=model_name, contents=prompt, config=_make_config()),
                    timeout=SHOE_SEARCH_TIMEOUT_S,
                )
                payload = parse_json_object(getattr(response, "text", None) or "")
            except Exception as exc:
                logger.warning("Grounded shoe search failed on %s: %s: %s", model_name, type(exc).__name__, exc)
                errors.append(f"{model_name} ({type(exc).__name__}: {exc})")
                continue
            sources, queries = _grounding(response)
            if sources or queries:
                return payload, sources, queries, model_name
            logger.warning("Shoe search on %s skipped Google Search (0 chunks, 0 queries)", model_name)
            ungrounded = ungrounded or (payload, [], [], model_name)
    if ungrounded is not None:
        return ungrounded
    raise ShoeSearchError("Grounded shoe search failed on " + " and ".join(errors))


def _num(raw: Any, lo: float, hi: float) -> Optional[float]:
    """Returns `raw` as a float only when it is a plausible number in `[lo, hi]`."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw) if lo <= raw <= hi else None


def _fmt(value: float) -> str:
    return f"{round(value, 1):g}"


def _text(raw: Any) -> str:
    return " ".join(raw.split())[:120] if isinstance(raw, str) else ""


def build_specs(raw: dict[str, Any]) -> dict[str, Any]:
    """Validates numeric fields and computes drop = heel − forefoot (brand and lab) in Python."""
    specs: dict[str, Any] = {
        "heel_mm": _num(raw.get("heel_stack_mm"), 5, 60),
        "forefoot_mm": _num(raw.get("forefoot_stack_mm"), 3, 60),
        "lab_heel_mm": _num(raw.get("lab_heel_stack_mm"), 5, 60),
        "lab_forefoot_mm": _num(raw.get("lab_forefoot_stack_mm"), 3, 60),
        "weight_g": _num(raw.get("weight_g"), 80, 500),
        "energy_return_pct": _num(raw.get("energy_return_pct"), 45, 100),
    }
    if specs["heel_mm"] is not None and specs["forefoot_mm"] is not None:
        specs["drop_mm"] = round(specs["heel_mm"] - specs["forefoot_mm"], 1)
    else:
        specs["drop_mm"] = _num(raw.get("drop_mm"), -5, 20)
    if specs["lab_heel_mm"] is not None and specs["lab_forefoot_mm"] is not None:
        specs["lab_drop_mm"] = round(specs["lab_heel_mm"] - specs["lab_forefoot_mm"], 1)
    return {k: v for k, v in specs.items() if v is not None}


def has_core_specs(specs: dict[str, Any]) -> bool:
    """True when drop, heel/forefoot stack, and weight are all known."""
    return all(k in specs for k in ("drop_mm", "heel_mm", "forefoot_mm", "weight_g"))


def render_summary(rec: dict[str, Any], raw: dict[str, Any]) -> str:
    """Renders `**Name** (year, status, category, support): Drop | Stack | weight | Foam | Plate | Mechanics`."""
    specs = rec["specs"]
    status = rec["release_status"]
    if status == "superseded" and rec.get("superseded_by"):
        status = f"superseded by {rec['superseded_by']}"
    year = raw.get("year") if isinstance(raw.get("year"), int) else None
    meta = ", ".join(str(m) for m in (year, status, _text(raw.get("category")), _text(raw.get("support"))) if m)
    has_lab = "lab_drop_mm" in specs
    lab_drop = f" (lab {_fmt(specs['lab_drop_mm'])}mm)" if has_lab else ""
    lab_stack = f" (lab {_fmt(specs['lab_heel_mm'])}/{_fmt(specs['lab_forefoot_mm'])}mm)" if has_lab else ""
    segs: list[str] = []
    if "drop_mm" in specs or has_lab:
        segs.append("Drop" + (f" {_fmt(specs['drop_mm'])}mm" if "drop_mm" in specs else "") + lab_drop)
    has_stack = "heel_mm" in specs and "forefoot_mm" in specs
    if has_stack or has_lab:
        brand = f" {_fmt(specs['heel_mm'])}/{_fmt(specs['forefoot_mm'])}mm" if has_stack else ""
        segs.append(f"Stack{brand}{lab_stack}")
    if "weight_g" in specs:
        segs.append(f"{_fmt(specs['weight_g'])}g")
    foam = _text(raw.get("foam"))
    if "energy_return_pct" in specs:
        foam = f"{foam}, ER {_fmt(specs['energy_return_pct'])}%".lstrip(", ")
    plate, mechanics = _text(raw.get("plate")), _text(raw.get("mechanics"))
    for label, value in (("Foam", foam), ("Plate", plate), ("Mechanics", mechanics)):
        if value:
            segs.append(f"{label}: {value}")
    head = f"**{rec['canonical_name']}**" + (f" ({meta})" if meta else "")
    return f"{head}: {' | '.join(segs)}" if segs else head


def _successor_name(raw: Any, canonical: str) -> Optional[str]:
    clean = _text(raw).strip(" .,;:*")
    if not clean or clean.lower() in ("newer", "unknown") or clean.lower() == canonical.lower():
        return None
    brand = canonical.split()[0] if len(canonical.split()) >= 2 else ""
    if brand and not clean.lower().startswith(brand.lower()):
        clean = f"{brand} {clean}"
    return clean


def build_record(raw: Any, *, sources: list[str], queries: list[str], model: str) -> Optional[dict[str, Any]]:
    """Turns one JSON shoe entry into the record shape cached in Firestore and rendered by the tool."""
    if not isinstance(raw, dict):
        return None
    canonical = _text(raw.get("canonical_name")) or _text(raw.get("requested_name"))
    if not canonical:
        return None
    status = raw.get("release_status") if raw.get("release_status") in _STATUSES else "unknown"
    grounded = bool(sources or queries)
    rec: dict[str, Any] = {
        "requested_name": _text(raw.get("requested_name")) or canonical,
        "canonical_name": canonical,
        "release_status": status,
        "superseded_by": _successor_name(raw.get("superseded_by"), canonical) if status == "superseded" else None,
        "specs": build_specs(raw),
        # Per-shoe review sites are trusted only when the response itself was grounded.
        "sources": (_dedupe(map(_friendly_source_label, raw.get("sources") or [])) or sources) if grounded else [],
        "search_queries": queries,
        "grounded": grounded,
        "model": model,
    }
    rec["core_specs"] = has_core_specs(rec["specs"])
    rec["summary"] = render_summary(rec, raw)
    return rec


async def search_shoes(models: list[str], query: Optional[str], today: date) -> dict[str, Any]:
    """Looks up `models` specs (+ successors) and/or `query` picks in ONE grounded call."""
    clean = [m.strip() for m in models if m and m.strip()]
    payload, sources, queries, model = await fetch_grounded_payload(clean, query, today)

    def _records(key: str, limit: int) -> list[dict[str, Any]]:
        items = payload.get(key) if isinstance(payload.get(key), list) else []
        out = [build_record(r, sources=sources, queries=queries, model=model) for r in items[:limit]]
        return [r for r in out if r]

    return {
        "shoes": _records("shoes", len(clean) + 2),
        "successors": _records("successors", MAX_SUCCESSORS) if not query else [],
        "picks": _records("picks", MAX_PICKS + 2) if query else [],
        "sources": sources,
        "search_queries": queries,
        "grounded": bool(sources or queries),
        "model": model,
    }
