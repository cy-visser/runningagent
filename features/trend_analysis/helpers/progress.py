from datetime import date
from statistics import mean
from typing import Callable, Optional

from ....shared.dates import monday_of
from ....shared.units import fmt_clock
from .weekly_rows import key_run_label

SUMMARY_WEEKS = 4                   # compares first vs last complete weeks (up to 4 each)


def _num(fmt: str) -> Callable[[float], str]:
    return fmt.format


def _pace(seconds: float) -> str:
    return f"{fmt_clock(seconds)}/km"


def _pace_change(seconds: float) -> str:
    return f"{seconds:+.0f} s/km"


def progress_markers(goal_label: Optional[str] = None) -> tuple:
    """(key, label, higher_is_better, value_fmt, change_fmt) per displayed progress marker."""
    return (
        ("ctl", "CTL (fitness)", True, _num("{:.1f}"), _num("{:+.1f}")),
        ("km", "Weekly running km", True, _num("{:.0f}"), _num("{:+.0f}")),
        ("easy_ef", "Aerobic EF (calm/cool)", True, _num("{:.3f}"), _num("{:+.3f}")),
        ("lt1_pace_s", "Pace @ LT1 (top of zone 2)", False, _pace, _pace_change),
        ("lt2_pace_s", "Pace @ LT2 (LTHR)", False, _pace, _pace_change),
        ("key_decoupling", f"Key-run Pa:Hr % ({key_run_label(goal_label)})", False,
         _num("{:.1f}"), _num("{:+.1f}")),
        ("rd_gct_ms", "Ground contact @ easy (ms)", False, _num("{:.0f}"), _num("{:+.0f}")),
        ("rd_vert_ratio_pct", "Vertical ratio @ easy (%)", False, _num("{:.1f}%"), _num("{:+.1f} pp")),
        ("hrv", "HRV (ms)", True, _num("{:.0f}"), _num("{:+.0f}")),
        ("rhr", "Resting HR (bpm)", False, _num("{:.0f}"), _num("{:+.0f}")),
        ("sleep_h", "Sleep (h)", True, _num("{:.1f}"), _num("{:+.1f}")),
    )


def _resolve_scope(
    complete: list[dict], layoff_info: Optional[tuple[date, Optional[int]]]
) -> tuple[list[dict], dict]:
    """Returns `(scoped_complete_weeks, basis)` anchored post-layoff when >= 2 post-layoff weeks exist."""
    if not complete:
        return [], {"mode": "window", "since": None, "layoff_days": None}

    if layoff_info and layoff_info[1]:
        eff_start, layoff_days = layoff_info
        cutoff_mon = monday_of(eff_start)
        post = [r for r in complete if r["week"] >= cutoff_mon]
        if len(post) >= 2:
            return post, {
                "mode": "post_layoff",
                "since": eff_start.isoformat(),
                "layoff_days": layoff_days,
            }

    return complete, {"mode": "window", "since": complete[0]["week"].isoformat(), "layoff_days": None}


def progress_summary(
    rows: list[dict],
    goal_label: Optional[str] = None,
    *,
    layoff_info: Optional[tuple[date, Optional[int]]] = None,
) -> tuple[list[dict], dict]:
    """Per marker: neutral factual comparison of first vs last complete weeks plus full-window best."""
    complete = [r for r in rows if r["complete"]]
    scope, basis = _resolve_scope(complete, layoff_info)
    out = []
    for key, label, higher, fmt, change_fmt in progress_markers(goal_label):
        values = [(r["week"], r[key]) for r in scope if r.get(key) is not None]
        if len(values) < 2:
            continue
        all_values = [(r["week"], r[key]) for r in complete if r.get(key) is not None]
        n = min(SUMMARY_WEEKS, max(1, len(values) // 2))
        first, latest = mean(v for _, v in values[:n]), mean(v for _, v in values[-n:])
        best = (max if higher else min)(all_values, key=lambda x: x[1])
        change = latest - first
        arrow = "→" if abs(change) < 1e-9 or fmt(first) == fmt(latest) else ("↑" if change > 0 else "↓")
        out.append({
            "key": key,
            "label": label,
            "first": fmt(first),
            "latest": fmt(latest),
            "best": f"{fmt(best[1])} (wk {best[0].isoformat()})",
            "change": change_fmt(change),
            "higher_is_better": higher,
            "arrow": arrow,
            "weeks_compared": n,
        })
    return out, basis


def format_progress_table(progress: list[dict], basis: Optional[dict] = None) -> str:
    if not progress:
        return ""
    if basis and basis.get("mode") == "post_layoff" and basis.get("since"):
        head = f"**Progress** (complete weeks since {basis['since']}, post-{basis['layoff_days']}d layoff; Best = full window):"
    else:
        head = "**Progress** (mean of the first vs last complete weeks, up to 4 each):"
    lines = [head, "",
             "| Marker | First | Latest | Best | Change | Higher is better |", "|---|---|---|---|---|---|"]
    lines += [f"| {p['label']} | {p['first']} | {p['latest']} | {p['best']} | {p['change']} "
              f"| {'yes' if p['higher_is_better'] else 'no'} |"
              for p in progress]
    return "\n".join(lines)
