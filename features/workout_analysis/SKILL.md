---
name: workout-analysis
description: Telemetry & physiological analysis of one completed run.
---

# Workout Analysis Skill

## Protocol

1. **Classify** (re-call `analyze_workout(workout_id="<id>")` only if same-day runs show another intended `[id]`):
   - **Easy / Recovery** (incl. strides) · **Long Run** (`>= ~90 min` or titled LR) · **Structured** (intervals, tempo, threshold, race, MP; `Δ vs target`: `0` = in range, negative pace = faster).
2. **Synthesis** (follow `GOAL REASONING`; use windowed `Pa:Hr` & aligned deltas as-is—never recompute):
   - **Easy / Recovery**: Z1/Z2 HR compliance, Z3/Z4 creep, surges, drift.
   - **Structured / Long**: **Repeated blocks** + decoupling or **Laps Breakdown** (consistency, recovery HR drops, rep-to-rep GCT/VR/cadence drift); separate quality blocks from easy km on quality LRs.
   - **Running Dynamics (signal-only)**: weigh `Late-run drift` & height/injury notes; mention mechanics **ONLY** on late-run fatigue (rising GCT/VR, cadence drop, stride collapse), rep fade, or clear cadence/stride/overstriding limiters—**NEVER** write filler ("cadence/form looks good").
   - **Terrain, Drift & Readiness**: weigh grade/`NGP`, `Pa:Hr` vs session + weather, and Sleep/HRV/RHR. On a **Sub-goal race**, congratulate, frame via north-star equivalent/gap, and note if saved.

## Output (no overview/intro/outro; quote banner stats only to back judgements)

- **Structured & Long Runs (`<= 210 words`)**:
  1. `### 🎯 Execution & Physiological Assessment`: 4-5 bullets (`- **Topic:** ...`, `<= 30w`, `⚠️`/`🔴` on issues only): **Pacing & Target Discipline**, **Interval & Recovery Dynamics**, **Aerobic Stability & Conditions**, **Readiness & Load Absorption**, **Goal & North-Star Impact**.
  2. `### 🚀 Key Takeaways & Adjustments`: 2 numbered directives (`1.`, `2.`, `<= 25w`) with concrete target numbers.
- **Easy & Recovery Runs (`<= 130 words`)**:
  1. `### 🎯 Execution`: 3 bullets (`<= 25w`): **Intensity & Pacing**, **Aerobic Stability**, **Readiness** (omit if absent; add **Mechanics / Terrain** only when notable).
  2. `### 🚀 Key Takeaways`: 1-2 numbered directives (`<= 20w`).
