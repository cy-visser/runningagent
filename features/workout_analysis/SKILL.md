---
name: workout-analysis
description: Telemetry & physiological analysis of one completed run.
---

# Workout Analysis Skill

## Protocol
- Use windowed `Pa:Hr` and aligned step deltas (`Δ vs target`: `0` = in range) as-is—never recompute. Re-call `analyze_workout(workout_id="<id>")` only if same-day sessions show another intended run.
- Weigh Z1/Z2 HR compliance vs surges on easy runs; rep consistency, recovery HR drops, and decoupling on structured/long runs; grade/`NGP`, weather, prior training, and PMC load.
- **Readiness in context**: always interpret Sleep/HRV/RHR and effort against prior training (all sports, incl. evening S&C), calendar notes, and `TSB`. A single-day HRV dip with stable RHR and normal sleep after a hard/quality session, long run, race, or heavy S&C is expected acute recovery—note it plainly without `⚠️`. Reserve `⚠️`/`🔴` for unexplained dips (after rest/easy days), multi-day suppression, or concurrent elevated RHR (`>= +3 bpm`), poor sleep, or clear performance/drift breakdown.
- **Running Dynamics (signal-only)**: mention GCT/VR/cadence/stride **only** on meaningful late-run fade or clear mechanical limiters—never write filler ("form looks good"). On a **Sub-goal race**, congratulate and frame via north-star equivalent/gap.

## Output (no intro/outro; cite stats only to back judgements)
- **Structured & Long Runs (`<= 190 words`)**:
  1. `### Execution & Physiological Assessment`: 4-5 concise bullets: **Pacing & Target Discipline**, **Interval & Recovery Dynamics**, **Aerobic Stability & Conditions**, **Readiness & Load Absorption**, **Goal & North-Star Impact**.
  2. `### Key Takeaways & Adjustments`: 2 numbered directives (`1.`, `2.`) with concrete targets.
- **Easy & Recovery Runs (`<= 120 words`)**:
  1. `### Execution`: 3 concise bullets: **Intensity & Pacing**, **Aerobic Stability**, **Readiness** (add **Mechanics / Terrain** only if notable).
  2. `### Key Takeaways`: 1-2 numbered directives.
