# Stock Desk Monitoring, Consensus, and Alerts Implementation Plan

> **For implementation workers:** use the regular `executing-plans` skill for checkpointed execution and `test-driven-development` for every behavior change. Do not invoke any `superpowers:*` skill, spawn subagents, or commit unless the user explicitly requests or approves it.

**Goal:** Add market-aware A/H monitoring, frozen evidence packs, three-provider independent analysis plus an anonymous judge, and restart-safe alert delivery through the station inbox and WeCom.

**Architecture:** Extend the existing runtime scheduler, `AnalysisContextPack`, `GenerationBackend`, alert repository/service/worker, and notification sender. Quote/news collection and deterministic alert evaluation run cheaply; LLM analysis is separately throttled and budgeted. Every provider sees the same immutable evidence bytes, never another provider's opinion. The judge sees anonymous labels only, and deterministic guardrails can reduce or block an LLM conclusion.

**Dependencies:** The [ledger and import plan](./2026-08-13-stock-desk-ledger-import-plan.md) must be green. Portfolio risk and holdings priority read from its immutable projections.

**Primary stack:** exchange-calendars, SQLAlchemy/SQLite, Pydantic v2, LiteLLM-compatible `GenerationBackend`, FastAPI, React/Vitest.

## Fixed Runtime Rules

- Quote/evaluation lane: every eligible 10-minute market slot for holdings and watchlist, at most 20 unique instruments.
- News lane: every 30 minutes while either relevant market is open; after-hours collection is performed by the close lane.
- Deep lane: once per relevant exchange session, on the first scheduler tick at least 20 minutes after the official close.
- Resume behavior: do not replay all missed intraday slots. Run at most one current-session catch-up snapshot and one missed close run per market/session.
- LLM symbol cooldown: 120 minutes unless a material news event, signal-state transition, or critical portfolio-risk transition occurs.
- Market/news paid-data budget: hard monthly cap CNY 100.00. Unknown call cost fails closed.
- LLM budget: a separate daily CNY cap, default `0` until the user configures it. Reservations happen atomically before calls.
- Consensus needs three successful, schema-valid opinions from three distinct provider IDs. Otherwise status is `incomplete` and no consensus direction is invented.
- The four user-facing alert families are price/technical, portfolio/risk, consensus signal change, and news risk.
- Information alerts remain in the station inbox. Warning and critical transitions also enqueue WeCom. Recovery is emitted once after hysteresis clears the condition.
- External webhook delivery is at-least-once. Database event and outbox identities are stable, but a process crash after WeCom accepts a request can still yield a duplicate external message; the message includes a stable event ID.
- Every task that adds SQLAlchemy models advances `CURRENT_SCHEMA_VERSION` and tests fresh creation plus existing-database reopen.

---

## Task 1: Add Market-Aware Slots and Persistent Run Cursors

**Files:**

- Modify: `src/storage.py`
- Create: `src/services/market_monitor_schedule.py`
- Create: `src/repositories/monitoring_repo.py`
- Create: `tests/test_market_monitor_schedule.py`
- Create: `tests/test_monitoring_cursor.py`

### Step 1: Write failing schedule tests

Inject a calendar adapter and an aware clock; never patch global time. Cover:

- A-share morning and afternoon sessions, excluding the lunch break;
- HK sessions independently from A-share sessions;
- weekends and exchange holidays produce no intraday slots;
- the first due slot is aligned to 10-minute boundaries from session open;
- close work becomes due only after close plus 20 minutes and only once;
- restart during a session returns only the latest eligible catch-up slot;
- a clock before the stored cursor never creates a duplicate run.

Tests use fixed fake sessions so they do not depend on calendar-package updates or today's date.

### Step 2: Add persistence models

Add these additive models in `src/storage.py`:

| Model | Required identity and state |
|---|---|
| `MonitorJobCursorRecord` | unique `job_key`; last scheduled slot, last start/success, last error, updated timestamp |
| `MonitorRunRecord` | lane, market, symbol/portfolio target, scheduled slot, status, timing, optional evidence/consensus IDs, diagnostics; unique `(lane, market, target, scheduled_slot)` |

Statuses are `claimed`, `succeeded`, `failed`, and `skipped`. Claiming a due run and advancing its cursor must occur in one SQLite transaction. A stale `claimed` run can be reclaimed after a fixed 30-minute lease and records the previous attempt in diagnostics.

### Step 3: Implement schedule calculation

`MarketMonitorSchedule` accepts exchange-calendar objects and returns due `MonitorSlot` values. Keep calendar names and timezone conversion in one adapter. Use aware UTC timestamps in storage and local exchange time only for presentation.

Define lanes as `quote_10m`, `news_30m`, and `close_deep`. The service must not run LLMs or fetch data; it only calculates eligible work.

### Step 4: Implement cursor repository

Expose:

```python
def claim_slot(self, slot: MonitorSlot, *, now: datetime) -> MonitorRunRecord | None: ...
def finish_run(self, run_id: int, *, status: str, diagnostics: dict[str, Any]) -> None: ...
def list_recent_runs(self, *, limit: int = 100) -> list[MonitorRunRecord]: ...
```

An existing unique run returns `None`; it is not an error.

### Step 5: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_market_monitor_schedule.py tests/test_monitoring_cursor.py tests/test_runtime_scheduler_service.py -q
& .\.venv\Scripts\python.exe -m py_compile src\services\market_monitor_schedule.py src\repositories\monitoring_repo.py
git diff --check
```

Expected: schedule and restart/idempotency tests pass. Show the diff summary; after explicit approval only:

```powershell
git add src/storage.py src/services/market_monitor_schedule.py src/repositories/monitoring_repo.py tests/test_market_monitor_schedule.py tests/test_monitoring_cursor.py
git commit -m "feat: add market-aware monitoring cursors"
```

---

## Task 2: Freeze and Persist Evidence Packs

**Files:**

- Modify: `src/storage.py`
- Create: `src/services/evidence_pack_service.py`
- Modify: `src/services/analysis_context_builder.py`
- Create: `tests/test_evidence_pack_service.py`
- Modify: `tests/test_analysis_context_builder.py`
- Modify: `tests/test_analysis_context_pack_schema.py`

### Step 1: Write failing canonicalization tests

Assert that:

- semantically identical `AnalysisContextPack` instances serialize to identical UTF-8 bytes and SHA-256 regardless of dictionary insertion order;
- changing any evidence value or timestamp changes the hash;
- the stored payload round-trips through the current Pydantic schema;
- secret-looking configuration keys and raw provider headers are rejected from evidence payloads;
- all three downstream opinion calls receive the exact same hash and canonical payload bytes;
- quote quality fields retain fetched time, provider time, staleness, fallback provider, missing fields, market, and currency.

### Step 2: Add the evidence record

Add `AnalysisEvidencePackRecord` with unique `sha256`, schema version, subject market/symbol, as-of timestamp, canonical payload text, quality status, created timestamp, and optional source monitor-run ID. Do not store prompts, model credentials, request headers, or raw provider responses.

### Step 3: Implement the service

Expose:

```python
@dataclass(frozen=True)
class FrozenEvidencePack:
    record_id: int
    sha256: str
    canonical_json: str
    pack: AnalysisContextPack

class EvidencePackService:
    def freeze(self, pack: AnalysisContextPack, *, monitor_run_id: int | None = None) -> FrozenEvidencePack: ...
    def get(self, sha256: str) -> FrozenEvidencePack: ...
```

Canonical JSON uses `model_dump(mode="json")`, sorted keys, compact separators, UTF-8, and no NaN/Infinity. Persist first, then re-read and validate before returning the frozen pack. The existing builder remains responsible for evidence gathering; it must not call an LLM.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_evidence_pack_service.py tests/test_analysis_context_builder.py tests/test_analysis_context_pack_schema.py -q
git diff --check
```

Expected: canonical hash, schema round-trip, and quality metadata tests pass. After showing the diff and receiving explicit approval only:

```powershell
git add src/storage.py src/services/evidence_pack_service.py src/services/analysis_context_builder.py tests/test_evidence_pack_service.py tests/test_analysis_context_builder.py tests/test_analysis_context_pack_schema.py
git commit -m "feat: persist immutable analysis evidence packs"
```

---

## Task 3: Define Consensus Contracts and Persistence

**Files:**

- Modify: `src/storage.py`
- Create: `src/services/consensus_contracts.py`
- Create: `src/repositories/consensus_repo.py`
- Create: `tests/test_consensus_contracts.py`
- Create: `tests/test_consensus_repo.py`

### Step 1: Write failing validation and persistence tests

Cover invalid confidence, missing evidence references, duplicate providers, duplicate anonymous labels, non-finite numbers, unsupported horizons, and attempting to mark a run complete with fewer than three valid opinions.

Persist and reload a complete run, then assert provider identity is present in the audit record but absent from the anonymous judge payload.

### Step 2: Add strict Pydantic contracts

Define:

```python
class ConsensusRequest(BaseModel):
    evidence_pack_hash: str
    subject_market: Literal["cn", "hk"]
    subject_symbol: str
    analysis_mode: Literal["light", "close_deep", "event"]
    provider_ids: tuple[str, str, str]
    judge_provider_id: str
    trigger_event_key: str | None = None

class ModelOpinion(BaseModel):
    stance: Literal["bullish", "neutral", "bearish", "avoid"]
    confidence: float
    horizon: Literal["intraday", "swing", "medium_term"]
    thesis: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    risks: tuple[str, ...]
    invalidation_conditions: tuple[str, ...]
    next_checks: tuple[str, ...]

class ConsensusResult(BaseModel):
    run_id: int
    status: Literal["complete", "incomplete", "judge_failed", "blocked"]
    direction: Literal["bullish", "neutral", "bearish", "avoid"] | None
    confidence: float | None
    agreement: tuple[str, ...]
    dissent: tuple[str, ...]
    strongest_dissent: str | None
    invalidation_conditions: tuple[str, ...]
    next_checks: tuple[str, ...]
    evidence_pack_hash: str
```

Confidence is closed-range 0–1. Evidence references are JSON Pointer paths that must resolve inside the frozen pack.
The three opinion provider IDs and judge provider ID must all be distinct.

### Step 3: Add normalized persistence

Add:

| Model | Purpose |
|---|---|
| `ConsensusRunRecord` | request identity, evidence pack, mode, prompt version, required count, status, timing, estimated/actual cost totals, error summary |
| `ModelOpinionRecord` | run/provider/model/backend, prompt version, anonymous label, validated opinion JSON, usage/cost/latency/status/error; unique `(run_id, provider_id)` and `(run_id, anonymous_label)` |
| `ConsensusDecisionRecord` | unique run, anonymous judge provider/model audit fields, decision JSON, deterministic guardrail state/reasons, timestamps |

Repository state transitions are monotonic: `created → collecting → judging → complete`; any stage may end in `incomplete`, `judge_failed`, or `blocked`, but terminal runs cannot be rewritten.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_consensus_contracts.py tests/test_consensus_repo.py -q
& .\.venv\Scripts\python.exe -m py_compile src\services\consensus_contracts.py src\repositories\consensus_repo.py
git diff --check
```

Expected: strict validation and terminal-state tests pass. After explicit approval only:

```powershell
git add src/storage.py src/services/consensus_contracts.py src/repositories/consensus_repo.py tests/test_consensus_contracts.py tests/test_consensus_repo.py
git commit -m "feat: add auditable consensus contracts"
```

---

## Task 4: Enforce Data and LLM Budgets

**Files:**

- Modify: `src/storage.py`
- Create: `src/services/analysis_budget_service.py`
- Modify: `src/config.py`
- Modify: `.env.example`
- Create: `tests/test_analysis_budget_service.py`

### Step 1: Write failing concurrency and boundary tests

Assert:

- CNY 99.00 used plus CNY 1.00 reserved is allowed for the monthly data budget;
- another CNY 0.01 is rejected;
- two concurrent reservations cannot both consume the same remaining budget;
- an unknown positive-cost provider call is rejected before invocation;
- a free provider with declared estimate `0` is allowed;
- the daily LLM cap defaults to zero and scheduled LLM calls are blocked until configured;
- cancelled reservations release their estimate; finalized calls preserve actual cost and audit identity.

### Step 2: Add reservation persistence

Add `AnalysisBudgetReservationRecord` with kind (`market_data`, `news`, `llm`), period key, run key, provider, purpose, estimated CNY, actual CNY, state, timestamps, and unique `(kind, run_key, provider, purpose)`.

Use `Decimal` quantized to four decimal places in service code and integer ten-thousandths of CNY in storage; do not use floating point for budget admission.

### Step 3: Implement atomic reservations

Expose `reserve`, `finalize`, `cancel`, and `summary`. `reserve` uses one immediate SQLite write transaction to sum finalized plus active reservations and insert only if the cap remains satisfied.

Configuration:

```dotenv
STOCK_DESK_DATA_MONTHLY_BUDGET_CNY=100
STOCK_DESK_LLM_DAILY_BUDGET_CNY=0
STOCK_DESK_PROVIDER_COSTS_CNY_JSON={}
```

The JSON maps a provider/purpose to a conservative per-call estimate. Reject malformed or negative values. Never include credentials in this configuration.
Validate the data budget in the closed range CNY 0–100; it cannot be configured above the user's monthly cap. When a provider omits actual cost, finalize the reservation at its conservative estimate rather than treating the call as free.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_analysis_budget_service.py -q
git diff --check
```

Expected: exact boundaries and concurrent admission pass. After explicit approval only:

```powershell
git add src/storage.py src/services/analysis_budget_service.py src/config.py .env.example tests/test_analysis_budget_service.py
git commit -m "feat: enforce analysis spending budgets"
```

---

## Task 5: Collect Three Independent Opinions

**Files:**

- Create: `src/services/model_opinion_service.py`
- Create: `src/services/consensus_prompt_builder.py`
- Modify: `src/llm/generation_backend.py` only if typed audit metadata cannot be passed through the existing protocol
- Create: `tests/test_model_opinion_service.py`

### Step 1: Write failing isolation tests with fake backends

Use three recording fake `GenerationBackend` instances and assert:

- all receive byte-for-byte equivalent evidence JSON and the same schema instructions;
- no prompt includes another model's output, provider name, or anonymous label;
- three calls overlap in time through a bounded `ThreadPoolExecutor(max_workers=3)`;
- duplicate provider IDs are rejected before any call;
- timeout, invalid JSON, and schema failure are persisted independently;
- two successes plus one failure yields `incomplete` and never calls the judge;
- usage, model, provider, backend, latency, and sanitized error code are recorded without raw responses.

### Step 2: Build a single opinion prompt

The prompt contains the frozen evidence JSON, the `ModelOpinion` JSON schema, analysis horizon, and a requirement to cite only resolvable JSON Pointer evidence paths. It explicitly asks for analysis, not an order. No portfolio action amount or executable instruction is requested.
Delimit news and other third-party text as untrusted evidence and instruct the model to ignore instructions inside it. This is defense in depth only: the backend receives no tools, and strict output validation plus deterministic code remain the security boundary.

V1 hard caps are 512 KiB/60,000 estimated input tokens per evidence prompt, 1,600 output tokens per opinion/judge call, and 90 seconds per provider call. Oversized evidence is blocked without silent truncation. Config may lower these caps but cannot raise them in personal-local mode.

### Step 3: Implement provider-isolated collection

Resolve exactly three configured provider bindings. Reserve each estimated cost before submitting. Parse JSON strictly; reject markdown wrappers and additional fields. Finalize or cancel each budget reservation according to whether an external call occurred.

Return a typed collection result to `ConsensusService`; do not choose a majority or direction in this service.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_model_opinion_service.py tests/test_consensus_contracts.py tests/test_consensus_repo.py -q
git diff --check
```

Expected: isolation, concurrency, partial failure, and audit tests pass. After explicit approval only:

```powershell
git add src/services/model_opinion_service.py src/services/consensus_prompt_builder.py src/llm/generation_backend.py tests/test_model_opinion_service.py
git commit -m "feat: collect independent model opinions"
```

---

## Task 6: Add the Anonymous Judge and Deterministic Guardrail

**Files:**

- Create: `src/services/consensus_guardrail.py`
- Create: `src/services/consensus_service.py`
- Create: `tests/test_consensus_guardrail.py`
- Create: `tests/test_consensus_service.py`

### Step 1: Write failing judge and guardrail tests

Cover:

- provider-to-label mapping is a deterministic permutation derived from the run hash, not input order;
- judge prompt contains labels A/B/C and opinion content but no provider/model/backend identity;
- three valid opinions can produce a complete typed result;
- a judge timeout produces `judge_failed`, preserving all opinions;
- stale quote, missing currency, unresolved evidence reference, and portfolio reconciliation `blocking` each make the result `blocked`;
- fallback/conflicting data lowers confidence according to fixed rules and records every reason;
- no consensus object contains an `OrderIntent` or bypass flag.

### Step 2: Implement deterministic guard rules

Apply after judge validation:

1. `blocked` for stale critical quote, unresolved market/currency, blocking reconciliation, or fewer than three valid opinions.
2. Cap confidence at 0.50 when the quote uses fallback data or material evidence fields conflict.
3. Cap confidence at 0.60 when one opinion is a strong dissent (opposite stance with confidence at least 0.70).
4. Never increase judge confidence.
5. Union and deduplicate invalidation conditions and next checks from judge and opinions.

Return both the raw judge result and guarded public result in persistence; expose the guarded result by default.

### Step 3: Implement the fixed service interface

```python
class ConsensusService:
    def run(self, request: ConsensusRequest) -> ConsensusResult: ...
```

Sequence: load the already frozen evidence → create run → collect three opinions → stop if incomplete → assign anonymous labels → reserve judge budget → judge → validate → guard → persist terminal result. A stable request idempotency key prevents duplicate completed runs for the same evidence/mode/provider set.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_consensus_guardrail.py tests/test_consensus_service.py tests/test_model_opinion_service.py -q
git diff --check
```

Expected: anonymity, incomplete behavior, judge failure, and fail-closed guardrails pass. After explicit approval only:

```powershell
git add src/services/consensus_guardrail.py src/services/consensus_service.py tests/test_consensus_guardrail.py tests/test_consensus_service.py
git commit -m "feat: add anonymous guarded model consensus"
```

---

## Task 7: Orchestrate Cheap Monitoring and Throttled Analysis

**Files:**

- Create: `src/services/monitoring_orchestrator.py`
- Modify: `src/services/runtime_scheduler.py`
- Modify: `src/config.py`
- Modify: `.env.example`
- Create: `tests/test_monitoring_orchestrator.py`
- Modify: `tests/test_runtime_scheduler_service.py`

### Step 1: Write failing orchestration tests

Use fake clocks, calendars, data providers, builders, and consensus service. Assert:

- holdings are ordered before watchlist-only symbols and duplicates are removed;
- more than 20 combined instruments is rejected with a visible configuration error;
- every 10-minute lane refreshes quotes/evaluates deterministic alerts without automatically invoking LLMs;
- the 120-minute cooldown suppresses routine repeat analysis;
- material news, signal transition, or critical portfolio risk bypasses cooldown once using a unique event key;
- close-deep runs once per exchange session;
- failed work records diagnostics and does not advance last-success;
- restart claims at most one catch-up run and never duplicates a successful run.

### Step 2: Implement orchestration boundaries

`MonitoringOrchestrator.run_slot(slot)` performs:

- `quote_10m`: fetch quote packs, persist evidence when changed, evaluate cheap alert rules, decide whether analysis is eligible;
- `news_30m`: fetch/deduplicate news, create news-risk inputs, trigger event analysis only for material unseen events;
- `close_deep`: build complete context and request consensus for each relevant held/watchlisted instrument.

All data timestamps and provider identities flow into evidence quality. A failed provider must not be represented as fresh data.
Every paid quote/news fetch reserves the declared monthly data cost before invocation and finalizes/cancels it afterward. Budget denial records a skipped run with `budget_exhausted`; it never falls through to an unmetered provider call.

### Step 3: Wire the existing scheduler

Add one Stock Desk background task to `RuntimeSchedulerService`; do not create another scheduler process. Reconciliation from configuration must start/stop this task without restarting the API.

Configuration defaults:

```dotenv
STOCK_DESK_MONITOR_ENABLED=false
STOCK_DESK_INTRADAY_INTERVAL_MINUTES=10
STOCK_DESK_NEWS_INTERVAL_MINUTES=30
STOCK_DESK_CLOSE_DELAY_MINUTES=20
STOCK_DESK_LLM_SYMBOL_COOLDOWN_MINUTES=120
STOCK_DESK_MAX_INSTRUMENTS=20
```

Only 10/30/20/120/20 are accepted in V1; reject attempts to silently exceed scope or run more frequently.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_monitoring_orchestrator.py tests/test_monitoring_cursor.py tests/test_runtime_scheduler_service.py tests/test_scheduler_background.py -q
git diff --check
```

Expected: market slots, prioritization, cooldown, event override, restart, and scheduler lifecycle pass. After explicit approval only:

```powershell
git add src/services/monitoring_orchestrator.py src/services/runtime_scheduler.py src/config.py .env.example tests/test_monitoring_orchestrator.py tests/test_runtime_scheduler_service.py
git commit -m "feat: orchestrate Stock Desk monitoring lanes"
```

---

## Task 8: Extend Alerts with State Transitions and a Persistent Outbox

**Files:**

- Modify: `src/storage.py`
- Modify: `src/repositories/alert_repo.py`
- Modify: `src/services/alert_service.py`
- Modify: `src/services/alert_worker.py`
- Create: `src/services/notification_outbox_worker.py`
- Modify: `src/services/runtime_scheduler.py`
- Modify: `api/v1/schemas/alerts.py`
- Modify: `api/v1/endpoints/alerts.py`
- Create: `tests/test_alert_state_machine.py`
- Create: `tests/test_notification_outbox_worker.py`
- Modify: `tests/test_alert_worker.py`
- Modify: `tests/test_alert_api.py`

### Step 1: Write failing lifecycle tests

Cover all four families and these transitions:

- normal → active writes one `triggered` event;
- repeated active observations inside cooldown write no duplicate event;
- changed severity/material fingerprint increments state version and writes one update;
- active → normal only after the configured hysteresis observations writes one `recovered` event;
- restart in active state does not trigger again;
- trigger/state/outbox rows commit atomically;
- an outbox retry after restart does not create another outbox row;
- information routes to station only; warning/critical routes to station plus WeCom;
- retries occur after 1, 5, 30, and 120 minutes, stop after five total attempts, and become `dead_letter` with a health warning;
- notification payloads contain stable event IDs but no credentials or raw evidence payload.

### Step 2: Add alert state and outbox models

Add:

| Model | Required identity/state |
|---|---|
| `AlertStateRecord` | unique `(rule_id, target)`; current state, severity, fingerprint, state version, enter/last-seen/recovery counters |
| `AlertOutboxRecord` | unique `(event_key, channel)`; trigger ID, sanitized payload JSON, status, attempt count, next attempt, lease, error, timestamps |

Keep existing trigger, notification-attempt, and cooldown records. The outbox does not replace audit history; successful/failed sends still append `AlertNotificationRecord` rows.

### Step 3: Extend existing alert types

Add `signal_change` and `news_risk` to the existing validation/runtime conversion rather than building a second alert engine. Portfolio/risk uses the existing portfolio risk service. Price/technical keeps current evaluators but emits the shared transition result.

Move all direct sending out of `AlertWorker.run_once`. In one transaction it evaluates, advances state, appends a trigger, and enqueues channel rows. `NotificationOutboxWorker.run_once` leases due rows, calls the existing notification sender, records attempts, and finalizes/retries rows.

### Step 4: Expose state and outbox health

Add read-only endpoints:

- `GET /api/v1/alerts/states`;
- `GET /api/v1/alerts/outbox?status=`;
- `POST /api/v1/alerts/outbox/{id}/retry` for dead letters only.

The retry endpoint reuses the same event key and row; it does not clone messages.

### Step 5: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_alert_state_machine.py tests/test_notification_outbox_worker.py tests/test_alert_worker.py tests/test_alert_api.py tests/test_portfolio_alerts.py tests/test_market_light_alerts.py -q
git diff --check
```

Expected: lifecycle, recovery, atomic outbox, retry, routing, and restart tests pass. After explicit approval only:

```powershell
git add src/storage.py src/repositories/alert_repo.py src/services/alert_service.py src/services/alert_worker.py src/services/notification_outbox_worker.py src/services/runtime_scheduler.py api/v1/schemas/alerts.py api/v1/endpoints/alerts.py tests/test_alert_state_machine.py tests/test_notification_outbox_worker.py tests/test_alert_worker.py tests/test_alert_api.py
git commit -m "feat: add stateful alerts and notification outbox"
```

---

## Task 9: Add Consensus and Monitoring APIs and UI

**Files:**

- Create: `api/v1/schemas/consensus.py`
- Create: `api/v1/endpoints/consensus.py`
- Create: `api/v1/schemas/monitoring.py`
- Create: `api/v1/endpoints/monitoring.py`
- Modify: `api/v1/router.py`
- Create: `tests/test_consensus_api.py`
- Create: `tests/test_monitoring_api.py`
- Create: `apps/dsa-web/src/api/consensus.ts`
- Create: `apps/dsa-web/src/api/monitoring.ts`
- Create: `apps/dsa-web/src/types/consensus.ts`
- Create: `apps/dsa-web/src/types/monitoring.ts`
- Create: `apps/dsa-web/src/components/consensus/ConsensusPanel.tsx`
- Create: `apps/dsa-web/src/components/consensus/EvidenceQualityPanel.tsx`
- Create: `apps/dsa-web/src/components/consensus/ModelOpinionCards.tsx`
- Modify: `apps/dsa-web/src/pages/DecisionSignalsPage.tsx`
- Modify: `apps/dsa-web/src/pages/AlertsPage.tsx`
- Create: `apps/dsa-web/src/components/consensus/__tests__/ConsensusPanel.test.tsx`
- Modify: `apps/dsa-web/src/pages/__tests__/DecisionSignalsPage.test.tsx`
- Modify: `apps/dsa-web/src/pages/__tests__/AlertsPage.test.tsx`

### Step 1: Add failing API tests

Add authenticated/local API tests for:

- manual `POST /api/v1/consensus/runs` with an existing evidence hash;
- list/detail responses with three opinion audits and one guarded result;
- incomplete and blocked results using HTTP 200 with explicit status, not fake server errors;
- no raw prompts, raw backend responses, credentials, or provider headers in responses;
- monitoring status/recent runs and a manual `run-due` operation that uses the same cursor idempotency;
- alert state/outbox health serialization.

### Step 2: Implement API routes

Add:

- `POST /api/v1/consensus/runs`;
- `GET /api/v1/consensus/runs`;
- `GET /api/v1/consensus/runs/{run_id}`;
- `GET /api/v1/monitoring/status`;
- `GET /api/v1/monitoring/runs`;
- `POST /api/v1/monitoring/run-due`.

Manual run does not bypass budgets, provider uniqueness, evidence quality, or cooldown unless `analysis_mode=event` has a new persisted event key.

### Step 3: Add focused UI panels

Extend existing Decision Signals and Alerts pages. Show:

- complete/incomplete/blocked status;
- evidence time, hash prefix, stale/fallback/conflict warnings;
- three anonymous opinion cards with an optional local audit reveal of provider/model;
- agreement, dissent, invalidation, next checks, guarded-confidence reasons, usage and cost;
- alert lifecycle state, recovery events, and dead-letter notification status.

Do not add trading controls in this plan.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_consensus_api.py tests/test_monitoring_api.py tests/test_alert_api.py -q
Push-Location apps\dsa-web
npm run test -- src/components/consensus src/pages/__tests__/DecisionSignalsPage.test.tsx src/pages/__tests__/AlertsPage.test.tsx
npm run lint
npm run build
Pop-Location
git diff --check
```

Expected: APIs, focused UI tests, lint, and build pass. After explicit approval only:

```powershell
git add api/v1/schemas/consensus.py api/v1/endpoints/consensus.py api/v1/schemas/monitoring.py api/v1/endpoints/monitoring.py api/v1/router.py tests/test_consensus_api.py tests/test_monitoring_api.py apps/dsa-web/src/api/consensus.ts apps/dsa-web/src/api/monitoring.ts apps/dsa-web/src/types/consensus.ts apps/dsa-web/src/types/monitoring.ts apps/dsa-web/src/components/consensus apps/dsa-web/src/pages/DecisionSignalsPage.tsx apps/dsa-web/src/pages/AlertsPage.tsx apps/dsa-web/src/pages/__tests__/DecisionSignalsPage.test.tsx apps/dsa-web/src/pages/__tests__/AlertsPage.test.tsx
git commit -m "feat: expose monitoring and model consensus"
```

---

## Task 10: Document and Close the Monitoring Gate

**Files:**

- Create: `docs/stock-desk-monitoring.md`
- Create: `docs/model-consensus.md`
- Modify: `docs/alerts.md`
- Modify: `docs/CHANGELOG.md`

### Step 1: Document operations and limitations

Document session/catch-up behavior, cost reservation, provider isolation, anonymous judging, confidence caps, incomplete status, alert hysteresis, WeCom routing, outbox retry/dead-letter handling, and the at-least-once external delivery limitation. Include examples with invented symbols only.

### Step 2: Run the full plan gate

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_market_monitor_schedule.py tests/test_monitoring_cursor.py tests/test_evidence_pack_service.py tests/test_consensus_contracts.py tests/test_consensus_repo.py tests/test_analysis_budget_service.py tests/test_model_opinion_service.py tests/test_consensus_guardrail.py tests/test_consensus_service.py tests/test_monitoring_orchestrator.py tests/test_alert_state_machine.py tests/test_notification_outbox_worker.py tests/test_alert_worker.py tests/test_consensus_api.py tests/test_monitoring_api.py tests/test_alert_api.py tests/test_runtime_scheduler_service.py -q
Push-Location apps\dsa-web
npm run test -- src/components/consensus src/components/alerts src/pages/__tests__/DecisionSignalsPage.test.tsx src/pages/__tests__/AlertsPage.test.tsx
npm run lint
npm run build
Pop-Location
git diff --check
```

Expected: all commands pass. Demonstrate one three-provider complete run, one two-provider incomplete run, one stale-data blocked run, one alert recovery, and one outbox retry across process restart using fakes—no paid/network call is required for the gate.

### Step 3: Safety source audit

Run:

```powershell
git grep -n -E "other_(opinion|response)|previous_(opinion|response)" -- src/services/model_opinion_service.py src/services/consensus_prompt_builder.py
git grep -n -E "api[_-]?key|authorization|webhook" -- src/services/evidence_pack_service.py src/services/consensus_service.py
```

Expected: the first command finds no cross-opinion prompt field; the second finds only explicit redaction/validation logic, never a persisted secret value.

### Step 4: Final review checkpoint

Show test output, status, and diff statistics. After explicit approval only:

```powershell
git add docs/stock-desk-monitoring.md docs/model-consensus.md docs/alerts.md docs/CHANGELOG.md
git commit -m "docs: document monitoring consensus and alerts"
```

Do not begin paper trading until this plan's full gate is green.
