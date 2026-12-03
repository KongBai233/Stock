# Stock Desk 监控与运维指南

本文档系统说明 Stock Desk 监控子系统的架构设计、交易时段调度、游标断点防雪崩、预算预留与结算生命周期、告警持久化状态机及通知发件箱运维机制。

> [!NOTE]
> 关联设计与专题文档：
> - 模型裁决共识机制：[model-consensus.md](model-consensus.md)
> - 告警规则与发件箱：[alerts.md](alerts.md)
> - 外部通知渠道配置：[notifications.md](notifications.md)
> - 分析上下文快照契约：[analysis-context-pack.md](analysis-context-pack.md)

---

## 今日总览和个股工作台

在「今日总览」的「自选看盘」里可以筛选分组、查看行情，也可以点「编辑」填写分组和备注。未分组的标的自动显示在「默认」，分组名称留空会回到「默认」。自选成员仍由 `STOCK_LIST` 管理，分组和备注保存在同一 Stock 实例的 SQLite 中，移出自选后重新加入时会恢复。首页批量分析继续使用原有自选列表。

看盘表每次读取当前页的 A 股、港股行情。行情时间以数据源上报时间为准，按东八区显示。源未提供可靠时间时显示「时效未知」，过期行情和不可用行情分别标记。其他市场的自选仍可见，行情和工作台暂不覆盖。页面刷新只读取数据，告警与推送继续由后台任务负责。

点击 A 股或港股标的可打开个股工作台。图表展示最近最多 90 根有效日 K 线，支持 MA5／10／20／60、成交量、RSI 14 和 MACD。指标使用同批日线的收盘价，图上标注价格复权口径，样本不足时留空。更早的日线用于计算窗口内的指标。

## 1. 架构定位与核心原则

Stock Desk 监控子系统负责在盘中交易时段及收盘后，按照预设车道节奏驱动行情拉取、资讯扫描与模型共识。在监控编排器（MonitoringOrchestrator）中，告警评估器（alert_evaluator）默认仅为无害空实现（no-op）；生产环境中的告警规则计算（AlertWorker）与通知出匣投递（NotificationOutboxWorker）由独立后台任务执行，且依赖独立的配置开关。拥有相关配置开关并不等同于后台调度进程已存活或整条链路已全量连通。

核心设计原则：
1. **槽位状态与租约回收**：所有监控执行均绑定持久化槽位（Slot），终态记录（`succeeded`、`failed`、`skipped`）拒绝重复认领；对于因进程崩溃或异常超期（超过 30 分钟租约）的 `claimed` 槽位，允许后续 worker 回收原行重新执行，下游业务副作用需自行保证幂等。
2. **防雪崩断点恢复**：系统离线或异常恢复后，调度器每次仅向前推算当前时刻最近的一个有效候选槽位并经游标过滤，拒绝级联回溯重放错过的全部历史切片。
3. **Fail-Closed 预算守护**：外部数据与 LLM 调用前必须完成预算硬上限准入与预留；未配置或未显式声明成本的外部调用一律拒绝放行。若外部网络调用已实际发出，即使后续处理发生异常或失败，仍按保守预估完成结算入账以对齐上游潜在账单。
4. **有状态告警与发件箱出匣**：目标状态按规则去重，外部通知投递均由持久化发件箱（Outbox）异步执行，采用**至少一次（at-least-once）传递语义**；网络调用本身存在重复推送以及极端情况下最终未送达的风险，**系统与网络本身不承诺绝对必达**。
5. **只读安全与装配依赖**：监控系统仅执行分析、评估与通知投递，不具备任何真实交易或下单权限；`POST /run-due` 具备游标幂等防护，但游标不是访问控制或鉴权边界，API 访问仍受既有可配置认证中间件管控。

---

## 2. 交易时段、监控车道与固定节奏

### 2.1 支持市场与日历映射

监控调度器通过 `ExchangeCalendarAdapter` 将交易日历对接至标准交易所日历（`exchange_calendars`）：

| 市场代码 | 交易所标识 | 本地时区 | 对应日历 | 交易时段特征 |
|---|---|---|---|---|
| `cn` | `XSHG` | `Asia/Shanghai` | 上海证券交易所 | 包含早盘、午间休市（11:30~13:00）与午盘 |
| `hk` | `XHKG` | `Asia/Hong_Kong` | 香港交易所 | 包含早盘、午间休市（12:00~13:00）与午盘 |

> [!IMPORTANT]
> 当前监控调度仅支持 `cn` 与 `hk` 两个市场，不支持美股（`us`）或其他海外市场的盘中自动化监控。

### 2.2 监控车道（Lanes）与执行节奏

系统定义了 3 条独立监控车道（`MONITOR_LANES`）：

| 车道标识 (`lane`) | 节奏间隔 | 触发时段 | 说明 |
|---|---|---|---|
| `quote_10m` | 10 分钟 | 交易时段内（开盘至午休、午休至收盘） | 盘中高频行情刷新、异动检测与基础指标计算 |
| `news_30m` | 30 分钟 | 交易时段内 | 盘中财经要闻、公告与风险事件扫描 |
| `close_deep` | 收盘后 20 分钟（一次性） | 收盘时间 + 20 分钟延迟 | 盘后全天数据归档、大盘复盘及深度模型分析 |

盘中监控为模拟盘保存受监控标的的有效买卖报价，并处理相应的待成交委托。官方收盘任务先结清到期委托，再用既有基线和成交回执对账。验收日按纸面账户和市场登记，要求收盘任务成功、证据齐备且模拟验证已启用。重试使用原任务的完成时间，次日补跑不会补记旧交易日。

### 2.3 Stock Desk V1 固定配置约束

为避免生产环境中因不合理的调度配置导致接口频控封禁或预算失控，Stock Desk V1 对监控节奏实施了**代码级固定约束**（定义于 `src/config.py`）：

```bash
# 监控总开关（默认 false，开启需显式设为 true）
STOCK_DESK_MONITOR_ENABLED=false

# 盘中固定节奏（V1 必须严格等于以下数值，修改将抛出 ValueError）
STOCK_DESK_INTRADAY_INTERVAL_MINUTES=10
STOCK_DESK_NEWS_INTERVAL_MINUTES=30
STOCK_DESK_CLOSE_DELAY_MINUTES=20
STOCK_DESK_LLM_SYMBOL_COOLDOWN_MINUTES=120
STOCK_DESK_MAX_INSTRUMENTS=20
```

- 若在环境配置中修改上述 5 项非默认值，应用启动校验将直接报错阻断：`Stock Desk V1 requires {env_name}={required}`。
- `STOCK_DESK_MAX_INSTRUMENTS` 限制单次监控自选股最大容量为 20 只。

---

## 3. 调度游标（Cursor）与断点防雪崩

### 3.1 槽位标识与数据库游标

每个需要执行的调度动作被建模为一个唯一的不可变槽位 `MonitorSlot`：
- `job_key`：格式为 `{lane}:{market}:{target}`（例如 `quote_10m:cn:market`）。
- `scheduled_slot`：该车道在交易日历上对应的标准理论触发时刻（统一转换为时区感知的 UTC 时间）。

持久化游标存储于 `monitor_job_cursors` 表中，记录：
- `last_scheduled_slot`：最新已执行或认领的计划槽位时刻。
- `last_started_at`：最近一次启动时间。
- `last_success_at`：最近一次执行成功时间。
- `last_error`：最近一次失败的脱敏错误诊断。

### 3.2 离线恢复与候选槽位计算（Anti-Thundering Herd）

当调度器计算到期槽位时（`MarketMonitorSchedule.due_slots()`）：
- **盘中车道**：通过 `_latest_intraday_slot()` 在交易日历中向前推算，若当前处于休市或盘后，则返回当天最后一个盘中槽位候选。
- **收盘深度车道**：若当前尚未达到收盘+20分钟，或当天非交易日，`close_deep` 会回溯至最近的**前一交易日收盘槽位**作为候选。因此非开盘时间不必然“无槽位”，前一交易日未执行的收盘分析仍可被检出。
- **游标过滤**：所有候选槽位必须满足 `slot.scheduled_slot > last_scheduled_slot`（即严格晚于游标已记录的槽位时刻）才会被认定为到期（due）。
- **防雪崩特征**：每次调度推算**每条车道至多产出一个最新合格槽位**。系统绝不会回溯重放离线期间错过的所有历史 10 分钟切片，但也不能理解为“永久保证每车道只跑一次”；随着时间推移产生新的合格时钟切片后，新槽位仍会被继续触发。

### 3.3 槽位认领与租约机制（Lease）

在执行实际业务逻辑前，编排器通过 `MonitoringRepository.claim_slot()` 认领槽位：
- **终态拒绝**：若该槽位在 `monitor_runs` 中已存在终态记录（`succeeded`、`failed`、`skipped`），认领立即返回 `None`，绝不重复执行。
- **租约有效期保护**：若存在处于 `claimed` 状态的记录，且其 `started_at` 距当前时间在 30 分钟以内（`_CLAIM_LEASE = 30m`），按租约占用返回 `None` 跳过；租约本身不证明 worker 健康。
- **租约超时回收（Reclaim）**：若 `claimed` 记录已超过 30 分钟仍未完结（通常为执行 worker 异常崩溃或网络断连），当前 worker 允许**回收该原行**重新认领（更新 `started_at` 并追加 `reclaimed_attempts` 审计记录）。**因此槽位执行可能发生重入，业务逻辑必须具备幂等处理能力**。
- **未来槽位防护**：若 `scheduled_slot > now_utc`，系统直接抛出 `ValueError("cannot claim a future monitoring slot")`，拒绝提前执行未到期槽位。

---

## 4. 分析预算硬上限与生命周期管理

分析预算由 `AnalysisBudgetService` 统一管理，防止自动化调用导致高额费用。

### 4.1 预算资金池定义

系统划分两个隔离的预算资金池：

| 资金池 (`budget_pool`) | 覆盖类型 (`kind`) | 周期 Key 格式 | 默认额度 | 额度说明 |
|---|---|---|---|---|
| `data_monthly` | `market_data`, `news` | `%Y-%m` (如 `2026-11`) | 100.0000 CNY | 月度数据总额度，上限 100 元；设为 0 可完全关闭付费数据源 |
| `llm_daily` | `llm` | `%Y-%m-%d` (如 `2026-11-17`) | 0.0000 CNY | 每日 LLM 额度；默认 0 元，未配置正数前定时 LLM 保持关闭 |

### 4.2 预算预留、发出判定与结算生命周期

所有外部付费调用必须遵循严格的预算控制生命周期：

```
[外部调用准备]
       │
       ▼
1. reserve() ──(预算超限 / 未知成本)──► [抛出异常，Fail-Closed 终止]
       │
       ├─ (成功预留，状态 reserved)
       ▼
[发起 Provider 调用]
       │
       ├──► 外部网络调用已发出 (external_call_started = True)
       │         │
       │         ├── 调用成功 ──► 2. finalize(actual_cny) [状态 finalized]
       │         │
       │         └── 调用异常/失败 ──► 2. finalize(estimated_cny) [状态 finalized]
       │              (上游可能已计费，按保守预估落账，不可 cancel 释放)
       │
       └──► 外部调用尚未发出即失败 (external_call_started = False)
                 │
                 └── 本地校验/排队异常 ──► 3. cancel() [状态 cancelled 释放预留]
```

1. **预留 (`reserve`)**：
   - 检查 `(已结转额度 + 当前所有预留额度 + 本次预估额度) <= 资金池上限`。若超出则抛出 `BudgetExceededError`。
   - 写入 `analysis_budget_reservations` 表，状态为 `reserved`。
2. **结算 (`finalize`)**：
   - **成功结算**：外部调用成功且取得实际账单时，以 `actual_cny` 结转入账；若无实际细目则以 `estimated_cny` 结转，状态转为 `finalized`。
   - **发出后失败结算**：若外部网络请求**已经发出**（`external_call_started = True`，见 `monitoring_orchestrator.py:384-386`、`model_opinion_service.py:251-256`、`consensus_service.py:568-573`），即使后续遇到网络中断、HTTP 5xx 错误或返回报文解析异常，**系统仍强制调用 `finalize()` 按保守预估成本结转扣费**。这是因为上游 Provider 很可能已经接收并处理了该请求，运维不可假设失败即能自动退还预算。
3. **取消 (`cancel`)**：
   - 数据 fetch 动作一旦进入执行，若发生异常或超时，编排器一律调用 `finalize(reservation.id)` 按保守预估成本结算扣除（`monitoring_orchestrator.py:384-387`），防止上游已产生调用而本地预算未入账；观点与裁决调用中，底层根据 `outcome.external_call_started` 标志进行结算，只要外部调用已开始或状态未知，均保守执行 `finalize`；仅在未发生实际外部调用即被前置拦截（如参数校验失败或本地预检查阻断）时才调用 `cancel()` 释放预留额度。

### 4.3 未知费用失败关闭（Fail-Closed on Unknown Cost）

为杜绝隐式账单泄漏，系统对调用成本实施**显式白名单机制**：
- 环境变量 `STOCK_DESK_PROVIDER_COSTS_CNY_JSON` 记录 `provider/purpose` 单次保守扣费（单位 CNY，最多 4 位小数）。
- 配置示例：
  ```json
  {"tushare/quote": "0.0100", "openai/opinion": "0.0500"}
  ```
- **Fail-Closed 规则**：
  - 调用外部接口时，若未在 JSON 中声明该 `provider/purpose` 的成本，且调用处未显式声明为免费（`declared=0`），系统立即抛出 `UnknownProviderCostError`，拒绝放行网络请求。
  - 严禁在此配置项中填写 API Key、Token 或任何真实凭据。

---

## 5. 有状态告警与发件箱交付机制

告警评估由 `AlertRepository` 与 `NotificationOutboxWorker` 协同处理，保证告警具备迟滞防抖能力与可靠通知投递。

### 5.1 告警生命周期与恢复迟滞（Hysteresis）

每个规则针对具体标的的展开项以 `(rule_id, target)` 作为唯一状态记录（存储于 `alert_states`）：

- **初次触发**：进入 `active` 状态，生成 `triggered` 事件，`enter_count` +1。
- **状态更新**：在 `active` 状态下，若严重度（`severity`）改变或关键数据指纹（`fingerprint`）发生实质变化，生成 `updated` 事件；若指纹未变则就地抑制，不重复发信。
- **恢复迟滞**：当连续 `recovery_observations`（默认 2 次）观察为正常状态后，才正式发射 `recovered` 事件并重置为 `normal`，避免临界波动频繁报送。

### 5.2 渠道分级路由规则

告警严重级别与通知渠道严格按策略分级：
- `info` 级别：仅投递至系统站内信渠道（`station`）。
- `warning` / `critical` 级别：同时投递至站内信（`station`）与企业微信机器人（`wecom`）。

### 5.3 发件箱退避重试、死信与人工恢复（Outbox Pattern）

告警触发与发件箱写入在**同一数据库事务中原子提交**，确保事件不丢失：
- **初始状态**：入库为 `pending`。
- **可重试错误退避**：若投递失败且错误被标识为可重试（`retryable=True`，如网络超时、5xx 服务端暂时错误），依次按以下退避间隔重试（`OUTBOX_RETRY_DELAYS_MINUTES`）：
  - 第 1 次失败：等待 1 分钟
  - 第 2 次失败：等待 5 分钟
  - 第 3 次失败：等待 30 分钟
  - 第 4 次失败：等待 120 分钟
- **死信条件 (`dead_letter`)**：
  1. 累计尝试达到第 5 次（第 5 次是第 5 次失败尝试，而非初次失败后再重试 5 次；`OUTBOX_MAX_ATTEMPTS = 5`）仍未成功，状态转为 `dead_letter`。
  2. 若遇到**不可重试错误**（`retryable=False`，如 Webhook 地址非法、鉴权认证永久失败、格式拒绝等），**系统直接立即转入 `dead_letter`**，不执行任何无效的定时退避重试。
- **人工重试机制 (`retry_dead_letter`)**：
  - 用户排查 Webhook 或网络配置后，可通过运维 API 触发重试。
   - **状态重置边界**：重试操作沿用原 outbox 记录行（保留相同 `id` 与 `event_id`），但将 `status` 重置为 `pending`，将 `attempt_count` 重置为 `0`，设置 `next_attempt_at = now`（立即进入待拉取就绪态），并清空 `last_error` 与 `lease_until`，重开一轮尝试周期。
  - **历史留存**：此前所有历史投递尝试明细依然完整保存在 `alert_notifications` 审计表中，不会被抹除。
- **至少一次（At-Least-Once）交付语义与限制**：
  > [!WARNING]
   > 外部通知出匣机制通过持久化退避重试采用至少一次（at-least-once）交付语义。网络调用存在重复推送风险，若外部 Webhook 永久不可达或死信未被人工处理，通知存在最终未能送达的风险。系统与网络环境不承诺跨网络边界的 exactly-once（恰好一次）交付，也不提供消息必定最终送达的绝对保证。

---

## 6. 运行时装配、开关依赖与 API 边界

### 6.1 运行时装配依赖与四路由要求

通过 `create_runtime_monitoring_orchestrator()` 组装运行时编排器时，系统具备严格的前置断言：
1. **四条独立 LLM 路由**：必须在配置中解析出至少 4 条独立的模型路由（包含 3 观点模型与 1 独立裁决模型），且 4 个 Provider 身份必须互不相同（`len(distinct_provider_ids) == 4`）。
2. **LiteLLM 后端依赖**：多 Provider 运行时编排器必须依托 LiteLLM 后端运行，否则启动抛出 `ValueError`。
3. **告警评估器在编排器中默认 No-Op**：
   - 在 `monitoring_orchestrator.py:803` 中，编排器默认挂载的 `alert_evaluator` 是一个空函数（`lambda _instrument, _quote: None`）。
   - **核心概念解耦**：盘中监控编排器本身仅负责行情/新闻刷新、证据包生成与共识触发。

### 6.2 独立后台任务与开关依赖关系

完整的监控分析与告警投递流水线依托**两个独立的配置开关**驱动：

```
[STOCK_DESK_MONITOR_ENABLED=true] ──► 驱动盘中行情/资讯槽位计算与模型共识 (MonitoringOrchestrator)
[AGENT_EVENT_MONITOR_ENABLED=true] ──► 驱动后台告警评估 (AlertWorker) 与发件箱重试投递 (NotificationOutboxWorker)
```

- **仅开启 `STOCK_DESK_MONITOR_ENABLED=true`**：只会启动盘中槽位调度与数据获取，**不会自动开始告警规则轮询与发件箱后台投递**。
- **开启告警与发件箱**：必须同时配置 `AGENT_EVENT_MONITOR_ENABLED=true`（定义于 `runtime_scheduler.py:74, 161`），系统才会向后台注册 `agent_event_monitor`（告警轮询）与 `alert_notification_outbox`（发件箱重试）两个守护任务。

### 6.3 运维与可观测 API

所有运维接口均位于 `/api/v1/monitoring` 与 `/api/v1/alerts`：

| HTTP 动作 | 接口路径 | 读写属性 | 说明 |
|---|---|---|---|
| `GET` | `/api/v1/monitoring/status` | 只读 | 获取监控调度整体健康状态、游标列表、近期运行统计、告警状态计数及发件箱队列统计 |
| `GET` | `/api/v1/monitoring/runs` | 只读 | 查询近期监控槽位执行记录，支持 `limit` 参数（1~1000） |
| `POST` | `/api/v1/monitoring/run-due` | 触发执行 | 触发当前已到期的所有监控槽位。具备游标幂等防护，不提供 bypass 参数；重复调用返回 `already_claimed` |
| `GET` | `/api/v1/alerts/states` | 只读 | 分页查询持久化告警状态列表，支持按 `rule_id`、`current_state`（`active`/`normal`）过滤 |
| `GET` | `/api/v1/alerts/outbox` | 只读 | 查询发件箱队列，支持按状态（`pending`/`retry`/`processing`/`sent`/`dead_letter`）过滤 |
| `POST` | `/api/v1/alerts/outbox/{id}/retry` | 写操作 | 将指定 `dead_letter` 死信行重新置为 `pending`，重置重试计数为 0，保留原行 ID 与事件身份 |

> [!NOTE]
> 接口的“游标保护”仅指 `POST /run-due` 依托数据库游标避免重复调度计算，**游标绝非系统的权限或认证边界**。API 的访问安全性依赖既有系统的可配置身份认证机制。

---

## 7. Web 前端可观测看板与文案规范

Web 告警中心（`/alerts`）看板汇聚了告警与发件箱运行指标：

### 7.1 核心指标卡文案含义

1. **监控状态卡片**：
   - 渲染文案：`已启用（配置）`、`未启用（配置）` 或 `--`。
   - 业务含义：该字段直接映射自后端 `monitoringStatus.enabled`（即配置项 `STOCK_DESK_MONITOR_ENABLED`）。
   - **注意**：展示 `已启用（配置）` 仅代表系统已开启监控配置，**绝不能作为后台守护进程或 Worker 线程当前真实处于存活运行状态的证明**。
2. **活跃告警卡片**：
   - 展示当前持久化处于 `active` 状态的告警总数。
3. **本页恢复次数卡片**：
   - 渲染文案：标题为 `本页恢复次数（最多 20 条）`。
   - 统计规则：由于前端采用分页展示，该指标仅累加当前页（最多 20 条）各标的的 `recoveryCount`。
   - **空值与失败展示边界**：若告警状态列表成功加载且为空（`alertStatesTotal == 0`），数值正常显示为 `0`；仅在未加载或请求失败（`alertStatesFailed || alertStatesTotal == null`）时显示 `--`。

### 7.2 健康区独立数据表规范

健康看板包含两张独立数据表，均配置了屏幕阅读器可访问名称（`<caption className="sr-only">`）：
1. **「持久化告警状态」表**（角色 `table`，可访问名称「持久化告警状态」，不是 HTML `name` 属性选择器）：
   - 列头（5 列）：标的、状态、严重度、触发/更新/恢复、更新时间。
   - 展示各标的当前的生命周期阶段及触发累计；若列表为空则提示「暂无持久化告警状态」。
2. **「通知投递队列」表**（角色 `table`，可访问名称「通知投递队列」）：
   - 列头（6 列）：渠道、投递状态、尝试次数、下次重试时间、错误诊断、操作。
   - 支持对 `dead_letter` 状态的行点击「重试通知」按钮，调用后端重试接口。

---

## 8. 安全操作顺序与故障排查指南

### 8.1 生产部署与启动次序

```
1. 检查配置 ──► 2. 声明成本 ──► 3. 准备存储 ──► 4. 启动服务 ──► 5. 校验健康
```

1. **检查环境配置**：
   - 确认 `STOCK_DESK_MONITOR_ENABLED=true` 与 `AGENT_EVENT_MONITOR_ENABLED=true` 均按需开启。
   - 核对固定节奏参数与数据上限未被篡改。
2. **声明 Provider 成本**：
   - 在 `STOCK_DESK_PROVIDER_COSTS_CNY_JSON` 中为本次启用的数据源和 LLM 模型声明单次成本。
   - 设置 `STOCK_DESK_DATA_MONTHLY_BUDGET_CNY` 与 `STOCK_DESK_LLM_DAILY_BUDGET_CNY` 合理上限。
3. **验证存储与数据卷**：
   - 确保 SQLite 数据库文件所在目录具备持久化存储卷（Docker 部署需挂载 `data/` 目录），避免容器销毁导致游标与发件箱丢失。
4. **启动服务与 Worker 进程**：
   - 运行带调度的主服务：`python main.py --serve --schedule`。
5. **验证健康状态**：
   - 调用 `GET /api/v1/monitoring/status`，确认 `cursors` 成功初始化且无阻断性错误。

### 8.2 典型故障排查对照表

| 现象 | 排查方向 | 推荐操作 |
|---|---|---|
| `POST /run-due` 响应为空或 slot 未执行 | 检查交易日历、各车道最新候选与游标 `last_scheduled_slot` | 可能因无新候选或已认领而跳过，须结合响应及运行记录判断。盘后仍可能有当天盘中候选，`close_deep` 在当天收盘延迟未到或非交易日可取前一交易日候选；非开盘时间不等于无到期槽位 |
| 外部调用失败但预算仍被扣减 | 外部网络请求已实际发出 (`external_call_started = True`) | 属于符合设计的正常行为。已发出的外部调用按预估扣除预算以对齐上游账单，运维不可视其为失败自动退款 |
| 外部调用报 `UnknownProviderCostError` | `STOCK_DESK_PROVIDER_COSTS_CNY_JSON` 缺少对应 key | 在 JSON 中为该 `provider/purpose` 添加合法成本数值或显式声明 0 |
| 分析流程报 `BudgetExceededError` | 当月数据或当日 LLM 预算已耗尽 | 检查 `AnalysisBudgetService.summary()`，视需要合理追加日/月度预算上限 |
| 发件箱直接出现 `dead_letter` 死信未重试 | 遇到不可重试错误（如 Webhook 格式拒绝、鉴权失败） | 查看 `error_code` 与 `diagnostics`。修复配置后，在 Web 页面点击「重试通知」重置重试计数 |

---

## 9. 验证状态与限制边界

> [!CAUTION]
> **真实运行环境与未验证限制声明**：
> 1. 本文档基于当前源码（`src/services/market_monitor_schedule.py`、`src/services/analysis_budget_service.py`、`src/repositories/monitoring_repo.py`、`src/repositories/alert_repo.py` 等）的静态实现与测试用例编写。
> 2. **代码支持不等于全量线上联调通过**：当前验证依据来自于定向隔离测试（如 API 合同、组件渲染、固定数据页面），尚未在全量生产后台中启动真实服务与真实外部行情源、真实企业微信服务器及真实 LLM 服务进行在线联调。
> 3. **验证状态（2026-11-17）**：Task 10 限定离线门禁已通过，原证据为17个后端文件210项及27个子测试、7个前端文件116项；不与后续回归相加。后续修复重试焦点和普通503误归因，8个前端文件126项、lint、类型及仓库外构建通过，1280×720固定数据页面确认重试成功/失败焦点恢复。fake发送边界下，两个独立进程已验证同一发件箱记录从失败重试到成功，并保留两次尝试历史；不代表真实通知必达或真实调度联调通过。Task 9完整验收仍未通过：目标视口、200%缩放与真实读屏未验。真实模型、通知、调度及行情联调未验；历史失败已有部分归因复验，其余未关闭，不能视为全仓通过。模拟交易未开始，实盘未启用。
> 4. 文档中出现的所有股票代码（如 `999999.SH (虚构标的)` 等）均为**明确标注的虚构示例**，不构成任何真实投资建议或执行代码。
