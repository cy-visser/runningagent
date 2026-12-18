# Running Coach: Architecture

The AI Running Coach is a running coach and exercise physiologist served through a **Cloud Run Web App** (`running-coach-web`) protected by **Identity-Aware Proxy (IAP)** and backed by **Vertex AI Agent Runtime**. It reads training data from **TrainingPeaks** and weather from **Open-Meteo**, stores profiles, KMS-encrypted credentials, sessions, and training logs in **Firestore**, and coaches with Gemini models.

| | |
|---|---|
| Front end | Cloud Run `running-coach-web` (React SPA + FastAPI BFF behind Direct IAP) |
| Agent runs on | Vertex AI Agent Runtime, custom container, `europe-west4` |
| Framework | Agent Development Kit (ADK) `Workflow` |
| Models | Gemini 4 Argon at MEDIUM thinking (coaching; `COACH_MODEL` / `COACH_THINKING_LEVEL`; hedges on TTFC queue stalls after 25s turn-start / 35s post-tool or active skill and fails over on 429 → `COACH_FALLBACK_MODEL` gemini-4-hydrogen at `COACH_FALLBACK_THINKING_LEVEL` LOW with `include_thoughts`; model calls via the `eu` endpoint; all set in `.env`, see `.env.example`), Gemini flash-lite (onboarding, history summaries) |
| Security | Cloud Run Direct IAP (ES256 JWT) + Cloud KMS encryption of each runner's TrainingPeaks cookie (`running-coach/tp-cookie`, AAD-bound to the runner document) |
| Data | Firestore Enterprise (`running-coach` DB), TrainingPeaks via MCP, Open-Meteo |

<img src="diagrams/01_system_context.svg" alt="System context" style="border: 1px solid #dadce0; border-radius: 8px; max-width: 100%;" />

---

## 1. ADK workflow

<img src="diagrams/02_adk_workflow.svg" alt="ADK workflow" style="border: 1px solid #dadce0; border-radius: 8px; max-width: 100%;" />

The root agent (`agent.py`) is an ADK `Workflow` with one deterministic router and five nodes (`coach/`):

- **`profile_router`** (no LLM) resolves the authenticated runner's email (`user:auth_email` from the Cloud Run Web App, or `DEV_RUNNER_EMAIL` in local `adk web`), looks up `users` in Firestore via the `users_by_email` index, verifies that `users/{runner_id}/private/trainingpeaks` holds a KMS-encrypted TrainingPeaks cookie, and routes to one node. Re-reading Firestore on web turns ensures profile edits saved in the Web App take effect on the very next coaching message.
- **`not_linked_node`** directs an unlinked account to `WEB_APP_URL` to connect TrainingPeaks and create a profile.
- **`tp_not_connected_node`** directs a runner whose profile lacks an active encrypted TrainingPeaks cookie to reconnect from the Web App.
- **`onboarding_node`** runs `onboarding_agent` in *task mode* (`coach/onboarding/`). It collects either a **single goal** or a **goal plan** (stepping-stone sub-goals leading to a North Star race) as a structured `OnboardingAnswers` object, geocodes the runner's city, and merges the profile into Firestore while preserving `email` and any saved sub-goal race results.
- **`coaching_node`** runs `coaching_agent` in *chat mode* (`coach/coaching/`). Its `InstructionProvider` (`build_coach_instruction`) returns a static coaching head plus the `<runner_profile>` block, so `(thinking_config, system_instruction, tools, tool_config)` stay identical across a runner's turns on a given day for zero-config Vertex AI implicit prefix caching (`>= 4,096` tokens on Gemini 4, with a ~2,050-token uncached tail when `contents` only grow). `before_model_callback`s set uniform `MEDIUM` thinking, keep UI-only `InternalTool` declarations out of the prompt, strip schema noise (titles, `nullable`, `anyOf: [X, null]`), drop stale thought text, and attach the nutrition / shoe / plan-builder rubric to the tail of the active step only. The five report rubrics come back *with their tool result* (`shared/skill_protocol.with_protocol`, like ADK's `load_skill`), so `contents` are append-only by construction between `24k`-token ADK compaction checkpoints (`ReportMemorySummarizer`). `QuickActionPlugin` dispatches explicit Web App quick-action buttons (`[[running_coach:quick_action]]`, accepted only as the message's last part and validated per action) directly in Python without a routing LLM call. Tools that need no LLM text after them (explained staging, applying, "no workout") end the turn ADK-natively via `shared/ui_channel.reply()` (`skip_summarization = True`).
- **`profile_unavailable_node`** returns a fixed message when Firestore cannot be reached, preventing a known runner from ever being misrouted to onboarding.

**Goal plans.** A plan stores `north_star` and `sub_goals`, each a full training block with a `start_date` and a finishing race (`race_date`). `shared/goal_plan.py` derives `current_goal` with the same keys as a single goal (`training_goal`, `timeline`, `goal_set_date`), keeping trajectory, taper, and race projection maths unified.

**Session handling.** Sessions are stored in Firestore keyed by `web_<email>`. In the Web App, clicking "New conversation" or any quick-action button starts a fresh session, while typed follow-ups continue the active conversation. Only events from the last 4 hours are loaded into the model (`GetSessionConfig.after_timestamp`), so a session idle for more than 4 hours starts with a clean context; once context reaches 24k tokens within an active window, ADK event compaction summarises older history (retaining the latest 6 raw events). Firestore TTL (`expire_at`, 7 days after last activity) deletes abandoned session documents and their event subcollections; `SessionTtlPlugin` refreshes it once per turn (one batch), not after every event.

**Runner-local dates.** `RunnerTimezonePlugin` sets the runner's IANA timezone (stored on the profile from Open-Meteo geocoding; default `RUNNER_DEFAULT_TZ`, `Europe/Amsterdam`) for the whole run, so `shared/dates.get_today_date()` is the runner's calendar day, not the container's UTC day.

---

## 2. Feature slices, tool calling & structured report state

<img src="diagrams/03_skill_facades.svg" alt="Feature slices and skill facades" style="border: 1px solid #dadce0; border-radius: 8px; max-width: 100%;" />

Each coaching capability lives in its own vertical slice under `features/<feature>/` rather than calling 60+ raw TrainingPeaks MCP tools directly:

1. **Co-located Protocols** (`features/<feature>/SKILL.md` or `PROMPT.md`, next to the feature's `*_tool.py`) hold the coaching protocol and output template for each report/planning workflow. Report tools return theirs with their result (`shared/skill_protocol.py`); nutrition, shoe and plan-builder protocols are attached to the tail of the active step.
2. **Feature Tools & Private Helpers** (`features/<feature>/<tool_name>_tool.py` + `helpers/`): each feature tool runs MCP calls, Open-Meteo lookups, and Firestore reads in parallel, computes physiological metrics in deterministic Python using its private `helpers/` and `shared/`, and returns a compact summary. UI-only tools (`refresh_race_projection`, `refresh_year_review`, `fetch_trend_data`, `fetch_plan_context`, `apply_training_plan`) are wrapped in `InternalTool(FunctionTool)` so they remain callable by Web App quick actions without inflating conversational LLM tool declarations.
   - **Plan builder vs. workout creator** (`features/plan_builder/` & `features/workout_creator/`): the Build Plan UI (`plan_builder`) builds full multi-week training blocks via `stage_training_plan` and applies them week-by-week via silent `plan-builder:apply` quick actions (`apply_training_plan`) with zero LLM calls, while `stage_workout_changes` (`workout_creator`, sharing `shared/session_codes` + `shared/workout_builder`) handles 1-to-N workout adjustments in an existing plan.
   - `fetch_checkin_data`, `fetch_trend_data`, and `fetch_plan_audit_data` also emit structured JSON payloads (`checkin`, `trend`, `audit`, `version: 1`) as ADK UI widgets (`shared/ui_channel.report()` → `actions.render_ui_widgets`), not persisted session state. The Cloud Run Web App BFF reads these widgets from `/run_sse` events and streams `event: report` frames so interactive charts render from the exact numbers used in the prose.
   - TrainingPeaks reads that fail never become "no data" where that would be unsafe: staging refuses to diff against an unreadable calendar (otherwise apply would duplicate), the year review never saves after a failed fetch, and check-in degrades only the projection row when the predictor fails.

<img src="diagrams/04_tool_call_sequence.svg" alt="Tool call sequence" style="border: 1px solid #dadce0; border-radius: 8px; max-width: 100%;" />

---

## 3. Code map & architectural boundaries

```
running_coach/
├── agent.py                         # ADK entrypoint: root_agent + app
├── coach/                           # workflow orchestration
│   ├── model_config.py  profile_router.py  profile_lookup.py  report_memory.py  runner_timezone.py
│   ├── onboarding/                  # onboarding_agent, profile_creation, request_new_goal_tool
│   └── coaching/                    # coaching_agent, instruction, model_callbacks, quick_actions
├── features/                        # vertical slices: SKILL.md -> *_tool.py -> private helpers/
│   ├── check_in_report/             # SKILL.md, fetch_checkin_data_tool.py, refresh_race_projection_tool.py (Race Predictor), helpers/
│   ├── trend_analysis/              # PROMPT.md (UI-button-only), fetch_trend_data_tool.py, helpers/
│   ├── workout_analysis/            # SKILL.md, analyze_workout_tool.py, helpers/
│   ├── bike_workout_analysis/       # SKILL.md (reuses analyze_workout)
│   ├── plan_audit/                  # SKILL.md, fetch_plan_audit_data_tool.py, helpers/
│   ├── schedule_lookup/             # get_schedule_tool.py, helpers/ (<=6w calendar view + single-day builder steps)
│   ├── nutrition_planner/           # SKILL.md, fetch_nutrition_context_tool.py, helpers/
│   ├── workout_creator/             # stage_workout_changes_tool.py, apply_staged_changes_tool.py, helpers/
│   ├── plan_builder/                # SKILL.md, fetch_plan_context_tool.py, stage_training_plan_tool.py, apply_training_plan_tool.py, helpers/
│   ├── year_review/                 # refresh_year_review_tool.py, helpers/
│   ├── shoe_advisor/                # SKILL.md, lookup_shoes_tool.py, helpers/ (grounded Gemini spec search, Firestore slug cache)
│   └── weather_lookup/              # get_weather_tool.py
├── shared/                          # domain helpers shared by features/coach
│   ├── dates  units  sports  session_state  runner_identity  parallel_fetch  tp_payloads
│   ├── goal_plan  goal_distance  race_equivalents  goal_plan_summary  progress_verdicts
│   ├── weekly_buckets  calendar_notes  long_run_facts  health_metrics  athlete_settings  hr_pace_fit
│   ├── analysis_summary  workout_status  workout_structure  runner_weather  web_report_payload  ui_channel  skill_protocol
│   ├── workout_builder  strides  workout_upsert   # exact TP builder + totals, strides rule, TP writes (workout_creator + plan_builder)
│   ├── session_codes/               # session_codes, week_days (shared day-group grammar), pace_zones, strength_templates
│   └── training_log/                # record_builder, record_writer, sync, telemetry_file
├── integrations/                    # external I/O only
│   ├── config  package_paths  firestore  session_service  open_meteo  shoe_search
│   └── trainingpeaks/               # credentials, mcp_toolsets, tp_calls
├── scripts/                         # token_report.py (per-deploy tokens, cache ratio, latency from Cloud Trace)
├── webapp/
│   ├── backend/app/                 # FastAPI BFF (IAP auth, profiles, TP connect, SSE translator)
│   └── frontend/src/                # React SPA: app/, features/{check_in_report,trend_analysis,plan_audit,profile}/, shared/
└── tests/                           # behavioural feature/coach/integration tests + test_structure.py (+ .importlinter)
```

**Cross-stack report mapping:**

| Agent feature | UI widget kind → BFF (`events.py`) | Report kind → SPA | SPA folder (`webapp/frontend/src/`) |
|---|---|---|---|
| `check_in_report` | `checkin` | `checkin` | `features/check_in_report/` |
| `trend_analysis` | `trend` | `trend` | `features/trend_analysis/` |
| `plan_audit` | `audit` | `audit` | `features/plan_audit/` |

**Architectural invariants (`.importlinter` contracts, run by `tests/test_structure.py`):**
1. Every skill lives at `features/<feature>/SKILL.md` (skill name = kebab-case folder name), and every `<tool_name>_tool.py` defines one `FunctionTool` registered on `coaching_agent`.
2. `features/<x>/helpers/` is private to its feature; features never import other features, and `coach/` only imports `*_tool.py` and `*_callback.py` from `features/`.
3. `shared/` and `integrations/` never import `features/` or `coach/`; sibling packages have no import cycles.
4. Outside `integrations/`, external I/O is called through module-qualified imports (`firestore.*`, `open_meteo.*`, `tp_calls.*`, `credentials.*`).
5. Frontend `src/features/<x>` folders never cross-import; `src/app/` composes features and `src/shared/` imports neither.

---

## 4. Integrations, credentials, and data

- **TrainingPeaks & Cloud KMS:** Runners upload their `Production_tpAuth` cookie in the Web App. The backend validates it live against TrainingPeaks and encrypts it with Cloud KMS (`AAD = b"users/{runner_id}"`) into `users/{runner_id}/private/trainingpeaks`. New runners get an opaque `runner_id` (`r_…`, stored on the profile); existing name-based ids keep working unchanged. Inside Agent Runtime, `integrations/trainingpeaks/credentials.py` decrypts the runner's cookie (5-minute TTL cache, LRU-bounded) and `integrations/trainingpeaks/mcp_toolsets.py` keeps a pool of `tp-mcp` stdio subprocesses keyed by cookie hash: borrowed tools are ref-counted, only idle entries are evicted (LRU above `TP_MCP_MAX_TOOLSETS`, idle TTL `TP_MCP_IDLE_TTL_S`), and evicted subprocesses are closed in the background. TP calls run via `tool.run_async` (not workflow nodes), so raw TrainingPeaks payloads are never persisted as session events.
- **Open-Meteo (`integrations/open_meteo.py`):** Geocoding (cached on the profile), exact-hour historical run weather, and forecasts for fueling/plan audits.
- **Firestore (`running-coach` Enterprise DB, `integrations/firestore.py`):**
  - `users/{runner_id}`: runner profile + `email` (indexed via `google_firestore_index.users_by_email`).
  - `users/{runner_id}/private/trainingpeaks`: KMS ciphertext + metadata (`tp_athlete_id`, `tp_name`, `kms_key_version`).
  - `users/{runner_id}/training_log/{workout_id}`: structured workout history indexed by date (`google_firestore_index.training_log_by_date`). Written by `analyze_workout` and incrementally synced from TrainingPeaks via `shared/training_log/sync.py` (up to 20 missing completed workouts per call, newest-first) when Race Predictor, check-in, trend analysis, or year review runs.
  - `users/{runner_id}/cache/{volume_history, race_projection, year_review_{year}}`: 12-week completed weekly volume & long-run totals refreshed every ISO week (`volume_history`, shared by `plan_audit` and `plan_builder`), the cached Race Predictor payload (`race_projection`, written by check-in / analysis only), and computed year-review payloads (finished years reused; the current year is recomputed in full). Legacy `year_review_raw_{year}` docs are no longer read or written.
  - `adk-session/running_coach/users/{user_id}/sessions/{session_id}` (+ `events` subcollection): ADK sessions with 7-day TTL (`google_firestore_field.sessions_ttl`, `google_firestore_field.session_events_ttl`). Ephemeral background sessions (`/api/race-predictor`) are deleted immediately on completion.
  - `user_states/running_coach/users/web_<email>`: ADK user-scoped state storing `auth_email`.

---

## 5. Deployment and security

<img src="diagrams/05_deployment.svg" alt="Deployment" style="border: 1px solid #dadce0; border-radius: 8px; max-width: 100%;" />

- **Terraform** provisions APIs, two least-privilege service accounts (`running-coach-agent` with `cryptoKeyDecrypter` and `running-coach-web` with `cryptoKeyEncrypter`; `datastore.user` conditioned on the `running-coach` database), the `running-coach/tp-cookie` KMS key, Firestore Enterprise indexes/TTL, and `gs://traces_runningagent` (objects deleted after `traces_retention_days`, default 30).
- **`deploy.sh [--dry-run] [--allow-dirty]`** refuses to deploy a dirty git tree unless `--allow-dirty` is given, deploys the agent to Vertex AI Agent Runtime via `agents-cli deploy`, then deploys `running-coach-web` to Cloud Run with Direct IAP (`--no-allow-unauthenticated --iap`) via `webapp/deploy.sh`.
- **Defense-in-depth auth:** Cloud Run Direct IAP gates access via IAM (`roles/iap.httpsResourceAccessor`), and the FastAPI backend independently verifies the `X-Goog-IAP-JWT-Assertion` ES256 signature and audience on every `/api/*` call.

## 6. Observability

- **OpenTelemetry → Cloud Trace / Logging** for end-to-end latency visibility.
- **Privacy-preserving telemetry (`NO_CONTENT`)**: prompts and completions are uploaded as JSONL to `gs://traces_runningagent/completions/` rather than emitted in trace attributes.
- **Token & latency report**: `python scripts/token_report.py --project <p> --since-days 7` groups Cloud Trace data by deploy version (input/output/thinking/cached tokens per turn from ADK's `gen_ai.usage.*` attributes, cache ratio, model vs tool time, nested tool LLM calls).

---

*Diagrams are written in d2 (`docs/diagrams/*.d2`). To regenerate them:*

```bash
cd docs/diagrams && for f in *.d2; do d2 --layout=elk "$f" "${f%.d2}.svg"; done
```
