import { describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { DEMO_AUDIT_DATA, DEMO_AUDIT_MARKDOWN } from "../../demo/fixtures";
import { LazyChartBoundary, lazyWithRetry } from "../../shared/LazyChartBoundary";
import { AuditReport } from "./AuditReport";

vi.mock("./AuditCharts", () => ({
  default: () => <div data-testid="audit-charts" />,
}));

describe("plan audit feature", () => {
  it("renders AuditReport with weekly volume totals and assessment markdown", () => {
    render(
      <AuditReport data={DEMO_AUDIT_DATA} markdown={DEMO_AUDIT_MARKDOWN} />,
    );
    expect(screen.getByText("Plan Audit")).toBeInTheDocument();
    expect(screen.getByText("279.0 km total")).toBeInTheDocument();
    expect(screen.getByText("Assessment")).toBeInTheDocument();
    expect(screen.getByText("Recommendations")).toBeInTheDocument();
  });

  it("uses generic chat sparkles/number pills for normal items and highlights ⚠️/🔴 issues", () => {
    const { unmount } = render(
      <AuditReport data={DEMO_AUDIT_DATA} markdown={DEMO_AUDIT_MARKDOWN} />,
    );
    const sparkles = screen.getAllByTestId("bullet-icon");
    // 2 positive Assessment bullets (depth 0) + Sub goal (0) + 2 sub-bullets (1, 1) + North star (0) + 1 sub-bullet (1)
    expect(sparkles.map((s) => s.dataset.depth)).toEqual([
      "0",
      "0",
      "0",
      "1",
      "1",
      "0",
      "1",
    ]);
    // The ⚠️ Travel & Achilles Watch bullet stands out as an amber issue callout row
    const issue = screen.getByTestId("issue-item");
    expect(issue).toHaveAttribute("data-tone", "amber");
    expect(issue).toHaveTextContent("Travel & Achilles Watch");
    expect(document.querySelector("[data-spacing=relaxed]")).not.toBeNull();
    expect(screen.queryByTestId("status-chip")).not.toBeInTheDocument();
    expect(screen.queryByTestId("recommendation-icon")).not.toBeInTheDocument();
    unmount();

    render(
      <AuditReport
        data={DEMO_AUDIT_DATA}
        markdown={"### Assessment\n- 🟢 Spacing solid\n- 🔴 **Spacing conflict:** < 14 h gap\n\n### Recommendations\n1. Cap tempo\n2. Hold 24 km"}
      />,
    );
    expect(screen.getAllByTestId("bullet-icon")).toHaveLength(1);
    expect(screen.getByTestId("issue-item")).toHaveAttribute("data-tone", "rose");
    expect(screen.getAllByTestId("number-badge").map((n) => n.textContent)).toEqual(["1", "2"]);
    expect(screen.queryByTestId("status-chip")).not.toBeInTheDocument();
    expect(screen.queryByTestId("recommendation-icon")).not.toBeInTheDocument();
  });
});

describe("AuditCharts calendar", () => {
  it("renders a week × weekday calendar with session cards, week totals, and factual % vs prior (no synthetic targets)", async () => {
    const { default: AuditCharts } =
      await vi.importActual<typeof import("./AuditCharts")>("./AuditCharts");
    render(<AuditCharts weeks={DEMO_AUDIT_DATA.weeks} today="2026-11-06" />);

    for (const d of ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]) {
      expect(screen.getByRole("columnheader", { name: d })).toBeInTheDocument();
    }
    // <= 4 weeks: no pager buttons, one header row + 4 week rows
    expect(screen.queryByTestId("agenda-pager")).not.toBeInTheDocument();
    expect(screen.getAllByRole("row")).toHaveLength(
      DEMO_AUDIT_DATA.weeks.length + 1,
    );

    expect(screen.getByText("Progressive Long Run 24 km")).toBeInTheDocument();
    expect(screen.getAllByText("Rest").length).toBeGreaterThan(0);
    expect(screen.getByText("73.5 km")).toBeInTheDocument();
    expect(screen.getByText("TSS 472")).toBeInTheDocument();
    // Factual week-over-week change (% vs prior), never synthetic Target X km ticks or captions.
    const vsPriors = screen.getAllByTestId("vs-prior");
    expect(vsPriors.map((v) => v.textContent)).toEqual([
      "+5% vs prior",
      "-3% vs prior",
      "+6% vs prior",
      "-24% vs prior",
    ]);
    expect(screen.queryByTestId("volume-target")).not.toBeInTheDocument();
    expect(screen.queryByTestId("volume-tick")).not.toBeInTheDocument();
    expect(screen.queryByTestId("volume-caption")).not.toBeInTheDocument();
    expect(screen.queryByText("Weekly km target")).not.toBeInTheDocument();
    expect(screen.getAllByText("LR")).toHaveLength(DEMO_AUDIT_DATA.weeks.length);

    // Today (Fri Nov 6) is highlighted and holds the planned strength session
    const todayCell = document.querySelector('[data-today="true"]') as HTMLElement;
    expect(todayCell).not.toBeNull();
    expect(
      within(todayCell).getByText("Heavy Calf + Single-leg RDL"),
    ).toBeInTheDocument();

    // Long-run lines and calendar notes are no longer rendered as text
    expect(screen.queryByText(/🏃/)).not.toBeInTheDocument();
    expect(screen.queryByText(/📝/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Lisbon work trip/)).not.toBeInTheDocument();
  });

  it("pages by 4 weeks with Previous/Next arrows when auditing more than 4 weeks", async () => {
    const { default: AuditCharts } =
      await vi.importActual<typeof import("./AuditCharts")>("./AuditCharts");
    const tenWeeks = Array.from({ length: 10 }, (_, i) => {
      const start = new Date(Date.UTC(2026, 10, 30 + i * 7)).toISOString().slice(0, 10);
      return {
        ...DEMO_AUDIT_DATA.weeks[0],
        week: start,
        date_range: `Week ${i + 1}`,
        km: 50 + i * 2,
        vs_prior_pct: i === 0 ? null : 4,
        sessions: [
          {
            date: start,
            sport: "Run",
            title: `Block Run W${i + 1}`,
            category: "easy" as const,
            km: 10,
            minutes: 50,
            tss: 55,
            completed: false,
          },
        ],
      };
    });

    render(<AuditCharts weeks={tenWeeks} today="2026-11-13" />);

    expect(screen.getByTestId("agenda-pager")).toBeInTheDocument();
    expect(screen.getByText("Weeks 1–4 of 10")).toBeInTheDocument();
    expect(screen.getAllByRole("row")).toHaveLength(5); // 1 header + 4 week rows
    expect(screen.getByText("Block Run W1")).toBeInTheDocument();
    expect(screen.getByText("Block Run W4")).toBeInTheDocument();
    expect(screen.queryByText("Block Run W5")).not.toBeInTheDocument();
    // Week 1 has null vs_prior_pct -> only Weeks 2-4 render % vs prior on page 1
    expect(screen.getAllByTestId("vs-prior")).toHaveLength(3);

    const prev = screen.getByRole("button", { name: "Previous 4 weeks" });
    const next = screen.getByRole("button", { name: "Next 4 weeks" });
    expect(prev).toBeDisabled();
    expect(next).not.toBeDisabled();

    fireEvent.click(next);
    expect(screen.getByText("Weeks 5–8 of 10")).toBeInTheDocument();
    expect(screen.getAllByRole("row")).toHaveLength(5);
    expect(screen.getByText("Block Run W5")).toBeInTheDocument();
    expect(screen.getByText("Block Run W8")).toBeInTheDocument();

    fireEvent.click(next);
    expect(screen.getByText("Weeks 9–10 of 10")).toBeInTheDocument();
    expect(screen.getAllByRole("row")).toHaveLength(3); // 1 header + 2 remaining week rows
    expect(screen.getByText("Block Run W9")).toBeInTheDocument();
    expect(screen.getByText("Block Run W10")).toBeInTheDocument();
    expect(next).toBeDisabled();

    fireEvent.click(prev);
    expect(screen.getByText("Weeks 5–8 of 10")).toBeInTheDocument();
  });

  it("renders full session breakdown in the hover popover across run and strength sessions", async () => {
    const { default: AuditCharts } =
      await vi.importActual<typeof import("./AuditCharts")>("./AuditCharts");

    render(<AuditCharts weeks={DEMO_AUDIT_DATA.weeks} today="2026-11-06" />);
    expect(screen.queryByTestId("session-hover-popover")).not.toBeInTheDocument();

    const intervalCard = screen.getByText("12 km w/ 6×1 km @ 3:46/km");
    fireEvent.mouseOver(intervalCard);

    const popover = await screen.findByTestId("session-hover-popover");
    expect(popover).toHaveTextContent("12 km w/ 6×1 km @ 3:46/km");
    expect(popover).toHaveTextContent("Completed");
    expect(popover).toHaveTextContent("12 km · 56 min · TSS 88");
    expect(popover).toHaveTextContent(
      '15\' WU · 4× (20" @ 3:55–4:15/km / 40" jog) · 6× (1 km @ 3:44–3:48/km / 90" jog) · 10\' CD',
    );
    expect(popover).toHaveTextContent("Hard but even reps; jog the recoveries.");

    // Pressing Escape dismisses the hover popover; hovering a Strength card shows its description & load.
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByTestId("session-hover-popover")).not.toBeInTheDocument();

    const strengthCard = screen.getByText("Heavy Calf + Single-leg RDL");
    fireEvent.mouseOver(strengthCard);
    const scPopover = await screen.findByTestId("session-hover-popover");
    expect(scPopover).toHaveTextContent("Single-leg RDL 3x8/leg");
    expect(scPopover).toHaveTextContent("Heavy seated soleus raise 4x8/leg");
    expect(scPopover).toHaveTextContent("RPE 7-8 (2-3 RIR) · rest 2'");
  });

  it("omits out-of-window weekday columns for a single partial week", async () => {
    const { default: AuditCharts } =
      await vi.importActual<typeof import("./AuditCharts")>("./AuditCharts");

    render(
      <AuditCharts
        weeks={[
          {
            week: "2026-12-07",
            date_range: "Dec 07 - Dec 13, 2026",
            km: 35,
            tss: 270,
            easy: 3,
            quality: 1,
            bike: 0,
            strength: 0,
            notes: [],
            sessions: [
              { date: "2026-12-10", sport: "Run", title: "Easy Run 6 km", category: "easy", km: 6, minutes: 36, tss: 40, completed: false },
              { date: "2026-12-11", sport: "Run", title: "Threshold 2x2km", category: "quality", km: 9, minutes: 50, tss: 70, completed: false },
              { date: "2026-12-12", sport: "Run", title: "6k Easy Run", category: "easy", km: 6, minutes: 36, tss: 40, completed: false },
              { date: "2026-12-13", sport: "Run", title: "Long Run 14 km", category: "easy", km: 14, minutes: 85, tss: 120, completed: false },
            ],
          },
        ]}
        window={{ start: "2026-12-10", end: "2026-12-13" }}
        today="2026-12-09"
      />,
    );

    expect(screen.getByRole("heading", { name: "Schedule" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "From" })).toBeInTheDocument();
    for (const d of ["Thu", "Fri", "Sat", "Sun"]) {
      expect(screen.getByRole("columnheader", { name: d })).toBeInTheDocument();
    }
    for (const d of ["Mon", "Tue", "Wed"]) {
      expect(screen.queryByRole("columnheader", { name: d })).not.toBeInTheDocument();
    }
    expect(screen.getByRole("rowheader", { name: "Dec 10" })).toBeInTheDocument();
    expect(screen.queryByText("Rest")).not.toBeInTheDocument();
    expect(document.querySelector('[data-today="true"]')).toBeNull();
  });

  it("leaves out-of-window leading cells blank (not Rest) on multi-week partial windows", async () => {
    const { default: AuditCharts } =
      await vi.importActual<typeof import("./AuditCharts")>("./AuditCharts");

    render(
      <AuditCharts
        weeks={[
          {
            week: "2026-12-07",
            date_range: "Dec 07 - Dec 13, 2026",
            km: 6,
            tss: 40,
            easy: 1,
            quality: 0,
            bike: 0,
            strength: 0,
            notes: [],
            sessions: [
              { date: "2026-12-10", sport: "Run", title: "Easy Run 6 km", category: "easy", km: 6, minutes: 36, tss: 40, completed: false },
            ],
          },
          {
            week: "2026-12-14",
            date_range: "Dec 14 - Dec 20, 2026",
            km: 10,
            tss: 65,
            easy: 1,
            quality: 0,
            bike: 0,
            strength: 0,
            notes: [],
            sessions: [
              { date: "2026-12-15", sport: "Run", title: "Easy Run 10 km", category: "easy", km: 10, minutes: 58, tss: 65, completed: false },
            ],
          },
        ]}
        window={{ start: "2026-12-10", end: "2026-12-20" }}
        today="2026-12-09"
      />,
    );

    expect(screen.getByRole("heading", { name: "Weekly Schedule" })).toBeInTheDocument();
    for (const d of ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]) {
      expect(screen.getByRole("columnheader", { name: d })).toBeInTheDocument();
    }
    expect(screen.getByRole("rowheader", { name: "Dec 10" })).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "Dec 14" })).toBeInTheDocument();
    const outside = Array.from(document.querySelectorAll('[data-outside-window="true"]'));
    expect(outside).toHaveLength(3);
    for (const cell of outside) {
      expect(cell).toHaveTextContent("");
    }
    expect(document.querySelector('[data-today="true"]')).toBeNull();
  });

  it("isolates stale dynamic-import 404 errors inside LazyChartBoundary without white-screening surrounding report UI", async () => {
    const errSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    let shouldFail = true;
    const StaleChunk = lazyWithRetry(async () => {
      if (shouldFail) {
        throw new TypeError(
          "Failed to fetch dynamically imported module: https://running-coach-web.run.app/assets/CheckinCharts-stale.js",
        );
      }
      return { default: () => <div data-testid="recovered-chart">Chart Loaded</div> };
    }, 5);

    render(
      <div>
        <h2>Coaching Analysis</h2>
        <LazyChartBoundary fallback={<div>Loading…</div>}>
          <StaleChunk />
        </LazyChartBoundary>
      </div>,
    );

    expect(await screen.findByTestId("lazy-chart-fallback")).toBeInTheDocument();
    expect(screen.getByText("Coaching Analysis")).toBeInTheDocument();
    expect(
      screen.getByText(/App updated in the background — reload to load interactive charts/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Reload page/i })).toBeInTheDocument();

    // Clicking Retry re-invokes the dynamic importer once connectivity / asset resolves
    shouldFail = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByTestId("recovered-chart")).toBeInTheDocument());

    errSpy.mockRestore();
    warnSpy.mockRestore();
  });
});
