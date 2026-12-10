import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { formatChartTickDate, formatDuration } from "../../shared/format";
import type { RacePredictorTimelinePoint } from "../../shared/types";

interface RacePredictorChartProps {
  timeline: RacePredictorTimelinePoint[];
  goalSeconds?: number | null;
  goalLabel?: string | null;
}

function computeTimeDomain(
  estimates: number[],
  goalSeconds?: number | null,
): [number, number] {
  const vals = [...estimates];
  if (goalSeconds != null && Number.isFinite(goalSeconds)) {
    vals.push(goalSeconds);
  }
  if (vals.length === 0) {
    return [1200, 1500];
  }
  const minVal = Math.min(...vals);
  const maxVal = Math.max(...vals);
  const span = Math.max(maxVal - minVal, goalSeconds ? goalSeconds * 0.04 : 60);
  const pad = Math.max(15, Math.round(span * 0.22));
  const step = span >= 600 ? 60 : 15;
  const lo = Math.max(60, Math.floor((minVal - pad) / step) * step);
  const hi = Math.ceil((maxVal + pad) / step) * step;
  return [lo, hi > lo ? hi : lo + step];
}

interface CustomTooltipProps {
  active?: boolean;
  payload?: Array<{ payload?: RacePredictorTimelinePoint }>;
}

function ProgressionTooltip({ active, payload }: CustomTooltipProps) {
  const point = payload?.[0]?.payload;
  if (!active || !point || point.is_future) return null;
  const efText =
    point.ef != null
      ? `EF ${point.ef.toFixed(3)}` +
        (point.held
          ? " (held)"
          : point.ef_delta_pct != null && point.ef_delta_pct !== 0
            ? ` (${point.ef_delta_pct > 0 ? "+" : ""}${point.ef_delta_pct.toFixed(1)}%)`
            : "")
      : "No HR data";
  return (
    <div className="max-w-[240px] rounded-xl border border-slate-200 bg-white/95 px-3 py-2 text-xs shadow-lg backdrop-blur-xs">
      <p className="font-semibold text-slate-900">
        {point.week_label} · week of {formatChartTickDate(point.week_start)}
      </p>
      <div className="mt-0.5 flex items-baseline gap-1.5">
        {point.estimate_s != null ? (
          <>
            <span className="font-display text-sm font-bold text-pink-600 tabular-nums">
              {formatDuration(point.estimate_s)}
            </span>
            {point.pace_s_per_km != null && (
              <span className="text-slate-500 tabular-nums">
                ({formatDuration(point.pace_s_per_km)}/km)
              </span>
            )}
          </>
        ) : (
          <span className="font-semibold text-orange-600">Not unlocked yet</span>
        )}
      </div>
      <p className="mt-1 text-slate-600 tabular-nums">
        {efText} · {point.km.toFixed(1)} km ({point.runs}{" "}
        {point.runs === 1 ? "run" : "runs"})
      </p>
      {point.status && <p className="mt-0.5 text-slate-500">{point.status}</p>}
    </div>
  );
}

interface CustomDotProps {
  cx?: number;
  cy?: number;
  payload?: RacePredictorTimelinePoint;
}

function ProgressionDot({ cx, cy, payload }: CustomDotProps) {
  if (cx == null || cy == null || !payload || payload.estimate_s == null) {
    return null;
  }
  if (payload.held) {
    return (
      <circle
        cx={cx}
        cy={cy}
        r={4.5}
        fill="#ffffff"
        stroke="#0ea5e9"
        strokeWidth={2.2}
      />
    );
  }
  return (
    <circle
      cx={cx}
      cy={cy}
      r={5}
      fill="#ec4899"
      stroke="#f97316"
      strokeWidth={2.2}
    />
  );
}

export function RacePredictorChart({
  timeline,
  goalSeconds,
  goalLabel,
}: RacePredictorChartProps) {
  if (timeline.length === 0) return null;

  const estimates = timeline
    .map((p) => p.estimate_s)
    .filter((v): v is number => v != null && Number.isFinite(v));
  const hasCurve = estimates.length > 0;
  const domain = computeTimeDomain(estimates, goalSeconds);

  const firstTaper = timeline.find((p) => p.is_taper)?.week_label;
  const lastTaper = [...timeline].reverse().find((p) => p.is_taper)?.week_label;
  const currentPoint = timeline.find((p) => p.is_current);
  const firstReadyIdx = timeline.findIndex((p) => p.estimate_s != null);
  const lastElapsedIdx = (() => {
    for (let i = timeline.length - 1; i >= 0; i -= 1) {
      if (!timeline[i].is_future) return i;
    }
    return -1;
  })();
  const lockedEndIdx = firstReadyIdx === -1 ? lastElapsedIdx : firstReadyIdx;
  const showLockedShade = lockedEndIdx > 0;

  const lastIdx = timeline.length - 1;
  const formatXTick = (value: string) => {
    const idx = timeline.findIndex((p) => p.week_label === value);
    if (idx === 0) return `${value} · ${formatChartTickDate(timeline[0].week_start)}`;
    if (idx === lastIdx) return `Race · ${formatChartTickDate(timeline[lastIdx].week_end)}`;
    if (timeline.length > 14 && idx % 2 === 1) return "";
    return value;
  };

  return (
    <div className="relative rounded-2xl border border-slate-200/90 bg-white px-3 pt-3 pb-2 shadow-xs">
      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 px-1 text-[0.6875rem] text-slate-500">
        <span className="font-semibold text-slate-700">
          Block progression · faster = up
        </span>
        <div className="flex flex-wrap items-center gap-3">
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-2 w-4 rounded-full bg-gradient-to-r from-orange-500 via-pink-500 to-violet-500" />
            Projected time
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-2.5 w-2.5 rounded-full border-2 border-sky-500 bg-white" />
            Held flat
          </span>
          {firstTaper && (
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block h-2.5 w-3 rounded-xs bg-violet-500/20" />
              Taper
            </span>
          )}
        </div>
      </div>

      <div className="relative h-52 w-full min-w-0">
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart
            data={timeline}
            margin={{ top: 10, right: 18, left: 4, bottom: 2 }}
          >
            <defs>
              <linearGradient id="rpSunsetLine" x1="0" y1="0" x2="1" y2="0">
                <stop offset="0%" stopColor="#f97316" />
                <stop offset="55%" stopColor="#ec4899" />
                <stop offset="100%" stopColor="#8b5cf6" />
              </linearGradient>
              <linearGradient id="rpSunsetFill" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#ec4899" stopOpacity={0.26} />
                <stop offset="100%" stopColor="#f97316" stopOpacity={0.02} />
              </linearGradient>
            </defs>

            <CartesianGrid stroke="#f1f5f9" strokeDasharray="3 3" vertical={false} />

            {showLockedShade && (
              <ReferenceArea
                x1={timeline[0].week_label}
                x2={timeline[lockedEndIdx].week_label}
                fill="#f97316"
                fillOpacity={0.06}
                ifOverflow="extendDomain"
              />
            )}

            {firstTaper && lastTaper && (
              <ReferenceArea
                x1={firstTaper}
                x2={lastTaper}
                fill="#8b5cf6"
                fillOpacity={0.12}
                ifOverflow="extendDomain"
                label={{
                  value: "Taper",
                  position: "insideTop",
                  fill: "#7c3aed",
                  fontSize: 11,
                  fontWeight: 600,
                }}
              />
            )}

            <XAxis
              dataKey="week_label"
              tickFormatter={formatXTick}
              interval={0}
              tick={{ fontSize: 11, fill: "#64748b" }}
              axisLine={false}
              tickLine={false}
            />
            <YAxis
              reversed
              domain={domain}
              tickFormatter={(v: number) => formatDuration(v)}
              tick={{ fontSize: 11, fill: "#64748b" }}
              axisLine={false}
              tickLine={false}
              width={52}
            />

            <Tooltip content={<ProgressionTooltip />} />

            {goalSeconds != null && (
              <ReferenceLine
                y={goalSeconds}
                stroke="#10b981"
                strokeWidth={1.6}
                strokeDasharray="6 4"
                label={{
                  value: `Goal ${formatDuration(goalSeconds)}`,
                  position: "insideTopLeft",
                  fill: "#059669",
                  fontSize: 11,
                  fontWeight: 600,
                }}
              />
            )}

            {currentPoint && (
              <ReferenceLine
                x={currentPoint.week_label}
                stroke="#0ea5e9"
                strokeDasharray="3 3"
                strokeOpacity={0.8}
              />
            )}

            <Area
              type="monotone"
              dataKey="estimate_s"
              stroke="none"
              fill="url(#rpSunsetFill)"
              baseValue={domain[1]}
              connectNulls={false}
              isAnimationActive={false}
            />
            <Line
              type="monotone"
              dataKey="estimate_s"
              stroke="url(#rpSunsetLine)"
              strokeWidth={3}
              dot={<ProgressionDot />}
              activeDot={{ r: 6.5, fill: "#ec4899", stroke: "#ffffff", strokeWidth: 2 }}
              connectNulls={false}
              isAnimationActive={false}
            />
          </ComposedChart>
        </ResponsiveContainer>

        {!hasCurve && (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center px-8 text-center">
            <p className="rounded-lg bg-white/85 px-3 py-1.5 text-xs font-medium text-slate-600 shadow-2xs ring-1 ring-slate-200/70">
              Meet all 5 Evidence Categories below (or log a {goalLabel ?? "goal-distance"} race/TT) to start the progression line
            </p>
          </div>
        )}
      </div>
    </div>
  );
}
