import { rem } from "../../shared/chartFont";
import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Line,
  LineChart,
  ReferenceArea,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { formatChartTickDate, formatDuration } from "../../shared/format";
import type { TrendWeekPoint } from "../../shared/types";

interface TrendChartsProps {
  weeks: TrendWeekPoint[];
  keyRunLabel?: string | null;
}

interface ChartWeekRow extends TrendWeekPoint {
  label: string;
}

function layoffRanges(rows: ChartWeekRow[]): Array<{ x1: string; x2: string }> {
  const ranges: Array<{ x1: string; x2: string }> = [];
  let start: string | null = null;
  let prev = "";
  for (const row of rows) {
    if (row.is_layoff) {
      if (start === null) start = row.label;
      prev = row.label;
    } else if (start !== null) {
      ranges.push({ x1: start, x2: prev });
      start = null;
    }
  }
  if (start !== null) ranges.push({ x1: start, x2: prev });
  return ranges;
}

interface EfDotProps {
  cx?: number;
  cy?: number;
  payload?: ChartWeekRow;
}

function EfDot({ cx, cy, payload }: EfDotProps) {
  if (cx == null || cy == null || payload?.aerobic_ef == null) return null;
  if (payload.ef_confounded) {
    return (
      <circle
        cx={cx}
        cy={cy}
        r={4}
        fill="#ffffff"
        stroke="#0EA5E9"
        strokeWidth={2}
      />
    );
  }
  return (
    <circle
      cx={cx}
      cy={cy}
      r={3.5}
      fill="#EC4899"
      stroke="#F97316"
      strokeWidth={1.6}
    />
  );
}

const TOOLTIP_STYLE = {
  borderRadius: 12,
  border: "1px solid #E2E8F0",
  boxShadow: "0 8px 20px rgba(15,23,42,0.08)",
  fontSize: rem(13),
};

export default function TrendCharts({ weeks, keyRunLabel }: TrendChartsProps) {
  const chartData: ChartWeekRow[] = weeks.map((w) => ({
    ...w,
    label: formatChartTickDate(w.week),
  }));

  if (chartData.length === 0) return null;

  const layoffs = layoffRanges(chartData);
  const hasEf = chartData.some((d) => d.aerobic_ef != null);
  const ltCount = chartData.filter(
    (d) => d.lt1_pace_s != null || d.lt2_pace_s != null,
  ).length;

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {/* Chart 1: Weekly Volume + CTL */}
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-card">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h4 className="font-display text-base font-bold text-slate-900">
                Weekly Volume &amp; CTL
              </h4>
              <p className="text-xs text-slate-500">
                {chartData.length}-week mileage (Sunset bars) vs Chronic Training Load
              </p>
            </div>
            <div className="flex items-center gap-3 text-xs font-medium text-slate-600">
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-orange-500" /> km/wk
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-violet-600" /> CTL
              </span>
            </div>
          </div>

          <div className="h-56 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart
                data={chartData}
                margin={{ top: 6, right: 8, left: -18, bottom: 0 }}
              >
                <defs>
                  <linearGradient id="trendKmGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="#F97316" stopOpacity={0.92} />
                    <stop offset="100%" stopColor="#EC4899" stopOpacity={0.85} />
                  </linearGradient>
                </defs>
                <CartesianGrid
                  stroke="#F1F5F9"
                  strokeDasharray="3 3"
                  vertical={false}
                />
                {layoffs.map((r) => (
                  <ReferenceArea
                    key={`vol-${r.x1}`}
                    yAxisId="km"
                    x1={r.x1}
                    x2={r.x2}
                    fill="#F97316"
                    fillOpacity={0.08}
                    ifOverflow="extendDomain"
                  />
                ))}
                <XAxis
                  dataKey="label"
                  tick={{ fontSize: rem(12), fill: "#64748B" }}
                  axisLine={false}
                  tickLine={false}
                />
                <YAxis
                  yAxisId="km"
                  tick={{ fontSize: rem(12), fill: "#64748B" }}
                  axisLine={false}
                  tickLine={false}
                />
                <YAxis
                  yAxisId="ctl"
                  orientation="right"
                  tick={{ fontSize: rem(12), fill: "#7C3AED" }}
                  axisLine={false}
                  tickLine={false}
                />
                <Tooltip contentStyle={TOOLTIP_STYLE} />
                <Bar
                  yAxisId="km"
                  dataKey="km"
                  name="Weekly km"
                  fill="url(#trendKmGrad)"
                  radius={[6, 6, 2, 2]}
                  maxBarSize={26}
                  isAnimationActive={false}
                />
                <Line
                  yAxisId="ctl"
                  type="monotone"
                  dataKey="ctl"
                  name="CTL"
                  stroke="#7C3AED"
                  strokeWidth={2.4}
                  dot={false}
                  connectNulls={false}
                  isAnimationActive={false}
                />
              </ComposedChart>
            </ResponsiveContainer>
          </div>
        </div>

        {/* Chart 2: Weekly Aerobic Efficiency (EF = speed m/min / HR) */}
        {hasEf && (
          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-card">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h4 className="font-display text-base font-bold text-slate-900">
                  Weekly Aerobic Efficiency (EF)
                </h4>
                <p className="text-xs text-slate-500">
                  Speed per heartbeat (m/min ÷ bpm) · higher = fitter
                </p>
              </div>
              <div className="flex items-center gap-3 text-xs font-medium text-slate-600">
                <span className="inline-flex items-center gap-1">
                  <span className="h-2 w-3.5 rounded-full bg-gradient-to-r from-orange-500 via-pink-500 to-violet-500" />
                  Calm &amp; cool
                </span>
                <span className="inline-flex items-center gap-1">
                  <span className="h-2.5 w-2.5 rounded-full border-2 border-sky-500 bg-white" />
                  Windy / warm / &lt; 2 runs
                </span>
              </div>
            </div>

            <div className="h-56 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <LineChart
                  data={chartData}
                  margin={{ top: 6, right: 12, left: -12, bottom: 0 }}
                >
                  <defs>
                    <linearGradient id="trendEfLine" x1="0" y1="0" x2="1" y2="0">
                      <stop offset="0%" stopColor="#F97316" />
                      <stop offset="55%" stopColor="#EC4899" />
                      <stop offset="100%" stopColor="#8B5CF6" />
                    </linearGradient>
                  </defs>
                  <CartesianGrid
                    stroke="#F1F5F9"
                    strokeDasharray="3 3"
                    vertical={false}
                  />
                  {layoffs.map((r) => (
                    <ReferenceArea
                      key={`ef-${r.x1}`}
                      x1={r.x1}
                      x2={r.x2}
                      fill="#F97316"
                      fillOpacity={0.08}
                      ifOverflow="extendDomain"
                      label={{
                        value: "Layoff",
                        position: "insideTop",
                        fill: "#C2410C",
                        fontSize: rem(10),
                        fontWeight: 600,
                      }}
                    />
                  ))}
                  <XAxis
                    dataKey="label"
                    tick={{ fontSize: rem(12), fill: "#64748B" }}
                    axisLine={false}
                    tickLine={false}
                  />
                  <YAxis
                    domain={["auto", "auto"]}
                    tickFormatter={(v: number) => v.toFixed(2)}
                    tick={{ fontSize: rem(12), fill: "#64748B" }}
                    axisLine={false}
                    tickLine={false}
                  />
                  <Tooltip
                    contentStyle={TOOLTIP_STYLE}
                    formatter={(value: number, _name: string, props) => {
                      const row = props?.payload as ChartWeekRow | undefined;
                      const note =
                        row?.ef_confounded && row.ef_confound_reason
                          ? ` (${row.ef_confound_reason})`
                          : "";
                      return [`${value.toFixed(3)}${note}`, "Aerobic EF"];
                    }}
                    labelFormatter={(label: string, payload) => {
                      const row = payload?.[0]?.payload as ChartWeekRow | undefined;
                      return row
                        ? `${label} · ${row.km.toFixed(1)} km (${row.runs} ${row.runs === 1 ? "run" : "runs"})`
                        : label;
                    }}
                  />
                  <Line
                    type="monotone"
                    dataKey="aerobic_ef"
                    name="Aerobic EF"
                    stroke="url(#trendEfLine)"
                    strokeWidth={2.6}
                    dot={<EfDot />}
                    connectNulls={false}
                    isAnimationActive={false}
                  />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </div>
        )}
      </div>

      {/* Conditional Chart 3: Strictly Observed LT1 / LT2 Paces (zero extrapolation) */}
      {ltCount >= 2 && (
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-card">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h4 className="font-display text-base font-bold text-slate-900">
                Observed LT1 / LT2 Paces
              </h4>
              <p className="text-xs text-slate-500">
                Strictly interpolated inside observed calm/cool HR range · rolling 4-week fit · no extrapolation · faster = up
              </p>
            </div>
            <div className="flex items-center gap-3 text-xs font-medium text-slate-600">
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-sky-500" /> LT1
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-pink-500" /> LT2
              </span>
            </div>
          </div>

          <div className="h-52 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart
                data={chartData}
                margin={{ top: 6, right: 12, left: -6, bottom: 0 }}
              >
                <CartesianGrid
                  stroke="#F1F5F9"
                  strokeDasharray="3 3"
                  vertical={false}
                />
                {layoffs.map((r) => (
                  <ReferenceArea
                    key={`lt-${r.x1}`}
                    x1={r.x1}
                    x2={r.x2}
                    fill="#F97316"
                    fillOpacity={0.08}
                    ifOverflow="extendDomain"
                  />
                ))}
                <XAxis
                  dataKey="label"
                  tick={{ fontSize: rem(12), fill: "#64748B" }}
                  axisLine={false}
                  tickLine={false}
                />
                <YAxis
                  reversed
                  domain={["dataMin - 5", "dataMax + 5"]}
                  tickFormatter={(v: number) => formatDuration(v)}
                  tick={{ fontSize: rem(12), fill: "#64748B" }}
                  axisLine={false}
                  tickLine={false}
                />
                <Tooltip
                  contentStyle={TOOLTIP_STYLE}
                  formatter={(value: number, name: string) => [
                    `${formatDuration(value)}/km`,
                    name,
                  ]}
                  labelFormatter={(label: string, payload) => {
                    const row = payload?.[0]?.payload as ChartWeekRow | undefined;
                    return row?.key_decoupling != null
                      ? `${label} · Key-run Pa:Hr ${row.key_decoupling}%${keyRunLabel ? ` (${keyRunLabel})` : ""}`
                      : label;
                  }}
                />
                <Line
                  type="monotone"
                  dataKey="lt1_pace_s"
                  name="LT1"
                  stroke="#0EA5E9"
                  strokeWidth={2.4}
                  dot={{ r: 3, fill: "#0EA5E9" }}
                  connectNulls={false}
                  isAnimationActive={false}
                />
                <Line
                  type="monotone"
                  dataKey="lt2_pace_s"
                  name="LT2"
                  stroke="#EC4899"
                  strokeWidth={2.4}
                  dot={{ r: 3, fill: "#EC4899" }}
                  connectNulls={false}
                  isAnimationActive={false}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </div>
      )}
    </div>
  );
}
