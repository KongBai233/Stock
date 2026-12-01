# Stock Desk Paper Trading and Workbench Implementation Plan

> **For implementation workers:** use the regular `executing-plans` skill for checkpointed execution and `test-driven-development` for every behavior change. Do not invoke any `superpowers:*` skill, spawn subagents, or commit unless the user explicitly requests or approves it.

**Goal:** Build an isolated paper-trading path and daily analysis workbench that proves proposals cannot bypass deterministic controls, while retaining a future broker interface and exposing no real-order capability in V1.

**Architecture:** Consensus and users may create immutable `TradeProposal` records. A deterministic `RiskGate`, re-evaluated inside the write transaction, is the only component allowed to create `OrderIntent`. Paper orders execute against the next persisted eligible quote with no look-ahead and post fills into a separate paper portfolio ledger. A future `ExecutionBroker` remains an unimplemented protocol; no live adapter, live endpoint, broker login, or CITIC order automation exists.

**Dependencies:** The [ledger/import plan](./2026-08-13-stock-desk-ledger-import-plan.md) and [monitoring/consensus/alerts plan](./2026-08-13-stock-desk-monitoring-consensus-alerts-plan.md) must both be green.

**Primary stack:** Python dataclasses/Pydantic, SQLAlchemy/SQLite, FastAPI, React/Vitest, persisted A/H quote events.

## Fixed Safety Rules

- V1 safety states are `LIVE_DISABLED`, `PAPER_VALIDATION`, `PAPER_ELIGIBLE`, `LIVE_CONFIRM_ONLY`, `LIVE_LIMITED_AUTO`, and `HALTED`; V1 code rejects every transition into either `LIVE_*` execution state other than `LIVE_DISABLED`.
- Maximum worst-case notional including estimated fees: CNY 1,000 per order.
- Maximum daily gross absolute submitted notional including estimated fees: CNY 3,000.
- Maximum submitted paper orders per exchange date: 3. Cancelled/rejected-after-submit orders still consume the count and turnover reservation for that day.
- Only normal cash trading of whitelisted stocks, ETFs/exchange-listed funds, and convertible bonds is eligible. Cash is not an orderable instrument. Margin, shorting, derivatives, new-share subscription, and off-exchange products are rejected.
- Instrument-specific lot, odd-lot, settlement, market-session, currency, and fee metadata must exist. Missing metadata fails closed; the code must not guess current exchange or CITIC fee rules.
- A proposal expires 15 minutes after its evidence/quote timestamp. Open-session quotes older than 120 seconds are rejected.
- Proposed limit price must be within 2% of the reference quote, bid and ask must be present and positive, and spread must be no greater than 3%. These are V1 safety checks, not investment strategy.
- Proposed price must remain inside the persisted instrument/session price-limit band, and the same account/symbol/side has a 30-minute submitted-order cooldown.
- A complete, unblocked consensus and matching evidence hash are required for every V1 proposal.
- Every V1 proposal, including a manually parameterized proposal, references a complete, unblocked consensus run and its matching evidence pack. “Manual” means the user chose side/quantity/price; it does not mean analysis controls are bypassed.
- V1 paper orders are day limit orders and full-fill-or-wait. Partial fills, market orders, overnight carry, and order modification are out of scope.
- The source CITIC/manual account is never mutated by simulation. Each paper account is a separately linked portfolio account seeded from an immutable source snapshot.
- No automatic proposal strategy is invented in this plan. Paper proposals are manual or explicitly created from a reviewed consensus suggestion. An automatic strategy requires a separately approved rule specification later.
- Every task that adds SQLAlchemy models advances `CURRENT_SCHEMA_VERSION` and tests fresh creation plus existing-database reopen.

---

## Task 1: Define Trading Contracts and the Future Broker Port

**Files:**

- Create: `src/trading/__init__.py`
- Create: `src/trading/contracts.py`
- Create: `src/trading/ports.py`
- Create: `tests/test_trading_contracts.py`

### Step 1: Write failing contract tests

Assert rejection of empty IDs, non-finite/zero/negative price or quantity, unsupported market/side, malformed evidence hash, and duplicate/unknown enum values. Prove all public contract objects are immutable.

### Step 2: Implement the fixed cross-plan contracts

Create these dataclasses without renaming fields from the master plan:

```python
@dataclass(frozen=True)
class TradeProposal:
    proposal_id: str
    account_id: int
    symbol: str
    market: str
    side: Literal["buy", "sell"]
    quantity: float
    limit_price: float
    evidence_pack_hash: str
    consensus_run_id: int

@dataclass(frozen=True)
class OrderIntent:
    intent_id: str
    proposal_id: str
    client_order_id: str
    account_id: int
    symbol: str
    market: str
    side: Literal["buy", "sell"]
    quantity: float
    limit_price: float
```

Validate floats as finite, then convert with `Decimal(str(value))` before every monetary or quantity calculation.

Add typed `RiskContext`, `RiskReason`, `RiskDecision`, `PaperMarketEvent`, `PaperOrder`, and `PaperFill`. Define the safety-state enum exactly as listed above.

### Step 3: Add an unimplemented future interface

In `src/trading/ports.py`, define only a protocol:

```python
class ExecutionBroker(Protocol):
    broker_id: str
    def get_order(self, client_order_id: str) -> BrokerOrderReceipt | None: ...
    def submit_order(self, intent: OrderIntent, *, confirmation_token: str) -> BrokerOrderReceipt: ...
    def cancel_order(self, broker_order_id: str, *, confirmation_token: str) -> BrokerOrderReceipt: ...
```

Do not add a class that implements it, a resolver that returns it, CITIC/QMT imports, credentials, network code, or a test fake outside unit-test files. The paper simulator uses a distinct `simulate` method and is never registered as a live broker.
The future contract requires query-by-`client_order_id` before any retry after an ambiguous submit timeout; direct blind resubmission is forbidden.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_trading_contracts.py -q
& .\.venv\Scripts\python.exe -m py_compile src\trading\contracts.py src\trading\ports.py
git diff --check
```

Expected: strict immutable contracts pass. After showing the diff and receiving explicit approval only:

```powershell
git add src/trading tests/test_trading_contracts.py
git commit -m "feat: define safe trading contracts"
```

---

## Task 2: Persist Paper Accounts, Proposals, Intents, and Audit State

**Files:**

- Modify: `src/storage.py`
- Create: `src/repositories/paper_trading_repo.py`
- Create: `src/services/paper_account_service.py`
- Create: `tests/test_paper_account_service.py`
- Create: `tests/test_paper_trading_repo.py`

### Step 1: Write failing isolation and uniqueness tests

Cover:

- creating a paper account from a source snapshot copies opening cash/positions but creates a new `PortfolioAccount` ID;
- paper fills later affect only the paper account;
- a source snapshot hash and as-of date are retained for audit;
- duplicate proposal ID, intent ID, client order ID, order ID, fill ID, or audit event key is rejected;
- terminal proposal/order/fill rows cannot be mutated;
- restarting and loading an existing paper account preserves state.

### Step 2: Add additive models

Add:

| Model | Required identity/state |
|---|---|
| `PaperAccountLinkRecord` | unique paper portfolio account; optional source account; source snapshot hash/date; created timestamp |
| `TradeProposalRecord` | unique proposal ID; source (`manual`/`consensus`); fixed proposal payload; status; expiry; timestamps |
| `OrderIntentRecord` | unique intent ID, proposal ID, client order ID; fixed payload; risk decision hash; worst-case CNY notional; timestamp |
| `PaperOrderRecord` | unique order ID/client order ID; intent; day-limit state; submitted/expiry/timestamps |
| `PaperFillRecord` | unique fill ID and one fill per order in V1; quote event identity; quantity/price/fees/taxes; ledger trade ID; timestamp |
| `TradingSafetyStateRecord` | unique scope key (`global` or `account:{id}`); mode, kill switch, reason, version, timestamp |
| `TradingAuditRecord` | unique event key; actor/source, entity, action, sanitized before/after JSON, timestamp |
| `PaperFeeProfileRecord` | unique paper account/version hash; effective date, canonical user-entered fee/tick policy JSON, active flag, timestamps |

Use unique constraints rather than read-then-write dedup alone.

### Step 3: Implement paper-account cloning

`PaperAccountService.create_from_snapshot(source_account_id, as_of)`:

1. obtains an average-cost source snapshot;
2. hashes the canonical snapshot payload;
3. creates a separate portfolio account with broker `paper`;
4. appends opening cash and positions using the ledger service;
5. creates the link and initial `LIVE_DISABLED` safety row in one transaction.

Require a reconciliation for the same as-of point and reject creation when it is `blocking`. The operation is idempotent for source account plus snapshot hash.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_paper_account_service.py tests/test_paper_trading_repo.py tests/test_portfolio_opening_state.py -q
git diff --check
```

Expected: source/paper isolation, immutable state, unique IDs, and restart pass. After explicit approval only:

```powershell
git add src/storage.py src/repositories/paper_trading_repo.py src/services/paper_account_service.py tests/test_paper_account_service.py tests/test_paper_trading_repo.py
git commit -m "feat: add isolated paper trading accounts"
```

---

## Task 3: Implement the Deterministic Risk Gate

**Files:**

- Create: `src/trading/risk_gate.py`
- Create: `src/services/trading_context_service.py`
- Create: `tests/test_risk_gate.py`
- Create: `tests/test_trading_context_service.py`

### Step 1: Write a rejection matrix before implementation

Use parameterized/subtest cases and assert stable reason codes for:

1. global or account kill switch;
2. state outside `PAPER_VALIDATION`/`PAPER_ELIGIBLE`;
3. non-paper account;
4. unsupported asset/market/side or non-whitelisted instrument;
5. missing/invalid lot, settlement, session, fee, FX, bid, or ask metadata;
6. stale/fallback-conflicted quote and evidence-hash mismatch;
7. incomplete/blocked/expired consensus proposal;
8. order notional CNY 1,000.01 or greater after conservative fees;
9. daily total CNY 3,000.01 or fourth submitted order;
10. insufficient cash or holdings;
11. A-share T+1 lot not yet available;
12. invalid buy lot and invalid odd-lot sell under the instrument policy;
13. market closed, price deviation above 2%, spread above 3%, or price outside/locked at the configured session limit;
14. same-symbol/side order submitted inside the 30-minute cooldown;
15. duplicate proposal/client order identity.

Add boundary accepts for exactly CNY 1,000, exactly CNY 3,000 cumulative, and third order. Use synthetic fee and FX profiles rather than assumed real CITIC rates.

### Step 2: Build a frozen risk context

`TradingContextService` resolves, at one as-of timestamp:

- paper account cash/positions/settled lots;
- instrument trading metadata from `PortfolioInstrument`;
- latest persisted bid/ask quote and quality;
- non-stale FX for CNY limit comparison;
- versioned user-entered fee profile;
- consensus/evidence status for consensus proposals;
- global/account safety state;
- today's existing intent/order reservations.

Return one immutable `RiskContext`; do not perform a network fetch from the gate.

### Step 3: Implement the pure fixed interface

```python
class RiskGate:
    def evaluate(self, proposal: TradeProposal, context: RiskContext) -> RiskDecision: ...
```

Evaluate every rule and return all applicable reason codes in stable order. `allowed=True` only when there are zero blocking reasons. Confidence or model prose never overrides a deterministic rule.

Instrument metadata drives settlement and lots. For example, a configured `t_plus_1` lot is unavailable until its next eligible exchange session; a configured `same_day` lot is available immediately. Missing policy blocks rather than guessing by asset name.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_risk_gate.py tests/test_trading_context_service.py -q
git diff --check
```

Expected: every reject code and exact hard-limit boundary passes. After explicit approval only:

```powershell
git add src/trading/risk_gate.py src/services/trading_context_service.py tests/test_risk_gate.py tests/test_trading_context_service.py
git commit -m "feat: enforce deterministic paper order controls"
```

---

## Task 4: Create Intents Atomically and Make Bypass Impossible

**Files:**

- Create: `src/services/order_application_service.py`
- Modify: `src/repositories/paper_trading_repo.py`
- Create: `tests/test_order_application_service.py`
- Create: `tests/test_order_limit_concurrency.py`

### Step 1: Write failing application and concurrency tests

Assert:

- an allowed proposal appends one intent, one paper order, and audit events;
- a rejected proposal appends a rejection audit but no intent/order;
- calling submit twice returns the same result and never duplicates rows;
- modifying context between preview and submit causes the transactional recheck to reject;
- two concurrent CNY 1,000 proposals with only CNY 1,000 remaining cannot both pass;
- a fourth concurrent daily order cannot be created;
- direct repository insertion without a signed risk-decision hash is rejected by repository/service invariants;
- no model/backend object is accepted as an intent factory.

### Step 2: Implement proposal creation

Manual and consensus-suggestion proposal APIs both construct the same immutable `TradeProposal`. For both sources, verify run ID, subject, evidence hash, complete/unblocked status, and expiry. Quantity and limit price remain visible user inputs in V1; do not derive an unapproved trading strategy.

### Step 3: Implement transactional submission

`OrderApplicationService.submit_to_paper(proposal_id)`:

1. opens the existing `portfolio_write_session()`;
2. reloads proposal and every `RiskContext` input inside that transaction;
3. invokes `RiskGate.evaluate`;
4. hashes the canonical decision plus context version IDs;
5. on rejection, appends audit/status only;
6. on acceptance, appends `OrderIntent`, reserves daily count/notional through the immutable intent, creates one `PaperOrder`, and appends audit;
7. commits once.

No public repository method may create an intent without the application service's decision payload and hash. Database unique constraints are the final concurrency guard.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_order_application_service.py tests/test_order_limit_concurrency.py tests/test_risk_gate.py -q
git diff --check
```

Expected: idempotency, transactional recheck, and racing-limit tests pass. After explicit approval only:

```powershell
git add src/services/order_application_service.py src/repositories/paper_trading_repo.py tests/test_order_application_service.py tests/test_order_limit_concurrency.py
git commit -m "feat: create guarded paper order intents"
```

---

## Task 5: Simulate Day-Limit Orders Without Look-Ahead

**Files:**

- Create: `src/trading/paper_broker.py`
- Create: `src/trading/fee_models.py`
- Create: `src/trading/market_replay.py`
- Modify: `src/repositories/paper_trading_repo.py`
- Modify: `src/repositories/portfolio_repo.py`
- Create: `tests/test_paper_broker.py`
- Create: `tests/test_paper_fill_ledger.py`

### Step 1: Write failing simulation tests

Use fixed persisted quote events and an invented fee profile. Assert:

- a quote at or before order submission never fills the order;
- the first later quote with positive bid/ask is the only eligible event;
- buy fills only when ask is at or below the limit; sell fills only when bid is at or above the limit;
- 5-basis-point adverse simulation slippage is applied but never violates the limit price;
- an unmarketable order waits and expires at session close;
- missing bid/ask waits rather than substituting last price;
- V1 creates one full fill or none, never a partial fill;
- fee-profile absence rejects submission before an order exists;
- processing the same quote twice returns the same order/fill state;
- a fill and its `PortfolioTrade` event commit together or both roll back.

### Step 2: Add versioned user-entered fee profiles

`fee_models.py` validates an account profile containing commission rate, minimum commission, transfer/levy/tax items by market/instrument/side, currency, and effective date. Store canonical inputs and a version hash. No production default claims to represent current CITIC or exchange fees. UI configuration arrives in Task 8; tests supply explicit synthetic profiles.

### Step 3: Implement replay and matching

`MarketReplay` yields persisted market events strictly after order submission in timestamp/ID order. `PaperBroker.simulate(order, event, fee_profile)` returns a typed match decision and does not touch a network or implement `ExecutionBroker`.

For eligible quotes:

- buy candidate = `ask × 1.0005`; fill at that candidate only when it is no greater than the limit;
- sell candidate = `bid × 0.9995`; fill at that candidate only when it is no less than the limit.

Round price/fees through the instrument's explicit tick/currency rules. If rounding metadata is absent, wait with a blocking diagnostic.

### Step 4: Post fills into the isolated ledger atomically

Use trade UID `paper:{fill_id}` and the paper account ID. Extend the portfolio repository with an in-session append path only as needed; do not call a service that opens a nested transaction. The order state, fill row, trade event, audit row, and projection invalidation share one transaction.

### Step 5: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_paper_broker.py tests/test_paper_fill_ledger.py tests/test_portfolio_immutable_ledger.py -q
git diff --check
```

Expected: no-look-ahead, limit, slippage, idempotency, and atomic-ledger tests pass. After explicit approval only:

```powershell
git add src/trading/paper_broker.py src/trading/fee_models.py src/trading/market_replay.py src/repositories/paper_trading_repo.py src/repositories/portfolio_repo.py tests/test_paper_broker.py tests/test_paper_fill_ledger.py
git commit -m "feat: simulate paper fills from persisted quotes"
```

---

## Task 6: Add Safety-State and Kill-Switch Operations

**Files:**

- Create: `src/services/trading_safety_service.py`
- Modify: `src/repositories/paper_trading_repo.py`
- Create: `tests/test_trading_safety_service.py`

### Step 1: Write failing transition tests

Allowed V1 transitions:

- `LIVE_DISABLED → PAPER_VALIDATION` after paper account, fee profile, and baseline reconciliation exist;
- `PAPER_VALIDATION → PAPER_ELIGIBLE` only with a passing acceptance report;
- either paper state or `LIVE_DISABLED → HALTED` immediately;
- `HALTED → LIVE_DISABLED` only through an explicit reset reason.

Assert `LIVE_CONFIRM_ONLY` and `LIVE_LIMITED_AUTO` are rejected with `live_execution_not_available` in every case. Assert an activated global kill switch rejects all account submissions and survives restart.

### Step 2: Implement append-audited transitions

State rows may update current state, but every attempt—accepted or rejected—appends a `TradingAuditRecord` containing old/new state, actor (`local_user` or `system`), reason, and result. Never accept a model as actor for safety transitions.

The kill switch has precedence over every other gate and can be activated even when database/provider health is degraded. Do not add an automatic resume.

### Step 3: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_trading_safety_service.py tests/test_order_application_service.py -q
git diff --check
```

Expected: V1 transition graph and persistent kill switch pass. After explicit approval only:

```powershell
git add src/services/trading_safety_service.py src/repositories/paper_trading_repo.py tests/test_trading_safety_service.py
git commit -m "feat: add paper trading safety state"
```

---

## Task 7: Measure a 30-Session Paper Acceptance Window

**Files:**

- Modify: `src/storage.py`
- Create: `src/services/paper_acceptance_service.py`
- Modify: `src/services/monitoring_orchestrator.py`
- Create: `tests/test_paper_acceptance_service.py`

### Step 1: Write failing acceptance tests

For each market represented by proposals/orders in the account, require 30 distinct official exchange sessions. Assert weekends/holidays do not count and duplicate close runs count once.

A passing report requires:

- 30 qualifying close-monitor sessions per represented market;
- zero accepted intents without a valid risk-decision hash;
- zero duplicate proposal/intent/order/fill identities;
- zero order/fill-to-ledger reconciliation differences;
- zero blocking portfolio reconciliations;
- at least one restart/idempotency drill in the window;
- at least one kill-switch rejection drill in the window;
- current full risk-gate regression result recorded as passing.
- at least one persisted data-disconnect fail-closed drill and one paper rejection/expiry drill in the window.

Profit, win rate, and drawdown are reported but do not determine pass/fail. Assert a losing but operationally correct window can pass and a profitable window with a bypass cannot.

### Step 2: Add validation records

Add:

| Model | Purpose |
|---|---|
| `PaperValidationDayRecord` | unique paper account/market/session; monitor run, ledger reconciliation, integrity status, metrics |
| `PaperAcceptanceReportRecord` | account, window endpoints, qualifying counts, rule results, metrics, pass/fail, immutable created timestamp |

The close lane creates or idempotently refreshes one daily validation record after all paper fills and ledger projections settle.

### Step 3: Implement report generation

`PaperAcceptanceService.build_report(account_id, as_of)` reads official sessions, validation days, trading audit, risk decisions, orders/fills, and reconciliations. It persists a canonical report hash. `TradingSafetyService` accepts only that exact passing report when moving to `PAPER_ELIGIBLE`.

`TradingSafetyService` also moves the paper account to `HALTED` when it observes a blocking reconciliation, an identity/invariant violation, permissions or instrument policy becoming unknown, or three consecutive matching/processing failures. Automatic halt is allowed; automatic resume is not.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_paper_acceptance_service.py tests/test_trading_safety_service.py tests/test_monitoring_orchestrator.py -q
git diff --check
```

Expected: exchange-session counting, operational gates, and profit-independent outcome pass. After explicit approval only:

```powershell
git add src/storage.py src/services/paper_acceptance_service.py src/services/monitoring_orchestrator.py tests/test_paper_acceptance_service.py
git commit -m "feat: add paper trading acceptance reports"
```

---

## Task 8: Expose Paper APIs Without Any Live Route

**Files:**

- Create: `api/v1/schemas/paper_trading.py`
- Create: `api/v1/endpoints/paper_trading.py`
- Modify: `api/v1/router.py`
- Create: `tests/test_paper_trading_api.py`
- Create: `tests/test_no_live_execution_surface.py`

### Step 1: Write failing API and negative-surface tests

Cover:

- create/list paper accounts;
- create/list proposal and submit it to paper after explicit confirmation field `confirm_paper=true`;
- list intents/orders/fills/audit;
- cancel a pending paper order;
- run current due paper matching against persisted quotes;
- get/update the user-entered fee profile;
- halt/reset/paper-state transitions;
- create/get acceptance reports;
- source account totals remain unchanged.

The negative test recursively inspects FastAPI routes and production Python modules. It must fail if a `/live`, real submit/cancel route, concrete `ExecutionBroker` implementation, CITIC/QMT trading SDK import, or broker order credential setting appears.

### Step 2: Add only `/api/v1/paper` routes

Required routes:

- `POST/GET /api/v1/paper/accounts`;
- `POST/GET /api/v1/paper/proposals`;
- `POST /api/v1/paper/proposals/{proposal_id}/submit`;
- `GET /api/v1/paper/intents`;
- `GET /api/v1/paper/orders`;
- `POST /api/v1/paper/orders/{order_id}/cancel`;
- `POST /api/v1/paper/run-match`;
- `GET/PUT /api/v1/paper/accounts/{account_id}/fee-profile`;
- `GET/POST /api/v1/paper/safety` and explicit halt/reset operations;
- `POST/GET /api/v1/paper/acceptance-reports`.

Do not expose arbitrary quote injection outside tests. `run-match` reads the normal persisted quote stream.

### Step 3: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_paper_trading_api.py tests/test_no_live_execution_surface.py tests/test_order_application_service.py -q
git diff --check
```

Expected: paper APIs pass and the negative surface remains empty. After explicit approval only:

```powershell
git add api/v1/schemas/paper_trading.py api/v1/endpoints/paper_trading.py api/v1/router.py tests/test_paper_trading_api.py tests/test_no_live_execution_surface.py
git commit -m "feat: expose paper trading API"
```

---

## Task 9: Build Today, Security, and Paper Workbench Pages

**Files:**

- Modify: `apps/dsa-web/src/App.tsx`
- Modify: `apps/dsa-web/src/components/layout/SidebarNav.tsx`
- Create: `apps/dsa-web/src/api/paperTrading.ts`
- Create: `apps/dsa-web/src/types/paperTrading.ts`
- Create: `apps/dsa-web/src/pages/TodayOverviewPage.tsx`
- Create: `apps/dsa-web/src/pages/SecurityWorkspacePage.tsx`
- Create: `apps/dsa-web/src/pages/PaperTradingPage.tsx`
- Create: `apps/dsa-web/src/components/paper/PaperAccountCard.tsx`
- Create: `apps/dsa-web/src/components/paper/ProposalForm.tsx`
- Create: `apps/dsa-web/src/components/paper/RiskDecisionPanel.tsx`
- Create: `apps/dsa-web/src/components/paper/OrderTimeline.tsx`
- Create: `apps/dsa-web/src/components/paper/SafetyControl.tsx`
- Create: `apps/dsa-web/src/components/paper/AcceptanceReport.tsx`
- Create: `apps/dsa-web/src/pages/__tests__/TodayOverviewPage.test.tsx`
- Create: `apps/dsa-web/src/pages/__tests__/SecurityWorkspacePage.test.tsx`
- Create: `apps/dsa-web/src/pages/__tests__/PaperTradingPage.test.tsx`
- Modify: `apps/dsa-web/src/App.test.tsx`
- Modify: `apps/dsa-web/src/components/layout/__tests__/SidebarNav.test.tsx`

### Step 1: Write failing page tests

Test that:

- `/today` summarizes current A/H session state, portfolio totals, active alerts, latest consensus, and paper state, ordering data faults, reconciliation failures, risk escalation, and strong model dissent before ordinary price movement;
- `/securities/:market/:symbol` combines quote quality, evidence, three opinions/judge, holding, risk, news, alerts, and paper proposal entry;
- `/paper-trading` clearly labels simulation, source versus paper accounts, 1,000/3,000/3 limits, fee profile status, risk decision, order/fill history, kill switch, and acceptance report;
- submit stays disabled until the user checks paper confirmation and the preview is allowed;
- blocked/rejected reason codes are translated to readable Chinese and remain visible after refresh;
- no button, label, API method, or route implies real submission;
- keyboard navigation and text labels work without relying on red/green color alone.

### Step 2: Implement the minimal route composition

Reuse existing portfolio, consensus, decision-signal, alert, and common components. Do not duplicate their data fetching or create a new design system. Today is an overview, Security Workspace is the per-instrument drill-down, and Paper Trading owns simulation actions.

Proposal entry requires explicit quantity and limit price. A consensus panel may prefill market/symbol and attach its run/evidence IDs, but it must not silently submit or choose quantity.

### Step 3: Verify frontend

Run:

```powershell
Push-Location apps\dsa-web
npm run test -- src/pages/__tests__/TodayOverviewPage.test.tsx src/pages/__tests__/SecurityWorkspacePage.test.tsx src/pages/__tests__/PaperTradingPage.test.tsx src/App.test.tsx src/components/layout/__tests__/SidebarNav.test.tsx
npm run lint
npm run build
Pop-Location
git diff --check
```

Expected: new page tests, routing, lint, and build pass.

### Step 4: Review checkpoint

Show the diff and verification output. After explicit approval only:

```powershell
git add apps/dsa-web/src/App.tsx apps/dsa-web/src/components/layout/SidebarNav.tsx apps/dsa-web/src/api/paperTrading.ts apps/dsa-web/src/types/paperTrading.ts apps/dsa-web/src/pages/TodayOverviewPage.tsx apps/dsa-web/src/pages/SecurityWorkspacePage.tsx apps/dsa-web/src/pages/PaperTradingPage.tsx apps/dsa-web/src/components/paper apps/dsa-web/src/pages/__tests__/TodayOverviewPage.test.tsx apps/dsa-web/src/pages/__tests__/SecurityWorkspacePage.test.tsx apps/dsa-web/src/pages/__tests__/PaperTradingPage.test.tsx apps/dsa-web/src/App.test.tsx apps/dsa-web/src/components/layout/__tests__/SidebarNav.test.tsx
git commit -m "feat: add Stock Desk paper workbench"
```

---

## Task 10: Document and Close the Paper-Only Gate

**Files:**

- Create: `docs/paper-trading.md`
- Create: `docs/trading-safety-boundary.md`
- Modify: `docs/CHANGELOG.md`
- Modify: `.env.example` only if a non-secret paper setting was introduced

### Step 1: Document the boundary and operator flow

Document account isolation, proposal → gate → intent → paper order → fill → paper ledger flow, all fixed limits, fee-profile requirement, no-look-ahead matching, T+1 metadata, kill switch, 30-session acceptance, and every excluded live capability. State clearly that `PAPER_ELIGIBLE` does not authorize real trading.

### Step 2: Run the full plan gate

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_trading_contracts.py tests/test_paper_account_service.py tests/test_paper_trading_repo.py tests/test_risk_gate.py tests/test_trading_context_service.py tests/test_order_application_service.py tests/test_order_limit_concurrency.py tests/test_paper_broker.py tests/test_paper_fill_ledger.py tests/test_trading_safety_service.py tests/test_paper_acceptance_service.py tests/test_paper_trading_api.py tests/test_no_live_execution_surface.py -q
Push-Location apps\dsa-web
npm run test -- src/pages/__tests__/TodayOverviewPage.test.tsx src/pages/__tests__/SecurityWorkspacePage.test.tsx src/pages/__tests__/PaperTradingPage.test.tsx src/components/paper src/App.test.tsx
npm run lint
npm run build
Pop-Location
git diff --check
```

Expected: all commands pass. Demonstrate rejection of CNY 1,000.01, CNY 3,000.01 daily total, the fourth order, stale evidence, unavailable T+1 quantity, and active kill switch.

### Step 3: Prove no live path exists

Run:

```powershell
git grep -n -E "class .*\(.*ExecutionBroker.*\)|/live|submit_live|place_order|qmt|xtquant|citic.*order" -- src api apps requirements*.txt pyproject.toml
```

Expected: only the `ExecutionBroker` protocol, negative tests, and explicit safety documentation appear. No production implementation, live endpoint, broker SDK, or order credential exists.

### Step 4: Final review checkpoint

Show full test output, `git status --short`, and `git diff --stat`. After explicit approval only:

```powershell
git add docs/paper-trading.md docs/trading-safety-boundary.md docs/CHANGELOG.md .env.example
git commit -m "docs: document paper trading safety boundary"
```

Do not enable or implement real execution as part of V1, even after the 30-session report passes.
