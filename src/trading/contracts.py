"""Immutable trading data contracts, independent of storage and execution."""
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum, unique
from math import isfinite
from numbers import Real
import re
from typing import Literal


PAPER_QUOTE_MAX_AGE_SECONDS = 120.0


@unique
class TradingSafetyState(str, Enum):
    LIVE_DISABLED = "LIVE_DISABLED"
    PAPER_VALIDATION = "PAPER_VALIDATION"
    PAPER_ELIGIBLE = "PAPER_ELIGIBLE"
    LIVE_CONFIRM_ONLY = "LIVE_CONFIRM_ONLY"
    LIVE_LIMITED_AUTO = "LIVE_LIMITED_AUTO"
    HALTED = "HALTED"


def _id(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonempty string")


def _positive_int(value: int, field: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field} must be a positive integer")


def _positive(value: float, field: str) -> None:
    if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(value) or value <= 0:
        raise ValueError(f"{field} must be finite and positive")


def _trade(account_id: int, symbol: str, market: str, side: str, quantity: float, limit_price: float) -> None:
    _positive_int(account_id, "account_id")
    _id(symbol, "symbol")
    if market not in ("cn", "hk"):
        raise ValueError("unsupported market")
    if side not in ("buy", "sell"):
        raise ValueError("unsupported side")
    _positive(quantity, "quantity")
    _positive(limit_price, "limit_price")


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

    def __post_init__(self) -> None:
        _id(self.proposal_id, "proposal_id")
        _trade(self.account_id, self.symbol, self.market, self.side, self.quantity, self.limit_price)
        _positive_int(self.consensus_run_id, "consensus_run_id")
        if not isinstance(self.evidence_pack_hash, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", self.evidence_pack_hash):
            raise ValueError("evidence_pack_hash must be a SHA-256 hex digest")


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

    def __post_init__(self) -> None:
        for field in ("intent_id", "proposal_id", "client_order_id"):
            _id(getattr(self, field), field)
        _trade(self.account_id, self.symbol, self.market, self.side, self.quantity, self.limit_price)


@dataclass(frozen=True)
class AccountRiskSnapshot:
    account_id: int
    broker: str
    is_active: bool
    cash_by_currency: tuple[tuple[str, float], ...] = ()
    reconciliation_status: str = "matched"


@dataclass(frozen=True)
class InstrumentRiskSnapshot:
    market: str
    symbol: str
    asset_type: str | None = None
    currency: str | None = None
    whitelisted: bool | None = None
    lot_size: float | None = None
    settlement_policy: str | None = None
    odd_lot_sell_policy: str | None = None


@dataclass(frozen=True)
class MarketSessionSnapshot:
    market: str
    session_date: date
    is_trading_day: bool | None = None
    is_open: bool | None = None
    phase: str | None = None
    price_limit_enabled: bool | None = None
    limit_up_price: float | None = None
    limit_down_price: float | None = None


@dataclass(frozen=True)
class MarketQuoteSnapshot:
    market: str
    symbol: str
    timestamp: datetime
    bid: float | None = None
    ask: float | None = None
    quality_status: str = "good"
    is_stale: bool = False
    is_fallback: bool = False
    has_conflict: bool = False
    is_limit_locked: bool = False
    max_age_seconds: float | None = PAPER_QUOTE_MAX_AGE_SECONDS


@dataclass(frozen=True)
class FxRateSnapshot:
    from_currency: str
    to_currency: str
    rate: float | None
    rate_date: date
    is_stale: bool = False
    max_age_days: int | None = 3


@dataclass(frozen=True)
class FeeProfileSnapshot:
    version_hash: str
    account_id: int
    currency: str
    effective_date: date
    active: bool = True
    commission_rate: float = 0.0
    min_commission: float = 0.0
    transfer_fee_rate: float = 0.0
    levy_rate: float = 0.0
    stamp_duty_buy_rate: float = 0.0
    stamp_duty_sell_rate: float = 0.0
    fixed_fee: float = 0.0


@dataclass(frozen=True)
class ConsensusEvidenceSnapshot:
    source: str
    consensus_run_id: int | None
    subject_market: str
    subject_symbol: str
    evidence_pack_hash: str
    evidence_as_of: datetime
    evidence_quality_status: str | None = None
    consensus_status: str | None = None
    guardrail_state: str | None = None
    opinion_count: int = 0
    proposal_expires_at: datetime | None = None
    max_evidence_age_seconds: float | None = None


@dataclass(frozen=True)
class PositionLotSnapshot:
    quantity: float
    open_date: date
    eligible_sell_date: date | None = None


@dataclass(frozen=True)
class PositionRiskSnapshot:
    market: str
    symbol: str
    lots: tuple[PositionLotSnapshot, ...] = ()
    pending_sell_quantity: float = 0.0


@dataclass(frozen=True)
class RecentOrderSnapshot:
    market: str
    symbol: str
    side: str
    submitted_at: datetime


@dataclass(frozen=True)
class DailyLimitUsageSnapshot:
    session_date: date
    order_count: int = 0
    cny_notional_used: float = 0.0


@dataclass(frozen=True)
class RiskContext:
    """Immutable point-in-time risk context; missing inputs fail closed in RiskGate."""
    as_of: datetime
    global_safety_state: TradingSafetyState | str | None = None
    global_kill_switch: bool | None = None
    account_safety_state: TradingSafetyState | str | None = None
    account_kill_switch: bool | None = None
    account: AccountRiskSnapshot | None = None
    instrument: InstrumentRiskSnapshot | None = None
    session: MarketSessionSnapshot | None = None
    quote: MarketQuoteSnapshot | None = None
    fx_rate_to_cny: FxRateSnapshot | None = None
    fee_profile: FeeProfileSnapshot | None = None
    consensus_evidence: ConsensusEvidenceSnapshot | None = None
    position: PositionRiskSnapshot | None = None
    daily_usage: DailyLimitUsageSnapshot | None = None
    recent_orders: tuple[RecentOrderSnapshot, ...] | None = None
    existing_proposal_ids: tuple[str, ...] | None = None
    existing_client_order_ids: tuple[str, ...] | None = None
    client_order_id: str | None = None
    proposal_status: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.as_of, datetime):
            raise TypeError("as_of must be a datetime")


@dataclass(frozen=True)
class RiskReason:
    code: str
    message: str

    def __post_init__(self) -> None:
        _id(self.code, "code")
        _id(self.message, "message")


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    reasons: tuple[RiskReason, ...]
    worst_case_cny: Decimal | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.reasons, tuple) or not all(isinstance(r, RiskReason) for r in self.reasons):
            raise TypeError("reasons must be a tuple of RiskReason")
        if not isinstance(self.allowed, bool) or self.allowed != (not self.reasons):
            raise ValueError("allowed requires no blocking reasons")


@dataclass(frozen=True)
class PaperMarketEvent:
    event_id: str
    market: str
    symbol: str
    timestamp: datetime
    bid: float | None
    ask: float | None

    def __post_init__(self) -> None:
        _id(self.event_id, "event_id")
        _id(self.symbol, "symbol")
        if self.market not in ("cn", "hk"):
            raise ValueError("unsupported market")
        if not isinstance(self.timestamp, datetime):
            raise TypeError("timestamp must be a datetime")
        for field in ("bid", "ask"):
            value = getattr(self, field)
            if value is not None:
                _positive(value, field)


@dataclass(frozen=True)
class PaperOrder:
    order_id: str
    intent: OrderIntent
    submitted_at: datetime

    def __post_init__(self) -> None:
        _id(self.order_id, "order_id")
        if not isinstance(self.intent, OrderIntent) or not isinstance(self.submitted_at, datetime):
            raise TypeError("invalid order intent or timestamp")


@dataclass(frozen=True)
class PaperFill:
    fill_id: str
    order_id: str
    event_id: str
    quantity: float
    price: float
    fees: float

    def __post_init__(self) -> None:
        for field in ("fill_id", "order_id", "event_id"):
            _id(getattr(self, field), field)
        _positive(self.quantity, "quantity")
        _positive(self.price, "price")
        if isinstance(self.fees, bool) or not isinstance(self.fees, Real) or not isfinite(self.fees) or self.fees < 0:
            raise ValueError("fees must be finite and nonnegative")


@dataclass(frozen=True)
class BrokerOrderReceipt:
    broker_order_id: str
    client_order_id: str
    status: str

    def __post_init__(self) -> None:
        for field in ("broker_order_id", "client_order_id", "status"):
            _id(getattr(self, field), field)
