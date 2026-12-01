"""Pure deterministic pre-trade risk gate for paper trading."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum, unique
from math import isfinite
from numbers import Real

from src.trading.contracts import (
    AccountRiskSnapshot,
    ConsensusEvidenceSnapshot,
    DailyLimitUsageSnapshot,
    FeeProfileSnapshot,
    FxRateSnapshot,
    InstrumentRiskSnapshot,
    MarketQuoteSnapshot,
    MarketSessionSnapshot,
    PositionLotSnapshot,
    PositionRiskSnapshot,
    RecentOrderSnapshot,
    RiskContext,
    RiskDecision,
    RiskReason,
    TradeProposal,
    TradingSafetyState,
)


_TZ_ASIA_UTC8 = timezone(timedelta(hours=8))
_ZERO = Decimal("0")
_ONE = Decimal("1")
_TWO = Decimal("2")
_MARKET_CURRENCY = {"cn": "CNY", "hk": "HKD"}
_VALID_RECON_STATUSES = frozenset({"matched", "ok", "clear", "clean"})
_OPEN_SESSION_PHASES = frozenset({"intraday", "continuous", "open", "morning", "afternoon"})
_CLOSED_SESSION_PHASES = frozenset(
    {"lunch_break", "premarket", "postmarket", "non_trading", "closed", "halted", "suspended", "unknown"}
)
_GOOD_QUALITY_STATUSES = frozenset({"good", "usable"})


@unique
class RiskReasonCode(str, Enum):
    INVALID_TIMESTAMP = "INVALID_TIMESTAMP"
    GLOBAL_KILL_SWITCH_ACTIVE = "GLOBAL_KILL_SWITCH_ACTIVE"
    ACCOUNT_KILL_SWITCH_ACTIVE = "ACCOUNT_KILL_SWITCH_ACTIVE"
    MISSING_GLOBAL_SAFETY_STATE = "MISSING_GLOBAL_SAFETY_STATE"
    GLOBAL_SAFETY_HALTED = "GLOBAL_SAFETY_HALTED"
    GLOBAL_SAFETY_NOT_PAPER_ENABLED = "GLOBAL_SAFETY_NOT_PAPER_ENABLED"
    MISSING_ACCOUNT_SAFETY_STATE = "MISSING_ACCOUNT_SAFETY_STATE"
    ACCOUNT_SAFETY_HALTED = "ACCOUNT_SAFETY_HALTED"
    ACCOUNT_SAFETY_NOT_PAPER_ENABLED = "ACCOUNT_SAFETY_NOT_PAPER_ENABLED"
    LIVE_EXECUTION_NOT_AVAILABLE = "LIVE_EXECUTION_NOT_AVAILABLE"
    MISSING_ACCOUNT_SNAPSHOT = "MISSING_ACCOUNT_SNAPSHOT"
    ACCOUNT_MISMATCH = "ACCOUNT_MISMATCH"
    NON_PAPER_ACCOUNT = "NON_PAPER_ACCOUNT"
    INACTIVE_ACCOUNT = "INACTIVE_ACCOUNT"
    ACCOUNT_RECONCILIATION_BLOCKING = "ACCOUNT_RECONCILIATION_BLOCKING"
    MISSING_OR_INVALID_ACCOUNT_CASH = "MISSING_OR_INVALID_ACCOUNT_CASH"
    MISSING_DUPLICATE_GUARD_STATE = "MISSING_DUPLICATE_GUARD_STATE"
    DUPLICATE_PROPOSAL_ID = "DUPLICATE_PROPOSAL_ID"
    DUPLICATE_CLIENT_ORDER_ID = "DUPLICATE_CLIENT_ORDER_ID"
    PROPOSAL_NOT_SUBMITTABLE = "PROPOSAL_NOT_SUBMITTABLE"
    MISSING_CONSENSUS_EVIDENCE = "MISSING_CONSENSUS_EVIDENCE"
    FUTURE_EVIDENCE_TIMESTAMP = "FUTURE_EVIDENCE_TIMESTAMP"
    EVIDENCE_HASH_MISMATCH = "EVIDENCE_HASH_MISMATCH"
    EVIDENCE_QUALITY_INSUFFICIENT = "EVIDENCE_QUALITY_INSUFFICIENT"
    CONSENSUS_INCOMPLETE = "CONSENSUS_INCOMPLETE"
    CONSENSUS_BLOCKED = "CONSENSUS_BLOCKED"
    PROPOSAL_EXPIRED = "PROPOSAL_EXPIRED"
    MISSING_INSTRUMENT_METADATA = "MISSING_INSTRUMENT_METADATA"
    INSTRUMENT_MISMATCH = "INSTRUMENT_MISMATCH"
    UNSUPPORTED_ASSET_TYPE = "UNSUPPORTED_ASSET_TYPE"
    INSTRUMENT_NOT_WHITELISTED = "INSTRUMENT_NOT_WHITELISTED"
    INSTRUMENT_CURRENCY_MISMATCH = "INSTRUMENT_CURRENCY_MISMATCH"
    MISSING_OR_INVALID_LOT_POLICY = "MISSING_OR_INVALID_LOT_POLICY"
    MISSING_OR_INVALID_SETTLEMENT_POLICY = "MISSING_OR_INVALID_SETTLEMENT_POLICY"
    MISSING_OR_INVALID_SESSION_METADATA = "MISSING_OR_INVALID_SESSION_METADATA"
    SESSION_DATE_MISMATCH = "SESSION_DATE_MISMATCH"
    MARKET_CLOSED = "MARKET_CLOSED"
    MISSING_QUOTE = "MISSING_QUOTE"
    FUTURE_QUOTE_TIMESTAMP = "FUTURE_QUOTE_TIMESTAMP"
    INVALID_QUOTE_PRICES = "INVALID_QUOTE_PRICES"
    STALE_QUOTE = "STALE_QUOTE"
    QUOTE_FALLBACK_OR_CONFLICT = "QUOTE_FALLBACK_OR_CONFLICT"
    QUOTE_SPREAD_EXCEEDED = "QUOTE_SPREAD_EXCEEDED"
    PRICE_DEVIATION_EXCEEDED = "PRICE_DEVIATION_EXCEEDED"
    PRICE_OUTSIDE_SESSION_LIMIT = "PRICE_OUTSIDE_SESSION_LIMIT"
    SESSION_LIMIT_LOCKED = "SESSION_LIMIT_LOCKED"
    MISSING_OR_INVALID_FEE_PROFILE = "MISSING_OR_INVALID_FEE_PROFILE"
    INACTIVE_FEE_PROFILE = "INACTIVE_FEE_PROFILE"
    FUTURE_FEE_PROFILE = "FUTURE_FEE_PROFILE"
    MISSING_OR_INVALID_FX_RATE = "MISSING_OR_INVALID_FX_RATE"
    FUTURE_FX_RATE = "FUTURE_FX_RATE"
    STALE_FX_RATE = "STALE_FX_RATE"
    MISSING_OR_INVALID_DAILY_LIMIT_USAGE = "MISSING_OR_INVALID_DAILY_LIMIT_USAGE"
    SINGLE_ORDER_NOTIONAL_EXCEEDED = "SINGLE_ORDER_NOTIONAL_EXCEEDED"
    DAILY_NOTIONAL_LIMIT_EXCEEDED = "DAILY_NOTIONAL_LIMIT_EXCEEDED"
    DAILY_ORDER_COUNT_EXCEEDED = "DAILY_ORDER_COUNT_EXCEEDED"
    MISSING_RECENT_ORDERS_STATE = "MISSING_RECENT_ORDERS_STATE"
    FUTURE_ORDER_TIMESTAMP = "FUTURE_ORDER_TIMESTAMP"
    ORDER_COOLDOWN_ACTIVE = "ORDER_COOLDOWN_ACTIVE"
    INSUFFICIENT_CASH = "INSUFFICIENT_CASH"
    MISSING_OR_INVALID_POSITION_SNAPSHOT = "MISSING_OR_INVALID_POSITION_SNAPSHOT"
    FUTURE_POSITION_LOT = "FUTURE_POSITION_LOT"
    INSUFFICIENT_HOLDINGS = "INSUFFICIENT_HOLDINGS"
    T_PLUS_1_HOLDING_UNAVAILABLE = "T_PLUS_1_HOLDING_UNAVAILABLE"
    INVALID_BUY_LOT = "INVALID_BUY_LOT"
    INVALID_ODD_LOT_SELL = "INVALID_ODD_LOT_SELL"


def _to_finite_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value)) if isfinite(value) else None
    if isinstance(value, Real):
        as_float = float(value)
        return Decimal(str(as_float)) if isfinite(as_float) else None
    return None


def _to_nonbool_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _is_strict_date(value: object) -> bool:
    return isinstance(value, date) and not isinstance(value, datetime)


def _is_aware_datetime(value: object) -> bool:
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None


def _market_local_date(ts: datetime) -> date:
    if _is_aware_datetime(ts):
        return ts.astimezone(_TZ_ASIA_UTC8).date()
    return ts.date()


def _parse_safety_state(value: object) -> TradingSafetyState | None:
    if isinstance(value, TradingSafetyState):
        return value
    if isinstance(value, str):
        try:
            return TradingSafetyState(value.strip())
        except ValueError:
            return None
    return None


def _normalize_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip().lower()
    return stripped or None


@dataclass(frozen=True)
class RiskGate:
    """Stateless, offline, fail-closed pre-trade risk validator."""

    single_order_max_cny: Decimal = Decimal("1000")
    daily_max_cny: Decimal = Decimal("3000")
    daily_max_orders: int = 3
    cooldown_window: timedelta = timedelta(minutes=30)
    max_price_deviation_ratio: Decimal = Decimal("0.02")
    max_quote_spread_ratio: Decimal = Decimal("0.03")

    def evaluate(self, proposal: TradeProposal, context: RiskContext) -> RiskDecision:
        if not isinstance(proposal, TradeProposal):
            raise TypeError("proposal must be a TradeProposal")
        if not isinstance(context, RiskContext):
            raise TypeError("context must be a RiskContext")

        reasons: list[RiskReason] = []
        seen_codes: set[str] = set()

        def add_reason(code: RiskReasonCode, message: str) -> None:
            if code.value not in seen_codes:
                seen_codes.add(code.value)
                reasons.append(RiskReason(code=code.value, message=message))

        as_of_valid = _is_aware_datetime(context.as_of)
        if not as_of_valid:
            add_reason(RiskReasonCode.INVALID_TIMESTAMP, "context.as_of must be timezone-aware")
        as_of_local_date = _market_local_date(context.as_of)

        self._check_safety(context, add_reason)
        cash_balances = self._check_account(proposal, context, add_reason)
        self._check_duplicates_and_status(proposal, context, add_reason)
        self._check_consensus_evidence(proposal, context, as_of_valid, add_reason)

        expected_currency = _MARKET_CURRENCY[proposal.market]
        lot_size, settlement_policy, odd_lot_policy = self._check_instrument(
            proposal, context, expected_currency, add_reason
        )
        price_limit_enabled, limit_up, limit_down = self._check_session(
            proposal, context, as_of_local_date, add_reason
        )
        limit_price = _to_finite_decimal(proposal.limit_price)
        quantity = _to_finite_decimal(proposal.quantity)
        self._check_quote_and_price(
            proposal,
            context,
            as_of_valid,
            limit_price,
            price_limit_enabled,
            limit_up,
            limit_down,
            add_reason,
        )

        estimated_fee = self._check_fee_profile(
            proposal, context, expected_currency, as_of_local_date, quantity, limit_price, add_reason
        )
        fx_rate = self._check_fx_rate(context, expected_currency, as_of_local_date, add_reason)
        self._check_limits(
            context,
            as_of_local_date,
            quantity,
            limit_price,
            estimated_fee,
            fx_rate,
            add_reason,
        )
        self._check_recent_orders(proposal, context, as_of_valid, add_reason)
        effective_sellable = self._check_position(
            proposal, context, as_of_local_date, settlement_policy, quantity, add_reason
        )
        self._check_cash_and_lot_policies(
            proposal,
            expected_currency,
            cash_balances,
            quantity,
            limit_price,
            estimated_fee,
            lot_size,
            odd_lot_policy,
            effective_sellable,
            add_reason,
        )

        worst_case = None
        if not reasons and all(value is not None for value in (quantity, limit_price, estimated_fee, fx_rate)):
            worst_case = (quantity * limit_price + estimated_fee) * fx_rate
        return RiskDecision(allowed=not reasons, reasons=tuple(reasons), worst_case_cny=worst_case)

    def _check_safety(self, context: RiskContext, add_reason) -> None:
        if context.global_kill_switch is True:
            add_reason(RiskReasonCode.GLOBAL_KILL_SWITCH_ACTIVE, "global kill switch is active")
        elif context.global_kill_switch is not False:
            add_reason(RiskReasonCode.MISSING_GLOBAL_SAFETY_STATE, "global kill switch state is missing")

        if context.account_kill_switch is True:
            add_reason(RiskReasonCode.ACCOUNT_KILL_SWITCH_ACTIVE, "account kill switch is active")
        elif context.account_kill_switch is not False:
            add_reason(RiskReasonCode.MISSING_ACCOUNT_SAFETY_STATE, "account kill switch state is missing")

        if context.global_safety_state is None:
            add_reason(RiskReasonCode.MISSING_GLOBAL_SAFETY_STATE, "global safety state is missing")
        else:
            g_state = _parse_safety_state(context.global_safety_state)
            if g_state == TradingSafetyState.HALTED:
                add_reason(RiskReasonCode.GLOBAL_SAFETY_HALTED, "global safety state is HALTED")
            elif g_state in (TradingSafetyState.LIVE_CONFIRM_ONLY, TradingSafetyState.LIVE_LIMITED_AUTO):
                add_reason(
                    RiskReasonCode.LIVE_EXECUTION_NOT_AVAILABLE,
                    "live execution safety states cannot be executed by paper risk gate",
                )
            elif g_state not in (TradingSafetyState.PAPER_VALIDATION, TradingSafetyState.PAPER_ELIGIBLE):
                add_reason(
                    RiskReasonCode.GLOBAL_SAFETY_NOT_PAPER_ENABLED,
                    "global safety state does not permit paper trading",
                )

        if context.account_safety_state is None:
            add_reason(RiskReasonCode.MISSING_ACCOUNT_SAFETY_STATE, "account safety state is missing")
        else:
            a_state = _parse_safety_state(context.account_safety_state)
            if a_state == TradingSafetyState.HALTED:
                add_reason(RiskReasonCode.ACCOUNT_SAFETY_HALTED, "account safety state is HALTED")
            elif a_state in (TradingSafetyState.LIVE_CONFIRM_ONLY, TradingSafetyState.LIVE_LIMITED_AUTO):
                add_reason(
                    RiskReasonCode.LIVE_EXECUTION_NOT_AVAILABLE,
                    "live execution safety states cannot be executed by paper risk gate",
                )
            elif a_state not in (TradingSafetyState.PAPER_VALIDATION, TradingSafetyState.PAPER_ELIGIBLE):
                add_reason(
                    RiskReasonCode.ACCOUNT_SAFETY_NOT_PAPER_ENABLED,
                    "account safety state does not permit paper trading",
                )

    def _check_account(
        self, proposal: TradeProposal, context: RiskContext, add_reason
    ) -> dict[str, Decimal] | None:
        acc = context.account
        if not isinstance(acc, AccountRiskSnapshot):
            add_reason(RiskReasonCode.MISSING_ACCOUNT_SNAPSHOT, "account snapshot is missing")
            return None

        acc_id = _to_nonbool_int(acc.account_id)
        if acc_id is None or acc_id != proposal.account_id:
            add_reason(RiskReasonCode.ACCOUNT_MISMATCH, "account snapshot does not match proposal.account_id")

        if _normalize_str(acc.broker) != "paper":
            add_reason(RiskReasonCode.NON_PAPER_ACCOUNT, "only broker='paper' accounts are eligible")

        if acc.is_active is not True:
            add_reason(RiskReasonCode.INACTIVE_ACCOUNT, "paper account is inactive")

        recon = _normalize_str(acc.reconciliation_status)
        if recon not in _VALID_RECON_STATUSES:
            add_reason(
                RiskReasonCode.ACCOUNT_RECONCILIATION_BLOCKING,
                "account reconciliation status blocks new orders",
            )

        if not isinstance(acc.cash_by_currency, tuple):
            add_reason(RiskReasonCode.MISSING_OR_INVALID_ACCOUNT_CASH, "cash_by_currency must be a tuple")
            return None

        balances: dict[str, Decimal] = {}
        for item in acc.cash_by_currency:
            if not isinstance(item, tuple) or len(item) != 2:
                add_reason(RiskReasonCode.MISSING_OR_INVALID_ACCOUNT_CASH, "invalid cash balance entry")
                return None
            ccy_raw, amt_raw = item
            if not isinstance(ccy_raw, str) or not ccy_raw.strip():
                add_reason(RiskReasonCode.MISSING_OR_INVALID_ACCOUNT_CASH, "invalid currency code in cash balances")
                return None
            ccy = ccy_raw.strip().upper()
            amt = _to_finite_decimal(amt_raw)
            if amt is None or amt < _ZERO or ccy in balances:
                add_reason(RiskReasonCode.MISSING_OR_INVALID_ACCOUNT_CASH, "cash balance must be finite and nonnegative")
                return None
            balances[ccy] = amt
        return balances

    def _check_duplicates_and_status(self, proposal: TradeProposal, context: RiskContext, add_reason) -> None:
        if not isinstance(context.existing_proposal_ids, tuple) or not isinstance(
            context.existing_client_order_ids, tuple
        ):
            add_reason(
                RiskReasonCode.MISSING_DUPLICATE_GUARD_STATE,
                "existing proposal/client_order_id guard sets are missing",
            )
        else:
            if proposal.proposal_id in context.existing_proposal_ids:
                add_reason(RiskReasonCode.DUPLICATE_PROPOSAL_ID, "proposal_id already submitted")
            if context.client_order_id is not None:
                if not isinstance(context.client_order_id, str) or not context.client_order_id.strip():
                    add_reason(RiskReasonCode.MISSING_DUPLICATE_GUARD_STATE, "client_order_id cannot be blank")
                elif context.client_order_id in context.existing_client_order_ids:
                    add_reason(RiskReasonCode.DUPLICATE_CLIENT_ORDER_ID, "client_order_id already submitted")

        if context.proposal_status is not None:
            status = _normalize_str(context.proposal_status)
            if status != "new":
                add_reason(RiskReasonCode.PROPOSAL_NOT_SUBMITTABLE, "proposal status is not submittable")

    def _check_consensus_evidence(
        self, proposal: TradeProposal, context: RiskContext, as_of_valid: bool, add_reason
    ) -> None:
        ev = context.consensus_evidence
        if not isinstance(ev, ConsensusEvidenceSnapshot):
            add_reason(RiskReasonCode.MISSING_CONSENSUS_EVIDENCE, "consensus and evidence snapshot is missing")
            return

        source = _normalize_str(ev.source)
        if source not in ("consensus", "manual"):
            add_reason(RiskReasonCode.MISSING_CONSENSUS_EVIDENCE, "unsupported proposal evidence source")

        if (
            not isinstance(ev.evidence_pack_hash, str)
            or ev.evidence_pack_hash.strip().lower() != proposal.evidence_pack_hash.lower()
            or ev.subject_market != proposal.market
            or ev.subject_symbol != proposal.symbol
        ):
            add_reason(RiskReasonCode.EVIDENCE_HASH_MISMATCH, "evidence pack hash or subject does not match proposal")

        if _normalize_str(ev.evidence_quality_status) not in _GOOD_QUALITY_STATUSES:
            add_reason(RiskReasonCode.EVIDENCE_QUALITY_INSUFFICIENT, "evidence quality status is insufficient")

        if source == "consensus":
            run_id = _to_nonbool_int(ev.consensus_run_id)
            opinion_count = _to_nonbool_int(ev.opinion_count)
            if (
                run_id is None
                or run_id != proposal.consensus_run_id
                or _normalize_str(ev.consensus_status) != "complete"
                or opinion_count is None
                or opinion_count < 3
            ):
                add_reason(
                    RiskReasonCode.CONSENSUS_INCOMPLETE,
                    "consensus run is incomplete or has fewer than 3 agent opinions",
                )

        if _normalize_str(ev.guardrail_state) not in ("passed", "adjusted"):
            add_reason(RiskReasonCode.CONSENSUS_BLOCKED, "consensus guardrail state blocks execution")

        ev_ts_valid = _is_aware_datetime(ev.evidence_as_of)
        if not ev_ts_valid:
            add_reason(RiskReasonCode.INVALID_TIMESTAMP, "evidence_as_of must be timezone-aware")
        elif as_of_valid:
            if ev.evidence_as_of > context.as_of:
                add_reason(RiskReasonCode.FUTURE_EVIDENCE_TIMESTAMP, "evidence_as_of is in the future")
            elif ev.max_evidence_age_seconds is not None:
                max_age = _to_finite_decimal(ev.max_evidence_age_seconds)
                if max_age is None or max_age <= _ZERO:
                    add_reason(RiskReasonCode.EVIDENCE_QUALITY_INSUFFICIENT, "invalid max_evidence_age_seconds")
                else:
                    age_sec = Decimal(str((context.as_of - ev.evidence_as_of).total_seconds()))
                    if age_sec > max_age:
                        add_reason(RiskReasonCode.PROPOSAL_EXPIRED, "evidence age exceeds maximum allowed age")

        if ev.proposal_expires_at is None:
            add_reason(RiskReasonCode.MISSING_CONSENSUS_EVIDENCE, "proposal_expires_at is missing")
        elif not _is_aware_datetime(ev.proposal_expires_at):
            add_reason(RiskReasonCode.INVALID_TIMESTAMP, "proposal_expires_at must be timezone-aware")
        elif as_of_valid and context.as_of >= ev.proposal_expires_at:
            add_reason(RiskReasonCode.PROPOSAL_EXPIRED, "proposal has expired at context.as_of")

    def _check_instrument(
        self, proposal: TradeProposal, context: RiskContext, expected_currency: str, add_reason
    ) -> tuple[Decimal | None, str | None, str | None]:
        inst = context.instrument
        if not isinstance(inst, InstrumentRiskSnapshot):
            add_reason(RiskReasonCode.MISSING_INSTRUMENT_METADATA, "instrument snapshot is missing")
            return None, None, None

        if inst.market != proposal.market or inst.symbol != proposal.symbol:
            add_reason(RiskReasonCode.INSTRUMENT_MISMATCH, "instrument snapshot does not match proposal")

        asset_type = _normalize_str(inst.asset_type)
        if asset_type not in ("stock", "etf"):
            add_reason(RiskReasonCode.UNSUPPORTED_ASSET_TYPE, "only stock and etf asset types are supported")

        if inst.whitelisted is not True:
            add_reason(RiskReasonCode.INSTRUMENT_NOT_WHITELISTED, "instrument is not on paper trading whitelist")

        ccy = inst.currency.strip().upper() if isinstance(inst.currency, str) and inst.currency.strip() else None
        if ccy != expected_currency:
            add_reason(RiskReasonCode.INSTRUMENT_CURRENCY_MISMATCH, "instrument currency does not match market")

        lot_size = _to_finite_decimal(inst.lot_size)
        odd_lot_policy = _normalize_str(inst.odd_lot_sell_policy)
        if (
            lot_size is None
            or lot_size <= _ZERO
            or lot_size != lot_size.to_integral_value()
            or odd_lot_policy not in ("lot_only", "full_sellable_only", "allow_any")
        ):
            add_reason(RiskReasonCode.MISSING_OR_INVALID_LOT_POLICY, "lot size or odd-lot policy is missing/invalid")
            lot_size = None

        settlement_policy = _normalize_str(inst.settlement_policy)
        if settlement_policy not in ("t_plus_1", "same_day"):
            add_reason(
                RiskReasonCode.MISSING_OR_INVALID_SETTLEMENT_POLICY,
                "settlement policy must be t_plus_1 or same_day",
            )
            settlement_policy = None

        return lot_size, settlement_policy, odd_lot_policy

    def _check_session(
        self, proposal: TradeProposal, context: RiskContext, as_of_local_date: date, add_reason
    ) -> tuple[bool | None, Decimal | None, Decimal | None]:
        sess = context.session
        if not isinstance(sess, MarketSessionSnapshot):
            add_reason(RiskReasonCode.MISSING_OR_INVALID_SESSION_METADATA, "market session snapshot is missing")
            return None, None, None

        if sess.market != proposal.market or not _is_strict_date(sess.session_date):
            add_reason(RiskReasonCode.MISSING_OR_INVALID_SESSION_METADATA, "session market or date is invalid")
        elif sess.session_date != as_of_local_date:
            add_reason(RiskReasonCode.SESSION_DATE_MISMATCH, "session date does not match context.as_of market date")

        if (
            not isinstance(sess.is_trading_day, bool)
            or not isinstance(sess.is_open, bool)
            or not isinstance(sess.price_limit_enabled, bool)
        ):
            add_reason(RiskReasonCode.MISSING_OR_INVALID_SESSION_METADATA, "session boolean flags are missing")
            return None, None, None

        phase = _normalize_str(sess.phase)
        if phase is None or (phase not in _OPEN_SESSION_PHASES and phase not in _CLOSED_SESSION_PHASES):
            add_reason(RiskReasonCode.MISSING_OR_INVALID_SESSION_METADATA, "session phase metadata is invalid")

        if proposal.market == "cn" and not sess.price_limit_enabled:
            add_reason(RiskReasonCode.MISSING_OR_INVALID_SESSION_METADATA, "CN market requires price limits")

        limit_up: Decimal | None = None
        limit_down: Decimal | None = None
        if sess.price_limit_enabled:
            limit_up = _to_finite_decimal(sess.limit_up_price)
            limit_down = _to_finite_decimal(sess.limit_down_price)
            if limit_up is None or limit_down is None or limit_up <= _ZERO or limit_down <= _ZERO or limit_down > limit_up:
                add_reason(
                    RiskReasonCode.MISSING_OR_INVALID_SESSION_METADATA,
                    "session price limits are missing or invalid",
                )
                limit_up = None
                limit_down = None

        if not sess.is_trading_day or not sess.is_open or (phase is not None and phase not in _OPEN_SESSION_PHASES):
            add_reason(RiskReasonCode.MARKET_CLOSED, "market session is closed for trading")

        return sess.price_limit_enabled, limit_up, limit_down

    def _check_quote_and_price(
        self,
        proposal: TradeProposal,
        context: RiskContext,
        as_of_valid: bool,
        limit_price: Decimal | None,
        price_limit_enabled: bool | None,
        limit_up: Decimal | None,
        limit_down: Decimal | None,
        add_reason,
    ) -> None:
        q = context.quote
        if not isinstance(q, MarketQuoteSnapshot):
            add_reason(RiskReasonCode.MISSING_QUOTE, "market quote snapshot is missing")
            return

        if q.market != proposal.market or q.symbol != proposal.symbol:
            add_reason(RiskReasonCode.INSTRUMENT_MISMATCH, "quote instrument does not match proposal")

        q_ts_valid = _is_aware_datetime(q.timestamp)
        if not q_ts_valid:
            add_reason(RiskReasonCode.INVALID_TIMESTAMP, "quote.timestamp must be timezone-aware")
        elif as_of_valid and q.timestamp > context.as_of:
            add_reason(RiskReasonCode.FUTURE_QUOTE_TIMESTAMP, "quote timestamp is in the future")

        bid = _to_finite_decimal(q.bid)
        ask = _to_finite_decimal(q.ask)
        prices_valid = bid is not None and ask is not None and bid > _ZERO and ask > _ZERO and bid <= ask
        if not prices_valid:
            add_reason(RiskReasonCode.INVALID_QUOTE_PRICES, "quote bid/ask must be finite positive and non-crossed")

        max_age = _to_finite_decimal(q.max_age_seconds)
        if q.is_stale is not False or max_age is None or max_age <= _ZERO:
            add_reason(RiskReasonCode.STALE_QUOTE, "quote is marked stale or max_age_seconds is invalid")
        elif as_of_valid and q_ts_valid and q.timestamp <= context.as_of:
            age_sec = Decimal(str((context.as_of - q.timestamp).total_seconds()))
            if age_sec > max_age:
                add_reason(RiskReasonCode.STALE_QUOTE, "quote age exceeds max_age_seconds")

        q_status = _normalize_str(q.quality_status)
        if q.is_fallback is not False or q.has_conflict is not False or q_status not in _GOOD_QUALITY_STATUSES:
            add_reason(
                RiskReasonCode.QUOTE_FALLBACK_OR_CONFLICT,
                "fallback, conflicted, or degraded quotes cannot be used",
            )

        if prices_valid and bid is not None and ask is not None:
            mid = (bid + ask) / _TWO
            spread = ask - bid
            if spread > mid * self.max_quote_spread_ratio:
                add_reason(RiskReasonCode.QUOTE_SPREAD_EXCEEDED, "quote bid-ask spread exceeds 3% of mid")
            if limit_price is not None and abs(limit_price - mid) > mid * self.max_price_deviation_ratio:
                add_reason(RiskReasonCode.PRICE_DEVIATION_EXCEEDED, "limit_price deviates more than 2% from mid")

        if price_limit_enabled is True and limit_up is not None and limit_down is not None:
            if limit_price is not None and (limit_price < limit_down or limit_price > limit_up):
                add_reason(RiskReasonCode.PRICE_OUTSIDE_SESSION_LIMIT, "limit_price is outside session price limits")

        locked_by_quote = (
            price_limit_enabled is True
            and limit_up is not None
            and limit_down is not None
            and prices_valid
            and bid is not None
            and ask is not None
            and ((proposal.side == "buy" and bid >= limit_up) or (proposal.side == "sell" and ask <= limit_down))
        )
        if q.is_limit_locked is True or locked_by_quote:
            add_reason(RiskReasonCode.SESSION_LIMIT_LOCKED, "order blocked by session limit-up/limit-down lock")

    def _check_fee_profile(
        self,
        proposal: TradeProposal,
        context: RiskContext,
        expected_currency: str,
        as_of_local_date: date,
        quantity: Decimal | None,
        limit_price: Decimal | None,
        add_reason,
    ) -> Decimal | None:
        fp = context.fee_profile
        if not isinstance(fp, FeeProfileSnapshot):
            add_reason(RiskReasonCode.MISSING_OR_INVALID_FEE_PROFILE, "fee profile snapshot is missing")
            return None

        invalid_profile = False
        if not isinstance(fp.active, bool):
            invalid_profile = True
        elif not fp.active:
            add_reason(RiskReasonCode.INACTIVE_FEE_PROFILE, "fee profile is inactive")

        fp_acc = _to_nonbool_int(fp.account_id)
        fp_ccy = fp.currency.strip().upper() if isinstance(fp.currency, str) and fp.currency.strip() else None
        if (
            fp_acc != proposal.account_id
            or fp_ccy != expected_currency
            or not isinstance(fp.version_hash, str)
            or not fp.version_hash.strip()
            or not _is_strict_date(fp.effective_date)
        ):
            invalid_profile = True
        elif fp.effective_date > as_of_local_date:
            add_reason(RiskReasonCode.FUTURE_FEE_PROFILE, "fee profile effective_date is in the future")

        rates: dict[str, Decimal] = {}
        for field_name in (
            "commission_rate",
            "min_commission",
            "transfer_fee_rate",
            "levy_rate",
            "stamp_duty_buy_rate",
            "stamp_duty_sell_rate",
            "fixed_fee",
        ):
            val = _to_finite_decimal(getattr(fp, field_name))
            if val is None or val < _ZERO:
                invalid_profile = True
            else:
                rates[field_name] = val

        if invalid_profile:
            add_reason(RiskReasonCode.MISSING_OR_INVALID_FEE_PROFILE, "fee profile metadata or rates are invalid")
            return None

        if quantity is None or limit_price is None:
            return None

        gross = quantity * limit_price
        commission = max(gross * rates["commission_rate"], rates["min_commission"])
        stamp_rate = rates["stamp_duty_buy_rate"] if proposal.side == "buy" else rates["stamp_duty_sell_rate"]
        variable_taxes = gross * (rates["transfer_fee_rate"] + rates["levy_rate"] + stamp_rate)
        return commission + variable_taxes + rates["fixed_fee"]

    def _check_fx_rate(
        self, context: RiskContext, expected_currency: str, as_of_local_date: date, add_reason
    ) -> Decimal | None:
        fx = context.fx_rate_to_cny
        if not isinstance(fx, FxRateSnapshot):
            add_reason(RiskReasonCode.MISSING_OR_INVALID_FX_RATE, "FX rate snapshot is missing")
            return None

        from_ccy = fx.from_currency.strip().upper() if isinstance(fx.from_currency, str) else ""
        to_ccy = fx.to_currency.strip().upper() if isinstance(fx.to_currency, str) else ""
        rate = _to_finite_decimal(fx.rate)

        if (
            from_ccy != expected_currency
            or to_ccy != "CNY"
            or rate is None
            or rate <= _ZERO
            or (from_ccy == "CNY" and rate != _ONE)
            or not _is_strict_date(fx.rate_date)
        ):
            add_reason(RiskReasonCode.MISSING_OR_INVALID_FX_RATE, "FX rate metadata or numeric rate is invalid")
            return None

        if fx.rate_date > as_of_local_date:
            add_reason(RiskReasonCode.FUTURE_FX_RATE, "FX rate_date is in the future")

        stale = fx.is_stale is not False
        if fx.max_age_days is not None:
            max_days = _to_nonbool_int(fx.max_age_days)
            if max_days is None or max_days < 0 or (as_of_local_date - fx.rate_date).days > max_days:
                stale = True
        if stale:
            add_reason(RiskReasonCode.STALE_FX_RATE, "FX rate is stale")

        return rate

    def _check_limits(
        self,
        context: RiskContext,
        as_of_local_date: date,
        quantity: Decimal | None,
        limit_price: Decimal | None,
        estimated_fee: Decimal | None,
        fx_rate: Decimal | None,
        add_reason,
    ) -> None:
        du = context.daily_usage
        order_count: int | None = None
        used_cny: Decimal | None = None
        if not isinstance(du, DailyLimitUsageSnapshot):
            add_reason(RiskReasonCode.MISSING_OR_INVALID_DAILY_LIMIT_USAGE, "daily limit usage snapshot is missing")
        else:
            if not _is_strict_date(du.session_date):
                add_reason(RiskReasonCode.MISSING_OR_INVALID_DAILY_LIMIT_USAGE, "daily usage session_date is invalid")
            elif du.session_date != as_of_local_date:
                add_reason(RiskReasonCode.SESSION_DATE_MISMATCH, "daily usage session_date does not match as_of date")

            oc = _to_nonbool_int(du.order_count)
            used = _to_finite_decimal(du.cny_notional_used)
            if oc is None or oc < 0 or used is None or used < _ZERO:
                add_reason(
                    RiskReasonCode.MISSING_OR_INVALID_DAILY_LIMIT_USAGE,
                    "daily usage order_count or cny_notional_used is invalid",
                )
            else:
                order_count = oc
                used_cny = used

        if quantity is not None and limit_price is not None and estimated_fee is not None and fx_rate is not None:
            worst_case_cny = (quantity * limit_price + estimated_fee) * fx_rate
            if worst_case_cny > self.single_order_max_cny:
                add_reason(
                    RiskReasonCode.SINGLE_ORDER_NOTIONAL_EXCEEDED,
                    "worst-case CNY order notional exceeds 1000 CNY limit",
                )
            if used_cny is not None and (used_cny + worst_case_cny) > self.daily_max_cny:
                add_reason(
                    RiskReasonCode.DAILY_NOTIONAL_LIMIT_EXCEEDED,
                    "cumulative daily CNY notional exceeds 3000 CNY limit",
                )

        if order_count is not None and (order_count + 1) > self.daily_max_orders:
            add_reason(RiskReasonCode.DAILY_ORDER_COUNT_EXCEEDED, "daily order count exceeds 3 orders/day limit")

    def _check_recent_orders(
        self, proposal: TradeProposal, context: RiskContext, as_of_valid: bool, add_reason
    ) -> None:
        if not isinstance(context.recent_orders, tuple):
            add_reason(RiskReasonCode.MISSING_RECENT_ORDERS_STATE, "recent_orders state is missing")
            return

        for order in context.recent_orders:
            if not isinstance(order, RecentOrderSnapshot):
                add_reason(RiskReasonCode.MISSING_RECENT_ORDERS_STATE, "invalid entry in recent_orders")
                return
            if not _is_aware_datetime(order.submitted_at):
                add_reason(RiskReasonCode.INVALID_TIMESTAMP, "recent order submitted_at must be timezone-aware")
                continue
            if as_of_valid and order.submitted_at > context.as_of:
                add_reason(RiskReasonCode.FUTURE_ORDER_TIMESTAMP, "recent order timestamp is in the future")
                continue
            if (
                as_of_valid
                and order.market == proposal.market
                and order.symbol == proposal.symbol
                and order.side == proposal.side
                and (context.as_of - order.submitted_at) < self.cooldown_window
            ):
                add_reason(
                    RiskReasonCode.ORDER_COOLDOWN_ACTIVE,
                    "30-minute same-symbol same-side order cooldown is active",
                )

    def _check_position(
        self,
        proposal: TradeProposal,
        context: RiskContext,
        as_of_local_date: date,
        settlement_policy: str | None,
        quantity: Decimal | None,
        add_reason,
    ) -> Decimal | None:
        pos = context.position
        if not isinstance(pos, PositionRiskSnapshot):
            add_reason(RiskReasonCode.MISSING_OR_INVALID_POSITION_SNAPSHOT, "position snapshot is missing")
            return None

        if pos.market != proposal.market or pos.symbol != proposal.symbol:
            add_reason(RiskReasonCode.INSTRUMENT_MISMATCH, "position snapshot does not match proposal")

        pending_sell = _to_finite_decimal(pos.pending_sell_quantity)
        if pending_sell is None or pending_sell < _ZERO or not isinstance(pos.lots, tuple):
            add_reason(
                RiskReasonCode.MISSING_OR_INVALID_POSITION_SNAPSHOT,
                "position lots or pending_sell_quantity is invalid",
            )
            return None

        total_holdings = _ZERO
        sellable_holdings = _ZERO
        lots_valid = True
        for lot in pos.lots:
            if not isinstance(lot, PositionLotSnapshot):
                lots_valid = False
                continue
            lot_qty = _to_finite_decimal(lot.quantity)
            if lot_qty is None or lot_qty <= _ZERO or not _is_strict_date(lot.open_date):
                lots_valid = False
                continue
            if lot.open_date > as_of_local_date:
                add_reason(RiskReasonCode.FUTURE_POSITION_LOT, "position lot open_date is in the future")
                lots_valid = False
                continue
            if lot.eligible_sell_date is not None:
                if not _is_strict_date(lot.eligible_sell_date) or lot.eligible_sell_date < lot.open_date:
                    lots_valid = False
                    continue

            total_holdings += lot_qty
            if settlement_policy == "same_day":
                sellable_holdings += lot_qty
            elif settlement_policy == "t_plus_1":
                if lot.eligible_sell_date is not None:
                    if lot.open_date < as_of_local_date and as_of_local_date >= lot.eligible_sell_date:
                        sellable_holdings += lot_qty
                elif lot.open_date < as_of_local_date:
                    sellable_holdings += lot_qty

        if not lots_valid or pending_sell > total_holdings:
            add_reason(
                RiskReasonCode.MISSING_OR_INVALID_POSITION_SNAPSHOT,
                "position lot metadata is corrupt or pending_sell exceeds holdings",
            )
            return None

        effective_total = total_holdings - pending_sell
        effective_sellable = max(_ZERO, sellable_holdings - pending_sell)

        if proposal.side == "sell" and quantity is not None and settlement_policy is not None:
            if effective_total < quantity:
                add_reason(RiskReasonCode.INSUFFICIENT_HOLDINGS, "total unreserved holdings are insufficient")
            elif effective_sellable < quantity:
                add_reason(
                    RiskReasonCode.T_PLUS_1_HOLDING_UNAVAILABLE,
                    "T+1 settlement leaves insufficient sellable shares today",
                )

        return effective_sellable

    def _check_cash_and_lot_policies(
        self,
        proposal: TradeProposal,
        expected_currency: str,
        cash_balances: dict[str, Decimal] | None,
        quantity: Decimal | None,
        limit_price: Decimal | None,
        estimated_fee: Decimal | None,
        lot_size: Decimal | None,
        odd_lot_policy: str | None,
        effective_sellable: Decimal | None,
        add_reason,
    ) -> None:
        if proposal.side == "buy":
            if (
                cash_balances is not None
                and quantity is not None
                and limit_price is not None
                and estimated_fee is not None
            ):
                available_cash = cash_balances.get(expected_currency, _ZERO)
                required_cash = quantity * limit_price + estimated_fee
                if required_cash > available_cash:
                    add_reason(RiskReasonCode.INSUFFICIENT_CASH, "available cash is insufficient including fees")

            if quantity is not None and lot_size is not None:
                if quantity != quantity.to_integral_value() or (quantity % lot_size) != _ZERO:
                    add_reason(RiskReasonCode.INVALID_BUY_LOT, "buy quantity must be an integer multiple of lot_size")
            return

        if quantity is not None and lot_size is not None and odd_lot_policy is not None:
            if quantity != quantity.to_integral_value():
                add_reason(RiskReasonCode.INVALID_ODD_LOT_SELL, "sell quantity must be an integer share count")
            elif (quantity % lot_size) != _ZERO:
                if odd_lot_policy == "lot_only":
                    add_reason(RiskReasonCode.INVALID_ODD_LOT_SELL, "odd-lot sells are prohibited by lot_only policy")
                elif odd_lot_policy == "full_sellable_only":
                    if effective_sellable is None or quantity != effective_sellable:
                        add_reason(
                            RiskReasonCode.INVALID_ODD_LOT_SELL,
                            "odd-lot sell must liquidate 100% of sellable holdings",
                        )
