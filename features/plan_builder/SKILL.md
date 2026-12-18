---
name: plan-builder
description: New training block or full-block overhaul via weekly codes.
---

# Plan Builder Skill

Builds a **new training block** or **full-block overhaul** from `PLAN CONTEXT` (`stage_workout_changes` handles edits to existing plans).

## Rules
- Target the block in `PLAN CONTEXT` (goal block, custom/bridge block, or `mode="overhaul"`). The runner's intake is in their brief (`Focus`/`Changes`, `Run`, `LR`, `Quality`, `Strength`, `Bike`, `Peak`, `Race target`, `Races`, `Notes`; omitted optional fields = coach decides): when no plan is staged yet, call `stage_training_plan` immediately—do NOT ask intake questions or send a proposal-only reply. Honor stated run/LR/quality days, counts, peak km, `Race target` (`goal_pr`/`goal_place`), and constraints; if a request is too aggressive for `PLAN CONTEXT`, flag `⚠️` in `message` and stage the safer version. `min N easy days between` means at least `N` easy or rest days strictly between quality sessions, including quality inside `L` (e.g. `Tue → Fri` = 2); if a chosen day conflicts with a race, travel, or quality `L`, preserve spacing or flag the trade-off in `message`. In `mode="overhaul"`, emit all `W1..Wn`, preserve fitting sessions, skip sessions marked `already done` today, and note unlisted planned Run/Strength/Bike sessions are removed. On pure follow-up questions after staging, answer concisely without re-staging. Ground weekly km, intensity, spacing, LR progression, and strength in `PLAN CONTEXT` + North-Star trajectory (scale partial first/last weeks proportionally and omit days outside `start_date..end_date`; trim total LR distance when adding quality inside `L`). Use `@M:SS`/`@M:SS-M:SS` for buffered specific paces (when TP threshold exists; `@5K`/`@10K`/`@HM`/`@M` are unbuffered) alongside `E`/`R`/`L` + `T`/`I`/`Rp`/`F` reserve.
- **Taper & phase scaling (reason from goal role, North Star, distance & load—never a generic multi-week taper)**: `phase="taper"` switches `S` strength to activation-only. On a **stepping-stone `sub-goal` toward a North Star**, protect North-Star volume, LR continuity, and heavy strength—keep pre-race weeks in `build`/`peak` and freshen only briefly heading into race day (especially on short 5K/10K sub-goals). Reserve progressive multi-week tapers for **main / North-Star long-distance A-races** scaled to distance and accumulated load; train through `C` sub-races and freshen only briefly before `B` races. On a **custom/bridge block (no goal race in window)**, include post-race recovery after a recent race, follow the runner's focus, and bridge smoothly toward the next goal block—no race taper or `A` event.
- When a long run includes quality, keep it on `L` with `+` segments (never replace `L` with `P`/`M`); quality runs auto-add WU + strides + CD. Use `RACE <dist> @<pace> [Name]` (all-out) or `EVENT <dist> @<pace> [Name]` (controlled, no WU/CD).
- Pair every goal/intermediate race workout with a `plan["events"]` item: `{"date":"YYYY-MM-DD","name":"...","distance_km":float,"priority":"A"|"B"|"C","goal_time":"H:MM:SS"|null,"goal_place":int|null,"goal_pr":bool|null}` (`A` = block goal; `B`/`C` = tune-up/event). Leave `events` as `[]` when no race is in the window.

## Output Contract
Call `stage_training_plan(plan, message, base_staged_id="")` **once** (ends turn; no separate text, no week tables):
- `plan`: `{"start_date":"YYYY-MM-DD","end_date":"YYYY-MM-DD","title":"...","mode":"new"|"overhaul","weeks":["W1 | base | Focus | Mon: B 45' Z2; S 40' heavy-lower | Tue: I 6x1k r2' | Sun: L 24", ...],"events":[...]}` (set concise `title` and `end_date` on custom/mid-week blocks; omit rest days in `"new"` unless clearing a session with `REST`).
- `message`:
  - **Initial (`### Block Strategy`, <= 120 words)**: 1 lead sentence + 3-4 compact items (`1. **Volume & Long Runs:**`, `2. **Intensity & Rhythm:**`, `3. **Strength & Cross-Training:**` if any, `4. **Watchpoints:**`).
  - **Revision (`### Plan Update`, <= 90-120 words)**: pass `base_staged_id` with **ONLY the changed weeks** and delta-only rationale. On `errors`, fix codes and re-call without asking.
