import {
  AlertCircle,
  AlertTriangle,
  ChevronDown,
  History,
  Info,
  Loader2,
  Plus,
  Trophy,
  X,
} from "lucide-react";
import { formatShortDate } from "../../shared/format";
import type {
  GoalTargetDefault,
  PlanHistoryDefaults,
  QualitySpacing,
  Weekday,
} from "../../shared/types";
import {
  MAX_NOTES_CHARS,
  MAX_PEAK_KM,
  MIN_PEAK_KM,
  WEEKDAYS,
  WEEKDAY_FULL,
  fmtCompactRange,
  qualitySpacingWarning,
  type PlanPreferences,
  type PrefillFlags,
  type PrTargetChoice,
  type TuneUpPriority,
  type TuneUpRaceDraft,
} from "./buildPlanHelpers";

interface BuildPlanPreferencesStepProps {
  isUpdate: boolean;
  summaryTitle: string;
  summaryMeta: string;
  summarySub?: string | null;
  windowStart: string | null;
  windowEnd: string | null;
  defaultsLoading: boolean;
  history: PlanHistoryDefaults | null;
  goalTarget: GoalTargetDefault | null;
  goalFallbackLabel?: { name: string; date: string } | null;
  prefs: PlanPreferences;
  prefilled: PrefillFlags;
  error: string | null;
  onChangeStep1: () => void;
  onToggleRunDay: (day: Weekday) => void;
  onChangeLongRunDay: (day: Weekday) => void;
  onChangePeakKm: (value: string) => void;
  onToggleQualityDay: (day: Weekday) => void;
  onClearQualityDays: () => void;
  onChangeQualitySpacing: (spacing: QualitySpacing) => void;
  onChangeStrength: (count: number) => void;
  onChangeBike: (count: number) => void;
  onChangePrTarget: (choice: PrTargetChoice) => void;
  onChangeTargetPlace: (value: string) => void;
  onAddRace: () => void;
  onUpdateRace: (id: string, patch: Partial<TuneUpRaceDraft>) => void;
  onRemoveRace: (id: string) => void;
  onChangeNotes: (value: string) => void;
}

const SPACING_OPTIONS: readonly { value: QualitySpacing; label: string }[] = [
  { value: null, label: "Auto" },
  { value: 1, label: "1d" },
  { value: 2, label: "2d" },
  { value: 3, label: "3d" },
];

const PR_OPTIONS: readonly { value: PrTargetChoice; label: string }[] = [
  { value: "yes", label: "Yes" },
  { value: "no", label: "No" },
  { value: "unsure", label: "Unsure" },
];

const COUNT_OPTIONS = [0, 1, 2, 3, 4] as const;

function PrefillBadge({ label = "From history" }: { label?: string }) {
  return (
    <span className="inline-flex items-center rounded-full border border-emerald-200 bg-emerald-50 px-1.5 py-px text-[10.5px] font-semibold leading-tight text-emerald-700">
      {label}
    </span>
  );
}

function prHint(target: GoalTargetDefault | null): string {
  if (!target) return "Saved on the TP race event";
  const dist = target.distance_label ? `${target.distance_label} ` : "";
  if (target.target_time && target.pr_time) {
    if (target.suggested_pr === true) {
      return `${target.target_time} is faster than ${dist}PR ${target.pr_time}`;
    }
    return `${target.target_time} vs ${dist}PR ${target.pr_time}`;
  }
  if (target.pr_time) return `Current ${dist}PR: ${target.pr_time}`;
  return "No matching PR saved in profile";
}

export function BuildPlanPreferencesStep({
  isUpdate,
  summaryTitle,
  summaryMeta,
  summarySub,
  windowStart,
  windowEnd,
  defaultsLoading,
  history,
  goalTarget,
  goalFallbackLabel,
  prefs,
  prefilled,
  error,
  onChangeStep1,
  onToggleRunDay,
  onChangeLongRunDay,
  onChangePeakKm,
  onToggleQualityDay,
  onClearQualityDays,
  onChangeQualitySpacing,
  onChangeStrength,
  onChangeBike,
  onChangePrTarget,
  onChangeTargetPlace,
  onAddRace,
  onUpdateRace,
  onRemoveRace,
  onChangeNotes,
}: BuildPlanPreferencesStepProps) {
  const spacingWarning = qualitySpacingWarning(prefs.qualityDays, prefs.qualitySpacing);
  const runCount = prefs.runDays.length;
  const showGoalBox = Boolean(goalTarget || goalFallbackLabel);
  const goalBoxName =
    goalTarget?.race_name ||
    goalTarget?.goal ||
    goalFallbackLabel?.name ||
    "Goal race";
  const goalBoxDate = goalTarget?.race_date || goalFallbackLabel?.date || "";

  const strengthHintParts: string[] = [];
  if (history && history.strength_avg !== null) {
    strengthHintParts.push(`Avg ${history.strength_avg.toFixed(1)}/wk`);
  }
  if (history?.strength_time_of_day) {
    strengthHintParts.push(`${history.strength_time_of_day} (from profile)`);
  }

  return (
    <div className="flex flex-col gap-3 px-6 py-4">
      {/* Selected block summary */}
      <div className="flex items-center justify-between gap-3 rounded-xl border border-orange-200 bg-orange-50/70 px-3.5 py-2">
        <div className="min-w-0">
          <p className="text-xs font-semibold leading-snug text-slate-800 tabular-nums">
            {summaryTitle}{" "}
            <span className="font-medium text-orange-800">· {summaryMeta}</span>
          </p>
          {summarySub && (
            <p className="mt-0.5 truncate text-[11.5px] text-slate-600">{summarySub}</p>
          )}
        </div>
        <button
          type="button"
          onClick={onChangeStep1}
          className="shrink-0 cursor-pointer text-xs font-semibold text-orange-700 hover:text-orange-900"
        >
          Change
        </button>
      </div>

      {/* Prefill provenance strip */}
      {defaultsLoading ? (
        <div
          role="status"
          className="-mt-1 flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-[11.5px] font-medium text-slate-600"
        >
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-slate-400" />
          <span>Loading defaults from your training history…</span>
        </div>
      ) : history?.source === "training_log" ? (
        <div className="-mt-1 flex items-center gap-2 rounded-lg border border-emerald-200/80 bg-emerald-50 px-3 py-1.5 text-[11.5px] font-medium text-emerald-800">
          <History className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
          <span>
            Prefilled from {history.active_weeks} active running{" "}
            {history.active_weeks === 1 ? "week" : "weeks"} (
            {fmtCompactRange(history.window_start, history.window_end)}) — adjust anything below.
          </span>
        </div>
      ) : history?.source === "volume_history" ? (
        <div className="-mt-1 flex items-center gap-2 rounded-lg border border-emerald-200/80 bg-emerald-50/70 px-3 py-1.5 text-[11.5px] font-medium text-emerald-800">
          <History className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
          <span>
            Strength, bike &amp; peak volume loaded from {history.active_weeks} cached{" "}
            {history.active_weeks === 1 ? "week" : "weeks"} — pick your run days below.
          </span>
        </div>
      ) : (
        <div className="-mt-1 flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-[11.5px] text-slate-600">
          <Info className="h-3.5 w-3.5 shrink-0 text-slate-400" />
          <span>No recent training log found — pick your run days and preferences below.</span>
        </div>
      )}

      {/* Available run days */}
      <div className="flex flex-col gap-1.5" data-testid="bp-run-days">
        <div className="flex min-h-[19px] items-center justify-between gap-2">
          <span className="text-xs font-semibold text-slate-700">Available run days</span>
          <span className="inline-flex items-center gap-1.5">
            {prefilled.runDays && <PrefillBadge />}
            <span className="rounded-full border border-orange-200 bg-orange-50 px-2 py-px text-[11px] font-semibold text-orange-700 tabular-nums">
              {runCount} {runCount === 1 ? "day" : "days"}/wk
            </span>
          </span>
        </div>
        <div className="grid grid-cols-7 gap-1.5" role="group" aria-label="Available run days">
          {WEEKDAYS.map((day) => {
            const on = prefs.runDays.includes(day);
            return (
              <button
                key={day}
                type="button"
                aria-pressed={on}
                onClick={() => onToggleRunDay(day)}
                className={`h-8.5 cursor-pointer rounded-lg border text-xs font-semibold transition ${
                  on
                    ? "border-orange-500 bg-orange-500 text-white shadow-xs"
                    : "border-slate-300 bg-white text-slate-600 hover:border-orange-300"
                }`}
              >
                {day}
              </button>
            );
          })}
        </div>
      </div>

      {/* Long run day + Target peak volume */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div className="flex flex-col gap-1" data-testid="bp-long-run-day">
          <div className="flex min-h-[19px] items-center justify-between gap-2">
            <label htmlFor="bp-long-run-select" className="text-xs font-semibold text-slate-700">
              Long run day
            </label>
            {prefilled.longRunDay && <PrefillBadge />}
          </div>
          <div className="relative">
            <select
              id="bp-long-run-select"
              value={prefs.longRunDay ?? ""}
              disabled={prefs.runDays.length === 0}
              onChange={(e) => {
                if (e.target.value) onChangeLongRunDay(e.target.value as Weekday);
              }}
              className="w-full appearance-none rounded-lg border border-slate-300 bg-white py-2 pr-8 pl-3 text-sm text-slate-900 focus:border-orange-400 focus:outline-none disabled:bg-slate-50 disabled:text-slate-400"
            >
              {prefs.runDays.length === 0 ? (
                <option value="">Select run days first</option>
              ) : (
                prefs.runDays.map((day) => (
                  <option key={day} value={day}>
                    {WEEKDAY_FULL[day]}
                  </option>
                ))
              )}
            </select>
            <ChevronDown className="pointer-events-none absolute top-1/2 right-2.5 h-4 w-4 -translate-y-1/2 text-slate-500" />
          </div>
          <span className="text-[11px] text-slate-500 tabular-nums">
            {history?.source === "training_log" && history.long_run_day && history.long_run_day_weeks > 0
              ? `Longest run in ${history.long_run_day_weeks} of ${history.active_weeks} active weeks`
              : "Choose from your selected run days"}
          </span>
        </div>

        <div className="flex flex-col gap-1">
          <div className="flex min-h-[19px] items-center justify-between gap-2">
            <label htmlFor="bp-peak-km" className="text-xs font-semibold text-slate-700">
              Target peak volume{" "}
              <span className="text-[11px] font-normal text-slate-500">(optional)</span>
            </label>
          </div>
          <div className="relative flex items-center">
            <input
              id="bp-peak-km"
              type="number"
              inputMode="decimal"
              min={MIN_PEAK_KM}
              max={MAX_PEAK_KM}
              step="any"
              placeholder="Coach decides"
              value={prefs.peakKm}
              onChange={(e) => onChangePeakKm(e.target.value)}
              className="w-full rounded-lg border border-slate-300 bg-white py-2 pr-14 pl-3 text-sm text-slate-900 tabular-nums placeholder:text-slate-400 focus:border-orange-400 focus:outline-none"
            />
            <span className="pointer-events-none absolute right-3 text-xs font-medium text-slate-500">
              km/wk
            </span>
          </div>
          <span className="text-[11px] text-slate-500 tabular-nums">
            {history?.peak_week_km != null
              ? `12-week completed peak: ${Math.round(history.peak_week_km)} km`
              : "Leave blank to let your coach decide"}
          </span>
        </div>
      </div>

      {/* Preferred quality days + min spacing */}
      <div className="flex flex-col gap-1.5" data-testid="bp-quality-days">
        <div className="flex min-h-[19px] items-center justify-between gap-2">
          <span className="text-xs font-semibold text-slate-700">
            Preferred quality days{" "}
            <span className="text-[11px] font-normal text-slate-500">(optional)</span>
          </span>
          <span className="inline-flex items-center gap-2">
            {prefilled.qualityDays && <PrefillBadge />}
            {prefs.qualityDays.length > 0 && (
              <button
                type="button"
                onClick={onClearQualityDays}
                className="cursor-pointer text-[11.5px] font-medium text-slate-500 underline underline-offset-2 hover:text-slate-800"
              >
                Clear
              </button>
            )}
          </span>
        </div>
        <div className="grid grid-cols-7 gap-1.5" role="group" aria-label="Preferred quality days">
          {WEEKDAYS.map((day) => {
            const disabled = !prefs.runDays.includes(day) || day === prefs.longRunDay;
            const on = !disabled && prefs.qualityDays.includes(day);
            return (
              <button
                key={day}
                type="button"
                disabled={disabled}
                aria-pressed={on}
                onClick={() => onToggleQualityDay(day)}
                className={`h-7.5 rounded-lg border text-xs font-semibold transition ${
                  disabled
                    ? "cursor-not-allowed border-slate-200 bg-slate-50 font-medium text-slate-300"
                    : on
                      ? "cursor-pointer border-rose-300 bg-rose-50 text-rose-700 ring-1 ring-rose-500/15"
                      : "cursor-pointer border-slate-300 bg-white text-slate-600 hover:border-rose-300"
                }`}
              >
                {day}
              </button>
            );
          })}
        </div>

        <div
          data-testid="bp-quality-spacing"
          className="mt-0.5 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50 py-1.5 pr-2 pl-2.5"
        >
          <span className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-700">
            <span>Min easy days before next quality</span>
            {prefilled.qualitySpacing && <PrefillBadge />}
          </span>
          <div
            className="grid w-48 shrink-0 grid-cols-4 gap-0.5 rounded-lg border border-slate-200 bg-white p-0.5 tabular-nums"
            role="group"
            aria-label="Min easy days before next quality"
          >
            {SPACING_OPTIONS.map((opt) => {
              const on = prefs.qualitySpacing === opt.value;
              return (
                <button
                  key={opt.label}
                  type="button"
                  aria-pressed={on}
                  onClick={() => onChangeQualitySpacing(opt.value)}
                  className={`h-6 cursor-pointer rounded-md text-[11.5px] font-semibold transition ${
                    on
                      ? "border border-orange-300 bg-orange-50 text-orange-700 shadow-2xs"
                      : "border border-transparent text-slate-600 hover:text-slate-900"
                  }`}
                >
                  {opt.label}
                </button>
              );
            })}
          </div>
        </div>

        {spacingWarning ? (
          <p
            role="status"
            data-testid="bp-spacing-warning"
            className="flex items-start gap-1.5 text-[11px] font-medium text-amber-800"
          >
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
            <span>{spacingWarning}</span>
          </p>
        ) : (
          <span className="text-[11px] text-slate-500 tabular-nums">
            {history?.quality_spacing_days != null
              ? `Median ${history.quality_spacing_days} easy/rest ${history.quality_spacing_days === 1 ? "day" : "days"} between quality runs (12w, incl. quality LRs) · empty days = coach picks.`
              : "Leave empty to let your coach pick. Rest days and your long run day are disabled."}
          </span>
        )}
      </div>

      {/* Strength & Bike */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div className="flex flex-col gap-1" data-testid="bp-strength">
          <div className="flex min-h-[19px] items-center justify-between gap-2">
            <span className="text-xs font-semibold text-slate-700">Strength / week</span>
            {prefilled.strength && <PrefillBadge />}
          </div>
          <div
            className="grid grid-cols-5 gap-1 rounded-lg border border-slate-200 bg-slate-50 p-1 tabular-nums"
            role="group"
            aria-label="Strength per week"
          >
            {COUNT_OPTIONS.map((n) => {
              const on = prefs.strength === n;
              return (
                <button
                  key={n}
                  type="button"
                  aria-pressed={on}
                  onClick={() => onChangeStrength(n)}
                  className={`h-7 cursor-pointer rounded-md text-xs font-semibold transition ${
                    on
                      ? "border border-orange-300 bg-white text-orange-700 shadow-2xs"
                      : "border border-transparent text-slate-600 hover:text-slate-900"
                  }`}
                >
                  {n}
                </button>
              );
            })}
          </div>
          <span className="text-[11px] text-slate-500 tabular-nums">
            {strengthHintParts.length > 0 ? strengthHintParts.join(" · ") : "Sessions per week"}
          </span>
        </div>

        <div className="flex flex-col gap-1" data-testid="bp-bike">
          <div className="flex min-h-[19px] items-center justify-between gap-2">
            <span className="text-xs font-semibold text-slate-700">Bike / week</span>
            {prefilled.bike && <PrefillBadge />}
          </div>
          <div
            className="grid grid-cols-5 gap-1 rounded-lg border border-slate-200 bg-slate-50 p-1 tabular-nums"
            role="group"
            aria-label="Bike per week"
          >
            {COUNT_OPTIONS.map((n) => {
              const on = prefs.bike === n;
              return (
                <button
                  key={n}
                  type="button"
                  aria-pressed={on}
                  onClick={() => onChangeBike(n)}
                  className={`h-7 cursor-pointer rounded-md text-xs font-semibold transition ${
                    on
                      ? "border border-orange-300 bg-white text-orange-700 shadow-2xs"
                      : "border border-transparent text-slate-600 hover:text-slate-900"
                  }`}
                >
                  {n}
                </button>
              );
            })}
          </div>
          <span className="text-[11px] text-slate-500 tabular-nums">
            {history && history.bike_avg !== null
              ? `Avg ${history.bike_avg.toFixed(1)}/wk on active run weeks`
              : "Cross-training rides per week"}
          </span>
        </div>
      </div>

      {/* Conditional goal race event */}
      {showGoalBox && (
        <div
          data-testid="bp-goal-event"
          className="flex flex-col gap-2 rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2.5"
        >
          <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-800">
            <Trophy className="h-3.5 w-3.5 shrink-0 text-rose-600" />
            <span>
              Goal race event · {goalBoxName}
              {goalBoxDate ? ` (${formatShortDate(goalBoxDate)})` : ""}
            </span>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1">
              <div className="flex min-h-[19px] items-center justify-between gap-2">
                <span className="text-xs font-semibold text-slate-700">PR target</span>
                {prefilled.prTarget && <PrefillBadge label="From PR" />}
              </div>
              <div
                className="grid grid-cols-3 gap-1 rounded-lg border border-slate-200 bg-white p-1"
                role="group"
                aria-label="PR target"
              >
                {PR_OPTIONS.map((opt) => {
                  const on = prefs.prTarget === opt.value;
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      aria-pressed={on}
                      onClick={() => onChangePrTarget(opt.value)}
                      className={`h-7 cursor-pointer rounded-md text-xs font-semibold transition ${
                        on
                          ? "border border-orange-300 bg-orange-50 text-orange-700 shadow-2xs"
                          : "border border-transparent text-slate-600 hover:text-slate-900"
                      }`}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>
              <span className="text-[11px] text-slate-500 tabular-nums">{prHint(goalTarget)}</span>
            </div>

            <div className="flex flex-col gap-1">
              <div className="flex min-h-[19px] items-center justify-between gap-2">
                <label htmlFor="bp-target-place" className="text-xs font-semibold text-slate-700">
                  Target place{" "}
                  <span className="text-[11px] font-normal text-slate-500">(optional)</span>
                </label>
              </div>
              <input
                id="bp-target-place"
                type="number"
                inputMode="numeric"
                min={1}
                step={1}
                placeholder="e.g. 25"
                value={prefs.targetPlace}
                onChange={(e) => onChangeTargetPlace(e.target.value)}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm text-slate-900 tabular-nums placeholder:text-slate-400 focus:border-orange-400 focus:outline-none"
              />
              <span className="text-[11px] text-slate-500">Saved on the TP race event</span>
            </div>
          </div>
        </div>
      )}

      {/* Tune-up or fun races */}
      <div className="flex flex-col gap-1.5">
        <div className="flex min-h-[19px] items-center justify-between gap-2">
          <span className="text-xs font-semibold text-slate-700">
            Tune-up or fun races{" "}
            <span className="text-[11px] font-normal text-slate-500">(optional)</span>
          </span>
          <button
            type="button"
            onClick={onAddRace}
            className="inline-flex cursor-pointer items-center gap-1 rounded-full border border-orange-200 bg-orange-50 px-2.5 py-0.5 text-[11.5px] font-semibold text-orange-700 hover:bg-orange-100"
          >
            <Plus className="h-3 w-3" /> Add race
          </button>
        </div>
        {prefs.tuneUpRaces.length === 0 ? (
          <span className="text-[11px] text-slate-500">
            None added · existing TrainingPeaks calendar events in this window are read automatically.
          </span>
        ) : (
          <div className="flex flex-col gap-2">
            {prefs.tuneUpRaces.map((race, idx) => (
              <div
                key={race.id}
                data-testid="bp-tuneup-race"
                className="flex flex-col gap-2 rounded-xl border border-slate-200 bg-slate-50 p-2.5"
              >
                <div className="grid grid-cols-[1.35fr_1fr_1.75rem] items-center gap-2">
                  <input
                    type="text"
                    aria-label={`Tune-up race ${idx + 1} name`}
                    placeholder="Race name"
                    value={race.name}
                    onChange={(e) => onUpdateRace(race.id, { name: e.target.value })}
                    className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-900 placeholder:text-slate-400 focus:border-orange-400 focus:outline-none"
                  />
                  <input
                    type="date"
                    aria-label={`Tune-up race ${idx + 1} date`}
                    min={windowStart ?? undefined}
                    max={windowEnd ?? undefined}
                    value={race.date}
                    onChange={(e) => onUpdateRace(race.id, { date: e.target.value })}
                    className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-900 tabular-nums focus:border-orange-400 focus:outline-none"
                  />
                  <button
                    type="button"
                    aria-label={`Remove race ${idx + 1}`}
                    onClick={() => onRemoveRace(race.id)}
                    className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-lg text-slate-400 hover:bg-white hover:text-slate-700"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
                <div className="grid grid-cols-[0.75fr_1fr_1.25fr] items-center gap-2">
                  <div className="relative flex items-center">
                    <input
                      type="number"
                      inputMode="decimal"
                      min={0.1}
                      step="any"
                      aria-label={`Tune-up race ${idx + 1} distance km`}
                      placeholder="Dist"
                      value={race.distanceKm}
                      onChange={(e) => onUpdateRace(race.id, { distanceKm: e.target.value })}
                      className="w-full rounded-lg border border-slate-300 bg-white py-1.5 pr-8 pl-2.5 text-xs text-slate-900 tabular-nums placeholder:text-slate-400 focus:border-orange-400 focus:outline-none"
                    />
                    <span className="pointer-events-none absolute right-2.5 text-[11px] font-medium text-slate-500">
                      km
                    </span>
                  </div>
                  <div className="relative flex items-center">
                    <input
                      type="text"
                      aria-label={`Tune-up race ${idx + 1} target time`}
                      placeholder="MM:SS"
                      value={race.targetTime}
                      onChange={(e) => onUpdateRace(race.id, { targetTime: e.target.value })}
                      className="w-full rounded-lg border border-slate-300 bg-white py-1.5 pr-12 pl-2.5 text-xs text-slate-900 tabular-nums placeholder:text-slate-400 focus:border-orange-400 focus:outline-none"
                    />
                    <span className="pointer-events-none absolute right-2.5 text-[11px] font-medium text-slate-500">
                      target
                    </span>
                  </div>
                  <div className="relative">
                    <select
                      aria-label={`Tune-up race ${idx + 1} priority`}
                      value={race.priority}
                      onChange={(e) =>
                        onUpdateRace(race.id, { priority: e.target.value as TuneUpPriority })
                      }
                      className="w-full appearance-none rounded-lg border border-slate-300 bg-white py-1.5 pr-7 pl-2.5 text-xs text-slate-900 focus:border-orange-400 focus:outline-none"
                    >
                      <option value="C">C · no taper</option>
                      <option value="B">B · brief taper</option>
                    </select>
                    <ChevronDown className="pointer-events-none absolute top-1/2 right-2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Notes */}
      <div className="flex flex-col gap-1">
        <label htmlFor="bp-notes" className="text-xs font-semibold text-slate-700">
          Travel, constraints &amp; extra notes{" "}
          <span className="text-[11px] font-normal text-slate-500">(optional)</span>
        </label>
        <textarea
          id="bp-notes"
          rows={2}
          maxLength={MAX_NOTES_CHARS}
          placeholder="e.g. Travel dates, days off, specific workout/strength days, or other cross-training…"
          value={prefs.notes}
          onChange={(e) => onChangeNotes(e.target.value)}
          className="w-full resize-none rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-orange-400 focus:outline-none"
        />
        <span className="text-[11px] text-slate-500">
          Existing TrainingPeaks calendar notes in this window are read automatically.
        </span>
      </div>

      {error && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-800"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
          <span>{error}</span>
        </div>
      )}

      <div className="flex items-center gap-1.5 text-[11.5px] text-slate-500">
        <Info className="h-3.5 w-3.5 shrink-0 text-slate-400" />
        <span>
          {isUpdate
            ? "Stages an update diff (new, updated, kept, removed) — completed workouts are never touched."
            : "Stages a draft for review — nothing is written to TrainingPeaks until you click Apply."}
        </span>
      </div>
    </div>
  );
}
