import { afterEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { DEMO_RACE_PREDICTOR_RESPONSE } from "../../demo/fixtures";
import * as api from "../../shared/api";
import { RacePredictorPanel } from "./RacePredictorPanel";

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
vi.stubGlobal("ResizeObserver", ResizeObserverStub);

describe("RacePredictorPanel", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders active sub-goal prediction, 5 Evidence Categories, target reminder without Riegel, ledger, and refreshes", async () => {
    const fetchSpy = vi
      .spyOn(api, "fetchRacePredictor")
      .mockResolvedValue(DEMO_RACE_PREDICTOR_RESPONSE);
    const refreshedPayload = structuredClone(DEMO_RACE_PREDICTOR_RESPONSE);
    refreshedPayload.cached = false;
    refreshedPayload.data!.projection!.estimate_s = 5140; // 1:25:40
    const refreshSpy = vi
      .spyOn(api, "refreshRacePredictor")
      .mockResolvedValue(refreshedPayload);

    render(
      <RacePredictorPanel
        open={true}
        onClose={vi.fn()}
        onSetGoalInProfile={vi.fn()}
        onBuildPlan={vi.fn()}
        onOpenTrainingPeaks={vi.fn()}
      />,
    );

    expect(await screen.findByText(/Sub-Goal 2 of 2 · Working Towards/i)).toBeInTheDocument();
    expect(screen.getByText("Sub-1:26 Half Marathon")).toBeInTheDocument();
    expect(screen.getAllByText("1:27:12").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/Sub-2:58 Marathon/)).toBeInTheDocument();
    expect(screen.queryByText(/Riegel/i)).not.toBeInTheDocument();
    expect(screen.getByText("Weekly km")).toBeInTheDocument();
    expect(screen.getByText("Consistency")).toBeInTheDocument();
    expect(screen.getByText("Long run")).toBeInTheDocument();
    expect(screen.getByText("Threshold")).toBeInTheDocument();
    expect(screen.getByText("HM pace blocks")).toBeInTheDocument();
    expect(screen.getByText(/Targets derived from Sub-1:26 Half Marathon/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Runs counted \(2 runs\)/i }));
    expect(screen.getByText("HM Blocks 2 x 4.5 km")).toBeInTheDocument();
    expect(fetchSpy).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: /Refresh/i }));
    await waitFor(() => expect(refreshSpy).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("1:25:40")).toBeInTheDocument();
  });

  it("renders Building evidence and the 5 category cards without fabricating a time when locked", async () => {
    const locked = structuredClone(DEMO_RACE_PREDICTOR_RESPONSE);
    locked.status = "insufficient_data";
    locked.data!.status = "insufficient_data";
    locked.data!.projection!.status = "insufficient_data";
    locked.data!.projection!.estimate_s = null;
    locked.data!.projection!.met_count = 1;
    locked.data!.projection!.layoff_days = 15;
    locked.data!.projection!.timeline.forEach((pt) => {
      pt.estimate_s = null;
    });
    vi.spyOn(api, "fetchRacePredictor").mockResolvedValue(locked);

    render(
      <RacePredictorPanel
        open={true}
        onClose={vi.fn()}
        onSetGoalInProfile={vi.fn()}
        onBuildPlan={vi.fn()}
        onOpenTrainingPeaks={vi.fn()}
      />,
    );

    expect(await screen.findByText("Building evidence")).toBeInTheDocument();
    expect(screen.getByText(/1 of 5 categories met/i)).toBeInTheDocument();
    expect(screen.getByText(/15-day layoff/i)).toBeInTheDocument();
    expect(screen.queryByText("1:27:12")).not.toBeInTheDocument();
  });

  it("tells the runner to first set a goal in Profile and then build a plan when no active goal is set", async () => {
    vi.spyOn(api, "fetchRacePredictor").mockResolvedValue({
      status: "no_goal",
      reason: "no_goal",
      tp_connected: true,
      cached: false,
      active_goal: null,
      data: null,
    });
    const onSetGoalInProfile = vi.fn();
    const onBuildPlan = vi.fn();

    render(
      <RacePredictorPanel
        open={true}
        onClose={vi.fn()}
        onSetGoalInProfile={onSetGoalInProfile}
        onBuildPlan={onBuildPlan}
        onOpenTrainingPeaks={vi.fn()}
      />,
    );

    expect(await screen.findByText("No active race goal set")).toBeInTheDocument();
    expect(
      screen.getByText(/First set a race goal \(or sub-goal roadmap\) in your Profile, and then build a training plan/i),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Set Goal in Profile/i }));
    expect(onSetGoalInProfile).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: /^Build Plan$/i }));
    expect(onBuildPlan).toHaveBeenCalledTimes(1);
  });
});
