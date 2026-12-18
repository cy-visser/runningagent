"""Coded texts of the plan builder: staged / applied replies, the per-week lines for the coach, errors."""


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def staged_line(totals: dict) -> str:
    ev_n = int(totals.get("events") or 0)
    ev_part = f" · {_plural(ev_n, 'race event')}" if ev_n else ""
    return (f"- **{totals['weeks']}-week plan staged:** {totals['sessions']} sessions{ev_part} ({totals['create']} new · "
            f"{totals['update']} updated · {totals['delete']} removed). Review the weeks below and press "
            "**Apply to TrainingPeaks**.")


def staged_reply(message: str, totals: dict) -> str:
    text = (message or "").strip()
    line = staged_line(totals)
    return f"{text}\n\n{line}" if text else line


ERRORS_MESSAGE = (
    "Nothing was staged: fix every listed code using its `why` hint and call "
    "stage_training_plan again with the full plan (or only the fixed weeks with base_staged_id). Do not ask the "
    "runner."
)


def give_up_text(errors: list[dict]) -> str:
    lines = ["⚠️ **Nothing was staged:** I could not build these sessions of the plan:"]
    lines += [f"- Week {e.get('week') or '?'} {e.get('day') or ''} `{e.get('code') or ''}`: {e.get('why')}"
              for e in errors[:8]]
    if len(errors) > 8:
        lines.append(f"- … and {len(errors) - 8} more")
    lines += ["", "Ask me again and I will rebuild the plan."]
    return "\n".join(lines)


CALENDAR_UNAVAILABLE_TEXT = (
    "⚠️ **Nothing was staged:** I could not read your TrainingPeaks calendar to compare the plan with it. "
    "Please try again in a moment."
)
NOTHING_STAGED_TEXT = "There is no staged training plan to apply. Ask me to build the plan first."
REPLACED_TEXT = "This plan was replaced by a newer one. Use **Apply to TrainingPeaks** on the latest plan."
PAST_DELETE_WINDOW_TEXT = (
    "Nothing to delete: that date range is already in the past. Completed and past workouts are never deleted."
)


def delete_staged_text(totals: dict, *, events_deleted: int, events_kept: int) -> str:
    parts = [
        _plural(totals["weeks"], "week"),
        f"{_plural(totals['delete'], 'planned workout')} to remove",
    ]
    if events_deleted:
        parts.append(f"{_plural(events_deleted, 'race event')} to remove")
    if events_kept:
        parts.append(f"{_plural(events_kept, 'race event')} kept")
    return (
        f"- **Deletion preview ready:** {' · '.join(parts)}. "
        "Review the weeks below and click **Delete from TrainingPeaks** to confirm."
    )


def nothing_to_delete_text(start_s: str, end_s: str, unmarks_goals: list[str]) -> str:
    text = (
        f"No upcoming planned Run, Strength, or Bike workouts were found between {start_s} and {end_s}. "
        "Completed workouts, past days, calendar notes, and other sports are untouched."
    )
    if unmarks_goals:
        names = ", ".join(f"**{g}**" for g in unmarks_goals)
        text += f" To mark {names} as unplanned, uncheck **Planned** in your Profile."
    return text


def week_not_found_text(week: int) -> str:
    return f"⚠️ Week {week} is not part of the staged plan."


def week_failed_text(week: int, errors: list[str]) -> str:
    detail = "; ".join(errors[:3]) + (" …" if len(errors) > 3 else "")
    return f"⚠️ **Week {week} was not fully saved** ({detail}). Press **Resume** to retry it."


def applied_text(applied: dict, staged: dict) -> str:
    """'✅ **TrainingPeaks updated:** 24 weeks · 148 sessions (120 created, 18 updated, 10 removed).' + failures."""
    done = set(applied["weeks_done"])
    if staged.get("mode") == "delete":
        ev_del = int(applied.get("deleted_events") or 0)
        removed = [f"{_plural(applied['deleted'], 'workout')} removed"]
        if ev_del:
            removed.append(f"{_plural(ev_del, 'race event')} removed")
        text = f"✅ **Plan deleted from TrainingPeaks:** {_plural(len(done), 'week')} · {' · '.join(removed)}."
        unmarks = staged.get("unmarks_goals") or []
        if applied.get("done") and unmarks:
            names = ", ".join(f"**{g}**" for g in unmarks)
            text += f" Marked {names} as unplanned (the goal stays in your profile)."
        if applied["failed_weeks"]:
            weeks = ", ".join(str(w) for w in applied["failed_weeks"])
            text += (f"\n\n⚠️ Not removed: {_plural(applied['failed'], 'item')} in week(s) {weeks}. "
                     "Press **Resume** to retry them.")
        return text
    sessions = sum(w["sessions"] for w in staged["weeks"] if w["week"] in done)
    text = (f"✅ **TrainingPeaks updated:** {_plural(len(done), 'week')} · {_plural(sessions, 'session')} "
            f"({applied['created']} created, {applied['updated']} updated, {applied['deleted']} removed).")
    if applied["failed_weeks"]:
        weeks = ", ".join(str(w) for w in applied["failed_weeks"])
        text += (f"\n\n⚠️ Not saved: {_plural(applied['failed'], 'session')} in week(s) {weeks}. "
                 "Press **Resume** to retry them.")
    return text
