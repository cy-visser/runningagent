"""Structured plan-audit web report payload (`audit_report_data`)."""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from ....shared.web_report_payload import schedule_report_payload
from .long_run_annotations import format_week_long_run

AUDIT_REPORT_STATE_KEY = "audit_report_data"


def audit_report_data(
    q_start: date,
    q_end: date,
    weeks: Optional[list[dict[str, Any]]],
) -> dict[str, Any]:
    """Structured plan-audit payload (`audit_report_data`) stored in session state."""
    return schedule_report_payload(q_start, q_end, weeks, format_long_run=format_week_long_run)
