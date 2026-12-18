import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  CalendarRange,
  CheckCircle2,
  ChevronDown,
  Trash2,
  X,
} from "lucide-react";
import { fetchPlanBuilderDefaults } from "../../shared/api";
import { formatShortDate } from "../../shared/format";
import type {
  PlanBuilderDefaultsResponse,
  PlannedGoalSummary,
  ProfileSummary,
  QualitySpacing,
  QuickAction,
  Weekday,
} from "../../shared/types";
import { BuildPlanPreferencesStep } from "./BuildPlanPreferencesStep";
import {
  BUILD_PLAN_ACTION,
  CUSTOM_RANGE_KEY,
  MAX_PLAN_WEEKS,
  applyDefaultsToPreferences,
  buildDeletePlanPrompt,
  buildPlanBrief,
  changeLongRunDay,
  emptyPreferences,
  emptyPrefillFlags,
  evaluateDateWindow,
  fmtMonthDay,
  goalKindLabel,
  isoWeekSpan,
  isoWeekday,
  localTodayIso,
  matchGoalTarget,
  parseUtcIso,
  plannedGoalKey,
  plannedGoalLabel,
  plannedGoalOptionLabel,
  prChoiceFromBool,
  sortWeekdays,
  toggleRunDay,
  validatePreferences,
  type PlanChoice,
  type PlanPreferences,
  type PrefillField,
  type PrefillFlags,
  type PrTargetChoice,
  type TuneUpRaceDraft,
} from "./buildPlanHelpers";

export {
  BUILD_PLAN_ACTION,
  MAX_PLAN_WEEKS,
  buildDeletePlanPrompt,
  buildPlanBrief,
} from "./buildPlanHelpers";

interface BuildPlanDialogProps {
  open: boolean;
  summary: ProfileSummary | null | undefined;
  onClose: () => void;
  onStart: (prompt: string, action: QuickAction) => void;
}

function RadioDot({ checked, danger = false }: { checked: boolean; danger?: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={`mt-0.5 inline-flex h-[18px] w-[18px] shrink-0 items-center justify-center rounded-full border-[1.75px] transition ${
        checked
          ? danger
            ? "border-rose-600 bg-rose-600"
            : "border-orange-500 bg-orange-500"
          : "border-slate-300 bg-white"
      }`}
    >
      {checked && <span className="h-[7px] w-[7px] rounded-full bg-white" />}
    </span>
  );
}

export function BuildPlanDialog({
  open,
  summary,
  onClose,
  onStart,
}: BuildPlanDialogProps) {
  const allGoalsPlanned = summary?.all_goals_planned === true;
  const nextGoal = !allGoalsPlanned ? summary?.next_unplanned_goal ?? null : null;
  const hasNextGoal = Boolean(nextGoal);
  const plannedGoals = useMemo(() => summary?.planned_goals ?? [], [summary?.planned_goals]);
  const defaultPlannedKey =
    plannedGoals.length > 0 ? plannedGoalKey(plannedGoals[0], 0) : CUSTOM_RANGE_KEY;

  const [step, setStep] = useState<1 | 2>(1);
  const [choice, setChoice] = useState<PlanChoice>(hasNextGoal ? "next" : "custom");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [focus, setFocus] = useState("");
  const [manageTargetKey, setManageTargetKey] = useState(defaultPlannedKey);
  const [manageStart, setManageStart] = useState("");
  const [manageEnd, setManageEnd] = useState("");
  const [changes, setChanges] = useState("");
  const [deleteEvents, setDeleteEvents] = useState(false);
  const [step1Error, setStep1Error] = useState<string | null>(null);
  const [step2Error, setStep2Error] = useState<string | null>(null);

  const [defaults, setDefaults] = useState<PlanBuilderDefaultsResponse | null>(null);
  const [defaultsLoading, setDefaultsLoading] = useState(false);
  const [prefs, setPrefs] = useState<PlanPreferences>(() => emptyPreferences());
  const [prefilled, setPrefilled] = useState<PrefillFlags>(() => emptyPrefillFlags());
  const prefsRef = useRef(prefs);
  prefsRef.current = prefs;
  const touchedRef = useRef<PrefillFlags>(emptyPrefillFlags());
  const raceSeqRef = useRef(0);
  const wasOpenRef = useRef(false);

  const activeChoice: PlanChoice =
    choice === "next" && !hasNextGoal ? "custom" : choice;

  const selectedPlannedGoal: PlannedGoalSummary | null = useMemo(() => {
    if (manageTargetKey === CUSTOM_RANGE_KEY) return null;
    return (
      plannedGoals.find((g, i) => plannedGoalKey(g, i) === manageTargetKey) ??
      plannedGoals[0] ??
      null
    );
  }, [manageTargetKey, plannedGoals]);

  const usingCustomManageRange =
    plannedGoals.length === 0 || manageTargetKey === CUSTOM_RANGE_KEY || !selectedPlannedGoal;

  const todayIso = localTodayIso();
  const customEval = evaluateDateWindow(startDate, endDate, {
    snapWeekend: true,
    label: "Custom blocks",
  });
  const manageEval = evaluateDateWindow(
    usingCustomManageRange ? manageStart : selectedPlannedGoal.window_start,
    usingCustomManageRange ? manageEnd : selectedPlannedGoal.window_end,
    {
      snapWeekend: false,
      minEndIso: todayIso,
      label: "Plan windows",
    },
  );

  // Active window for Step 2 (goal-target matching and tune-up race date bounds).
  const activeWindow = useMemo((): {
    start: string | null;
    end: string | null;
    preferredRaceDate: string | null;
  } => {
    if (activeChoice === "next" && nextGoal) {
      return {
        start: nextGoal.window_start,
        end: nextGoal.window_end,
        preferredRaceDate: nextGoal.window_end,
      };
    }
    if (activeChoice === "custom" && customEval.window) {
      return {
        start: customEval.window.effectiveStartIso,
        end: customEval.window.endIso,
        preferredRaceDate: null,
      };
    }
    if (activeChoice === "update" && manageEval.window) {
      return {
        start: manageEval.window.effectiveStartIso,
        end: manageEval.window.endIso,
        preferredRaceDate: usingCustomManageRange ? null : selectedPlannedGoal?.window_end ?? null,
      };
    }
    return { start: null, end: null, preferredRaceDate: null };
  }, [
    activeChoice,
    nextGoal,
    customEval.window,
    manageEval.window,
    usingCustomManageRange,
    selectedPlannedGoal,
  ]);

  const activeGoalTarget = useMemo(
    () =>
      matchGoalTarget(
        defaults?.goal_targets,
        activeWindow.start,
        activeWindow.end,
        activeWindow.preferredRaceDate,
      ),
    [defaults?.goal_targets, activeWindow.start, activeWindow.end, activeWindow.preferredRaceDate],
  );
  const activeGoalTargetRef = useRef(activeGoalTarget);
  activeGoalTargetRef.current = activeGoalTarget;
  const activeWindowRef = useRef(activeWindow);
  activeWindowRef.current = activeWindow;

  // Reset form state and silently prefetch Firestore defaults whenever the modal opens.
  useEffect(() => {
    if (!open) {
      wasOpenRef.current = false;
      return;
    }
    if (!wasOpenRef.current) {
      wasOpenRef.current = true;
      setStep(1);
      setChoice(hasNextGoal ? "next" : "custom");
      setStartDate("");
      setEndDate("");
      setFocus("");
      setManageTargetKey(defaultPlannedKey);
      setManageStart("");
      setManageEnd("");
      setChanges("");
      setDeleteEvents(false);
      setStep1Error(null);
      setStep2Error(null);
      setDefaults(null);
      const freshPrefs = emptyPreferences();
      prefsRef.current = freshPrefs;
      setPrefs(freshPrefs);
      setPrefilled(emptyPrefillFlags());
      touchedRef.current = emptyPrefillFlags();
      raceSeqRef.current = 0;
    }

    const controller = new AbortController();
    let cancelled = false;
    setDefaultsLoading(true);
    fetchPlanBuilderDefaults(controller.signal)
      .then((data) => {
        if (cancelled || !data?.history) return;
        setDefaults(data);
        const win = activeWindowRef.current;
        const matched = matchGoalTarget(data.goal_targets, win.start, win.end, win.preferredRaceDate);
        const applied = applyDefaultsToPreferences(
          prefsRef.current,
          touchedRef.current,
          emptyPrefillFlags(),
          data,
          matched,
        );
        prefsRef.current = applied.prefs;
        setPrefs(applied.prefs);
        setPrefilled(applied.prefilled);
      })
      .catch(() => {
        // Non-fatal: Step 2 stays usable with neutral defaults.
      })
      .finally(() => {
        if (!cancelled) setDefaultsLoading(false);
      });

    return () => {
      cancelled = true;
      controller.abort();
    };
    // Only run on open/close transitions so toggling choices doesn't re-fetch.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  // Keep PR target synced when the runner switches target block (until they edit PR target).
  const matchedGoalKey = activeGoalTarget
    ? `${activeGoalTarget.race_date}:${activeGoalTarget.suggested_pr}`
    : "";
  useEffect(() => {
    if (!open || !defaults || touchedRef.current.prTarget) return;
    const target = activeGoalTargetRef.current;
    if (target && target.suggested_pr !== null) {
      setPrefs((prev) => ({ ...prev, prTarget: prChoiceFromBool(target.suggested_pr) }));
      setPrefilled((prev) => ({ ...prev, prTarget: true }));
    } else {
      setPrefs((prev) => ({ ...prev, prTarget: "unsure" }));
      setPrefilled((prev) => ({ ...prev, prTarget: false }));
    }
  }, [open, defaults, matchedGoalKey]);

  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const markTouched = (...fields: PrefillField[]) => {
    for (const f of fields) touchedRef.current[f] = true;
    setPrefilled((prev) => {
      const next = { ...prev };
      for (const f of fields) next[f] = false;
      return next;
    });
  };

  const isDelete = activeChoice === "delete";
  const isUpdate = activeChoice === "update";

  const nextStart = nextGoal ? parseUtcIso(nextGoal.window_start) : null;
  const nextEnd = nextGoal ? parseUtcIso(nextGoal.window_end) : null;
  const nextWeeks =
    nextStart && nextEnd && nextEnd.getTime() >= nextStart.getTime()
      ? isoWeekSpan(nextStart, nextEnd)
      : null;
  const nextCapped = nextWeeks !== null && nextWeeks > MAX_PLAN_WEEKS;

  const goalFallbackLabel =
    activeChoice === "next" && nextGoal
      ? { name: nextGoal.race_name || nextGoal.goal || "Goal race", date: nextGoal.window_end }
      : activeChoice === "update" && !usingCustomManageRange && selectedPlannedGoal
        ? {
            name: selectedPlannedGoal.race_name || selectedPlannedGoal.goal || "Goal race",
            date: selectedPlannedGoal.window_end,
          }
        : null;
  const showGoalEvent = Boolean(activeGoalTarget || goalFallbackLabel);

  const deleteUnmarks =
    isDelete && manageEval.window
      ? plannedGoals
          .filter(
            (g) =>
              g.window_end >= manageEval.window!.effectiveStartIso &&
              g.window_end <= manageEval.window!.endIso,
          )
          .map(plannedGoalLabel)
      : [];

  const activeStep1Error =
    activeChoice === "custom"
      ? customEval.error ?? step1Error
      : isUpdate || isDelete
        ? manageEval.error ?? step1Error
        : null;

  const selectChoice = (next: PlanChoice) => {
    if (next === "next" && !hasNextGoal) return;
    setChoice(next);
    setStep1Error(null);
    setStep2Error(null);
  };

  const handleStep1Submit = () => {
    if (activeChoice === "next") {
      setStep1Error(null);
      setStep(2);
      return;
    }
    if (activeChoice === "custom") {
      if (!startDate || !endDate) {
        setStep1Error("Choose both a start date and an end date.");
        return;
      }
      if (customEval.error || !customEval.window) {
        setStep1Error(customEval.error ?? "Enter valid start and end dates.");
        return;
      }
      setStep1Error(null);
      setStep(2);
      return;
    }
    if (usingCustomManageRange && (!manageStart || !manageEnd)) {
      setStep1Error("Choose both a start date and an end date.");
      return;
    }
    if (manageEval.error || !manageEval.window) {
      setStep1Error(
        manageEval.error ??
          (usingCustomManageRange
            ? "Enter valid start and end dates."
            : `Choose "Custom date range…" to keep the window within ${MAX_PLAN_WEEKS} weeks.`),
      );
      return;
    }
    setStep1Error(null);
    if (isDelete) {
      const { effectiveStartIso, endIso } = manageEval.window;
      const label = !usingCustomManageRange && selectedPlannedGoal
        ? plannedGoalLabel(selectedPlannedGoal)
        : null;
      onStart(buildDeletePlanPrompt(label, effectiveStartIso, endIso, deleteEvents), {
        skill: "plan-builder:delete",
        start_date: effectiveStartIso,
        end_date: endIso,
        delete_events: deleteEvents,
      });
      return;
    }
    setStep(2);
  };

  const handleStep2Submit = () => {
    const err = validatePreferences(prefs, activeWindow.start, activeWindow.end, showGoalEvent);
    if (err) {
      setStep2Error(err);
      return;
    }
    setStep2Error(null);
    if (activeChoice === "next") {
      const brief = buildPlanBrief({
        mode: "next",
        title: nextGoal?.goal,
        raceName: nextGoal?.race_name,
        showGoalEvent,
        prefs,
      });
      onStart(brief, BUILD_PLAN_ACTION);
      return;
    }
    if (activeChoice === "custom" && customEval.window) {
      const { effectiveStartIso, endIso } = customEval.window;
      const brief = buildPlanBrief({
        mode: "custom",
        startDate: effectiveStartIso,
        endDate: endIso,
        focusOrChanges: focus,
        showGoalEvent,
        prefs,
      });
      onStart(brief, {
        skill: "plan-builder:intake",
        start_date: effectiveStartIso,
        end_date: endIso,
      });
      return;
    }
    if (activeChoice === "update" && manageEval.window) {
      const { effectiveStartIso, endIso } = manageEval.window;
      const brief = buildPlanBrief({
        mode: "update",
        title: !usingCustomManageRange ? selectedPlannedGoal?.goal : null,
        raceName: !usingCustomManageRange ? selectedPlannedGoal?.race_name : null,
        startDate: effectiveStartIso,
        endDate: endIso,
        focusOrChanges: changes,
        showGoalEvent,
        prefs,
      });
      onStart(brief, {
        skill: "plan-builder:intake",
        start_date: effectiveStartIso,
        end_date: endIso,
        mode: "overhaul",
      });
    }
  };

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    if (step === 1) handleStep1Submit();
    else handleStep2Submit();
  };

  const cw = customEval.window;
  const showUntouchedTail =
    cw !== null &&
    cw.partialNote !== null &&
    !cw.snapNote &&
    isoWeekday(cw.effectiveStart) === 0 &&
    isoWeekday(cw.end) < 6;

  const mw = manageEval.window;

  const step2Summary = (() => {
    if (activeChoice === "next" && nextGoal) {
      const title =
        nextGoal.goal && nextGoal.race_name
          ? `${nextGoal.goal} · ${nextGoal.race_name}`
          : nextGoal.goal || nextGoal.race_name || "Next unplanned goal";
      const s = parseUtcIso(nextGoal.window_start);
      const e = parseUtcIso(nextGoal.window_end);
      const range =
        s && e
          ? `${s.getUTCFullYear() === e.getUTCFullYear() ? fmtMonthDay(s) : formatShortDate(nextGoal.window_start)} → ${formatShortDate(nextGoal.window_end)}`
          : `${nextGoal.window_start} → ${nextGoal.window_end}`;
      const wk = nextWeeks ? ` (${nextCapped ? `first ${MAX_PLAN_WEEKS}w` : `${nextWeeks}w`})` : "";
      return { title, meta: `${range}${wk}`, sub: null };
    }
    if (activeChoice === "update" && mw) {
      const label = !usingCustomManageRange && selectedPlannedGoal
        ? plannedGoalLabel(selectedPlannedGoal)
        : "Custom range";
      const range = `${mw.effectiveStart.getUTCFullYear() === mw.end.getUTCFullYear() ? fmtMonthDay(mw.effectiveStart) : formatShortDate(mw.effectiveStartIso)} → ${formatShortDate(mw.endIso)}`;
      return {
        title: `Update plan · ${label}`,
        meta: `${range} (${mw.weeks}w${!usingCustomManageRange && selectedPlannedGoal?.is_active ? " left" : ""})`,
        sub: changes.trim() ? `Changes: ${changes.trim()}` : null,
      };
    }
    if (cw) {
      const range = `${cw.effectiveStart.getUTCFullYear() === cw.end.getUTCFullYear() ? fmtMonthDay(cw.effectiveStart) : formatShortDate(cw.effectiveStartIso)} → ${formatShortDate(cw.endIso)}`;
      const partialTag = cw.partialNote ? ` (${cw.partialNote.split(" ")[0]} partial)` : "";
      return {
        title: "Custom block",
        meta: `${range} · ${cw.weeks} ${cw.weeks === 1 ? "week" : "weeks"}${partialTag}`,
        sub: focus.trim() ? `Focus: ${focus.trim()}` : null,
      };
    }
    return { title: "Training block", meta: "", sub: null };
  })();

  const renderManagePicker = (idPrefix: "update" | "delete", label: string, hint: string) => (
    <>
      {plannedGoals.length > 0 && (
        <div className="flex flex-col gap-1">
          <label htmlFor={`bp-${idPrefix}-block`} className="text-xs font-semibold text-slate-700">
            {label}
          </label>
          <div className="relative">
            <select
              id={`bp-${idPrefix}-block`}
              value={usingCustomManageRange ? CUSTOM_RANGE_KEY : plannedGoalKey(selectedPlannedGoal!, plannedGoals.indexOf(selectedPlannedGoal!))}
              onChange={(e) => {
                setManageTargetKey(e.target.value);
                setStep1Error(null);
              }}
              className="w-full appearance-none rounded-lg border border-slate-300 bg-white py-2 pr-8 pl-3 text-[13px] text-slate-900 tabular-nums focus:border-orange-400 focus:outline-none"
            >
              {plannedGoals.map((g, i) => (
                <option key={plannedGoalKey(g, i)} value={plannedGoalKey(g, i)}>
                  {plannedGoalOptionLabel(g)}
                </option>
              ))}
              <option value={CUSTOM_RANGE_KEY}>Custom date range…</option>
            </select>
            <ChevronDown className="pointer-events-none absolute top-1/2 right-2.5 h-4 w-4 -translate-y-1/2 text-slate-500" />
          </div>
          <span className="text-[11px] text-slate-500">{hint}</span>
        </div>
      )}
      {usingCustomManageRange && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="flex flex-col gap-1">
            <label htmlFor={`bp-${idPrefix}-start`} className="text-xs font-semibold text-slate-700">
              Start date
            </label>
            <input
              id={`bp-${idPrefix}-start`}
              type="date"
              min={todayIso}
              value={manageStart}
              onChange={(e) => {
                setManageStart(e.target.value);
                setStep1Error(null);
              }}
              className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 tabular-nums focus:border-orange-400 focus:outline-none"
            />
            <span className="text-[11px] text-slate-500">First day in range</span>
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor={`bp-${idPrefix}-end`} className="text-xs font-semibold text-slate-700">
              End date <span className="text-[11px] font-normal text-slate-500">(inclusive)</span>
            </label>
            <input
              id={`bp-${idPrefix}-end`}
              type="date"
              min={manageStart || todayIso}
              value={manageEnd}
              onChange={(e) => {
                setManageEnd(e.target.value);
                setStep1Error(null);
              }}
              className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 tabular-nums focus:border-orange-400 focus:outline-none"
            />
            <span className="text-[11px] text-slate-500">Last day in range</span>
          </div>
        </div>
      )}
    </>
  );

  const showDeleteHeader = step === 1 && isDelete;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-labelledby="build-plan-dialog-title"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className={`flex max-h-[calc(100vh-2rem)] w-full flex-col overflow-hidden rounded-3xl border border-slate-200 bg-white shadow-2xl ${
          step === 2 ? "max-w-[36.25rem]" : "max-w-[35rem]"
        }`}
      >
        {/* Sticky header */}
        <div
          className={`shrink-0 border-b px-6 pt-4 pb-3.5 ${
            showDeleteHeader ? "border-rose-200" : "border-orange-200/70"
          }`}
          style={{
            backgroundImage: showDeleteHeader
              ? "linear-gradient(135deg, #FFE4E6 0%, #FCE7F3 100%)"
              : "linear-gradient(135deg, #FFEDD5 0%, #FCE7F3 100%)",
          }}
        >
          <div className="flex items-start justify-between gap-3">
            <div className="flex items-center gap-3">
              <span
                className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl text-white shadow-sm ${
                  showDeleteHeader ? "bg-rose-600" : "bg-sunset"
                }`}
              >
                {showDeleteHeader ? (
                  <Trash2 className="h-5 w-5" />
                ) : (
                  <CalendarRange className="h-5 w-5" />
                )}
              </span>
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <h2
                    id="build-plan-dialog-title"
                    className="font-display text-lg font-bold leading-tight text-slate-900"
                  >
                    Build a Training Plan
                  </h2>
                  {showDeleteHeader ? (
                    <span className="rounded-full border border-rose-300 bg-white/90 px-2 py-0.5 text-[11px] font-semibold text-rose-700">
                      Preview first
                    </span>
                  ) : (
                    <span className="rounded-full border border-orange-300/90 bg-white/85 px-2 py-0.5 text-[11px] font-semibold text-orange-800">
                      Step {step} of 2
                    </span>
                  )}
                </div>
                <p className="mt-0.5 text-[13.5px] text-slate-600">
                  {showDeleteHeader
                    ? "Choose which planned block to remove"
                    : step === 1
                      ? "Create, update, or remove a training plan"
                      : "Confirm your schedule & preferences"}
                </p>
              </div>
            </div>

            <button
              type="button"
              onClick={onClose}
              aria-label="Close dialog"
              className="flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-full bg-white/85 text-slate-500 transition hover:bg-white hover:text-slate-800"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          {!showDeleteHeader && (
            <div className="mt-2.5 grid grid-cols-2 gap-1.5" aria-hidden="true">
              <div className="h-1 rounded-full bg-sunset" />
              <div className={`h-1 rounded-full ${step === 2 ? "bg-sunset" : "bg-white/75"}`} />
            </div>
          )}
        </div>

        {/* Form with scrollable body and sticky footer */}
        <form onSubmit={handleSubmit} noValidate className="flex min-h-0 flex-1 flex-col">
          <div className="min-h-0 flex-1 overflow-y-auto">
            {step === 1 ? (
              <div
                className="flex flex-col gap-2.5 px-6 py-4"
                role="radiogroup"
                aria-label="Plan action"
              >
                <p className="pl-0.5 text-[10.5px] font-bold tracking-wider text-slate-500 uppercase">
                  Create a plan
                </p>

                {/* 1. Next unplanned goal */}
                <div
                  className={`rounded-2xl border px-4 py-3 transition ${
                    !hasNextGoal
                      ? "border-slate-200 bg-slate-50/80 opacity-75"
                      : activeChoice === "next"
                        ? "border-orange-300 bg-orange-50/55 ring-3 ring-orange-400/15"
                        : "border-slate-200 bg-white hover:border-slate-300"
                  }`}
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={activeChoice === "next"}
                    disabled={!hasNextGoal}
                    onClick={() => selectChoice("next")}
                    className="flex w-full cursor-pointer items-start gap-3 text-left disabled:cursor-not-allowed"
                  >
                    <RadioDot checked={activeChoice === "next"} />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-display text-[15px] font-bold text-slate-900">
                          Next unplanned goal
                        </span>
                        {hasNextGoal && nextWeeks !== null ? (
                          <span
                            className={`rounded-full border px-2.5 py-0.5 text-[11.5px] font-semibold whitespace-nowrap tabular-nums ${
                              activeChoice === "next"
                                ? "border-orange-200 bg-white text-orange-700"
                                : "border-slate-200 bg-slate-50 text-slate-600"
                            }`}
                          >
                            {nextCapped ? `${MAX_PLAN_WEEKS}w max` : `${nextWeeks} ${nextWeeks === 1 ? "week" : "weeks"}`}
                          </span>
                        ) : allGoalsPlanned ? (
                          <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-0.5 text-[11.5px] font-semibold text-emerald-700">
                            <CheckCircle2 className="h-3 w-3" /> All planned
                          </span>
                        ) : (
                          <span className="rounded-full border border-slate-200 bg-white px-2.5 py-0.5 text-[11.5px] font-semibold text-slate-500">
                            No goal set
                          </span>
                        )}
                      </div>
                      {hasNextGoal && nextGoal ? (
                        <>
                          <p className="mt-0.5 text-[13px] font-semibold text-slate-800">
                            {nextGoal.goal || nextGoal.race_name || "Upcoming goal"}
                            {nextGoal.goal && nextGoal.race_name && (
                              <span className="font-normal text-slate-600"> · {nextGoal.race_name}</span>
                            )}
                          </p>
                          <p className="mt-0.5 text-xs text-slate-500 tabular-nums">
                            {formatShortDate(nextGoal.window_start)} → {formatShortDate(nextGoal.window_end)} ·{" "}
                            {goalKindLabel(nextGoal.kind)}
                            {nextCapped && ` · capped at ${MAX_PLAN_WEEKS} weeks`}
                          </p>
                        </>
                      ) : (
                        <p className="mt-0.5 text-xs text-slate-500">
                          {allGoalsPlanned
                            ? "Every upcoming goal already has a plan. Choose a custom block or manage an existing plan below."
                            : "Add a goal in your profile, or build a custom block below."}
                        </p>
                      )}
                    </div>
                  </button>
                </div>

                {/* 2. Something else (custom block) */}
                <div
                  className={`rounded-2xl border px-4 py-3 transition ${
                    activeChoice === "custom"
                      ? "border-orange-300 bg-orange-50/55 ring-3 ring-orange-400/15"
                      : "border-slate-200 bg-white hover:border-slate-300"
                  }`}
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={activeChoice === "custom"}
                    onClick={() => selectChoice("custom")}
                    className="flex w-full cursor-pointer items-start gap-3 text-left"
                  >
                    <RadioDot checked={activeChoice === "custom"} />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-display text-[15px] font-bold text-slate-900">
                          Something else
                        </span>
                        <span
                          className={`rounded-full border px-2.5 py-0.5 text-[11.5px] font-semibold whitespace-nowrap ${
                            activeChoice === "custom"
                              ? "border-orange-200 bg-white text-orange-700"
                              : "border-slate-200 bg-slate-50 text-slate-600"
                          }`}
                        >
                          Custom block
                        </span>
                      </div>
                      <p className="mt-0.5 text-[12.5px] text-slate-600">
                        Recovery, bridge, base, or maintenance for any date range.
                      </p>
                    </div>
                  </button>

                  {activeChoice === "custom" && (
                    <div className="mt-3 flex flex-col gap-3 border-t border-orange-200/75 pt-3">
                      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                        <div className="flex flex-col gap-1">
                          <label htmlFor="bp-start-date" className="text-xs font-semibold text-slate-700">
                            Start date
                          </label>
                          <input
                            id="bp-start-date"
                            type="date"
                            value={startDate}
                            onChange={(e) => {
                              setStartDate(e.target.value);
                              setStep1Error(null);
                            }}
                            className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 tabular-nums focus:border-orange-400 focus:outline-none"
                          />
                          <span className="text-[11px] text-slate-500">First day of the block</span>
                        </div>
                        <div className="flex flex-col gap-1">
                          <label htmlFor="bp-end-date" className="text-xs font-semibold text-slate-700">
                            End date{" "}
                            <span className="text-[11px] font-normal text-slate-500">(inclusive)</span>
                          </label>
                          <input
                            id="bp-end-date"
                            type="date"
                            min={startDate || todayIso}
                            value={endDate}
                            onChange={(e) => {
                              setEndDate(e.target.value);
                              setStep1Error(null);
                            }}
                            className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 tabular-nums focus:border-orange-400 focus:outline-none"
                          />
                          <span className="text-[11px] text-slate-500">Last training day</span>
                        </div>
                      </div>

                      {cw && (
                        <div
                          data-testid="build-plan-window-preview"
                          className="flex items-start gap-2 rounded-xl border border-amber-200 bg-amber-50/90 px-3 py-2 text-xs leading-relaxed text-amber-900 tabular-nums"
                        >
                          <CalendarRange className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                          <div>
                            <div>
                              <strong className="text-amber-950">{cw.rangeLabel}</strong> · {cw.days}{" "}
                              {cw.days === 1 ? "day" : "days"} · {cw.weeks}{" "}
                              {cw.weeks === 1 ? "week" : "weeks"}
                            </div>
                            {cw.snapNote && (
                              <div className="text-[11.5px] text-amber-800">
                                {cw.snapNote.from} snaps to {cw.snapNote.to} (weekend start).
                              </div>
                            )}
                            {cw.partialNote && (
                              <div className="text-[11.5px] text-amber-800">
                                {cw.partialNote}
                                {showUntouchedTail ? ` — days after ${fmtMonthDay(cw.end)} stay untouched.` : "."}
                              </div>
                            )}
                          </div>
                        </div>
                      )}

                      <div className="flex flex-col gap-1">
                        <label htmlFor="bp-focus" className="text-xs font-semibold text-slate-700">
                          Block focus{" "}
                          <span className="text-[11px] font-normal text-slate-500">(optional)</span>
                        </label>
                        <textarea
                          id="bp-focus"
                          rows={2}
                          maxLength={300}
                          placeholder="e.g. Post-race recovery and aerobic bridge before holiday"
                          value={focus}
                          onChange={(e) => setFocus(e.target.value)}
                          className="w-full resize-none rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-orange-400 focus:outline-none"
                        />
                      </div>
                    </div>
                  )}
                </div>

                <p className="mt-1.5 pl-0.5 text-[10.5px] font-bold tracking-wider text-slate-500 uppercase">
                  Manage an existing plan
                </p>

                {/* 3. Update an active plan */}
                <div
                  className={`rounded-2xl border px-4 py-3 transition ${
                    isUpdate
                      ? "border-orange-300 bg-orange-50/55 ring-3 ring-orange-400/15"
                      : "border-slate-200 bg-white hover:border-slate-300"
                  }`}
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={isUpdate}
                    onClick={() => selectChoice("update")}
                    className="flex w-full cursor-pointer items-start gap-3 text-left"
                  >
                    <RadioDot checked={isUpdate} />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-display text-[15px] font-bold text-slate-900">
                          Update an active plan
                        </span>
                        <span
                          className={`rounded-full border px-2.5 py-0.5 text-[11.5px] font-semibold whitespace-nowrap tabular-nums ${
                            isUpdate
                              ? "border-orange-200 bg-white text-orange-700"
                              : "border-slate-200 bg-slate-50 text-slate-600"
                          }`}
                        >
                          {plannedGoals.length > 0 ? `${plannedGoals.length} planned` : "Date range"}
                        </span>
                      </div>
                      <p className="mt-0.5 text-[12.5px] text-slate-600">
                        Rebuild remaining weeks of a planned block or custom date range.
                      </p>
                    </div>
                  </button>

                  {isUpdate && (
                    <div className="mt-3 flex flex-col gap-3 border-t border-orange-200/75 pt-3">
                      {renderManagePicker(
                        "update",
                        "Planned block to update",
                        "Pick a planned block or “Custom date range…” (e.g. a bridge block or part of a plan).",
                      )}

                      {mw && (
                        <div className="flex items-start gap-2 rounded-xl border border-amber-200 bg-amber-50/90 px-3 py-2 text-xs leading-relaxed text-amber-900 tabular-nums">
                          <CalendarRange className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                          <div>
                            <div>
                              <strong className="text-amber-950">{mw.rangeLabel}</strong> · {mw.weeks}{" "}
                              {mw.weeks === 1 ? "week" : "weeks"}
                              {!usingCustomManageRange && selectedPlannedGoal?.is_active ? " remaining" : ""}
                            </div>
                            <div className="text-[11.5px] text-amber-800">
                              {!usingCustomManageRange &&
                              selectedPlannedGoal?.is_active &&
                              selectedPlannedGoal.block_start
                                ? `Started ${formatShortDate(selectedPlannedGoal.block_start)} · `
                                : mw.clampedToToday
                                  ? "Clamped to today · "
                                  : ""}
                              past days &amp; completed workouts stay untouched. Unlisted planned sessions are removed.
                            </div>
                          </div>
                        </div>
                      )}

                      <div className="flex flex-col gap-1">
                        <label htmlFor="bp-changes" className="text-xs font-semibold text-slate-700">
                          What should change?{" "}
                          <span className="text-[11px] font-normal text-slate-500">(optional)</span>
                        </label>
                        <textarea
                          id="bp-changes"
                          rows={2}
                          maxLength={400}
                          placeholder="e.g. Rebuild after a missed week, move long run, or adjust volume…"
                          value={changes}
                          onChange={(e) => setChanges(e.target.value)}
                          className="w-full resize-none rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-orange-400 focus:outline-none"
                        />
                        <span className="text-[11px] text-slate-500">
                          For a quick 1–2 workout tweak, just ask your coach directly in chat.
                        </span>
                      </div>
                    </div>
                  )}
                </div>

                {/* 4. Delete an active plan */}
                <div
                  className={`rounded-2xl border px-4 py-3 transition ${
                    isDelete
                      ? "border-rose-300 bg-rose-50/55 ring-3 ring-rose-400/15"
                      : "border-slate-200 bg-white hover:border-slate-300"
                  }`}
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={isDelete}
                    onClick={() => selectChoice("delete")}
                    className="flex w-full cursor-pointer items-start gap-3 text-left"
                  >
                    <RadioDot checked={isDelete} danger />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-display text-[15px] font-bold text-slate-900">
                          Delete an active plan
                        </span>
                        <span className="rounded-full border border-rose-200 bg-rose-50 px-2.5 py-0.5 text-[11.5px] font-semibold whitespace-nowrap text-rose-700">
                          Remove
                        </span>
                      </div>
                      <p className="mt-0.5 text-[12.5px] text-slate-600">
                        Clear upcoming planned workouts from TrainingPeaks after preview.
                      </p>
                    </div>
                  </button>

                  {isDelete && (
                    <div className="mt-3 flex flex-col gap-3 border-t border-rose-200 pt-3">
                      {renderManagePicker(
                        "delete",
                        "Planned block to delete",
                        "Pick a planned block or “Custom date range…” (e.g. a custom bridge block).",
                      )}

                      <label className="flex cursor-pointer items-start gap-2.5 rounded-xl border border-slate-200 bg-white px-3 py-2.5">
                        <input
                          type="checkbox"
                          checked={deleteEvents}
                          onChange={(e) => setDeleteEvents(e.target.checked)}
                          className="mt-0.5 h-4 w-4 shrink-0 rounded border-slate-300 accent-rose-600"
                        />
                        <span>
                          <span className="block text-xs font-semibold text-slate-800">
                            Also remove TrainingPeaks race events in this window
                          </span>
                          <span className="block text-[11px] text-slate-500">
                            Leave unchecked to keep your A/B/C race event on the calendar.
                          </span>
                        </span>
                      </label>

                      <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2.5 text-xs leading-relaxed text-rose-900 tabular-nums">
                        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
                        <div>
                          <div>
                            <strong>Removes uncompleted Run, Strength &amp; Bike workouts</strong>
                            {mw
                              ? ` from ${formatShortDate(mw.effectiveStartIso)} → ${formatShortDate(mw.endIso)}.`
                              : " in the selected date range."}
                          </div>
                          <div className="mt-0.5 text-[11.5px] text-rose-800">
                            Completed workouts, past days, calendar notes, and other sports are never touched.
                            {deleteUnmarks.length > 0 && (
                              <>
                                {" "}
                                Marks <strong>{deleteUnmarks.join(", ")}</strong> as unplanned (the goal stays in your profile).
                              </>
                            )}
                          </div>
                        </div>
                      </div>
                    </div>
                  )}
                </div>

                {activeStep1Error && (
                  <div
                    role="alert"
                    className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-800"
                  >
                    <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
                    <span>{activeStep1Error}</span>
                  </div>
                )}
              </div>
            ) : (
              <BuildPlanPreferencesStep
                isUpdate={isUpdate}
                summaryTitle={step2Summary.title}
                summaryMeta={step2Summary.meta}
                summarySub={step2Summary.sub}
                windowStart={activeWindow.start}
                windowEnd={activeWindow.end}
                defaultsLoading={defaultsLoading}
                history={defaults?.history ?? null}
                goalTarget={activeGoalTarget}
                goalFallbackLabel={goalFallbackLabel}
                prefs={prefs}
                prefilled={prefilled}
                error={step2Error}
                onChangeStep1={() => {
                  setStep2Error(null);
                  setStep(1);
                }}
                onToggleRunDay={(day: Weekday) => {
                  setStep2Error(null);
                  const res = toggleRunDay(prefs, day);
                  setPrefs(res.prefs);
                  const changed: PrefillField[] = ["runDays"];
                  if (res.longRunChanged) changed.push("longRunDay");
                  if (res.qualityChanged) changed.push("qualityDays");
                  markTouched(...changed);
                }}
                onChangeLongRunDay={(day: Weekday) => {
                  setStep2Error(null);
                  const res = changeLongRunDay(prefs, day);
                  setPrefs(res.prefs);
                  markTouched(...(res.qualityChanged ? (["longRunDay", "qualityDays"] as const) : (["longRunDay"] as const)));
                }}
                onChangePeakKm={(value: string) => {
                  setStep2Error(null);
                  setPrefs((prev) => ({ ...prev, peakKm: value }));
                }}
                onToggleQualityDay={(day: Weekday) => {
                  setStep2Error(null);
                  setPrefs((prev) => {
                    const next = new Set(prev.qualityDays);
                    if (next.has(day)) next.delete(day);
                    else next.add(day);
                    return { ...prev, qualityDays: sortWeekdays(next) };
                  });
                  markTouched("qualityDays");
                }}
                onClearQualityDays={() => {
                  setStep2Error(null);
                  setPrefs((prev) => ({ ...prev, qualityDays: [] }));
                  markTouched("qualityDays");
                }}
                onChangeQualitySpacing={(spacing: QualitySpacing) => {
                  setStep2Error(null);
                  setPrefs((prev) => ({ ...prev, qualitySpacing: spacing }));
                  markTouched("qualitySpacing");
                }}
                onChangeStrength={(count: number) => {
                  setPrefs((prev) => ({ ...prev, strength: count }));
                  markTouched("strength");
                }}
                onChangeBike={(count: number) => {
                  setPrefs((prev) => ({ ...prev, bike: count }));
                  markTouched("bike");
                }}
                onChangePrTarget={(choiceVal: PrTargetChoice) => {
                  setPrefs((prev) => ({ ...prev, prTarget: choiceVal }));
                  markTouched("prTarget");
                }}
                onChangeTargetPlace={(value: string) => {
                  setStep2Error(null);
                  setPrefs((prev) => ({ ...prev, targetPlace: value }));
                }}
                onAddRace={() => {
                  setStep2Error(null);
                  raceSeqRef.current += 1;
                  const id = `race-${raceSeqRef.current}`;
                  setPrefs((prev) => ({
                    ...prev,
                    tuneUpRaces: [
                      ...prev.tuneUpRaces,
                      {
                        id,
                        name: "",
                        date: "",
                        distanceKm: "",
                        targetTime: "",
                        priority: "C",
                      },
                    ],
                  }));
                }}
                onUpdateRace={(id: string, patch: Partial<TuneUpRaceDraft>) => {
                  setStep2Error(null);
                  setPrefs((prev) => ({
                    ...prev,
                    tuneUpRaces: prev.tuneUpRaces.map((r) => (r.id === id ? { ...r, ...patch } : r)),
                  }));
                }}
                onRemoveRace={(id: string) => {
                  setStep2Error(null);
                  setPrefs((prev) => ({
                    ...prev,
                    tuneUpRaces: prev.tuneUpRaces.filter((r) => r.id !== id),
                  }));
                }}
                onChangeNotes={(value: string) => {
                  setStep2Error(null);
                  setPrefs((prev) => ({ ...prev, notes: value }));
                }}
              />
            )}
          </div>

          {/* Sticky footer */}
          <div className="flex shrink-0 items-center justify-between gap-3 border-t border-slate-100 bg-slate-50/50 px-6 py-3">
            {step === 1 ? (
              <span className="text-xs text-slate-500">
                {isDelete
                  ? "Nothing is deleted until you confirm"
                  : "Next: schedule & preferences (prefilled from history)"}
              </span>
            ) : (
              <button
                type="button"
                onClick={() => {
                  setStep2Error(null);
                  setStep(1);
                }}
                className="inline-flex cursor-pointer items-center gap-1.5 rounded-xl px-2 py-2 text-[13.5px] font-semibold text-slate-600 hover:bg-slate-100 hover:text-slate-900"
              >
                <ArrowLeft className="h-4 w-4" /> Back
              </button>
            )}

            <div className="flex shrink-0 items-center gap-2">
              <button
                type="button"
                onClick={onClose}
                className="cursor-pointer rounded-xl border border-slate-200 bg-white px-4 py-2 text-[13.5px] font-semibold text-slate-700 hover:bg-slate-50"
              >
                Cancel
              </button>
              {step === 1 && isDelete ? (
                <button
                  type="submit"
                  className="inline-flex cursor-pointer items-center gap-1.5 rounded-xl bg-rose-600 px-4 py-2 text-[13.5px] font-semibold whitespace-nowrap text-white shadow-sm hover:bg-rose-700"
                >
                  <Trash2 className="h-4 w-4" /> Preview Deletion
                </button>
              ) : (
                <button
                  type="submit"
                  className="inline-flex cursor-pointer items-center gap-1.5 rounded-xl bg-sunset px-5 py-2 text-[13.5px] font-semibold whitespace-nowrap text-white shadow-sunset"
                >
                  {step === 1 ? "Next" : isUpdate ? "Preview Update" : "Start Planning"}
                  <ArrowRight className="h-4 w-4" />
                </button>
              )}
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
