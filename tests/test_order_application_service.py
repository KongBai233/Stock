"""Transactional paper submission behavior using only synthetic SQLite fixtures."""
from unittest.mock import patch
import pytest
from datetime import timedelta
from sqlalchemy import select, func
from tests.test_trading_context_service import isolated_db, _setup_full_cn_world, _cn_market_events, AS_OF
from src.storage import OrderIntentRecord, PaperOrderRecord, TradingAuditRecord
from src.services.trading_context_service import TradingContextService


def test_rejection_missing_quote_is_audited_without_order(isolated_db):
    from src.services.order_application_service import OrderApplicationService
    _, proposal = _setup_full_cn_world(isolated_db)
    with patch('src.services.order_application_service._utc_now', return_value=AS_OF):
        result = OrderApplicationService(isolated_db).submit_to_paper(proposal.proposal_id)
    assert result['status'] == 'rejected'
    assert 'MISSING_QUOTE' in result['reason_codes']
    with isolated_db.get_session() as session:
        assert session.execute(select(func.count()).select_from(OrderIntentRecord)).scalar_one() == 0
        assert session.execute(select(func.count()).select_from(PaperOrderRecord)).scalar_one() == 0
        assert session.execute(select(func.count()).select_from(TradingAuditRecord).where(TradingAuditRecord.action == 'reject')).scalar_one() == 1


@pytest.mark.parametrize("age_seconds", [120, 121])
def test_persisted_quote_age_is_checked_on_preview_and_submission(isolated_db, age_seconds):
    from src.services.order_application_service import OrderApplicationService
    from src.storage import PaperQuoteEventRecord

    _, proposal = _setup_full_cn_world(isolated_db)
    local_now = AS_OF.replace(tzinfo=None)
    with isolated_db.get_session() as session:
        session.add(PaperQuoteEventRecord(
            event_id="freshness-boundary", market="cn", symbol="600519", source="test",
            event_at=local_now - timedelta(seconds=age_seconds), available_at=local_now,
            bid=9.48, ask=9.49, limit_down=8.55, limit_up=10.45, quality="good",
        ))
        session.commit()

    with patch("src.services.order_application_service._utc_now", return_value=AS_OF):
        service = OrderApplicationService(isolated_db)
        preview = service.preview_paper_submission(proposal.proposal_id)
        submit = service.submit_to_paper(proposal.proposal_id)

    assert preview.allowed == (age_seconds == 120), preview.reasons
    assert submit["status"] == ("submitted" if age_seconds == 120 else "rejected"), submit
    if age_seconds == 121:
        assert "STALE_QUOTE" in submit["reason_codes"]


def test_synthetic_success_is_idempotent_and_persisted(isolated_db):
    from src.services.order_application_service import OrderApplicationService
    _, proposal = _setup_full_cn_world(isolated_db)
    original = TradingContextService.build_context_with_provenance
    def synthetic(self, proposal, **kwargs):
        kwargs.setdefault('market_events', _cn_market_events())
        kwargs.setdefault('session_limits', (8.55, 10.45))
        return original(self, proposal, **kwargs)
    with patch('src.services.order_application_service._utc_now', return_value=AS_OF), patch.object(TradingContextService, 'build_context_with_provenance', synthetic):
        service = OrderApplicationService(isolated_db)
        first = service.submit_to_paper(proposal.proposal_id)
        second = service.submit_to_paper(proposal.proposal_id)
    assert first == second
    assert first['status'] == 'submitted'
    with isolated_db.get_session() as session:
        assert session.execute(select(func.count()).select_from(OrderIntentRecord)).scalar_one() == 1
        assert session.execute(select(func.count()).select_from(PaperOrderRecord)).scalar_one() == 1
        assert session.execute(select(func.count()).select_from(TradingAuditRecord).where(TradingAuditRecord.action == 'submit')).scalar_one() == 1


def test_creation_requires_matching_complete_consensus_for_both_sources(isolated_db):
    import pytest
    from dataclasses import replace
    from src.services.order_application_service import OrderApplicationService
    _, proposal = _setup_full_cn_world(isolated_db)
    service = OrderApplicationService(isolated_db)
    with patch('src.services.order_application_service._utc_now', return_value=AS_OF):
        for source in ('manual', 'consensus'):
            item = replace(proposal, proposal_id='created-' + source)
            assert service.create_proposal(item, source=source, expires_at=AS_OF + timedelta(minutes=10)) == item.proposal_id
            with pytest.raises(ValueError):
                service.create_proposal(replace(item, proposal_id='invalid-' + source, consensus_run_id=9999), source=source, expires_at=AS_OF + timedelta(minutes=10))


def test_repository_rejects_unbacked_or_tampered_decision(isolated_db):
    import pytest
    from src.repositories.paper_trading_repo import _append_guarded_submission, _canonical_decision
    from src.trading.contracts import RiskDecision
    from src.trading.risk_gate import RiskGate
    from src.repositories.portfolio_repo import PortfolioRepository
    _, proposal = _setup_full_cn_world(isolated_db)
    repo = PortfolioRepository(isolated_db)
    with repo.portfolio_write_session() as session:
        ctx = TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF, session=session, client_order_id='new', market_events=_cn_market_events(), session_limits=(8.55,10.45))
        decision = RiskGate().evaluate(proposal, ctx)
        assert decision.allowed
        proof = _canonical_decision(proposal, ctx, decision)
        with pytest.raises(ValueError):
            _append_guarded_submission(session, proposal, ctx, decision, proof, 'f'*64, intent_id='fake', client_order_id='fake', order_id='fake', created_at=AS_OF.replace(tzinfo=None), expires_at=(AS_OF+timedelta(hours=1)).replace(tzinfo=None))
        with pytest.raises(ValueError):
            _append_guarded_submission(session, proposal, ctx, RiskDecision(True, ()), proof, 'f'*64, intent_id='fake', client_order_id='fake', order_id='fake', created_at=AS_OF.replace(tzinfo=None), expires_at=(AS_OF+timedelta(hours=1)).replace(tzinfo=None))


def test_late_failure_rolls_back_all_order_writes(isolated_db):
    import pytest
    from sqlalchemy import event
    from src.services.order_application_service import OrderApplicationService
    from src.storage import TradeProposalRecord
    _, proposal = _setup_full_cn_world(isolated_db)
    original = TradingContextService.build_context_with_provenance
    def synthetic(self, proposal, **kwargs):
        return original(self, proposal, market_events=_cn_market_events(), session_limits=(8.55,10.45), **kwargs)
    def fail(mapper, connection, target):
        if target.action == 'submit': raise RuntimeError('late audit failure')
    event.listen(TradingAuditRecord, 'before_insert', fail)
    try:
        with patch('src.services.order_application_service._utc_now', return_value=AS_OF), patch.object(TradingContextService, 'build_context_with_provenance', synthetic), pytest.raises(RuntimeError, match='late audit'):
            OrderApplicationService(isolated_db).submit_to_paper(proposal.proposal_id)
    finally:
        event.remove(TradingAuditRecord, 'before_insert', fail)
    with isolated_db.get_session() as session:
        assert session.execute(select(func.count()).select_from(OrderIntentRecord)).scalar_one() == 0
        assert session.execute(select(func.count()).select_from(PaperOrderRecord)).scalar_one() == 0
        assert session.execute(select(TradeProposalRecord.status).where(TradeProposalRecord.proposal_id==proposal.proposal_id)).scalar_one() == 'new'


def test_preview_does_not_override_transactional_recheck(isolated_db):
    from src.services.order_application_service import OrderApplicationService
    from src.storage import TradingSafetyStateRecord
    _, proposal = _setup_full_cn_world(isolated_db)
    original = TradingContextService.build_context_with_provenance
    def synthetic(self, proposal, **kwargs):
        kwargs.setdefault('market_events', _cn_market_events())
        kwargs.setdefault('session_limits', (8.55, 10.45))
        return original(self, proposal, **kwargs)
    with patch('src.services.order_application_service._utc_now', return_value=AS_OF), patch.object(TradingContextService, 'build_context_with_provenance', synthetic):
        preview = TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF, market_events=_cn_market_events(), session_limits=(8.55,10.45))
        from src.trading.risk_gate import RiskGate
        assert RiskGate().evaluate(proposal, preview).allowed
        with isolated_db.get_session() as session:
            row = session.execute(select(TradingSafetyStateRecord).where(TradingSafetyStateRecord.scope_key=='global')).scalar_one()
            row.kill_switch = True
            row.updated_at = (AS_OF - timedelta(seconds=1)).replace(tzinfo=None)
            session.commit()
        result = OrderApplicationService(isolated_db).submit_to_paper(proposal.proposal_id)
    assert result['status'] == 'rejected'
    assert 'GLOBAL_KILL_SWITCH_ACTIVE' in result['reason_codes']


def test_direct_repository_cannot_forge_context_or_audit(isolated_db):
    import hashlib
    import pytest
    from src.repositories.paper_trading_repo import _append_guarded_submission, _canonical_decision
    from src.trading.risk_gate import RiskGate
    from src.repositories.portfolio_repo import PortfolioRepository
    _, proposal = _setup_full_cn_world(isolated_db)
    with PortfolioRepository(isolated_db).portfolio_write_session() as session:
        # Synthetic context is intentionally only available to this test.
        ctx = TradingContextService(isolated_db).build_context(proposal, as_of=AS_OF, session=session,
            client_order_id='forged', market_events=_cn_market_events(), session_limits=(8.55,10.45))
        decision = RiskGate().evaluate(proposal, ctx)
        assert decision.allowed
        proof = _canonical_decision(proposal, ctx, decision)
        digest = hashlib.sha256(proof.encode('utf-8')).hexdigest()
        with pytest.raises(ValueError):
            _append_guarded_submission(session, proposal, ctx, decision, proof, digest,
                intent_id='forged', client_order_id='forged', order_id='forged',
                created_at=AS_OF.replace(tzinfo=None), expires_at=(AS_OF+timedelta(hours=1)).replace(tzinfo=None))


def test_submitted_audit_binds_context_decision_and_reserved_amount(isolated_db):
    from decimal import Decimal, ROUND_CEILING
    from src.services.order_application_service import OrderApplicationService
    from src.storage import OrderIntentRecord
    import hashlib, json
    _, proposal = _setup_full_cn_world(isolated_db)
    original = TradingContextService.build_context_with_provenance
    def synthetic(self, proposal, **kwargs):
        kwargs.setdefault('market_events', _cn_market_events())
        kwargs.setdefault('session_limits', (8.55,10.45))
        return original(self, proposal, **kwargs)
    with patch('src.services.order_application_service._utc_now', return_value=AS_OF), patch.object(TradingContextService, 'build_context_with_provenance', synthetic):
        result = OrderApplicationService(isolated_db).submit_to_paper(proposal.proposal_id)
    assert result['status'] == 'submitted'
    with isolated_db.get_session() as session:
        audit = session.execute(select(TradingAuditRecord).where(TradingAuditRecord.action=='submit')).scalar_one()
        intent = session.execute(select(OrderIntentRecord)).scalar_one()
        data = json.loads(audit.after_json)
        canonical = json.dumps(data['decision_payload'], sort_keys=True, separators=(',', ':'), allow_nan=False)
        assert hashlib.sha256(canonical.encode()).hexdigest() == intent.risk_decision_hash == data['decision_hash']
        exact = Decimal(data['decision_payload']['decision']['worst_case_cny'])
        assert exact == Decimal('955.00950')
        assert Decimal(str(intent.worst_case_cny_notional)) == Decimal('955.01')
        assert Decimal(str(intent.worst_case_cny_notional)) == exact.quantize(Decimal('0.01'), rounding=ROUND_CEILING)
        assert len(data['decision_payload']['versions']['safety']) == 2
        assert data['decision_payload']['versions']['reconciliation_id'] is not None
        assert data['decision_payload']['versions']['fee_id'] is not None
        assert data['decision_payload']['proposal']['proposal_id'] == proposal.proposal_id
        assert data['decision_payload']['context']['fee_profile']['version_hash']


def test_repository_rejects_price_not_exactly_equal_to_persisted_proposal(isolated_db):
    import hashlib
    from dataclasses import replace
    import pytest
    from src.repositories.paper_trading_repo import _append_guarded_submission, _canonical_decision, _context_versions
    from src.repositories.portfolio_repo import PortfolioRepository
    from src.core.trading_calendar import _session_open_close_for_today
    from src.trading.risk_gate import RiskGate
    _, proposal = _setup_full_cn_world(isolated_db)
    altered = replace(proposal, limit_price=proposal.limit_price + 0.0000000001)
    original = TradingContextService.build_context_with_provenance
    def synthetic(self, proposal, **kwargs):
        kwargs.setdefault('market_events', _cn_market_events()); kwargs.setdefault('session_limits', (8.55, 10.45))
        return original(self, proposal, **kwargs)
    with patch.object(TradingContextService, 'build_context_with_provenance', synthetic):
        with PortfolioRepository(isolated_db).portfolio_write_session() as session:
            ctx = TradingContextService(isolated_db).build_context_with_provenance(altered, as_of=AS_OF, session=session, client_order_id='direct').context
            decision = RiskGate().evaluate(altered, ctx)
            assert decision.allowed
            proof = _canonical_decision(altered, ctx, decision, _context_versions(session, altered, ctx))
            digest = hashlib.sha256(proof.encode()).hexdigest()
            _, close = _session_open_close_for_today(altered.market, AS_OF)
            with pytest.raises(ValueError):
                _append_guarded_submission(session, altered, ctx, decision, proof, digest, intent_id='direct-i', client_order_id='direct', order_id='direct-o', created_at=AS_OF.replace(tzinfo=None), expires_at=close.replace(tzinfo=None))


def test_submit_clock_is_read_only_after_write_lock(isolated_db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from sqlalchemy import event
    from src.services.order_application_service import OrderApplicationService
    _, proposal = _setup_full_cn_world(isolated_db)
    attempted = Event()
    def observe(conn, cursor, statement, parameters, context, executemany):
        if statement.strip().upper() == 'BEGIN IMMEDIATE': attempted.set()
    state = {'time': AS_OF}
    holder = isolated_db.get_session()
    holder.connection().exec_driver_sql('BEGIN IMMEDIATE')
    event.listen(isolated_db._engine, 'before_cursor_execute', observe)
    try:
        with patch('src.services.order_application_service._utc_now', side_effect=lambda: state['time']):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(OrderApplicationService(isolated_db).submit_to_paper, proposal.proposal_id)
                assert attempted.wait(5)
                state['time'] = AS_OF + timedelta(minutes=31)
                holder.commit()
                result = future.result(timeout=10)
        assert result['status'] == 'rejected'
        assert 'PROPOSAL_EXPIRED' in result['reason_codes']
    finally:
        event.remove(isolated_db._engine, 'before_cursor_execute', observe)
        holder.close()


@pytest.mark.parametrize('field,value', [('quantity', 101.0), ('limit_price', 9.5000000001), ('evidence_pack_hash', 'b'*64), ('consensus_run_id', 999)])
def test_repository_rejects_each_changed_persisted_field(isolated_db, field, value):
    from dataclasses import replace
    from src.repositories.paper_trading_repo import _append_guarded_submission
    from src.repositories.portfolio_repo import PortfolioRepository
    _, proposal = _setup_full_cn_world(isolated_db)
    altered = replace(proposal, **{field:value})
    with PortfolioRepository(isolated_db).portfolio_write_session() as session:
        with pytest.raises(ValueError, match='differs from immutable persisted payload'):
            _append_guarded_submission(session, altered, None, None, '', '', intent_id='i', client_order_id='c', order_id='o', created_at=AS_OF.replace(tzinfo=None), expires_at=(AS_OF+timedelta(hours=1)).replace(tzinfo=None))
