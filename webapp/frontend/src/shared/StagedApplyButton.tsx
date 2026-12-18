import { CalendarPlus, Check, Loader2, RefreshCw, RotateCw, Trash2 } from "lucide-react";

interface StagedApplyButtonProps {
  status: "pending" | "applying" | "applied" | "partial" | "replaced";
  busy?: boolean;
  onClick: () => void;
  idleLabel: string;
  applyingLabel: string;
  replacedLabel: string;
  appliedLabel?: string;
  tone?: "default" | "danger";
}

/** Shared status pill / submit CTA for staged workout changes and staged training plans. */
export function StagedApplyButton({
  status,
  busy,
  onClick,
  idleLabel,
  applyingLabel,
  replacedLabel,
  appliedLabel = "Applied to TrainingPeaks",
  tone = "default",
}: StagedApplyButtonProps) {
  if (status === "applied") {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-2 text-sm font-semibold text-emerald-800">
        <Check className="h-4 w-4" /> {appliedLabel}
      </span>
    );
  }
  if (status === "replaced") {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-xl bg-slate-50 border border-slate-200 px-4 py-2 text-sm font-medium text-slate-500">
        <RefreshCw className="h-4 w-4" /> {replacedLabel}
      </span>
    );
  }
  const applying = status === "applying";
  const resume = status === "partial";
  const isDanger = tone === "danger";
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={applying || busy}
      className={`inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-sm font-semibold text-white cursor-pointer disabled:cursor-not-allowed disabled:opacity-60 ${
        isDanger ? "bg-rose-600 hover:bg-rose-700 shadow-sm" : "bg-sunset shadow-sunset"
      }`}
    >
      {applying ? (
        <Loader2 className="h-4 w-4 animate-spin" />
      ) : resume ? (
        <RotateCw className="h-4 w-4" />
      ) : isDanger ? (
        <Trash2 className="h-4 w-4" />
      ) : (
        <CalendarPlus className="h-4 w-4" />
      )}
      {applying ? applyingLabel : resume ? "Resume" : idleLabel}
    </button>
  );
}
