---
name: bike-workout-analysis
description: Power & physiological analysis of one completed ride.
---

# Bike Workout Analysis Skill

## Protocol

1. **Classify** (re-call `analyze_workout(workout_id="<id>")` only if same-day rides show another intended `[id]`):
   - **Easy / Recovery** (`< ~90 min` Z1/Z2) · **Long Ride** (`>= ~90 min`) · **Structured** (SS, tempo, FTP, VO2max, race; `Δ vs target` W is target truth; ignore outdoor weather indoors).
2. **Synthesis** (follow `GOAL REASONING`; use windowed `Pw:Hr` & `EF` as-is):
   - **Power, Drift & Terrain**: weigh `NP` vs Avg W, `IF`, `Work (kJ)`, `TSS`, `Pw:Hr` & `EF` (`NP/HR`) against `%FTP` + blocks/laps and cadence/grade.
   - **Readiness & Running Carryover**: weigh RPE/`Work kJ` + Sleep/HRV/RHR against aerobic benefit vs leg fatigue before the next key/long run.

## Output (no overview/intro/outro; quote banner stats only to back judgements)

- **Structured & Long Rides (`<= 200 words`)**:
  1. `### ⚡ Power & Physiological Profile`: 3-4 bullets (`- **Topic:** ...`, `<= 30w`, `⚠️`/`🔴` on issues only) on `NP`/`IF`/`Work kJ`/`TSS`, step/lap execution (`Δ vs target` W & recovery HR), `EF`/`Pw:Hr` drift, and cadence/terrain.
  2. `### 🧠 Recovery & Readiness Synthesis`: 1-2 bullets (`<= 28w`) on Sleep/HRV/RHR, glycogen load, and running carryover.
  3. `### 🚀 Key Takeaways & Adjustments`: 2 numbered directives (`1.`, `2.`, `<= 25w`).
- **Easy & Recovery Rides (`<= 130 words`)**:
  1. `### 🎯 Execution`: 3 bullets (`<= 25w`): **Intensity**, **Aerobic Stability**, **Readiness & Running Carryover** (add **Cadence / Terrain** only when notable).
  2. `### 🚀 Key Takeaways`: 1-2 numbered directives (`<= 20w`).
