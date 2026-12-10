import { useEffect, useState } from "react";
import {
  AlertCircle,
  CalendarRange,
  ChevronDown,
  ChevronRight,
  Compass,
  Flag,
  Link2,
  Loader2,
  Pencil,
  RefreshCw,
  Timer,
  Trophy,
  X,
} from "lucide-react";
import { fetchRacePredictor, refreshRacePredictor } from "../../shared/api";
import {
  formatDuration,
  formatShortDate,
  formatSignedGap,
} from "../../shared/format";
import { StatusBadge } from "../../shared/RichMarkdown";
import type {
  RacePredictorActiveGoal,
  RacePredictorCategory,
  RacePredictorResponse,
  RacePredictorSessionAudit,
} from "../../shared/types";
import { RacePredictorChart } from "./RacePredictorChart";

interface RacePredictorPanelProps {
  open: boolean;
  onClose: () => void;
  onSetGoalInProfile: () => void;
  onBuildPlan: () => void;
  onOpenTrainingPeaks: () => void;
}

function goalKindBadge(goal: RacePredictorActiveGoal): {
  label: string;
  subgoal: boolean;
} {
  if (goal.kind === "sub_goal") {
    const step =
      goal.sub_goal_step && goal.sub_goal_total
        ? `Sub-Goal ${goal.sub_goal_step} of ${goal.sub_goal_total}`
        : "Active Sub-Goal";
    return { label: `${step} · Working Towards`, subgoal: true };
  }
  if (goal.kind === "north_star") {
    return { label: "North Star Block", subgoal: false };
  }
  return { label: "Target Race Goal", subgoal: false };
}

function CategoryCards({
  categories,
  targetsSource,
}: {
  categories: RacePredictorCategory[];
  targetsSource?: string | null;
}) {
  return (
    <div className="space-y-2">
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-5">
        {categories.map((cat) => (
          <div
            key={cat.key}
            className="min-w-0 space-y-1.5 rounded-xl border border-slate-200 bg-white px-3 py-2.5 shadow-2xs"
          >
            <div className="flex items-center justify-between gap-1 text-xs">
              <span className="truncate font-semibold text-slate-800">
                {cat.label}
              </span>
              <span
                className="shrink-0 font-bold tabular-nums"
                style={{ color: cat.met ? "#10b981" : cat.color }}
              >
                {cat.met ? "✓" : `${cat.pct}%`}
              </span>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
              <div
                className="h-full rounded-full transition-all"
                style={{ width: `${cat.pct}%`, backgroundColor: cat.color }}
              />
            </div>
            <p className="truncate text-xs font-medium text-slate-700 tabular-nums">
              {cat.display}
            </p>
            <p className="truncate text-[0.6875rem] text-slate-500">
              {cat.detail}
            </p>
          </div>
        ))}
      </div>
      {targetsSource && (
        <p className="text-[0.6875rem] text-slate-500">{targetsSource}</p>
      )}
    </div>
  );
}

function RunsCountedLedger({
  sessions,
}: {
  sessions: RacePredictorSessionAudit[];
}) {
  const [expanded, setExpanded] = useState(false);
  return (
    <div className="rounded-2xl border border-slate-200 bg-white shadow-xs">
      <button
        type="button"
        aria-expanded={expanded}
        onClick={() => setExpanded((prev) => !prev)}
        className="flex w-full cursor-pointer items-center justify-between gap-2 px-4 py-3 text-left text-xs font-semibold uppercase tracking-wider text-slate-600 hover:text-slate-900"
      >
        <span>
          Runs counted ({sessions.length}{" "}
          {sessions.length === 1 ? "run" : "runs"})
        </span>
        {expanded ? (
          <ChevronDown className="h-4 w-4 shrink-0" />
        ) : (
          <ChevronRight className="h-4 w-4 shrink-0" />
        )}
      </button>
      {expanded && (
        <div className="overflow-x-auto border-t border-slate-100 px-4 py-2">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="text-[0.6875rem] uppercase tracking-wider text-slate-500">
                <th className="py-1.5 pr-3 font-semibold">Date</th>
                <th className="py-1.5 pr-3 font-semibold">Run</th>
                <th className="py-1.5 pr-3 font-semibold">Categories</th>
                <th className="py-1.5 font-semibold">Evidence</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {sessions.map((s) => (
                <tr key={s.workout_id}>
                  <td className="whitespace-nowrap py-2 pr-3 text-slate-500 tabular-nums">
                    {formatShortDate(s.date)}
                  </td>
                  <td className="py-2 pr-3 font-medium text-slate-900">
                    {s.title}
                  </td>
                  <td className="py-2 pr-3 text-slate-600">
                    {s.categories.join(" · ")}
                  </td>
                  <td className="py-2 text-slate-600 tabular-nums">
                    {s.detail}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function effortPillClasses(
  direction: "up" | "flat" | "down" | undefined,
  heldReason: string | null | undefined,
): string {
  if (heldReason) {
    return "border-sky-200 bg-sky-50 text-sky-700";
  }
  if (direction === "up") {
    return "border-emerald-200 bg-emerald-50 text-emerald-700";
  }
  if (direction === "down") {
    return "border-amber-200 bg-amber-50 text-amber-700";
  }
  return "border-violet-200 bg-violet-50 text-violet-700";
}

export function RacePredictorPanel({
  open,
  onClose,
  onSetGoalInProfile,
  onBuildPlan,
  onOpenTrainingPeaks,
}: RacePredictorPanelProps) {
  const [res, setRes] = useState<RacePredictorResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    fetchRacePredictor()
      .then((payload) => {
        if (!cancelled) setRes(payload);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(
            err instanceof Error ? err.message : "Could not load race prediction",
          );
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const handleRefresh = async () => {
    setRefreshing(true);
    setError(null);
    try {
      const payload = await refreshRacePredictor();
      setRes(payload);
    } catch (err: unknown) {
      setError(
        err instanceof Error ? err.message : "Could not refresh race prediction",
      );
    } finally {
      setRefreshing(false);
    }
  };

  const doc = res?.data ?? null;
  const activeGoal = doc?.active_goal ?? res?.active_goal ?? null;
  const northStar = doc?.north_star ?? null;
  const projection = doc?.projection ?? null;
  const isReady = projection?.status === "ready" && projection.estimate_s != null;
  const gap = isReady ? formatSignedGap(projection.gap_s) : null;
  const gapBadgeTone =
    gap?.tone === "positive"
      ? "emerald"
      : gap?.tone === "warning"
        ? "amber"
        : gap?.tone === "danger"
          ? "rose"
          : "slate";

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/45 p-4 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-label="Race Predictor"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-3xl border border-slate-200 bg-slate-50 shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between gap-3 border-b border-slate-200 bg-white px-5 py-4">
          <div className="flex items-center gap-2.5">
            <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-sunset text-white shadow-xs">
              <Timer className="h-5 w-5" />
            </span>
            <div>
              <h2 className="font-display text-base font-bold text-slate-900">
                Race Predictor
              </h2>
              <p className="text-xs text-slate-500">
                Evidence-based · every completed run counts
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            {(res?.status === "ready" || res?.status === "insufficient_data") &&
              res.tp_connected && (
                <button
                  type="button"
                  onClick={handleRefresh}
                  disabled={refreshing || loading}
                  className="inline-flex cursor-pointer items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-60"
                >
                  <RefreshCw
                    className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`}
                  />
                  {refreshing ? "Refreshing…" : "Refresh"}
                </button>
              )}
            <button
              type="button"
              onClick={onClose}
              aria-label="Close race predictor"
              className="flex h-8 w-8 cursor-pointer items-center justify-center rounded-xl text-slate-500 transition hover:bg-slate-100 hover:text-slate-800"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="space-y-4 overflow-y-auto p-5">
          {loading && (
            <div className="flex items-center justify-center gap-2.5 rounded-2xl border border-slate-200 bg-white py-14 text-sm text-slate-600">
              <Loader2 className="h-4 w-4 animate-spin text-orange-500" />
              Loading evidence from your recent runs…
            </div>
          )}

          {!loading && error && (
            <div className="flex items-start gap-2.5 rounded-2xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {/* No Goal State */}
          {!loading && !error && res?.status === "no_goal" && (
            <div className="space-y-4 rounded-2xl border border-amber-200 bg-amber-50/70 p-5">
              <div className="flex items-start gap-3">
                <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-amber-500 text-white shadow-2xs">
                  <Flag className="h-5 w-5" />
                </span>
                <div>
                  <h3 className="font-display text-base font-bold text-slate-900">
                    {res.reason === "race_passed"
                      ? "Your previous goal race has passed"
                      : res.reason === "non_race_goal"
                        ? "Set a distance race goal to unlock predictions"
                        : "No active race goal set"}
                  </h3>
                  <p className="mt-1 text-sm leading-relaxed text-slate-700">
                    First set a race goal (or sub-goal roadmap) in your Profile,
                    and then build a training plan with your coach.
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2.5">
                <button
                  type="button"
                  onClick={onSetGoalInProfile}
                  className="inline-flex cursor-pointer items-center gap-2 rounded-xl bg-sunset bg-sunset-hover px-4 py-2.5 text-sm font-semibold text-white shadow-xs transition"
                >
                  <Pencil className="h-4 w-4" />
                  Set Goal in Profile
                </button>
                <button
                  type="button"
                  onClick={onBuildPlan}
                  className="inline-flex cursor-pointer items-center gap-2 rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm font-semibold text-slate-800 transition hover:bg-slate-50"
                >
                  <CalendarRange className="h-4 w-4 text-amber-600" />
                  Build Plan
                </button>
              </div>
            </div>
          )}

          {/* TP Not Connected State */}
          {!loading && !error && res?.status === "tp_not_connected" && (
            <div className="space-y-3 rounded-2xl border border-rose-200 bg-rose-50/60 p-5">
              <p className="font-display text-base font-bold text-slate-900">
                Connect TrainingPeaks to calculate your race prediction
              </p>
              <p className="text-sm text-slate-600">
                Link your TrainingPeaks account so your completed runs can be evaluated against your goal.
              </p>
              <button
                type="button"
                onClick={onOpenTrainingPeaks}
                className="inline-flex cursor-pointer items-center gap-2 rounded-xl bg-sunset px-4 py-2 text-sm font-semibold text-white"
              >
                <Link2 className="h-4 w-4" /> Connect TrainingPeaks
              </button>
            </div>
          )}

          {/* Ready & Building-Evidence View */}
          {!loading &&
            !error &&
            activeGoal &&
            (res?.status === "ready" || res?.status === "insufficient_data") && (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-rose-200/80 bg-gradient-to-r from-orange-50 via-pink-50/70 to-violet-50 px-4 py-3">
                  {(() => {
                    const badge = goalKindBadge(activeGoal);
                    return (
                      <div className="flex items-center gap-2.5">
                        {badge.subgoal ? (
                          <Flag className="h-4 w-4 shrink-0 text-pink-600" />
                        ) : (
                          <Trophy className="h-4 w-4 shrink-0 text-orange-600" />
                        )}
                        <div>
                          <span className="inline-block rounded-full border border-rose-200 bg-white/90 px-2 py-0.5 text-[0.6875rem] font-semibold text-rose-700">
                            {badge.label}
                          </span>
                          <div className="mt-0.5 flex flex-wrap items-baseline gap-x-2 text-sm">
                            <span className="font-display font-bold text-slate-900">
                              {activeGoal.training_goal}
                            </span>
                            {activeGoal.race_name && (
                              <span className="text-slate-600">
                                {activeGoal.race_name}
                              </span>
                            )}
                          </div>
                        </div>
                      </div>
                    );
                  })()}
                  <div className="text-right text-xs text-slate-600 tabular-nums">
                    {activeGoal.start_date && activeGoal.race_date && (
                      <p>
                        {formatShortDate(activeGoal.start_date)} →{" "}
                        {formatShortDate(activeGoal.race_date)}
                      </p>
                    )}
                    {activeGoal.weeks_remaining != null && (
                      <p className="text-[0.6875rem] text-slate-500">
                        {activeGoal.weeks_remaining.toFixed(1)} wk to race ·{" "}
                        {projection?.window_weeks ?? doc?.window_weeks ?? 6}-wk rolling window
                      </p>
                    )}
                  </div>
                </div>

                {/* Sunset Hero Readout + Effort Pill */}
                <div className="flex flex-wrap items-center justify-between gap-3 px-1">
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-baseline gap-2.5">
                      <span className="bg-gradient-to-r from-orange-500 via-pink-500 to-violet-600 bg-clip-text font-display text-3xl font-extrabold text-transparent tabular-nums">
                        {isReady
                          ? formatDuration(projection.estimate_s)
                          : "Building evidence"}
                      </span>
                      {isReady && projection.pace_s_per_km != null && (
                        <span className="text-sm font-semibold text-slate-600 tabular-nums">
                          {formatDuration(projection.pace_s_per_km)}/km
                        </span>
                      )}
                      {gap && (
                        <StatusBadge
                          tone={gapBadgeTone}
                          label={gap.label}
                          size="sm"
                        />
                      )}
                    </div>
                    <p className="text-xs text-slate-600">
                      {isReady
                        ? [
                            projection.goal_s != null
                              ? `Goal ${formatDuration(projection.goal_s)}`
                              : null,
                            projection.unlocked_by === "taper_hold"
                              ? "Held unlocked through taper"
                              : null,
                            projection.anchor_summary,
                          ]
                            .filter(Boolean)
                            .join(" · ")
                        : [
                            `${projection?.met_count ?? 0} of ${projection?.total_categories ?? 5} categories met`,
                            projection?.layoff_days
                              ? `${projection.layoff_days}-day layoff · window reset ${formatShortDate(projection.effective_start)}`
                              : projection?.effective_start
                                ? `since ${formatShortDate(projection.effective_start)}`
                                : null,
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                    </p>
                  </div>

                  {projection?.effort_summary && (
                    <span
                      className={`rounded-full border px-3 py-1 text-xs font-medium tabular-nums ${effortPillClasses(
                        projection.effort_summary.direction,
                        projection.effort_summary.held_reason,
                      )}`}
                    >
                      {projection.effort_summary.label}
                    </span>
                  )}
                </div>

                {/* Full-block progression chart */}
                {projection && projection.timeline.length > 0 && (
                  <RacePredictorChart
                    timeline={projection.timeline}
                    goalSeconds={projection.goal_s}
                    goalLabel={projection.goal_label ?? activeGoal.goal_label}
                  />
                )}

                {/* 5 Dynamic Evidence Category Cards */}
                {projection && projection.categories.length > 0 && (
                  <CategoryCards
                    categories={projection.categories}
                    targetsSource={projection.targets_source}
                  />
                )}

                {!projection && (
                  <div className="rounded-2xl border border-slate-200 bg-white p-5 text-sm text-slate-600">
                    Click Refresh to evaluate your recent runs against this goal.
                  </div>
                )}

                {/* Anchor & Readiness summary when unlocked */}
                {isReady && projection.drivers.length > 0 && (
                  <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <p className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                        Anchor &amp; Evidence Breakdown
                      </p>
                      {projection.readiness && (
                        <span className="text-xs text-slate-600">
                          {projection.readiness}
                        </span>
                      )}
                    </div>
                    <div className="mt-2 overflow-x-auto">
                      <table className="w-full text-left text-xs">
                        <tbody className="divide-y divide-slate-100">
                          {projection.drivers.map((d) => (
                            <tr key={d.driver}>
                              <td className="whitespace-nowrap py-1.5 pr-3 font-semibold text-slate-900">
                                {d.driver}
                              </td>
                              <td className="py-1.5 pr-3 text-slate-600">
                                {d.evidence}
                              </td>
                              <td className="whitespace-nowrap py-1.5 text-right font-medium text-slate-800 tabular-nums">
                                {d.implied}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}

                {/* Collapsible Runs Counted Ledger */}
                {projection && projection.sessions_audit.length > 0 && (
                  <RunsCountedLedger sessions={projection.sessions_audit} />
                )}

                {/* Subtle North Star target reminder (no cross-distance Riegel estimate) */}
                {northStar && northStar.training_goal && (
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200/80 bg-white/80 px-3.5 py-2 text-xs text-slate-600">
                    <span className="inline-flex items-center gap-1.5">
                      <Compass className="h-3.5 w-3.5 text-sky-600" />
                      North Star target:{" "}
                      <strong className="text-slate-800">
                        {northStar.training_goal}
                      </strong>
                      {northStar.race_name ? ` · ${northStar.race_name}` : ""}
                    </span>
                    {northStar.race_date && (
                      <span className="text-slate-500 tabular-nums">
                        {formatShortDate(northStar.race_date)}
                      </span>
                    )}
                  </div>
                )}

                {/* Footer provenance */}
                {doc && (
                  <p className="px-1 text-[0.6875rem] text-slate-400 tabular-nums">
                    As of {formatShortDate(doc.as_of_date)}
                    {doc.trigger_workout
                      ? ` · Triggered by ${doc.trigger_workout.title} (${formatShortDate(doc.trigger_workout.date)})`
                      : ""}
                  </p>
                )}
              </>
            )}
        </div>
      </div>
    </div>
  );
}
