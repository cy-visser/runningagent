import { formatShortDate } from "../../shared/format";
import type {
  GoalTargetDefault,
  PlanBuilderDefaultsResponse,
  PlannedGoalSummary,
  QualitySpacing,
  QuickAction,
  Weekday,
} from "../../shared/types";

/** Maximum ISO-week span accepted by `PlanIntakeAction`, `PlanDeleteAction`, and `plan_expand.MAX_WEEKS`. */
export const MAX_PLAN_WEEKS = 52;
export const MIN_PEAK_KM = 10;
export const MAX_PEAK_KM = 250;
export const MAX_RACE_KM = 500;
export const MAX_NOTES_CHARS = 1000;
export const CUSTOM_RANGE_KEY = "__custom__";

/** Default Build Plan action (next unplanned goal): stages directly from the Step 2 brief. */
export const BUILD_PLAN_ACTION: QuickAction = { skill: "plan-builder:intake" };

export const WEEKDAYS: readonly Weekday[] = [
  "Mon",
  "Tue",
  "Wed",
  "Thu",
  "Fri",
  "Sat",
  "Sun",
];

export const WEEKDAY_FULL: Record<Weekday, string> = {
  Mon: "Monday",
  Tue: "Tuesday",
  Wed: "Wednesday",
  Thu: "Thursday",
  Fri: "Friday",
  Sat: "Saturday",
  Sun: "Sunday",
};

export type PlanChoice = "next" | "custom" | "update" | "delete";
export type PrTargetChoice = "yes" | "no" | "unsure";
export type TuneUpPriority = "C" | "B";

export interface TuneUpRaceDraft {
  id: string;
  name: string;
  date: string;
  distanceKm: string;
  targetTime: string;
  priority: TuneUpPriority;
}

export interface PlanPreferences {
  runDays: Weekday[];
  longRunDay: Weekday | null;
  peakKm: string;
  qualityDays: Weekday[];
  qualitySpacing: QualitySpacing;
  strength: number;
  bike: number;
  prTarget: PrTargetChoice;
  targetPlace: string;
  tuneUpRaces: TuneUpRaceDraft[];
  notes: string;
}

export type PrefillField =
  | "runDays"
  | "longRunDay"
  | "qualityDays"
  | "qualitySpacing"
  | "strength"
  | "bike"
  | "prTarget";

export type PrefillFlags = Record<PrefillField, boolean>;

export function emptyPrefillFlags(): PrefillFlags {
  return {
    runDays: false,
    longRunDay: false,
    qualityDays: false,
    qualitySpacing: false,
    strength: false,
    bike: false,
    prTarget: false,
  };
}

export function emptyPreferences(): PlanPreferences {
  return {
    runDays: [],
    longRunDay: null,
    peakKm: "",
    qualityDays: [],
    qualitySpacing: null,
    strength: 0,
    bike: 0,
    prTarget: "unsure",
    targetPlace: "",
    tuneUpRaces: [],
    notes: "",
  };
}

const DAY_MS = 86_400_000;
const RACE_TIME_RE = /^(?:(\d{1,2}):)?(\d{1,3}):(\d{2})$/;

/** Local-date YYYY-MM-DD (not UTC, so late-evening users don't get tomorrow). */
export function localTodayIso(now: Date = new Date()): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${p(now.getMonth() + 1)}-${p(now.getDate())}`;
}

export function parseUtcIso(iso: string): Date | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso.trim());
  if (!m) return null;
  const y = Number(m[1]);
  const mo = Number(m[2]);
  const d = Number(m[3]);
  const dt = new Date(Date.UTC(y, mo - 1, d));
  if (
    dt.getUTCFullYear() !== y ||
    dt.getUTCMonth() !== mo - 1 ||
    dt.getUTCDate() !== d
  ) {
    return null;
  }
  return dt;
}

export function toUtcIso(dt: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${dt.getUTCFullYear()}-${p(dt.getUTCMonth() + 1)}-${p(dt.getUTCDate())}`;
}

/** 0 = Monday … 6 = Sunday (matches Python `date.weekday()`). */
export function isoWeekday(dt: Date): number {
  return (dt.getUTCDay() + 6) % 7;
}

export function mondayOfUtc(dt: Date): Date {
  return new Date(dt.getTime() - isoWeekday(dt) * DAY_MS);
}

/** Mirrors `shared/goal_plan.py:snap_new_block_start`. */
export function snapNewBlockStart(start: Date, end: Date): Date {
  const wd = isoWeekday(start);
  if (wd < 5) return start;
  const nextMon = new Date(start.getTime() + (7 - wd) * DAY_MS);
  return nextMon.getTime() <= end.getTime() ? nextMon : start;
}

export function isoWeekSpan(start: Date, end: Date): number {
  const diffDays = Math.round(
    (mondayOfUtc(end).getTime() - mondayOfUtc(start).getTime()) / DAY_MS,
  );
  return Math.floor(diffDays / 7) + 1;
}

export function fmtMonthDay(dt: Date): string {
  return dt.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
}

export function fmtWeekdayDate(dt: Date, includeYear: boolean): string {
  return dt.toLocaleDateString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    ...(includeYear ? { year: "numeric" } : {}),
    timeZone: "UTC",
  });
}

export function fmtCompactRange(startIso: string, endIso: string): string {
  const s = parseUtcIso(startIso);
  const e = parseUtcIso(endIso);
  if (!s || !e) return `${startIso} – ${endIso}`;
  const sameYear = s.getUTCFullYear() === e.getUTCFullYear();
  return `${sameYear ? fmtMonthDay(s) : formatShortDate(startIso)} – ${formatShortDate(endIso)}`;
}

export function goalKindLabel(kind: string | null | undefined): string {
  if (kind === "sub_goal") return "Sub-goal";
  if (kind === "north_star") return "North Star";
  return "Goal race";
}

export function plannedGoalKey(goal: PlannedGoalSummary, index: number): string {
  return `${index}:${goal.window_end}:${goal.goal ?? ""}`;
}

export function plannedGoalLabel(goal: PlannedGoalSummary): string {
  return (goal.goal || goal.race_name || "Planned block").trim();
}

export function plannedGoalOptionLabel(goal: PlannedGoalSummary): string {
  const s = parseUtcIso(goal.window_start);
  const e = parseUtcIso(goal.window_end);
  const weeks = s && e && e.getTime() >= s.getTime() ? isoWeekSpan(s, e) : null;
  const title = goal.race_name && goal.goal ? `${goal.goal} · ${goal.race_name}` : plannedGoalLabel(goal);
  const status = goal.is_active ? " · Active" : "";
  const range =
    s && e
      ? `${s.getUTCFullYear() === e.getUTCFullYear() ? fmtMonthDay(s) : formatShortDate(goal.window_start)} → ${formatShortDate(goal.window_end)}`
      : `${goal.window_start} → ${goal.window_end}`;
  const wk = weeks !== null ? ` · ${weeks}w${goal.is_active ? " left" : ""}` : "";
  return `${title}${status} (${range}${wk})`;
}

export interface ResolvedWindow {
  rawStart: Date;
  effectiveStart: Date;
  effectiveStartIso: string;
  end: Date;
  endIso: string;
  days: number;
  weeks: number;
  snapped: boolean;
  clampedToToday: boolean;
  rangeLabel: string;
  partialNote: string | null;
  snapNote: { from: string; to: string } | null;
}

export function evaluateDateWindow(
  startIso: string,
  endIso: string,
  options: { snapWeekend?: boolean; minEndIso?: string; label?: string } = {},
): { window: ResolvedWindow | null; error: string | null } {
  if (!startIso || !endIso) return { window: null, error: null };
  const rawStart = parseUtcIso(startIso);
  const end = parseUtcIso(endIso);
  if (!rawStart || !end) {
    return { window: null, error: "Enter valid start and end dates." };
  }
  if (end.getTime() < rawStart.getTime()) {
    return {
      window: null,
      error: "End date must be on or after the start date.",
    };
  }
  const minEnd = options.minEndIso ? parseUtcIso(options.minEndIso) : null;
  if (minEnd && end.getTime() < minEnd.getTime()) {
    return {
      window: null,
      error: "End date must be today or later (past workouts are never changed).",
    };
  }
  const clampedToToday = Boolean(minEnd && rawStart.getTime() < minEnd.getTime());
  const baseStart = clampedToToday && minEnd ? minEnd : rawStart;
  const effectiveStart = options.snapWeekend ? snapNewBlockStart(baseStart, end) : baseStart;
  const weeks = isoWeekSpan(effectiveStart, end);
  const label = options.label ?? "Custom blocks";
  if (weeks > MAX_PLAN_WEEKS) {
    return {
      window: null,
      error: `${label} can span at most ${MAX_PLAN_WEEKS} weeks (selected: ${weeks} weeks).`,
    };
  }
  const days = Math.round((end.getTime() - effectiveStart.getTime()) / DAY_MS) + 1;
  const snapped = effectiveStart.getTime() !== baseStart.getTime();
  const sameYear = effectiveStart.getUTCFullYear() === end.getUTCFullYear();
  const rangeLabel = `${fmtWeekdayDate(effectiveStart, !sameYear)} → ${fmtWeekdayDate(end, true)}`;

  const startWd = isoWeekday(effectiveStart);
  const endWd = isoWeekday(end);
  const partialFirst = startWd > 0;
  const partialLast = endWd < 6;
  let partialNote: string | null = null;
  if (weeks === 1 && (partialFirst || partialLast)) {
    partialNote =
      startWd === endWd
        ? `W1 is partial (${WEEKDAYS[startWd]} only)`
        : `W1 is partial (${WEEKDAYS[startWd]}–${WEEKDAYS[endWd]})`;
  } else {
    const parts: string[] = [];
    if (partialFirst) parts.push(`W1 is partial (${WEEKDAYS[startWd]}–Sun)`);
    if (partialLast) parts.push(`W${weeks} is partial (Mon–${WEEKDAYS[endWd]})`);
    if (parts.length > 0) partialNote = parts.join(" · ");
  }

  return {
    window: {
      rawStart,
      effectiveStart,
      effectiveStartIso: toUtcIso(effectiveStart),
      end,
      endIso: toUtcIso(end),
      days,
      weeks,
      snapped,
      clampedToToday,
      rangeLabel,
      partialNote,
      snapNote: snapped
        ? {
            from: fmtWeekdayDate(baseStart, false),
            to: fmtWeekdayDate(effectiveStart, false),
          }
        : null,
    },
    error: null,
  };
}

export function sortWeekdays(days: Iterable<Weekday>): Weekday[] {
  const set = new Set(days);
  return WEEKDAYS.filter((d) => set.has(d));
}

/** Days strictly between two weekdays around a 7-day week (`Tue` & `Fri` -> 2). */
export function circularWeekdayGap(a: Weekday, b: Weekday): number {
  const diff = Math.abs(WEEKDAYS.indexOf(a) - WEEKDAYS.indexOf(b)) % 7;
  return Math.min(diff, 7 - diff) - 1;
}

/** Non-blocking warning when two chosen quality days sit closer than the chosen spacing. */
export function qualitySpacingWarning(
  qualityDays: Weekday[],
  spacing: QualitySpacing,
): string | null {
  if (spacing === null || qualityDays.length < 2) return null;
  const sorted = sortWeekdays(qualityDays);
  let tightest: { a: Weekday; b: Weekday; gap: number } | null = null;
  for (let i = 0; i < sorted.length; i += 1) {
    for (let j = i + 1; j < sorted.length; j += 1) {
      const gap = circularWeekdayGap(sorted[i], sorted[j]);
      if (!tightest || gap < tightest.gap) {
        tightest = { a: sorted[i], b: sorted[j], gap };
      }
    }
  }
  if (!tightest || tightest.gap >= spacing) return null;
  const unit = tightest.gap === 1 ? "day" : "days";
  return `${tightest.a} & ${tightest.b} have ${tightest.gap} ${unit} between them (below your ${spacing}d spacing) — your coach will note the trade-off.`;
}

function pickFallbackLongRunDay(runDays: Weekday[]): Weekday | null {
  if (runDays.length === 0) return null;
  if (runDays.includes("Sun")) return "Sun";
  if (runDays.includes("Sat")) return "Sat";
  return runDays[runDays.length - 1];
}

export function toggleRunDay(
  prefs: PlanPreferences,
  day: Weekday,
): { prefs: PlanPreferences; longRunChanged: boolean; qualityChanged: boolean } {
  const nextSet = new Set(prefs.runDays);
  if (nextSet.has(day)) nextSet.delete(day);
  else nextSet.add(day);
  const runDays = sortWeekdays(nextSet);
  const longRunDay =
    prefs.longRunDay && nextSet.has(prefs.longRunDay)
      ? prefs.longRunDay
      : pickFallbackLongRunDay(runDays);
  const qualityDays = prefs.qualityDays.filter((d) => nextSet.has(d) && d !== longRunDay);
  return {
    prefs: { ...prefs, runDays, longRunDay, qualityDays },
    longRunChanged: longRunDay !== prefs.longRunDay,
    qualityChanged: qualityDays.length !== prefs.qualityDays.length,
  };
}

export function changeLongRunDay(
  prefs: PlanPreferences,
  day: Weekday,
): { prefs: PlanPreferences; qualityChanged: boolean } {
  const qualityDays = prefs.qualityDays.filter((d) => d !== day);
  return {
    prefs: { ...prefs, longRunDay: day, qualityDays },
    qualityChanged: qualityDays.length !== prefs.qualityDays.length,
  };
}

export function prChoiceFromBool(value: boolean | null | undefined): PrTargetChoice {
  if (value === true) return "yes";
  if (value === false) return "no";
  return "unsure";
}

/** Matches `plan_expand.block_goal_for_plan`: latest upcoming goal race inside `[start, end]`. */
export function matchGoalTarget(
  targets: GoalTargetDefault[] | null | undefined,
  windowStart: string | null,
  windowEnd: string | null,
  preferredRaceDate?: string | null,
): GoalTargetDefault | null {
  if (!targets || targets.length === 0) return null;
  if (preferredRaceDate) {
    const exact = targets.find((t) => t.race_date === preferredRaceDate);
    if (exact) return exact;
  }
  if (!windowStart || !windowEnd) return null;
  const inWindow = targets
    .filter((t) => t.race_date >= windowStart && t.race_date <= windowEnd)
    .sort((a, b) => a.race_date.localeCompare(b.race_date));
  return inWindow.length > 0 ? inWindow[inWindow.length - 1] : null;
}

/** Applies fetched defaults only to fields the runner has not edited yet. */
export function applyDefaultsToPreferences(
  current: PlanPreferences,
  touched: PrefillFlags,
  prefilled: PrefillFlags,
  defaults: PlanBuilderDefaultsResponse,
  goalTarget: GoalTargetDefault | null,
): { prefs: PlanPreferences; prefilled: PrefillFlags } {
  const h = defaults.history;
  const next: PlanPreferences = { ...current };
  const nextPre: PrefillFlags = { ...prefilled };

  if (h.source === "training_log") {
    if (!touched.runDays && h.run_days.length > 0) {
      next.runDays = sortWeekdays(h.run_days);
      nextPre.runDays = true;
    }
    if (!touched.longRunDay && h.long_run_day && next.runDays.includes(h.long_run_day)) {
      next.longRunDay = h.long_run_day;
      nextPre.longRunDay = true;
    } else if (!next.longRunDay || !next.runDays.includes(next.longRunDay)) {
      next.longRunDay = pickFallbackLongRunDay(next.runDays);
    }
    if (!touched.qualityDays && h.quality_days.length > 0) {
      const allowed = sortWeekdays(
        h.quality_days.filter((d) => next.runDays.includes(d) && d !== next.longRunDay),
      );
      if (allowed.length > 0) {
        next.qualityDays = allowed;
        nextPre.qualityDays = true;
      }
    } else {
      next.qualityDays = next.qualityDays.filter(
        (d) => next.runDays.includes(d) && d !== next.longRunDay,
      );
    }
    if (!touched.qualitySpacing && h.quality_spacing_days !== null) {
      next.qualitySpacing = h.quality_spacing_days;
      nextPre.qualitySpacing = true;
    }
  }

  if (h.source !== "none") {
    if (!touched.strength) {
      next.strength = Math.max(0, Math.min(4, Math.round(h.strength_per_week)));
      nextPre.strength = true;
    }
    if (!touched.bike) {
      next.bike = Math.max(0, Math.min(4, Math.round(h.bike_per_week)));
      nextPre.bike = true;
    }
  }

  if (!touched.prTarget && goalTarget && goalTarget.suggested_pr !== null) {
    next.prTarget = prChoiceFromBool(goalTarget.suggested_pr);
    nextPre.prTarget = true;
  }

  return { prefs: next, prefilled: nextPre };
}

export function isValidRaceTime(raw: string): boolean {
  const m = RACE_TIME_RE.exec(raw.trim());
  if (!m) return false;
  const hours = m[1] ? Number(m[1]) : 0;
  const minutes = Number(m[2]);
  const seconds = Number(m[3]);
  if (seconds >= 60 || (m[1] !== undefined && minutes >= 60)) return false;
  return hours * 3600 + minutes * 60 + seconds > 0;
}

export function validatePreferences(
  prefs: PlanPreferences,
  windowStart: string | null,
  windowEnd: string | null,
  showGoalEvent: boolean,
): string | null {
  if (prefs.runDays.length === 0) {
    return "Select at least one available run day.";
  }
  if (!prefs.longRunDay || !prefs.runDays.includes(prefs.longRunDay)) {
    return "Choose a long run day from your selected run days.";
  }
  const peakRaw = prefs.peakKm.trim();
  if (peakRaw) {
    const peak = Number(peakRaw);
    if (!Number.isFinite(peak) || peak < MIN_PEAK_KM || peak > MAX_PEAK_KM) {
      return `Target peak volume must be between ${MIN_PEAK_KM} and ${MAX_PEAK_KM} km/wk.`;
    }
  }
  if (showGoalEvent && prefs.targetPlace.trim()) {
    const place = Number(prefs.targetPlace.trim());
    if (!Number.isInteger(place) || place < 1) {
      return "Target place must be a whole number of 1 or higher.";
    }
  }
  for (let i = 0; i < prefs.tuneUpRaces.length; i += 1) {
    const r = prefs.tuneUpRaces[i];
    const tag = `Tune-up race #${i + 1}`;
    if (!r.name.trim()) return `${tag}: enter a race name.`;
    if (!parseUtcIso(r.date)) return `${tag}: choose a valid date.`;
    if (windowStart && windowEnd && (r.date < windowStart || r.date > windowEnd)) {
      return `${tag}: date must fall within ${windowStart} to ${windowEnd}.`;
    }
    const km = Number(r.distanceKm.trim());
    if (!r.distanceKm.trim() || !Number.isFinite(km) || km <= 0 || km > MAX_RACE_KM) {
      return `${tag}: enter a distance in km greater than 0.`;
    }
    if (r.targetTime.trim() && !isValidRaceTime(r.targetTime)) {
      return `${tag}: target time must be MM:SS or H:MM:SS.`;
    }
  }
  if (prefs.notes.length > MAX_NOTES_CHARS) {
    return `Notes cannot exceed ${MAX_NOTES_CHARS} characters.`;
  }
  return null;
}

export interface PlanBriefInput {
  mode: "next" | "custom" | "update";
  title?: string | null;
  raceName?: string | null;
  startDate?: string | null;
  endDate?: string | null;
  focusOrChanges?: string;
  showGoalEvent: boolean;
  prefs: PlanPreferences;
}

function fmtNum(value: number): string {
  return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(1)));
}

/**
 * Formats the lean, single-source structured brief sent as `ChatRequest.message`.
 * Boilerplate deliberately avoids the words "goal" and "profile" so `App.tsx` does not
 * trigger an unnecessary `/api/me` refresh after staging.
 */
export function buildPlanBrief(input: PlanBriefInput): string {
  const { mode, prefs, showGoalEvent } = input;
  const lines: string[] = [];
  const title = (input.title ?? "").trim();
  const raceName = (input.raceName ?? "").trim();
  const label = title && raceName && raceName !== title ? `${title} (${raceName})` : title || raceName;

  if (mode === "next") {
    lines.push(label ? `Build plan · ${label}` : "Build plan");
  } else if (mode === "custom") {
    lines.push(`Build custom block · ${input.startDate} to ${input.endDate}`);
    const focus = (input.focusOrChanges ?? "").trim().replace(/\s*\n+\s*/g, "; ");
    if (focus) lines.push(`Focus: ${focus}`);
  } else {
    const head = label ? `${label} · ` : "";
    lines.push(`Update plan (overhaul) · ${head}${input.startDate} to ${input.endDate}`);
    const changes = (input.focusOrChanges ?? "").trim().replace(/\s*\n+\s*/g, "; ");
    if (changes) lines.push(`Changes: ${changes}`);
  }

  const runDays = sortWeekdays(prefs.runDays);
  const lr = prefs.longRunDay ?? runDays[runDays.length - 1];
  lines.push(`Run: ${runDays.length}/wk (${runDays.join(", ")}) · LR: ${lr}`);

  const qParts: string[] = [];
  const qDays = sortWeekdays(prefs.qualityDays);
  if (qDays.length > 0) qParts.push(qDays.join(", "));
  if (prefs.qualitySpacing !== null) {
    const unit = prefs.qualitySpacing === 1 ? "day" : "days";
    qParts.push(`min ${prefs.qualitySpacing} easy ${unit} between`);
  }
  if (qParts.length > 0) lines.push(`Quality: ${qParts.join(" · ")}`);

  const crossParts = [`Strength: ${prefs.strength}/wk`, `Bike: ${prefs.bike}/wk`];
  const peakRaw = prefs.peakKm.trim();
  if (peakRaw) {
    crossParts.push(`Peak: ${fmtNum(Number(peakRaw))} km/wk`);
  }
  lines.push(crossParts.join(" · "));

  if (showGoalEvent) {
    const rtParts: string[] = [];
    if (prefs.prTarget === "yes") rtParts.push("PR (yes)");
    else if (prefs.prTarget === "no") rtParts.push("PR (no)");
    const place = prefs.targetPlace.trim();
    if (place) rtParts.push(`place #${Number(place)}`);
    if (rtParts.length > 0) lines.push(`Race target: ${rtParts.join(", ")}`);
  }

  if (prefs.tuneUpRaces.length > 0) {
    const formatted = prefs.tuneUpRaces.map((r) => {
      const dist = fmtNum(Number(r.distanceKm.trim()));
      const target = r.targetTime.trim() ? `, target ${r.targetTime.trim()}` : "";
      return `${r.date} ${r.name.trim()} (${dist} km${target}, ${r.priority})`;
    });
    lines.push(`Races: ${formatted.join("; ")}`);
  }

  const notes = prefs.notes.trim().replace(/\s*\n+\s*/g, "; ");
  if (notes) lines.push(`Notes: ${notes}`);

  return lines.join("\n");
}

/** Message sent to `/api/chat` for a zero-LLM `plan-builder:delete` preview turn (hidden in the feed). */
export function buildDeletePlanPrompt(
  label: string | null,
  startDate: string,
  endDate: string,
  deleteEvents: boolean,
): string {
  const head = label && label.trim() ? `${label.trim()} · ` : "";
  return `Delete plan · ${head}${startDate} to ${endDate}\nRace events: ${deleteEvents ? "remove" : "keep"}`;
}
