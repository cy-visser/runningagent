---
name: plan-builder
description: New training block or full-block overhaul via weekly codes.
---

# Plan Builder Skill

Builds a **new training block** or **full-block overhaul** (`stage_workout_changes` handles targeted calendar edits). `fetch_plan_context(start_date, end_date, mode)` loads `PLAN CONTEXT`; code compiles session codes into exact builders, strides, and calendar diffs.

## Protocol

1. **Scope & Physiology**:
   - Target **NEXT UNPLANNED GOAL** after intake agreement (never re-plan a `planned` goal unless asked; `mode="overhaul"` needs no intake).
   - Ground periodization, weekly km, intensity, spacing, LR progression, and strength in `PLAN CONTEXT`, North-Star trajectory, and runner baselines (for future blocks after intervening blocks, anchor `W1` to expected entry fitness, not today).
   - High volume / Marathon North Star during 5K–HM blocks: distribute km across frequency, mid-week medium-long run, and easy runs rather than mechanical `L %`—check single-run time-on-feet at `ZONES` `L` pace, and step total `L` distance down in Peak phase when embedding heavy `@HM`/`@10K` segments.
   - `W1` marked `partial` (mid-week start): schedule only active days and scale `W1` volume proportionally (never cram a full week onto 1–2 days).
2. **Workout & Event Mechanics**:
   - Embed LR quality (`+6@M`, `+4x4k@HM r1k`, optional `+2@E` CD) directly inside `L` rather than splitting onto another day's `P` session.
   - Tune-up races/events: `RACE <dist> @<pace> [Name]` (all-out) or `EVENT <dist> @<pace> [Name]` (controlled `@M`/`@E`; never wrap inside `L` or code as `P`/`M`/`T`, which add WU/strides/CD).
   - **Calendar Events (`plan["events"]`)**: Every block goal race AND intermediate `RACE`/`EVENT` needs BOTH its workout code AND an entry in `plan["events"]`: `{"date":"YYYY-MM-DD","name":"...","event_type":"RunningRoad"|"RunningTrail"|"RunningTrack"|"RunningCrossCountry"|"RunningOther","distance_km":float,"race_type_duration":"RunUnderOneHour"|"RunOnetoTwoHours"|"RunOverTwoHours","priority":"A"|"B"|"C","goal_time":"H:MM:SS"|"MM:SS"|null,"goal_place":int|null,"goal_pr":bool|null}` (`A` = block target race; `B` = tune-up race, `C` = controlled event—never `A`; `goal_place`/`goal_pr` strictly from chat or `null`).
   - Follow **Training times** in `PLAN CONTEXT` (omit `am`/`mid`/`pm` unless reordering). Bike (`B`) adds low-impact TSS, not running km.

## Output Contract

Keep reasoning brief—never draft week tables or sum km in thoughts. Call `stage_training_plan` **once** with `plan` and `message` (ends turn; no separate text):
- `message`: Telegraphic Markdown (agenda card already shows every week/session—never restate them; NO tables):
  - **Initial / overhaul (`### Block Strategy`, <= 120 words)**: 1 lead sentence (<=20w) + 3–4 single-sentence items (`<=22w`; omit #3 if no strength/bike): `1. **Volume & Long Runs:**` start->peak km, cutbacks, peak LR, taper; `2. **Intensity & Rhythm:**` quality anchors & spacing; `3. **Strength & Cross-Training:**` pairing & peak/taper step-down; `4. **Watchpoints:**` 1–2 `- ⚠️ ` sub-bullets (`<=18w`).
  - **Revisions (`### Plan Update`, delta-only, <= 90 words; <= 120 words on pushback)**: never repeat unchanged pillars/weeks. 1 lead sentence + 1–3 items (`<=25w`; `⚠️`/`🔴` on risks) on ONLY what changed, numeric pushback (+ 1-clause override), ripple shifts, and guardrails (1–2 sentences total on minor tweaks).
- `plan`: `{"start_date":"YYYY-MM-DD","mode":"new"|"overhaul","weeks":["W1 | base | Aerobic base; 2x strength | Mon: B 45' Z2; S 40' heavy-lower | Tue: I 6x1k r2' | Sun: L 24", ...]}` (`;` joins same-day sessions; `focus` <=6w). Omit rest days in `"new"` mode unless clearing an existing planned session (`REST` deletes planned Run/Strength/Bike).
- On `errors`: fix flagged codes and re-call without asking. **Revisions**: pass `base_staged_id=<staged_id>` with **ONLY** the changed weeks (never re-call `fetch_plan_context` for the same window). On chat approval, tell the runner to press **Apply to TrainingPeaks**.

## Session Codes

Lengths: km (`10`, `1.5k`), `10mi`, metres (`400m` or `>=50` like `200`), time (`50'`, `90"`, `2'30"`, `1h30`). Reps `6x1k`, rec `r2'`/`r90"`/`r200`/`r1k` (defaults: `2'`, `Rp` `200m`, `H` `90"`), slot `am`/`mid`/`pm`. Never write paces yourself.

| Code | Session |
|---|---|
| `E 10` / `E 50'` (`+strides`) · `R 6` | Easy (`+strides` adds 4x20") · Recovery |
| `L 28` / `L 28 +8@M` / `L 36 +4x7k@M r1k +2@E` | Long run (total km/time; `+` segments append in order) |
| `T 2x15' r2'` / `T 20'` (`@HM`) · `I 6x1k r2'` · `Rp 10x200 r200` | Threshold/tempo · VO2max · Speed reps |
| `M 3x5k r1k` · `P 4x2k@HM r2'` (`@5K`/`@10K`/`@HM`/`@M`) · `H 8x60" r90"` | Marathon-pace · Race-pace · Hills |
| `RACE` / `RACE 16k @HM [Name]` · `EVENT 16k @M [Name]` | Goal/tune-up race · Controlled event (no auto WU/CD) |
| `B 60' Z2` (`Z1`–`Z3`) / `B 4x8' @SS r4'` (`@SS`/`@T`/`@VO2`) | Steady / interval ride |
| `S 45' heavy-lower` (`full`/`core-hips`/`plyo`/`mobility`) · `X 40' swim` (`walk`/`crosstrain`) · `REST` | Strength · Cross-train · Clear day |

`T`, `I`, `Rp`, `M`, `P` auto-add 15' WU + strides + 10' CD (`RACE`/`EVENT` do not).
