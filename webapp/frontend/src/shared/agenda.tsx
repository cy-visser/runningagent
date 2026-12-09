import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import {
  Activity,
  Bike,
  Check,
  ChevronLeft,
  ChevronRight,
  Dumbbell,
  Footprints,
  Zap,
  type LucideIcon,
} from "lucide-react";
import type { AuditSessionCategory } from "./types";

export const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"] as const;

/** Weeks shown at a time in paged mode; the arrows page by this many. */
export const AGENDA_WINDOW_WEEKS = 4;

export function AgendaPager({
  start,
  end,
  total,
  onPrev,
  onNext,
}: {
  start: number;
  end: number;
  total: number;
  onPrev: () => void;
  onNext: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="agenda-pager">
      <button
        type="button"
        aria-label={`Previous ${AGENDA_WINDOW_WEEKS} weeks`}
        disabled={start === 0}
        onClick={onPrev}
        className="flex h-7 w-7 items-center justify-center rounded-lg border border-slate-200 text-slate-600 hover:border-slate-400 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer"
      >
        <ChevronLeft className="h-4 w-4" />
      </button>
      <span className="text-sm font-semibold text-slate-700 tabular-nums">
        Weeks {total ? start + 1 : 0}–{end} of {total}
      </span>
      <button
        type="button"
        aria-label={`Next ${AGENDA_WINDOW_WEEKS} weeks`}
        disabled={end >= total}
        onClick={onNext}
        className="flex h-7 w-7 items-center justify-center rounded-lg border border-slate-200 text-slate-600 hover:border-slate-400 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer"
      >
        <ChevronRight className="h-4 w-4" />
      </button>
    </div>
  );
}

/** Weekly km bar relative to the biggest week in the window. */
export function VolumeBar({
  km,
  maxKm,
}: {
  km: number;
  maxKm: number;
}) {
  const pct = km > 0 ? Math.max(4, Math.round((km / Math.max(1, maxKm)) * 100)) : 0;
  return (
    <span className="block h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
      <span
        className="block h-full rounded-full bg-gradient-to-r from-orange-400 to-pink-500"
        style={{ width: `${pct}%` }}
      />
    </span>
  );
}

export interface CategoryMeta {
  label: string;
  icon: LucideIcon;
  /** Completed session: solid fill. */
  solid: string;
  /** Planned session: light tint + coloured outline. */
  planned: string;
  swatch: string;
}

export const CATEGORY_META: Record<AuditSessionCategory, CategoryMeta> = {
  easy: {
    label: "Easy run",
    icon: Footprints,
    solid: "bg-sky-400 border-sky-400 text-white",
    planned: "bg-sky-50 border-sky-300 text-sky-950",
    swatch: "bg-sky-400",
  },
  quality: {
    label: "Quality run",
    icon: Zap,
    solid: "bg-orange-500 border-orange-500 text-white",
    planned: "bg-orange-50 border-orange-300 text-orange-950",
    swatch: "bg-orange-500",
  },
  bike: {
    label: "Bike",
    icon: Bike,
    solid: "bg-violet-500 border-violet-500 text-white",
    planned: "bg-violet-50 border-violet-300 text-violet-950",
    swatch: "bg-violet-500",
  },
  strength: {
    label: "Strength",
    icon: Dumbbell,
    solid: "bg-emerald-500 border-emerald-500 text-white",
    planned: "bg-emerald-50 border-emerald-300 text-emerald-950",
    swatch: "bg-emerald-500",
  },
  other: {
    label: "Other",
    icon: Activity,
    solid: "bg-slate-400 border-slate-400 text-white",
    planned: "bg-slate-50 border-slate-300 text-slate-900",
    swatch: "bg-slate-400",
  },
};

export function parseIso(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const parts = iso.slice(0, 10).split("-").map(Number);
  if (parts.length !== 3 || parts.some((n) => Number.isNaN(n))) return null;
  const [y, m, d] = parts;
  return new Date(Date.UTC(y, m - 1, d));
}

export function toIso(dt: Date): string {
  return dt.toISOString().slice(0, 10);
}

/** 0 = Monday … 6 = Sunday. */
export function weekdayIndex(dt: Date): number {
  return (dt.getUTCDay() + 6) % 7;
}

/* ---------- Session Hover Popover ---------- */

function formatSessionDate(iso: string | null | undefined): string | null {
  const dt = parseIso(iso);
  if (!dt) return null;
  return dt.toLocaleDateString("en-GB", {
    weekday: "short",
    day: "2-digit",
    month: "short",
    timeZone: "UTC",
  });
}

export interface SessionHoverPopoverProps {
  title: string;
  sport: string;
  category: AuditSessionCategory;
  date?: string | null;
  time?: string | null;
  km?: number | null;
  minutes?: number | null;
  tss?: number | null;
  statusLabel: string;
  statusTone?: "completed" | "planned" | "create" | "update" | "delete" | "keep";
  isLongRun?: boolean;
  description?: string | null;
  summary?: string | null;
  exercises?: string[] | null;
  load?: string | null;
  ariaLabel?: string;
  children: ReactNode;
}

const STATUS_CHIP_STYLE: Record<NonNullable<SessionHoverPopoverProps["statusTone"]>, string> = {
  completed: "bg-emerald-50 text-emerald-800 border-emerald-200",
  planned: "bg-slate-100 text-slate-700 border-slate-200",
  create: "bg-emerald-50 text-emerald-800 border-emerald-200",
  update: "bg-sky-50 text-sky-800 border-sky-200",
  delete: "bg-rose-50 text-rose-800 border-rose-200",
  keep: "bg-slate-100 text-slate-600 border-slate-200",
};

/**
 * Portal-backed hover / focus / tap session detail card shared by Plan Audit, `get_schedule`, and `PlanStagedCard`.
 * Renders outside `overflow-x-auto` agenda containers so edge weekday columns never clip, displaying the
 * backend's pre-formatted workout summary/description or strength exercise list directly.
 */
export function SessionHoverPopover({
  title,
  sport,
  category,
  date,
  time,
  km,
  minutes,
  tss,
  statusLabel,
  statusTone = "planned",
  isLongRun = false,
  description,
  summary,
  exercises,
  load,
  ariaLabel,
  children,
}: SessionHoverPopoverProps) {
  const [open, setOpen] = useState(false);
  const [coords, setCoords] = useState<{ top: number; left: number; placeAbove: boolean }>({
    top: 0,
    left: 0,
    placeAbove: true,
  });
  const triggerRef = useRef<HTMLDivElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const closeTimerRef = useRef<number | null>(null);
  const tooltipId = useId();

  const clearCloseTimer = () => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
  };

  const updatePosition = useCallback(() => {
    const el = triggerRef.current;
    if (!el || typeof window === "undefined") return;
    const rect = el.getBoundingClientRect();
    const popWidth = popoverRef.current?.offsetWidth || 304;
    const popHeight = popoverRef.current?.offsetHeight || 160;
    const margin = 12;
    const centeredLeft = rect.left + rect.width / 2 - popWidth / 2;
    const clampedLeft = Math.max(
      margin,
      Math.min(centeredLeft, Math.max(margin, window.innerWidth - popWidth - margin)),
    );
    const placeAbove = rect.top >= popHeight + 16 || rect.top > window.innerHeight - rect.bottom;
    const top = placeAbove ? Math.max(margin, rect.top - 8) : rect.bottom + 8;
    setCoords({ top, left: clampedLeft, placeAbove });
  }, []);

  useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
  }, [open, updatePosition, description, summary, exercises, load]);

  useEffect(() => {
    if (!open) return;
    const handleDismiss = () => setOpen(false);
    const handleKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setOpen(false);
    };
    const handlePointerDown = (ev: PointerEvent) => {
      const target = ev.target as Node | null;
      if (
        target &&
        !triggerRef.current?.contains(target) &&
        !popoverRef.current?.contains(target)
      ) {
        setOpen(false);
      }
    };
    window.addEventListener("scroll", handleDismiss, true);
    window.addEventListener("resize", updatePosition);
    window.addEventListener("keydown", handleKeyDown);
    window.addEventListener("pointerdown", handlePointerDown);
    return () => {
      window.removeEventListener("scroll", handleDismiss, true);
      window.removeEventListener("resize", updatePosition);
      window.removeEventListener("keydown", handleKeyDown);
      window.removeEventListener("pointerdown", handlePointerDown);
    };
  }, [open, updatePosition]);

  useEffect(() => () => clearCloseTimer(), []);

  const openPopover = () => {
    clearCloseTimer();
    setOpen(true);
  };

  const scheduleClose = () => {
    clearCloseTimer();
    closeTimerRef.current = window.setTimeout(() => {
      setOpen(false);
    }, 60);
  };

  const meta = CATEGORY_META[category] ?? CATEGORY_META.other;
  const Icon = meta.icon;
  const dateLabel = formatSessionDate(date);
  const metricParts: string[] = [];
  if (sport && sport.toLowerCase() !== "run" && category === "other") {
    metricParts.push(sport);
  }
  if (km && km > 0) {
    metricParts.push(`${Number(km.toFixed(1))} km`);
  }
  if (minutes && minutes > 0) {
    metricParts.push(`${Math.round(minutes)} min`);
  }
  if (tss && tss > 0) {
    metricParts.push(`TSS ${Math.round(tss)}`);
  }

  const exerciseList = exercises?.filter(Boolean) ?? [];
  const detailLines =
    exerciseList.length > 0
      ? []
      : (description || summary || "")
          .split(/\r?\n/)
          .map((ln) => ln.trim())
          .filter((ln) => ln.length > 0 && ln.toLowerCase() !== title.trim().toLowerCase());

  return (
    <div
      ref={triggerRef}
      tabIndex={0}
      aria-label={ariaLabel}
      aria-describedby={open ? tooltipId : undefined}
      onMouseEnter={openPopover}
      onMouseOver={openPopover}
      onMouseLeave={scheduleClose}
      onFocus={openPopover}
      onBlur={() => setOpen(false)}
      onClick={() => setOpen((prev) => !prev)}
      className="focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-400 rounded-lg"
    >
      {children}

      {open &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            ref={popoverRef}
            id={tooltipId}
            role="tooltip"
            data-testid="session-hover-popover"
            onMouseEnter={openPopover}
            onMouseLeave={scheduleClose}
            style={{
              position: "fixed",
              top: `${coords.top}px`,
              left: `${coords.left}px`,
              transform: coords.placeAbove ? "translateY(-100%)" : undefined,
            }}
            className="z-50 w-76 sm:w-80 rounded-xl border border-slate-200 bg-white p-3.5 text-left text-slate-800 shadow-xl space-y-2"
          >
            <div className="space-y-1">
              <div className="flex items-start justify-between gap-2">
                <div className="flex items-start gap-1.5 min-w-0">
                  <span
                    className={`mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-md text-white ${meta.swatch}`}
                  >
                    <Icon className="h-3 w-3" />
                  </span>
                  <span className="font-display text-sm font-bold leading-snug text-slate-900">
                    {title}
                  </span>
                </div>

                <div className="flex shrink-0 items-center gap-1">
                  {isLongRun && (
                    <span className="rounded bg-sky-50 px-1.5 py-0.5 text-[10px] font-bold text-sky-700 border border-sky-200">
                      LR
                    </span>
                  )}
                  <span
                    className={`inline-flex items-center gap-0.5 rounded-full border px-2 py-0.5 text-[10px] font-semibold leading-tight ${STATUS_CHIP_STYLE[statusTone]}`}
                  >
                    {statusTone === "completed" && <Check className="h-2.5 w-2.5" />}
                    {statusLabel}
                  </span>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-slate-500 tabular-nums">
                {dateLabel && <span className="font-medium text-slate-600">{dateLabel}</span>}
                {time && (
                  <>
                    {dateLabel && <span>·</span>}
                    <span>{time}</span>
                  </>
                )}
                {metricParts.length > 0 && (
                  <>
                    {(dateLabel || time) && <span>·</span>}
                    <span className="font-semibold text-slate-700">{metricParts.join(" · ")}</span>
                  </>
                )}
              </div>
            </div>

            {exerciseList.length > 0 && (
              <div className="space-y-1 border-t border-slate-100 pt-2 text-xs">
                <ul className="list-disc space-y-0.5 pl-4 font-medium text-slate-900">
                  {exerciseList.map((ex, i) => (
                    <li key={`${ex}-${i}`}>{ex}</li>
                  ))}
                </ul>
                {load && <p className="text-slate-500">{load}</p>}
              </div>
            )}

            {detailLines.length > 0 && (
              <div className="space-y-1 border-t border-slate-100 pt-2 text-xs leading-relaxed">
                {detailLines.map((line, idx) => (
                  <p
                    key={idx}
                    className={
                      idx === 0
                        ? "font-medium text-slate-900 tabular-nums"
                        : "text-slate-600"
                    }
                  >
                    {line}
                  </p>
                ))}
              </div>
            )}
          </div>,
          document.body,
        )}
    </div>
  );
}
