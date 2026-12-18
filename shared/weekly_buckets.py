"""Weekly (ISO week) aggregation of workouts, shared by plan audit, schedule lookup, and check-in."""

from collections import Counter
from datetime import date, timedelta
import re
from typing import Any, Optional

from .dates import iso_week_key, parse_date
from .sports import BIKE_SPORTS, NON_TRAINING_SPORTS, RUN_SPORTS, STRENGTH_SPORTS, is_quality_title
from .workout_status import is_workout_completed

PRESCRIPTION_MAX_CHARS = 120
_MAIN_LINE_RE = re.compile(r"^main(?:\s+set)?\s*:\s*(.+)$", re.IGNORECASE)
_SKIP_DESC_RE = re.compile(r"^(?:plan\s+code\s*:|warm[- ]?up\b|cool[- ]?down\b)", re.IGNORECASE)
_PLAN_CODE_LINE_RE = re.compile(r"^plan\s+code\s*:", re.IGNORECASE)
_WU_STRIDES_RE = re.compile(r"^\d+'\s*WU\s*·\s*(\d+)×\s*\(\d+[\"'s]?\s*@\s*[^)]+\)\s*·\s*", re.IGNORECASE)
_WU_ONLY_RE = re.compile(r"^\d+'\s*WU\s*·\s*", re.IGNORECASE)
_CD_SUFFIX_RE = re.compile(r"\s*·\s*\d+'\s*CD$", re.IGNORECASE)
_EASY_Z2_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?\s*k(?:m)?\s+)?easy\s+(?:(?:z[12](?:/z?[12])?|aerobic|recovery)\s+)*run"
    r"(?:\s+in\s+zone\s+\d+)?\s*\(([^)]+)\)\.?$",
    re.IGNORECASE,
)
_GENERIC_EASY_PROSE_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?\s*k(?:m)?\s+)?(?:zone\s+[12]\s+)?easy\s+"
    r"(?:(?:z[12](?:/z?[12])?|aerobic|recovery|long|shakeout)\s+)*run\b",
    re.IGNORECASE,
)
_EASY_KEEP_DETAIL_RE = re.compile(
    r"\d:\d{2}|\d+\s*[x×]\s*\d+|·|@|\b(?:stride\w*|rpe|watts?|ftp)\b",
    re.IGNORECASE,
)
_HR_CAP_RE = re.compile(
    r"(?:\bHR\s*(?:<|<=|≤|under|below)\s*|heart\s+rate\s+(?:strictly\s+)?(?:<|<=|≤|under|below)\s*)"
    r"(\d{2,3})(?:\s*bpm)?\b",
    re.IGNORECASE,
)
_HR_ONLY_RE = re.compile(r"^HR\s*<\s*(\d{2,3})(?:\s*bpm)?$", re.IGNORECASE)
_ANY_BPM_RE = re.compile(r"\b\d{2,3}\s*bpm\b", re.IGNORECASE)
_EASY_STRIDES_ONLY_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?\s*k(?:m)?\s+)?easy\s+(?:aerobic\s+)?run\s+(?:with|\+)\s+strides\.?$",
    re.IGNORECASE,
)
_DEDUP_MIN_CHARS = 30
_DIST_PACE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*km\s*@\s*(.+)$", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)


def clean_description_lines(raw_desc: Any, summary_line: Optional[str] = None) -> list[str]:
    """Non-empty workout description lines with internal `Plan code:` footers (and duplicate `summary_line`) removed."""
    lines = [ln.strip() for ln in str(raw_desc or "").splitlines() if ln.strip()]
    kept: list[str] = []
    for idx, ln in enumerate(lines):
        if _PLAN_CODE_LINE_RE.match(ln):
            continue
        if idx == 0 and summary_line and ln.casefold() == summary_line.strip().casefold():
            continue
        kept.append(ln)
    return kept


def compact_prescription(description: Any) -> Optional[str]:
    """Compact 1-line workout prescription from `description` (builder summary, `Main:` exercises, or coach line)."""
    lines = [ln.strip() for ln in str(description or "").splitlines() if ln.strip()]
    if not lines:
        return None
    chosen: Optional[str] = None
    for ln in lines:
        if m := _MAIN_LINE_RE.match(ln):
            chosen = m.group(1).strip()
            break
    if not chosen:
        chosen = next((ln for ln in lines if not _SKIP_DESC_RE.match(ln)), None)
        if chosen and ". " in chosen and "·" not in chosen and "×" not in chosen:
            first_sent = chosen.split(". ", 1)[0].rstrip(".") + "."
            if len(first_sent) >= 20:
                chosen = first_sent
    if not chosen:
        return None
    if _WU_STRIDES_RE.match(chosen):
        chosen = _WU_STRIDES_RE.sub(r"WU+\1str · ", chosen)
    elif _WU_ONLY_RE.match(chosen):
        chosen = _WU_ONLY_RE.sub("WU · ", chosen)
    chosen = _CD_SUFFIX_RE.sub("", chosen).strip()
    if m := _EASY_Z2_RE.match(chosen):
        chosen = re.sub(r"\bpace\s+", "", m.group(1), flags=re.IGNORECASE).strip()
    elif _GENERIC_EASY_PROSE_RE.match(chosen) and not _EASY_KEEP_DETAIL_RE.search(chosen):
        if hr := _HR_CAP_RE.search(chosen):
            chosen = f"HR <{hr.group(1)} bpm"
        elif not _ANY_BPM_RE.search(chosen):
            chosen = ""
    if not chosen:
        return None
    return chosen if len(chosen) <= PRESCRIPTION_MAX_CHARS else chosen[: PRESCRIPTION_MAX_CHARS - 1].rstrip() + "…"

_SPORT_SHORT = {
    "run": "Run",
    "running": "Run",
    "bike": "Bike",
    "cycling": "Bike",
    "strength": "Str",
    "gym": "Str",
}


def _sport_label(sport: Optional[str]) -> str:
    raw = (sport or "Run").strip()
    return _SPORT_SHORT.get(raw.lower(), raw)


def _float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def start_hhmm(start_time: Any) -> Optional[str]:
    """Extracts 'HH:MM' from an ISO start_time when non-midnight, else None."""
    raw = str(start_time or "")
    if "T" not in raw:
        return None
    hhmm = raw.split("T", 1)[1][:5]
    if len(hhmm) == 5 and hhmm[2] == ":" and hhmm != "00:00":
        return hhmm
    return None


def new_week_bucket(day: date) -> dict:
    """Creates an empty weekly aggregation bucket for the ISO week containing `day`."""
    w_start = day - timedelta(days=day.weekday())
    w_end = w_start + timedelta(days=6)
    return {
        "date_range": f"{w_start.strftime('%b %d')} - {w_end.strftime('%b %d, %Y')}",
        "start_date": w_start,
        "end_date": w_end,
        "total_distance_km": 0.0,
        "long_km": 0.0,
        "long_duration_h": None,
        "total_tss": 0.0,
        "easy_count": 0,
        "quality_count": 0,
        "bike_count": 0,
        "strength_count": 0,
        "other_sport_count": 0,
        "session_items": [],
        "notes": [],
    }


def tally_workout(bucket: dict, workout: dict, w_date: date) -> None:
    """Adds one workout's volume, load and intensity classification to its week bucket.

    Completed workouts count their executed values; planned ones their planned values.
    """
    sport = (workout.get("sport") or "Run").strip()
    sport_lower = sport.lower()
    completed = is_workout_completed(workout)
    order = ("actual", "planned") if completed else ("planned", "actual")
    dist = next((_float(workout.get(f"distance_{k}_km")) for k in order if workout.get(f"distance_{k}_km")), 0.0)
    duration_h = next(
        (_float(workout.get(f"duration_{k}")) for k in order if workout.get(f"duration_{k}")),
        None,
    )
    tss = next(
        (_float(workout.get(f"tss_{k}")) for k in order if workout.get(f"tss_{k}")),
        _float(workout.get("tss")),
    )
    bucket["total_tss"] += tss

    title = workout.get("title") or sport
    if sport_lower in RUN_SPORTS:
        bucket["total_distance_km"] += dist
        category = "quality" if is_quality_title(title) else "easy"
        bucket[f"{category}_count"] += 1
        if dist > bucket["long_km"]:
            bucket["long_km"] = dist
            bucket["long_duration_h"] = duration_h
    elif sport_lower in BIKE_SPORTS:
        category = "bike"
        bucket["bike_count"] += 1
    elif sport_lower in STRENGTH_SPORTS:
        category = "strength"
        bucket["strength_count"] += 1
    else:
        category = "other"
        bucket["other_sport_count"] += 1

    w_id = workout.get("id") or workout.get("workout_id")
    bucket["session_items"].append({
        "id": str(w_id) if w_id is not None else None,
        "date": w_date,
        "time": start_hhmm(workout.get("start_time")),
        "sport": sport,
        "title": title,
        "category": category,
        "km": dist,
        "minutes": (duration_h or 0.0) * 60.0,
        "tss": tss,
        "completed": completed,
        "prescription": compact_prescription(workout.get("description")),
        "description": "\n".join(clean_description_lines(workout.get("description"))) or None,
    })


def split_missed(workouts: Optional[list[dict]], today: date) -> tuple[list[dict], list[dict]]:
    """Splits workouts into (kept, missed): a training session dated before `today` that was never
    executed is missed and must not count as done volume; everything else (completed, today, future) is kept.
    """
    kept: list[dict] = []
    missed: list[dict] = []
    for w in workouts or []:
        w_date = parse_date(w.get("date") or w.get("start_time"))
        if w_date and w_date < today and not is_workout_completed(w):
            if (w.get("sport") or "Run").strip() not in NON_TRAINING_SPORTS:
                missed.append(w)
            continue
        kept.append(w)
    return kept, missed


def build_week_buckets(workouts: Optional[list[dict]], start: date, end: date) -> dict[str, dict]:
    """Returns {iso_week_key: bucket} for every ISO week touching [start, end], with workouts tallied."""
    weeks: dict[str, dict] = {}
    cur = start - timedelta(days=start.weekday())  # Monday, so no partial week is skipped
    while cur <= end:
        weeks[iso_week_key(cur)] = new_week_bucket(cur)
        cur += timedelta(days=7)

    for w in workouts or []:
        w_date = parse_date(w.get("date") or w.get("start_time"))
        if not w_date or not (start <= w_date <= end):
            continue
        # Skip calendar rest placeholders and educational/tip cards.
        if (w.get("sport") or "Run").strip() in NON_TRAINING_SPORTS:
            continue
        bucket = weeks.get(iso_week_key(w_date))
        if bucket:
            tally_workout(bucket, w, w_date)
    return weeks


def _title_has_km(title: str, km: float) -> bool:
    return bool(re.search(rf"(?<![\d.]){re.escape(f'{km:g}')}\s*k(?:m)?\b", title, re.IGNORECASE))


def _redundant_title_prescription(title: str, prescription: str) -> bool:
    """True when `prescription` echoes `title` without adding numbers, paces, exercises, or cues."""
    if prescription.casefold() == title.strip().casefold():
        return True
    if (m := _HR_ONLY_RE.match(prescription)) and re.search(rf"<\s*{m.group(1)}\b", title):
        return True
    if _EASY_STRIDES_ONLY_RE.match(prescription) and "stride" in title.lower():
        return True
    if any(ch.isdigit() for ch in prescription):
        return False
    title_words = set(_WORD_RE.findall(title.lower()))
    presc_words = set(_WORD_RE.findall(prescription.lower()))
    return bool(title_words) and title_words.issubset(presc_words) and len(presc_words - title_words) <= 3


def _format_session_item(
    item: dict,
    multi_day: bool,
    dup_sport_days: set[tuple[date, str]],
    *,
    show_prescriptions: bool = False,
    force_planned_ids: bool = False,
    seen_prescriptions: Optional[set[tuple[str, str]]] = None,
) -> str:
    sport_raw = (item.get("sport") or "Run").strip()
    sport = _sport_label(sport_raw)
    time_str = f"@{item['time']}" if multi_day and item.get("time") else ""
    title = str(item.get("title") or sport_raw)
    km = round(float(item.get("km") or 0.0), 1)
    minutes = round(float(item.get("minutes") or 0.0))
    if km > 0:
        metric = "" if _title_has_km(title, km) else f" {km:g}km"
    elif minutes > 0:
        metric = f" {minutes}'"
    else:
        metric = ""
    need_id = (
        not item.get("completed")
        and bool(item.get("id"))
        and (force_planned_ids or (item["date"], sport_raw.lower()) in dup_sport_days)
    )
    id_str = f" [{item['id']}]" if need_id else ""
    prescription = str(item.get("prescription") or "").strip() if show_prescriptions else ""
    if prescription:
        if (m := _DIST_PACE_RE.match(prescription)) and (km <= 0 or abs(float(m.group(1)) - km) <= 0.5):
            prescription = m.group(2).strip()
        if _redundant_title_prescription(title, prescription):
            prescription = ""
        elif seen_prescriptions is not None and len(prescription) >= _DEDUP_MIN_CHARS:
            key = (title.strip().casefold(), prescription)
            if key in seen_prescriptions:
                prescription = "same"
            else:
                seen_prescriptions.add(key)
    presc_str = f" ({prescription})" if prescription else ""
    prefix = f"{sport}{time_str} " if (sport != "Run" or time_str) else ""
    return f"{prefix}'{title}'{metric}{presc_str}{id_str}"


def format_week_sessions(
    items: list[dict],
    *,
    show_prescriptions: bool = False,
    force_planned_ids: bool = False,
    seen_prescriptions: Optional[set[tuple[str, str]]] = None,
) -> str:
    """Formats a week's sessions grouped chronologically by weekday (`Tue: ... | Wed/Thu: ...`)."""
    if not items:
        return ""
    ordered = sorted(items, key=lambda s: (s["date"], s.get("time") or ""))
    planned_counts = Counter(
        (s["date"], (s.get("sport") or "Run").strip().lower())
        for s in ordered
        if not s.get("completed")
    )
    dup_sport_days = {k for k, n in planned_counts.items() if n >= 2}
    by_day: dict[date, list[dict]] = {}
    for s in ordered:
        by_day.setdefault(s["date"], []).append(s)

    groups: list[tuple[list[date], str, str, bool]] = []
    for day, day_items in by_day.items():
        multi_day = len(day_items) >= 2
        raw_rendered = "; ".join(
            _format_session_item(
                s,
                multi_day,
                dup_sport_days,
                show_prescriptions=show_prescriptions,
                force_planned_ids=force_planned_ids,
            )
            for s in day_items
        )
        mergeable = not multi_day and "[" not in raw_rendered
        if (
            mergeable
            and groups
            and groups[-1][3]
            and groups[-1][2] == raw_rendered
            and (day - groups[-1][0][-1]).days == 1
        ):
            groups[-1][0].append(day)
        else:
            rendered = (
                "; ".join(
                    _format_session_item(
                        s,
                        multi_day,
                        dup_sport_days,
                        show_prescriptions=show_prescriptions,
                        force_planned_ids=force_planned_ids,
                        seen_prescriptions=seen_prescriptions,
                    )
                    for s in day_items
                )
                if seen_prescriptions is not None
                else raw_rendered
            )
            groups.append(([day], rendered, raw_rendered, mergeable))

    day_parts = []
    for days, rendered, _, _ in groups:
        if len(days) == 1:
            label = days[0].strftime("%a")
        elif len(days) == 2:
            label = f"{days[0].strftime('%a')}/{days[1].strftime('%a')}"
        else:
            label = f"{days[0].strftime('%a')}-{days[-1].strftime('%a')}"
        day_parts.append(f"{label}: {rendered}")
    return " | ".join(day_parts)


def format_week_line(w: dict) -> str:
    """One-line weekly totals: running km, run split, cross-training and TSS."""
    w_range = w.get("date_range", "Week")
    total_vol = round(w.get("total_distance_km", 0.0), 1)
    total_tss = round(w.get("total_tss", 0.0), 1)
    easy_runs = w.get("easy_count", 0)
    quality_runs = w.get("quality_count", 0)
    total_runs = easy_runs + quality_runs

    cross_parts = []
    bike_count = w.get("bike_count", 0)
    if bike_count > 0:
        cross_parts.append(f"{bike_count} bike" if bike_count == 1 else f"{bike_count} bikes")
    strength_count = w.get("strength_count", 0)
    if strength_count > 0:
        cross_parts.append(f"{strength_count} strength")
    other_count = w.get("other_sport_count", 0)
    if other_count > 0:
        cross_parts.append(f"{other_count} other")
    cross_str = f" | {', '.join(cross_parts)}" if cross_parts else ""

    return (
        f"* **{w_range}:** {total_vol} km ({total_runs} runs: {easy_runs} easy, "
        f"{quality_runs} quality{cross_str}) | TSS: {total_tss}"
    )
