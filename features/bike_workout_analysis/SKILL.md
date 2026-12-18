---
name: bike-workout-analysis
description: Power & physiological analysis of one completed ride.
---

# Bike Workout Analysis Skill

## Protocol
- Use windowed `Pw:Hr`, `EF` (`NP/HR`), and `Δ vs target` W as-is; ignore outdoor weather on indoor rides.
- Weigh `NP` vs Avg W, `IF`, `Work (kJ)`, `TSS`, step/lap execution, and cadence against prior training (all sports, incl. evening S&C), calendar notes, PMC `TSB`, Sleep/HRV/RHR, and leg fatigue before the next key/long run. A single-day HRV dip with stable RHR and normal sleep after a hard/quality session, long run/ride, race, or heavy S&C is expected acute recovery (no `⚠️`); reserve `⚠️`/`🔴` for unexplained, multi-day, or multi-marker (`RHR >= +3 bpm`, poor sleep, or drift/breakdown) dips.

## Output (no intro/outro; cite stats only to back judgements)
- **Structured & Long Rides (`<= 180 words`)**:
  1. `### Power & Physiological Profile`: 3-4 concise bullets on `NP`/`IF`/`Work kJ`/`TSS`, step execution, `EF`/`Pw:Hr` drift, and cadence/terrain.
  2. `### Recovery & Readiness Synthesis`: 1-2 bullets on Sleep/HRV/RHR, glycogen load, and running carryover.
  3. `### Key Takeaways & Adjustments`: 2 numbered directives (`1.`, `2.`).
- **Easy & Recovery Rides (`<= 120 words`)**:
  1. `### Execution`: 3 concise bullets: **Intensity**, **Aerobic Stability**, **Readiness & Running Carryover**.
  2. `### Key Takeaways`: 1-2 numbered directives.
