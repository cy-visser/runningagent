import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import * as api from "../../shared/api";
import type {
  AppliedTrainingPlan,
  PlanBuilderDefaultsResponse,
  PlanWeek,
  ProfileSummary,
  StagedTrainingPlan,
} from "../../shared/types";
import { DEMO_PLAN_DEFAULTS } from "../../test/fixtures";
import { BUILD_PLAN_ACTION, BuildPlanDialog, buildPlanBrief } from "./BuildPlanDialog";
import { CUSTOM_RANGE_KEY, emptyPreferences, localTodayIso } from "./buildPlanHelpers";
import { PlanStagedCard, effectiveWeekStart, weekHeadline } from "./PlanStagedCard";

const STAGED_ID = "6b1e7c2a-4f0d-4a7e-9a35-2f1d8c9e0b11";

function week(n: number): PlanWeek {
  const start = new Date(Date.UTC(2026, 10, 30 + (n - 1) * 7)).toISOString().slice(0, 10);
  return {
    week: n,
    start,
    phase: n <= 8 ? "base" : "build",
    focus: "aerobic base; strength 2x",
    run_km: 42 + n,
    bike_minutes: 0,
    strength_sessions: 1,
    tss: 290,
    counts: { create: 2, update: 1, delete: 1, keep: 1 },
    rows: [
      { date: start, day: "Mon", sport: "Strength", category: "strength", action: "create", title: `Strength W${n}`, duration_minutes: 45 },
      { date: start, day: "Tue", sport: "Run", category: "quality", action: "update", title: `Intervals W${n}`, distance_km: 11.04 },
      { date: start, day: "Wed", sport: "Bike", category: "bike", action: "delete", title: `Spin W${n}`, duration_minutes: 60 },
      { date: start, day: "Thu", sport: "Run", category: "easy", action: "keep", title: `Easy W${n}`, distance_km: 8 },
      { date: start, day: "Sun", sport: "Run", category: "easy", action: "create", title: `Long W${n}`, distance_km: 16 },
    ],
  };
}

function plan(weeks = 24): StagedTrainingPlan {
  return {
    version: 1,
    staged_id: STAGED_ID,
    title: `Sub-3:20 Marathon · ${weeks} weeks`,
    mode: "new",
    start_date: "2026-11-30",
    end_date: "2027-05-16",
    totals: { weeks, sessions: weeks * 5, create: 120, update: 18, delete: 10, keep: 5 },
    weeks: Array.from({ length: weeks }, (_, i) => week(i + 1)),
  };
}

function applied(weeksDone: number[], extra: Partial<AppliedTrainingPlan> = {}): AppliedTrainingPlan {
  return {
    staged_id: STAGED_ID, total_weeks: 24, weeks_done: weeksDone, created: 0, updated: 0, deleted: 0,
    failed: 0, failed_weeks: [], done: false, ...extra,
  };
}

const shownWeeks = () =>
  screen.getAllByTestId("plan-week").map((w) => within(w).getByRole("rowheader").textContent?.match(/^W(\d+)/)?.[1]);

describe("plan builder agenda UI", () => {
  it("renders a Plan Audit-style 7-column Mon–Sun agenda grid with 4-week paging (no Show all button)", () => {
    const onApply = vi.fn();
    render(<PlanStagedCard plan={plan()} status="pending" onApply={onApply} />);

    expect(screen.getByText("Proposed training plan")).toBeInTheDocument();
    expect(
      screen.getByText("Sub-3:20 Marathon · 24 weeks · 120 sessions (120 new · 18 updated · 10 removed · 5 kept)"),
    ).toBeInTheDocument();
    expect(screen.getByText("Weeks 1–4 of 24")).toBeInTheDocument();
    expect(shownWeeks()).toEqual(["1", "2", "3", "4"]);
    expect(screen.queryByTestId("plan-toggle-all")).not.toBeInTheDocument();
    expect(screen.queryByText(/Show all/i)).not.toBeInTheDocument();

    // 7-day Mon–Sun agenda table (header row + 4 visible week rows).
    expect(screen.getByRole("table", { name: "Proposed weekly schedule" })).toBeInTheDocument();
    for (const d of ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Total"]) {
      expect(screen.getByRole("columnheader", { name: d })).toBeInTheDocument();
    }
    expect(screen.getAllByRole("row")).toHaveLength(5);
    expect(screen.getAllByTestId("plan-session")).toHaveLength(20);
    // Rest days (Fri & Sat) show "Rest" just like Plan Audit.
    expect(screen.getAllByText("Rest")).toHaveLength(8);

    const [w1] = screen.getAllByTestId("plan-week");
    expect(within(w1).getByRole("rowheader")).toHaveTextContent("W1 · 30 NovBase");
    expect(w1).toHaveTextContent("43.0 km");
    expect(w1).toHaveTextContent("TSS 290");

    const cards = within(w1).getAllByTestId("plan-session");
    expect(cards[0]).toHaveAttribute("data-category", "strength");
    expect(within(cards[0]).getByRole("img", { name: "Strength" })).toBeInTheDocument();
    expect(cards[0]).toHaveTextContent("Strength W1");
    expect(cards[0]).toHaveTextContent("45 min");
    expect(cards[0]).toHaveTextContent("New");

    expect(cards[1]).toHaveAttribute("data-category", "quality");
    expect(cards[1]).toHaveTextContent("Intervals W1");
    expect(cards[1]).toHaveTextContent("11 km");
    expect(cards[1]).toHaveTextContent("Updated");

    expect(cards[2]).toHaveTextContent("Removed");
    expect(within(cards[2]).getByText("Spin W1")).toHaveClass("line-through");
    expect(cards[3]).toHaveTextContent("Kept");
    // Longest run of the week gets the LR badge.
    expect(cards[4]).toHaveTextContent("LR");

    // Pager navigation
    const prev = screen.getByRole("button", { name: "Previous 4 weeks" });
    const next = screen.getByRole("button", { name: "Next 4 weeks" });
    expect(prev).toBeDisabled();
    fireEvent.click(next);
    expect(screen.getByText("Weeks 5–8 of 24")).toBeInTheDocument();
    expect(shownWeeks()).toEqual(["5", "6", "7", "8"]);

    fireEvent.click(screen.getByRole("button", { name: /Apply to TrainingPeaks/ }));
    expect(onApply).toHaveBeenCalledWith(STAGED_ID);
  });

  it("clamps W1 start label to plan.start_date and marks pre-start / post-end days outside window", () => {
    // Even if an older or mid-week plan has week.start on Monday (e.g. 2027-07-26) and start_date later (2027-07-28),
    // W1 displays 28 Jul (never 26 Jul) and Mon–Tue render as out-of-window '–'.
    const partialWeek: PlanWeek = {
      week: 1,
      start: "2027-07-26",
      phase: "base",
      focus: "opener",
      run_km: 26,
      tss: 150,
      rows: [
        { date: "2027-07-28", day: "Wed", sport: "Run", action: "create", title: "Easy Run 8 km", distance_km: 8 },
        { date: "2027-08-01", day: "Sun", sport: "Run", action: "create", title: "Long Run 18 km", distance_km: 18 },
      ],
    };
    expect(effectiveWeekStart(partialWeek, "2027-07-28")).toBe("2027-07-28");
    expect(weekHeadline(partialWeek, "2027-07-28")).toBe("W1 · 28 Jul · Base · 26 km · TSS 150");

    render(
      <PlanStagedCard
        plan={{
          ...plan(1),
          start_date: "2027-07-28",
          end_date: "2027-07-31",
          weeks: [partialWeek],
        }}
        status="pending"
        onApply={vi.fn()}
      />,
    );
    const header = screen.getByRole("rowheader");
    expect(header).toHaveTextContent("W1 · 28 JulBase");
    expect(header).not.toHaveTextContent("26 Jul");
    // Mon & Tue (< 28 Jul) are out-of-window ('–'); Thu–Sat are Rest.
    expect(document.querySelectorAll('[data-out-of-window="true"]')).toHaveLength(3); // Mon, Tue, and Sun > 31 Jul
    expect(screen.getAllByText("–")).toHaveLength(2); // Mon & Tue empty out-of-window cells
  });

  it("follows the week being applied with a progress bar, then shows applied", () => {
    const onApply = vi.fn();
    const p = plan();
    const { rerender } = render(
      <PlanStagedCard plan={p} status="applying" applied={applied([1, 2, 3, 4, 5])} applyingWeek={6} onApply={onApply} />,
    );
    expect(screen.getByText("Applying week 6 of 24…")).toBeInTheDocument();
    expect(screen.getByTestId("plan-progress")).toHaveStyle({ width: "21%" });
    expect(screen.getByText("Weeks 5–8 of 24")).toBeInTheDocument();
    const rows = screen.getAllByTestId("plan-week");
    expect(rows[0]).toHaveTextContent("Applied");
    expect(rows[1]).toHaveTextContent("Applying");
    expect(screen.getByRole("button", { name: /Applying…/ })).toBeDisabled();

    rerender(<PlanStagedCard plan={p} status="applying" applied={applied([1, 2, 3, 4, 5, 6, 7, 8])} applyingWeek={9} onApply={onApply} />);
    expect(screen.getByText("Weeks 9–12 of 24")).toBeInTheDocument();

    rerender(
      <PlanStagedCard plan={p} status="applied" applied={applied(p.weeks.map((w) => w.week), { done: true })} onApply={onApply} />,
    );
    expect(screen.getByText("Applied to TrainingPeaks")).toBeInTheDocument();
    expect(screen.queryByText(/Applying week/)).not.toBeInTheDocument();
    expect(onApply).not.toHaveBeenCalled();
  });

  it("offers Resume after a failed week and shows replaced plans without a button", () => {
    const onApply = vi.fn();
    const p = plan();
    const { rerender } = render(
      <PlanStagedCard plan={p} status="partial" applied={applied([1, 2], { failed: 1, failed_weeks: [3] })} onApply={onApply} />,
    );
    expect(screen.getByText(/2 of 24 weeks applied · failed: W3/)).toBeInTheDocument();
    expect(screen.getAllByTestId("plan-week")[2]).toHaveTextContent("Failed");
    fireEvent.click(screen.getByRole("button", { name: /Resume/ }));
    expect(onApply).toHaveBeenCalledWith(STAGED_ID);

    rerender(<PlanStagedCard plan={p} status="replaced" onApply={onApply} />);
    expect(screen.getByText("Replaced by a newer plan")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Apply|Resume/ })).not.toBeInTheDocument();

    rerender(<PlanStagedCard plan={p} status="pending" busy onApply={onApply} />);
    expect(screen.getByRole("button", { name: /Apply to TrainingPeaks/ })).toBeDisabled();
  });

  it("formats the week headline with bike minutes when planned", () => {
    expect(weekHeadline({ ...week(1), run_km: 42, bike_minutes: 45 })).toBe("W1 · 30 Nov · Base · 42 km · Bike 45 min · TSS 290");
  });

  it("renders staged TrainingPeaks Calendar Events alongside the weekly agenda", () => {
    const withEvents: StagedTrainingPlan = {
      ...plan(2),
      totals: { weeks: 2, sessions: 10, create: 4, update: 2, delete: 0, keep: 4, events: 2 },
      events: [
        {
          action: "create",
          date: "2026-12-06",
          name: "Tune-up 10K",
          priority: "B",
          event_type: "RunningRoad",
          distance_km: 10,
          race_type_duration: "RunUnderOneHour",
          summary: "B · 10 km · RunningRoad · Goal 43:00",
        },
        {
          action: "update",
          date: "2026-12-13",
          name: "Autumn Half Marathon",
          priority: "A",
          event_type: "RunningRoad",
          distance_km: 21.1,
          race_type_duration: "RunOnetoTwoHours",
          summary: "A · 21.1 km · RunningRoad · Goal 1:35:00 · Place #25 · PR",
        },
      ],
    };
    render(<PlanStagedCard plan={withEvents} status="pending" onApply={vi.fn()} />);
    expect(screen.getByText(/TrainingPeaks Calendar Events/)).toBeInTheDocument();
    expect(screen.getByText("Tune-up 10K")).toBeInTheDocument();
    expect(screen.getByText("Autumn Half Marathon")).toBeInTheDocument();
    expect(screen.getByText(/Place #25 · PR/)).toBeInTheDocument();
    expect(screen.getByText(/2 race events/)).toBeInTheDocument();
  });
});

describe("plan builder: strength exercises and training times", () => {
  it("lists each planned strength session's exercises and shows double-day times", () => {
    const base = week(1);
    const doubleDay: PlanWeek = {
      ...base,
      rows: [
        { date: base.start, day: "Tue", sport: "Run", action: "create", title: "Threshold 2x15'", distance_km: 12, time: "07:00" },
        { date: base.start, day: "Tue", sport: "Strength", action: "create", title: "Strength: heavy lower body",
          duration_minutes: 40, time: "18:00", exercises: ["Back squat 4x5", "Deadlift 3x5"],
          load: "RPE 8 (2 reps in reserve) · rest 2-3'" },
        { date: base.start, day: "Fri", sport: "Strength", action: "delete", title: "Old gym", duration_minutes: 30,
          exercises: ["Leg press 3x10"] },
      ],
    };
    render(<PlanStagedCard plan={{ ...plan(1), weeks: [doubleDay] }} status="pending" onApply={vi.fn()} />);

    const cards = screen.getAllByTestId("plan-session");
    expect(cards[0]).toHaveTextContent("Threshold 2x15'");
    expect(cards[0]).toHaveTextContent("07:00");
    expect(cards[0]).toHaveTextContent("12 km");
    expect(cards[1]).toHaveTextContent("18:00");
    expect(cards[1]).toHaveTextContent("New");

    const section = screen.getByTestId("strength-exercises");
    expect(within(section).getByText("Strength exercises (1)")).toBeInTheDocument();
    const [session] = within(section).getAllByTestId("strength-session");
    expect(session).toHaveTextContent("Tue · 18:00 · Strength: heavy lower body · 40 min");
    expect(within(session).getByText("Back squat 4x5")).toBeInTheDocument();
    expect(within(session).getByText("RPE 8 (2 reps in reserve) · rest 2-3'")).toBeInTheDocument();
    expect(within(section).queryByText("Leg press 3x10")).not.toBeInTheDocument(); // removed sessions are not listed
  });

  it("shows no strength section when a week has no strength exercises", () => {
    render(<PlanStagedCard plan={plan(1)} status="pending" onApply={vi.fn()} />);
    expect(screen.queryByTestId("strength-exercises")).not.toBeInTheDocument();
  });

  it("shows the full session breakdown popover when hovering a staged plan session", async () => {
    const base = week(1);
    const wk: PlanWeek = {
      ...base,
      rows: [
        {
          date: base.start,
          day: "Tue",
          sport: "Run",
          category: "quality",
          action: "create",
          title: "Intervals 6x600m",
          distance_km: 10.2,
          duration_minutes: 54,
          tss_planned: 78,
          time: "07:00",
          summary: '15\' WU · 4× (20" @ 4:08–4:31/km / 40" jog) · 6× (600 m @ 3:52–3:56/km / 90" jog) · 10\' CD',
        },
      ],
    };
    render(<PlanStagedCard plan={{ ...plan(1), weeks: [wk] }} status="pending" onApply={vi.fn()} />);

    fireEvent.mouseOver(screen.getByText("Intervals 6x600m"));
    const popover = await screen.findByTestId("session-hover-popover");
    expect(popover).toHaveTextContent("Intervals 6x600m");
    expect(popover).toHaveTextContent("07:00");
    expect(popover).toHaveTextContent("10.2 km · 54 min · TSS 78");
    expect(popover).toHaveTextContent(
      '15\' WU · 4× (20" @ 4:08–4:31/km / 40" jog) · 6× (600 m @ 3:52–3:56/km / 90" jog) · 10\' CD',
    );
  });
});

const BASE_SUMMARY: ProfileSummary = {
  firstname: "Alex",
  lastname: "Runner",
  full_name: "Alex Runner",
  goal_type: "plan",
  active_goal: "Sub-21 5K",
  active_goal_kind: "sub_goal",
  active_goal_planned: true,
  all_goals_planned: false,
  next_unplanned_goal: {
    goal: "Sub-1:34 Half Marathon",
    race_name: "Autumn HM",
    kind: "sub_goal",
    window_start: "2027-08-02",
    window_end: "2027-10-31",
  },
  planned_goals: [
    {
      goal: "Sub-21 5K",
      race_name: "Winter 5K",
      kind: "sub_goal",
      block_start: "2026-11-30",
      window_start: localTodayIso(),
      window_end: "2027-02-07",
      is_active: true,
    },
    {
      goal: "Sub-1:35 Half Marathon",
      race_name: "Summer HM",
      kind: "sub_goal",
      block_start: "2027-03-29",
      window_start: "2027-03-29",
      window_end: "2027-06-12",
      is_active: false,
    },
  ],
};

describe("BuildPlanDialog", () => {
  beforeEach(() => {
    vi.spyOn(api, "fetchPlanBuilderDefaults").mockResolvedValue(DEMO_PLAN_DEFAULTS);
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("defaults to Next unplanned goal, prefills Step 2 (incl. quality spacing & PR), and submits a lean brief", async () => {
    const onStart = vi.fn();
    const { rerender } = render(
      <BuildPlanDialog open summary={BASE_SUMMARY} onClose={vi.fn()} onStart={onStart} />,
    );
    expect(screen.getByText("Step 1 of 2")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Next unplanned goal/i })).toBeChecked();
    expect(screen.getByText("13 weeks")).toBeInTheDocument();
    expect(screen.getByText("2 planned")).toBeInTheDocument();
    expect(screen.getByText(/Sub-1:34 Half Marathon/)).toBeInTheDocument();
    expect(screen.getByText(/Aug 2, 2027 → Oct 31, 2027 · Sub-goal/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /^Next$/i }));
    await waitFor(() => expect(screen.getByText(/Prefilled from 10 active running weeks/)).toBeInTheDocument());
    expect(screen.getByText("Step 2 of 2")).toBeInTheDocument();
    expect(within(screen.getByTestId("bp-run-days")).getByText("From history")).toBeInTheDocument();
    expect(within(screen.getByTestId("bp-run-days")).getByText("5 days/wk")).toBeInTheDocument();
    expect(within(screen.getByTestId("bp-quality-spacing")).getByRole("button", { name: "2d" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(within(screen.getByTestId("bp-goal-event")).getByText("From PR")).toBeInTheDocument();
    expect(screen.getByText("1:34:00 is faster than HM PR 1:37:10")).toBeInTheDocument();
    expect(screen.getByLabelText(/Target peak volume/i)).toHaveValue(null);
    expect(screen.getByText("12-week completed peak: 74 km")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Start Planning/i }));
    expect(onStart).toHaveBeenCalledWith(
      [
        "Build plan · Sub-1:34 Half Marathon (Autumn HM)",
        "Run: 5/wk (Tue, Wed, Thu, Fri, Sun) · LR: Sun",
        "Quality: Tue, Fri · min 2 easy days between",
        "Strength: 1/wk · Bike: 1/wk",
        "Race target: PR (yes)",
      ].join("\n"),
      BUILD_PLAN_ACTION,
    );

    // 52-week cap badge on Step 1
    rerender(<BuildPlanDialog open={false} summary={BASE_SUMMARY} onClose={vi.fn()} onStart={onStart} />);
    rerender(
      <BuildPlanDialog
        open
        summary={{
          ...BASE_SUMMARY,
          next_unplanned_goal: {
            goal: "Sub-3:15 Marathon",
            race_name: "Spring City Marathon",
            kind: "north_star",
            window_start: "2026-11-02",
            window_end: "2028-04-16",
          },
        }}
        onClose={vi.fn()}
        onStart={onStart}
      />,
    );
    expect(screen.getByText("52w max")).toBeInTheDocument();
    expect(screen.getByText(/capped at 52 weeks/)).toBeInTheDocument();
  });

  it("clears From history/PR pills on edit, warns softly on tight quality spacing, syncs LR, and keeps edits across Back", async () => {
    const onStart = vi.fn();
    render(<BuildPlanDialog open summary={BASE_SUMMARY} onClose={vi.fn()} onStart={onStart} />);
    fireEvent.click(screen.getByRole("button", { name: /^Next$/i }));
    await waitFor(() => expect(screen.getByText(/Prefilled from 10 active running weeks/)).toBeInTheDocument());

    // Toggle Sat on -> runDays pill clears, LR pill stays.
    const runGroup = screen.getByRole("group", { name: "Available run days" });
    fireEvent.click(within(runGroup).getByRole("button", { name: "Sat" }));
    expect(within(screen.getByTestId("bp-run-days")).queryByText("From history")).not.toBeInTheDocument();
    expect(within(screen.getByTestId("bp-run-days")).getByText("6 days/wk")).toBeInTheDocument();
    expect(within(screen.getByTestId("bp-long-run-day")).getByText("From history")).toBeInTheDocument();

    // Pick Thu as quality alongside Tue/Fri -> soft warning (non-blocking) for 0/1d gap < 2d.
    const qGroup = screen.getByRole("group", { name: "Preferred quality days" });
    fireEvent.click(within(qGroup).getByRole("button", { name: "Fri" }));
    fireEvent.click(within(qGroup).getByRole("button", { name: "Thu" }));
    expect(screen.getByTestId("bp-spacing-warning")).toHaveTextContent(
      "Tue & Thu have 1 day between them (below your 2d spacing)",
    );

    // Changing spacing to 1d clears the warning and its From history pill.
    fireEvent.click(within(screen.getByTestId("bp-quality-spacing")).getByRole("button", { name: "1d" }));
    expect(screen.queryByTestId("bp-spacing-warning")).not.toBeInTheDocument();
    expect(within(screen.getByTestId("bp-quality-spacing")).queryByText("From history")).not.toBeInTheDocument();

    // Changing LR to Thu removes Thu from quality days.
    fireEvent.change(screen.getByLabelText("Long run day"), { target: { value: "Thu" } });
    expect(within(qGroup).getByRole("button", { name: "Thu" })).toBeDisabled();

    // Edit PR target -> clears From PR pill.
    fireEvent.click(within(screen.getByRole("group", { name: "PR target" })).getByRole("button", { name: "No" }));
    expect(within(screen.getByTestId("bp-goal-event")).queryByText("From PR")).not.toBeInTheDocument();

    // Back -> Next preserves edits.
    fireEvent.click(screen.getByRole("button", { name: /Back/i }));
    expect(screen.getByText("Step 1 of 2")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^Next$/i }));
    expect(within(screen.getByTestId("bp-run-days")).getByText("6 days/wk")).toBeInTheDocument();
    expect(screen.getByLabelText("Long run day")).toHaveValue("Thu");

    // Soft warning does not block submit when bumped back to 2d with Tue + Sat? Use 3d with Tue + Fri.
    fireEvent.click(within(screen.getByRole("group", { name: "Preferred quality days" })).getByRole("button", { name: "Fri" }));
    fireEvent.click(within(screen.getByTestId("bp-quality-spacing")).getByRole("button", { name: "3d" }));
    expect(screen.getByTestId("bp-spacing-warning")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Start Planning/i }));
    expect(onStart).toHaveBeenCalledTimes(1);
    expect(onStart.mock.calls[0][0]).toContain("Quality: Tue, Fri · min 3 easy days between");
    expect(onStart.mock.calls[0][0]).toContain("Race target: PR (no)");
  });

  it("does not overwrite user edits on late-resolving prefetch and falls back cleanly on error", async () => {
    let resolveDefaults!: (v: PlanBuilderDefaultsResponse) => void;
    vi.spyOn(api, "fetchPlanBuilderDefaults").mockImplementationOnce(
      () => new Promise<PlanBuilderDefaultsResponse>((res) => { resolveDefaults = res; }),
    );
    const onStart = vi.fn();
    const { rerender } = render(
      <BuildPlanDialog open summary={BASE_SUMMARY} onClose={vi.fn()} onStart={onStart} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /^Next$/i }));
    expect(screen.getByText(/Loading defaults from your training history/)).toBeInTheDocument();

    // User picks Mon + Wed and strength=3 before prefetch resolves.
    const runGroup = screen.getByRole("group", { name: "Available run days" });
    fireEvent.click(within(runGroup).getByRole("button", { name: "Mon" }));
    fireEvent.click(within(runGroup).getByRole("button", { name: "Wed" }));
    fireEvent.click(within(screen.getByRole("group", { name: "Strength per week" })).getByRole("button", { name: "3" }));

    resolveDefaults(DEMO_PLAN_DEFAULTS);
    await waitFor(() => expect(screen.getByText(/Prefilled from 10 active running weeks/)).toBeInTheDocument());
    expect(within(screen.getByTestId("bp-run-days")).getByText("2 days/wk")).toBeInTheDocument();
    expect(within(screen.getByRole("group", { name: "Strength per week" })).getByRole("button", { name: "3" })).toHaveAttribute("aria-pressed", "true");
    // Untouched bike and spacing still get prefilled.
    expect(within(screen.getByRole("group", { name: "Bike per week" })).getByRole("button", { name: "1" })).toHaveAttribute("aria-pressed", "true");
    expect(within(screen.getByTestId("bp-quality-spacing")).getByRole("button", { name: "2d" })).toHaveAttribute("aria-pressed", "true");

    // Fetch error -> neutral strip, requires >= 1 run day before submitting.
    vi.spyOn(api, "fetchPlanBuilderDefaults").mockRejectedValueOnce(new Error("offline"));
    rerender(<BuildPlanDialog open={false} summary={BASE_SUMMARY} onClose={vi.fn()} onStart={onStart} />);
    rerender(<BuildPlanDialog open summary={BASE_SUMMARY} onClose={vi.fn()} onStart={onStart} />);
    fireEvent.click(screen.getByRole("button", { name: /^Next$/i }));
    await waitFor(() => expect(screen.getByText(/No recent training log found/)).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: /Start Planning/i }));
    expect(screen.getByRole("alert")).toHaveTextContent("Select at least one available run day.");
    expect(onStart).not.toHaveBeenCalled();
  });

  it("disables Next unplanned goal and auto-selects custom block when all goals are planned or none is set", () => {
    const { rerender } = render(
      <BuildPlanDialog
        open
        summary={{ ...BASE_SUMMARY, all_goals_planned: true, next_unplanned_goal: null }}
        onClose={vi.fn()}
        onStart={vi.fn()}
      />,
    );
    expect(screen.getByRole("radio", { name: /Next unplanned goal/i })).toBeDisabled();
    expect(screen.getByText("All planned")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Something else/i })).toBeChecked();
    expect(screen.getByLabelText(/^Start date/i)).toBeInTheDocument();

    rerender(
      <BuildPlanDialog
        open
        summary={{ ...BASE_SUMMARY, goal_type: "none", all_goals_planned: false, next_unplanned_goal: null, planned_goals: [] }}
        onClose={vi.fn()}
        onStart={vi.fn()}
      />,
    );
    expect(screen.getByRole("radio", { name: /Next unplanned goal/i })).toBeDisabled();
    expect(screen.getByText("No goal set")).toBeInTheDocument();
    expect(screen.getByText("Date range")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Something else/i })).toBeChecked();
  });

  it("validates custom windows, snaps weekend starts, validates tune-up races, and resets on reopen", async () => {
    const onStart = vi.fn();
    const onClose = vi.fn();
    const { rerender } = render(
      <BuildPlanDialog open summary={BASE_SUMMARY} onClose={onClose} onStart={onStart} />,
    );
    fireEvent.click(screen.getByRole("radio", { name: /Something else/i }));

    // Missing dates
    fireEvent.click(screen.getByRole("button", { name: /^Next$/i }));
    expect(screen.getByRole("alert")).toHaveTextContent("Choose both a start date and an end date.");

    const startInput = screen.getByLabelText(/^Start date/i);
    const endInput = screen.getByLabelText(/^End date/i);

    // End-date picker anchors to today initially, then to startDate while staying blank until picked.
    expect(endInput).toHaveAttribute("min", localTodayIso());
    fireEvent.change(startInput, { target: { value: "2027-06-14" } });
    expect(endInput).toHaveAttribute("min", "2027-06-14");
    expect(endInput).toHaveValue("");
    fireEvent.click(screen.getByRole("button", { name: /^Next$/i }));
    expect(screen.getByRole("alert")).toHaveTextContent("Choose both a start date and an end date.");

    // Inverted range (e.g. manually typed despite min)
    fireEvent.change(startInput, { target: { value: "2027-07-20" } });
    expect(endInput).toHaveAttribute("min", "2027-07-20");
    fireEvent.change(endInput, { target: { value: "2027-06-14" } });
    expect(screen.getByRole("alert")).toHaveTextContent("End date must be on or after the start date.");

    // > 52 ISO weeks
    fireEvent.change(startInput, { target: { value: "2027-06-14" } });
    fireEvent.change(endInput, { target: { value: "2028-06-12" } });
    expect(screen.getByRole("alert")).toHaveTextContent("at most 52 weeks (selected: 53 weeks)");

    // Valid partial-final-week bridge block
    fireEvent.change(endInput, { target: { value: "2027-07-20" } });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    const preview = screen.getByTestId("build-plan-window-preview");
    expect(preview).toHaveTextContent("Mon, Jun 14 → Tue, Jul 20, 2027");
    expect(preview).toHaveTextContent("37 days");
    expect(preview).toHaveTextContent("6 weeks");
    expect(preview).toHaveTextContent("W6 is partial (Mon–Tue) — days after Jul 20 stay untouched.");

    // Weekend start snaps to Monday in preview and dispatched payload
    fireEvent.change(startInput, { target: { value: "2027-06-13" } });
    expect(preview).toHaveTextContent("Sun, Jun 13 snaps to Mon, Jun 14 (weekend start).");
    fireEvent.change(screen.getByLabelText(/^Block focus/i), {
      target: { value: "Post-HM recovery and VO2max block before holiday" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^Next$/i }));
    await waitFor(() => expect(screen.getByText(/Prefilled from 10 active running weeks/)).toBeInTheDocument());
    expect(screen.queryByTestId("bp-goal-event")).not.toBeInTheDocument();

    // Add tune-up race, check out-of-window & bad time validation, then submit valid race.
    fireEvent.click(screen.getByRole("button", { name: /Add race/i }));
    fireEvent.change(screen.getByLabelText("Tune-up race 1 name"), { target: { value: "Parkrun 5K" } });
    fireEvent.change(screen.getByLabelText("Tune-up race 1 date"), { target: { value: "2027-08-01" } });
    fireEvent.change(screen.getByLabelText("Tune-up race 1 distance km"), { target: { value: "5" } });
    fireEvent.click(screen.getByRole("button", { name: /Start Planning/i }));
    expect(screen.getByRole("alert")).toHaveTextContent("date must fall within 2027-06-14 to 2027-07-20");

    fireEvent.change(screen.getByLabelText("Tune-up race 1 date"), { target: { value: "2027-07-17" } });
    fireEvent.change(screen.getByLabelText("Tune-up race 1 target time"), { target: { value: "20:99" } });
    fireEvent.click(screen.getByRole("button", { name: /Start Planning/i }));
    expect(screen.getByRole("alert")).toHaveTextContent("MM:SS or H:MM:SS");

    fireEvent.change(screen.getByLabelText("Tune-up race 1 target time"), { target: { value: "20:59" } });
    fireEvent.change(screen.getByLabelText(/Target peak volume/i), { target: { value: "80" } });
    fireEvent.change(screen.getByLabelText(/Travel, constraints/i), { target: { value: "Jul 18 off." } });
    fireEvent.click(screen.getByRole("button", { name: /Start Planning/i }));
    expect(onStart).toHaveBeenCalledWith(
      [
        "Build custom block · 2027-06-14 to 2027-07-20",
        "Focus: Post-HM recovery and VO2max block before holiday",
        "Run: 5/wk (Tue, Wed, Thu, Fri, Sun) · LR: Sun",
        "Quality: Tue, Fri · min 2 easy days between",
        "Strength: 1/wk · Bike: 1/wk · Peak: 80 km/wk",
        "Races: 2027-07-17 Parkrun 5K (5 km, target 20:59, C)",
        "Notes: Jul 18 off.",
      ].join("\n"),
      { skill: "plan-builder:intake", start_date: "2027-06-14", end_date: "2027-07-20" },
    );

    // Backdrop click closes; reopening resets to Step 1 and Next unplanned goal.
    fireEvent.click(screen.getByRole("dialog"));
    expect(onClose).toHaveBeenCalledTimes(1);
    rerender(<BuildPlanDialog open={false} summary={BASE_SUMMARY} onClose={onClose} onStart={onStart} />);
    rerender(<BuildPlanDialog open summary={BASE_SUMMARY} onClose={onClose} onStart={onStart} />);
    expect(screen.getByText("Step 1 of 2")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Next unplanned goal/i })).toBeChecked();
  });

  it("supports Update (mode=overhaul) and Delete (0-LLM preview, custom range & race-event toggle)", async () => {
    const onStart = vi.fn();
    render(<BuildPlanDialog open summary={BASE_SUMMARY} onClose={vi.fn()} onStart={onStart} />);

    // Update active planned block -> Step 2 shows PR=No for Sub-21 5K (21:00 vs 20:45 PR) and Preview Update.
    fireEvent.click(screen.getByRole("radio", { name: /Update an active plan/i }));
    fireEvent.change(screen.getByLabelText(/What should change/i), {
      target: { value: "Rebuild after a missed week." },
    });
    fireEvent.click(screen.getByRole("button", { name: /^Next$/i }));
    await waitFor(() => expect(screen.getByText(/Prefilled from 10 active running weeks/)).toBeInTheDocument());
    expect(within(screen.getByRole("group", { name: "PR target" })).getByRole("button", { name: "No" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    fireEvent.click(screen.getByRole("button", { name: /Preview Update/i }));
    expect(onStart).toHaveBeenLastCalledWith(
      expect.stringContaining("Update plan (overhaul) · Sub-21 5K (Winter 5K)"),
      {
        skill: "plan-builder:intake",
        start_date: localTodayIso(),
        end_date: "2027-02-07",
        mode: "overhaul",
      },
    );
    expect(onStart.mock.calls[0][0]).toContain("Changes: Rebuild after a missed week.");

    // Switch back to Step 1 -> Delete custom date range with delete_events=true.
    fireEvent.click(screen.getByRole("button", { name: "Change" }));
    fireEvent.click(screen.getByRole("radio", { name: /Delete an active plan/i }));
    expect(screen.getByText("Preview first")).toBeInTheDocument();
    expect(screen.getByText(/Marks/i)).toHaveTextContent("Sub-21 5K");
    fireEvent.change(screen.getByLabelText("Planned block to delete"), {
      target: { value: CUSTOM_RANGE_KEY },
    });
    fireEvent.change(screen.getByLabelText(/^Start date/i), { target: { value: "2027-06-14" } });
    fireEvent.change(screen.getByLabelText(/^End date/i), { target: { value: "2027-07-20" } });
    fireEvent.click(screen.getByRole("checkbox", { name: /Also remove TrainingPeaks race events/i }));
    fireEvent.click(screen.getByRole("button", { name: /Preview Deletion/i }));
    expect(onStart).toHaveBeenLastCalledWith(
      "Delete plan · 2027-06-14 to 2027-07-20\nRace events: remove",
      { skill: "plan-builder:delete", start_date: "2027-06-14", end_date: "2027-07-20", delete_events: true },
    );
  });

  it("buildPlanBrief omits empty optional lines and avoids 'goal'/'profile' boilerplate", () => {
    const brief = buildPlanBrief({
      mode: "custom",
      startDate: "2027-06-14",
      endDate: "2027-07-20",
      showGoalEvent: true,
      prefs: {
        ...emptyPreferences(),
        runDays: ["Tue", "Thu", "Sun"],
        longRunDay: "Sun",
        qualitySpacing: 1,
        prTarget: "unsure",
      },
    });
    expect(brief).toBe(
      [
        "Build custom block · 2027-06-14 to 2027-07-20",
        "Run: 3/wk (Tue, Thu, Sun) · LR: Sun",
        "Quality: min 1 easy day between",
        "Strength: 0/wk · Bike: 0/wk",
      ].join("\n"),
    );
    expect(brief.toLowerCase()).not.toContain("goal");
    expect(brief.toLowerCase()).not.toContain("profile");
  });

  it("renders overhaul heading and delete preview card with 2-click confirmation", () => {
    const onApply = vi.fn();
    const overhaulPlan: StagedTrainingPlan = {
      version: 1,
      staged_id: STAGED_ID,
      title: "Sub-21 5K · 1 week",
      mode: "overhaul",
      start_date: "2026-11-30",
      end_date: "2026-12-06",
      totals: { weeks: 1, sessions: 4, create: 2, update: 1, delete: 1, keep: 1 },
      weeks: [week(1)],
    };
    const { rerender } = render(<PlanStagedCard plan={overhaulPlan} status="pending" onApply={onApply} />);
    expect(screen.getByText("Proposed plan update")).toBeInTheDocument();

    const deletePlan: StagedTrainingPlan = {
      version: 1,
      staged_id: "del-123",
      title: "Sub-21 5K",
      mode: "delete",
      start_date: "2027-01-28",
      end_date: "2027-02-07",
      unmarks_goals: ["Sub-21 5K"],
      totals: { weeks: 1, sessions: 0, events: 1, create: 0, update: 0, delete: 2, keep: 0 },
      events: [{ date: "2027-02-07", name: "Winter 5K", action: "keep", priority: "A", summary: "5 km" }],
      weeks: [
        {
          week: 1,
          start: "2027-01-25",
          phase: "",
          run_km: 0,
          tss: 0,
          counts: { create: 0, update: 0, delete: 2, keep: 0 },
          rows: [
            { date: "2027-01-29", day: "Fri", sport: "Run", category: "quality", action: "delete", title: "Threshold 3x2k", distance_km: 10 },
            { date: "2027-01-31", day: "Sun", sport: "Run", category: "easy", action: "delete", title: "Long Run", distance_km: 14 },
          ],
        },
      ],
    };
    rerender(<PlanStagedCard plan={deletePlan} status="pending" onApply={onApply} />);
    expect(screen.getByText("Confirm plan deletion")).toBeInTheDocument();
    expect(screen.getByText(/2 planned workouts to remove · 1 race event kept/)).toBeInTheDocument();
    expect(screen.getByText("to remove")).toBeInTheDocument();
    expect(screen.getByText("Kept")).toBeInTheDocument();
    expect(screen.queryByText("Rest")).not.toBeInTheDocument();

    // First click reveals inline confirm; Cancel aborts; second click triggers onApply.
    fireEvent.click(screen.getByRole("button", { name: /Delete from TrainingPeaks/i }));
    expect(onApply).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("button", { name: /Yes, delete/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Delete from TrainingPeaks/i }));
    fireEvent.click(screen.getByRole("button", { name: "Yes, delete 2 workouts" }));
    expect(onApply).toHaveBeenCalledWith("del-123");

    rerender(<PlanStagedCard plan={deletePlan} status="applied" onApply={onApply} />);
    expect(screen.getByText("Deleted from TrainingPeaks")).toBeInTheDocument();
  });
});
