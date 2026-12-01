"""Tests for point-in-time read-only TradingContextService."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import socket

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.config import Config
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.paper_account_service import PaperAccountService
from src.services.trading_context_service import TradingContextService
from src.storage import (
    AnalysisEvidencePackRecord,
    ConsensusDecisionRecord,
    ConsensusRunRecord,
    DatabaseManager,
    ModelOpinionRecord,
    OrderIntentRecord,
    PaperFeeProfileRecord,
    PaperFillRecord,
    PaperOrderRecord,
    PortfolioAccount,
    PortfolioCashLedger,
    PortfolioCorporateAction,
    PortfolioFxRate,
    PortfolioInstrument,
    PortfolioOpeningCashBalance,
    PortfolioOpeningPosition,
    PortfolioReconciliationSnapshot,
    PortfolioTrade,
    StockDaily,
    TradeProposalRecord,
    TradingSafetyStateRecord,
)
from src.trading.contracts import (
    MarketQuoteSnapshot,
    PaperMarketEvent,
    TradeProposal,
    TradingSafetyState,
)
from src.trading.risk_gate import RiskGate, RiskReasonCode


TZ_SH = timezone(timedelta(hours=8))
# 2026-08-13 is a Thursday regular trading session in CN & HK.
SESSION_DATE = date(2026, 8, 13)
PREV_TRADE_DATE = date(2026, 8, 12)
AS_OF = datetime(2026, 8, 13, 10, 30, 0, tzinfo=TZ_SH)
AS_OF_UTC = AS_OF.astimezone(timezone.utc)
VALID_HASH = "a" * 64


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    db_path = tmp_path / "trading_context_test.db"
    monkeypatch.setenv("ENV_FILE", str(tmp_path / "empty.env"))
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    Config.reset_instance()
    DatabaseManager.reset_instance()
    db = DatabaseManager.get_instance()
    try:
        yield db
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def _fee_policy_json(
    *,
    currency: str = "CNY",
    commission_rate: float = 0.0003,
    min_commission: float = 5.0,
    transfer_fee_rate: float = 0.00001,
    levy_rate: float = 0.0,
    stamp_duty_buy_rate: float = 0.0,
    stamp_duty_sell_rate: float = 0.0005,
    fixed_fee: float = 0.0,
) -> tuple[str, str]:
    payload = {
        "currency": currency,
        "commission_rate": commission_rate,
        "min_commission": min_commission,
        "transfer_fee_rate": transfer_fee_rate,
        "levy_rate": levy_rate,
        "stamp_duty_buy_rate": stamp_duty_buy_rate,
        "stamp_duty_sell_rate": stamp_duty_sell_rate,
        "fixed_fee": fixed_fee,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    version_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return raw, version_hash


def _reconcile_source_and_create_paper(
    db: DatabaseManager,
    *,
    market: str = "cn",
    base_currency: str = "CNY",
    cash_amount: float = 50000.0,
    symbol: str = "600519",
    qty: float = 200.0,
    unit_cost: float = 8.0,
    snapshot_date: date = PREV_TRADE_DATE,
) -> tuple[int, int]:
    """Create a reconciled source account and clone it into a paper account."""
    with db.get_session() as session:
        source = PortfolioAccount(
            owner_id="user-1",
            name="RealBroker",
            broker="citic",
            market=market,
            base_currency=base_currency,
            is_active=True,
        )
        session.add(source)
        session.flush()
        source_id = source.id

        session.add(
            PortfolioOpeningCashBalance(
                account_id=source_id,
                currency=base_currency,
                effective_date=snapshot_date,
                amount=cash_amount,
            )
        )
        if qty > 0:
            session.add(
                PortfolioOpeningPosition(
                    account_id=source_id,
                    market=market,
                    symbol=symbol,
                    effective_date=snapshot_date,
                    quantity=qty,
                    unit_cost=unit_cost,
                )
            )
        calc_payload = {
            "as_of": snapshot_date.isoformat(),
            "cash_by_currency": {base_currency: cash_amount},
            "positions": (
                [
                    {
                        "market": market,
                        "symbol": symbol,
                        "currency": base_currency,
                        "quantity": qty,
                        "avg_cost": unit_cost,
                    }
                ]
                if qty > 0
                else []
            ),
        }
        session.add(
            PortfolioReconciliationSnapshot(
                account_id=source_id,
                as_of=datetime.combine(snapshot_date, datetime.min.time()),
                broker_snapshot_json="{}",
                calculated_snapshot_json=json.dumps(calc_payload, sort_keys=True),
                differences_json="[]",
                status="matched",
            )
        )
        session.commit()

    paper_id = PaperAccountService(db).create_from_snapshot(
        source_account_id=source_id,
        as_of=snapshot_date,
    )
    # Synthetic opening data is explicitly recorded before the decision time.
    with db.get_session() as session:
        for model in (PortfolioOpeningCashBalance, PortfolioOpeningPosition):
            session.query(model).filter(model.account_id == paper_id).update(
                {model.created_at: datetime.combine(snapshot_date, datetime.min.time())})
        session.commit()
    return source_id, paper_id


def _seed_instrument(
    session: Session,
    *,
    market: str = "cn",
    symbol: str = "600519",
    asset_type: str = "stock",
    currency: str = "CNY",
    lot_size: float = 100.0,
    whitelisted: bool = True,
    settlement_policy: str = "t_plus_1",
    odd_lot_sell_policy: str = "full_sellable_only",
) -> None:
    meta = {
        "whitelisted": whitelisted,
        "settlement_policy": settlement_policy,
        "odd_lot_sell_policy": odd_lot_sell_policy,
    }
    session.add(
        PortfolioInstrument(
            market=market,
            symbol=symbol,
            asset_type=asset_type,
            currency=currency,
            lot_size=lot_size,
            name=f"{symbol} Name",
            metadata_json=json.dumps(meta, sort_keys=True),
            created_at=(AS_OF - timedelta(days=1)).replace(tzinfo=None),
            updated_at=(AS_OF - timedelta(days=1)).replace(tzinfo=None),
        )
    )


def _seed_safety_states(
    session: Session,
    *,
    account_id: int,
    global_mode: str = TradingSafetyState.PAPER_VALIDATION.value,
    global_kill: bool = False,
    account_mode: str = TradingSafetyState.PAPER_VALIDATION.value,
    account_kill: bool = False,
) -> None:
    existing_global = session.execute(
        select(TradingSafetyStateRecord).where(TradingSafetyStateRecord.scope_key == "global")
    ).scalar_one_or_none()
    if existing_global is None:
        session.add(
            TradingSafetyStateRecord(
                scope_key="global",
                updated_at=(AS_OF - timedelta(minutes=1)).replace(tzinfo=None),
                mode=global_mode,
                kill_switch=global_kill,
                version=1,
            )
        )
    else:
        existing_global.mode = global_mode
        existing_global.kill_switch = global_kill
        existing_global.updated_at = (AS_OF - timedelta(minutes=1)).replace(tzinfo=None)

    scope_acc = f"account:{account_id}"
    existing_acc = session.execute(
        select(TradingSafetyStateRecord).where(TradingSafetyStateRecord.scope_key == scope_acc)
    ).scalar_one_or_none()
    if existing_acc is None:
        session.add(
            TradingSafetyStateRecord(
                scope_key=scope_acc,
                updated_at=(AS_OF - timedelta(minutes=1)).replace(tzinfo=None),
                mode=account_mode,
                kill_switch=account_kill,
                version=1,
            )
        )
    else:
        existing_acc.mode = account_mode
        existing_acc.kill_switch = account_kill
        existing_acc.updated_at = (AS_OF - timedelta(minutes=1)).replace(tzinfo=None)


def _seed_consensus_and_evidence(
    session: Session,
    *,
    evidence_hash: str = VALID_HASH,
    market: str = "cn",
    symbol: str = "600519",
    evidence_as_of: datetime = AS_OF_UTC - timedelta(minutes=15),
    quality_status: str = "good",
    run_status: str = "complete",
    run_started_at: datetime = AS_OF_UTC - timedelta(minutes=14),
    run_finished_at: datetime | None = AS_OF_UTC - timedelta(minutes=10),
    opinion_count: int = 3,
    guardrail_state: str = "passed",
    decision_created_at: datetime = AS_OF_UTC - timedelta(minutes=10),
    judge_status: str = "succeeded",
) -> int:
    session.add(
        AnalysisEvidencePackRecord(
            sha256=evidence_hash,
            schema_version="v1",
            subject_market=market,
            subject_symbol=symbol,
            as_of=evidence_as_of,
            canonical_payload=json.dumps({"warnings": []}),
            quality_status=quality_status,
        )
    )
    run = ConsensusRunRecord(
        request_key=f"req-{evidence_hash[:12]}-{run_started_at.timestamp()}",
        evidence_pack_hash=evidence_hash,
        subject_market=market,
        subject_symbol=symbol,
        analysis_mode="event",
        provider_ids_json=json.dumps(["p1", "p2", "p3"]),
        judge_provider_id="judge-1",
        prompt_version="v1",
        required_count=3,
        status=run_status,
        started_at=run_started_at,
        finished_at=run_finished_at,
    )
    session.add(run)
    session.flush()

    labels = ["A", "B", "C"]
    for idx in range(opinion_count):
        session.add(
            ModelOpinionRecord(
                run_id=run.id,
                provider_id=f"prov-{idx}",
                model_name=f"model-{idx}",
                backend_name="mock",
                prompt_version="v1",
                anonymous_label=labels[idx] if idx < 3 else None,
                opinion_json=json.dumps({"stance": "bull"}),
                status="succeeded",
                created_at=run_started_at + timedelta(minutes=1),
            )
        )
    if judge_status is not None:
        session.add(
            ConsensusDecisionRecord(
                run_id=run.id,
                judge_provider_id="judge-1",
                judge_model="judge-model",
                judge_backend="mock",
                prompt_version="v1",
                decision_json=json.dumps({"action": "buy"}),
                guardrail_state=guardrail_state,
                judge_status=judge_status,
                error_code=None if judge_status == "succeeded" else "judge_err",
                created_at=decision_created_at,
            )
        )
    session.flush()
    return run.id


def _seed_proposal_row(
    session: Session,
    proposal: TradeProposal,
    *,
    source: str = "consensus",
    status: str = "new",
    expires_at: datetime = AS_OF + timedelta(minutes=30),
    created_at: datetime = AS_OF - timedelta(minutes=5),
) -> None:
    payload = {
        "proposal_id": proposal.proposal_id,
        "account_id": proposal.account_id,
        "symbol": proposal.symbol,
        "market": proposal.market,
        "side": proposal.side,
        "quantity": proposal.quantity,
        "limit_price": proposal.limit_price,
        "evidence_pack_hash": proposal.evidence_pack_hash,
        "consensus_run_id": proposal.consensus_run_id,
    }
    session.add(
        TradeProposalRecord(
            proposal_id=proposal.proposal_id,
            account_id=proposal.account_id,
            source=source,
            payload_json=json.dumps(payload, sort_keys=True),
            status=status,
            expires_at=expires_at,
            created_at=created_at,
        )
    )


def _seed_fee_profile(
    session: Session,
    *,
    account_id: int,
    effective_date: date = SESSION_DATE,
    active: bool = True,
    currency: str = "CNY",
) -> None:
    raw, vhash = _fee_policy_json(currency=currency)
    session.add(
        PaperFeeProfileRecord(
            account_id=account_id,
            version_hash=vhash,
            effective_date=effective_date,
            policy_json=raw,
            created_at=(AS_OF - timedelta(days=1)).replace(tzinfo=None),
            updated_at=(AS_OF - timedelta(days=1)).replace(tzinfo=None),
            active=active,
        )
    )


def _setup_full_cn_world(db: DatabaseManager) -> tuple[int, TradeProposal]:
    with db.get_session() as session:
        _seed_instrument(session, market="cn", symbol="600519", currency="CNY")
        session.commit()

    _, paper_id = _reconcile_source_and_create_paper(
        db, market="cn", base_currency="CNY", cash_amount=50000.0, symbol="600519", qty=200.0, unit_cost=8.0
    )
    with db.get_session() as session:
        _seed_safety_states(session, account_id=paper_id)
        session.add(PortfolioReconciliationSnapshot(account_id=paper_id, as_of=(AS_OF - timedelta(minutes=1)).replace(tzinfo=None), created_at=(AS_OF - timedelta(seconds=30)).replace(tzinfo=None), broker_snapshot_json="{}", calculated_snapshot_json=json.dumps({"as_of": SESSION_DATE.isoformat(), "cash_by_currency": {"CNY": 50000}, "positions": [{"market":"cn", "symbol":"600519", "currency":"CNY", "quantity":200, "avg_cost":8}]}), differences_json="[]", status="matched"))
        _seed_fee_profile(session, account_id=paper_id, effective_date=SESSION_DATE, active=True, currency="CNY")
        run_id = _seed_consensus_and_evidence(session, market="cn", symbol="600519")
        proposal = TradeProposal(
            proposal_id="prop-cn-1",
            account_id=paper_id,
            symbol="600519",
            market="cn",
            side="buy",
            quantity=100.0,
            limit_price=9.5,
            evidence_pack_hash=VALID_HASH,
            consensus_run_id=run_id,
        )
        _seed_proposal_row(session, proposal)
        # Seed StockDaily to prove TradingContextService never uses it as live quote or limit fallback
        session.add(StockDaily(code="600519", date=PREV_TRADE_DATE, close=9.5, open=9.4, high=9.6, low=9.3))
        session.commit()
    return paper_id, proposal


def _cn_market_events(symbol: str = "600519") -> tuple[PaperMarketEvent, ...]:
    return (
        PaperMarketEvent(
            event_id="evt-old",
            market="cn",
            symbol=symbol,
            timestamp=AS_OF - timedelta(seconds=120),
            bid=9.40,
            ask=9.42,
        ),
        PaperMarketEvent(
            event_id="evt-now",
            market="cn",
            symbol=symbol,
            timestamp=AS_OF - timedelta(seconds=10),
            bid=9.49,
            ask=9.51,
        ),
    )


def test_build_context_happy_path_cn_buy_and_sell_offline_readonly(isolated_db, monkeypatch):
    def _forbid_network(*args, **kwargs):
        raise AssertionError("network socket access forbidden")

    monkeypatch.setattr(socket, "socket", _forbid_network)

    paper_id, buy_proposal = _setup_full_cn_world(isolated_db)
    svc = TradingContextService(isolated_db)

    with isolated_db.get_session() as s:
        trades_before = s.execute(select(func.count()).select_from(PortfolioTrade)).scalar_one()
        orders_before = s.execute(select(func.count()).select_from(PaperOrderRecord)).scalar_one()

    result = svc.build_context_with_provenance(
        buy_proposal,
        as_of=AS_OF,
        client_order_id="cid-cn-buy-1",
        market_events=_cn_market_events(),
        session_limits=(8.55, 10.45),
    )
    decision = RiskGate().evaluate(buy_proposal, result.context)
    assert decision.allowed is True, decision.reasons
    assert result.context.fx_rate_to_cny.rate == 1.0
    assert result.field_sources["safety_state"] == "persisted"
    assert result.field_sources["account"] == "persisted"
    assert result.field_sources["instrument"] == "persisted"
    assert result.field_sources["fee_profile"] == "persisted"
    assert result.field_sources["consensus_evidence"] == "persisted"
    assert result.field_sources["position"] == "persisted"
    assert result.field_sources["session_calendar"] == "derived_calendar"
    assert result.field_sources["fx_rate_to_cny"] == "identity"
    assert result.field_sources["quote"] == "injected"
    assert result.field_sources["session_price_limits"] == "injected"

    # Also verify SELL proposal using persisted T+1 opening position (200 shares from 2026-08-12)
    sell_proposal = TradeProposal(
        proposal_id="prop-cn-sell-1",
        account_id=paper_id,
        symbol="600519",
        market="cn",
        side="sell",
        quantity=100.0,
        limit_price=9.5,
        evidence_pack_hash=VALID_HASH,
        consensus_run_id=buy_proposal.consensus_run_id,
    )
    with isolated_db.get_session() as s:
        _seed_proposal_row(s, sell_proposal)
        s.commit()

    sell_ctx = svc.build_context(
        sell_proposal,
        as_of=AS_OF,
        client_order_id="cid-cn-sell-1",
        market_events=_cn_market_events(),
        session_limits=(8.55, 10.45),
    )
    sell_decision = RiskGate().evaluate(sell_proposal, sell_ctx)
    assert sell_decision.allowed is True, sell_decision.reasons

    with isolated_db.get_session() as s:
        assert s.execute(select(func.count()).select_from(PortfolioTrade)).scalar_one() == trades_before
        assert s.execute(select(func.count()).select_from(PaperOrderRecord)).scalar_one() == orders_before


def test_build_context_hk_cross_currency_reads_persisted_fx_and_no_limit_needed(isolated_db):
    with isolated_db.get_session() as session:
        _seed_instrument(
            session,
            market="hk",
            symbol="00700",
            currency="HKD",
            lot_size=100.0,
            whitelisted=True,
            settlement_policy="t_plus_1",
            odd_lot_sell_policy="lot_only",
        )
        session.commit()

    _, paper_id = _reconcile_source_and_create_paper(
        isolated_db, market="hk", base_currency="HKD", cash_amount=50000.0, symbol="00700", qty=200.0, unit_cost=9.0
    )
    with isolated_db.get_session() as session:
        _seed_safety_states(session, account_id=paper_id)
        session.add(PortfolioReconciliationSnapshot(account_id=paper_id, as_of=(AS_OF - timedelta(minutes=1)).replace(tzinfo=None), created_at=(AS_OF - timedelta(seconds=30)).replace(tzinfo=None), broker_snapshot_json="{}", calculated_snapshot_json=json.dumps({"as_of": SESSION_DATE.isoformat(), "cash_by_currency": {"HKD": 50000}, "positions": [{"market":"hk", "symbol":"00700", "currency":"HKD", "quantity":200, "avg_cost":9}]}), differences_json="[]", status="matched"))
        _seed_fee_profile(session, account_id=paper_id, effective_date=SESSION_DATE, active=True, currency="HKD")
        session.add(
            PortfolioFxRate(
                from_currency="HKD",
                to_currency="CNY",
                rate_date=SESSION_DATE,
                rate=0.92,
                source="pboc",
                updated_at=(AS_OF - timedelta(minutes=1)).replace(tzinfo=None),
                is_stale=False,
            )
        )
        run_id = _seed_consensus_and_evidence(session, market="hk", symbol="00700")
        proposal = TradeProposal(
            proposal_id="prop-hk-1",
            account_id=paper_id,
            symbol="00700",
            market="hk",
            side="buy",
            quantity=100.0,
            limit_price=9.5,
            evidence_pack_hash=VALID_HASH,
            consensus_run_id=run_id,
        )
        _seed_proposal_row(session, proposal)
        session.commit()

    result = TradingContextService(isolated_db).build_context_with_provenance(
        proposal,
        as_of=AS_OF,
        client_order_id="cid-hk-1",
        market_events=(
            PaperMarketEvent(
                event_id="evt-hk-1",
                market="hk",
                symbol="00700",
                timestamp=AS_OF - timedelta(seconds=5),
                bid=9.49,
                ask=9.51,
            ),
        ),
    )
    decision = RiskGate().evaluate(proposal, result.context)
    assert decision.allowed is True, decision.reasons
    assert result.field_sources["fx_rate_to_cny"] == "persisted"
    assert result.context.fx_rate_to_cny.rate == pytest.approx(0.92)
    assert result.context.session.price_limit_enabled is False


def test_session_reuse_inside_portfolio_write_session_sees_uncommitted_writes(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    svc = TradingContextService(isolated_db)
    repo = PortfolioRepository(isolated_db)

    with repo.portfolio_write_session() as session:
        # Uncommitted order intent inserted in active BEGIN IMMEDIATE transaction
        uncommitted_prop = TradeProposal(
            proposal_id="prop-prev-uncommitted",
            account_id=paper_id,
            symbol="600519",
            market="cn",
            side="buy",
            quantity=100.0,
            limit_price=9.0,
            evidence_pack_hash=VALID_HASH,
            consensus_run_id=proposal.consensus_run_id,
        )
        _seed_proposal_row(session, uncommitted_prop, status="submitted", created_at=AS_OF - timedelta(minutes=10))
        session.add(
            OrderIntentRecord(
                intent_id="intent-uncommitted-1",
                proposal_id=uncommitted_prop.proposal_id,
                client_order_id="cid-uncommitted-1",
                payload_json=json.dumps({"market": "cn", "symbol": "600519", "side": "buy", "quantity": 100.0}),
                risk_decision_hash="b" * 64,
                worst_case_cny_notional=905.0,
                created_at=AS_OF - timedelta(minutes=10),
            )
        )
        session.flush()

        ctx = svc.build_context(
            proposal,
            as_of=AS_OF,
            session=session,
            client_order_id="cid-new",
            market_events=_cn_market_events(),
            session_limits=(8.55, 10.45),
        )
        decision = RiskGate().evaluate(proposal, ctx)
        assert not decision.allowed
        assert RiskReasonCode.ORDER_COOLDOWN_ACTIVE.value in {r.code for r in decision.reasons}
        assert ctx.daily_usage.order_count == 1
        assert ctx.daily_usage.cny_notional_used == pytest.approx(905.0)


@pytest.mark.parametrize(
    "scenario,expected_code",
    [
        ("missing_global_safety", RiskReasonCode.MISSING_GLOBAL_SAFETY_STATE),
        ("missing_quote", RiskReasonCode.MISSING_QUOTE),
        ("missing_cn_session_limits", RiskReasonCode.MISSING_OR_INVALID_SESSION_METADATA),
        ("missing_fee_profile", RiskReasonCode.MISSING_OR_INVALID_FEE_PROFILE),
        ("inactive_fee_profile", RiskReasonCode.INACTIVE_FEE_PROFILE),
        ("missing_instrument_policy", RiskReasonCode.MISSING_OR_INVALID_LOT_POLICY),
        ("missing_evidence", RiskReasonCode.MISSING_CONSENSUS_EVIDENCE),
        ("insufficient_opinions", RiskReasonCode.CONSENSUS_INCOMPLETE),
        ("blocked_guardrail", RiskReasonCode.CONSENSUS_BLOCKED),
        ("blocking_reconciliation", RiskReasonCode.ACCOUNT_RECONCILIATION_BLOCKING),
    ],
)
def test_missing_or_incomplete_records_fail_closed(isolated_db, scenario, expected_code):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    events = _cn_market_events()
    limits = (8.55, 10.45)

    with isolated_db.get_session() as session:
        if scenario == "missing_global_safety":
            session.query(TradingSafetyStateRecord).filter_by(scope_key="global").delete()
        elif scenario == "missing_quote":
            events = ()
        elif scenario == "missing_cn_session_limits":
            limits = None
        elif scenario == "missing_fee_profile":
            session.query(PaperFeeProfileRecord).delete()
        elif scenario == "inactive_fee_profile":
            row = session.execute(select(PaperFeeProfileRecord)).scalar_one()
            row.active = False
            row.updated_at = (AS_OF - timedelta(seconds=10)).replace(tzinfo=None)
        elif scenario == "missing_instrument_policy":
            inst = session.execute(select(PortfolioInstrument)).scalar_one()
            inst.metadata_json = "{}"
            inst.updated_at = (AS_OF - timedelta(seconds=10)).replace(tzinfo=None)
        elif scenario == "missing_evidence":
            session.query(ConsensusDecisionRecord).delete()
            session.query(ModelOpinionRecord).delete()
            session.query(ConsensusRunRecord).delete()
            session.query(AnalysisEvidencePackRecord).delete()
        elif scenario == "insufficient_opinions":
            op = session.execute(select(ModelOpinionRecord).limit(1)).scalar_one()
            session.delete(op)
        elif scenario == "blocked_guardrail":
            dec = session.execute(select(ConsensusDecisionRecord)).scalar_one()
            dec.guardrail_state = "blocked"
        elif scenario == "blocking_reconciliation":
            session.add(
                PortfolioReconciliationSnapshot(
                    account_id=paper_id,
                    as_of=AS_OF.replace(tzinfo=None) - timedelta(minutes=1),
                    created_at=AS_OF.replace(tzinfo=None) - timedelta(seconds=30),
                    broker_snapshot_json="{}",
                    calculated_snapshot_json="{}",
                    differences_json="[]",
                    status="blocking",
                )
            )
        session.commit()

    ctx = TradingContextService(isolated_db).build_context(
        proposal,
        as_of=AS_OF,
        client_order_id="cid-fail-closed",
        market_events=events,
        session_limits=limits,
    )
    decision = RiskGate().evaluate(proposal, ctx)
    assert decision.allowed is False
    assert expected_code.value in {r.code for r in decision.reasons}


def test_missing_hkd_fx_fails_closed_even_when_inverse_exists(isolated_db):
    with isolated_db.get_session() as session:
        _seed_instrument(
            session,
            market="hk",
            symbol="00700",
            currency="HKD",
            lot_size=100.0,
            whitelisted=True,
            settlement_policy="same_day",
            odd_lot_sell_policy="lot_only",
        )
        session.commit()

    _, paper_id = _reconcile_source_and_create_paper(
        isolated_db, market="hk", base_currency="HKD", cash_amount=50000.0, symbol="00700", qty=0.0, unit_cost=0.0
    )
    with isolated_db.get_session() as session:
        _seed_safety_states(session, account_id=paper_id)
        _seed_fee_profile(session, account_id=paper_id, effective_date=SESSION_DATE, active=True, currency="HKD")
        # Only inverse CNY->HKD exists, no HKD->CNY row: must fail closed!
        session.add(
            PortfolioFxRate(
                from_currency="CNY",
                to_currency="HKD",
                rate_date=SESSION_DATE,
                rate=1.08,
                source="pboc",
                updated_at=(AS_OF - timedelta(minutes=1)).replace(tzinfo=None),
                is_stale=False,
            )
        )
        run_id = _seed_consensus_and_evidence(session, market="hk", symbol="00700")
        proposal = TradeProposal(
            proposal_id="prop-hk-no-fx",
            account_id=paper_id,
            symbol="00700",
            market="hk",
            side="buy",
            quantity=100.0,
            limit_price=9.5,
            evidence_pack_hash=VALID_HASH,
            consensus_run_id=run_id,
        )
        _seed_proposal_row(session, proposal)
        session.commit()

    ctx = TradingContextService(isolated_db).build_context(
        proposal,
        as_of=AS_OF,
        client_order_id="cid-hk-no-fx",
        market_events=(
            PaperMarketEvent(
                event_id="evt-hk-1", market="hk", symbol="00700", timestamp=AS_OF - timedelta(seconds=5), bid=9.49, ask=9.51
            ),
        ),
    )
    decision = RiskGate().evaluate(proposal, ctx)
    assert not decision.allowed
    assert RiskReasonCode.MISSING_OR_INVALID_FX_RATE.value in {r.code for r in decision.reasons}


def test_anti_lookahead_excludes_future_records_from_as_of(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    svc = TradingContextService(isolated_db)

    # 1) Future fee profile + future market event + future trade + future same-day fill + future order
    with isolated_db.get_session() as session:
        session.query(PaperFeeProfileRecord).delete()
        _seed_fee_profile(session, account_id=paper_id, effective_date=SESSION_DATE + timedelta(days=1), active=True)

        # Future day trade that adds cash/shares must not exist at AS_OF
        session.add(
            PortfolioTrade(
                account_id=paper_id,
                symbol="600519",
                market="cn",
                currency="CNY",
                side="buy",
                quantity=300.0,
                price=9.0,
                fee=5.0,
                tax=0.0,
                trade_date=SESSION_DATE + timedelta(days=1),
            )
        )
        # Future order submitted AFTER AS_OF must NOT leak into daily usage or cooldown at AS_OF
        fp = TradeProposal(
            proposal_id="prop-future-order",
            account_id=paper_id,
            symbol="600519",
            market="cn",
            side="buy",
            quantity=100.0,
            limit_price=9.0,
            evidence_pack_hash=VALID_HASH,
            consensus_run_id=proposal.consensus_run_id,
        )
        _seed_proposal_row(session, fp, status="submitted", created_at=AS_OF + timedelta(minutes=10))
        session.add(
            OrderIntentRecord(
                intent_id="intent-future-1",
                proposal_id=fp.proposal_id,
                client_order_id="cid-future-1",
                payload_json=json.dumps({"market": "cn", "symbol": "600519", "side": "buy", "quantity": 100.0}),
                risk_decision_hash="c" * 64,
                worst_case_cny_notional=905.0,
                created_at=AS_OF + timedelta(minutes=10),
            )
        )
        session.flush()
        session.add(
            PaperOrderRecord(
                order_id="ord-future-1",
                client_order_id="cid-future-1",
                intent_id="intent-future-1",
                status="submitted",
                submitted_at=AS_OF + timedelta(minutes=10),
                expires_at=AS_OF + timedelta(minutes=40),
                created_at=AS_OF + timedelta(minutes=10),
            )
        )
        session.commit()

    future_only_events = (
        PaperMarketEvent(
            event_id="evt-future-only",
            market="cn",
            symbol="600519",
            timestamp=AS_OF + timedelta(seconds=15),
            bid=9.49,
            ask=9.51,
        ),
    )
    ctx = svc.build_context(
        proposal,
        as_of=AS_OF,
        client_order_id="cid-antifuture",
        market_events=future_only_events,
        session_limits=(8.55, 10.45),
    )
    decision = RiskGate().evaluate(proposal, ctx)
    codes = {r.code for r in decision.reasons}
    assert not decision.allowed
    assert RiskReasonCode.MISSING_OR_INVALID_FEE_PROFILE.value in codes
    assert RiskReasonCode.MISSING_QUOTE.value in codes
    assert ctx.daily_usage.order_count == 0
    assert ctx.daily_usage.cny_notional_used == 0.0
    assert ctx.recent_orders == ()
    assert sum(lot.quantity for lot in ctx.position.lots) == pytest.approx(200.0)


def test_anti_lookahead_catches_future_evidence_and_future_consensus(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        ev = session.execute(select(AnalysisEvidencePackRecord)).scalar_one()
        ev.as_of = AS_OF_UTC + timedelta(seconds=30)
        run = session.execute(select(ConsensusRunRecord)).scalar_one()
        run.finished_at = AS_OF_UTC + timedelta(seconds=45)
        dec = session.execute(select(ConsensusDecisionRecord)).scalar_one()
        dec.created_at = AS_OF_UTC + timedelta(seconds=45)
        session.commit()

    ctx = TradingContextService(isolated_db).build_context(
        proposal,
        as_of=AS_OF,
        client_order_id="cid-future-ev",
        market_events=_cn_market_events(),
        session_limits=(8.55, 10.45),
    )
    decision = RiskGate().evaluate(proposal, ctx)
    codes = {r.code for r in decision.reasons}
    assert not decision.allowed
    assert RiskReasonCode.FUTURE_EVIDENCE_TIMESTAMP.value in codes
    assert RiskReasonCode.CONSENSUS_INCOMPLETE.value in codes
    assert RiskReasonCode.CONSENSUS_BLOCKED.value in codes


def test_anti_lookahead_future_hk_fx_excluded_while_older_fx_still_selected(isolated_db):
    with isolated_db.get_session() as session:
        _seed_instrument(
            session,
            market="hk",
            symbol="00700",
            currency="HKD",
            lot_size=100.0,
            whitelisted=True,
            settlement_policy="t_plus_1",
            odd_lot_sell_policy="lot_only",
        )
        session.commit()
    _, paper_id = _reconcile_source_and_create_paper(
        isolated_db, market="hk", base_currency="HKD", cash_amount=50000.0, symbol="00700", qty=0.0, unit_cost=0.0
    )
    with isolated_db.get_session() as session:
        _seed_safety_states(session, account_id=paper_id)
        session.add(PortfolioReconciliationSnapshot(account_id=paper_id, as_of=(AS_OF - timedelta(minutes=1)).replace(tzinfo=None), created_at=(AS_OF - timedelta(seconds=30)).replace(tzinfo=None), broker_snapshot_json="{}", calculated_snapshot_json=json.dumps({"as_of": SESSION_DATE.isoformat(), "cash_by_currency": {"HKD": 50000}, "positions": []}), differences_json="[]", status="matched"))
        _seed_fee_profile(session, account_id=paper_id, effective_date=SESSION_DATE, active=True, currency="HKD")
        session.add(
            PortfolioFxRate(
                from_currency="HKD", to_currency="CNY", rate_date=PREV_TRADE_DATE, rate=0.91, source="pboc", updated_at=(AS_OF - timedelta(minutes=1)).replace(tzinfo=None), is_stale=False
            )
        )
        session.add(
            PortfolioFxRate(
                from_currency="HKD", to_currency="CNY", rate_date=SESSION_DATE + timedelta(days=1), rate=0.99, source="pboc", updated_at=(AS_OF + timedelta(days=1)).replace(tzinfo=None), is_stale=False
            )
        )
        run_id = _seed_consensus_and_evidence(session, market="hk", symbol="00700")
        proposal = TradeProposal(
            proposal_id="prop-hk-fx-pit",
            account_id=paper_id,
            symbol="00700",
            market="hk",
            side="buy",
            quantity=100.0,
            limit_price=9.5,
            evidence_pack_hash=VALID_HASH,
            consensus_run_id=run_id,
        )
        _seed_proposal_row(session, proposal)
        session.commit()

    ctx = TradingContextService(isolated_db).build_context(
        proposal,
        as_of=AS_OF,
        client_order_id="cid-hk-fx-pit",
        market_events=(
            PaperMarketEvent(
                event_id="evt-hk", market="hk", symbol="00700", timestamp=AS_OF - timedelta(seconds=5), bid=9.49, ask=9.51
            ),
        ),
    )
    assert ctx.fx_rate_to_cny.rate == pytest.approx(0.91)
    assert ctx.fx_rate_to_cny.rate_date == PREV_TRADE_DATE
    assert RiskGate().evaluate(proposal, ctx).allowed is True


def test_same_day_future_paper_fill_excluded_from_replay(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        # Insert a trade + PaperOrderRecord + PaperFillRecord timestamped AFTER AS_OF on same SESSION_DATE
        fp = TradeProposal(
            proposal_id="prop-sameday-future-fill",
            account_id=paper_id,
            symbol="600519",
            market="cn",
            side="sell",
            quantity=100.0,
            limit_price=9.5,
            evidence_pack_hash=VALID_HASH,
            consensus_run_id=proposal.consensus_run_id,
        )
        _seed_proposal_row(session, fp, status="submitted", created_at=AS_OF + timedelta(minutes=20))
        session.add(
            OrderIntentRecord(
                intent_id="intent-sdf-1",
                proposal_id=fp.proposal_id,
                client_order_id="cid-sdf-1",
                payload_json=json.dumps({"market": "cn", "symbol": "600519", "side": "sell", "quantity": 100.0}),
                risk_decision_hash="d" * 64,
                worst_case_cny_notional=955.0,
                created_at=AS_OF + timedelta(minutes=20),
            )
        )
        session.flush()
        session.add(
            PaperOrderRecord(
                order_id="ord-sdf-1",
                client_order_id="cid-sdf-1",
                intent_id="intent-sdf-1",
                status="filled",
                submitted_at=AS_OF + timedelta(minutes=20),
                expires_at=AS_OF + timedelta(minutes=50),
                created_at=AS_OF + timedelta(minutes=20),
            )
        )
        trade = PortfolioTrade(
            account_id=paper_id,
            symbol="600519",
            market="cn",
            currency="CNY",
            side="sell",
            quantity=100.0,
            price=9.5,
            fee=5.0,
            tax=0.5,
            trade_date=SESSION_DATE,
        )
        session.add(trade)
        session.flush()
        session.add(
            PaperFillRecord(
                fill_id="fill-sdf-1",
                order_id="ord-sdf-1",
                quote_event_id="evt-future",
                quantity=100.0,
                price=9.5,
                fees=5.0,
                taxes=0.5,
                ledger_trade_id=trade.id,
                created_at=AS_OF + timedelta(minutes=21),
            )
        )
        session.commit()

    res = TradingContextService(isolated_db).build_context_with_provenance(
        proposal,
        as_of=AS_OF,
        client_order_id="cid-now",
        market_events=_cn_market_events(),
        session_limits=(8.55, 10.45),
    )
    assert dict(res.context.account.cash_by_currency)["CNY"] == pytest.approx(50000.0)
    assert sum(lot.quantity for lot in res.context.position.lots) == pytest.approx(200.0)
    assert res.daily_execution_stats.filled_trade_count == 0


def test_daily_limits_rejected_not_counted_cancelled_counted_and_eod_stats_separate(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        # 1) Pre-submit rejected proposal (NO OrderIntentRecord): MUST NOT consume daily limits
        rej_prop = TradeProposal(
            proposal_id="prop-rejected-presubmit",
            account_id=paper_id,
            symbol="600519",
            market="cn",
            side="buy",
            quantity=100.0,
            limit_price=9.5,
            evidence_pack_hash=VALID_HASH,
            consensus_run_id=proposal.consensus_run_id,
        )
        _seed_proposal_row(session, rej_prop, status="rejected", created_at=AS_OF - timedelta(minutes=45))

        # 2) Submitted then cancelled buy order 40 min ago (cooldown elapsed, NOT refunded in daily usage!)
        can_prop = TradeProposal(
            proposal_id="prop-cancelled-buy",
            account_id=paper_id,
            symbol="600519",
            market="cn",
            side="buy",
            quantity=100.0,
            limit_price=9.5,
            evidence_pack_hash=VALID_HASH,
            consensus_run_id=proposal.consensus_run_id,
        )
        _seed_proposal_row(session, can_prop, status="submitted", created_at=AS_OF - timedelta(minutes=40))
        session.add(
            OrderIntentRecord(
                intent_id="intent-cancelled-1",
                proposal_id=can_prop.proposal_id,
                client_order_id="cid-cancelled-1",
                payload_json=json.dumps({"market": "cn", "symbol": "600519", "side": "buy", "quantity": 100.0}),
                risk_decision_hash="e" * 64,
                worst_case_cny_notional=955.0,
                created_at=AS_OF - timedelta(minutes=40),
            )
        )
        session.flush()
        session.add(
            PaperOrderRecord(
                order_id="ord-cancelled-1",
                client_order_id="cid-cancelled-1",
                intent_id="intent-cancelled-1",
                status="cancelled",
                submitted_at=AS_OF - timedelta(minutes=40),
                expires_at=AS_OF + timedelta(minutes=20),
                created_at=AS_OF - timedelta(minutes=40),
                updated_at=AS_OF - timedelta(minutes=39),
            )
        )

        # 3) Active pending SELL order reserving 100 of 200 opening shares
        sell_open_prop = TradeProposal(
            proposal_id="prop-open-sell",
            account_id=paper_id,
            symbol="600519",
            market="cn",
            side="sell",
            quantity=100.0,
            limit_price=9.5,
            evidence_pack_hash=VALID_HASH,
            consensus_run_id=proposal.consensus_run_id,
        )
        _seed_proposal_row(session, sell_open_prop, status="submitted", created_at=AS_OF - timedelta(minutes=35))
        session.add(
            OrderIntentRecord(
                intent_id="intent-open-sell-1",
                proposal_id=sell_open_prop.proposal_id,
                client_order_id="cid-open-sell-1",
                payload_json=json.dumps({"market": "cn", "symbol": "600519", "side": "sell", "quantity": 100.0}),
                risk_decision_hash="f" * 64,
                worst_case_cny_notional=955.0,
                created_at=AS_OF - timedelta(minutes=35),
            )
        )
        session.flush()
        session.add(
            PaperOrderRecord(
                order_id="ord-open-sell-1",
                updated_at=AS_OF - timedelta(minutes=35),
                client_order_id="cid-open-sell-1",
                intent_id="intent-open-sell-1",
                status="submitted",
                submitted_at=AS_OF - timedelta(minutes=35),
                expires_at=AS_OF + timedelta(minutes=20),
                created_at=AS_OF - timedelta(minutes=35),
            )
        )
        session.commit()

    res = TradingContextService(isolated_db).build_context_with_provenance(
        proposal,
        as_of=AS_OF,
        client_order_id="cid-check-limits",
        market_events=_cn_market_events(),
        session_limits=(8.55, 10.45),
    )
    assert res.context.daily_usage.order_count == 2  # cancelled + open_sell; pre-submit reject NOT counted
    assert res.context.daily_usage.cny_notional_used == pytest.approx(1910.0)
    assert res.context.position.pending_sell_quantity == pytest.approx(100.0)
    assert res.daily_execution_stats.submitted_order_count == 2
    assert res.daily_execution_stats.cancelled_or_expired_order_count == 1
    assert res.daily_execution_stats.filled_trade_count == 0
    assert RiskGate().evaluate(proposal, res.context).allowed is True


def test_freshness_thresholds_and_proposal_ttl_enforced(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    # 1) Stale quote per strict max_quote_age_seconds=5.0 (latest event is 10s old)
    strict_svc = TradingContextService(isolated_db, max_quote_age_seconds=5.0, max_evidence_age_seconds=60.0)
    ctx = strict_svc.build_context(
        proposal,
        as_of=AS_OF,
        client_order_id="cid-stale",
        market_events=_cn_market_events(),
        session_limits=(8.55, 10.45),
    )
    decision = RiskGate().evaluate(proposal, ctx)
    codes = {r.code for r in decision.reasons}
    assert not decision.allowed
    assert RiskReasonCode.STALE_QUOTE.value in codes
    # 15m old evidence > 60s max_evidence_age_seconds -> PROPOSAL_EXPIRED
    assert RiskReasonCode.PROPOSAL_EXPIRED.value in codes


def test_duplicate_proposal_id_and_client_order_id_blocked(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        session.add(
            OrderIntentRecord(
                intent_id="intent-dup-1",
                proposal_id=proposal.proposal_id,
                client_order_id="cid-already-used",
                payload_json=json.dumps({"market": "cn", "symbol": "600519", "side": "buy", "quantity": 100.0}),
                risk_decision_hash="1" * 64,
                worst_case_cny_notional=955.0,
                created_at=AS_OF - timedelta(minutes=35),
            )
        )
        session.commit()

    ctx = TradingContextService(isolated_db).build_context(
        proposal,
        as_of=AS_OF,
        client_order_id="cid-already-used",
        market_events=_cn_market_events(),
        session_limits=(8.55, 10.45),
    )
    decision = RiskGate().evaluate(proposal, ctx)
    codes = {r.code for r in decision.reasons}
    assert not decision.allowed
    assert RiskReasonCode.DUPLICATE_PROPOSAL_ID.value in codes
    assert RiskReasonCode.DUPLICATE_CLIENT_ORDER_ID.value in codes


def test_owned_session_reads_one_sqlite_snapshot_during_concurrent_commit(isolated_db, monkeypatch):
    from sqlalchemy import text, update
    with isolated_db._engine.connect() as conn:
        assert conn.exec_driver_sql('PRAGMA journal_mode=WAL').scalar_one().lower() == 'wal'
    _, proposal = _setup_full_cn_world(isolated_db)
    svc = TradingContextService(isolated_db)
    original = svc._load_instrument
    committed = []
    def commit_between_reads(session, market, symbol):
        with isolated_db._engine.begin() as writer:
            writer.execute(update(TradingSafetyStateRecord).where(TradingSafetyStateRecord.scope_key == 'global').values(kill_switch=True))
            metadata = json.dumps({'whitelisted': False, 'settlement_policy': 't_plus_1', 'odd_lot_sell_policy': 'full_sellable_only'})
            writer.execute(update(PortfolioInstrument).where(PortfolioInstrument.market == market, PortfolioInstrument.symbol == symbol).values(metadata_json=metadata))
        committed.append(True)
        return original(session, market, symbol)
    monkeypatch.setattr(svc, '_load_instrument', commit_between_reads)
    ctx = svc.build_context(proposal, as_of=AS_OF, client_order_id='snapshot-test',
        market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    assert committed == [True]
    assert ctx.global_kill_switch is False
    assert ctx.instrument.whitelisted is True
    with isolated_db._engine.connect() as conn:
        assert conn.execute(select(TradingSafetyStateRecord.kill_switch).where(TradingSafetyStateRecord.scope_key == 'global')).scalar_one() is True


def test_prior_day_source_reconciliation_is_not_same_day_paper_reconciliation(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        session.query(PortfolioReconciliationSnapshot).filter_by(account_id=paper_id).delete()
        session.commit()
    ctx = TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF,
        market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    assert ctx.account.reconciliation_status == 'missing'
    assert not RiskGate().evaluate(proposal, ctx).allowed


def test_same_day_cloned_opening_uses_its_recorded_baseline(isolated_db):
    from dataclasses import replace
    from src.storage import PaperAccountLinkRecord

    _, template = _setup_full_cn_world(isolated_db)
    _, paper_id = _reconcile_source_and_create_paper(
        isolated_db, market="cn", base_currency="CNY", cash_amount=5000.0,
        symbol="600519", qty=200.0, snapshot_date=SESSION_DATE,
    )
    opened_at = (AS_OF - timedelta(minutes=1)).replace(tzinfo=None)
    with isolated_db.get_session() as session:
        link = session.scalar(select(PaperAccountLinkRecord).where(
            PaperAccountLinkRecord.paper_account_id == paper_id,
        ))
        baseline = session.scalar(select(PortfolioReconciliationSnapshot).where(
            PortfolioReconciliationSnapshot.account_id == paper_id,
        ))
        link.created_at = baseline.created_at = opened_at
        session.commit()

    proposal = replace(template, account_id=paper_id)
    context = TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF)
    assert context.account.reconciliation_status == "matched"
    assert dict(context.account.cash_by_currency) == {"CNY": 5000.0}


def test_same_day_reconciliation_stale_after_ledger_change_fails_closed(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        session.add(PortfolioCashLedger(account_id=paper_id, event_date=SESSION_DATE,
            direction='out', amount=100, currency='CNY', created_at=(AS_OF - timedelta(seconds=10)).replace(tzinfo=None)))
        session.commit()
    ctx = TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF,
        client_order_id='stale-recon', market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    assert not RiskGate().evaluate(proposal, ctx).allowed


def test_caller_transaction_remains_uncommitted(isolated_db):
    from sqlalchemy import select
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    session = isolated_db.get_session()
    try:
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        row = session.execute(select(TradingSafetyStateRecord).where(TradingSafetyStateRecord.scope_key == 'global')).scalar_one()
        row.kill_switch = True
        row.updated_at = (AS_OF - timedelta(seconds=10)).replace(tzinfo=None)
        session.flush()
        ctx = TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF, session=session,
            market_events=_cn_market_events(), session_limits=(8.55, 10.45))
        assert ctx.global_kill_switch is True
        session.rollback()
    finally:
        session.close()
    with isolated_db.get_session() as check:
        assert check.execute(select(TradingSafetyStateRecord.kill_switch).where(TradingSafetyStateRecord.scope_key == 'global')).scalar_one() is False


def test_future_same_day_cash_does_not_reach_as_of_snapshot(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        session.add(PortfolioCashLedger(account_id=paper_id, event_date=SESSION_DATE,
            direction='in', amount=100000, currency='CNY', created_at=(AS_OF + timedelta(hours=1)).replace(tzinfo=None)))
        session.commit()
    ctx = TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF,
        client_order_id='future-cash', market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    assert dict(ctx.account.cash_by_currency)['CNY'] == 50000


def test_caller_without_active_sqlite_transaction_is_rejected(isolated_db):
    _, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        with pytest.raises(ValueError, match='active SQLite transaction'):
            TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF, session=session,
                market_events=_cn_market_events(), session_limits=(8.55, 10.45))


def test_backfill_visibility_before_and_after_recording(isolated_db):
    from datetime import datetime as dt
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        session.add(PortfolioCashLedger(account_id=paper_id, event_date=PREV_TRADE_DATE,
            direction='in', amount=30, currency='CNY', created_at=(AS_OF - timedelta(minutes=1)).replace(tzinfo=None)))
        session.commit()
    svc = TradingContextService(isolated_db)
    earlier = svc.build_context(proposal, as_of=AS_OF - timedelta(minutes=2), market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    later = svc.build_context(proposal, as_of=AS_OF, market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    assert dict(earlier.account.cash_by_currency)['CNY'] == 50000
    assert dict(later.account.cash_by_currency)['CNY'] == 50030


def test_same_day_date_only_event_blocks_even_if_already_recorded(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        session.add(PortfolioCashLedger(account_id=paper_id, event_date=SESSION_DATE, direction='in',
            amount=1, currency='CNY', created_at=(AS_OF - timedelta(minutes=1)).replace(tzinfo=None)))
        session.commit()
    ctx = TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF, market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    assert not RiskGate().evaluate(proposal, ctx).allowed


def test_future_kill_switch_change_does_not_appear_safe_in_history(isolated_db):
    _, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        row = session.execute(select(TradingSafetyStateRecord).where(TradingSafetyStateRecord.scope_key == 'global')).scalar_one()
        row.kill_switch = False
        row.updated_at = (AS_OF + timedelta(minutes=1)).replace(tzinfo=None)
        session.commit()
    ctx = TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF, market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    assert ctx.global_kill_switch is None
    assert not RiskGate().evaluate(proposal, ctx).allowed


def test_reversal_recorded_after_as_of_is_not_applied(isolated_db):
    from src.storage import PortfolioEventReversal
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        row = session.execute(select(PortfolioOpeningCashBalance).where(PortfolioOpeningCashBalance.account_id == paper_id)).scalar_one()
        session.add(PortfolioEventReversal(account_id=paper_id, event_type='opening_cash', event_id=row.id,
            reason='synthetic', created_at=(AS_OF + timedelta(minutes=1)).replace(tzinfo=None)))
        session.commit()
    ctx = TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF, market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    assert dict(ctx.account.cash_by_currency)['CNY'] == 50000


@pytest.mark.parametrize('model,field', [(PortfolioInstrument, 'instrument'), (PaperFeeProfileRecord, 'fee_profile')])
def test_future_mutable_policy_cannot_authorize_history(isolated_db, model, field):
    _, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        row = session.execute(select(model)).scalar_one()
        row.updated_at = (AS_OF + timedelta(minutes=1)).replace(tzinfo=None)
        session.commit()
    result = TradingContextService(isolated_db).build_context_with_provenance(proposal, as_of=AS_OF,
        market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    assert not RiskGate().evaluate(proposal, result.context).allowed
    assert result.field_sources[field] in ('historical_metadata_unavailable', 'historical_fee_unavailable')


@pytest.mark.parametrize('kind', ['trade', 'corporate', 'opening_position', 'opening_cash'])
def test_same_day_unknown_effective_time_never_authorizes(isolated_db, kind):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    stamp = (AS_OF - timedelta(minutes=1)).replace(tzinfo=None)
    with isolated_db.get_session() as session:
        if kind == 'trade':
            row = PortfolioTrade(account_id=paper_id, symbol='600519', market='cn', currency='CNY',
                trade_date=SESSION_DATE, side='buy', quantity=1, price=9, fee=0, tax=0, created_at=stamp)
        elif kind == 'corporate':
            row = PortfolioCorporateAction(account_id=paper_id, symbol='600519', market='cn', currency='CNY',
                effective_date=SESSION_DATE, action_type='cash_dividend', cash_dividend_per_share=0.1, created_at=stamp)
        elif kind == 'opening_position':
            row = PortfolioOpeningPosition(account_id=paper_id, market='cn', symbol='600519',
                effective_date=SESSION_DATE, quantity=1, unit_cost=9, created_at=stamp)
        else:
            row = PortfolioOpeningCashBalance(account_id=paper_id, currency='CNY', effective_date=SESSION_DATE,
                amount=1, created_at=stamp)
        session.add(row)
        session.commit()
    ctx = TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF,
        market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    assert not RiskGate().evaluate(proposal, ctx).allowed


def test_reversal_is_visible_only_after_recorded(isolated_db):
    from src.storage import PortfolioEventReversal
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        row = session.execute(select(PortfolioOpeningCashBalance).where(PortfolioOpeningCashBalance.account_id == paper_id)).scalar_one()
        session.add(PortfolioEventReversal(account_id=paper_id, event_type='opening_cash', event_id=row.id,
            reason='synthetic', created_at=(AS_OF - timedelta(minutes=1)).replace(tzinfo=None)))
        session.commit()
    svc = TradingContextService(isolated_db)
    before = svc.build_context(proposal, as_of=AS_OF - timedelta(minutes=2), market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    after = svc.build_context(proposal, as_of=AS_OF, market_events=_cn_market_events(), session_limits=(8.55, 10.45))
    assert dict(before.account.cash_by_currency)['CNY'] == 50000
    assert dict(after.account.cash_by_currency).get('CNY', 0) == 0
    assert not RiskGate().evaluate(proposal, after).allowed


def test_future_cancellation_preserves_reservation_and_marks_history_unknown(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    sell = TradeProposal(proposal_id='sell-future-status', account_id=paper_id, symbol='600519', market='cn', side='sell', quantity=100, limit_price=9.5, evidence_pack_hash=VALID_HASH, consensus_run_id=proposal.consensus_run_id)
    with isolated_db.get_session() as session:
        _seed_proposal_row(session, sell, status='submitted', created_at=AS_OF - timedelta(minutes=40))
        session.add(OrderIntentRecord(intent_id='i-historical', proposal_id=sell.proposal_id, client_order_id='c-historical', payload_json=json.dumps({'market':'cn','symbol':'600519','side':'sell','quantity':100}), risk_decision_hash='a'*64, worst_case_cny_notional=955, created_at=AS_OF - timedelta(minutes=40)))
        session.add(PaperOrderRecord(order_id='o-historical', intent_id='i-historical', client_order_id='c-historical', status='cancelled', submitted_at=AS_OF - timedelta(minutes=40), expires_at=AS_OF + timedelta(hours=1), created_at=AS_OF - timedelta(minutes=40), updated_at=AS_OF + timedelta(minutes=1)))
        session.commit()
    result = TradingContextService(isolated_db).build_context_with_provenance(proposal, as_of=AS_OF, market_events=_cn_market_events(), session_limits=(8.55,10.45))
    assert result.context.daily_usage.order_count == 1
    assert result.context.daily_usage.cny_notional_used == 955
    assert result.context.position is None
    assert result.context.recent_orders is None
    assert result.daily_execution_stats.cancelled_or_expired_order_count is None
    assert not RiskGate().evaluate(proposal, result.context).allowed


def test_same_day_date_only_trade_statistic_is_unknown(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        session.add(PortfolioTrade(account_id=paper_id, symbol='600519', market='cn', currency='CNY', side='buy', quantity=1, price=9, fee=0, tax=0, trade_date=SESSION_DATE, created_at=(AS_OF - timedelta(minutes=1)).replace(tzinfo=None)))
        session.commit()
    result = TradingContextService(isolated_db).build_context_with_provenance(proposal, as_of=AS_OF, market_events=_cn_market_events(), session_limits=(8.55,10.45))
    assert result.daily_execution_stats.filled_trade_count is None
    assert result.daily_execution_stats.filled_local_notional is None
    assert not RiskGate().evaluate(proposal, result.context).allowed


def test_future_intent_does_not_reserve_historical_limits(isolated_db):
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    future = TradeProposal(proposal_id='future-intent-proposal', account_id=paper_id, symbol='600519', market='cn', side='buy', quantity=100, limit_price=9.5, evidence_pack_hash=VALID_HASH, consensus_run_id=proposal.consensus_run_id)
    with isolated_db.get_session() as session:
        _seed_proposal_row(session, future, status='submitted', created_at=AS_OF - timedelta(minutes=20))
        session.add(OrderIntentRecord(intent_id='i-future-record', proposal_id=future.proposal_id, client_order_id='c-future-record', payload_json=json.dumps({'market':'cn','symbol':'600519','side':'buy','quantity':100}), risk_decision_hash='a'*64, worst_case_cny_notional=955, created_at=AS_OF + timedelta(minutes=1)))
        session.add(PaperOrderRecord(order_id='o-future-record', intent_id='i-future-record', client_order_id='c-future-record', status='submitted', submitted_at=AS_OF - timedelta(minutes=1), expires_at=AS_OF + timedelta(hours=1), created_at=AS_OF + timedelta(minutes=1), updated_at=AS_OF + timedelta(minutes=1)))
        session.commit()
    ctx = TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF, market_events=_cn_market_events(), session_limits=(8.55,10.45))
    assert ctx.daily_usage.order_count == 0
    assert ctx.daily_usage.cny_notional_used == 0


def test_future_reversal_cannot_erase_date_only_trade_from_unknown_stats(isolated_db):
    from src.storage import PortfolioEventReversal
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        trade = PortfolioTrade(account_id=paper_id, symbol='600519', market='cn', currency='CNY', side='buy', quantity=1, price=9, fee=0, tax=0, trade_date=SESSION_DATE, created_at=(AS_OF - timedelta(minutes=2)).replace(tzinfo=None))
        session.add(trade); session.flush()
        session.add(PortfolioEventReversal(account_id=paper_id, event_type='trade', event_id=trade.id, reason='synthetic', created_at=(AS_OF + timedelta(minutes=2)).replace(tzinfo=None)))
        session.commit()
    result = TradingContextService(isolated_db).build_context_with_provenance(proposal, as_of=AS_OF, market_events=_cn_market_events(), session_limits=(8.55,10.45))
    assert result.daily_execution_stats.filled_trade_count is None
    assert result.daily_execution_stats.filled_local_notional is None
    assert not RiskGate().evaluate(proposal, result.context).allowed


def test_utc_and_china_time_identify_same_session_date(isolated_db):
    _, proposal = _setup_full_cn_world(isolated_db)
    service = TradingContextService(isolated_db)
    boundary = AS_OF.replace(hour=0, minute=30)
    assert boundary.astimezone(timezone.utc).date() == SESSION_DATE - timedelta(days=1)
    local = service.build_context_with_provenance(proposal, as_of=boundary, market_events=_cn_market_events(), session_limits=(8.55,10.45))
    utc = service.build_context_with_provenance(proposal, as_of=boundary.astimezone(timezone.utc), market_events=_cn_market_events(), session_limits=(8.55,10.45))
    assert utc.daily_execution_stats.session_date == local.daily_execution_stats.session_date == SESSION_DATE
    assert utc.context.daily_usage == local.context.daily_usage
    assert utc.context.account == local.context.account
