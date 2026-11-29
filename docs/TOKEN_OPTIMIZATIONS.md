# Running Coach: Token, Call & Prefix-Cache Optimizations

This document maps **every token, LLM-call, thinking-budget, and prefix-cache optimization** implemented in `running_coach`—what it does, **where it lives in code**, and **what problem it solves**—organized first by **cross-cutting engine invariants** and then **per use case (each feature + free-text chat)**.

---

## 1. Executive Matrix by Use Case

| Use Case | Trigger | LLM Calls | Model & Thinking | Prompt / Cache Mode | Key Token Savers |
|---|---|---:|---|---|---|
| **Auth / Routing** | Every request | **0** | Pure Python | N/A | Parallel cached `profile_router` + coded error nodes |
| **Free-Text Chat & Follow-Ups** | Typed Q&A / report follow-up | **1** | `argon` (`MEDIUM`) | Full prompt (`~2.1k–2.4k` tok, cached) | Zero `load_skill` tool/catalog overhead; `<= 160w` hard cap (verdict + `<= 3` bullets); stale thoughts, empty parts & ADK identity boilerplate stripped |
| **Single Workout Check (`get_workout`)** | Typed / chat check on a planned/specific workout | **1** (typed) / **2** (chat) | `argon` (`MEDIUM`) | **Full cached prefix** (`SYNTHESIS_GUARD` / `LOOKUP_GUARD`) | Pre-dispatches unambiguous single-day workout lookups (`workout-lookup`) in **1 LLM call**; pulls 100% of workout steps, paces, `Jog`/`Walk`/`Float`/`Standing` rest modes, `[id]`, description & same-day sessions in 1 call; **0 lookup calls on follow-up turns**; no `SKILL.md`, no report card |
| **Calendar View (`get_schedule`)** | Typed / chat schedule view (1–6w) | **1** (typed) / **2** (chat) | `argon` (`MEDIUM`) | **Full cached prefix** (`SYNTHESIS_GUARD`) | Single uniform format (no `include_details` or day-count tiers); pre-dispatches unambiguous `pull up`/`show`/`what workouts` prompts; asks in 1 sentence when view vs. audit is ambiguous |
| **Workout Analysis** | UI button / typed (short or rich) | **1** (`0` if none found) | `argon` (`MEDIUM`) | **Full cached prefix** (`SYNTHESIS_GUARD`) | Unified grammar + intent pre-dispatch (incl. multi-sentence/paragraph follow-up questions) skips Call 1 & warms Turn-0 prefix cache; `align_workout_skill` swaps run↔bike in code; `reply()` ends turn on missing workout |
| **Check-In Report** | UI button / typed (short or rich) | **1** | `argon` (`MEDIUM`) | **Full cached prefix** (`SYNTHESIS_GUARD`) | Pre-dispatch warms Turn-0 prefix cache; charts sent via `stateDelta` (not LLM prose); `guard_report_tools` blocks lookup misuse |
| **Race Predictor** | Web `/api/race-predictor` | **0** | Pure Python | Ephemeral session deleted | `SKILL_FREE_ACTIONS` + `skip_summarization=True` |
| **Trend Analysis** | UI button only | **1** | `argon` (`MEDIUM`) | **Full cached prefix** (`SYNTHESIS_GUARD`) | Skill-free UI quick action (`fetch_trend_data` hidden in `INTERNAL_TOOLS`); transient Turn-0 rubric (`PROMPT.md`) leaves 0 rubric tokens on Turn 1+; only last `LLM_RECENT_WEEKS` rows sent to LLM while full 26–52w goes to UI state |
| **Plan Audit** | UI button / typed (short or rich) | **1** | `argon` (`MEDIUM`) | **Full cached prefix** (`SYNTHESIS_GUARD`) | Unified grammar + intent pre-dispatch (`from..to`, `between..and`, dated `look at/review ... block`) warms Turn-0 prefix cache; 28d cached `volume_history`; delta-only `<= 180w` output cap |
| **Any Report (Free Text)** | Conversational / Dutch / custom | **2** | `argon` (`MEDIUM`) | **Full cached prefix on Call 1 & Call 2** | `mark_report_synthesis` keeps Call 1 & report data cached; active-turn thoughts/empty parts stripped while `thought_signature` stays intact for Turn-1+ caching |
| **Workout Creator (Stage)** | Chat edit (`1` to `150+` items) | **1** | `argon` (`MEDIUM`, uniform) | Full prompt (cached) | No `SKILL.md`; compact 1-line/multi-date/week strings (`~4–10` tok/workout); `0` `tp_get_workout` on codes; `<= 12`-line preview echo; `reply()` skips Call 2 |
| **Workout Creator (Apply)** | "Update TrainingPeaks" button | **0** (button) / **1** (`MEDIUM` chat) | Pure Python (button) | N/A (button) / Full cached (chat) | Shared `write_changes_throttled` (`Semaphore(3)` + global 429 cooldown + partial-failure resume); `> 12` applied items collapse to 1 line |
| **Plan Builder (Intake)** | "Build Plan" UI button | **1** | `argon` (`LOW`) | **Trimmed** (`_PLAN_INTAKE_RULES`, 0 tools) | `fetch_plan_context` pre-dispatched in code; no `SKILL.md` loaded yet |
| **Plan Builder (Stage / Edit)** | Runner agrees / tweaks weeks | **1** | `argon` (`MEDIUM`, uniform) | **Byte-identical full prefix + `<plan_builder_protocol>`** | 1-line/week codes; delta-only `base_staged_id` revisions; uniform `MEDIUM` preserves cache on retries; `ui_channel.reply()` skips Call 2 |
| **Plan Builder (Apply)** | "Apply to TrainingPeaks" (per week) | **0** | Pure Python | N/A | Silent per-week `plan-builder:apply` via shared `write_changes_throttled`; all apply events collapse to 1 line in history |
| **Nutrition / Weather** | Chat fueling or forecast request | **2** | `argon` (`MEDIUM`) | Full cached prefix on Call 1 & Call 2 | Compact 3-day window; `mark_report_synthesis` preserves prefix cache on Call 2 |
| **Onboarding / New Goal** | Unonboarded or `request_new_goal` | **1 / turn** | `gemini-3.1-flash-lite` | Task mode (`OnboardingAnswers`) | Cheap flash-lite model + prefilled `temp_onboarding_data` skips known fields |

---

## 2. Cross-Cutting Engine Optimizations (Active Across All Coaching Turns)

Before looking at individual features, these nine **model-agnostic** mechanisms run across the whole agent to keep baseline input/output tokens low and **maximize implicit prefix-cache hit rates** across Gemini 3.x, Gemini 4 Argon, Gemini 4 Hydrogen, and future prefix-cached models:

### 2.1 Zero-LLM Workflow Routing & Parallel Profile + Credential Resolution
- **Where**: [`coach/profile_router.py`](../coach/profile_router.py) (`profile_router`, `_resolve_profile_and_connection`, `not_linked_node`, `tp_not_connected_node`, `profile_unavailable_node`), [`integrations/firestore.py`](../integrations/firestore.py) (`cached_runner_id_for_email`), and [`agent.py`](../agent.py).
- **What it does**: Resolves authentication, Firestore profile lookup (using an in-memory `email -> runner_id` point-read fast path in parallel with KMS TrainingPeaks credential presence via `asyncio.gather`), and onboarding vs. coaching routing in deterministic Python, while warming the runner's `tp-mcp` session in the background (`_schedule_tp_warmup`).
- **What it solves**: Eliminates any coordinator/supervisor LLM call (`0` tokens for routing or unlinked/error states) and collapses two sequential Firestore round-trips into one parallel RTT while still reloading fresh profile edits on every web turn.

### 2.2 Vertical Feature Facades Instead of 60+ Raw MCP Tools
- **Where**: [`coach/coaching/coaching_agent.py`](../coach/coaching/coaching_agent.py) (`coaching_agent_tools`) + `features/*/*_tool.py`.
- **What it does**: Wraps 60+ raw TrainingPeaks MCP tools (`tp_*`), Open-Meteo APIs, and Firestore reads behind **11 compact domain tools** that join data in parallel and pre-compute physiological metrics (`Pa:Hr`, `EF`, `rIF`, `CTL/ATL/TSB`, week-over-week `%`, lap-step alignment) in Python.
- **What it solves**: Saves **~8,000–12,000 tool-schema input tokens on every call** and prevents multi-hop MCP chattiness (3–6 sequential LLM tool loops collapse into 1 tool step).

### 2.3 Zero-`load_skill` Transient Python Protocol Auto-Attachment
- **Where**: [`coach/coaching/skill_toolset.py`](../coach/coaching/skill_toolset.py) (`CompactSkillToolset`) and [`coach/coaching/model_callbacks.py`](../coach/coaching/model_callbacks.py) (`inject_active_skill_protocol`).
- **What it does**:
  - Eliminates the `load_skill` LLM tool declaration, `<available_skills>` catalog, and skill-routing instructions completely (`CompactSkillToolset.get_tools` returns `[]`).
  - Auto-attaches each feature's `SKILL.md` transiently in Python (`_insert_transient_user_content`) on the active synthesis step when its data tool (`analyze_workout`—selecting `bike-workout-analysis` vs `workout-analysis` from `sport_family`, `fetch_checkin_data`, `fetch_plan_audit_data`, or `fetch_nutrition_context`) runs, while `plan-builder` preloads into `system_instruction` whenever `PLAN CONTEXT` or an unapplied staged plan is active.
- **What it solves**: Saves **`~350–500` baseline tokens on every single LLM call** (including plain 1-call chat), removes `load_skill` function-call/response framing on report turns, and leaves **zero rubric or stub tokens** in session history on follow-up turns.

### 2.4 Static Prefix Head & Compressed `<runner_profile>` Injection
- **Where**: [`coach/coaching/profile_context.py`](../coach/coaching/profile_context.py) (`ensure_profile_context`, `inject_profile_context`), [`coach/coaching/instruction.py`](../coach/coaching/instruction.py) (`build_coach_instruction`, `build_profile_context`, `format_profile_summary`), and [`coach/coaching/goal_plan_summary.py`](../coach/coaching/goal_plan_summary.py) (`format_goal_plan`).
- **What it does**:
  - Keeps `build_coach_instruction` (`_COACH_ROLE` + `_ROUTING_RULES` + `_CONTRACT_RULES`) + `<available_skills>` **100% static across turns, users, and calendar days** by placing `Today: YYYY-MM-DD (Weekday)` inside `<runner_profile>` *after* `</available_skills>`.
  - Compresses runner demographics, PRs, shoes, multi-block goal plans (with Riegel North-Star equivalents), and goal reasoning into a dense ~`480`-token `<runner_profile>` block (~50% smaller than prose formatting; omits empty/"no injuries" fields) while stripping ADK's redundant auto-injected `You are an agent...` identity paragraph.
  - Injects `<runner_profile>` into `system_instruction` **once per call** (never persisted in session events) and places it **before** conditional `<plan_builder_protocol>` blocks.
  - Preserves the full `(system_instruction + tools)` prefix from **Turn 0 onward** on all report, workout, and schedule quick actions (`SYNTHESIS_GUARD_STATE_KEY`), warming the globally shared **`~2,500–2,700`-token** Call-1 prompt (comfortably above Vertex AI's `2,048`-token implicit cache block even on minimal single-goal profiles; only `plan-builder:intake` uses trimmed `_PLAN_INTAKE_RULES` + `tools=[]`).
- **What it solves**: Prevents profile duplication across turns and guarantees a byte-identical prefix from Turn 0 through Turn N inside a tight `2–3k`-token Call-1 budget.

### 2.5 Internal Tool Hiding, Schema/Parameter Sanitization & Compact Tool Declarations
- **Where**: [`coach/coaching/model_callbacks.py`](../coach/coaching/model_callbacks.py) (`hide_internal_tools`, `_clean_declaration`, `_prune_internal_params`, `INTERNAL_TOOLS`, `INTERNAL_TOOL_PARAMS`).
- **What it does**:
  - Removes code-only / UI-button-only tools (`fetch_plan_context`, `apply_training_plan`, `refresh_race_projection`, `refresh_year_review`, `fetch_trend_data`) from `llm_request.config.tools` while keeping them executable in `tools_dict`.
  - Hides `stage_training_plan` unless `plan-builder` is active in context, and keeps its docstring deduplicated against `<plan_builder_protocol>`.
  - Prunes Python/UI-only parameters (`INTERNAL_TOOL_PARAMS`: `include_weather`, `include_recovery`, `refresh_analysis_cache`, `weeks_forward`, `weeks_back`, `staged_id`) and ADK's auto-generated `response_json_schema` (`{"type": "string"}`), Pydantic `"title"`, and null/empty `"default"` metadata from every declared `FunctionDeclaration`—cutting total `config.tools` schemas from `~1,870` tokens down to `~1,050` tokens (`stage_workout_changes` from `~593` down to `~300` tokens while staying always declared).
  - Keeps `apply_staged_changes` **stably declared** (parameterless `{}`) rather than toggling it on/off when `staged_workout_changes` changes.
- **What it solves**: Saves **`~820` tool-schema tokens on every call** without mutating `config.tools` across turns (preserving implicit prefix caching and 1-call staging).

### 2.6 Uniform Warm-Turn Thinking Level (Token-0 Cache Invariant)
- **Where**: [`coach/coaching/model_callbacks.py`](../coach/coaching/model_callbacks.py) (`thinking_for`, `apply_thinking_policy`).
- **What it does**: Uses uniform `DEFAULT_THINKING` (`COACH_THINKING_LEVEL`, default `MEDIUM`) across **all** warm coaching turns—including report synthesis, follow-up chat, staged approvals, and staging validation retries. Only the standalone `plan-builder:intake` opener (`PLAN_INTAKE_STATE_KEY`) uses `LOW`.
- **What it solves**: Gemini models inject `EFFORT LEVEL: <level>` at token 0; toggling `MEDIUM → LOW` mid-session invalidates 100% of the KV cache (~`4k–12k` cached tokens lost per flip). Keeping warm turns uniform guarantees zero thinking-induced cache misses across model generations.

### 2.7 Thought-Text Stripping with Cache-Safe `thought_signature` Preservation
- **Where**: [`coach/coaching/model_callbacks.py`](../coach/coaching/model_callbacks.py) (`strip_stale_thoughts`).
- **What it does**:
  - Drops `part.thought=True` reasoning text and trailing empty SSE `Part(text="")` (including signed empty parts) on **all** model turns (both active-turn Call 2 and completed turns).
  - Preserves `thought_signature` bytes **verbatim** on all retained `functionCall` and `text` parts across both active and completed turns (synthetic quick-action signatures and real model signatures alike; cross-model 429 fallback already rewrites signatures in `FallbackGemini.fallback_request`).
- **What it solves**: Eliminates ~`200–500` uncached reasoning-text tokens per 2-call turn while avoiding Turn-1 prefix-cache invalidation on completed 2-call turns (`thought_signature` is an opaque `TYPE_BYTES` payload billed at `0` input tokens, whereas stripping it mutates completed `functionCall` parts and truncates the implicit KV cache right before Turn 0's tool responses).

### 2.8 Completed-Turn Skill Stubbing & Bounded Report/Staging History
- **Where**: [`coach/report_memory.py`](../coach/report_memory.py) (`keep_latest_reports_and_skills`, `_call_response_keys`, `_stale_skill_stub`, `_keep_latest_in_part`, `_without_replaced_staging`, `_compact_applied`, `_compact_plan`) and [`coach/coaching/quick_actions.py`](../coach/coaching/quick_actions.py) (`quick_action_calls`).
- **What it does** (on a copy of `llm_request.contents` per call—never mutating Firestore UI events):
  1. **Client-ID-safe call/response correlation**: Quick actions stamp persistent `qa_<hex>` IDs (which Gemini's `_copy_content_for_request` never strips, unlike `adk-*`), while `_call_response_keys` falls back to FIFO positional pairing on legacy `id=None` events so button-applied workout sets and per-week plan applies always compact cleanly.
  2. **Completed-turn `SKILL.md` stubbing**: Stubs **all** completed-turn `load_skill` rubrics (`ci < turn_start`). Because `load_skill` sits in `parts[1]` *after* `parts[0]` report data, stubbing it never invalidates prefix caching on `system_instruction + tools + report_data` while saving **`~1,000–1,400` uncached input tokens on every follow-up turn**.
  3. **Superseded reports → 1-line pointer (with intra-turn Call 1 → Call 2 prefix lock & disjoint schedule retention)**: Only the **latest** output of each report type (`fetch_plan_audit_data`, `analyze_workout`, `fetch_checkin_data`, `fetch_trend_data`) and `fetch_plan_context` stays verbatim—plus up to `3` non-overlapping unapplied `get_schedule` windows so multi-week comparisons never lose `[workout_id]`s; older covered ones become `"[superseded: the latest ... output is further below]"`. On Step 2+ of an LLM-routed turn (`_has_active_llm_routing_step`), `contents[:turn_start + 1]` stays byte-identical to Call 1 so a newly fetched report/schedule never invalidates Call 1's warm KV prefix mid-turn, then stubs the older report on the next turn.
  4. **Replaced / failed stagings & completed-turn guard messages → 1-line stub**: Superseded or completed-turn (`ci < turn_start`) `staged: 0` `stage_workout_changes` and `stage_training_plan` payloads—even when abandoned without re-staging—plus completed-turn `"<tool> was not run:"` guard messages are automatically replaced with 1-line stubs while staying verbatim during the active turn.
  5. **Bounded applied summaries (`1` to `150+` items)**: Applied workout/note/event sets keep their coaching `message` and collapse the result into `"Applied N/N: ... [id]"` (for `<= 12` items) or a single counts + window summary line (`"Applied 100/100 (2027-01-01..2027-05-16): 40 create, 60 update"`, `~25` tokens) for large batches; per-week `apply_training_plan` events likewise collapse into one summary line.
- **What it solves**: Slashes uncached follow-up history tokens even when `<8,192`-token conversations have no sticky worker affinity, and prevents button-applied stagings, abandoned error schemas, or 100-workout batches from bloating subsequent chat turns.

### 2.9 4-Hour Context Window & Token-Threshold Session Compaction
- **Where**: [`integrations/session_service.py`](../integrations/session_service.py) (`CONTEXT_WINDOW = timedelta(hours=4)` in `CoachFirestoreSessionService.get_session`) and [`agent.py`](../agent.py) + [`coach/report_memory.py`](../coach/report_memory.py) (`EventsCompactionConfig(token_threshold=20_000, event_retention_size=6)`, `ReportMemorySummarizer`, `MAX_SUMMARY_OUTPUT_TOKENS = 450`).
- **What it does**:
  - Sessions idle for > 4 hours automatically load zero old events (`after_timestamp`), starting with a clean context.
  - Compaction only triggers once prompt tokens exceed `20,000` (skipping mid-stream `apply_training_plan` weeks and keeping the latest `6` raw events verbatim so normal 8–20 turn sessions preserve their ~80–85% prefix KV cache with `0` compaction latency).
  - When triggered, `_prepare_events_for_summary` strips `part.thought`, omits `load_skill` and guard messages, drops failed/replaced stagings, and compacts applied staging/apply JSON before `ONBOARDING_MODEL` (`gemini-3.1-flash-lite`) writes a `<= 160w` summary (enforced structurally via `max_output_tokens=450`) separating **APPLIED** vs **STAGED/PROPOSED** changes, then re-attaches the latest `<report>` block verbatim.
- **What it solves**: Eliminates premature 10-turn compactions that busted warm KV caches and blocked `/run_sse` for ~2–3s, cuts summarizer input tokens by >50%, prevents unapproved-proposal hallucinations, and preserves exact `[workout_id]`s across compactions.

---

## 3. Optimizations Per Use Case

### 3.1 Free-Text Coaching Chat & Calendar Checks (`get_schedule`)
Examples: *"Should I swap tomorrow's bike with another 6k run?"*, *"Pull up this week"*, *"Check my schedule Dec 14 - Dec 20"*, *"I'm on holiday Dec 20–26, what runs are scheduled and how should we adjust them?"*

| Optimization | Code Location | What It Solves |
|---|---|---|
| **No-Skill / No-Tool Routing Rule (`<= 160w` Cap)** | [`instruction.py`](../coach/coaching/instruction.py) (`_ROUTING_RULES`: *"Plain chat & report/schedule follow-ups: NO skill/tool; HARD CAP <= 160w"*) | Answers physiology, recovery, gear, future-block, and active report/schedule follow-up questions in **1 LLM call** (1-sentence verdict + `<= 3` tight numeric bullets). |
| **Clean Separation of Workout Check (`get_workout`) vs. Schedule View (`get_schedule`) + Session TP Cache** | [`get_workout_tool.py`](../features/schedule_lookup/get_workout_tool.py), [`get_schedule_tool.py`](../features/schedule_lookup/get_schedule_tool.py), [`tp_calls.py`](../integrations/trainingpeaks/tp_calls.py), [`typed_dispatch.py`](../coach/coaching/typed_dispatch.py), [`report_tool_guard.py`](../coach/coaching/report_tool_guard.py) | `get_workout(date_str)` pulls every builder step, target pace, explicit `Jog`/`Walk`/`Float`/`Standing` rest mode, `[workout_id]`, description, and same-day sessions in one shot so follow-up turns need **0 lookup calls**; `get_schedule` renders 1–6 weeks in one uniform tier-free format; `typed_dispatch` restricts pre-dispatch to unambiguous verbs so vague *"check next week"* prompts let the coach clarify view vs. audit in 1 sentence; session TP cache prevents duplicate day/detail/settings fetches. |
| **Report Lookup Guard** | [`report_tool_guard.py`](../coach/coaching/report_tool_guard.py) (`track_turn_calls`, `guard_report_tools`, `is_turn_report`) | Blocks the LLM from calling `fetch_checkin_data` or `fetch_plan_audit_data` mid-turn as an ad-hoc calendar lookup, and blocks `fetch_trend_data` outside the UI Trend Analysis button (saves MCP latency, ~1–3k report tokens, and unwanted UI report cards). |
| **Language-Neutral Action Guard & Symbolic `refresh`** | [`quick_actions.py`](../coach/coaching/quick_actions.py) (`LOOKUP_GUARD_STATE_KEY`, `_ALLOWED_ACTION_TOOLS`), [`report_tool_guard.py`](../coach/coaching/report_tool_guard.py) (`mark_report_synthesis`), [`get_schedule_tool.py`](../features/schedule_lookup/get_schedule_tool.py) (`refresh: bool`), [`workout_builder.py`](../shared/workout_builder.py) (`_rest_label_for_step`) | Free-text 2-call turns drop stray lookup calls while keeping terminal action tools (`stage_workout_changes`, `stage_training_plan`, `apply_staged_changes`, `request_new_goal`) open in **every human language** without English regexes; explicit calendar reloads pass `refresh=True`; custom `structure` step bands/summaries resolve from symbolic `pace` codes (`WALK`/`JOG`/`FLOAT`/`STAND`) regardless of step `name` language. |
| **429 Single-Retry + Flash Fallback** | [`model_config.py`](../coach/model_config.py) (`MODEL_RETRY_OPTIONS`, `FallbackGemini`, `fallback_request`) | Caps 429 retries to 1 attempt before falling back to `gemini-3.8-flash` (rewriting `thought_signature` to `skip_thought_signature_validator` so cross-model signatures never error). |

---

### 3.2 Workout Analysis (`workout-analysis` & `bike-workout-analysis`)
Triggers: **"Analyze today's workout"** UI button, typed prompts (*"Analyze today's run"*, *"Analyze oct 15th — why was my HR so high?"*, *"Analyze today's tempo run. Did my HR drift too much in the last 3 km?"*), or free-text/post-race requests.

| Optimization | Code Location | What It Solves |
|---|---|---|
| **Deterministic Pre-Dispatch (UI Button, Short & Rich Multi-Sentence Typed)** | [`quick_actions.py`](../coach/coaching/quick_actions.py) (`QuickActionPlugin`, `dispatch_quick_action`) + [`typed_dispatch.py`](../coach/coaching/typed_dispatch.py) (`infer_typed_quick_action`, `_infer_typed_workout`, `_tail_blocks_pre_dispatch`) | Synthesizes `analyze_workout` + `load_skill` in Python (`SYNTHETIC_THOUGHT_SIGNATURE`) for unambiguous workout leads even with multi-sentence / multi-paragraph follow-up questions (no arbitrary word-count cap; bails out on comparisons, other dates/reports, injuries, mutations, `"race"`, or `"goal"`), **eliminating Call 1** (`2` LLM calls → **`1` LLM call**, saving ~3k–6k input tokens + Call-1 thinking tokens). |
| **Turn-0 Full-Prefix Cache Warming (`SYNTHESIS_GUARD_STATE_KEY`)** | [`quick_actions.py`](../coach/coaching/quick_actions.py) (`dispatch_quick_action`, `drop_disabled_tool_calls`) | Keeps the full `(system_instruction + tools)` prefix intact on Turn 0 while `drop_disabled_tool_calls` strips any stray tool calls on synthesis. |
| **Sport-Family Skill Auto-Swap in Code** | [`model_callbacks.py`](../coach/coaching/model_callbacks.py) (`align_workout_skill`) | When a date-only prompt (*"Analyze oct 22nd. Did my cadence drop..."*) pre-dispatches `workout-analysis` on a cycling day, swaps the loaded `SKILL.md` in `contents` to `bike-workout-analysis` before the LLM call—avoiding a second `load_skill` LLM turn. |
| **Zero-LLM "No Workout Found" Short-Circuit** | [`analyze_workout_tool.py:L192-L195`](../features/workout_analysis/analyze_workout_tool.py#L192-L195) + [`shared/ui_channel.py`](../shared/ui_channel.py) (`reply`) | If no completed workout exists on the requested date, renders a coded widget citing recent sessions and sets `skip_summarization = True` → **`0` follow-up LLM calls** (prevents the model from fishing across other dates). |
| **Pre-Aligned Structured Laps vs. Targets** | [`analyze_workout_tool.py:L268-L278`](../features/workout_analysis/analyze_workout_tool.py#L268-L278) (`align_laps`, `format_structured_execution`) | When a workout has a structured builder, aligns FIT/stream laps to planned steps in Python and omits the redundant raw lap dump (`include_laps=alignment is None`), cutting telemetry bloat and math errors. |
| **Indoor Weather Skip** | [`analyze_workout_tool.py:L140-L155,L252`](../features/workout_analysis/analyze_workout_tool.py#L140-L155) (`_is_indoor_workout`) | Skips Open-Meteo fetch and weather prompt section on Zwift/trainer/treadmill sessions. |
| **Prefix-Preserving Synthesis Guard (Free-Text 2-Call)** | [`report_tool_guard.py`](../coach/coaching/report_tool_guard.py) (`mark_report_synthesis` → `SYNTHESIS_GUARD_STATE_KEY`) | On non-race free-text workout analyses that used Call 1 routing, keeps Call 2's prefix byte-identical to Call 1 (preserving the implicit cache) while `drop_disabled_tool_calls` blocks extra tool calls. *(Skipped on races so the coach can offer `request_new_goal`.)* |

---

### 3.3 Check-In Report & Race Predictor (`check-in-report` & `check-in-report:project`)
Triggers: **"Check-in"** UI button, typed *"Weekly check-in"* / *"How was my week?"*, free-text check-in requests, and the Dashboard Race Predictor.

| Optimization | Code Location | What It Solves |
|---|---|---|
| **Zero-LLM Race Predictor Endpoint** | [`refresh_race_projection_tool.py`](../features/check_in_report/refresh_race_projection_tool.py) + [`quick_actions.py`](../coach/coaching/quick_actions.py) (`PROJECT_RACE` in `SKILL_FREE_ACTIONS`) | Computes and caches the 12-week key-session race projection in pure Python with `skip_summarization = True` → **`0` LLM calls, `0` tokens**, and deletes the ephemeral session immediately. |
| **1-Call Pre-Dispatch & Turn-0 Cache Warming** | [`quick_actions.py`](../coach/coaching/quick_actions.py) (`QUICK_ACTIONS["check-in-report"]`, `SYNTHESIS_GUARD_STATE_KEY`) + [`typed_dispatch.py`](../coach/coaching/typed_dispatch.py) (`_CHECKIN_LEADS`) | Skips Call 1 routing while keeping the full static prefix + tools intact so follow-up turns hit the Turn-0 implicit prefix cache. |
| **UI State Offload (`checkin_report_data`)** | [`fetch_checkin_data_tool.py:L140-L142`](../features/check_in_report/fetch_checkin_data_tool.py#L140-L142) + [`features/check_in_report/SKILL.md`](../features/check_in_report/SKILL.md) | Streams full PMC, HRV/RHR series, and projection driver charts directly to the React SPA via `stateDelta`; the LLM receives a compact pre-aggregated text summary and outputs **judgment bullets only** (never repeating tables). |
| **Cache-First Key-Workout Summaries** | [`fetch_checkin_data_tool.py:L69-L76,L120-L125`](../features/check_in_report/fetch_checkin_data_tool.py#L69-L76) | Reads `users/{id}/training_log` from Firestore instead of re-fetching and parsing raw FIT telemetry for every workout in the 90-day projection window. |
| **Warm-Cache Synthesis Guard (Free-Text / Multi-Turn)** | [`report_tool_guard.py`](../coach/coaching/report_tool_guard.py) (`mark_report_synthesis`) + [`quick_actions.py`](../coach/coaching/quick_actions.py) (`SYNTHESIS_GUARD_STATE_KEY`) | Preserves the warm `(system_instruction + tools + history)` prefix cache on Step 2 of 2-call turns and across all follow-up turns. |

---

### 3.4 Trend Analysis (`trend-analysis`, UI-button-only)
Triggers: **"Trend Analysis"** dashboard UI button only (not exposed in `<available_skills>`, `config.tools`, `_ROUTING_RULES`, or typed pre-dispatch so long-horizon/multi-month plan audits never misroute to Trend Analysis).

| Optimization | Code Location | What It Solves |
|---|---|---|
| **Skill-Free UI-Only Pre-Dispatch + Transient Rubric** | [`quick_actions.py`](../coach/coaching/quick_actions.py) (`TREND_ANALYSIS` in `SKILL_FREE_ACTIONS`, `_inject_trend_synthesis_prompt`) + [`model_callbacks.py`](../coach/coaching/model_callbacks.py) (`INTERNAL_TOOLS`) + [`report_tool_guard.py`](../coach/coaching/report_tool_guard.py) | Hides `fetch_trend_data` and removes `trend-analysis` from `<available_skills>` (saving catalog + schema tokens on every call and eliminating misrouting), dispatches `fetch_trend_data` directly without `load_skill`, and injects `features/trend_analysis/PROMPT.md` transiently after the tool response on Turn 0 only (byte-identical Turn-0 → Turn-1 prefix cache, 0 rubric tokens on Turn 1+). |
| **Recent-Row Windowing (`LLM_RECENT_WEEKS`)** | [`fetch_trend_data_tool.py`](../features/trend_analysis/fetch_trend_data_tool.py) + `helpers/weekly_rows.py` | Full 26–52 week series goes to `trend_report_data` (for web charts) and pre-computed summary/capacity/pacing tables, while the raw weekly table and athlete comments sent to the LLM are capped to the most recent `LLM_RECENT_WEEKS` weeks (plus older injury niggles). |

---

### 3.5 Plan Audit (`plan-audit`)
Triggers: **"Plan Audit"** UI button, typed *"Audit my plan"*, rich multi-sentence/multi-paragraph briefs (*"Audit my 5k block from Nov 30th until Feb 7th. I'm aiming for 20:40... I have a holiday Dec 19–26."*), or conversational/multilingual plan audits.

| Optimization | Code Location | What It Solves |
|---|---|---|
| **1-Call Pre-Dispatch (Dated Ranges `from..to` / `between..and`, Conversational Block Leads, `next N weeks/months`, & Rich Briefs)** | [`typed_dispatch.py`](../coach/coaching/typed_dispatch.py) (`_infer_typed_audit`, `_has_extra_conjunction`, `_tail_blocks_pre_dispatch`, `infer_typed_quick_action`) + [`quick_actions.py`](../coach/coaching/quick_actions.py) | Parses explicit `from..to` and `between..and` ranges, conversational multi-week block leads (*"Lets look at my HM block from March 22nd until June 12th"*), *"next N weeks/months"*, and multi-sentence briefs, skipping Call 1 (`-10.4k` tok, `-14s`) while warming the full Turn-0 prefix cache. |
| **Compact Weekly Session & Note Formatting** | [`weekly_buckets.py`](../shared/weekly_buckets.py) (`format_week_sessions`) + [`calendar_notes.py`](../shared/calendar_notes.py) (`add_notes_to_weeks`) | Drops per-session `TSS` (weekly `TSS` is in header), omits default `Run` prefix and duplicate title `km`, merges identical consecutive days (`Wed/Thu: '10km Easy Run'`), caps notes at 60 chars, and skips duplicate `Master Goal:` roadmap notes—saving **`~500` tokens per turn (`~1,000` across Turn 0 + Turn 1)** while keeping UI `audit_report_data` untouched. |
| **28-Day Cached 12-Week Volume & Long-Run History** | [`fetch_plan_audit_data_tool.py`](../features/plan_audit/fetch_plan_audit_data_tool.py) (`read_cached_volume_history`, `get_or_fetch_volume_history`) | Reuses pre-aggregated 12-week km & longest-run history (`users/{id}/cache/volume_history`) shared with `plan_builder`, emitting 2 compact context lines instead of 12 weeks of raw workouts. |
| **Strict `<= 180 Words`, Delta-Only & Codeable Recommendations** | [`features/plan_audit/SKILL.md`](../features/plan_audit/SKILL.md) | Folds on-track dimensions into one brief line, forbids quoting workout titles or repeating weekly totals, uses `On track (no edits).` when a goal needs no edits, and maps `### Recommendations` 1-to-1 to session codes on Turn 1. |

---

### 3.6 Workout Creator — Unified Cap-Free Calendar Edits (`1` to `150+` Changes)
Triggers: *"Move Friday's 6k run to Saturday"*, *"Agreed, stage your 21 recommendations"*, *"Stage 16 weeks of Wednesday Z2 rides"*, and the **"Update TrainingPeaks"** UI button.

| Optimization | Code Location | What It Solves |
|---|---|---|
| **No `SKILL.md`, Zero Count Cap (`1..150+`)** | [`stage_workout_changes_tool.py`](../features/workout_creator/stage_workout_changes_tool.py) | Eliminates `load_skill` round-trips and removes any arbitrary `MAX_WORKOUT_CHANGES` cliff—preventing reasoning-token rationing loops (`-1,000` thinking tokens) and `plan-builder` bounce round-trips (`-10,000` tokens). |
| **Compositional Code Grammar & Universal Step-Tree Compiler** | [`units.py`](../shared/units.py), [`session_codes.py`](../shared/session_codes/session_codes.py), [`workout_builder.py`](../shared/workout_builder.py), [`staged_changes.py`](../features/workout_creator/helpers/staged_changes.py), [`stage_workout_changes_tool.py`](../features/workout_creator/stage_workout_changes_tool.py) | Composes **any** `<number> × <unit> × <recovery_mode>` (`walk`, `jog`/`rec`/`rest`, `float`, `standing`) in prefix, postfix, or `+` compound chains (`"30 sec walk"`, `"2 min walk"`, `"75s walk + 15s jog"`), and compiles arbitrary `structure` step trees (ladders, pyramids, unrolled nested sets, string step lengths, zone names, `0 m` standing rest) on Call 1 with **0 code changes**, plus single-candidate stale-`workout_id` fallback and session-cached TP reads. |
| **Zero-Burst Staging Reads & Bounded Preview Echo** | [`stage_workout_changes_tool.py`](../features/workout_creator/stage_workout_changes_tool.py) (`to_check`, `_preview_staged_lines`) | `BUILDER_CODE` builds deterministic strides directly without per-workout `tp_get_workout` MCP calls (`100` runs = only `1–2` `tp_get_workouts` chunk reads + `1` settings read), and caps the LLM tool-response echo at `12` preview lines while sending all items to the scrollable web card. |
| **Single-Call Staging (`message` + `ui_channel.reply`)** | [`stage_workout_changes_tool.py`](../features/workout_creator/stage_workout_changes_tool.py) + [`shared/ui_channel.py`](../shared/ui_channel.py) | Passes rationale in `message` (`<= 35w` if already discussed, else `<= 80w`) and sets `skip_summarization = True` → **staging completes in 1 LLM call**. |
| **Shared Throttled + Global-429-Cooldown + Resumable Apply** | [`workout_upsert.py`](../shared/workout_upsert.py) (`write_changes_throttled`) + [`apply_staged_changes_tool.py`](../features/workout_creator/apply_staged_changes_tool.py) | Clicking **Update TrainingPeaks** runs in pure Python (`0` LLM tokens) with `Semaphore(3)`, a shared global `429` cooldown gate (`2s → 4s → 8s`) that pauses all workers on rate limits, and partial-failure retention so retrying writes only remaining failed items. |

---

### 3.7 Plan Builder — New Multi-Week Training Blocks & Full-Block Grids
Triggers: **"Build Plan"** UI button (`plan-builder:intake`), agreeing to design a new goal block in chat, and clicking **"Apply to TrainingPeaks"** (`plan-builder:apply`).

| Optimization | Code Location | What It Solves |
|---|---|---|
| **1-Call `LOW`-Thinking Intake Opener (`plan-builder:intake`)** | [`quick_actions.py`](../coach/coaching/quick_actions.py) (`PLAN_INTAKE`, `PLAN_INTAKE_STATE_KEY`), [`instruction.py`](../coach/coaching/instruction.py) (`_PLAN_INTAKE_RULES`), [`model_callbacks.py`](../coach/coaching/model_callbacks.py) (`thinking_for`) | Clicking **Build Plan** runs `fetch_plan_context` in code (no routing call, no `SKILL.md` yet), strips routing/tools, uses `_PLAN_INTAKE_RULES` (`<= 180 words`), and runs at **`LOW` thinking** → **1 cheap, fast opener call**. |
| **Auto-Expanded & Cached `fetch_plan_context`** | [`model_callbacks.py`](../coach/coaching/model_callbacks.py) (`expand_plan_builder_context`, `_can_reuse_plan_context`) + [`fetch_plan_context_tool.py`](../features/plan_builder/fetch_plan_context_tool.py) | When `load_skill("plan-builder")` is called in chat, appends `fetch_plan_context` into the **same** parallel tool step (saving an extra LLM step) and skips it completely if `plan_context_cache` already covers the window. Also caches calendar workouts (`temp:plan_workouts`) and zones for `stage_training_plan`. |
| **Prefix-Stable `<plan_builder_protocol>` Preloading** | [`skill_toolset.py:L171-L183`](../coach/coaching/skill_toolset.py#L171-L183) + [`profile_context.py:L55-L60`](../coach/coaching/profile_context.py#L55-L60) | Once `PLAN CONTEXT` or an unapplied staged plan is active, preloads `<plan_builder_protocol>` **after** `<runner_profile>` with **no mutating UUIDs**, keeping Turn 2 (stage) and Turn 3 (revise) `system_instruction` **100% byte-identical** for prefix caching. |
| **1-Line-Per-Week Session-Code Spec & Single-Call Staging** | [`stage_training_plan_tool.py`](../features/plan_builder/stage_training_plan_tool.py) | Generates a 12–24 week plan as **1 compact line per week** + `<= 120w` `message` in **1 `MEDIUM`-thinking LLM call**, ending immediately via `ui_channel.reply()` (`skip_summarization = True`). |
| **Delta-Only Plan Revisions (`base_staged_id`)** | [`stage_training_plan_tool.py`](../features/plan_builder/stage_training_plan_tool.py) (`merge_weeks`) | To tweak Week 4 of a 16-week staged plan, the LLM sends **only `W4`** with `base_staged_id` and a `<= 90–120w` delta-only `### Plan Update` `message` (`1` call total). |
| **Retry Cap (`MAX_PLAN_ATTEMPTS = 2`)** | [`stage_training_plan_tool.py`](../features/plan_builder/stage_training_plan_tool.py) | Stops retries via `ui_channel.reply()` after 2 invalid code attempts in one turn (keeping `MEDIUM` thinking so retries hit the warm prefix cache). |
| **Zero-LLM Throttled Week-by-Week Apply (`plan-builder:apply`)** | [`apply_training_plan_tool.py`](../features/plan_builder/apply_training_plan_tool.py) + [`workout_upsert.py`](../shared/workout_upsert.py) (`write_changes_throttled`) | Applies week-by-week via the shared throttled writer (`0` LLM calls), then collapses all apply events + staged spec + `PLAN_CONTEXT` into 1-line stubs in `report_memory.py`. |

---

### 3.8 Nutrition Planner (`nutrition-planner`) & Weather Lookup (`weather_lookup`)
Triggers: *"What gels/carbs should I take on Sunday's long run?"*, *"Will wind affect Thursday's tempo?"*

| Optimization | Code Location | What It Solves |
|---|---|---|
| **Tight Default Horizon (`days_forward = 3`)** | [`fetch_nutrition_context_tool.py`](../features/nutrition_planner/fetch_nutrition_context_tool.py) | Fetches only the next 3 days of planned workouts + Open-Meteo forecasts in parallel, returning a compact summary instead of full multi-week calendars. |
| **Prefix-Preserving Synthesis Guard on Step 2** | [`report_tool_guard.py:L42,L145-L170`](../coach/coaching/report_tool_guard.py#L42) (`_SYNTHESIS_TOOLS` includes `"fetch_nutrition_context"`) | Keeps Call 1's `(system_instruction + tools + history)` prefix cached on Call 2 while dropping any stray follow-up tool calls on read-only fueling turns. |

---

### 3.9 Onboarding & Goal Transitions (`onboarding_agent` & `request_new_goal`)
Triggers: New runner without a goal, or runner accepting a new goal after finishing a race.

| Optimization | Code Location | What It Solves |
|---|---|---|
| **Dedicated Lightweight Model (`gemini-3.1-flash-lite`)** | [`model_config.py:L15`](../coach/model_config.py#L15) (`ONBOARDING_MODEL`) + [`onboarding_agent.py:L103-L105`](../coach/onboarding/onboarding_agent.py#L103-L105) | Runs conversational form-filling and structured `OnboardingAnswers` extraction on `flash-lite` (no coaching tools or skill catalog attached) instead of `gemini-4-argon`. |
| **Prefilled Existing Profile (`temp_onboarding_data`)** | [`profile_router.py:L96-L98`](../coach/profile_router.py#L96-L98) (`onboarding_prefill`) | Pre-populates known age, height, weight, PRs, training times, and shoes so re-onboarding for a new goal finishes in 1–2 short turns instead of re-asking 9 fields. |
| **Computed Goal-Race Notices (Zero Stored Bloat)** | [`instruction.py:L172-L205`](../coach/coaching/instruction.py#L172-L205) (`goal_notice`) | Injects `GOAL RACE DONE` / `SUB-GOAL RACE DONE` instructions dynamically from race dates only when applicable, never storing sticky notice prompts in session history. |
