# -*- coding: utf-8 -*-
"""Portfolio API schemas."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from src.schemas.portfolio_ledger import (
    PortfolioBrokerProfileUpsertRequest as _PortfolioBrokerProfileUpsertRequest,
    PortfolioInstrumentUpsertRequest as _PortfolioInstrumentUpsertRequest,
    PortfolioOpeningCashCreateRequest as _PortfolioOpeningCashCreateRequest,
    PortfolioOpeningPositionCreateRequest as _PortfolioOpeningPositionCreateRequest,
    PortfolioStrategyProfileUpsertRequest as _PortfolioStrategyProfileUpsertRequest,
)


class PortfolioInstrumentUpsertRequest(_PortfolioInstrumentUpsertRequest):
    pass


class PortfolioOpeningPositionCreateRequest(_PortfolioOpeningPositionCreateRequest):
    pass


class PortfolioOpeningCashCreateRequest(_PortfolioOpeningCashCreateRequest):
    pass


class PortfolioStrategyProfileUpsertRequest(_PortfolioStrategyProfileUpsertRequest):
    pass


class PortfolioBrokerProfileUpsertRequest(_PortfolioBrokerProfileUpsertRequest):
    pass


class PortfolioAccountCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    broker: Optional[str] = Field(None, max_length=64)
    market: Literal["cn", "hk", "us", "jp", "kr", "tw"] = "cn"
    base_currency: str = Field("CNY", min_length=3, max_length=8)
    owner_id: Optional[str] = Field(None, max_length=64)


class PortfolioAccountUpdateRequest(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=64)
    broker: Optional[str] = Field(None, max_length=64)
    market: Optional[Literal["cn", "hk", "us", "jp", "kr", "tw"]] = None
    base_currency: Optional[str] = Field(None, min_length=3, max_length=8)
    owner_id: Optional[str] = Field(None, max_length=64)
    is_active: Optional[bool] = None


class PortfolioAccountItem(BaseModel):
    id: int
    owner_id: Optional[str] = None
    name: str
    broker: Optional[str] = None
    market: str
    base_currency: str
    is_active: bool
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class PortfolioAccountListResponse(BaseModel):
    accounts: List[PortfolioAccountItem] = Field(default_factory=list)


class PortfolioInstrumentItem(BaseModel):
    id: int
    market: Literal["cn", "hk"]
    symbol: str
    asset_type: Literal["stock", "etf", "exchange_fund", "convertible_bond", "cash"]
    currency: str
    lot_size: Optional[float] = None
    name: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class PortfolioOpeningPositionItem(BaseModel):
    id: int
    account_id: int
    market: Literal["cn", "hk"]
    symbol: str
    effective_date: str
    quantity: float
    unit_cost: float
    broker_unit_cost: Optional[float] = None
    created_at: Optional[str] = None


class PortfolioOpeningPositionListResponse(BaseModel):
    items: List[PortfolioOpeningPositionItem] = Field(default_factory=list)


class PortfolioOpeningCashItem(BaseModel):
    id: int
    account_id: int
    currency: str
    effective_date: str
    amount: float
    created_at: Optional[str] = None


class PortfolioOpeningCashListResponse(BaseModel):
    items: List[PortfolioOpeningCashItem] = Field(default_factory=list)


class PortfolioStrategyProfileItem(BaseModel):
    id: int
    account_id: int
    objective: str
    horizon: str
    risk_level: Literal["low", "medium", "high"]
    max_position_weight: float
    notes: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class PortfolioBrokerProfileItem(BaseModel):
    id: int
    account_id: int
    broker: str
    hk_channel: Literal["unknown", "hk_connect", "direct_hk"]
    evidence: Dict[str, Any] = Field(default_factory=dict)
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class PortfolioTradeCreateRequest(BaseModel):
    account_id: int
    symbol: str = Field(..., min_length=1, max_length=16)
    trade_date: date
    side: Literal["buy", "sell"]
    quantity: float = Field(..., gt=0)
    price: float = Field(..., gt=0)
    fee: float = Field(0.0, ge=0)
    tax: float = Field(0.0, ge=0)
    market: Optional[Literal["cn", "hk", "us", "jp", "kr", "tw"]] = None
    currency: Optional[str] = Field(None, min_length=3, max_length=8)
    trade_uid: Optional[str] = Field(None, max_length=128)
    note: Optional[str] = Field(None, max_length=255)


class PortfolioCashLedgerCreateRequest(BaseModel):
    account_id: int
    event_date: date
    direction: Literal["in", "out"]
    amount: float = Field(..., gt=0)
    currency: Optional[str] = Field(None, min_length=3, max_length=8)
    note: Optional[str] = Field(None, max_length=255)


class PortfolioCorporateActionCreateRequest(BaseModel):
    account_id: int
    symbol: str = Field(..., min_length=1, max_length=16)
    effective_date: date
    action_type: Literal["cash_dividend", "split_adjustment"]
    market: Optional[Literal["cn", "hk", "us", "jp", "kr", "tw"]] = None
    currency: Optional[str] = Field(None, min_length=3, max_length=8)
    cash_dividend_per_share: Optional[float] = Field(None, ge=0)
    split_ratio: Optional[float] = Field(None, gt=0)
    note: Optional[str] = Field(None, max_length=255)


class PortfolioEventCreatedResponse(BaseModel):
    id: int


class PortfolioReversalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class PortfolioReversalResponse(BaseModel):
    id: int
    account_id: int
    event_type: Literal["trade", "cash", "corporate_action", "opening_position", "opening_cash"]
    event_id: int
    reason: str
    physically_deleted: Literal[False] = False
    created_at: Optional[str] = None


class PortfolioLegacyDeleteResponse(PortfolioReversalResponse):
    deleted: Literal[1] = 1


class PortfolioTradeListItem(BaseModel):
    id: int
    account_id: int
    trade_uid: Optional[str] = None
    symbol: str
    market: str
    currency: str
    trade_date: str
    side: str
    quantity: float
    price: float
    fee: float
    tax: float
    note: Optional[str] = None
    created_at: Optional[str] = None


class PortfolioTradeListResponse(BaseModel):
    items: List[PortfolioTradeListItem] = Field(default_factory=list)
    total: int
    page: int
    page_size: int


class PortfolioCashLedgerListItem(BaseModel):
    id: int
    account_id: int
    event_date: str
    direction: str
    amount: float
    currency: str
    note: Optional[str] = None
    created_at: Optional[str] = None


class PortfolioCashLedgerListResponse(BaseModel):
    items: List[PortfolioCashLedgerListItem] = Field(default_factory=list)
    total: int
    page: int
    page_size: int


class PortfolioCorporateActionListItem(BaseModel):
    id: int
    account_id: int
    symbol: str
    market: str
    currency: str
    effective_date: str
    action_type: str
    cash_dividend_per_share: Optional[float] = None
    split_ratio: Optional[float] = None
    note: Optional[str] = None
    created_at: Optional[str] = None


class PortfolioCorporateActionListResponse(BaseModel):
    items: List[PortfolioCorporateActionListItem] = Field(default_factory=list)
    total: int
    page: int
    page_size: int


class PortfolioPositionItem(BaseModel):
    symbol: str
    market: str
    currency: str
    quantity: float
    avg_cost: float
    total_cost: float
    last_price: float
    market_value_base: float
    unrealized_pnl_base: float
    unrealized_pnl_pct: Optional[float] = None
    valuation_currency: str
    price_source: str = "unknown"
    price_provider: Optional[str] = None
    price_date: Optional[str] = None
    price_stale: bool = False
    price_available: bool = True
    data_quality: str = "ok"
    limitations: List[str] = Field(default_factory=list)


class PortfolioPositionAnalysisRequest(BaseModel):
    account_id: Optional[int] = Field(None, description="Optional account id; required when a symbol is held in multiple accounts")
    analysis_phase: Literal["auto", "premarket", "intraday", "postmarket"] = "auto"
    force: bool = Field(False, description="Force refresh analysis inputs without bypassing duplicate in-flight tasks")


class PortfolioAccountSnapshot(BaseModel):
    account_id: int
    account_name: str
    owner_id: Optional[str] = None
    broker: Optional[str] = None
    market: str
    base_currency: str
    as_of: str
    cost_method: str
    total_cash: float
    total_market_value: float
    total_equity: float
    realized_pnl: float
    unrealized_pnl: float
    fee_total: float
    tax_total: float
    fx_stale: bool
    data_quality: str = "ok"
    limitations: List[str] = Field(default_factory=list)
    positions: List[PortfolioPositionItem] = Field(default_factory=list)


class PortfolioSnapshotResponse(BaseModel):
    as_of: str
    cost_method: str
    currency: str
    account_count: int
    total_cash: float
    total_market_value: float
    total_equity: float
    realized_pnl: float
    unrealized_pnl: float
    fee_total: float
    tax_total: float
    fx_stale: bool
    data_quality: str = "ok"
    limitations: List[str] = Field(default_factory=list)
    accounts: List[PortfolioAccountSnapshot] = Field(default_factory=list)


class PortfolioImportTradeItem(BaseModel):
    trade_date: str
    symbol: str
    side: Literal["buy", "sell"]
    quantity: float
    price: float
    fee: float
    tax: float
    trade_uid: Optional[str] = None
    dedup_hash: str
    currency: Optional[str] = None


class PortfolioImportParseResponse(BaseModel):
    batch_id: Optional[int] = None
    status: Optional[Literal["staged", "needs_review", "needs_adapter", "committed", "failed"]] = None
    broker: str
    record_count: int
    skipped_count: int
    error_count: int
    records: List[PortfolioImportTradeItem] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)


class PortfolioImportCommitResponse(BaseModel):
    batch_id: Optional[int] = None
    status: Optional[Literal["staged", "needs_review", "needs_adapter", "committed", "failed"]] = None
    account_id: int
    record_count: int
    inserted_count: int
    duplicate_count: int
    failed_count: int
    dry_run: bool
    errors: List[str] = Field(default_factory=list)


class PortfolioImportStagingRowItem(BaseModel):
    id: int
    source_line_number: int
    event_type: Optional[Literal["trade", "cash", "corporate_action"]] = None
    normalized: Dict[str, Any] = Field(default_factory=dict)
    dedup_key: Optional[str] = None
    validation_status: Literal["accepted", "needs_review", "duplicate", "committed", "failed"]
    validation_error: Optional[str] = None


class PortfolioImportBatchItem(BaseModel):
    id: int
    account_id: int
    broker: str
    original_filename: str
    file_sha256: str
    status: Literal["staged", "needs_review", "needs_adapter", "committed", "failed"]
    record_count: int
    accepted_count: int
    duplicate_count: int
    failed_count: int
    needs_review_count: int
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    committed_at: Optional[str] = None


class PortfolioImportBatchDetail(PortfolioImportBatchItem):
    rows: List[PortfolioImportStagingRowItem] = Field(default_factory=list)


class PortfolioImportBatchListResponse(BaseModel):
    items: List[PortfolioImportBatchItem] = Field(default_factory=list)
    total: int
    page: int
    page_size: int


class PortfolioImportBatchCommitResponse(PortfolioImportBatchDetail):
    inserted_count: int


class PortfolioImportBrokerItem(BaseModel):
    broker: str
    aliases: List[str] = Field(default_factory=list)
    display_name: Optional[str] = None


class PortfolioImportBrokerListResponse(BaseModel):
    brokers: List[PortfolioImportBrokerItem] = Field(default_factory=list)


class PortfolioReconciliationPositionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    market: Literal["cn", "hk"]
    symbol: str = Field(..., min_length=1, max_length=16)
    quantity: float = Field(..., ge=0)
    unit_cost: float = Field(..., ge=0)
    market_value: float = Field(..., ge=0)
    currency: str = Field(..., min_length=3, max_length=8)


class PortfolioReconciliationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_of: datetime
    batch_id: Optional[int] = Field(None, gt=0)
    cash_by_currency: Dict[str, float] = Field(default_factory=dict)
    positions: List[PortfolioReconciliationPositionInput] = Field(default_factory=list)

    @model_validator(mode="after")
    def _positions_must_be_unique(self) -> "PortfolioReconciliationCreateRequest":
        identities = [(item.market, item.symbol.strip().upper()) for item in self.positions]
        if len(identities) != len(set(identities)):
            raise ValueError("positions must be unique by market and symbol")
        return self


class PortfolioReconciliationItem(BaseModel):
    id: int
    account_id: int
    batch_id: Optional[int] = None
    as_of: str
    status: Literal["matched", "warning", "blocking"]
    base_currency: str
    fx_stale: bool
    unavailable_reasons: List[str] = Field(default_factory=list)
    tolerances: Dict[str, float] = Field(default_factory=dict)
    broker_snapshot: Dict[str, Any] = Field(default_factory=dict)
    calculated_snapshot: Dict[str, Any] = Field(default_factory=dict)
    differences: List[Dict[str, Any]] = Field(default_factory=list)
    created_at: Optional[str] = None


class PortfolioReconciliationListResponse(BaseModel):
    items: List[PortfolioReconciliationItem] = Field(default_factory=list)
    total: int
    page: int
    page_size: int


class PortfolioTwrPeriodItem(BaseModel):
    from_date: str
    to_date: str
    beginning_equity: float
    ending_equity: float
    external_flow: float
    return_rate: float


class PortfolioTwrResult(BaseModel):
    method: Literal["time_weighted_return"]
    return_rate: Optional[float] = None
    unavailable_reason: Optional[str] = None
    period_returns: List[PortfolioTwrPeriodItem] = Field(default_factory=list)


class PortfolioXirrResult(BaseModel):
    method: Literal["xirr_bisection"]
    annual_rate: Optional[float] = None
    unavailable_reason: Optional[str] = None
    iterations: int = Field(ge=0)


class PortfolioPerformanceValuationItem(BaseModel):
    date: str
    total_equity: float
    total_cash: float
    total_market_value: float
    external_flow: float
    valuation_available: bool
    fx_stale: bool


class PortfolioPerformanceExternalFlowItem(BaseModel):
    date: str
    source: Literal["opening_cash", "cash_ledger"]
    event_id: int
    direction: Literal["deposit", "withdrawal"]
    currency: str
    local_amount: float
    portfolio_amount: float
    base_currency: str
    fx_source: str
    fx_stale: bool


class PortfolioPerformanceCashFlowItem(BaseModel):
    date: str
    amount: float
    source: str


class PortfolioPerformanceInputs(BaseModel):
    valuations: List[PortfolioPerformanceValuationItem] = Field(default_factory=list)
    external_flows: List[PortfolioPerformanceExternalFlowItem] = Field(default_factory=list)
    xirr_cash_flows: List[PortfolioPerformanceCashFlowItem] = Field(default_factory=list)


class PortfolioPerformanceResponse(BaseModel):
    account_id: int
    from_date: str
    to_date: str
    effective_from_date: Optional[str] = None
    base_currency: str
    cost_method: Literal["avg", "fifo"]
    fx_stale: bool
    data_available: bool
    twr: PortfolioTwrResult
    xirr: PortfolioXirrResult
    inputs: PortfolioPerformanceInputs


class PortfolioFxRefreshResponse(BaseModel):
    as_of: str
    account_count: int
    refresh_enabled: bool
    disabled_reason: Optional[str] = None
    pair_count: int
    updated_count: int
    stale_count: int
    error_count: int


class PortfolioDecisionSignalRiskItem(BaseModel):
    account_id: Optional[int] = None
    symbol: str
    market: str
    signal: Dict[str, Any] = Field(default_factory=dict)


class PortfolioDecisionSignalRiskBlock(BaseModel):
    available: bool = True
    total: int = 0
    actions: Dict[str, int] = Field(default_factory=dict)
    items: List[PortfolioDecisionSignalRiskItem] = Field(default_factory=list)


class PortfolioRiskResponse(BaseModel):
    as_of: str
    account_id: Optional[int] = None
    cost_method: str
    currency: str
    thresholds: Dict[str, Any] = Field(default_factory=dict)
    concentration: Dict[str, Any] = Field(default_factory=dict)
    sector_concentration: Dict[str, Any] = Field(default_factory=dict)
    drawdown: Dict[str, Any] = Field(default_factory=dict)
    stop_loss: Dict[str, Any] = Field(default_factory=dict)
    decision_signal_risk: PortfolioDecisionSignalRiskBlock = Field(default_factory=PortfolioDecisionSignalRiskBlock)
