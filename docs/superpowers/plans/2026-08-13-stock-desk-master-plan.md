# Stock Desk Master Implementation Plan

**Status:** Historical design approved as of 2026-08-13. Section 8 contains proposed 2026-11-14 upgrade tasks pending Leader verification; it is not approval to enable live trading.

> **For implementation workers:** The 2026-11-14 upgrade uses Flow Kit standard + strict TDD with this plan and the existing design as equivalent artifacts; do not create a parallel workflow/specification. Use checkpointed execution and test-first behavior changes. Workspace policy overrides generic templates: do not invoke any `superpowers:*` skill unless the user explicitly asks, do not spawn subagents unless the user explicitly requests them, and do not commit without explicit user permission.

**Goal:** Evolve `daily_stock_analysis` into a Windows-local A/H-share analysis, immutable portfolio, alerting, and paper-trading workbench without adding any V1 real-order path.

**Architecture:** Preserve upstream FastAPI, React, SQLAlchemy, provider, scheduling, notification, and analysis paths. Extend the existing portfolio and alert domains behind focused services, persist frozen multi-model evidence and paper-order state, then add Windows credential/backup operations. Work is split into four independently reviewable plans so each phase leaves working software.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 + SQLite, pandas, exchange-calendars, LiteLLM, React 19, TypeScript 5.9, Vite 7, Vitest 4, Playwright, Electron, PowerShell.

## Global Constraints

- Upstream baseline is exactly `ZhuLinsen/daily_stock_analysis@3b98aa1d779a3525660b5bd95a2b297278808464` until a reviewed baseline update says otherwise.
- Single personal user on Windows; backend and Web API bind to `127.0.0.1` by default.
- A-shares and HK shares only for new Stock Desk flows; assets are stocks, ETFs/exchange-listed funds, convertible bonds, and cash.
- Holdings plus watchlist are limited to 20 instruments in V1.
- Intraday monitoring target is best-effort every 10 minutes; after-close deep analysis runs once per relevant market day.
- Market/news data spend is capped at CNY 100/month; LLM spend is tracked separately with a daily hard limit.
- Multi-model consensus requires at least three independent provider opinions; fewer than three is `incomplete`, never a fabricated consensus.
- Models may produce `TradeProposal`; only deterministic code may produce `OrderIntent`.
- V1 contains paper trading only. There is no concrete `ExecutionBroker`, no live-order endpoint, and no broker credential capable of placing orders.
- Future automatic limits are fixed initially at CNY 1,000/order, CNY 3,000/day gross absolute turnover, and 3 submitted orders/day.
- `.superpowers/`, real broker exports, databases, backups, logs, credentials, and screenshots used only for review must never be committed.
- Every task that changes SQLAlchemy metadata must advance `CURRENT_SCHEMA_VERSION`, append a `DatabaseSchemaMigration` description, and test both fresh-database creation and reopening an existing database.
- Follow upstream `AGENTS.md`: reuse existing modules, update `.env.example` and topic docs for config changes, update flat `[Unreleased]` changelog entries, run the affected validation matrix, and request permission before each commit.

---

## 1. Audited Baseline

The fixed upstream already provides these reusable paths:

| Existing capability | Primary paths | Planned treatment |
|---|---|---|
| Portfolio accounts, typed event tables, FIFO/average replay, FX and risk | `src/storage.py`, `src/repositories/portfolio_repo.py`, `src/services/portfolio_service.py`, `src/services/portfolio_risk_service.py` | Extend; do not build a parallel ledger |
| CITIC/other broker CSV parsing | `src/services/portfolio_import_service.py`, `api/v1/endpoints/portfolio.py` | Replace row-at-a-time commit with persisted staging + atomic batch commit |
| Portfolio Web page and API client | `apps/dsa-web/src/pages/PortfolioPage.tsx`, `apps/dsa-web/src/api/portfolio.ts` | Split the 1,683-line page into focused components while retaining routes |
| Quote quality metadata and fallback | `data_provider/realtime_types.py`, `data_provider/base.py` | Reuse and strengthen fail-closed gates |
| Frozen analysis context contract | `src/schemas/analysis_context_pack.py`, `src/services/analysis_context_builder.py` | Reuse as the shared evidence pack for independent models |
| Generation backend contract | `src/llm/generation_backend.py`, `src/llm/litellm_backend.py` | Reuse for provider-isolated opinions and anonymous judge |
| Alert rules, triggers, cooldown, notification attempts | `src/services/alert_service.py`, `src/services/alert_worker.py`, `src/repositories/alert_repo.py` | Extend with state versions, recovery events, and persistent outbox |
| Runtime scheduler | `src/services/runtime_scheduler.py`, `src/scheduler.py` | Extend with market-aware lanes and persisted cursors |
| React shell and routes | `apps/dsa-web/src/App.tsx`, `apps/dsa-web/src/components/layout/` | Reuse; add Today, Security Workspace, Paper Trading and Health routes |
| Electron/Windows packaging | `apps/dsa-desktop/`, `scripts/` | Reuse; add local credential and backup workflows |

## 2. Existing Repository Checkpoint (updated 2026-11-14)

原章节仅适用于 2026-08-13 的初始导入，现已过时。当前是有历史、有未提交工作的 Git 仓库；不再执行初始化、重新切换起点、覆盖环境或批量提交文档的旧步骤。历史上游起点保留在 Global Constraints，当前核查 HEAD 不替换该历史记录。

本次核查仓库为 `C:\Users\Administrator\Desktop\MouseWithoutBorders\Stock\Stock`，分支 `stock-desk`，HEAD `9440b2a4570834fc2c6e868f032c28bf732c867b`。后续开始前重新确认：

```powershell
git rev-parse --show-toplevel
git branch --show-current
git rev-parse HEAD
git status --short
git diff --stat
```

不得覆盖、清理、stash 或提交现有监控/共识/告警工作。保护范围见第 8.1 节。本次文档更新不授权提交，也不证明旧分计划全部完成。

项目 `.venv` 引用旧电脑 Python 路径，无法启动。后续由环境负责人建立新的隔离环境，不覆盖旧 `.venv`；依赖安装另行执行并保留解析结果。默认 Python 3.8.5 不作为项目基线。当前只有备用 Python 3.12 的小范围离线检查通过，证据和缺口见第 8.4 节。

## 3. Ordered Subplans and Exit Gates

The following is the historical V1 dependency order. Reuse implemented capabilities after verification; do not rerun completed implementation tasks blindly. The 2026-11-14 upgrade queue in section 8 first restores the baseline and closes current in-flight changes, then adds the reviewed integration slice; it does not waive these V1 exit gates.

1. [Ledger and Import Plan](./2026-08-13-stock-desk-ledger-import-plan.md)
   - Exit gate: duplicate CITIC import is idempotent; a batch is all-or-nothing; physical delete is replaced by reversal; average-cost snapshots rebuild from trades/opening positions; API and portfolio UI pass.
2. [Monitoring, Consensus and Alerts Plan](./2026-08-13-stock-desk-monitoring-consensus-alerts-plan.md)
   - Exit gate: market-aware light lanes run from persisted cursors; three independent opinions share one frozen evidence pack; incomplete consensus is explicit; alert recovery/outbox behavior survives restart.
3. [Paper Trading and Workbench Plan](./2026-08-13-stock-desk-paper-workbench-plan.md)
   - Exit gate: model output cannot bypass `RiskGate`; simulated orders obey A-share T+1 and instrument lot rules; 1,000/3,000/3 limits are enforced; acceptance report measures 30 actual trading days; no live adapter exists.
4. [Windows Security, Backup and Operations Plan](./2026-08-13-stock-desk-windows-security-backup-plan.md)
   - Exit gate: secrets resolve through Windows Credential Manager in personal-local mode; AES-256 backup restores into an empty directory; monthly restore drill is non-destructive; start/stop and health workflows pass on Windows.

### External acceptance inputs

Implementation may begin with synthetic fixtures and fake providers, but these inputs remain explicit release gates rather than guessed values:

- one locally sanitized sample of the file type the user's current CITIC app can actually export;
- confirmation whether HK holdings use Stock Connect or another CITIC channel, with currency/fee evidence from the export;
- the user's selected fallback quote/news services and configured model credentials;
- an existing external backup directory and a recovery passphrase retained by the user;
- QMT availability only when a later, separately approved live/read-adapter phase begins.

Until the first two items exist, CITIC/HK-specific rows with unknown semantics remain `needs_review`; they are never silently posted. Missing provider credentials disable only the associated provider. Missing backup setup blocks production import once the backup policy plan is enabled.

## 4. Cross-Plan Interfaces

These names are fixed across the subplans:

```python
# src/trading/contracts.py (created in plan 3)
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

```python
# src/services/consensus_service.py (created in plan 2)
class ConsensusService:
    def run(self, request: ConsensusRequest) -> ConsensusResult: ...
```

```python
# src/trading/risk_gate.py (created in plan 3)
class RiskGate:
    def evaluate(self, proposal: TradeProposal, context: RiskContext) -> RiskDecision: ...
```

```python
# src/security/secret_store.py (created in plan 4)
class SecretStore(Protocol):
    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str) -> None: ...
    def delete(self, key: str) -> None: ...
```

No subplan may rename these interfaces without updating every dependent plan and the approved design.

## 5. Integration Checkpoints

At the end of every task:

1. Run the task-specific test named in the subplan.
2. Run `python -m py_compile` on changed Python files.
3. If API types changed, run the relevant backend API tests and `npm run build`.
4. Run `git status --short` and `git diff --check`.
5. Present the diff summary and verification result to the user.
6. Commit only after the user explicitly permits it; use the exact English message in the subplan.

At the end of every subplan:

```powershell
& .\.venv\Scripts\python.exe -m pytest -m "not network" -q
Push-Location apps\dsa-web
npm ci
npm run lint
npm run test
npm run build
Pop-Location
```

Expected: all offline backend tests, frontend tests, lint, and build pass. Run `./scripts/ci_gate.sh` through Git Bash before a PR when available.

## 6. Final V1 Release Gate

- [ ] Anonymous CITIC fixtures import atomically and re-import as duplicates.
- [ ] Opening positions and reversals rebuild identical projections after restart.
- [ ] A/H stocks, ETF/funds, convertible bonds and cash appear with explicit market/currency/lot metadata.
- [ ] Stale or conflicting quotes create data warnings and cannot reach `OrderIntent`.
- [ ] Three provider opinions, dissent, invalidation conditions, evidence hash, model IDs and cost are persisted.
- [ ] Four alert families, dedupe, hysteresis, recovery, station inbox and WeCom outbox are demonstrated.
- [ ] Paper fills obey cash, holdings, A-share T+1, lots, market hours, slippage and fees.
- [ ] Hard limits reject order 1,001 CNY, fourth daily order, and daily gross turnover above 3,000 CNY.
- [ ] Process restart creates no duplicate import, alert, notification, proposal, intent or paper order.
- [ ] Backup can restore to a fresh directory and reproduce ledger/consensus/order counts and portfolio totals.
- [ ] Search proves there is no concrete live broker or live-order API:

```powershell
git grep -n -E "class .*ExecutionBroker|/live/orders|submit_live_order|place_live_order" -- src api apps tests
```

Expected: only protocol/interface documentation or explicit “not implemented” tests; no executable live submitter.

## 7. Rollback Strategy

- Each task is isolated behind new tables, services, endpoints, or additive fields where possible.
- Database changes are backed up before migration; a failed migration must leave the previous database intact.
- Frontend routes can be hidden without deleting stored ledger or analysis records.
- Alert and scheduler additions have explicit enable flags defaulting off during rollout.
- Paper trading can be disabled by setting safety state to `LIVE_DISABLED`; no real funds are reachable in V1.
- Upstream can be compared at any time with `git diff upstream/main...stock-desk`, while the pinned start commit remains recorded in this plan.

## 8. 2026-11-14 升级任务增补（待 Leader 核对）

本节任务依据唯一设计文件第 21 节，不是另一个规格。Wren 只修改这两份文档；Compass 提供四库研究结论，Muse 提供 UI 方案，Leader 汇总核对后再分配实现。本节不重新授予真实交易、发送通知或运行自动化主入口的权限。

### 8.1 保护范围与当前工作

核查前有 13 个已修改文件，tracked diff 为 +383/-5，另有 11 项未跟踪文件/目录记录（目录内文件未展开计数）。当前功能是共识 API/UI、监控历史/健康及告警状态展示；新增 API 含手动执行，不可把它们作为只读 smoke 调用。

保护的修改文件：`api/v1/router.py`；Web `src/api/alerts.ts`、`src/types/alerts.ts`、`src/components/alerts/AlertTriggerHistory.tsx`、`src/pages/AlertsPage.tsx`、`src/pages/DecisionSignalsPage.tsx` 及这两个页面的测试；`docs/CHANGELOG.md`、`docs/alerts.md`、`docs/analysis-context-pack.md`；`src/repositories/consensus_repo.py`、`src/repositories/monitoring_repo.py`。

保护的未跟踪内容：`api/v1/endpoints/{consensus,monitoring}.py`、`api/v1/schemas/{consensus,monitoring}.py`、Web `src/api/{consensus,monitoring}.ts`、`src/types/{consensus,monitoring}.ts`、`src/components/consensus/`、`tests/test_consensus_api.py`、`tests/test_monitoring_api.py`。只有原负责人收口后，Leader 才能协调共享文件合入。

### 8.2 第一阶段依赖顺序与文件归属建议

以下角色尚未表示任务已实际派发。同一文件只有一个写入者；特别是 base.py、router.py、storage.py、依赖配置及 CHANGELOG 必须串行集成。

| 顺序/负责人角色 | 交付及具体文件范围 | 前置条件与验收 |
|---|---|---|
| U0 环境负责人、测试负责人 | 新隔离 Python 3.12 环境；现有基线测试，前端失败定位 | 不覆盖旧环境、不改变数据；核心依赖可导入，测试故障与产品故障分开记录 |
| U1 当前监控/共识负责人 | 8.1 全部在制文件 | 收口现有功能并解释 DecisionSignalsPage 失败；其他成员不借此升级改动这些文件 |
| U2 后端数据负责人 | 新 `data_provider/adata_fetcher.py`、`tests/test_adata_fetcher.py`；`src/services/stock_service.py`、`api/v1/endpoints/stocks.py`、`api/v1/schemas/stocks.py`；新 `tests/test_stock_history_quality.py` | Compass 确认版本、复权/单位/市场；标准化和错误/fallback 测试先 RED，再 GREEN；沿用 history endpoint |
| U2 集成人 | `data_provider/base.py` 的最小注册变更、依赖声明；必要时配置入口及 `.env.example` | 不改默认已工作的来源优先级；缺可选依赖仍可启动；无业务表迁移，不碰 storage.py |
| U3 前端负责人，Muse 设计 | `apps/dsa-web/src/api/stocks.ts`；拟新 `src/components/watchlist/StockHistoryQuality.tsx` 及其测试；在 `src/components/watchlist/HomeStockWorkspace.tsx` 接最小入口，更新对应已有测试 | 先冻结 history 的追加 metadata 契约；具体展示位置待 Muse 核对；不得把分析历史趋势抽屉误当 K 线图，不改 Alerts/DecisionSignals |
| U4 测试负责人 | U2/U3 合同测试与真实页面验收证据 | U0/U1 收口后再集成；离线成功、fallback、陈旧/空数据、全部失败四条路径可复现；外部源实际读取单独验证 |

首个可运行切片：选择一个 A 股 → 既有 stocks history API → AData 日线适配与现有 fallback → 工作台看到真实日线数据及来源/时效/质量。无需新页面框架、LLM、通知或交易。缺包或来源失败时明确展示原因，不使用占位行情。验收必须贯穿 provider/service/API/UI，不能仅验 import。

首片无行情在线可用证据时，只能报告“离线合同通过”，不能报告已运行联调完成。新的前端组件名称是文件归属建议，最终由 Muse/前端在同一计划核对，不能另起平行 UI 规格。

### 8.3 后续整合任务及独立门禁

| 任务/负责人角色 | 文件归属建议 | 依赖、验证与限制 |
|---|---|---|
| U5 Market 复用，后端与前端负责人 | Stock `src/services/screening/` 中与候选状态/热点相关的最小模块；既有 StockScreeningPage；具体文件在逐项映射后分配 | 原项目只读保持可用；核对证券 ID、run_date、策略版本、状态覆盖及许可证；不要复制 Market 的硬编码存储路径或通知器 |
| U6 QuantStats，组合负责人 | 新 `src/services/portfolio_analytics_service.py`、对应测试；现有 `portfolio_performance_service.py`、portfolio API/schema 由同一负责人维护 | 先补日历一致的每日估值和现金流中和，再输出绩效；独立固定样本核对回撤/风险指标，缺数据明确不可用。不得替换原 TWR/XIRR/账本 |
| U7 VectorBT，研究负责人 | 新 `src/services/strategy_backtest_service.py`、对应测试；策略研究 API/schema 待输入输出冻结后登记 | 固定数据/参数/费用/滑点/版本，检验未来函数与交易约束；保留现 `/backtest/run` 历史建议评估语义，结果不能自动变成订单 |
| U8 Qlib，研究负责人 | 拟新 `scripts/research/qlib_experiment.py`、冻结结果契约测试；screening 导入边界由选股负责人持有 | Compass 确认 Windows/依赖后使用隔离环境；训练/验证/测试时间隔离、简单基线及独立样本外评估；结果必须标注时点和版本，不能加载任意上传的可执行模型 |
| U9 模拟交易，交易负责人 | 沿用 paper-workbench plan 的 `src/trading/`、paper API/schema/tests | 当前尚未实现；账户隔离、确定性风控、幂等、重启与故障恢复先行；不得把四库接入成功当作交易验收 |
| U10 券商适配，待 Leader 分配 | 先补原设计的券商信息与执行合同，具体 SDK 文件在券商确认后登记 | 先只读对账/仿真，再进入明确授权的实盘验收。部分成交、未知状态、撤单竞态、鉴权和急停不能沿用模拟盘简化 |

`api/v1/router.py`、`src/storage.py`、依赖/配置及 `docs/CHANGELOG.md` 始终由指定集成人单独持有。新增模型必须推进 schema version、迁移记录及空库/旧库副本测试。当前 schema version 是 `2026-09-09-stateful-alert-outbox`；使用前重新核实。

### 8.4 已运行基线与可复现命令

2026-11-14 首轮核查结果（本次文档补充引用原结果，未重复运行整套检查）：

| 检查 | 结果与解释 |
|---|---|
| 项目 `.venv/Scripts/python.exe --version` | 失败，引用旧用户目录下不存在的 Python；默认 Python 为 3.8.5 |
| 备用 CPython 3.12.13 import 探测 | pytest/fastapi 可发现；sqlalchemy/pandas 及 adata/quantstats/vectorbt/qlib 不可发现；未安装依赖 |
| 备用 Python unittest 收益数学 | 5/5 通过，包括 TWR 入金中和、XIRR 已知解和无解处理 |
| api/src/data_provider 的 AST parse | 312 文件通过；仅语法，不证明导入/运行 |
| Web TypeScript | `tsc -b --noEmit --incremental false` exit 0；不是 Vite 构建 |
| Web 三文件 Vitest | 69 通过、1 失败，exit 1；AlertsPage/ConsensusPanel 文件通过；DecisionSignalsPage 的 expired signal refresh 用例在第 807 行找不到 timeline-click-90，伴随 act/localstorage 警告；根因未定位，不能归因于某个已有改动 |
| git diff --check | exit 0，只有 LF/CRLF 提示 |

已验证存在的备用 Python 路径仅用于这台机器的证据重放，不写入产品配置：

```powershell
$baselinePython = 'C:\Users\Administrator\AppData\Roaming\uv\python\cpython-3.12.13-windows-x86_64-none\python.exe'
& $baselinePython -B -m unittest tests.test_portfolio_performance_math -v
& $baselinePython -B -c "import ast,pathlib; files=[p for root in ['api','src','data_provider'] for p in pathlib.Path(root).rglob('*.py') if '__pycache__' not in p.parts]; [ast.parse(p.read_text(encoding='utf-8-sig'),filename=str(p)) for p in files]; print(len(files))"
Push-Location apps/dsa-web
& .\node_modules\.bin\tsc.cmd -b --noEmit --incremental false
& .\node_modules\.bin\vitest.cmd run src/pages/__tests__/AlertsPage.test.tsx src/pages/__tests__/DecisionSignalsPage.test.tsx src/components/consensus/__tests__/ConsensusPanel.test.tsx
Pop-Location
git diff --check
```

后续 U2/U3 的离线验收命令（新测试文件随实现创建；不是已通过证据）：

```powershell
# $upgradePython 指向 U0 验证后的新隔离环境，必须已具备测试依赖。
& $upgradePython -B -m pytest tests/test_adata_fetcher.py tests/test_stock_history_quality.py -q -m 'not network'
Push-Location apps/dsa-web
& .\node_modules\.bin\vitest.cmd run src/components/watchlist/__tests__/StockHistoryQuality.test.tsx src/components/watchlist/__tests__/HomeStockWorkspace.test.tsx
& .\node_modules\.bin\tsc.cmd -b --noEmit --incremental false
Pop-Location
```

测试必须用固定样本/假 provider，禁止外部行情、LLM、通知、真实数据库和券商副作用。完整依赖环境恢复后再执行关联 API、迁移及原有回归；实际页面、外部数据、Vite/Electron 构建、全量 pytest 本轮未验证。

### 8.5 回滚、交接与待核对项

- 首片退回旧 provider 注册和调用路径即可恢复原行情能力；移除可选依赖前先撤掉其导入，不回滚无关代码。
- 不在共享工作区用 reset/clean/stash 处理回滚。新增持久化变更先备份、验证旧库副本，已记账事件只冲销，不删除。
- 研究结果可撤下展示，不能改写原账本；实盘代码回滚不会撤销真实成交，先停止新单并对账在途委托。
- Leader 待核对：Compass 四库版本/许可/字段与交易语义结论，Muse 最小展示位置，当前在制改动的实际负责人，券商正式接口和权限。上述未定事项不阻断本次文档交付，但对应实现不得伪装已获验收。
- 核查附件：`C:\Users\Administrator\.openmausbot\workspaces\ab2af609-1d7c-4e75-adaa-8f2a720f4a9e\stock-upgrade-engineering.md`，只作证据，不是第二份规格；与本次已核对的 history 契约不同的早期建议，以设计第 21 节和本计划为准。
- 本轮只维护这两份既有中文工程记录，无对应英文镜像；未改 README 或保护中的 CHANGELOG。

### 8.6 研究验收映射与 U0/U2 实施启动

2026-11-14 Leader 分配 U0/U2 实施，Wren 独占 U2 文件和两份主文档。原先“用户明确实盘”转述已撤回，V1 仍为模拟交易。研究附件 `stock-upgrade-research.md` 是验收输入，不是平行规格。Compass 报告现有历史评估 28 项通过及 stop=95、next high=90 的不可能成交价反例，Leader 报告独立复现；Wren 尚未重跑，不将其算作本人测试结果。旧引擎保留目标触达评估语义，新交易模拟必须阻断该反例。

| 验收 | 归属任务与约束 | 当前状态 |
|---|---|---|
| E01 防未来函数 | U7/U9：收盘后信号不以当日收盘成交；改未来数据不改此前决策 | 待实现/验证 |
| E02 复权 | U2 先披露/校验口径，U6/U9 验证拆股资产守恒、信号版本冻结 | U2 待测试；后续部分未实现 |
| E03 交易日/停牌 | U2 不将缺数据解释为停牌；U7/U9 分离交易所日历、个股可成交与效果窗口 | 待验证 |
| E04 涨跌停/可卖 | U9：按品种/生效日规则保守处理日线成交及 T+1 | 待实现 |
| E05 跳空/双触发 | U7/U9：禁止95成交于high90整日bar，双触发保留歧义及保守约定 | 已报告反例；新模拟待实现 |
| E06 费用资金 | U9：测试20000现金、100股100买110卖、双边0.1%，末净值20979；覆盖不足费用现金 | 待实现，测试数值非券商费率 |
| E07 幂等与重叠 | U5/U9：重复信号/成交去重，共享资金冻结，不能平均信号收益代净值 | 待验证 |
| E08 净值报告 | U6：100→110→99 对应收益0.1/-0.1、累计-1%、回撤10%；入金中和 | 待补完整估值与报告验收 |
| E09 基准缺失 | U6/U7：日期币种频率对齐，重复/非有限值拒绝，覆盖率可见，零序列不可定义指标不伪造 | 待验证 |
| E10 Qlib 隔离 | U8：训练处理器不读测试；跨区间标签 purge；冻结数据/股票池/种子 | 待实现 |
| E11 数据源故障 | U2：超时有界，实际底层来源和降级原因可见，字段/复权/单位冲突拒绝 | 本次实施重点，尚未通过 |
| E12 模拟状态 | U9：重复、部分成交、撤单竞态、未知结果、重启的幂等与守恒 | 待实现；只能模拟适配器 |

AData 发行候选已从 PyPI 官方 JSON 查得 2.9.5，wheel SHA256 为 `f9dc5d276f8771cf5a5f11fb81c6d97a00d188e20cfcef67022f210c8b23cbf1`。这仅是发行物定位，尚未完成本机安装、发行源码/API/单位核验或行情烟测，不能标为已集成。U0 在独立环境完成后继续严格逐项 RED/GREEN，结果追加本节；已有在制文件保持保护。

### 8.7 2026-11-15 从起点复核与续做顺序（Leader）

用户本轮要求“继续，从一开始顺这个步骤，看看之前有哪些步骤没完成的，优化完善”。继续已授权的升级和原有 V1 模拟交易边界，不重新立项，不把此要求解释为真实资金下单授权。原始请求已回读：结合未完成 Stock 与四库，由三组配合升级选股交易平台。

本轮先核对工作树、既有四份分计划、研究/设计附件及中断代码。以下区分磁盘事实、历史报告和实际验收；未通过的门禁不因文档或测试文件存在而勾选。

| 起点/步骤 | 本轮可核对证据 | 尚缺的验收与下一步 |
|---|---|---|
| 需求与主流程 | 原设计、主计划和四份分计划均存在；V1 仍明确模拟盘 | 沿用现有事实源；本节为续做入口，不另建进度/规格体系 |
| 原计划1：账本与导入 | ledger/import/opening/reconciliation/performance 服务或测试文件存在 | 重新核对原分计划全部任务的代码映射及测试证据；重复导入、批次原子性、冲销、重启重算不得凭文件名视为通过；真实导出样本仍属外部发布门禁 |
| 原计划2：监控/共识/告警 | 仍有受保护的 tracked/untracked 在制改动 | 既有前端失败只有历史报告，需定位当前状态；离线核对独立意见、不完整状态、重启去重及 outbox，禁止真实模型调用或发送通知 |
| U0 环境 | 仓库仅看到原 .venv；前次隔离安装进度不能证明可用 | 核实已建环境准确路径和进程状态，完成核心导入及离线基线；不覆盖旧环境或重复安装同一路径 |
| U2 AData 首片 | adata_fetcher.py、两个新测试、service/schema/endpoint 改动已落盘；base.py 无 AData 注册命中 | 补注册、固定可选依赖、真实 manager fallback 与 API 序列化合同、缺包/超时/空数据/冲突覆盖；已有 RED/GREEN 仅为中断报告，需核验记录并复跑，不能补造 RED |
| U3/U4 界面与联调 | stock-upgrade-design.md 已存在，stock-upgrade-ui-handoff.md 本轮不存在 | Muse 续交指定工作台最小设计；接口冻结后才安排前端实现，之后再做真实页面与独立验收；不可把静态设计算运行效果 |
| U5 Market 复用 | 研究附件已指出候选时间与评分语义限制 | 逐能力核对已有实现与差距，再做字段/许可映射及固定样本验证；保持 D:\Market 原项目可用 |
| U6/U7/U8 四库后续 | 研究输入存在，未见端到端验收证据 | 先统一可追溯数据、可成交规则和每日净值，再验证 QuantStats/VectorBT；Qlib 独立研究；修正 gym/DataFrame/依赖求解的过强研究结论 |
| 原计划3/U9 模拟交易 | src/trading 目录本轮未列出，原分计划仍在 | 核对替代实现后再判断缺项；风控、资金持仓、T+1/手数、费用、幂等和重启依次验收；95>high90 反例必须阻断；30个真实交易日观察不能用离线样本替代 |
| 原计划4：Windows安全与备份 | 分计划存在；未取得运行验收证据 | 核对网络边界、凭据管理、空目录恢复及非破坏演练；只用临时合成数据测试，不接触秘密或真实库 |

本轮分工以实际派发回执为准：Leader 统筹和独立验收；后端续做者接管已停止的 U0/U2，独占对应代码、共享注册/依赖及两份主文档；独立测试者只读核对原四分计划及已有前端失败；Compass 负责研究勘误；Muse 负责缺失的最小界面交接。其他任务不得同时写上述共享文件。后端接管后 Leader 不并写主文档；保护中的 router/storage/CHANGELOG/告警共识监控文件仍不在该接管范围。

推进门禁：先取得 U0/U2 可复现合同与回归结果，再安排 U3；原计划的账本和监控基础门禁未关闭前，不把后续模拟/绩效/整体平台标为可交付。实现发现重大范围或合同分歧时回到原规格处理。完成状态必须附命令、退出码、验证范围和未验证项；限额、取消、仅启动安装都不计完成。

### 8.8 2026-11-15 下游结果复核与阻塞调整（Leader）

本节接续8.7，不重新立项。Pickle明确未改代码、未运行测试，其任务虽然返回completed，U0/U2仍未完成。该成员报告其执行环境缺文件/命令能力；Leader本线程已实际读取主仓和运行命令，不能把成员能力限制泛化为主机不可操作。Wren停止、Pickle未执行后，释放其两份主文档和U0/U2文件独占；Leader暂接主文档与后端协调权，环境恢复单独串行交接。

本轮Leader独立核对：分支仍为stock-desk，工作树32项在制内容；根AGENTS及原Flow Kit规则已读。仓内只列出旧`.venv`，未见python/uv/pip安装进程；旧解释器`--version`实际exit 1，提示旧用户目录Python不存在。指定CPython 3.12.13可启动，但模块发现探测缺pandas/sqlalchemy（仅发现，不是完整导入验收）。`data_provider/base.py`无AData注册；`src/trading`、`src/security`及下面两份监控文档确实不存在。未读取秘密、真实库或运行主调度。

| 返回成果 | 本轮采纳范围 | 尚未关闭的门禁 |
|---|---|---|
| Onyx只读审计 `stock-upgrade-audit-evidence.md` | 已读证据；原计划1有8项实现/文档映射，计划2第9项在制、第10项缺`docs/stock-desk-monitoring.md`和`docs/model-consensus.md`；计划3/4分别10/11项相关实现缺失 | 审计报告5项数学测试通过、前端69过1败是Onyx本次运行记录，非Leader重跑；账本/监控后端与实际页面仍未验收；不能用Task计数推导功能通过 |
| Compass研究第8节及来源第10节 | 已读修订：gym源码包不是已知安装失败；旧目录不是运行证据；依赖取交集；Qlib指定版本有DataFrame入口；`size=np.inf`须按资金规则解释；许可按具体用途；wheel不等于可运行 | 未安装或验四库兼容；U0/U2不为研究库升级全平台；U6等连续每日净值，U7固定资金/成交约束，U8独立数据与样本外验证；研究核查由Compass负责，不冒充Leader独立上游核验 |
| Muse `stock-upgrade-ui-handoff.md` | 已回读114行附件及其字段/插入点；独立“查看日线”不依赖分析报告，使用真实表格及来源/时间/复权/单位/质量；H01—H11作为U3/U4输入 | 仅静态设计；API未冻结，前端方法/面板未实现，真实窄屏/键盘/切股竞态尚未验证；热点评分示意和历史评估语义不能冒充行情/成交绩效 |

Leader已核对失败测试片段：`DecisionSignalsPage.test.tsx`的expired signal refresh用例未覆盖近期createdAt/updatedAt，沿用固定旧日期。Onyx已报告90天过滤导致timeline-click-90缺失。修复只限定此用例的时间夹具，保留产品90天规则及共识在制改动；先复现后修改，给出同命令GREEN和三文件回归，不为消除失败改断言或产品窗口。

接续责任与验收（以实际派发回执为准）：

- Tuli接U0：唯一环境写者，新任务隔离环境，不覆盖旧`.venv`或改系统包；先核实既存环境/安装状态。只安装核心测试/服务依赖，提供确切解释器、版本清单、`pip check`、真实核心导入及离线账本/监控/AData测试的退出码。现有测试失败如实分为环境/实现，不要求伪装全绿。AData可安装选定2.9.5，但本轮不加注册、不改源代码、不装QuantStats/VectorBT/Qlib、不启动调度或通知。环境就绪后交Leader接U2。
- Onyx接明确返工：仅独占`apps/dsa-web/src/pages/__tests__/DecisionSignalsPage.test.tsx`中上述用例夹具和原审计附件的追加证据；复现→最小修复→三文件回归。不得覆盖同文件已存在的共识mock/断言，不改产品源码、共享依赖、主文档或CHANGELOG；本次修复后由Leader核对diff，不能再称本改动的独立审查者。
- Leader保持唯一主文档写者；U2待U0返回后继续注册/可选依赖/真实manager降级/服务/API合同，之后才安排Maple接U3、Muse复验。重要合同由未参与实现的成员独立审查。计划3模拟交易、计划4安全备份仍是V1必做，不能因四库排期而遗漏，也不能在当前首片中随意扩写。

本轮只更新原主计划；研究/设计/审计附件是证据输入，不建立平行规格。无代码测试结论因本节而自动转绿；真实中信导出样本、外部备份位置与30交易日观察继续单列外部验证，不伪造。实盘未接入、未启用。

### 8.9 2026-11-15 环境与测试返工验收、U2接续（Leader）

下游结果返回后，Leader已回读环境证据、审计附件第11节、研究勘误及界面交接，核对当前主仓仍为stock-desk、工作树32项。Pickle未实施的结论不变；不将任务返回done视为后端完成。

- U0定向环境恢复已取得证据：唯一隔离环境为 `C:\Users\Administrator\.openmausbot\workspaces\ab2af609-1d7c-4e75-adaa-8f2a720f4a9e\.stock-upgrade-venv`。Tuli记录Python 3.12.13、116项包清单、31个本地模块导入及16文件168项离线测试（45账本+112监控共识告警+11行情）通过；这仅覆盖所列文件，不等于全量测试或服务启动验收。Leader本轮独立执行该环境 `python --version` 和 `python -m pip check`，均exit 0，输出Python 3.12.13及No broken requirements found。
- Leader在主仓独立执行上述环境 `python -B -m pytest tests/test_adata_fetcher.py tests/test_stock_history_quality.py -q -m 'not network'`，11 passed in 10.03s，exit 0。残余pytest-asyncio默认loop scope弃用警告不影响本次通过。现有11项仅是已有适配器与服务/API合同基线，不能证明尚未实现的注册、真实manager降级或在线行情。
- 前端日期夹具修复接受：Leader核对完整diff，本次仅为expired signal refresh用例增加近期createdAt/updatedAt两行，既有10行共识改动仍保留，产品90天窗口和断言未改。Onyx附件记录有效RED→GREEN与三文件70/70、exit 0；Leader未重复执行70项。本次不改变产品界面，真实页面仍待验收。
- 研究勘误与114行UI交接作为既有规格输入保留；研究未替代安装实测，静态UI交接未替代运行验收。无须再派同一轮研究或重复恢复环境。

本轮再查 `data_provider/base.py` 仍无AData注册，U2未闭合。后续按真实派发回执由具备本机执行能力的Tuli串行接续U2，使用现有隔离环境，不重建、不装后续重库；先完成注册/固定可选依赖、真实manager fallback、provider→service→API合同、失败与元信息语义，再交Leader独立验收并冻结接口，随后Maple实现U3、Muse复验。Tuli本次文件范围仅U2相关provider/注册、service、stocks endpoint/schema、对应测试及必要可选依赖声明；Leader继续独占两份主文档，Tuli另交证据附件，不并写计划。Wren/Pickle保持停止，其他在制文件保护。

剩余次序不变：计划2 Task9/10收口（含两份缺失文档）→原计划3模拟盘及计划4安全备份→可信每日净值和后续研究库，按依赖推进。原计划1/2定向后端测试已有本轮运行记录，但全部原验收项、API/SQLite集成和运行页面仍须按映射核对，不能把168项数字当整套V1通过。实盘、真实通知、LLM消耗、真实库和外部观察仍未启用或冒充验收；95>high90反例仍是新撮合必须关闭的门禁。

### 8.10 2026-11-16 U2 独立复核与定点返工（Leader）

Leader 已读取实际 U2 源码、四份测试及证据附件。附件实际位置为 `C:\Users\Administrator\.openmausbot\workspaces\ab2af609-1d7c-4e75-adaa-8f2a720f4a9e\stock-upgrade-u2-evidence.md`；Tuli 回传末尾目录 ID 为笔误，不依该错误路径重建附件。主仓分支仍为 stock-desk，当前 36 项在制变更全部保留。

- 独立复跑：在主仓用既有隔离环境执行 `python -B -m pytest tests/test_adata_fetcher.py tests/test_stock_history_quality.py tests/test_adata_manager_registration.py tests/test_adata_provenance.py -q -m 'not network'`，38 passed、4 warnings、9.53s，exit 0。注册、优先级、真实 manager 降级及服务/API 序列化已有离线证据；这不等于全部边界正确，也不等于在线成功。
- 阻断一：固定 `_today=2026-11-15`（周日），直接调用 `_evaluate_freshness('2026-11-12','available')` 及未来日期 `2026-11-20`，两者均实际输出 current（探针 exit 0）。无条件宽限一个交易日会掩盖缺少周五行情，未来日期也被接受。须改为基于带时区时钟、交易所已完成 session 的保守判定；无法判断返回 unknown。补盘前/盘中/收盘后、周末、节假日、未来日期与日历不可用的固定时钟测试，不能继续把错误 current 写进预期。
- 阻断二：合成 qfq 日线 open=10/high=12/low=9/close=10、volume=100 股、amount=50000 元，通过结构与来源字段后实际抛出 conflicting_volume_unit。成交额/成交量是成交口径，不能无条件与前复权价格直接比较来证明单位冲突。此为合成反例，不宣称真实证券已取得该行情。单位依据保留固定发行源码及显式单位冲突检查；没有同口径价格证据时不得用该比值拒绝 qfq 行情或推断单位。
- 验证缺口：所谓缺可选包测试屏蔽的是本地 `data_provider.adata_fetcher` 模块，而非第三方 `adata` 包；实际适配器只在子进程导入 SDK。应真实模拟缺 adata 的边界，确认不破坏旧源启动/成功、不谎报已安装和缺失原因，不能用当前测试替代该验收。
- 证据强度需更正：单次 HTTP 502 只证明本次请求失败，尚不能唯一归因于本机出口或排除服务端/代理/瞬时故障；在线真实 K 线仍未验证。附件还需纠正新增文件计数及整体 checkout 回滚建议，避免在当前 dirty 工作树误撤前序改动。

本轮 U2 判定为“离线主体已接通、边界返工中”，接口语义暂不冻结，不启动 U3 页面实现。由 Tuli 在原 U2 文件范围定点修正并补实际 RED/GREEN；Leader继续独占设计/主计划与 CHANGELOG，不新建规格、不重复派研究或恢复环境。返工通过后再安排 Maple 接页面、Muse 验证真实界面；监控收口、模拟交易、安全备份、每日净值与后续研究库的原缺项继续保留。

### 8.11 2026-11-16 返工复验及证据收口（Leader）

Leader 本轮读取返工源码、五份相关测试与尚未更新的 U2 附件；分支 stock-desk，工作树37项，未撤销任何在制改动。沿用原 Flow Kit standard/strict TDD 和既有规格，不初始化新的流程文件。

- 独立运行现有隔离环境 `python -B -m pytest tests/test_adata_fetcher.py tests/test_stock_history_quality.py tests/test_adata_manager_registration.py tests/test_adata_provenance.py tests/test_fetcher_source_optimization.py -q -m 'not network'`：68 passed、4 warnings、4.77s，exit 0；另有 pytest-asyncio 配置弃用提示。固定时钟的新鲜度反例、原 qfq 比值反例、第三方缺包路径已纳入通过范围，不将其等同于线上行情验证。
- 尚需收敛同一单位契约：适配器仍以整根 OHLC 都非正为由拒绝 qfq，并新增 volume 必须整百、amount/volume 必须在0.01到10000之间的判断。发行源码换算本身不能证明这些额外业务限制。Leader 合成探针实测 OHLC=(-5,-3,-6,-4) 被拒为 invalid_daily_prices；OHLC=(10,12,9,10)、volume=100、amount=1000100 被拒为 conflicting_amount_unit。探针只证明拒绝行为，不证明真实证券存在这些价格。须以选定来源契约核实限制，不能为保留旧测试另造无依据阈值；保留已证实的字段、单位、有限数值、量额非负与 OHLC 结构检查。
- 服务层空结果分支仍硬编码 empty_or_provider_error，新增 `_classify_empty_result` 尚未使用。合成 manager 返回空表并给 dependency_unavailable 尝试链时，顶层原因与链不一致；当前真实 manager 全失败通常抛异常，该探针不宣称默认 manager 已触发该返回路径。应使已保留的空结果分支与冻结原因语义一致，并作相称验证。
- 证据附件仍含“502 是本机出口限制、不是代码缺陷”、旧文件计数、整文件 checkout 回滚及旧缺包说明，不能作为最终交接。三项代码返工报告已返回，但文档要求未交付，U2 尚不验收。新 RED 中的缺符号/导入错误只算准备阶段失败；不得将其混称业务行为 RED。
- Tuli 报告全仓回归仍在运行；本轮进程查看仍见多个 Python 进程，未取得该作业新鲜退出码，故不计通过，也不启动第二份全仓测试。由启动者核对一次状态、确认测试不会触发真实网络/通知/LLM/交易并收束自己启动的作业，不等待全仓结果才更正文档。只要求与本切片相关回归。

下一步仍由 Tuli 完成上述定点修正及原附件，Leader 随后复验并安排独立审查；通过后 Maple 接 U3、Muse 做真实页面验收。环境恢复、研究勘误、UI设计输入、前端日期夹具已补齐，不重复派发；监控 Task9/10、模拟交易、安全备份、可信撮合/每日净值及后续研究库继续按原依赖顺序推进。真实行情、真实页面及外部观察均未被本轮测试替代，实盘未启用。

### 8.12 2026-11-16 U2 最终返工复验与独立审查交接（Leader）

Leader 实际回读最新适配器、manager/service/API 差异、五份相关测试与180行修订证据，当前分支 stock-desk，37项在制保持。沿原 Flow Kit 与唯一事实源，不创建新规格，不重建环境，不再启动全仓测试。

- 本轮独立命令：在主仓使用既有 `.stock-upgrade-venv\Scripts\python.exe -B -m pytest tests/test_adata_fetcher.py tests/test_stock_history_quality.py tests/test_adata_manager_registration.py tests/test_adata_provenance.py tests/test_fetcher_source_optimization.py -q -m 'not network' -p no:cacheprovider`，70 passed、4 warnings、4.86s，exit 0。另有 pytest-asyncio 配置弃用提示。已核对非正复权序列、数值形状误判、空结果缺包分类的回归；未重复无关168项或前端70项。
- 已接受的定点修复：移除无来源依据的价格正值、整百量和均价硬阈值；保留来源明确声明与结构校验；空表分支使用原因分类函数。Tuli 附件所列业务 RED 为3 failed/67 passed，非 Leader 重跑历史 RED，且不补造之前缺失的 RED。历史缺符号/import 失败不算业务 RED。
- 证据附件已纠正502归因、6新增+5修改、逐hunk撤销等旧结论。Leader 再修正其中三处不一致：环境实际已安装 adata==2.9.5（本轮发行元数据检查exit 0），缺包用模拟而非卸载；全仓失败未归因，不能声称均属他人或与共享改动无关；回滚若删除本切片测试应验适用基线，不能仍要求70项。
- Tuli 报告历史全仓作业已结束，114 failed/5861 passed/5 skipped、exit 1；附件承认存在 HTTP 失败痕迹且无法证明网络隔离。Leader未重跑该作业，也未将“定向文件无失败”当成排除间接回归。此作业偏离定向验收范围，后续只运行已确认合成/隔离的相关测试；114项继续为未归因缺口，不纳入通过证据。
- 原设计21.3补入当前12字段、quality/freshness/原因优先级语义，CHANGELOG追加当前实现及在线限制；不更新无本轮变更的英文首页。字段是当前实装记录，仍须独立审查后才交页面；available不表示实时或可交易。

下一步：由未参与U2实现的Atlas独立只读审查11文件及测试/契约，重点来源溯源、时间与单位、缺包与默认源兼容、有界超时、错误净化、并发与旧客户端影响；实际分派以回执为准。只读审查报告为证据，不另建任务计划；发现具体阻断后再定点修复，无阻断才交Maple实现日线区及Muse真实页面验收。真实上游K线未验证、真实页面未实现/验收、监控Task9/10、模拟交易、安全备份、可信每日净值/撮合及后续研究库均未因此完成；95>high90反例门禁保留。实盘未启用。

### 8.13 2026-11-16 独立审查反例复现与合同收敛（Leader）

Atlas只读审查附件已回读，位置为 Leader 工作区 `stock-upgrade-u2-review.md`。Leader重新核对适配器、manager日线循环及审查探针21/23/29，确认探针在外网边界打桩、无真实行情请求；未启动服务、全仓测试、LLM、通知或交易。原70项通过仍只是既定用例的回归结果，不能覆盖本节新反例。

- Leader使用既有隔离环境，在工作区运行 `python -B u2-review-probe21.py` 和 `u2-review-probe23.py`，均exit 0：载荷同时声明 `amount_multiplier=10000` 与 `amount_unit=CNY` 仍输出 ACCEPTED CNY；载荷主机为 `evil.example.com`、标签为 eastmoney，仍输出 UPSTREAM eastmoney。这些是合成的矛盾载荷，不证明实际 SDK 或上游发生篡改。当前父进程只核对标签，正式取数载荷还漏回报 amount_multiplier；现有文档所称来源与换算已核对，未完整落实为运行合同。应核对源码事实与载荷的主机、倍率、复权声明，冲突或无法核对时拒绝采用或保守降级，不能继续标 available；不扩成通用安全框架或恢复数值形状推断。
- Leader同环境运行 `python -B u2-review-probe29.py`，exit 0：真实manager依次接收688981、830001、920748，均在子进程调用前报 unsupported_security；第三次进入CN/AData级300秒熔断，随后600519也被跳过，子进程从未调用。探针前后重置本进程健康状态。这是新增适配器触发既有健康统计路径的缺陷，不支持证券应在调用/失败统计前跳过，不得污染支持证券的健康状态，既有源顺序不变。

U2恢复为审查返工中，暂停接口冻结与U3实现。下一步交Tuli在原U2范围收敛上述完整语义，补业务RED→GREEN、真实manager隔离回归与证据附件；Leader继续独占两份主文档和CHANGELOG，收到实际差异后同步。不得重复U0、安装后续四库、联网烟测或全仓测试；原37项在制全部保留。返工通过再由Atlas定向复查，之后Maple实现、Muse验收。真实K线尚未取得、114项全仓失败未归因，以及监控收口、模拟盘、安全备份、可信撮合/绩效等原缺项继续保留。

### 8.14 2026-11-16 来源合同与证券跳过的返工复验（Leader）

Leader 回读实际 provider、manager、service/API 相关测试与 U2 证据第10节；分支 stock-desk，37项在制保留。Tuli 最后一次回传只做验证和附件刷新，不将“本轮未改代码”误读为先前返工未落盘。父进程文本读取发行源码、完整回报比较及不支持证券跳过逻辑现已存在；本轮不修改产品代码或重建环境。

- 独立执行既有隔离环境 `python -B -m pytest tests/test_adata_fetcher.py tests/test_stock_history_quality.py tests/test_adata_manager_registration.py tests/test_adata_provenance.py tests/test_fetcher_source_optimization.py -q -m 'not network' -p no:cacheprovider`：81 passed、4 warnings、5.12s，exit 0。另有 pytest-asyncio 配置弃用提示。已审读相关 fixture，外网取数以子进程边界桩替代，真实 manager/service/API 合同由库内测试覆盖；不重复全仓或联网烟测。
- 独立合成探针（主仓、同解释器、`-B -`，exit 0）：父进程读到 eastmoney/push2his.eastmoney.com、fqt 透传、volume_multiplier=100、amount_multiplier=null；完整载荷主机矛盾被拒 conflicting_upstream_host，amount_multiplier=10000 被拒 conflicting_amount_multiplier。真实 manager 依次请求688981/830001/920748均 outcome=skipped、子进程零调用，随后600519成功到达一次桩子进程并返回1行、quality=available。探针前后清理本进程健康状态，不修改真实库。
- 同步设计21.3与CHANGELOG：新增 unsupported_security 原因，保留旧字段；说明缺字段/冲突拒绝与源码不可读时 unknown 的区别。不宣称接口已通过独立复查或真实上游验证。
- Tuli 报告临时 battery 为34/34、编译及差异检查 exit 0；Leader 未重跑该临时脚本，不将其计为 Leader 独立证据。脚本缺少网络库名称不能证明调用链绝无出站；本轮以已审读的库内定向用例和明确打桩的反例为复验证据。临时 battery 不是新增的必需验收入口，既有测试中的真实 manager→service→TestClient 路径可以复跑。

当前判定：两项原审查反例已在 Leader 复验中关闭，U2 转入 Atlas 定向独立复查，尚不宣称平台验收完成。下一步 Atlas 只读复核完整合同及原问题；通过后 Leader 安排 Maple 的最小日线入口/面板与 Muse 真实页面验收。监控Task9/10、模拟交易、安全备份、可信撮合/每日净值和后续研究库仍按原依赖推进；真实上游K线从未取得、502原因未定、114项全仓失败未归因、未启动服务/调度/部署的限制保留。实盘未启用。

### 8.15 2026-11-16 独立复查通过与最小页面接入（Leader）

Leader 已回读 `stock-upgrade-u2-review.md` 第2轮及当前源码、API schema、前端 stocks 客户端，确认分支 stock-desk、37项在制。Atlas 探针32/33报告原来源合同与证券跳过问题关闭，未发现新的页面阻断；与8.14的Leader独立反例复验一致。本轮不重复81项回归，也不将Atlas结论或临时探针当作在线行情证据。

- 接受U2作为U3只读页面的当前接口输入：12字段metadata、quality/freshness及四类不可用原因沿设计21.3，未知值保守显示。available仅表示结构与当前来源合同检查通过，不表示实时或可交易。
- 非阻断问题保留：`installed_source_contract`缓存None，本进程内源码恢复可读后仍为unknown，重启可恢复。Leader核对该缓存赋值实际存在；本轮不修改后端，后续在该模块维护时以“None不写入缓存”的最小修复和回归收口，不能把它写成已修复。
- 下一执行片为Maple独占前端日线客户端、独立输入/查看入口、真实日线表与来源面板及相应测试；允许HomePage/HomeStockWorkspace最小插入，保护既有告警/共识/监控差异。验收覆盖无报告可查看、字段映射、unknown/空/缺包/不支持/降级/陈旧、切股竞态、同股刷新失败、键盘与窄屏；不增加图表依赖、不触发分析/LLM/通知/交易、不扩大到模拟盘或后续研究库。
- UI交接附件仍含历史未冻结说明，以设计21.3和当前API实现为准；它是设计输入，不是新的规格。先做固定fixture的业务RED/GREEN、定向回归、lint/build；真实浏览器检查须使用本轮可用的内置浏览器并说明数据来自真实上游还是固定fixture。静态检查、测试与构建不能代替页面验收。Leader收到Maple实际实现和验证后核对，交Muse做独立界面复验。

仍未完成：真实上游行情、真实页面联调/验收、监控Task9/10、模拟交易、安全备份、可信撮合/每日净值与后续绩效研究；全仓114项失败未归因，不能标整平台完成。环境168项、前端70项及U2 81项为各自阶段证据，不能相加冒充全仓覆盖。下一步实际分派以回执为准，Leader继续独占主设计/主计划/CHANGELOG。

### 8.16 2026-11-16 日线页面实施复核与验收缺口（Leader）

Leader回读Maple的 `stock-upgrade-u3-evidence.md`、客户端、组件、首页接入及测试；当前分支stock-desk、42项在制，原37项与本片差异均保留。本轮沿用原Flow Kit standard/strict TDD与同一主设计；`.flow/STATUS.md`不存在，不为此创建平行流程。Maple实际新增2文件、修改3个Web文件，未最终修改HomeStockWorkspace。

- Leader独立执行 `apps/dsa-web/node_modules/.bin/vitest.cmd run src/components/watchlist/__tests__/StockHistoryEntry.test.tsx src/components/watchlist/__tests__/HomeStockWorkspace.test.tsx src/pages/__tests__/HomePage.test.tsx`：3文件76 passed、20.15s、exit 0，仅见Node localstorage-file路径警告。已审读fixture在API客户端边界打桩；当前数据映射、请求序号、零值/空值、切股清空、同股晚响应与刷新失败有相应覆盖，不重复后端81项。
- Maple报告lint/build exit 0，Leader本轮未重跑，不能算独立构建证据。构建按现有配置写入被忽略的static目录，事前无快照，不能证明旧产物完整保留；保留现状，不删除或猜测还原。后续验证构建显式输出到仓库外目录，避免再次覆盖。
- 真实页面未进入：Maple报告仅前端启动后auth/status返回500、代理后端连接被拒；这是验证环境缺后端的阻塞，不据此修改生产认证或宣称产品认证缺陷。键盘、360/768/1440、旧报告与日线选择隔离尚未验收，其他原因码/降级/未知字段及完整12字段映射需补相称测试。76项通过不代表这些标准已覆盖。
- 历史严格TDD仅有部分业务RED/GREEN，其余属于事后回归；保留该证据缺口，不撤回代码、故意破坏实现或把新通过的回归补记为历史RED。新增缺陷必须先真实复现再最小修复；本片尚不标严格流程或页面门禁完成。
- 下一执行由Maple在原Web范围补足合同/状态测试，并用仓库外、仅本机的固定fixture入口提供真实首页浏览器验收。验收入口显式标测试，全部API请求须在代理前拦截，未列明请求失败关闭，禁止真实后端、外网、LLM、通知、交易；不在生产源码引入演示数据、认证绕过或配置项。浏览器使用本轮挂载入口，依赖缺失如实回报。回传后Leader核对，再交Muse独立复验，不能用JSDOM代替浏览器，也不把fixture当真实API联调。

本轮同步主设计21.3与CHANGELOG，准确区分已实现与未验收；此为内部设计/过程更新，无对应双语专题需同步。原监控Task9/10、模拟交易、安全备份、可信撮合/每日净值、后续四库验证继续留在同一计划；真实K线未取得、502原因未定、源码None缓存未修、114项全仓失败未归因仍保留。下一步实际分派以回执为准，禁止重复全仓或联网烟测，实盘未启用。

### 8.17 2026-11-16 日线补测复验与独立页面验收交接（Leader）

Leader回读U3证据追加、隔离入口README与fixture-server.mjs、客户端映射测试及组件/首页新增断言；分支stock-desk，当前43项在制，新增客户端合同测试属于本片，既有改动保留。本轮沿用原流程与主设计，不改生产代码、认证或构建配置。

- 独立执行 `apps/dsa-web/node_modules/.bin/vitest.cmd run src/api/__tests__/stocks-history.test.ts src/components/watchlist/__tests__/StockHistoryEntry.test.tsx src/pages/__tests__/HomePage.test.tsx`：3文件75 passed、20.76s、exit 0，仅见Node localstorage-file路径警告。本次与8.16的76项使用不同文件组合，不能视为测试数减少或相加为全仓覆盖。核对12字段、change_percent、0/null、未知元信息、原因/降级、错股拒绝和报告A与日线B隔离；新增用例为事后回归，不补造历史RED，严格TDD历史证据缺口保留。
- 隔离入口在Leader共享目录 `stock-upgrade-u3-browser/`，使用真实前端、configFile=false、独立空envDir、仅本机监听；全部/api请求经白名单处理，非GET和未列路径返回403，无后端代理转发路径，页面持续标明固定测试数据。Leader静态核对隔离实现，未独立启动或重复浏览器操作，不把代码核对当作运行隔离证明。Maple报告已验证拒绝请求、固定数据页面的状态/竞态/部分键盘，实际视口1264×625；截图及复跑脚本已存在，交Muse独立核验。
- 360/768/1440及窄屏表格横滚仍未实测；挂载浏览器未暴露视口调整工具，不用CSS改宽或另一浏览器冒充目标视口验收。Maple报告历史组件嵌套按钮错误，暂记为待核实既有问题，不能仅凭成员归因认定与本片无关。Muse核对其位置、键盘影响及差异归属，必要时由Leader安排最小修复。
- Maple报告本轮lint通过、无生产变更且未重复构建，49个static文件前后哈希一致；Leader未复跑lint/build或独立核对哈希。上轮构建前无快照的限制继续保留，不猜测恢复或删除旧产物。主设计21.3行为未变，无需重复改写；CHANGELOG补充本次测试与隔离验收边界，无对应英文专题变更。

下一步由Muse接续原H01–H11清单做独立页面验收，只读产品源码，可复跑仓库外固定数据服务；浏览器串行独占，结束停止自己启动的服务。缺视口能力如实保留未验，不修改生产认证/代码、不启动真实后端。U3未判验收通过；真实上游/后端联调、监控Task9/10、模拟交易、安全备份、可信撮合/每日净值与后续四库仍待完成；全仓114项失败未归因、源码None缓存未修、502原因未定，实盘未启用。已查看本次相关自动化，无Stock临时监控需收口。

### 8.18 2026-11-16 独立页面验收结果核对与语义修复交接（Leader）

Leader回读共享目录 `stock-upgrade-u3-review.md` 的H01–H11、F01–F03与运行限制，核对实际组件及差异；当前stock-desk、43项在制保护。本轮沿用原Flow Kit standard/strict TDD与唯一设计21.3，不改生产代码，不重跑已有75项前端或81项后端，也不把成员运行记录算作Leader独立浏览器实测。

- Muse报告在1280×720固定数据页面完成独立查询、字段/异常/降级、报告A与日线B隔离、跨股与真正同股逆序响应保护；不等同真实上游或真实后端联调。H02自选卡片路径未覆盖，当前首片要求的独立手输已覆盖；H11仍属后续范围。GET分析任务流的fixture重连实际存在，不能将“未执行分析POST”写成“没有analysis路径请求”。
- F01/F02确认属于本片：`StockHistoryQuality.tsx`的折叠按钮仅有aria-expanded，没有aria-controls及对应内容id；日线表没有caption或其他可访问名称。键盘开合未被阻断，但H09语义要求尚未满足。由Maple在原组件和紧邻测试中定点修复，稳定关联展开内容并为表格标明实际证券代码；两行为各自先业务RED再最小GREEN，不回溯造历史RED、不新增依赖或改后端。
- F03确认既有：Leader核对已跟踪的 `components/history/StockBarItem.tsx` 无当前diff，实际存在外层button包内层删除Button、opacity-0仅hover显示。Muse运行记录指出键盘焦点可落在透明删除操作上，但继续Tab可进入日线，未阻断本片。作为独立历史缺陷记录，后续修复应同时处理嵌套结构和焦点可见性，本轮不顺手改历史卡片。
- H08目标360/768/1440、200%缩放与窄屏横滚仍未验，H10真实读屏/灰度仍未验；现挂载浏览器无相应调整能力，不再因同一能力缺口反复退回Maple，不用CSS/DOM模拟代替真实视口。Muse报告测试服务均已停止；Leader未另启服务或重复停进程。

下一步Maple仅收口F01/F02，定向回归、lint与仓库外输出构建并追加原U3证据；必要浏览器复核仅覆盖新语义，持续显示固定测试数据，未验项目照实保留。Leader复核实际差异及结果后再决定页面阶段状态，不将两个低影响问题修复等同U3全验或平台交付。主设计行为未变，无需重复规格；CHANGELOG记录本次验收边界，无对应双语专题需要同步。已检查自动化，无Stock临时监控需暂停。真实K线未取得、502原因未定、源码None缓存、114项全仓失败未归因、历史严格TDD缺口和static构建前无快照继续保留；监控Task9/10、模拟盘、安全备份及可信每日净值/撮合与后续四库仍按原计划推进，实盘未启用。

### 8.19 2026-11-16 F01/F02返工独立复验与阶段收口（Leader）

Leader回读Maple追加的原U3证据、两项新增测试、实际组件及固定数据截图maple-a11y-1280.png。当前stock-desk、43项在制保护；沿原Flow Kit standard/strict TDD及唯一设计21.3，不新建规格，不修改生产代码。旧报告中的未注册AData、环境缺失、前端日期夹具失败等为前序状态，以8.8–8.18后续实际证据为准，不重复返工。

- F01/F02通过本轮定向复验：useId为各实例生成稳定的aria-controls，目标节点始终存在、以hidden随开合切换；表格caption来自result.stockCode，同股刷新失败保留原行情归属。测试检查多实例不冲突、收起后关联稳定、开合状态及真实表格可访问名称，无需额外抽象。Maple附件分别记录两项业务RED/GREEN，本轮未回溯重跑历史RED，不将其他行为的历史严格TDD缺口视为已补齐。
- Leader在apps/dsa-web独立执行 `node_modules/.bin/vitest.cmd run src/api/__tests__/stocks-history.test.ts src/components/watchlist/__tests__/StockHistoryEntry.test.tsx src/pages/__tests__/HomePage.test.tsx`：3文件77 passed、22.75s、exit 0；仅见Node localstorage-file路径警告。独立执行 `npm run lint`，exit 0。未重复无变动的后端81项或全仓测试，也未将分批测试数相加为全仓覆盖。
- Maple证据记录类型检查及外置a11y-build-output构建组合exit 0，Leader未重复构建；已独立将当前static与a11y-static-before.json比较，49个文件路径及SHA256完全一致、exit 0。仅证明这份快照之后的一致性，不能证明首次构建之前的产物内容。截图持续显示固定测试数据标识，Leader仅查看保存截图和源码，未把这算作自己重新操作浏览器或真实行情联调。
- U3阶段状态为“实现及固定数据主流程通过，F01/F02已关闭，完整验收未通过”。目标360/768/1440、200%缩放、窄屏横滚及真实读屏/灰度仍未验，不再为同一视口能力缺口反复退回Maple；H02自选卡片路径及H11后续页面边界沿8.18/Muse原报告。F03既有历史卡片嵌套按钮与透明焦点问题仍独立保留，不算本轮已修。

从原步骤复核的当前缺项与依赖顺序保持：隔离环境、研究勘误、UI交接、日期夹具修复、U2离线合同与独立审查已有证据；真实上游K线/真实后端日线联调尚未完成，502原因未定。监控/共识/告警Task9/10收口、模拟交易、安全备份、可信撮合和每日净值仍待完成；QuantStats等绩效工作等待每日净值验收，VectorBT/Qlib按原隔离研究路线，不能以四库研究代替上述实现。全仓114项失败未归因、源码None缓存未修、历史严格TDD及static旧快照缺口继续保留。下一步负责人仍为Leader，按原计划推进余项，本轮不重复派发已通过的两项语义修复。已检查自动化，无Stock相关临时监控需要暂停；未提交、未启动真实服务/调度/LLM/通知/交易，实盘未启用。CHANGELOG同步本轮状态；设计行为未变，无需重写规格或英文首页。

### 8.20 2026-11-16 接续监控/共识/告警 Task 9 收口（Leader）

用户继续原任务。Leader按 using-agent-skills 恢复原 Flow Kit standard/strict TDD，回读根 AGENTS、原分计划2的 Task 9/10、既有审计附件及两份 API 测试；核对分支 stock-desk、43项在制，未修改生产代码、未运行测试或启动服务。日线 F01/F02 不重复返工，U3仍为固定数据主流程通过、完整验收未通过；窄屏/缩放/读屏和真实行情限制继续保留。

- 下一片限原分计划2 Task 9 的已有监控/共识/告警 API 与页面，不扩展模拟交易。现有共识测试4项、监控测试2项使用临时库和替代执行器，但这些只是源码检查，本轮尚无执行结论；补测须先核实隔离，不依赖 `not network` 标签保证安全。
- 拟由 Wren 串行接续 Task 9 文件所有权，先核对既有差异及合同，再运行限定基线；发现确定缺陷才逐行为业务 RED/GREEN/必要重构/回归。正确行为的补充测试按事后回归记录，不补造历史RED。共享 router、repository 如确需修改须先交Leader说明，不能顺手覆盖原差异。
- 验收重点：三意见与不足三意见的明确状态、证据质量/过期/降级/冲突、匿名展示及受控本地审计、敏感信息净化、监控游标幂等、告警恢复/死信状态与API→客户端→页面一致性。仅合成资料、临时库和假模型/通知发送器，不执行真实行情/LLM/通知/调度或交易。
- Task 10 的 `docs/stock-desk-monitoring.md` 与 `docs/model-consensus.md` 本轮实际核对仍不存在。待 Task 9 实装与语义收口后再补运维文档和原分计划限定门禁；不启动全仓回归，不把历史114失败判为已解决，也不以未提交本身判功能失败。
- Leader继续独占主设计、主计划与CHANGELOG；Wren产物为共享工作区 `stock-monitoring-task9-evidence.md`（验证证据，非新规格）。后续Leader复验、独立审查及隔离页面验收后再判断 Task 9/10；实际分派以回执为准。本轮已检查相关自动化，无Stock临时监控需收束。

禁止读取真实.env/凭证/数据库或交易记录、覆盖static、安装依赖、提交/reset/stash/clean。既有日线/告警/共识差异全部保护，不撤销他人改动；新构建输出仓库外并核对static哈希。真实K线未取得、502原因未定、None缓存、历史TDD与static旧快照缺口保留。设计行为未变，本次只更新原执行计划，无需重复规格或英文首页。

### 8.21 2026-11-16 Task 9 回传核对、独立回归与审查交接（Leader）

Leader按 using-agent-skills 沿用原 Flow Kit standard/strict TDD，回读Wren的 `stock-monitoring-task9-evidence.md`、仓库外隔离执行入口、相关测试与实现；当前分支stock-desk、43项在制。对比Wren开工前22文件哈希，确认本轮11文件发生变化，与回传范围一致；这不将前序在制差异归为Wren本轮新增。Leader本轮不修改生产代码、测试或环境。

- 已核对的实现：共识API对错误摘要和400/404异常消息调用既有脱敏器；页面补证据警告、分歧、错误码与审计身份展示；共识请求增加序号保护；告警页增加投递五状态与死信重试，监控状态读取失败显示未知。Wren记录了业务RED/GREEN及事后集成回归，Leader不重演或补造历史RED；严格流程是否覆盖每项变更仍须独立审查，不能据总测试数宣布全部满足。
- Leader独立执行现成隔离入口：`.stock-upgrade-venv/Scripts/python.exe -B stock-monitoring-task9-support/run_task9_backend_isolated.py tests/test_consensus_api.py tests/test_monitoring_api.py tests/test_alert_api.py -q -p no:cacheprovider`，44 passed、4 warnings、26.47s、exit 0；启动另有pytest-asyncio弃用提示。入口在应用导入前指定临时ENV_FILE/DATABASE_PATH、抑制调度启动，并阻断外网请求、模型调用和邮件发送；测试使用临时库、假生成器/编排器。既有已跟踪的tests/conftest.py替换TestClient为进程内ASGI传输，结果不等于真实HTTP服务、标准TestClient线程行为或调度器验收。
- Leader在apps/dsa-web独立执行 `node_modules/.bin/vitest.cmd run src/components/consensus src/pages/__tests__/DecisionSignalsPage.test.tsx src/pages/__tests__/AlertsPage.test.tsx`，3文件74 passed、34.19s、exit 0；本轮输出有Node localstorage-file路径警告。这批组件测试主要替代API客户端，不单独证明snake/camel客户端与实际API联通。44与74不与前序81/77等相加作全仓覆盖。
- Wren记录lint、tsc与仓库外构建exit 0，Leader本轮未重复这些检查。Leader独立核对static：快照49文件、当前49文件、SHA256变化0，exit 0；只证明本轮快照之后的一致性，首次构建前缺快照的历史限制不变。git diff --check exit 0，只有既有行尾转换提示。
- 独立审查重点：告警页恢复次数只汇总listStates第一页20条、失败时可能仍呈现0或旧值，不能默认为全局统计；API enabled只表示配置开启，页面“运行中”是否超过证据；审计身份关闭后，已加载身份在匿名响应等待/失败期间是否仍显示；共识选记录失败时是否串用旧详情，以及真实客户端字段/0/null/未知值边界。以上为源码线索，交Atlas合成复现并判定影响，未标记为已修或已证实运行缺陷。

下一步Atlas串行只读审查Task9，唯一输出共享目录stock-monitoring-task9-review.md，先核验测试与风险路径，再决定是否需定点返工。之后才安排隔离真实页面验收和Nova接Task10两份专题文档；Task9目前为“限定回归通过，独立审查与页面验收待完成”，监控总门禁尚未通过，不推进模拟交易。主设计规则未变，无需另建规格；CHANGELOG同步当前行为和验收边界，无对应英文专题需同步。

Wren报告将114条全仓失败称为Task9范围外既有失败，当前仅能确认三文件本轮44项通过，不能据此排除间接回归或归因全仓失败；114条仍未归因。真实模型/通知/行情、运行调度器、重启投递演练、真实浏览器与目标窄屏/缩放/读屏均未由本片验证；U3真实后端和上游未验、真实K线未取得/502原因未定、None缓存、历史TDD/static缺口继续保留。Task10、模拟交易、安全备份、可信撮合/每日净值及后续四库仍在原计划，实盘未启用。本轮已检查自动化，无Stock临时监控需暂停；未启动真实服务或进行提交。

### 8.22 2026-11-16 Task 9 独立审查复核与定点返工（Leader）

Leader回读Atlas的 `stock-monitoring-task9-review.md`、仓库外探针及实际组件/客户端/API，沿用原 Flow Kit standard/strict TDD、唯一设计和原Task9分计划。当前stock-desk、43项在制；不改生产代码或测试，不重跑已过的后端44项/前端74项，不把审查探针通过算作产品修复通过。

- 独立复跑：在apps/dsa-web执行 `node_modules/.bin/vitest.cmd run --config <共享目录>/stock-monitoring-task9-support/leader-atlas.vitest.config.mjs --reporter=verbose`，2文件5 passed、2.73s、exit 0；Node localstorage警告。配置继承已审探针，仅将envDir指定到仓库外空目录，避免载入真实环境文件。探针替换axios传输适配器，真实客户端映射和组件参与；未启动服务、访问真实后端/外网/模型/通知/数据库。5项断言的是缺陷存在，不是期望行为的GREEN。
- M1已复现：揭示身份成功后关闭，匿名详情请求失败，复选框已取消但观点与裁决身份仍显示。返工须在关闭时立即屏蔽全部六个审计身份字段，等待和失败期间均匿名，防止旧响应重新揭示；不能仅处理某一个渲染位置。
- M2已复现：选择000001记录失败，选中项已切换而详情仍显示600519。返工须使选中记录与详情归属一致，跨记录加载/失败不得残留旧结论；保留现有请求序号保护，并覆盖列表请求先失败和晚到响应。
- L1已复现：裁决usage为prompt=200/completion=100/total=300时显示600，观点只有prompt/completion时显示0。两处按实际后端字段计算总量，total优先、否则合计输入输出，不重复叠加cached/reasoning；0与未知区分，不改变独立成本字段。允许就近共用小函数，不新增通用统计框架。
- L2已复现：状态请求失败仍显示恢复0和“暂无”，45条状态只把第一页20条相加却无范围说明。采用页面最小修法：明确本页范围（最多20条），读取失败显示未知及失败提示；刷新失败不得把旧值称为本次结果，不为汇总扩后端接口。
- L3源码与探针一致：enabled只来自配置，不能证明调度器运行；文案改成“已启用（配置）/未启用（配置）”，不推断进程或最近成功状态。L2/L3在前快照已存在，M1/M2/L1无法凭未跟踪文件的旧哈希逐行归属，不将其全部说成Wren本轮新引入。

下一步Wren串行定点修上述五项，只写Task9共识/告警组件、紧邻回归及必要就近工具，不改后端/认证/依赖/配置/日线/共享仓储。逐行为先有效业务RED后最小GREEN，不撤代码造RED；至少保留一组真实snake载荷经传输边界→真实客户端→组件的持久回归，fixture使用后端guardrail状态与usage字段。追加原证据，记录实际命令、退出码、前后快照与截图未验边界；相关前端回归、lint、类型检查及仓库外构建，不覆盖static。Leader复验后再定向独立复查及隔离页面验收，随后Task10文档，监控总门禁尚未通过，不推进模拟交易。

Atlas未发现本轮后端净化的新问题，不能由此扩大为整平台或全部安全保证。114项全仓失败未归因，真实LLM/通知/调度器/重启投递/行情与页面均未验；U3目标视口/缩放/读屏、真实K线未取得/502未定、None缓存和历史TDD/static缺口保留。已检查自动化，无Stock临时监控需要暂停。主设计行为不变，本轮只更新原计划和CHANGELOG，无对应英文专题需同步；未提交，实盘未启用。

### 8.23 2026-11-16 Task 9 五项返工核对与独立回归（Leader）

Leader沿 using-agent-skills 和 code-review-and-quality 复核原 Flow Kit standard/strict TDD、唯一设计及Task9范围，回读Wren追加的原证据第9节、真实客户端合同测试与实际实现。当前stock-desk、44项在制（原43项加AlertsRealClientContract.test.tsx；另两项新文件归在既有未跟踪目录），不修改生产代码、测试、环境或原前序差异。

- M1：关闭审计显示时在本地清空观点和裁决的六个身份字段，匿名响应写入前再次净化，两个渲染位置同时受开关控制；保留请求序号保护。M2：切记录立即清除非目标详情，列表失败、详情失败均不将旧结论归入新选中记录，同记录刷新可保留正确归属。
- L1：观点与裁决共用就近usage工具，优先totalTokens，否则合计输入输出，不叠加cached/reasoning，0与未知区分。L2：恢复次数明确为本页最多20条，首次或刷新失败清旧状态、显示未知和失败提示，成功空列表才显示暂无。L3：监控卡片明确“已启用（配置）/未启用（配置）”，不证明调度器运行。
- Leader独立在apps/dsa-web执行 `node_modules/.bin/vitest.cmd run --config <共享目录>/stock-monitoring-task9-support/rework.vitest.config.mjs src/components/consensus src/pages/__tests__/DecisionSignalsPage.test.tsx src/pages/__tests__/AlertsPage.test.tsx src/pages/__tests__/AlertsRealClientContract.test.tsx`：5文件88 passed、26.67s、exit 0；仅Node localstorage-file路径警告。配置使用仓库外空envDir，新增合同测试只替换axios传输适配器，真实snake/camel客户端和组件参与，未预期请求立即拒绝；其余既有页面测试替代API模块。结果属于进程内合成数据回归，不等于HTTP服务或浏览器验收，不与历史44/74/81/77相加。
- Leader独立执行 `npm.cmd run lint`，exit 0；独立核对返工前static快照49项与当前49项，路径/哈希一致、exit 0，并确认快照中的5个目标文件均已变更。Wren另记录类型检查及仓库外构建exit 0，本轮未重复构建；不将其写成Leader独立执行。首次static构建前缺快照的历史限制仍保留。
- Wren第9节记录逐项业务RED/GREEN，M2原有逆序保护标为事后回归。Leader本轮验证的是最终GREEN，未亲见或重演历史RED，也未因此宣称全部历史严格TDD缺口消失。新增合同测试覆盖匿名失败、切股列表/详情失败、乱序、真实usage、恢复统计失败及配置文案；六字段在状态和子组件数据中的完整匿名、等待及晚到路径交Atlas定向独立复查。

下一步由Atlas串行只读复查M1/M2/L1/L2/L3及相邻回归，追加原stock-monitoring-task9-review.md，不重跑已过88项或后端44项，不修改生产文件或重造旧缺陷探针。确认通过后再由Leader交Muse做隔离真实页面验收，之后Task10专题文档与限定总门禁；当前仍为“返工后定向回归通过，独立复查和页面验收待完成”，不推进模拟盘。

已检查自动化，无Stock临时监控需暂停。真实后端/模型/通知/行情/调度器及重启投递未验，114项全仓失败未归因；U3目标视口/缩放/读屏、真实K线未取/502未定、源码None缓存、历史TDD/static缺口保留。Task10、模拟交易、安全备份、可信撮合/每日净值与后续四库仍在原计划，实盘未启用。主设计行为未变，本轮仅同步原计划与CHANGELOG，无对应英文专题需同步；未提交或启动真实服务。

### 8.24 Task9五项返工独立复查通过，进入隔离页面验收（2026-11-16）

- Atlas追加原 `stock-monitoring-task9-review.md` 第8节，确认M1/M2/L1/L2/L3关闭，无新增阻断，可进入隔离页面验收。Leader已回读报告、探针及对应代码；M2按记录身份清详情，L1观点/裁决共享总token口径，L2明确最多20条本页统计及失败状态，L3只描述配置开关，符合8.22要求。
- Leader补充仓库外M1探针：先确认已揭示的六身份字段均有值，再发延迟揭示请求、取消显示、匿名请求失败、旧揭示响应晚到，确认当前组件状态及子组件输入六字段立即清空且不恢复。配置 `stock-monitoring-task9-support/leader-recheck.vitest.config.mjs`，实际1 passed、2.62s、exit 0；Node localstorage-file警告。沿用空envDir及真实客户端，仅替换传输，未预期请求拒绝；未运行浏览器或真实服务。探针及准确核验过程见同目录 `leader-recheck-result.md`。
- 新探针首次选择器编码、第二次读取React旧alternate分别导致exit 1，修正外部探针后通过，均非业务RED。Atlas原M1探针未先显示身份，内部状态证据单独不够强；本次补验不改Atlas历史证据、不补造历史TDD。Atlas L2重挂测试与同实例刷新有别，后者由已有持久真实客户端合同覆盖。此前Leader独立88项/lint为历史证据，本轮不重复、不相加；Atlas其他探针5项为其实际结果，不冒称Leader亲跑。

下一步由Muse串行验收真实Web页面与客户端，使用仓库外 `stock-monitoring-task9-browser/` 测试支撑目录，固定fixture全程标注、空envDir、仅本地监听、API全部显式拦截且无真实代理，不更改生产认证/配置/源码。覆盖完整/不完整/拦截、匿名与切记录失败及乱序、用量、证据质量、分页恢复、配置启用、投递状态与仅本地模拟重试。写操作只有明确白名单合成fixture可接受，其他拒绝，不执行真实通知或调度；未预期请求须记录。工具不支持的视口/缩放/读屏如实未验，不换浏览器绕过。输出 `stock-monitoring-task9-ui-review.md`，服务结束停止并交回浏览器，再由Leader核实定点修或接Task10文档及限定总门禁。

当前仅为“代码返工及独立复查通过，隔离页面待验”，Task9与监控总门禁未验收。真实模型/通知/行情/调度器/重启投递未验证，全仓114失败未归因；U3目标视口/缩放/读屏、真实K线未取/502未定、None缓存、历史严格TDD及首次static构建前无快照限制保留。Task10、模拟盘、安全备份、可信撮合/每日净值及后续四库仍后续，实盘未启用。已检查自动化，无Stock临时监控需停；本轮未改主设计行为，无英文专题需同步，未提交。

### 8.25 Task9隔离页面结果核对与表格命名返工（2026-11-17）

Leader回读Muse的 `stock-monitoring-task9-ui-review.md`、隔离入口README、请求汇总和停止记录，打开 `stock-monitoring-task9-browser/muse-alerts-health.png`，核对当前源码与git diff。当前stock-desk、44项在制全部保护；沿原Flow Kit standard/strict TDD及唯一设计，不新建规格。前序88项前端与44项后端为既有验证，本轮未重跑、不相加。

- Muse实际1280×720固定数据页面检查覆盖三方complete、不完整/拦截/裁决失败、匿名关闭等待/失败/旧响应晚到、切记录失败及乱序、真实snake用量映射、本页恢复次数、配置开关、五种投递状态及内存模拟重试。Leader核对报告及截图，未独立重跑浏览器，不将其写为本人页面实测或真实服务联调通过。
- F01确认：`apps/dsa-web/src/pages/AlertsPage.tsx` 的持久化状态表和outbox表（当前437/464行）均无caption、aria-label或aria-labelledby；外部Card总标题没有关联两表。两表均位于Task9在制新增hunk，不据此归为最近五项返工引入。最小修复为分别提供“持久化告警状态”“通知投递队列”等明确名称，保留现有列头、横滚和状态/重试行为；不扩大到既有其他表格。
- O01另行登记：公共 `apps/dsa-web/src/api/error.ts` 当前438/451行仅凭503就使用外部依赖/代理/DNS文案。Leader确认该文件相对HEAD无diff，且分支直接匹配503；Muse用普通503固定响应观察到误归因。属于既有公共错误分类问题，不是实际外部网络失败证据，本轮不扩该共享模块。
- Muse服务停止记录显示5175无监听、两自有PID退出；Leader本轮端口查询亦未返回监听。日志明确保留22次框架screening/status的403以及拒绝run-due探针，不能称无意外请求；重试白名单仅内存状态变化，不能据此证明通知实际投递或重启续投。截图标注固定测试数据，附件受隐藏目录限制未成功发送。

下一步Wren串行仅修F01，独占AlertsPage.tsx及紧邻告警测试；先有效语义RED后最小GREEN，至少真实客户端合同检查两张表的独立可访问名称及既有列头/状态，不复制组件、不mock风险层。运行相称告警回归、lint、类型检查及仓库外构建，空envDir、保护static、不改后端/认证/依赖/公共错误模块。追加原stock-monitoring-task9-evidence.md，不覆写历史。Leader核对后再串行交Muse定向页面复验，随后Task10文档与限定总门禁；不重做已验完整页面清单。

当前为“固定数据页面主流程通过，表格命名子项待修”，Task9与监控总门禁仍未完整验收。360/768/1440、200%缩放、真实读屏和成功重试移除按钮后的完整焦点恢复未验；真实模型/通知/调度器/重启投递/行情未验，全仓114失败未归因。U3和真实K线未取得/502未定、None缓存、历史TDD/static快照限制保留。Task10、模拟盘、安全备份、可信撮合/每日净值及后续四库仍待原计划推进，实盘未启用。已检查自动化，无Stock临时监控需暂停；本轮仅更新原计划与CHANGELOG，设计行为未变，无对应英文专题需同步，未提交。

### 8.26 Task9健康表命名修复及Leader定向页面复验（2026-11-17）

- Leader回读Wren证据第10节、两份前后diff及三个目标文件；生产变化仅两行sr-only caption，分别命名“持久化告警状态”“通知投递队列”。真实客户端合同按名称定位独立表格，验证5/6列头、状态与重试行为；保留44项在制，不改生产代码或重造历史RED。
- Leader使用已审的外部空envDir配置，独立运行两个告警测试文件：17 passed、3.59s、exit 0，只有Node localstorage-file路径警告。Wren记录lint、tsc及外置构建通过，本轮Leader未重复、不写成本人实跑；此前88/44项仍为历史验证，不相加。独立核对static路径和SHA：49/49一致；git diff --check exit 0，有既有行尾提示。首次历史构建前缺快照限制仍在。
- Leader直接补完原拟交Muse的F01定向页面复验，避免重复分派：当前挂载Browser、1280×720、scale1，真实/alerts及客户端；独立支撑目录为共享工作区 `stock-monitoring-task9-browser/leader-a11y/`，原fixture仅复制并换5176，空envDir/configFile=false/本地白名单且无代理，不覆写Muse旧证据。两表caption、5/6列头、20/5数据行及文字状态正常；点击仅内存模拟的死信重试，35号变待发送，按钮移除，两表名称保留。浏览器证据限DOM/呈现与交互，getByRole合同验证名称计算；当前快照省略table容器，未宣称完整无障碍树或真实读屏通过。
- 请求日志保留12个GET 200、2个screening/status GET 403及1个本地重试POST 200；没有真实发送。自有PID15880在前台Ctrl+C后不存在、5176无监听；包装exit1，无应用graceful停止消息，停止证据以独立PID/端口检查为准。两张新截图均有固定数据标识，准确路径、命令及边界见共享目录 `stock-monitoring-task9-browser/leader-a11y/leader-a11y-review.md`，未改Muse报告。

F01已关闭；不再重复分派同一命名复验。当前为“固定数据主流程及F01定向修复通过，Task9/监控总门禁未完整验收”。下一步负责人Leader，按原计划推进Task10专题文档及限定总门禁，尚未开始，不提前推进模拟盘。360/768/1440、200%缩放、真实读屏、成功移除重试按钮后的完整焦点恢复及真实服务联调仍未验；真实模型/通知/调度器/重启投递/行情、全仓114失败归因、O01公共错误分类、U3/真实K线未取及502、None缓存和历史TDD/static快照缺口保留。安全备份、可信撮合/每日净值及四库仍后续，实盘未启用。已检查自动化，无Stock临时监控需暂停；仅同步原计划和CHANGELOG，主设计行为未变，无对应英文专题需同步，未提交。

### 8.27 Task10专题文档与限定总门禁接续（2026-11-17）

用户要求继续。Leader实查stock-desk分支仍44项在制，原分计划Task10的两份专题文档尚不存在；回读Task10及8.26复验记录，沿原Flow Kit standard/strict TDD和唯一设计，不建立另一规格或计划。本轮先完成文档，再串行执行原分计划限定总门禁，不能把此前44/88/17项相加当作总门禁结果。

- Nova独占新建 `docs/stock-desk-monitoring.md`、`docs/model-consensus.md` 及最小更新 `docs/alerts.md`，只读核对当前配置、API、服务与页面。覆盖交易时段与补跑、预算预留结算、模型隔离与匿名裁决、置信度守护和不完整状态、恢复迟滞、企业微信路由、发件箱重试/死信以及外部投递至少一次的限制。示例仅使用明确标注的虚构标的，不包含真实秘密或账户。
- 文档应区分代码支持、隔离测试证据、固定数据页面证据与真实运行未验；“已启用（配置）”、本页最多20条恢复次数、匿名审计开关、token口径与两表名称均以当前实现为准。核对alerts既有分阶段描述，防止把已实装和历史占位混写；不借文档修改产品行为。
- Leader独占主设计、主计划和CHANGELOG，Nova不改。Nova交回后Leader核对文档与实际代码、相对链接及配置名称，再安排独立限定门禁：原Task10列出的17个后端文件、相关前端及真实客户端合同、lint/类型/仓库外构建、安全源码审计，以及fake边界下三方完整/不完整/陈旧拦截、告警恢复和跨进程重启重试演示。先审测试入口隔离，不直接照抄损坏旧.venv或默认写static的构建命令。
- 当前只派文档切片，不新增测试结论。所有44项前序差异保护，不commit/stash/reset/clean，不读取真实.env/凭据/库，不启动真实后端/调度/模型/通知/交易。门禁阶段应使用共享隔离环境、临时数据库、空envDir与出站阻断，保护static快照；原测试若缺跨进程证据，应明确补隔离演示或报告缺口，不把内存页面重试当作重启投递。

Nova证据输出共享工作区 `stock-monitoring-task10-docs-evidence.md`，交接包含三文档绝对路径、源码对应、实际文档检查、未解决问题及下一步Leader。任务完成与监控总门禁通过分别判定；本轮无Stock临时监控需暂停。目标视口/缩放/读屏/焦点恢复、真实模型/通知/调度/行情、114全仓失败未归因、O01、U3/真实K线及502、None缓存和历史TDD/static快照限制均保留。限定总门禁未绿前不进入模拟交易；安全备份、可信撮合/每日净值和后续四库仍后续，实盘未启用。

### 8.28 Task10文档独立核对与契约勘误（2026-11-17）

Nova交回两份新专题及alerts最小更新。Leader实际回读三文档、前快照、证据和对应当前源码，沿原Flow Kit standard/strict TDD，不另建规格。实查stock-desk共46条在制（原44条加两新文档）；独立相对链接检查14/14存在，三文档SHA与Nova交付镜像一致，git diff --check exit 0（既有行尾提示）。这些仅为文档检查，本轮未运行产品测试、构建、浏览器或服务。

- 未接受“文档完成”：预算失败释放与实际保守结算相反；槽位租约可回收却承诺全局至多一次；通知必达、不可重试直接死信和人工重试重置字段描述不准。共识标签应为A/B/C，event无新事件key不免冷却；成功空告警列表恢复次数为0，并非--。
- 默认运行装配需要四个独立provider路由和LiteLLM；监控开关不能代替agent event/outbox开关，默认监控alert_evaluator为no-op，不能声称完整通知链已接通。文档应准确区分各后台任务、配置与运行证据，不借文档补产品或重新定义范围。既有可关闭认证不视为强制授权，游标不是权限边界。
- Leader独立审查产物为共享工作区 `stock-monitoring-task10-docs-review.md`，逐项D01-D08给出现有文档位置、实际源码、影响与最小改法。Nova串行独占原三份文档定点返工和原证据追加；Leader仍独占主设计/主计划/CHANGELOG，产品和测试只读，保留所有前序差异及证据。
- 返工后Leader核对，再安排原Task10限定总门禁（17后端文件、相关前端及客户端合同、lint/类型/外置构建、安全源码审计、fake跨进程重启续投）。本轮未把历史44/88/17项相加，也未将局部测试或内存页面重试称总门禁通过；原安全审计及跨进程证据仍待执行。

已检查自动化，无Stock临时监控需停。文档验收与限定总门禁均未通过，模拟盘不开始；目标视口/缩放/读屏/焦点恢复、真实服务与行情、114全仓失败未归因、O01、U3/真实K线及502、None缓存、历史TDD/static快照缺口保留，安全备份和可信撮合/每日净值及后续四库仍在原计划，实盘未启用。

### 8.29 Task10文档返工复核，继续收敛剩余契约偏差（2026-11-17）

Leader独立回读Nova返工三稿、追加证据和实际API/服务/仓储/页面源码，未接受“D01-D08所有缺陷代码级闭环”。三份文档SHA-256均匹配返工后快照、相对链接14/14存在，stock-desk仍46条在制，git diff --check exit 0（既有行尾提示）；条目数不证明所有旧hunks未变。本轮仅静态复核，无新增产品测试或构建结论，沿原Flow Kit standard/strict TDD与唯一设计，不另建规格。

剩余问题和精确源码依据已追加共享工作区 `stock-monitoring-task10-docs-review.md` 的R1-R6：三家及复用judge的配置示例仍不满足四方独立；重复事件应按条件复用旧匿名详情而非笼统409，普通严格同请求先于冷却复用；reveal_audit没有单独审计角色校验，不能虚构权限边界；提示约束与结构化匿名不能保证自由文本绝不泄露身份或注入；网络连接阶段不能替代external_call_started判定；至少一次是重试语义而非网络必达保证。补全人工重试next_attempt_at、真实开关文案、实际源码路径和限定验收状态。

Nova串行仅对原三稿和原证据追加作第二次定点纠正，保存新前快照，不改产品/测试/配置/依赖或Leader独占文档，不重写其余正确章节，不重新运行历史测试。Leader核对后才推进原Task10限定门禁，仍不得把历史44/88/17相加或提前开始模拟交易。已检查自动化，无Stock临时监控需暂停；目标视口/缩放/读屏/焦点恢复、真实模型/通知/调度/行情及跨进程证据、114失败归因、O01、U3/真实K线及502、None缓存、历史TDD/static快照缺口继续保留，实盘未启用。纯中文专题无对应英文稿，无需创建双语副本。

### 8.30 Task10文档静态收口及限定门禁交接（2026-11-17）

Leader核对Nova第二返工三稿与second-rework-post-state的SHA逐份一致，再跟踪当前API、预算、路由、提示、游标、发件箱及usage实现。主要R1-R6已纠正，但仍有不存在的build_consensus_judge_prompt、成本键/报错、方向图标、候选槽位与验证措辞等残余偏差。Leader保存leader-final-pre-state后，仅在两份新专题定点勘误；alerts本轮未动，产品/测试/配置/依赖未改，不新建规格。原审查报告和证据均追加最终核对，历史错误不抹除。

文档切片静态核对现接受：相对链接15/15存在，坏引用定向搜索无匹配，git diff --check exit0（既有行尾提示），stock-desk共46条状态。条目计数和空白检查不证明前序内容未变；未运行产品测试、构建、浏览器或服务，不把旧44/88/17项相加。本次沿原Flow Kit standard/strict TDD，纯文档不造RED；主设计行为未变，中文专题无对应英文稿，无需另建双语副本。CHANGELOG同步静态收口状态。

下一步交Onyx串行独占共享根stock-monitoring-task10-gate支撑目录和stock-monitoring-task10-gate-evidence.md，执行原分计划Task10的17个后端文件、相关前端及真实客户端合同、lint/类型/外置构建，以及fake下三方完整/不完整/陈旧阻断、告警恢复、跨进程重启续投。先逐文件审测试与导入隔离，不能照抄损坏旧.venv、真实.env或默认写static命令；临时DB/空envDir/真实出站边界阻断，禁止启动真实服务/调度/模型/通知/交易。产品及库内tests只读，不因门禁失败自行扩修。指定安全源码审计交回后仍由Leader复核并按需安排Atlas独立审查，不以全仓凭据grep或无匹配证明安全。

当前Task9/监控限定总门禁尚未完整验收，不能进入模拟盘。假边界跨进程演示不等于真实通知或调度联调；目标视口/缩放/读屏/焦点恢复、真实模型/通知/调度/行情未验，114全仓失败未归因，O01、U3/真实K线与502、None缓存和历史TDD/static首次快照缺口保留。安全备份、可信撮合/每日净值及四库仍后续，实盘未启用。自动化检查无Stock临时监控需暂停，常驻自动化未动；下一步负责人Onyx执行、Leader汇总。

### 8.31 Task10限定门禁RED：修正市场测试契约并独立核查安全语义（2026-11-17）

Onyx回交17后端文件210 passed、27 subtests passed，四项fake行为演示及两个独立进程同row/event的失败后续投通过；lint/类型/外置构建通过，static49文件未变。前端7文件115 passed/116、1 failed，限定门禁仍RED。Leader核对JUnit计数、实际失败日志、续投脚本及两个PID/退出码/持久化回读产物，未在本轮重跑测试或构建；不能将历史Task9的44/88/17相加。核对报告为共享根 `stock-monitoring-task10-gate-review.md`。

唯一已报告的测试失败为AlertRuleForm中文用例要求jp/kr，与当前MarketRegion、选项常量及同文件中英反向断言冲突。Leader确认保持现有cn/hk/us范围，不增加市场功能；交Wren仅保留并纠正该过期用例及名称，记录有效RED后最小GREEN，不skip/删除用例或改产品迎合测试。Wren独占该测试文件及仓库外新返工支撑，定向7文件回归和lint；无相关源码变化时复用后端、跨进程、类型及构建证据。

原两条安全grep无匹配不能证明安全通过。另交Atlas独立只读核查Task10指定四文件及必要直接调用链，检查跨观点隔离、证据持久化、错误脱敏与Onyx合成探针边界，仅写独立报告。两项文件归属无重叠；Leader仍独占主计划/设计/CHANGELOG，无新规格。当前stock-desk共46条状态，原在制全部保护，不提交或清理。

Task9与Task10限定总门禁尚未完整验收，模拟盘不开始。目标视口/缩放/读屏/焦点恢复、真实模型/通知/调度/行情与服务端口未验；全仓114失败未归因，O01、U3真实K线与502、None缓存、历史TDD/static首次快照缺口保留，安全备份、可信撮合/每日净值及四库仍后续，实盘未启用。自动化检查无Stock临时监控需暂停，常驻自动化未动；下一步Wren/Atlas回交，Leader核对汇总。

### 8.32 Task10限定离线门禁收口，完整验收边界保留（2026-11-17）

Leader已核对Wren返工diff、RED/GREEN原日志及退出码、Atlas独立安全报告/探针源码与输出，并复查市场类型、选项常量、冻结证据、匿名裁决载荷及API序列化直接调用链。F-GATE-01关闭：仅保留并纠正原中文测试的名称及两条jp/kr断言，三个现有市场正向断言保留，未skip/删除用例或扩大产品功能。Wren改前18项中1失败，改后7文件116 passed、lint exit0；这是测试契约纠正，不是新增产品行为的严格TDD证明。

接受Task10限定离线门禁通过：Onyx的17后端文件210 passed及27 subtests passed、fake完整/不完整/陈旧阻断/告警恢复、两个独立进程同row/event续投、类型检查和外置构建证据继续有效；前端以Wren最终116 passed替代先前115/116失败结果，不能相加历史Task9的44/88/17。Leader本轮只核对日志、源码、哈希和文档，不宣称亲跑这些产品测试或探针。原两条grep exit1仅无匹配；Atlas在指定四文件及直接调用链内未发现阻断，不是全库安全通过。模型观点正文中的自报身份与普通字符串值中的合成token仍可保留，不能把结构化剔除/键名校验写成任意自由文本绝不泄露或注入绝不成功。

独立保护核对：stock-desk当前47条状态，仅增加一个目标测试；目标SHA与Wren后快照一致，排除该测试后的tracked diff SHA为049AFF057B27CEFC422136EC3AB0B9D9540850E4B73359C246346C30D03BDCE9，与返工前一致；28个未跟踪文件及49个static文件逐路径/SHA核对0差异。随后Leader仅更新本节、CHANGELOG及两份专题的过时验证状态，原设计和产品未变。共享核对报告stock-monitoring-task10-gate-review.md追加最终判定，原Onyx/Wren/Atlas证据不覆写；文档前快照位于共享stock-monitoring-task10-leader-check。无对应英文专题需同步，未提交。

限定离线门禁通过不关闭Task9完整页面验收或整平台发布门禁：360/768/1440、200%缩放、真实读屏/完整焦点恢复及真实模型/通知/调度/行情/服务端口仍未验。全仓114失败未归因，O01、U3真实K线未取/502未定、None缓存、历史严格TDD/static首次快照缺口保留。模拟盘不在本轮启动，安全备份、可信撮合/每日净值及后续四库仍按原计划后续处理，实盘未启用。已检查自动化，无Stock临时监控需暂停，常驻自动化未动。下一步负责人Leader，处理完整验收缺口；不把本轮限定通过当作发布或交易授权。

### 8.33 用户要求继续完成项目：先关闭重试焦点缺陷（2026-11-17）

用户要求“继续推进完成项目”。Leader恢复原Flow Kit standard/strict TDD及本计划，不重建规格。实查分支stock-desk、HEAD仍为9440b2a、47条在制；仓库1198个受版本控制或非忽略文件与49个static文件已作逐路径SHA快照，证据在共享stock-completion-ui。既有门禁继续有效，不把历史114失败当作当前重跑结果。

实际挂载Browser在独立127.0.0.1:5177固定数据页面复现：键盘Enter重试后按钮禁用，健康内容刷新时卸载，成功移除重试按钮后document.activeElement为BODY，不能认定完整焦点恢复通过。Leader串行独占AlertsPage.tsx及AlertsRealClientContract.test.tsx修复：先写真实组件/axios客户端合同RED，再最小实现。成功后提供可聚焦的重试结果，失败回到仍存在的原按钮；若等待期间用户已移到其他控件，不抢回焦点。不改变重试API、状态机或真实投递行为。

验收为真实客户端回归、定向前端7文件、lint/类型及外置构建、挂载Browser的键盘成功/失败复验，并核对static与其他源文件保护。后续继续原计划的完整页面、失败归因、真实联调与模拟盘/备份等阶段；真实读屏、目标视口和30个实际交易日均不能用模拟结果替代。无提交、实盘启用或真实通知发送授权；本次不执行这些操作。

焦点切片GREEN后继续处理同页已登记O01：仅HTTP 502/503或错误文本含这两个数字，不能证明外部网络故障。保留明确DNS/代理等网络证据的既有分类；普通服务失败使用通用HTTP错误及服务端原消息。先补parseApiError合同RED，再最小修改error.ts并回归既有调用页。此项现纳入用户要求的项目收口，不扩大市场或后台行为。

历史失败归因：现存t_fullregr.txt汇总114失败，但只能解析出112个唯一节点（20文件），不能假定缺失两项已通过。Leader以新隔离支撑真实执行其中11项（storage6、LLM迁移5），10失败/1通过，全部失败为临时SQLite删除时WinError32，非迁移业务断言失败。下一切片仅修改tests/test_storage.py、tests/test_llm_usage.py中的连接关闭和临时目录/引擎清理顺序，既有断言与产品storage.py保持原样；先保留上述RED，再GREEN及相邻存储回归。支撑与精确节点在共享stock-completion-failures，不覆盖原Task10证据。

下一组协议状态单测隔离复现14失败/1通过：失败均在原生Windows受产品platform_unsupported护栏提前拒绝，测试未到自己要验证的合成协议层。仅在tests/test_agent_backend_status_service.py的协议测试注入支持平台判定；原生Windows拒绝独立用例与产品护栏不改，不跳过或放宽协议断言，不启动真实Codex进程。保留本次RED，修改后回归该文件（其中两个既有POSIX进程测试在Windows原本跳过，不能算实测通过）。

资源清理修复后原11节点全部通过；扩至storage全文件和迁移类为31通过/1失败，暴露同时间戳消息的历史排序问题。原get_visible_conversation_messages已按created_at/id稳定排序，但get_conversation_history仅created_at倒序后reverse会在时间相同处颠倒问答。下一行为用显式相同created_at的内存库夹具写确定性RED，沿既有顺序增加id作为并列键，同步Web历史/会话标题查询的同一语义；不修改模型调用、缓存、对话内容或schema。受影响产品仅src/storage.py查询，测试仍在test_storage.py。使用llm-cache-optimizer核对历史上下文保留语义顺序，不引入缓存共享或提示词改写。

随后新建共享.stock-completion-venv（Python3.12.13），锁住旧环境实查117个分发包版本，仅补requirements已声明的yfinance/lark-oapi/imgkit及flake8/pytest-timeout所需依赖，新环境133包、共同117版本0变化、pip check通过；旧环境未修改。uv不在PATH的初次尝试未安装，改用Python自带venv及pip，按真实退出码留证。18个缺依赖候选在旧环境18失败，新环境16通过/2失败；残余两项是固定2025/2026分红夹具使用实际日期计算TTM导致断言过期。只修test_yfinance_fundamental_adapter.py的TTM时钟夹具并补一年外事件排除回归，不改产品取数/收益算法，不发行情或飞书请求。限定复验与全仓通过分开报告。

### 8.34 本轮收口结果与实际阻塞（2026-11-17）

Leader本轮实际执行而非引用队友结果：前端8文件126 passed；lint、tsc及外置Vite构建exit0。后端最终两批为存储/迁移/协议状态/会话/上下文77 passed、2个既有POSIX进程测试skipped，以及依赖恢复/分红24 passed；两批文件范围无重叠，不与历史210/44/88/17等相加。Python语法和定向关键flake8检查通过。初次上下文回归有24次公开分词字典下载被拦截，不能声称正常分词路径已验；补公开字典缓存并核对LiteLLM实际采用CUSTOM_TIKTOKEN_CACHE_DIR后最终77项复验通过、拦截记录0，未削弱网络拦截或替换分词逻辑。

三个产品问题已定向关闭：重试成功/失败焦点恢复（含用户移开时不抢焦点）、O01普通502/503错误归因、同时间戳对话排序。焦点有语义RED/GREEN及实际Browser Enter复验，1280×720；排序有同时间戳确定性RED/GREEN；测试资源/平台/分红时钟为夹具修正，不冒称产品TDD。累计43个历史节点已复验通过；现存清单其余69节点待复验，另有历史汇总与清单差2项无法还原，不将其写成通过或当前仍失败数。

原47条在制保持，新增目标变更后54条状态；逐文件哈希核对仅本轮明确的14个文件改变（含主计划、CHANGELOG、三专题和单个新增error测试），static49文件未变。旧Task9/Task10证据未覆盖，无提交或清理。源码/日志/哈希自审有记录，本轮未新增其他成员独立审查。Flow Kit脚本check/status因项目沿用等价主计划而没有.flow资产分别exit1/2，仅为模板结构不适用，未据此创建第二套规格。

支撑：共享stock-completion-ui（浏览器日志、RED/GREEN、前端检查、截图、前后哈希、verification.json）、stock-completion-failures（112节点清单、后端逐次日志/JUnit/隔离记录、环境锁及缓存）。统一说明stock-project-completion-progress.md。本轮隔离页面PID31172已停止，5177无监听，held=0；自动化只读检查无Stock临时监控需停，既有常驻事项未改。

项目未完成：Task9目标360/768/1440、200%缩放及真实读屏仍缺；当前仅挂载Browser，缩放键与窗口resize尝试未改变实际innerWidth=1280/innerHeight=720，不用CSS伪造视口或读屏。此前要求用户切到本机桌面的指导已在8.35纠正。真实LLM/通知/调度/行情联调、U3真实K线/502/None缓存、完整历史失败归因，以及账本完整门禁、模拟盘、Windows安全备份与后续四库仍待原顺序执行；模拟盘还需30个实际交易日，合成日期不替代。下一步负责人Leader；未因“继续完成项目”启用实盘、发送真实通知或跳过依赖门禁。

### 8.35 继续历史失败复验与既有修复独立核查（2026-11-18）

用户再次要求“继续推进”。根据用户实际设置截图及前轮核查，当前未发现接管本机Windows桌面的入口，私有桌面为隔离环境，不能用其替代本机桌面验收；不再要求用户反复寻找切换入口。真实读屏及目标视口/缩放继续列为待验，不阻塞其他可执行工作。

本轮沿原Flow Kit standard/strict TDD、原唯一设计与本计划，当前stock-desk仍54条在制，不提交或清理。安排Onyx只读重建剩余69个历史节点与新通过证据的映射，先审源码/导入链/隔离再定向复验安全可执行项，区分业务失败、夹具、平台、环境与隔离阻断，保留缺失2项。Atlas独立只读审上一轮三处产品修复（AlertsPage焦点、error.ts错误归因、storage.py同时间戳顺序）及相关合同测试、RED/GREEN和浏览器证据，不重复全门禁。无仓库文件修改并行冲突；仅各自写新的共享证据目录。Leader独占设计、主计划、CHANGELOG及统一收口记录，回交后核对再安排最小修复。现有历史通过数不在安排阶段增加；不启动main/server/真实调度、模型、通知、行情或交易，不读真实.env、数据库内容或秘密，不用mock移除被验风险层。

### 8.36 剩余节点回交核对与定点处理（2026-11-18）

Leader亲核Onyx清单与原始JUnit/exit/isolation，标准库验证脚本exit0；112个唯一历史节点为43个前轮通过+4个新增通过+65个待处理，无交叉遗漏，另2项原记录缺失。65个分为缺akshare 6、待目标平台45、平台测试合同冲突1、缺工具3、进程隔离阻断10；归因不等于已解决。4个新增通过所在A/B批次退出码均1（分别3通过/2失败、1通过/9失败），C/D也均1；不采纳回交“对应exit0”的文字。拦截分别0/9/2/2，未将失败批次或隔离拦截写成门禁通过。6个缺包节点中1个未执行，补包后须重新归因后续路径。当前1199个源码哈希与回交完全一致；此保护核对截至本节及CHANGELOG修改之前。

Atlas额度中断，缺最终审查报告，三处修复独立审查未完成；Wren接手同范围只读核查，保留Atlas中间目录，新报告stock-completion-fixes-review-wren.md及同名支撑。Tuli仅建新.stock-akshare-acceptance-venv，以现有验收环境全部133包版本为约束补已声明akshare，保留两个既有环境，完成pip check/差异记录后回Leader；不执行应用测试。Onyx仅写tests/test_system_config_api.py纠正草稿预览测试的平台依赖：亲跑改前复现、显式注入支持平台保留模拟协议与草稿不落盘断言，验证真实Windows拒绝合同不变；不改产品护栏、不skip。三项无写范围重叠，Leader独占设计/本计划/CHANGELOG/统一进度。新任务回交前均不计完成。

证据在Leader共享根stock-completion-leader-reconciliation（review.md、verify.py、verification.json），统一进度stock-project-completion-progress.md。未重跑产品全门禁；Task9、真实模型/通知/调度/行情/服务联调、U3/None缓存、目标平台进程合同、账本/模拟盘/备份/后续四库仍待按原依赖推进，模拟盘30个实际交易日不能被合成日期替代，实盘未启用。自动化核对无Stock临时监控需停。

### 8.37 Windows 定向复验（2026-11-21）

历史通过数从 53 增至 62，112 项中剩余 50 项，另有 2 项原记录缺失。新增为 8 项 Local CLI 和 1 项 Docker 入口语法。Local CLI 诊断预览在脱敏前将 CRLF 统一为 LF，新增 LF/CRLF 边界测试先复现差异后通过。OpenCode 中文事件由测试夹具显式写成 UTF-8。包含 9 个历史节点和 2 个参数化回归的新批次 11 项通过，另有 261 项诊断定向回归通过，两批均退出 0，存在重叠用例。

Docker 语法由 Git 提供的 sh 执行 `-n`，实际容器和两项挂载权限测试仍待验。OpenCode 的 POSIX 权限节点仍失败，Windows DACL 待验证。LiteLLM 1.109.1 本机回环请求实际包含显式传入的 `prompt_cache_key`，原测试仍失败；两项应用侧能力注册和提示生成回归通过。Node6 的启动前隔离仍无可验证环境，业务用例仍待首次受控运行。未运行真实服务、模型或交易，冷启动、完整浏览器、真实联调和模拟盘仍待验。

逐项校验和原始 JUnit 在 Leader 共享根 `stock-resume-verification-20261121`。当前统一进度见 `stock-project-completion-progress.md` 的 2026-11-21 节。

### 8.38 告警中心窄屏复验和缓存请求测试（2026-11-21）

默认 Stock 地址无监听。复用隔离演示服务从挂载 Browser 查看实际前端，固定数据下复现 360、768 像素整页横向溢出。告警中心为窄屏网格显式声明单列，360、768、1440 像素的嵌入式 Chrome 视口复验均无整页溢出，宽表仍可独立滚动。360 像素下测试通知重试，记录转为待发送，结果提示获得焦点。40 项前端定向回归、lint、应用类型检查和仓库外构建均退出 0。浏览器 200% 缩放、真实读屏和服务联调仍待验。

Provider Cache 用真实项目能力判定后的请求参数，经 LiteLLM 1.109.1 向隔离回环捕获器发送，模型和消息正常传输，未验证路由的请求体无缓存键。旧测试绕过了项目能力判定，纠正测试后生产策略未改。同文件 18 项通过，历史通过数从 62 增至 63，剩余 49 项，另有 2 项历史原记录缺失。Node6、冷启动和模拟盘依旧待验。

证据在 Leader 共享根 `stock-browser-20261121`。目录包含截图、前后端验证日志、历史节点映射和当前服务状态。演示页仅监听回环，视口测试服务已关闭。
