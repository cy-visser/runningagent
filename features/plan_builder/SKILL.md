---
name: plan-builder
description: New training block or full-block overhaul via weekly codes.
---

# Plan Builder Skill

Builds a **new training block** or **full-block overhaul** from `PLAN CONTEXT` (`stage_workout_changes` handles edits to existing plans).

## Rules
- Target **NEXT UNPLANNED GOAL** after intake agreement (`mode="overhaul"` needs no intake). Ground weekly km, intensity, spacing, LR progression, and strength in `PLAN CONTEXT` + North-Star trajectory (scale partial `W1` proportionally; trim total LR distance when adding quality inside `L`). Use `@M:SS`/`@M:SS-M:SS` for buffered specific paces (when TP threshold exists; `@5K`/`@10K`/`@HM`/`@M` are unbuffered) alongside `E`/`R`/`L` + `T`/`I`/`Rp`/`F` reserve.
- **Taper & phase scaling (reason from goal role, North Star, distance & load—never a generic multi-week taper)**: `phase="taper"` switches `S` strength to activation-only. On a **stepping-stone `sub-goal` toward a North Star**, protect North-Star volume, LR continuity, and heavy strength—keep pre-race weeks in `build`/`peak` and freshen only briefly heading into race day (especially on short 5K/10K sub-goals). Reserve progressive multi-week tapers for **main / North-Star long-distance A-races** scaled to distance and accumulated load; train through `C` sub-races and freshen only briefly before `B` races.
- When a long run includes quality, keep it on `L` with `+` segments (never replace `L` with `P`/`M`); quality runs auto-add WU + strides + CD. Use `RACE <dist> @<pace> [Name]` (all-out) or `EVENT <dist> @<pace> [Name]` (controlled, no WU/CD).
- Pair every goal/intermediate race workout with a `plan["events"]` item: `{"date":"YYYY-MM-DD","name":"...","distance_km":float,"priority":"A"|"B"|"C","goal_time":"H:MM:SS"|null,"goal_place":int|null,"goal_pr":bool|null}` (`A` = block goal; `B`/`C` = tune-up/event).

## Output Contract
Call `stage_training_plan(plan, message, base_staged_id="")` **once** (ends turn; no separate text, no week tables):
- `plan`: `{"start_date":"YYYY-MM-DD","mode":"new"|"overhaul","weeks":["W1 | base | Focus | Mon: B 45' Z2; S 40' heavy-lower | Tue: I 6x1k r2' | Sun: L 24", ...],"events":[...]}` (omit rest days in `"new"` unless clearing a session with `REST`).
- `message`:
  - **Initial (`### Block Strategy`, <= 120 words)**: 1 lead sentence + 3-4 compact items (`1. **Volume & Long Runs:**`, `2. **Intensity & Rhythm:**`, `3. **Strength & Cross-Training:**` if any, `4. **Watchpoints:**`).
  - **Revision (`### Plan Update`, <= 90-120 words)**: pass `base_staged_id` with **ONLY the changed weeks** and delta-only rationale. On `errors`, fix codes and re-call without asking.
