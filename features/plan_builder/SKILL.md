---
name: plan-builder
description: New training block or full-block overhaul via weekly codes.
---

# Plan Builder Skill

Builds a **new training block** or **full-block overhaul** from `PLAN CONTEXT` (`stage_workout_changes` handles edits to existing plans).

## Rules
- Target **NEXT UNPLANNED GOAL** after intake agreement (`mode="overhaul"` needs no intake). Ground weekly km, intensity, spacing, LR progression, and strength in `PLAN CONTEXT` + North-Star trajectory (scale partial `W1` proportionally; step LR distance down in Peak when embedding heavy `@HM`/`@10K` segments). Use `@M:SS`/`@M:SS-M:SS` for buffered specific paces (when TP threshold exists; `@5K`/`@10K`/`@HM`/`@M` are unbuffered) alongside `E`/`R`/`L` + `T`/`I`/`Rp` reserve.
- **Taper & phase scaling (reason from goal role, North Star, distance & load—never a generic multi-week taper)**: `phase="taper"` switches `S` strength to activation-only. On a **stepping-stone `sub-goal` toward a North Star**, protect North-Star volume, LR continuity, and heavy strength—keep pre-race weeks in `build`/`peak` and freshen only briefly heading into race day (especially on short 5K/10K sub-goals). Reserve progressive multi-week tapers for **main / North-Star long-distance A-races** scaled to distance and accumulated load; train through `C` sub-races and freshen only briefly before `B` races.
- Embed LR quality (`+6@M`, `+4x4k@HM r1k`) inside `L`. Use `RACE <dist> @<pace> [Name]` (all-out) or `EVENT <dist> @<pace> [Name]` (controlled, no WU/CD).
- Pair every goal/intermediate race workout with a `plan["events"]` item: `{"date":"YYYY-MM-DD","name":"...","distance_km":float,"priority":"A"|"B"|"C","goal_time":"H:MM:SS"|null,"goal_place":int|null,"goal_pr":bool|null}` (`A` = block goal; `B`/`C` = tune-up/event).

## Output Contract
Call `stage_training_plan(plan, message, base_staged_id="")` **once** (ends turn; no separate text, no week tables):
- `plan`: `{"start_date":"YYYY-MM-DD","mode":"new"|"overhaul","weeks":["W1 | base | Focus | Mon: B 45' Z2; S 40' heavy-lower | Tue: I 6x1k r2' | Sun: L 24", ...],"events":[...]}` (omit rest days in `"new"` unless clearing a session with `REST`).
- `message`:
  - **Initial (`### Block Strategy`, <= 120 words)**: 1 lead sentence + 3-4 compact items (`1. **Volume & Long Runs:**`, `2. **Intensity & Rhythm:**`, `3. **Strength & Cross-Training:**` if any, `4. **Watchpoints:**` with `⚠️`).
  - **Revision (`### Plan Update`, <= 90-120 words)**: pass `base_staged_id` with **ONLY the changed weeks** and delta-only rationale. On `errors`, fix codes and re-call without asking.

## Session Codes (`@M:SS` or `@M:SS-M:SS` overrides `@zone` when TP threshold exists)
- `E 10` / `E 50'` (`+strides`) · `R 6` · `L 28` / `L 28 +8@M` / `L 36 +4x7k@M r1k +2@E`
- `T 2x15' r2'` / `T 20'` (`@HM`) · `I 6x1k r2'` · `Rp 10x200 r200` · `M 3x5k r1k` · `P 4x2k@HM r2'` (`@5K`/`@10K`/`@HM`/`@M`) · `H 8x60" r90"` (`T`/`I`/`Rp`/`M`/`P` auto-add WU + strides + CD)
- `RACE` / `RACE 16k @HM [Name]` · `EVENT 16k @M [Name]` · `B 60' Z2` / `B 4x8' @SS r4'` (`@SS`/`@T`/`@VO2`) · `S 45' heavy-lower` (`full`/`core-hips`/`plyo`/`mobility`) · `X 40' swim` (`walk`/`crosstrain`) · `REST` · slots `am`/`mid`/`pm`
