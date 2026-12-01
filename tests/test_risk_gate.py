# -*- coding: utf-8 -*-
"""Task 3 rejection matrix and exact boundary tests for pure RiskGate."""
from dataclasses import FrozenInstanceError
from datetime import date, datetime, timedelta, timezone
import pytest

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
    TradeProposal,
    TradingSafetyState,
)
from src.trading.risk_gate import RiskGate, RiskReasonCode


TZ_SH = timezone(timedelta(hours=8))
NOW = datetime(2026, 5, 11, 10, 30, 0, tzinfo=TZ_SH)
TODAY = date(2026, 5, 11)
PRIOR_DAY = date(2026, 5, 8)
VALID_HASH = "a" * 64


def make_proposal(**overrides) -> TradeProposal:
    params = dict(
        proposal_id="prop-001",
        account_id=2,
        symbol="600519",
        market="cn",
        side="buy",
        quantity=100.0,
        limit_price=9.95,
        evidence_pack_hash=VALID_HASH,
        consensus_run_id=10,
    )
    params.update(overrides)
    return TradeProposal(**params)


def make_context(**overrides) -> RiskContext:
    market = overrides.pop("_market", "cn")
    symbol = overrides.pop("_symbol", "600519")
    currency = "CNY" if market == "cn" else "HKD"
    params = dict(
        as_of=NOW,
        global_safety_state=TradingSafetyState.PAPER_VALIDATION,
        global_kill_switch=False,
        account_safety_state=TradingSafetyState.PAPER_VALIDATION,
        account_kill_switch=False,
        account=AccountRiskSnapshot(
            account_id=2,
            broker="paper",
            is_active=True,
            cash_by_currency=(("CNY", 5000.0), ("HKD", 5000.0)),
            reconciliation_status="matched",
        ),
        instrument=InstrumentRiskSnapshot(
            market=market,
            symbol=symbol,
            asset_type="stock",
            currency=currency,
            whitelisted=True,
            lot_size=100.0,
            settlement_policy="t_plus_1" if market == "cn" else "same_day",
            odd_lot_sell_policy="full_sellable_only",
        ),
        session=MarketSessionSnapshot(
            market=market,
            session_date=TODAY,
            is_trading_day=True,
            is_open=True,
            phase="intraday",
            price_limit_enabled=(market == "cn"),
            limit_up_price=11.00 if market == "cn" else None,
            limit_down_price=9.00 if market == "cn" else None,
        ),
        quote=MarketQuoteSnapshot(
            market=market,
            symbol=symbol,
            timestamp=NOW - timedelta(seconds=30),
            bid=9.94,
            ask=9.96,
            quality_status="good",
            is_stale=False,
            is_fallback=False,
            has_conflict=False,
            is_limit_locked=False,
            max_age_seconds=600.0,
        ),
        fx_rate_to_cny=FxRateSnapshot(
            from_currency=currency,
            to_currency="CNY",
            rate=1.0 if currency == "CNY" else 0.90,
            rate_date=TODAY,
            is_stale=False,
            max_age_days=3,
        ),
        fee_profile=FeeProfileSnapshot(
            version_hash="f" * 64,
            account_id=2,
            currency=currency,
            effective_date=TODAY,
            active=True,
            commission_rate=0.0003,
            min_commission=5.0,
            transfer_fee_rate=0.0,
            levy_rate=0.0,
            stamp_duty_buy_rate=0.0,
            stamp_duty_sell_rate=0.001,
            fixed_fee=0.0,
        ),
        consensus_evidence=ConsensusEvidenceSnapshot(
            source="consensus",
            consensus_run_id=10,
            subject_market=market,
            subject_symbol=symbol,
            evidence_pack_hash=VALID_HASH,
            evidence_as_of=NOW - timedelta(minutes=5),
            evidence_quality_status="good",
            consensus_status="complete",
            guardrail_state="passed",
            opinion_count=3,
            proposal_expires_at=NOW + timedelta(minutes=30),
            max_evidence_age_seconds=3600.0,
        ),
        position=PositionRiskSnapshot(
            market=market,
            symbol=symbol,
            lots=(PositionLotSnapshot(quantity=200.0, open_date=PRIOR_DAY, eligible_sell_date=TODAY),),
            pending_sell_quantity=0.0,
        ),
        daily_usage=DailyLimitUsageSnapshot(
            session_date=TODAY,
            order_count=0,
            cny_notional_used=0.0,
        ),
        recent_orders=(),
        existing_proposal_ids=(),
        existing_client_order_ids=(),
        client_order_id="cid-001",
        proposal_status="new",
    )
    params.update(overrides)
    return RiskContext(**params)


def codes(decision: RiskDecision) -> tuple[str, ...]:
    return tuple(r.code for r in decision.reasons)


def test_baseline_valid_buy_and_sell_allowed():
    gate = RiskGate()
    buy_decision = gate.evaluate(make_proposal(side="buy", quantity=100.0, limit_price=9.95), make_context())
    assert buy_decision.allowed is True
    assert buy_decision.reasons == ()

    sell_prop = make_proposal(side="sell", quantity=100.0, limit_price=9.94)
    sell_ctx = make_context(
        quote=MarketQuoteSnapshot(
            market="cn", symbol="600519", timestamp=NOW - timedelta(seconds=10),
            bid=9.93, ask=9.95, quality_status="good", is_stale=False,
            is_fallback=False, has_conflict=False, is_limit_locked=False, max_age_seconds=600.0,
        )
    )
    sell_decision = gate.evaluate(sell_prop, sell_ctx)
    assert sell_decision.allowed is True
    assert sell_decision.reasons == ()


def test_backward_compatible_bare_context_fails_closed():
    decision = RiskGate().evaluate(make_proposal(), RiskContext(as_of=NOW))
    assert decision.allowed is False
    got = set(codes(decision))
    expected_missing = {
        RiskReasonCode.MISSING_GLOBAL_SAFETY_STATE.value,
        RiskReasonCode.MISSING_ACCOUNT_SAFETY_STATE.value,
        RiskReasonCode.MISSING_ACCOUNT_SNAPSHOT.value,
        RiskReasonCode.MISSING_DUPLICATE_GUARD_STATE.value,
        RiskReasonCode.MISSING_CONSENSUS_EVIDENCE.value,
        RiskReasonCode.MISSING_INSTRUMENT_METADATA.value,
        RiskReasonCode.MISSING_OR_INVALID_SESSION_METADATA.value,
        RiskReasonCode.MISSING_QUOTE.value,
        RiskReasonCode.MISSING_OR_INVALID_FEE_PROFILE.value,
        RiskReasonCode.MISSING_OR_INVALID_FX_RATE.value,
        RiskReasonCode.MISSING_OR_INVALID_DAILY_LIMIT_USAGE.value,
        RiskReasonCode.MISSING_RECENT_ORDERS_STATE.value,
        RiskReasonCode.MISSING_OR_INVALID_POSITION_SNAPSHOT.value,
    }
    assert expected_missing <= got


@pytest.mark.parametrize("overrides,expected_code", [
    ({"global_kill_switch": True}, RiskReasonCode.GLOBAL_KILL_SWITCH_ACTIVE.value),
    ({"account_kill_switch": True}, RiskReasonCode.ACCOUNT_KILL_SWITCH_ACTIVE.value),
    ({"global_safety_state": TradingSafetyState.HALTED}, RiskReasonCode.GLOBAL_SAFETY_HALTED.value),
    ({"account_safety_state": TradingSafetyState.HALTED}, RiskReasonCode.ACCOUNT_SAFETY_HALTED.value),
    ({"global_safety_state": TradingSafetyState.LIVE_DISABLED}, RiskReasonCode.GLOBAL_SAFETY_NOT_PAPER_ENABLED.value),
    ({"account_safety_state": TradingSafetyState.LIVE_DISABLED}, RiskReasonCode.ACCOUNT_SAFETY_NOT_PAPER_ENABLED.value),
    ({"global_safety_state": TradingSafetyState.LIVE_CONFIRM_ONLY}, RiskReasonCode.LIVE_EXECUTION_NOT_AVAILABLE.value),
    ({"account_safety_state": TradingSafetyState.LIVE_CONFIRM_ONLY}, RiskReasonCode.LIVE_EXECUTION_NOT_AVAILABLE.value),
    ({"account_safety_state": TradingSafetyState.LIVE_LIMITED_AUTO}, RiskReasonCode.LIVE_EXECUTION_NOT_AVAILABLE.value),
    ({"account_safety_state": "UNKNOWN_STATE"}, RiskReasonCode.ACCOUNT_SAFETY_NOT_PAPER_ENABLED.value),
    (
        {"account": AccountRiskSnapshot(account_id=999, broker="paper", is_active=True, cash_by_currency=(("CNY", 5000.0),))},
        RiskReasonCode.ACCOUNT_MISMATCH.value,
    ),
    (
        {"account": AccountRiskSnapshot(account_id=2, broker="citic", is_active=True, cash_by_currency=(("CNY", 5000.0),))},
        RiskReasonCode.NON_PAPER_ACCOUNT.value,
    ),
    (
        {"account": AccountRiskSnapshot(account_id=2, broker="paper", is_active=False, cash_by_currency=(("CNY", 5000.0),))},
        RiskReasonCode.INACTIVE_ACCOUNT.value,
    ),
    (
        {"account": AccountRiskSnapshot(account_id=2, broker="paper", is_active=True, cash_by_currency=(("CNY", 5000.0),), reconciliation_status="blocking")},
        RiskReasonCode.ACCOUNT_RECONCILIATION_BLOCKING.value,
    ),
    (
        {"instrument": InstrumentRiskSnapshot("cn", "600519", "convertible_bond", "CNY", True, 100.0, "t_plus_1", "full_sellable_only")},
        RiskReasonCode.UNSUPPORTED_ASSET_TYPE.value,
    ),
    (
        {"instrument": InstrumentRiskSnapshot("cn", "600519", "cash", "CNY", True, 100.0, "t_plus_1", "full_sellable_only")},
        RiskReasonCode.UNSUPPORTED_ASSET_TYPE.value,
    ),
    (
        {"instrument": InstrumentRiskSnapshot("cn", "600519", "stock", "CNY", False, 100.0, "t_plus_1", "full_sellable_only")},
        RiskReasonCode.INSTRUMENT_NOT_WHITELISTED.value,
    ),
    (
        {"instrument": InstrumentRiskSnapshot("cn", "600519", "stock", "HKD", True, 100.0, "t_plus_1", "full_sellable_only")},
        RiskReasonCode.INSTRUMENT_CURRENCY_MISMATCH.value,
    ),
    (
        {"instrument": InstrumentRiskSnapshot("hk", "00700", "stock", "HKD", True, 100.0, "same_day", "full_sellable_only")},
        RiskReasonCode.INSTRUMENT_MISMATCH.value,
    ),
    (
        {"instrument": InstrumentRiskSnapshot("cn", "600519", "stock", "CNY", True, None, "t_plus_1", "full_sellable_only")},
        RiskReasonCode.MISSING_OR_INVALID_LOT_POLICY.value,
    ),
    (
        {"instrument": InstrumentRiskSnapshot("cn", "600519", "stock", "CNY", True, 100.0, "t_plus_1", None)},
        RiskReasonCode.MISSING_OR_INVALID_LOT_POLICY.value,
    ),
    (
        {"instrument": InstrumentRiskSnapshot("cn", "600519", "stock", "CNY", True, 100.0, None, "full_sellable_only")},
        RiskReasonCode.MISSING_OR_INVALID_SETTLEMENT_POLICY.value,
    ),
    (
        {"instrument": InstrumentRiskSnapshot("cn", "600519", "stock", "CNY", True, 100.0, "t_plus_2", "full_sellable_only")},
        RiskReasonCode.MISSING_OR_INVALID_SETTLEMENT_POLICY.value,
    ),
    (
        {"session": MarketSessionSnapshot("cn", TODAY, True, True, "intraday", None, 11.0, 9.0)},
        RiskReasonCode.MISSING_OR_INVALID_SESSION_METADATA.value,
    ),
    (
        {"session": MarketSessionSnapshot("cn", TODAY, True, True, "intraday", True, None, 9.0)},
        RiskReasonCode.MISSING_OR_INVALID_SESSION_METADATA.value,
    ),
    (
        {"quote": MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), None, 9.96)},
        RiskReasonCode.INVALID_QUOTE_PRICES.value,
    ),
    (
        {"quote": MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 9.94, None)},
        RiskReasonCode.INVALID_QUOTE_PRICES.value,
    ),
    (
        {"quote": MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 10.0, 9.95)},
        RiskReasonCode.INVALID_QUOTE_PRICES.value,
    ),
    ({"fee_profile": None}, RiskReasonCode.MISSING_OR_INVALID_FEE_PROFILE.value),
    (
        {"fee_profile": FeeProfileSnapshot("f" * 64, 2, "CNY", TODAY, False, 0.0003, 5.0)},
        RiskReasonCode.INACTIVE_FEE_PROFILE.value,
    ),
    ({"fx_rate_to_cny": None}, RiskReasonCode.MISSING_OR_INVALID_FX_RATE.value),
    (
        {"fx_rate_to_cny": FxRateSnapshot("CNY", "CNY", 1.0, TODAY, is_stale=True)},
        RiskReasonCode.STALE_FX_RATE.value,
    ),
    (
        {"fx_rate_to_cny": FxRateSnapshot("CNY", "CNY", 1.1, TODAY, is_stale=False)},
        RiskReasonCode.MISSING_OR_INVALID_FX_RATE.value,
    ),
    (
        {"quote": MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 9.94, 9.96, is_stale=True)},
        RiskReasonCode.STALE_QUOTE.value,
    ),
    (
        {"quote": MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=601), 9.94, 9.96, max_age_seconds=600.0)},
        RiskReasonCode.STALE_QUOTE.value,
    ),
    (
        {"quote": MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 9.94, 9.96, is_fallback=True)},
        RiskReasonCode.QUOTE_FALLBACK_OR_CONFLICT.value,
    ),
    (
        {"quote": MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 9.94, 9.96, has_conflict=True)},
        RiskReasonCode.QUOTE_FALLBACK_OR_CONFLICT.value,
    ),
    (
        {"quote": MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 9.94, 9.96, quality_status="fallback")},
        RiskReasonCode.QUOTE_FALLBACK_OR_CONFLICT.value,
    ),
    (
        {"consensus_evidence": ConsensusEvidenceSnapshot("consensus", 10, "cn", "600519", "b" * 64, NOW, "good", "complete", "passed", 3, NOW + timedelta(minutes=10))},
        RiskReasonCode.EVIDENCE_HASH_MISMATCH.value,
    ),
    (
        {"consensus_evidence": ConsensusEvidenceSnapshot("consensus", 10, "cn", "600519", VALID_HASH, NOW, "good", "incomplete", "passed", 2, NOW + timedelta(minutes=10))},
        RiskReasonCode.CONSENSUS_INCOMPLETE.value,
    ),
    (
        {"consensus_evidence": ConsensusEvidenceSnapshot("consensus", 10, "cn", "600519", VALID_HASH, NOW, "good", "complete", "blocked", 3, NOW + timedelta(minutes=10))},
        RiskReasonCode.CONSENSUS_BLOCKED.value,
    ),
    (
        {"consensus_evidence": ConsensusEvidenceSnapshot("consensus", 10, "cn", "600519", VALID_HASH, NOW, "good", "complete", "not_applied", 3, NOW + timedelta(minutes=10))},
        RiskReasonCode.CONSENSUS_BLOCKED.value,
    ),
    (
        {"consensus_evidence": ConsensusEvidenceSnapshot("consensus", 10, "cn", "600519", VALID_HASH, NOW, "poor", "complete", "passed", 3, NOW + timedelta(minutes=10))},
        RiskReasonCode.EVIDENCE_QUALITY_INSUFFICIENT.value,
    ),
    (
        {"consensus_evidence": ConsensusEvidenceSnapshot("consensus", 10, "cn", "600519", VALID_HASH, NOW, "good", "complete", "passed", 3, NOW)},
        RiskReasonCode.PROPOSAL_EXPIRED.value,
    ),
    (
        {"session": MarketSessionSnapshot("cn", TODAY, True, False, "lunch_break", True, 11.0, 9.0)},
        RiskReasonCode.MARKET_CLOSED.value,
    ),
    (
        {"session": MarketSessionSnapshot("cn", TODAY, False, False, "non_trading", True, 11.0, 9.0)},
        RiskReasonCode.MARKET_CLOSED.value,
    ),
    (
        {"recent_orders": (RecentOrderSnapshot("cn", "600519", "buy", NOW - timedelta(minutes=29, seconds=59)),)},
        RiskReasonCode.ORDER_COOLDOWN_ACTIVE.value,
    ),
    ({"existing_proposal_ids": ("prop-001",)}, RiskReasonCode.DUPLICATE_PROPOSAL_ID.value),
    ({"existing_client_order_ids": ("cid-001",)}, RiskReasonCode.DUPLICATE_CLIENT_ORDER_ID.value),
    ({"proposal_status": "submitted"}, RiskReasonCode.PROPOSAL_NOT_SUBMITTABLE.value),
])
def test_rejection_matrix_core(overrides, expected_code):
    decision = RiskGate().evaluate(make_proposal(), make_context(**overrides))
    assert decision.allowed is False
    assert expected_code in codes(decision)


def test_paper_eligible_state_allowed():
    ctx = make_context(
        global_safety_state=TradingSafetyState.PAPER_ELIGIBLE,
        account_safety_state=TradingSafetyState.PAPER_ELIGIBLE,
    )
    decision = RiskGate().evaluate(make_proposal(), ctx)
    assert decision.allowed is True


def test_exact_single_order_cny_1000_boundary():
    gate = RiskGate()
    ok = gate.evaluate(make_proposal(quantity=100.0, limit_price=9.95), make_context())
    assert ok.allowed is True

    bad = gate.evaluate(make_proposal(quantity=100.0, limit_price=9.9501), make_context())
    assert bad.allowed is False
    assert RiskReasonCode.SINGLE_ORDER_NOTIONAL_EXCEEDED.value in codes(bad)


def test_exact_hkd_fx_cny_1000_boundary():
    gate = RiskGate()
    fee = FeeProfileSnapshot("f" * 64, 2, "HKD", TODAY, True, 0.0, 0.0, fixed_fee=10.0)
    fx = FxRateSnapshot("HKD", "CNY", 0.80, TODAY, is_stale=False)
    quote = MarketQuoteSnapshot("hk", "00700", NOW - timedelta(seconds=10), 12.39, 12.41, max_age_seconds=600.0)
    ctx = make_context(_market="hk", _symbol="00700", fee_profile=fee, fx_rate_to_cny=fx, quote=quote)

    ok = gate.evaluate(make_proposal(market="hk", symbol="00700", quantity=100.0, limit_price=12.40), ctx)
    assert ok.allowed is True

    bad = gate.evaluate(make_proposal(market="hk", symbol="00700", quantity=100.0, limit_price=12.41), ctx)
    assert bad.allowed is False
    assert RiskReasonCode.SINGLE_ORDER_NOTIONAL_EXCEEDED.value in codes(bad)


def test_exact_daily_notional_3000_and_third_order_boundaries():
    gate = RiskGate()
    prop = make_proposal(quantity=100.0, limit_price=9.95)

    ok = gate.evaluate(prop, make_context(daily_usage=DailyLimitUsageSnapshot(TODAY, order_count=2, cny_notional_used=2000.0)))
    assert ok.allowed is True

    bad_notional = gate.evaluate(prop, make_context(daily_usage=DailyLimitUsageSnapshot(TODAY, order_count=2, cny_notional_used=2000.01)))
    assert bad_notional.allowed is False
    assert RiskReasonCode.DAILY_NOTIONAL_LIMIT_EXCEEDED.value in codes(bad_notional)

    bad_count = gate.evaluate(prop, make_context(daily_usage=DailyLimitUsageSnapshot(TODAY, order_count=3, cny_notional_used=1500.0)))
    assert bad_count.allowed is False
    assert RiskReasonCode.DAILY_ORDER_COUNT_EXCEEDED.value in codes(bad_count)


def test_insufficient_cash_and_holdings_and_t_plus_1_and_same_day():
    gate = RiskGate()
    bad_cash = gate.evaluate(
        make_proposal(side="buy", quantity=100.0, limit_price=9.95),
        make_context(account=AccountRiskSnapshot(2, "paper", True, (("CNY", 999.99),))),
    )
    assert bad_cash.allowed is False
    assert RiskReasonCode.INSUFFICIENT_CASH.value in codes(bad_cash)

    sell_200 = make_proposal(side="sell", quantity=200.0, limit_price=4.90)
    quote_5 = MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 4.89, 4.91, max_age_seconds=600.0)
    session_5 = MarketSessionSnapshot("cn", TODAY, True, True, "intraday", True, 5.50, 4.50)
    bad_hold = gate.evaluate(
        sell_200,
        make_context(
            quote=quote_5, session=session_5,
            position=PositionRiskSnapshot("cn", "600519", lots=(PositionLotSnapshot(100.0, PRIOR_DAY, TODAY),)),
        ),
    )
    assert bad_hold.allowed is False
    assert RiskReasonCode.INSUFFICIENT_HOLDINGS.value in codes(bad_hold)

    ctx_t1_today = make_context(
        quote=quote_5, session=session_5,
        position=PositionRiskSnapshot("cn", "600519", lots=(PositionLotSnapshot(200.0, TODAY),)),
    )
    bad_t1 = gate.evaluate(sell_200, ctx_t1_today)
    assert bad_t1.allowed is False
    assert RiskReasonCode.T_PLUS_1_HOLDING_UNAVAILABLE.value in codes(bad_t1)

    ctx_same_day = make_context(
        quote=quote_5, session=session_5,
        instrument=InstrumentRiskSnapshot("cn", "600519", "etf", "CNY", True, 100.0, "same_day", "full_sellable_only"),
        position=PositionRiskSnapshot("cn", "600519", lots=(PositionLotSnapshot(200.0, TODAY),)),
    )
    assert gate.evaluate(sell_200, ctx_same_day).allowed is True

    ctx_pending = make_context(
        quote=quote_5, session=session_5,
        position=PositionRiskSnapshot(
            "cn", "600519",
            lots=(PositionLotSnapshot(100.0, PRIOR_DAY, TODAY), PositionLotSnapshot(100.0, TODAY)),
            pending_sell_quantity=100.0,
        ),
    )
    bad_pending = gate.evaluate(make_proposal(side="sell", quantity=100.0, limit_price=4.90), ctx_pending)
    assert bad_pending.allowed is False
    assert RiskReasonCode.T_PLUS_1_HOLDING_UNAVAILABLE.value in codes(bad_pending)


def test_buy_lot_and_odd_lot_sell_policies():
    gate = RiskGate()
    quote_5 = MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 4.99, 5.01, max_age_seconds=600.0)
    session_5 = MarketSessionSnapshot("cn", TODAY, True, True, "intraday", True, 5.5, 4.5)
    for bad_qty in (50.0, 150.0):
        res = gate.evaluate(make_proposal(side="buy", quantity=bad_qty, limit_price=5.0), make_context(quote=quote_5, session=session_5))
        assert res.allowed is False
        assert RiskReasonCode.INVALID_BUY_LOT.value in codes(res)

    bad_partial_odd = gate.evaluate(
        make_proposal(side="sell", quantity=50.0, limit_price=5.0),
        make_context(quote=quote_5, session=session_5, position=PositionRiskSnapshot("cn", "600519", lots=(PositionLotSnapshot(150.0, PRIOR_DAY, TODAY),))),
    )
    assert bad_partial_odd.allowed is False
    assert RiskReasonCode.INVALID_ODD_LOT_SELL.value in codes(bad_partial_odd)

    ok_full_odd = gate.evaluate(
        make_proposal(side="sell", quantity=50.0, limit_price=5.0),
        make_context(quote=quote_5, session=session_5, position=PositionRiskSnapshot("cn", "600519", lots=(PositionLotSnapshot(50.0, PRIOR_DAY, TODAY),))),
    )
    assert ok_full_odd.allowed is True

    bad_lot_only = gate.evaluate(
        make_proposal(side="sell", quantity=50.0, limit_price=5.0),
        make_context(
            quote=quote_5, session=session_5,
            instrument=InstrumentRiskSnapshot("cn", "600519", "stock", "CNY", True, 100.0, "t_plus_1", "lot_only"),
            position=PositionRiskSnapshot("cn", "600519", lots=(PositionLotSnapshot(50.0, PRIOR_DAY, TODAY),)),
        ),
    )
    assert bad_lot_only.allowed is False
    assert RiskReasonCode.INVALID_ODD_LOT_SELL.value in codes(bad_lot_only)


def test_price_deviation_spread_and_session_limit_and_lock():
    gate = RiskGate()
    fee_zero = FeeProfileSnapshot("f" * 64, 2, "CNY", TODAY, True, 0.0, 0.0)
    session = MarketSessionSnapshot("cn", TODAY, True, True, "intraday", True, 9.90, 8.10)
    quote = MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 8.95, 9.05, max_age_seconds=600.0)

    assert gate.evaluate(make_proposal(limit_price=9.18), make_context(fee_profile=fee_zero, session=session, quote=quote)).allowed is True
    assert gate.evaluate(make_proposal(limit_price=8.82), make_context(fee_profile=fee_zero, session=session, quote=quote)).allowed is True

    bad_dev = gate.evaluate(make_proposal(limit_price=9.19), make_context(fee_profile=fee_zero, session=session, quote=quote))
    assert bad_dev.allowed is False
    assert RiskReasonCode.PRICE_DEVIATION_EXCEEDED.value in codes(bad_dev)

    quote_3pct = MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 8.865, 9.135, max_age_seconds=600.0)
    assert gate.evaluate(make_proposal(limit_price=9.00), make_context(fee_profile=fee_zero, session=session, quote=quote_3pct)).allowed is True

    quote_wide = MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 8.86, 9.14, max_age_seconds=600.0)
    bad_spread = gate.evaluate(make_proposal(limit_price=9.00), make_context(fee_profile=fee_zero, session=session, quote=quote_wide))
    assert bad_spread.allowed is False
    assert RiskReasonCode.QUOTE_SPREAD_EXCEEDED.value in codes(bad_spread)

    tight_session = MarketSessionSnapshot("cn", TODAY, True, True, "intraday", True, 9.05, 8.95)
    bad_limit_up = gate.evaluate(make_proposal(limit_price=9.06), make_context(fee_profile=fee_zero, session=tight_session, quote=quote))
    assert bad_limit_up.allowed is False
    assert RiskReasonCode.PRICE_OUTSIDE_SESSION_LIMIT.value in codes(bad_limit_up)

    locked_up_quote = MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 9.05, 9.05, max_age_seconds=600.0)
    bad_lock_buy = gate.evaluate(make_proposal(side="buy", limit_price=9.05), make_context(fee_profile=fee_zero, session=tight_session, quote=locked_up_quote))
    assert bad_lock_buy.allowed is False
    assert RiskReasonCode.SESSION_LIMIT_LOCKED.value in codes(bad_lock_buy)

    locked_down_quote = MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 8.95, 8.95, max_age_seconds=600.0)
    bad_lock_sell = gate.evaluate(make_proposal(side="sell", limit_price=8.95), make_context(fee_profile=fee_zero, session=tight_session, quote=locked_down_quote))
    assert bad_lock_sell.allowed is False
    assert RiskReasonCode.SESSION_LIMIT_LOCKED.value in codes(bad_lock_sell)


def test_cooldown_boundaries_and_side_symbol_isolation():
    gate = RiskGate()
    assert gate.evaluate(make_proposal(), make_context(recent_orders=(RecentOrderSnapshot("cn", "600519", "buy", NOW - timedelta(minutes=30)),))).allowed is True
    assert gate.evaluate(make_proposal(side="buy"), make_context(recent_orders=(RecentOrderSnapshot("cn", "600519", "sell", NOW - timedelta(minutes=5)),))).allowed is True
    assert gate.evaluate(make_proposal(symbol="600519"), make_context(recent_orders=(RecentOrderSnapshot("cn", "000001", "buy", NOW - timedelta(minutes=5)),))).allowed is True


@pytest.mark.parametrize("overrides,expected_code", [
    ({"quote": MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), float("nan"), 9.96)}, RiskReasonCode.INVALID_QUOTE_PRICES.value),
    ({"quote": MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 9.94, float("inf"))}, RiskReasonCode.INVALID_QUOTE_PRICES.value),
    ({"instrument": InstrumentRiskSnapshot("cn", "600519", "stock", "CNY", True, float("nan"), "t_plus_1", "full_sellable_only")}, RiskReasonCode.MISSING_OR_INVALID_LOT_POLICY.value),
    ({"instrument": InstrumentRiskSnapshot("cn", "600519", "stock", "CNY", True, True, "t_plus_1", "full_sellable_only")}, RiskReasonCode.MISSING_OR_INVALID_LOT_POLICY.value),
    ({"fx_rate_to_cny": FxRateSnapshot("CNY", "CNY", float("nan"), TODAY)}, RiskReasonCode.MISSING_OR_INVALID_FX_RATE.value),
    ({"fx_rate_to_cny": FxRateSnapshot("CNY", "CNY", float("inf"), TODAY)}, RiskReasonCode.MISSING_OR_INVALID_FX_RATE.value),
    ({"fee_profile": FeeProfileSnapshot("f" * 64, 2, "CNY", TODAY, True, float("nan"), 5.0)}, RiskReasonCode.MISSING_OR_INVALID_FEE_PROFILE.value),
    ({"fee_profile": FeeProfileSnapshot("f" * 64, 2, "CNY", TODAY, True, 0.0003, -1.0)}, RiskReasonCode.MISSING_OR_INVALID_FEE_PROFILE.value),
    ({"daily_usage": DailyLimitUsageSnapshot(TODAY, order_count=True, cny_notional_used=0.0)}, RiskReasonCode.MISSING_OR_INVALID_DAILY_LIMIT_USAGE.value),
    ({"daily_usage": DailyLimitUsageSnapshot(TODAY, order_count=0, cny_notional_used=float("nan"))}, RiskReasonCode.MISSING_OR_INVALID_DAILY_LIMIT_USAGE.value),
    ({"account": AccountRiskSnapshot(2, "paper", True, (("CNY", float("nan")),))}, RiskReasonCode.MISSING_OR_INVALID_ACCOUNT_CASH.value),
    ({"position": PositionRiskSnapshot("cn", "600519", lots=(PositionLotSnapshot(float("inf"), PRIOR_DAY),))}, RiskReasonCode.MISSING_OR_INVALID_POSITION_SNAPSHOT.value),
])
def test_nonfinite_and_bool_numbers_fail_closed(overrides, expected_code):
    decision = RiskGate().evaluate(make_proposal(), make_context(**overrides))
    assert decision.allowed is False
    assert expected_code in codes(decision)


@pytest.mark.parametrize("overrides,expected_code", [
    ({"quote": MarketQuoteSnapshot("cn", "600519", NOW + timedelta(seconds=1), 9.94, 9.96)}, RiskReasonCode.FUTURE_QUOTE_TIMESTAMP.value),
    ({"consensus_evidence": ConsensusEvidenceSnapshot("consensus", 10, "cn", "600519", VALID_HASH, NOW + timedelta(seconds=1), "good", "complete", "passed", 3, NOW + timedelta(minutes=10))}, RiskReasonCode.FUTURE_EVIDENCE_TIMESTAMP.value),
    ({"fx_rate_to_cny": FxRateSnapshot("CNY", "CNY", 1.0, TODAY + timedelta(days=1))}, RiskReasonCode.FUTURE_FX_RATE.value),
    ({"fee_profile": FeeProfileSnapshot("f" * 64, 2, "CNY", TODAY + timedelta(days=1), True, 0.0003, 5.0)}, RiskReasonCode.FUTURE_FEE_PROFILE.value),
    ({"position": PositionRiskSnapshot("cn", "600519", lots=(PositionLotSnapshot(100.0, TODAY + timedelta(days=1)),))}, RiskReasonCode.FUTURE_POSITION_LOT.value),
    ({"recent_orders": (RecentOrderSnapshot("cn", "600519", "buy", NOW + timedelta(seconds=1)),)}, RiskReasonCode.FUTURE_ORDER_TIMESTAMP.value),
    ({"session": MarketSessionSnapshot("cn", TODAY + timedelta(days=1), True, True, "intraday", True, 11.0, 9.0)}, RiskReasonCode.SESSION_DATE_MISMATCH.value),
    ({"quote": MarketQuoteSnapshot("cn", "600519", datetime(2026, 5, 11, 10, 29, 0), 9.94, 9.96)}, RiskReasonCode.INVALID_TIMESTAMP.value),
])
def test_time_leakage_and_mixed_tz_rejected(overrides, expected_code):
    decision = RiskGate().evaluate(make_proposal(), make_context(**overrides))
    assert decision.allowed is False
    assert expected_code in codes(decision)


def test_evaluates_all_rules_in_stable_order_and_immutable():
    gate = RiskGate()
    ctx = make_context(
        global_kill_switch=True,
        session=MarketSessionSnapshot("cn", TODAY, True, False, "postmarket", True, 11.0, 9.0),
        recent_orders=(RecentOrderSnapshot("cn", "600519", "buy", NOW - timedelta(minutes=5)),),
        existing_proposal_ids=("prop-001",),
    )
    prop = make_proposal(quantity=200.0, limit_price=9.95)
    d1 = gate.evaluate(prop, ctx)
    d2 = gate.evaluate(prop, ctx)
    assert d1 == d2
    assert d1.allowed is False
    c = codes(d1)
    assert RiskReasonCode.GLOBAL_KILL_SWITCH_ACTIVE.value in c
    assert RiskReasonCode.DUPLICATE_PROPOSAL_ID.value in c
    assert RiskReasonCode.MARKET_CLOSED.value in c
    assert RiskReasonCode.SINGLE_ORDER_NOTIONAL_EXCEEDED.value in c
    assert RiskReasonCode.ORDER_COOLDOWN_ACTIVE.value in c
    with pytest.raises(FrozenInstanceError):
        ctx.global_kill_switch = True


def test_hk_no_price_limit_allowed_and_cn_requires_price_limit():
    gate = RiskGate()
    hk_fee = FeeProfileSnapshot("f" * 64, 2, "HKD", TODAY, True, 0.0, 0.0)
    hk_fx = FxRateSnapshot("HKD", "CNY", 0.90, TODAY, is_stale=False)
    hk_ctx = make_context(_market="hk", _symbol="00700", fee_profile=hk_fee, fx_rate_to_cny=hk_fx)
    assert gate.evaluate(make_proposal(market="hk", symbol="00700", quantity=100.0, limit_price=9.95), hk_ctx).allowed is True

    cn_no_limit = make_context(
        session=MarketSessionSnapshot("cn", TODAY, True, True, "intraday", False, None, None)
    )
    bad = gate.evaluate(make_proposal(), cn_no_limit)
    assert bad.allowed is False
    assert RiskReasonCode.MISSING_OR_INVALID_SESSION_METADATA.value in codes(bad)


def test_fx_age_evidence_age_manual_source_and_odd_lot_allow_any():
    gate = RiskGate()
    fx_exact = FxRateSnapshot("CNY", "CNY", 1.0, TODAY - timedelta(days=3), is_stale=False, max_age_days=3)
    assert gate.evaluate(make_proposal(), make_context(fx_rate_to_cny=fx_exact)).allowed is True

    fx_old = FxRateSnapshot("CNY", "CNY", 1.0, TODAY - timedelta(days=4), is_stale=False, max_age_days=3)
    bad_fx = gate.evaluate(make_proposal(), make_context(fx_rate_to_cny=fx_old))
    assert bad_fx.allowed is False
    assert RiskReasonCode.STALE_FX_RATE.value in codes(bad_fx)

    old_ev = ConsensusEvidenceSnapshot(
        "consensus", 10, "cn", "600519", VALID_HASH, NOW - timedelta(seconds=3601),
        "good", "complete", "passed", 3, NOW + timedelta(minutes=10), max_evidence_age_seconds=3600.0,
    )
    bad_ev = gate.evaluate(make_proposal(), make_context(consensus_evidence=old_ev))
    assert bad_ev.allowed is False
    assert RiskReasonCode.PROPOSAL_EXPIRED.value in codes(bad_ev)

    manual_ok = ConsensusEvidenceSnapshot(
        "manual", None, "cn", "600519", VALID_HASH, NOW - timedelta(minutes=1),
        "usable", None, "passed", 0, NOW + timedelta(minutes=10),
    )
    assert gate.evaluate(make_proposal(), make_context(consensus_evidence=manual_ok)).allowed is True

    quote_5 = MarketQuoteSnapshot("cn", "600519", NOW - timedelta(seconds=10), 4.99, 5.01, max_age_seconds=600.0)
    session_5 = MarketSessionSnapshot("cn", TODAY, True, True, "intraday", True, 5.5, 4.5)
    allow_any_ctx = make_context(
        quote=quote_5, session=session_5,
        instrument=InstrumentRiskSnapshot("cn", "600519", "stock", "CNY", True, 100.0, "t_plus_1", "allow_any"),
        position=PositionRiskSnapshot("cn", "600519", lots=(PositionLotSnapshot(150.0, PRIOR_DAY, TODAY),)),
    )
    assert gate.evaluate(make_proposal(side="sell", quantity=50.0, limit_price=5.0), allow_any_ctx).allowed is True

    bad_frac_buy = gate.evaluate(make_proposal(side="buy", quantity=100.5, limit_price=5.0), allow_any_ctx)
    assert bad_frac_buy.allowed is False
    assert RiskReasonCode.INVALID_BUY_LOT.value in codes(bad_frac_buy)

    bad_frac_sell = gate.evaluate(make_proposal(side="sell", quantity=50.5, limit_price=5.0), allow_any_ctx)
    assert bad_frac_sell.allowed is False
    assert RiskReasonCode.INVALID_ODD_LOT_SELL.value in codes(bad_frac_sell)


def test_naive_as_of_blank_cid_and_pure_offline_no_network_or_db_imports(monkeypatch):
    import ast
    import pathlib
    import socket

    def fail_socket(*args, **kwargs):
        raise AssertionError("network access is forbidden in RiskGate")

    monkeypatch.setattr(socket, "socket", fail_socket)
    monkeypatch.setattr(socket, "create_connection", fail_socket)

    gate = RiskGate()
    assert gate.evaluate(make_proposal(), make_context()).allowed is True

    naive_res = gate.evaluate(make_proposal(), make_context(as_of=datetime(2026, 5, 11, 10, 30, 0)))
    assert naive_res.allowed is False
    assert RiskReasonCode.INVALID_TIMESTAMP.value in codes(naive_res)

    blank_cid = gate.evaluate(make_proposal(), make_context(client_order_id="   "))
    assert blank_cid.allowed is False
    assert RiskReasonCode.MISSING_DUPLICATE_GUARD_STATE.value in codes(blank_cid)

    forbidden_pkgs = {"sqlalchemy", "requests", "httpx", "aiohttp", "urllib", "sqlite3", "src.storage"}
    root = pathlib.Path(__file__).resolve().parent.parent / "src" / "trading"
    for py_file in (root / "contracts.py", root / "risk_gate.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_pkgs
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not any(node.module.startswith(p) for p in forbidden_pkgs)
