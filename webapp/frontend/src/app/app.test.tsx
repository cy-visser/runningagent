import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { App } from "./App";
import {
  ALL_GOALS_PLANNED_SUBTITLE,
  BUILD_PLAN_ACTION,
  BUILD_PLAN_PROMPT,
  BUILD_PLAN_SUBTITLE,
  Dashboard,
  auditPlanAction,
} from "./Dashboard";
import {
  DEMO_ME_ONBOARDING,
  DEMO_ME_READY,
  DEMO_PLAN,
  DEMO_RACE_PREDICTOR_RESPONSE,
  DEMO_WORKOUT_DATA,
  DEMO_YEAR_REVIEW_RESPONSE,
} from "../test/fixtures";
import * as api from "../shared/api";
import { ApiError, fetchMe, onSessionExpired, parseSseFrame } from "../shared/api";
import type { AppliedTrainingPlan, QuickAction, StagedTrainingPlan } from "../shared/types";

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

describe("app shell & conversation lifecycle", () => {
  beforeEach(() => {
    Element.prototype.scrollIntoView = vi.fn();
    vi.stubGlobal("ResizeObserver", ResizeObserverStub);
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    onSessionExpired(null);
  });

  it("handles SSE parsing, 401 session expiry, dashboard onboarding/ready states, and full conversation lifecycle", async () => {
    // 1. SSE frame parsing & keepalive comments
    expect(parseSseFrame(": keepalive")).toBeNull();
    expect(
      parseSseFrame(
        'event: tool\ndata: {"name":"fetch_checkin_data","label":"Pulling data","state":"start"}',
      ),
    ).toEqual({
      event: "tool",
      data: {
        name: "fetch_checkin_data",
        label: "Pulling data",
        state: "start",
      },
    });

    // 2. X-Requested-With header & 401 session-expired listener
    const expiredSpy = vi.fn();
    onSessionExpired(expiredSpy);
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ detail: "IAP expired" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await expect(fetchMe()).rejects.toBeInstanceOf(ApiError);
    expect(expiredSpy).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/me",
      expect.objectContaining({
        headers: expect.objectContaining({
          "X-Requested-With": "XMLHttpRequest",
        }),
      }),
    );
    onSessionExpired(null);
    fetchMock.mockRestore();

    // 3. Dashboard onboarding state
    const { unmount: unmountOnboarding } = render(
      <Dashboard
        me={DEMO_ME_ONBOARDING}
        messages={[]}
        streaming={false}
        onSendPrompt={vi.fn()}
        onViewProfile={vi.fn()}
        onOpenTrainingPeaks={vi.fn()}
      />,
    );
    expect(screen.getByText("Onboarding")).toBeInTheDocument();
    expect(
      screen.getByText(/Start Onboarding — Connect TrainingPeaks/i),
    ).toBeInTheDocument();
    unmountOnboarding();

    // 4. App ready state & conversation lifecycle across quick actions, follow-ups, and New conversation
    vi.spyOn(api, "fetchMe").mockResolvedValue(DEMO_ME_READY);
    const fetchRacePredictorSpy = vi
      .spyOn(api, "fetchRacePredictor")
      .mockResolvedValue(DEMO_RACE_PREDICTOR_RESPONSE);

    let sessionCounter = 0;
    const createNewSessionSpy = vi
      .spyOn(api, "createNewSession")
      .mockImplementation(async () => ({
        session_id: `fresh-${++sessionCounter}`,
        messages: [],
      }));

    let chatCounter = 0;
    const streamChatSpy = vi
      .spyOn(api, "streamChat")
      .mockImplementation(async (params, handlers) => {
        const sid = params.sessionId ?? `sess-${++chatCounter}`;
        handlers.onSession?.(sid);
        handlers.onMessage?.({ text: `Reply ${sid}`, kind: "chat" });
        handlers.onDone?.(sid);
      });

    render(<App />);
    await waitFor(() =>
      expect(screen.getByText("Check-In Report")).toBeInTheDocument(),
    );
    expect(screen.getByText("Race Predictor")).toBeInTheDocument();
    expect(screen.getByText("Analyze Today's Run")).toBeInTheDocument();
    expect(screen.getByText("Trend Analysis")).toBeInTheDocument();
    expect(
      screen.getByText(/Last 6 months · progress, load capacity, pacing/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(auditPlanAction(DEMO_ME_READY.summary).title),
    ).toBeInTheDocument();
    // 6 equal cards: Race Predictor, Analyze, Check-In, Trend, Audit Plan, Build Plan (no Profile card).
    const grid = screen.getByRole("region", { name: "Quick actions" });
    expect(within(grid).getAllByRole("button")).toHaveLength(6);
    expect(within(grid).getByText("Race Predictor")).toBeInTheDocument();
    expect(within(grid).queryByText("Profile")).not.toBeInTheDocument();
    expect(within(grid).getByText(/^Audit Plan – /)).toBeInTheDocument();
    expect(within(grid).getByText("Build Plan")).toBeInTheDocument();
    expect(within(grid).getByText(BUILD_PLAN_SUBTITLE)).toBeInTheDocument();
    expect(screen.queryByText(/Audit Schedule/)).not.toBeInTheDocument();
    expect(grid.querySelector(".bg-sunset")).toBeNull();

    // Clicking Check-In starts a new conversation (sessionId: null -> sess-1)
    fireEvent.click(screen.getByText("Check-In Report"));
    await waitFor(() =>
      expect(screen.getByText("Reply sess-1")).toBeInTheDocument(),
    );
    expect(streamChatSpy).toHaveBeenLastCalledWith(
      {
        message: "Checking in",
        sessionId: null,
        action: { skill: "check-in-report" },
      },
      expect.any(Object),
    );

    // Typing a follow-up in the composer reuses sess-1
    const textarea = screen.getByPlaceholderText(
      /Ask your running coach anything/i,
    );
    fireEvent.change(textarea, { target: { value: "What about Tuesday?" } });
    fireEvent.submit(textarea.closest("form")!);
    await waitFor(() =>
      expect(screen.getByText("What about Tuesday?")).toBeInTheDocument(),
    );
    expect(streamChatSpy).toHaveBeenLastCalledWith(
      { message: "What about Tuesday?", sessionId: "sess-1" },
      expect.any(Object),
    );

    // Clicking another quick-action button clears the feed, clears any typed draft, and starts a fresh session (sessionId: null -> sess-2)
    fireEvent.change(textarea, { target: { value: "unsent draft" } });
    fireEvent.click(screen.getByText("Analyze Today's Run"));
    await waitFor(() =>
      expect(screen.getByText("Reply sess-2")).toBeInTheDocument(),
    );
    expect(streamChatSpy).toHaveBeenLastCalledWith(
      {
        message: "Analyze today's run",
        sessionId: null,
        action: { skill: "workout-analysis", date_str: "today", sport: "run" },
      },
      expect.any(Object),
    );
    expect(screen.queryByText("What about Tuesday?")).not.toBeInTheDocument();
    expect(textarea).toHaveValue("");

    // Clicking "New conversation" creates a new session immediately via /api/session/new (fresh-1),
    // clears the feed and the typed draft, and the button stays visible
    fireEvent.change(textarea, { target: { value: "another unsent draft" } });
    fireEvent.click(screen.getByText("New conversation"));
    await waitFor(() => expect(createNewSessionSpy).toHaveBeenCalledTimes(1));
    expect(screen.queryByText("Reply sess-2")).not.toBeInTheDocument();
    expect(textarea).toHaveValue("");
    await waitFor(() =>
      expect(screen.getByText("New conversation").closest("button")).toBeEnabled(),
    );

    // Clicking it again on the already-fresh session only clears the draft — no duplicate session
    fireEvent.change(textarea, { target: { value: "draft on fresh session" } });
    fireEvent.click(screen.getByText("New conversation"));
    expect(textarea).toHaveValue("");
    expect(createNewSessionSpy).toHaveBeenCalledTimes(1);

    // Clicking a quick-action button on the already-empty feed uses fresh-1 without creating a duplicate session
    fireEvent.click(screen.getByText("Trend Analysis"));
    await waitFor(() =>
      expect(screen.getByText("Reply fresh-1")).toBeInTheDocument(),
    );
    expect(streamChatSpy).toHaveBeenLastCalledWith(
      {
        message: "Trend analysis for the past 6 months",
        sessionId: "fresh-1",
        action: { skill: "trend-analysis", weeks: 26 },
      },
      expect.any(Object),
    );

    // Follow-up message continues fresh-1
    fireEvent.change(textarea, { target: { value: "And my easy pace?" } });
    fireEvent.submit(textarea.closest("form")!);
    await waitFor(() =>
      expect(screen.getByText("And my easy pace?")).toBeInTheDocument(),
    );
    expect(streamChatSpy).toHaveBeenLastCalledWith(
      { message: "And my easy pace?", sessionId: "fresh-1" },
      expect.any(Object),
    );

    // Clicking Race Predictor opens the slide-over panel without clearing the active chat feed.
    fireEvent.click(within(grid).getByText("Race Predictor"));
    expect(await screen.findByRole("dialog", { name: "Race Predictor" })).toBeInTheDocument();
    expect(fetchRacePredictorSpy).toHaveBeenCalledTimes(1);
    expect((await screen.findAllByText("1:27:12")).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("And my easy pace?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Close race predictor" }));

    // Clicking the subtle Annual Review icon in the top bar opens the modal without clearing the chat feed,
    // and no extra dashboard card was added to the Quick actions grid.
    const fetchYearReviewSpy = vi
      .spyOn(api, "fetchYearReview")
      .mockResolvedValue(DEMO_YEAR_REVIEW_RESPONSE);
    fireEvent.click(screen.getByRole("button", { name: "Annual Review" }));
    expect(await screen.findByRole("dialog", { name: "Annual Review" })).toBeInTheDocument();
    expect(fetchYearReviewSpy).toHaveBeenCalledTimes(1);
    expect((await screen.findAllByText("2,486 km")).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("And my easy pace?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Close annual review" }));

    // The top-left title goes home: scrolls to the top and focuses the coaching hub heading,
    // keeping the conversation.
    const scrollSpy = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
    fireEvent.click(screen.getByRole("button", { name: /go to coaching hub/i }));
    expect(scrollSpy).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });
    expect(document.activeElement).toBe(document.getElementById("coaching-hub"));
    expect(screen.getByText("And my easy pace?")).toBeInTheDocument();
  });
});

describe("auditPlanAction", () => {
  // Friday 2026-11-06 (local) -> Monday 2026-11-02; 8-week cap ends Sunday 2026-12-27.
  const now = new Date(2026, 10, 6, 12);
  const summary = (active_date: string | null, active_goal = "Sub-1:26 Half Marathon") => ({
    ...DEMO_ME_READY.summary!,
    active_goal,
    active_date,
  });

  it("falls back to the current-week audit without an upcoming race", () => {
    for (const s of [null, summary(null), summary("TBD"), summary("2026-11-05")]) {
      const action = auditPlanAction(s, now);
      expect(action.title).toBe("Audit Plan – Current Week");
      expect(action.prompt).toBe("Audit my plan for this week");
      expect(action.action).toEqual({ skill: "plan-audit" });
    }
  });

  it("audits from Monday of the current week until race day within 4 weeks", () => {
    const action = auditPlanAction(summary("2026-11-22"), now);
    expect(action.title).toBe("Audit Plan – Until Race Day");
    expect(action.action).toEqual({
      skill: "plan-audit",
      start_date: "2026-11-02",
      end_date: "2026-11-22",
    });
    // Dates travel as structured arguments, never as instructions for the LLM.
    expect(action.prompt).not.toContain("start_date=");
    expect(action.prompt).toContain("Sub-1:26 Half Marathon");
    expect(action.subtitle).toContain("Sub-1:26 Half Marathon");

    // Race today and race exactly on the cap boundary are both uncapped.
    expect(auditPlanAction(summary("2026-11-06"), now).action).toMatchObject({
      end_date: "2026-11-06",
    });
    expect(auditPlanAction(summary("2026-11-29"), now).title).toBe(
      "Audit Plan – Until Race Day",
    );
  });

  it("caps the window at 4 weeks for unplanned distant races", () => {
    const action = auditPlanAction(summary("2027-03-14"), now);
    expect(action.title).toBe("Audit Plan – Next 4 Weeks");
    expect(action.action).toEqual({
      skill: "plan-audit",
      start_date: "2026-11-02",
      end_date: "2026-11-29",
    });
    expect(action.prompt).toContain("race on 2027-03-14");
  });

  it("audits the full planned block (up to 24 weeks) without LLM routing when active_goal_planned is true", () => {
    const planned5k = {
      ...summary("2027-02-07", "Sub-21 5K"),
      active_goal_planned: true,
      active_start_date: "2026-11-30",
    };

    // Before block start (Fri Nov 6): starts on block start date (2026-11-30) through race day (2027-02-07, 10 weeks)
    const preBlock = auditPlanAction(planned5k, now);
    expect(preBlock.title).toBe("Audit Plan – Current Block");
    expect(preBlock.action).toEqual({
      skill: "plan-audit",
      start_date: "2026-11-30",
      end_date: "2027-02-07",
    });

    // Mid-block (Thu Dec 10 -> Monday Dec 7): audits remaining weeks of the block from current Monday to race day
    const midBlock = auditPlanAction(planned5k, new Date(2026, 11, 10, 12));
    expect(midBlock.title).toBe("Audit Plan – Current Block");
    expect(midBlock.action).toEqual({
      skill: "plan-audit",
      start_date: "2026-12-07",
      end_date: "2027-02-07",
    });

    // Distant race > 24 weeks away still caps at 4 weeks even if marked planned
    const farPlanned = {
      ...summary("2028-04-23", "Sub-3:20 Marathon"),
      active_goal_planned: true,
      active_start_date: "2027-11-01",
    };
    expect(auditPlanAction(farPlanned, now).title).toBe("Audit Plan – Next 4 Weeks");
  });
});

describe("plan builder: Build Plan card and week-by-week apply loop", () => {
  beforeEach(() => {
    Element.prototype.scrollIntoView = vi.fn();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("defines the block in chat first, stages it on agreement, applies it per week, stops on a failed week and resumes", async () => {
    const plan: StagedTrainingPlan = {
      ...DEMO_PLAN,
      title: "Sub-1:26 Half Marathon · 6 weeks",
      totals: { ...DEMO_PLAN.totals, weeks: 6 },
      weeks: DEMO_PLAN.weeks.slice(0, 6),
    };
    const weeksDone: number[] = [];
    let failWeek3 = true;
    const gate: { release?: () => void } = {};
    const actions: Array<{ action?: QuickAction; sessionId?: string | null; message: string }> = [];

    vi.spyOn(api, "fetchMe").mockResolvedValue(DEMO_ME_READY);
    vi.spyOn(api, "streamChat").mockImplementation(async (params, handlers) => {
      const sid = params.sessionId ?? "plan-sess";
      actions.push({ action: params.action, sessionId: params.sessionId, message: params.message });
      handlers.onSession?.(sid);
      const a = params.action;
      if (a?.skill === "plan-builder:intake") {
        handlers.onMessage?.({ text: "Let's shape your next block: 16 weeks, peak 60 km. How many days can you run?", kind: "chat" });
      } else if (!a && /build it/i.test(params.message)) {
        handlers.onTool?.({ name: "stage_training_plan", label: "Building your plan", state: "done" });
        handlers.onPlanStaged?.(plan);
        handlers.onMessage?.({ text: "📋 6-week plan staged", kind: "chat" });
      } else if (a?.skill === "plan-builder:apply") {
        if (a.week === 1) await new Promise<void>((r) => (gate.release = r));
        const failed = a.week === 3 && failWeek3;
        if (failed) failWeek3 = false;
        else weeksDone.push(a.week);
        const state: AppliedTrainingPlan = {
          staged_id: plan.staged_id, total_weeks: 6, weeks_done: [...weeksDone], created: 0, updated: 0,
          deleted: 0, failed: failed ? 1 : 0, failed_weeks: failed ? [3] : [], done: weeksDone.length === 6,
        };
        handlers.onPlanApplied?.(state);
        if (state.done) handlers.onMessage?.({ text: "✅ TrainingPeaks updated: 6 weeks", kind: "chat" });
      }
      handlers.onDone?.(sid);
    });

    render(<App />);
    await waitFor(() => expect(screen.getByText("Build Plan")).toBeInTheDocument());
    // Build Plan: a plain chat turn (no quick action); the coach proposes the block, nothing is staged.
    fireEvent.click(screen.getByText("Build Plan"));
    await waitFor(() => expect(screen.getByText(/Let's shape your next block/)).toBeInTheDocument());
    expect(actions[0]).toEqual({ action: BUILD_PLAN_ACTION, sessionId: null, message: BUILD_PLAN_PROMPT });
    expect(screen.getByText(BUILD_PLAN_PROMPT)).toBeInTheDocument(); // the runner's bubble
    expect(screen.queryByText("Proposed training plan")).not.toBeInTheDocument();

    // The runner agrees in chat (same session) -> the coach stages the plan.
    const textarea = screen.getByPlaceholderText(/Ask your running coach anything/i);
    fireEvent.change(textarea, { target: { value: "4 days, long run Sunday. Looks good, build it" } });
    fireEvent.submit(textarea.closest("form")!);
    await waitFor(() => expect(screen.getByText("Proposed training plan")).toBeInTheDocument());
    expect(actions[1]).toMatchObject({ action: undefined, sessionId: "plan-sess" });
    expect(screen.getByText("Weeks 1–4 of 6")).toBeInTheDocument();
    // "AI Running Coach" labels = top bar + one per assistant bubble.
    const coachBubbles = () => screen.getAllByText("AI Running Coach").length;
    const oneBubble = coachBubbles();

    // Apply: one user bubble, then silent per-week turns with live progress.
    fireEvent.click(screen.getByRole("button", { name: /Apply to TrainingPeaks/ }));
    await waitFor(() => expect(gate.release).toBeDefined());
    expect(screen.getByText("Applying week 1 of 6…")).toBeInTheDocument();
    expect(screen.getAllByText("Apply plan to TrainingPeaks")).toHaveLength(1);
    expect(coachBubbles()).toBe(oneBubble); // no empty assistant bubble for silent turns
    // The hub stays locked for the whole loop.
    expect(screen.getByText("Check-In Report").closest("button")).toBeDisabled();
    gate.release!();

    // Week 3 fails -> the loop stops and the card offers Resume.
    await waitFor(() => expect(screen.getByRole("button", { name: /Resume/ })).toBeInTheDocument());
    expect(actions.slice(2).map((c) => c.action)).toEqual([1, 2, 3].map((week) => ({
      skill: "plan-builder:apply", staged_id: plan.staged_id, week,
    })));
    expect(actions.slice(1).every((c) => c.sessionId === "plan-sess")).toBe(true);
    expect(screen.getByText(/2 of 6 weeks applied · failed: W3/)).toBeInTheDocument();
    expect(screen.queryByText(/Apply plan week/)).not.toBeInTheDocument();
    expect(coachBubbles()).toBe(oneBubble);
    expect(screen.getByText("Check-In Report").closest("button")).toBeEnabled();

    // Resume re-runs the loop for the remaining weeks (3..6); the last week's reply is the only new bubble.
    fireEvent.click(screen.getByRole("button", { name: /Resume/ }));
    await waitFor(() => expect(screen.getByText("Applied to TrainingPeaks")).toBeInTheDocument());
    expect(actions.slice(5).map((c) => (c.action as { week: number }).week)).toEqual([3, 4, 5, 6]);
    expect(screen.getByText("Resume applying plan to TrainingPeaks")).toBeInTheDocument();
    expect(screen.getByText(/TrainingPeaks updated: 6 weeks/)).toBeInTheDocument();
    expect(coachBubbles()).toBe(oneBubble + 1);
  });

  it("Build Plan starts a new conversation with the intake action, with or without a goal", () => {
    for (const summary of [DEMO_ME_READY.summary, { ...DEMO_ME_READY.summary!, active_goal: null, active_date: null }]) {
      const onViewProfile = vi.fn();
      const onSendPrompt = vi.fn();
      render(
        <Dashboard
          me={{ ...DEMO_ME_READY, summary }}
          messages={[]}
          streaming={false}
          onSendPrompt={onSendPrompt}
          onViewProfile={onViewProfile}
          onOpenTrainingPeaks={vi.fn()}
        />,
      );
      expect(screen.getByText(BUILD_PLAN_SUBTITLE)).toBeInTheDocument();
      fireEvent.click(screen.getByText("Build Plan"));
      expect(onSendPrompt).toHaveBeenCalledWith(BUILD_PLAN_PROMPT, true, BUILD_PLAN_ACTION);
      expect(onViewProfile).not.toHaveBeenCalled();
      cleanup();
    }
  });

  it("Build Plan is disabled with 'All goals are planned' when every upcoming goal is planned", () => {
    const onSendPrompt = vi.fn();
    render(
      <Dashboard
        me={{ ...DEMO_ME_READY, summary: { ...DEMO_ME_READY.summary!, all_goals_planned: true } }}
        messages={[]}
        streaming={false}
        onSendPrompt={onSendPrompt}
        onViewProfile={vi.fn()}
        onOpenTrainingPeaks={vi.fn()}
      />,
    );
    expect(screen.getByText(ALL_GOALS_PLANNED_SUBTITLE)).toBeInTheDocument();
    expect(screen.queryByText(BUILD_PLAN_SUBTITLE)).not.toBeInTheDocument();
    expect(screen.getByText("Build Plan").closest("button")).toBeDisabled();
    fireEvent.click(screen.getByText("Build Plan"));
    expect(onSendPrompt).not.toHaveBeenCalled();
  });

  it("parses SSE usage events and renders the Token stats hover tooltip with per-call breakdown", async () => {
    vi.spyOn(api, "fetchMe").mockResolvedValue(DEMO_ME_READY);
    vi.spyOn(api, "fetchRacePredictor").mockResolvedValue(DEMO_RACE_PREDICTOR_RESPONSE);

    const sseBody = [
      'event: session\ndata: {"session_id":"sess-usage-1"}\n\n',
      'event: message\ndata: {"text":"### Assessment\\nSchedule looks solid.","kind":"audit"}\n\n',
      'event: usage\ndata: {"input_tokens":11409,"cached_tokens":4284,"output_tokens":445,"calls":2,"steps":[{"input_tokens":4859,"cached_tokens":0,"output_tokens":76},{"input_tokens":6550,"cached_tokens":4284,"output_tokens":369,"model":"gemini-4-hydrogen"}]}\n\n',
      'event: done\ndata: {"session_id":"sess-usage-1"}\n\n',
    ].join("");

    const encoder = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode(sseBody));
        controller.close();
      },
    });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(stream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }),
    );

    render(<App />);
    await waitFor(() => expect(screen.getByText("Check-In Report")).toBeInTheDocument());
    fireEvent.click(screen.getByText(/^Audit Plan – /));

    await waitFor(() => expect(screen.getByText("Tokens")).toBeInTheDocument());
    const tooltip = screen.getByRole("tooltip", { hidden: true });
    expect(tooltip).toHaveTextContent("Call 1: 4,859 in · 0 cached · 76 out");
    expect(tooltip).toHaveTextContent("Call 2 (gemini-4-hydrogen): 6,550 in · 4,284 cached · 369 out");
    expect(tooltip).toHaveTextContent("Total: 11,409 in · 4,284 cached · 445 out");
  });

  it("renders the Weekly Schedule calendar with hover breakdowns on SSE schedule events alongside staged changes", async () => {
    vi.spyOn(api, "fetchMe").mockResolvedValue(DEMO_ME_READY);
    vi.spyOn(api, "fetchRacePredictor").mockResolvedValue(DEMO_RACE_PREDICTOR_RESPONSE);

    const schedulePayload = {
      version: 1,
      window: { start: "2026-12-07", end: "2026-12-13" },
      weeks: [
        {
          week: "2026-12-07",
          date_range: "Dec 07 - Dec 13, 2026",
          km: 42.2,
          tss: 268,
          easy: 3,
          quality: 1,
          bike: 0,
          strength: 0,
          notes: [],
          sessions: [
            {
              date: "2026-12-08",
              time: "07:00",
              sport: "Run",
              title: "Intervals 6x600m",
              category: "quality",
              km: 10.2,
              minutes: 54,
              tss: 78,
              completed: false,
              description:
                '15\' WU · 4× (20" @ 4:08–4:31/km / 40" jog) · 6× (600 m @ 3:52–3:56/km / 90" jog) · 10\' CD\nHard but even reps; jog the recoveries.',
            },
          ],
        },
      ],
    };
    const stagedPayload = {
      staged_id: "0f8fad5b-d9cb-469f-a165-70867728950e",
      changes: [
        {
          kind: "workout",
          action: "update",
          date: "2026-12-12",
          title: "Easy Run 8 km",
          sport: "Run",
          distance_km: 8,
          replaces: { title: "Easy Run 8 km", date: "2026-12-11", sport: "Run", distance_km: 8 },
        },
      ],
    };

    const sseBody = [
      'event: session\ndata: {"session_id":"sess-sched-1"}\n\n',
      `event: schedule\ndata: ${JSON.stringify(schedulePayload)}\n\n`,
      `event: staged\ndata: ${JSON.stringify(stagedPayload)}\n\n`,
      'event: message\ndata: {"text":"Moved Friday\'s easy run to Saturday.","kind":"chat"}\n\n',
      'event: done\ndata: {"session_id":"sess-sched-1"}\n\n',
    ].join("");

    const encoder = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode(sseBody));
        controller.close();
      },
    });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(stream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }),
    );

    render(<App />);
    await waitFor(() => expect(screen.getByText("Check-In Report")).toBeInTheDocument());

    const textarea = screen.getByPlaceholderText(/Ask your running coach anything/i);
    fireEvent.change(textarea, { target: { value: "Show my schedule and move Friday's run to Saturday" } });
    fireEvent.submit(textarea.closest("form")!);

    await waitFor(() => expect(screen.getByText("Weekly Schedule")).toBeInTheDocument());
    expect(screen.getByText("Intervals 6x600m")).toBeInTheDocument();
    expect(screen.getByTestId("staged-changes")).toBeInTheDocument();

    fireEvent.mouseOver(screen.getByText("Intervals 6x600m"));
    const popover = await screen.findByTestId("session-hover-popover");
    expect(popover).toHaveTextContent(
      '15\' WU · 4× (20" @ 4:08–4:31/km / 40" jog) · 6× (600 m @ 3:52–3:56/km / 90" jog) · 10\' CD',
    );
    expect(popover).toHaveTextContent("Hard but even reps; jog the recoveries.");
  });

  it("hides the Weekly Schedule card when the same turn renders a workout report", async () => {
    vi.spyOn(api, "fetchMe").mockResolvedValue(DEMO_ME_READY);
    vi.spyOn(api, "fetchRacePredictor").mockResolvedValue(DEMO_RACE_PREDICTOR_RESPONSE);

    const schedulePayload = {
      version: 1,
      window: { start: "2026-12-07", end: "2026-12-13" },
      weeks: [
        {
          week: "2026-12-07",
          date_range: "Dec 07 - Dec 13, 2026",
          km: 42.2,
          tss: 268,
          easy: 3,
          quality: 1,
          bike: 0,
          strength: 0,
          notes: [],
          sessions: [],
        },
      ],
    };

    const sseBody = [
      'event: session\ndata: {"session_id":"sess-sched-workout"}\n\n',
      `event: schedule\ndata: ${JSON.stringify(schedulePayload)}\n\n`,
      `event: report\ndata: ${JSON.stringify({ kind: "workout", data: DEMO_WORKOUT_DATA })}\n\n`,
      'event: message\ndata: {"text":"### Execution\\nSolid tempo.","kind":"workout"}\n\n',
      'event: done\ndata: {"session_id":"sess-sched-workout"}\n\n',
    ].join("");

    const encoder = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode(sseBody));
        controller.close();
      },
    });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(stream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }),
    );

    render(<App />);
    await waitFor(() => expect(screen.getByText("Check-In Report")).toBeInTheDocument());

    const textarea = screen.getByPlaceholderText(/Ask your running coach anything/i);
    fireEvent.change(textarea, { target: { value: "Analyze last week's tempo" } });
    fireEvent.submit(textarea.closest("form")!);

    await waitFor(() => expect(screen.getByTestId("workout-banner")).toBeInTheDocument());
    expect(screen.queryByText("Weekly Schedule")).not.toBeInTheDocument();
  });
});
