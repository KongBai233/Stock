# Stock Desk Ledger and CITIC Import Implementation Plan

> **For implementation workers:** use the regular `executing-plans` skill for checkpointed execution and `test-driven-development` for every behavior change. Do not invoke any `superpowers:*` skill, spawn subagents, or commit unless the user explicitly requests or approves it.

**Goal:** Turn the existing portfolio module into an immutable, replayable A/H-share ledger with atomic CITIC statement import, opening balances, reconciliation, and portfolio performance reporting.

**Architecture:** Keep `PortfolioTrade`, `PortfolioCashLedger`, and `PortfolioCorporateAction` as the source-of-truth event tables. Add typed opening, reversal, instrument, import-batch, and reconciliation records around them; never introduce a second generic ledger. Rebuild positions and snapshots from accepted, non-reversed events, and keep broker-reported values separate from calculated values.

**Dependencies:** Complete the repository-adoption and baseline-test section of the [master plan](./2026-08-13-stock-desk-master-plan.md) first. This plan must pass before monitoring, consensus, or paper trading begins.

**Primary stack:** SQLAlchemy 2, SQLite, FastAPI, Pydantic v2, pandas, React 19, TypeScript, Vitest.

## Fixed Domain Rules

- Event rows are append-only after creation. Corrections append one reversal and, when needed, one replacement event.
- A reversal references exactly one trade, cash event, corporate action, or opening balance and is itself immutable.
- Opening positions seed quantity and cost on their effective date. They do **not** consume cash because they describe pre-existing state.
- Opening cash balances seed cash by currency. Later deposits and withdrawals remain `PortfolioCashLedger` events.
- Calculated average cost is the default display and API method. FIFO remains selectable for diagnostics and tax-lot review.
- Broker-reported quantity, cost, cash, and market value are reconciliation observations; they never overwrite calculated ledger projections.
- A CITIC batch is atomic: either every accepted staging row is committed in one database transaction or none is.
- Import idempotency has two levels: identical file bytes return the existing batch, and normalized trade identity prevents overlap across different files.
- Raw broker exports are local sensitive data. Tests use synthetic, anonymized fixtures only.

---

## Task 1: Lock the Existing Behavior with Characterization Tests

**Files:**

- Create: `tests/test_portfolio_ledger_characterization.py`
- Inspect only: `src/storage.py`
- Inspect only: `src/repositories/portfolio_repo.py`
- Inspect only: `src/services/portfolio_service.py`
- Inspect only: `src/services/portfolio_import_service.py`

### Step 1: Verify the pinned baseline

Run:

```powershell
git rev-parse HEAD
git status --short
```

Expected: HEAD is `3b98aa1d779a3525660b5bd95a2b297278808464`, apart from the approved documentation/bootstrap changes described by the master plan.

### Step 2: Add characterization tests

Follow the temporary SQLite setup used by `tests/test_portfolio_service.py`. Add tests that prove:

1. `get_snapshot(..., cost_method="avg")` and `get_snapshot(..., cost_method="fifo")` can coexist for the same account/date.
2. Replaying the same accepted event set twice produces identical quantities, costs, cash, and P/L.
3. The current CITIC parser normalizes an anonymized buy and sell record without using network access.
4. The current import commit can partially write when a later record oversells; mark this test as the red test for Task 5, not as an accepted behavior.

The partial-write test must assert the unsafe baseline precisely:

```python
result = importer.commit_trade_records(
    account_id=account_id,
    broker="citic",
    records=[valid_buy, invalid_oversell],
)
self.assertEqual(result["inserted_count"], 1)
self.assertEqual(result["failed_count"], 1)
self.assertEqual(len(repo.query_trades(account_id=account_id)), 1)
```

### Step 3: Run the focused baseline

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_portfolio_ledger_characterization.py tests/test_portfolio_service.py tests/test_portfolio_api.py -q
```

Expected: characterization tests pass, including the explicitly documented partial-write baseline.

### Step 4: Review checkpoint

Run `git diff --check` and show the user `git status --short` plus `git diff --stat`. After explicit approval only:

```powershell
git add tests/test_portfolio_ledger_characterization.py
git commit -m "test: characterize portfolio replay and import behavior"
```

---

## Task 2: Add Typed Ledger Support Tables

**Files:**

- Modify: `src/storage.py`
- Create: `src/schemas/portfolio_ledger.py`
- Create: `src/portfolio/__init__.py`
- Create: `src/portfolio/ports.py`
- Create: `tests/test_portfolio_ledger_models.py`
- Create: `tests/test_broker_read_port.py`

### Step 1: Write failing schema tests

Create a temporary database through `DatabaseManager`, inspect SQLAlchemy metadata, and assert these tables, uniqueness constraints, and foreign keys exist:

| Model | Required fields and constraints |
|---|---|
| `PortfolioInstrument` | unique `(market, symbol)`; `asset_type`; `currency`; positive nullable `lot_size`; `name`; `metadata_json`; timestamps |
| `PortfolioOpeningPosition` | account/instrument identity; `effective_date`; positive `quantity`; non-negative `unit_cost`; optional `broker_unit_cost`; unique `(account_id, market, symbol, effective_date)` |
| `PortfolioOpeningCashBalance` | account, currency, effective date, non-negative amount; unique `(account_id, currency, effective_date)` |
| `PortfolioEventReversal` | account, `event_type`, `event_id`, reason, created timestamp; unique `(event_type, event_id)` |
| `PortfolioImportBatch` | account, broker, original filename, SHA-256, raw bytes, status/counts/timestamps; unique `(account_id, broker, file_sha256)` |
| `PortfolioImportStagingRow` | batch, source line, event type, canonical normalized JSON, dedup key, validation state/error; unique `(batch_id, source_line_number)` |
| `PortfolioReconciliationSnapshot` | account, optional batch, as-of timestamp, broker snapshot JSON, calculated snapshot JSON, differences JSON, status |
| `PortfolioStrategyProfile` | unique account, objective, horizon, risk level, max position weight, notes, timestamps |
| `PortfolioBrokerAccountProfile` | unique account; broker; HK channel (`unknown`, `hk_connect`, `direct_hk`); evidence JSON; timestamps; never store the brokerage account number |

Use explicit check constraints for enum-like strings and numeric bounds. Allowed instrument types are `stock`, `etf`, `exchange_fund`, `convertible_bond`, and `cash`; allowed markets are `cn` and `hk` for Stock Desk instruments.

Run the new tests and confirm they fail because the models do not exist.

### Step 2: Implement additive SQLAlchemy models

Add the models beside the existing portfolio models in `src/storage.py`. Use `Text` for canonical JSON and `LargeBinary` for `raw_content`; never log or include raw bytes in `repr`, API responses, or validation errors. Let existing `Base.metadata.create_all()` create these additive tables for new and existing SQLite databases.

Do not change or drop existing columns in this task. Preserve all upstream tables and indexes.

### Step 3: Add shared schemas, enums, and the read-only broker port

In `src/schemas/portfolio_ledger.py`, define string enums and Pydantic response models for instrument type, event type, batch status, staging-row status, and reconciliation status. Reject unsupported markets, negative values, and empty reversal reasons at the schema boundary.

In `src/portfolio/ports.py`, define the future-safe read contract without any QMT implementation:

```python
class BrokerReadAdapter(Protocol):
    adapter_id: str
    def stage_document(self, document: BrokerSourceDocument) -> tuple[BrokerStagedEvent, ...]: ...
    def read_account_snapshot(self, document: BrokerSourceDocument) -> BrokerAccountSnapshot | None: ...
```

`BrokerSourceDocument` contains filename, content type, SHA-256, and bytes; it contains no filesystem path. `BrokerStagedEvent` carries event type, source row, normalized payload, and validation issues. Future QMT read-only work must implement this port rather than enter the ledger directly.

### Step 4: Verify schema creation and reopening

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_portfolio_ledger_models.py tests/test_broker_read_port.py -q
& .\.venv\Scripts\python.exe -m py_compile src\storage.py src\schemas\portfolio_ledger.py src\portfolio\ports.py
```

Expected: tests create, close, and reopen the database without data loss; all constraints pass.

### Step 5: Review checkpoint

Run `git diff --check`, show the diff summary, and after explicit approval only:

```powershell
git add src/storage.py src/schemas/portfolio_ledger.py src/portfolio tests/test_portfolio_ledger_models.py tests/test_broker_read_port.py
git commit -m "feat: add immutable portfolio ledger support tables"
```

---

## Task 3: Implement Instruments and Opening State

**Files:**

- Modify: `src/repositories/portfolio_repo.py`
- Modify: `src/services/portfolio_service.py`
- Modify: `src/schemas/portfolio_ledger.py`
- Modify: `api/v1/schemas/portfolio.py`
- Modify: `api/v1/endpoints/portfolio.py`
- Create: `tests/test_portfolio_opening_state.py`
- Modify: `tests/test_portfolio_api.py`

### Step 1: Write failing service tests

Test the following cases with a fresh database per test:

- Upserting `600519/cn` twice updates metadata but creates one instrument.
- `00700/hk` retains HKD currency and a caller-supplied board lot.
- An opening position of 200 shares at CNY 10 plus CNY 5,000 opening cash produces quantity 200, total cost 2,000, and cash 5,000; cash is not reduced by 2,000.
- A trade before an opening position's effective date is rejected.
- A second opening state with the same account/instrument/date is rejected.
- A strategy profile rejects position weights outside `(0, 1]` and round-trips per account.
- Reopening the database and replaying produces the same result.

### Step 2: Add repository methods

Add narrowly scoped methods:

```python
def upsert_instrument(self, *, market: str, symbol: str, fields: dict[str, Any]) -> PortfolioInstrument: ...
def get_instrument(self, *, market: str, symbol: str) -> PortfolioInstrument | None: ...
def add_opening_position_in_session(self, *, session: Any, values: dict[str, Any]) -> PortfolioOpeningPosition: ...
def add_opening_cash_in_session(self, *, session: Any, values: dict[str, Any]) -> PortfolioOpeningCashBalance: ...
def list_opening_positions_in_session(self, *, session: Any, account_id: int, as_of: date) -> list[PortfolioOpeningPosition]: ...
def list_opening_cash_in_session(self, *, session: Any, account_id: int, as_of: date) -> list[PortfolioOpeningCashBalance]: ...
def upsert_strategy_profile(self, *, account_id: int, fields: dict[str, Any]) -> PortfolioStrategyProfile: ...
def get_strategy_profile(self, *, account_id: int) -> PortfolioStrategyProfile | None: ...
def upsert_broker_account_profile(self, *, account_id: int, fields: dict[str, Any]) -> PortfolioBrokerAccountProfile: ...
def get_broker_account_profile(self, *, account_id: int) -> PortfolioBrokerAccountProfile | None: ...
```

All write methods must use the existing `portfolio_write_session()` and invalidate projections from the opening effective date.

### Step 3: Seed replay from opening state

Update `PortfolioService._replay_account` so ordering is deterministic. Sort by effective date first. On the same date, apply opening cash, opening positions, ordinary cash events, corporate actions, and trades in that order, then break ties by database ID within the event type.

An opening position creates an immediately settled lot for FIFO and initializes quantity/weighted cost for average-cost replay. It must not add a synthetic trade or cash movement.

### Step 4: Expose opening state and strategy APIs

Add:

- `GET/POST /api/v1/portfolio/accounts/{account_id}/opening-positions`;
- `GET/POST /api/v1/portfolio/accounts/{account_id}/opening-cash`;
- `GET/PUT /api/v1/portfolio/accounts/{account_id}/strategy-profile`;
- `GET/PUT /api/v1/portfolio/accounts/{account_id}/broker-profile`;
- `GET/PUT /api/v1/portfolio/instruments/{market}/{symbol}`.

All writes validate ownership, market, asset type, currency, quantities, dates, and instrument metadata at the Pydantic boundary. Opening records are corrected through the reversal service, not overwrite/delete.

### Step 5: Make average cost the outward default

Change the service and portfolio API defaults from `fifo` to `avg`. Keep explicit `cost_method=fifo` behavior unchanged. The Web client switches its request default in Task 7.

### Step 6: Verify

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_portfolio_opening_state.py tests/test_portfolio_service.py tests/test_portfolio_api.py -q
```

Expected: opening state and both cost methods pass; existing portfolio calculations remain green after adjusted default assertions.

### Step 7: Review checkpoint

Run `git diff --check`, show the diff summary, and after explicit approval only:

```powershell
git add src/repositories/portfolio_repo.py src/services/portfolio_service.py src/schemas/portfolio_ledger.py api/v1/schemas/portfolio.py api/v1/endpoints/portfolio.py tests/test_portfolio_opening_state.py tests/test_portfolio_service.py tests/test_portfolio_api.py
git commit -m "feat: replay portfolio from typed opening state"
```

---

## Task 4: Replace Physical Deletion with Reversal

**Files:**

- Modify: `src/repositories/portfolio_repo.py`
- Modify: `src/services/portfolio_service.py`
- Modify: `api/v1/schemas/portfolio.py`
- Modify: `api/v1/endpoints/portfolio.py`
- Create: `tests/test_portfolio_immutable_ledger.py`
- Modify: `tests/test_portfolio_api.py`

### Step 1: Write failing immutability tests

Cover each existing event type and opening state:

- reversing a buy leaves the original row present and removes its effect from projections;
- a second reversal of the same event returns a conflict;
- reversing an unknown event or an event belonging to another account fails;
- replacement is represented by reversal plus a newly appended event;
- restart/replay preserves the corrected result;
- no service path calls `delete_trade_in_session`, `delete_cash_ledger_in_session`, or `delete_corporate_action_in_session`.

### Step 2: Add reversal repository and service APIs

Implement:

```python
def add_reversal_in_session(
    self, *, session: Any, account_id: int, event_type: str,
    event_id: int, reason: str
) -> PortfolioEventReversal: ...

def list_reversed_event_ids_in_session(
    self, *, session: Any, account_id: int, as_of: date
) -> dict[str, set[int]]: ...

def reverse_event(
    self, *, account_id: int, event_type: str, event_id: int, reason: str
) -> dict[str, Any]: ...
```

Validate ownership and existence in the same transaction. Invalidate cached positions and snapshots from the original event's effective date. Filter reversed IDs before replay.

### Step 3: Change the HTTP contract safely

Add `POST /api/v1/portfolio/accounts/{account_id}/events/{event_type}/{event_id}/reversals` with a required non-empty reason and `PortfolioReversalResponse`.

Keep the three old `DELETE` routes for compatibility, but make them deprecated logical-reversal wrappers using reason `legacy_delete_endpoint`; return the reversal ID and `physically_deleted: false`. They must never issue SQL `DELETE` against event tables.

### Step 4: Remove executable physical-delete paths

Delete the six public/in-session physical-delete repository methods only after all callers are migrated. A source test must inspect the repository module and fail if those method names or `session.delete()` against source event models reappear.

### Step 5: Verify

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_portfolio_immutable_ledger.py tests/test_portfolio_service.py tests/test_portfolio_api.py -q
```

Expected: logical corrections pass and original source rows remain queryable.

### Step 6: Review checkpoint

Run `git diff --check`, show the diff summary, and after explicit approval only:

```powershell
git add src/repositories/portfolio_repo.py src/services/portfolio_service.py api/v1/schemas/portfolio.py api/v1/endpoints/portfolio.py tests/test_portfolio_immutable_ledger.py tests/test_portfolio_api.py
git commit -m "feat: replace portfolio deletion with immutable reversals"
```

---

## Task 5: Persist and Atomically Commit CITIC Import Batches

**Files:**

- Modify: `src/repositories/portfolio_repo.py`
- Modify: `src/services/portfolio_import_service.py`
- Modify: `api/v1/schemas/portfolio.py`
- Modify: `api/v1/endpoints/portfolio.py`
- Create: `tests/fixtures/portfolio/citic_trade_sample.csv`
- Create: `scripts/sanitize_citic_fixture.py`
- Create: `tests/test_portfolio_import_batches.py`
- Create: `tests/test_sanitize_citic_fixture.py`
- Modify: `tests/test_portfolio_ledger_characterization.py`

### Step 1: Add an anonymized CITIC fixture and red tests

The fixture must contain invented symbols, amounts, trade IDs, and dates; no copied personal account number or broker export metadata. Tests must cover:

- UTF-8 BOM and GB18030 decoding;
- buy and sell normalization;
- file SHA-256 idempotency;
- two identical fills on distinct source lines remain distinct when they have distinct broker trade IDs;
- the same broker trade ID in a different file is a duplicate;
- a validation error prevents commit;
- unknown file formats, columns, event types, HK channel, currency, or fee semantics remain persisted as `needs_review` rows and are never silently skipped or guessed;
- supported typed rows can append trade, cash, and corporate-action events in one transaction, while standalone fee/tax rows use an explicit cash-out mapping with source evidence;
- an oversell on the final row rolls back every earlier row;
- a process restart can preview and commit an existing staged batch;
- a committed batch cannot be committed twice.

Change the Task 1 partial-write characterization into the desired assertion: after failure, zero new trades exist.

### Step 2: Add batch repository operations

Add create/get/list/update methods for batches and staging rows. The repository must expose one transaction-oriented operation that receives a session and does all of these without committing internally:

1. lock/check batch state;
2. recheck trade UID and semantic dedup keys;
3. append all non-duplicate trades;
4. update staging states and counts;
5. mark the batch `committed`;
6. invalidate projections once from the earliest inserted trade date.

### Step 3: Refactor the import service around persisted batches

Expose the fixed service surface:

```python
def create_batch(self, *, account_id: int, broker: str, filename: str, content: bytes) -> dict[str, Any]: ...
def preview_batch(self, *, batch_id: int) -> dict[str, Any]: ...
def commit_batch(self, *, batch_id: int) -> dict[str, Any]: ...
```

`create_batch` computes SHA-256 from original bytes, persists the bytes and typed normalized rows, and returns an existing batch for the same account/broker/hash. Detect CSV encoding from bytes and XLSX from its file signature; never trust filename/content type alone. Unsupported formats remain a batch with `needs_adapter` status. `preview_batch` performs no writes except deterministic validation-state refresh. `commit_batch` uses exactly one `portfolio_write_session()` and appends all supported accepted event types.

Replace the line-number-based trade dedup hash with a semantic hash of broker, trade UID when available, normalized symbol/market, side, trade timestamp/date, quantity, price, fee, and tax. The file/batch row identity may include line number; the ledger event identity may not.

`scripts/sanitize_citic_fixture.py` processes a user-selected export locally, replacing account/name/order/security identifiers and numeric values while preserving encoding, sheet names, headers, column types, blank patterns, and event categories. It refuses to overwrite the source and prints only output path plus row/column counts. The synthetic fixture is sufficient for development; the CITIC-specific exit gate remains blocked until the user supplies a current export, runs this sanitizer, and approves the sanitized golden fixture after privacy review.

### Step 4: Add batch endpoints and compatibility wrappers

Add:

- `POST /api/v1/portfolio/import-batches` as multipart upload;
- `GET /api/v1/portfolio/import-batches` filtered by account/status;
- `GET /api/v1/portfolio/import-batches/{batch_id}` for safe metadata and row validation details;
- `POST /api/v1/portfolio/import-batches/{batch_id}/commit`.

Never return `raw_content`. Keep `/imports/csv/parse` and `/imports/csv/commit` temporarily as deprecated wrappers that create/preview or commit a persisted batch; update tests so wrappers inherit atomicity.

### Step 5: Verify

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_portfolio_import_batches.py tests/test_sanitize_citic_fixture.py tests/test_portfolio_ledger_characterization.py tests/test_portfolio_api.py -q
```

Expected: failed batches add zero events, repeated files do not duplicate events, and restart tests pass.

### Step 6: Review checkpoint

Run `git diff --check`, show the diff summary, and after explicit approval only:

```powershell
git add src/repositories/portfolio_repo.py src/services/portfolio_import_service.py api/v1/schemas/portfolio.py api/v1/endpoints/portfolio.py scripts/sanitize_citic_fixture.py tests/fixtures/portfolio/citic_trade_sample.csv tests/test_sanitize_citic_fixture.py tests/test_portfolio_import_batches.py tests/test_portfolio_ledger_characterization.py tests/test_portfolio_api.py
git commit -m "feat: make CITIC imports persistent and atomic"
```

---

## Task 6: Add Reconciliation and Performance Calculations

**Files:**

- Create: `src/services/portfolio_performance_math.py`
- Create: `src/services/portfolio_performance_service.py`
- Create: `src/services/portfolio_reconciliation_service.py`
- Modify: `src/repositories/portfolio_repo.py`
- Modify: `api/v1/schemas/portfolio.py`
- Modify: `api/v1/endpoints/portfolio.py`
- Create: `tests/test_portfolio_performance_math.py`
- Create: `tests/test_portfolio_reconciliation.py`

### Step 1: Write deterministic math tests

Use fixed dates and values. Assert:

- zero external flows makes TWR equal the total equity return;
- a deposit immediately before valuation does not create artificial return;
- XIRR returns the known annualized rate for a one-year two-flow case;
- XIRR returns `None` with a reason when flows lack both signs or no root is bracketed;
- HKD values use the persisted FX rate and surface `fx_stale` rather than silently assuming 1:1.

Implement XIRR with a bounded bisection solver, deterministic tolerance, and maximum iterations; do not add a heavy numerical dependency.

### Step 2: Define flow semantics

Only cash-ledger deposits/withdrawals and opening cash are external flows. Trades, fees, taxes, dividends, splits, and currency conversion within the account are internal portfolio activity. Persist enough daily metrics to reproduce TWR and money-weighted return inputs.

### Step 3: Implement reconciliation without mutation

`PortfolioReconciliationService.compare` accepts a broker observation containing cash-by-currency and positions keyed by market/symbol. It builds the ledger snapshot for the same as-of point and persists differences for quantity, broker unit cost versus calculated average cost, cash, market value, and missing instruments.

Statuses are deterministic:

- `matched`: every configured tolerance passes;
- `warning`: only valuation/cost tolerances fail;
- `blocking`: quantity, cash, unknown instrument, or missing ledger position fails.

No reconciliation method may update trades, opening values, positions, or cash.

### Step 4: Expose read and create endpoints

Add:

- `POST /api/v1/portfolio/accounts/{account_id}/reconciliations`;
- `GET /api/v1/portfolio/accounts/{account_id}/reconciliations`;
- `GET /api/v1/portfolio/accounts/{account_id}/performance?from_date=&to_date=`.

Return calculation inputs, method, stale-data flags, and explicit unavailable reasons.

### Step 5: Verify

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_portfolio_performance_math.py tests/test_portfolio_reconciliation.py tests/test_portfolio_service.py tests/test_portfolio_api.py -q
```

Expected: deterministic expected values pass and reconciliation tests prove source events are unchanged.

### Step 6: Review checkpoint

Run `git diff --check`, show the diff summary, and after explicit approval only:

```powershell
git add src/services/portfolio_performance_math.py src/services/portfolio_performance_service.py src/services/portfolio_reconciliation_service.py src/repositories/portfolio_repo.py api/v1/schemas/portfolio.py api/v1/endpoints/portfolio.py tests/test_portfolio_performance_math.py tests/test_portfolio_reconciliation.py tests/test_portfolio_api.py
git commit -m "feat: add portfolio reconciliation and performance metrics"
```

---

## Task 7: Refactor the Portfolio UI Around the Ledger Workflow

**Files:**

- Modify: `apps/dsa-web/src/pages/PortfolioPage.tsx`
- Modify: `apps/dsa-web/src/api/portfolio.ts`
- Modify: `apps/dsa-web/src/types/portfolio.ts`
- Create: `apps/dsa-web/src/components/portfolio/PortfolioSummaryCards.tsx`
- Create: `apps/dsa-web/src/components/portfolio/PositionTable.tsx`
- Create: `apps/dsa-web/src/components/portfolio/ImportBatchWizard.tsx`
- Create: `apps/dsa-web/src/components/portfolio/LedgerTimeline.tsx`
- Create: `apps/dsa-web/src/components/portfolio/ReconciliationPanel.tsx`
- Create: `apps/dsa-web/src/components/portfolio/StrategyProfileEditor.tsx`
- Create: `apps/dsa-web/src/components/portfolio/OpeningStateEditor.tsx`
- Create: `apps/dsa-web/src/components/portfolio/BrokerProfileEditor.tsx`
- Create: `apps/dsa-web/src/components/portfolio/__tests__/ImportBatchWizard.test.tsx`
- Create: `apps/dsa-web/src/components/portfolio/__tests__/LedgerTimeline.test.tsx`
- Create: `apps/dsa-web/src/components/portfolio/__tests__/ReconciliationPanel.test.tsx`
- Create: `apps/dsa-web/src/components/portfolio/__tests__/OpeningStateEditor.test.tsx`
- Modify: `apps/dsa-web/src/pages/__tests__/PortfolioPage.test.tsx`

### Step 1: Add API contracts and failing component tests

Type every new endpoint. Tests must prove:

- import requires preview before commit;
- validation errors and duplicate counts are visible;
- raw file bytes are never present in client types;
- reversal requires a reason and changes the timeline badge instead of removing the event;
- calculated and broker-reported costs have distinct labels;
- average cost is selected by default and FIFO can be requested explicitly;
- opening positions/cash and strategy profile load/save through their typed APIs without mutating prior records;
- unknown HK channel/currency/fee evidence is visibly `needs_review` and prevents posting or paper eligibility;
- reconciliation blocking differences are visually distinct and accessible by text, not color alone.

### Step 2: Extract components without changing the route

Keep the existing `/portfolio` route and page-level data ownership. Move coherent sections out of the 1,683-line page, one component at a time. Do not restyle unrelated controls or change existing account/risk behavior.

The import flow is exactly: choose account and CITIC file → upload/create batch → inspect normalized rows → commit once → show reconciliation prompt. Disable commit while validation contains errors or while a request is in flight.

### Step 3: Verify frontend behavior

Run:

```powershell
Push-Location apps\dsa-web
npm run test -- src/components/portfolio src/pages/__tests__/PortfolioPage.test.tsx
npm run lint
npm run build
Pop-Location
```

Expected: focused tests, lint, and production build pass.

### Step 4: Review checkpoint

Run `git diff --check`, show the diff summary, and after explicit approval only:

```powershell
git add apps/dsa-web/src/pages/PortfolioPage.tsx apps/dsa-web/src/api/portfolio.ts apps/dsa-web/src/types/portfolio.ts apps/dsa-web/src/components/portfolio apps/dsa-web/src/pages/__tests__/PortfolioPage.test.tsx
git commit -m "feat: add portfolio ledger and import workflow"
```

---

## Task 8: Document, Audit, and Close the Ledger Gate

**Files:**

- Create: `docs/portfolio-ledger.md`
- Modify: `docs/CHANGELOG.md`
- Modify: `.env.example` only if this plan introduced configuration

### Step 1: Write operator documentation

Document the immutable event model, opening-state semantics, CITIC import lifecycle, duplicate rules, correction/reversal procedure, reconciliation meanings, average-cost versus FIFO selection, TWR/XIRR definitions, and local-sensitive-file handling. Include a recovery procedure for a failed batch; do not tell the user to edit SQLite manually.

Add flat `[Unreleased]` changelog bullets for APIs, import atomicity, reversal behavior, and UI changes. If no configuration was introduced, leave `.env.example` untouched.

### Step 2: Run the full plan gate

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_portfolio_ledger_characterization.py tests/test_portfolio_ledger_models.py tests/test_broker_read_port.py tests/test_portfolio_opening_state.py tests/test_portfolio_immutable_ledger.py tests/test_portfolio_import_batches.py tests/test_sanitize_citic_fixture.py tests/test_portfolio_performance_math.py tests/test_portfolio_reconciliation.py tests/test_portfolio_service.py tests/test_portfolio_api.py tests/test_portfolio_alerts.py -q
Push-Location apps\dsa-web
npm run test -- src/components/portfolio src/pages/__tests__/PortfolioPage.test.tsx
npm run lint
npm run build
Pop-Location
git diff --check
```

Expected: all commands pass. Manually demonstrate that a failed batch adds zero events, a duplicate batch adds zero events, a reversal preserves the original row, and restart/replay reproduces the same totals.

The technical gate can run with the synthetic fixture. The plan's CITIC production-acceptance flag stays false until a current user export has been sanitized and its file type, columns, HK channel, currencies, fee fields, and historical span have been verified without assumptions.

### Step 3: Source audit

Run:

```powershell
git grep -n -E "delete_trade_in_session|delete_cash_ledger_in_session|delete_corporate_action_in_session|session\.delete\(.*Portfolio(Trade|CashLedger|CorporateAction)" -- src api
```

Expected: no executable physical deletion of source events.

### Step 4: Final review checkpoint

Show the user the test output, `git status --short`, and `git diff --stat`. After explicit approval only:

```powershell
git add docs/portfolio-ledger.md docs/CHANGELOG.md .env.example
git commit -m "docs: document portfolio ledger operations"
```

Do not start the monitoring/consensus plan until this plan's full gate is green.
