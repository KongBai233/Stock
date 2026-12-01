"""Isolated persisted-quote -> paper submission -> fill -> ledger acceptance."""
from datetime import timedelta
from unittest.mock import patch
import hashlib, json
import pytest
from sqlalchemy import select
from tests.test_trading_context_service import (isolated_db, _setup_full_cn_world, AS_OF, SESSION_DATE)
from src.services.order_application_service import OrderApplicationService
from src.storage import PaperFeeProfileRecord, PaperFillRecord, PortfolioTrade, PaperOrderRecord


def _replay_at(db, order_id, at):
    from src.trading.market_replay import MarketReplay
    with patch('src.trading.market_replay._utc_now', return_value=at):
        return MarketReplay(db).run_order(order_id)


def _submit_with_quotes(isolated_db, *, post_ask=9.49, include_followup=True):
    from src.storage import PaperQuoteEventRecord
    from src.trading.market_replay import MarketReplay
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    with isolated_db.get_session() as session:
        fee = session.execute(select(PaperFeeProfileRecord).where(PaperFeeProfileRecord.account_id == paper_id)).scalar_one()
        policy = json.loads(fee.policy_json); policy['tick']='0.01'; policy['currency_places']=2
        fee.policy_json=json.dumps(policy, sort_keys=True, separators=(',', ':'))
        fee.version_hash=hashlib.sha256(fee.policy_json.encode()).hexdigest()
        fee.updated_at=(AS_OF-timedelta(seconds=20)).replace(tzinfo=None)
        quotes = [('before', -10), ('after', 10)] if include_followup else [('before', -10)]
        for name, seconds in quotes:
            session.add(PaperQuoteEventRecord(event_id=name, market='cn', symbol='600519', source='synthetic-test',
                event_at=(AS_OF+timedelta(seconds=seconds)).replace(tzinfo=None),
                available_at=(AS_OF+timedelta(seconds=seconds+1)).replace(tzinfo=None),
                bid=9.48, ask=(9.49 if name == 'before' else post_ask), limit_down=8.55, limit_up=10.45, quality='good'))
        session.commit()
    with patch('src.services.order_application_service._utc_now', return_value=AS_OF):
        result = OrderApplicationService(isolated_db).submit_to_paper(proposal.proposal_id)
    assert result['status'] == 'submitted'
    return paper_id, proposal, result


def test_persisted_quote_to_paper_fill_and_ledger(isolated_db):
    from src.trading.market_replay import MarketReplay
    paper_id, proposal, result = _submit_with_quotes(isolated_db)
    matched = _replay_at(isolated_db, result['order_id'], AS_OF+timedelta(seconds=12))
    assert matched['status'] == 'filled', matched
    with isolated_db.get_session() as session:
        fill = session.execute(select(PaperFillRecord)).scalar_one()
        trade = session.execute(select(PortfolioTrade).where(PortfolioTrade.id == fill.ledger_trade_id)).scalar_one()
        order = session.execute(select(PaperOrderRecord).where(PaperOrderRecord.order_id == result['order_id'])).scalar_one()
        assert fill.quote_event_id == 'after'
        assert fill.effective_at == (AS_OF+timedelta(seconds=10)).replace(tzinfo=None)
        assert fill.created_at == (AS_OF+timedelta(seconds=12)).replace(tzinfo=None)
        assert trade.trade_uid == f'paper:{fill.fill_id}'
        assert trade.account_id == paper_id
        assert order.status == 'filled'




def test_replay_is_idempotent_and_source_account_unchanged(isolated_db):
    from src.storage import PaperAccountLinkRecord, PortfolioOpeningCashBalance, PortfolioOpeningPosition
    from src.trading.market_replay import MarketReplay
    paper_id, _, submitted = _submit_with_quotes(isolated_db)
    with isolated_db.get_session() as session:
        source = session.execute(select(PaperAccountLinkRecord.source_account_id).where(PaperAccountLinkRecord.paper_account_id == paper_id)).scalar_one()
        def source_state():
            return ([(r.currency,r.amount) for r in session.execute(select(PortfolioOpeningCashBalance).where(PortfolioOpeningCashBalance.account_id == source)).scalars()],
                    [(r.symbol,r.quantity,r.unit_cost) for r in session.execute(select(PortfolioOpeningPosition).where(PortfolioOpeningPosition.account_id == source)).scalars()],
                    session.execute(select(PortfolioTrade.id).where(PortfolioTrade.account_id == source)).scalars().all())
        before = source_state()
    replay = MarketReplay(isolated_db)
    first = _replay_at(isolated_db, submitted['order_id'], AS_OF+timedelta(seconds=12))
    second = _replay_at(isolated_db, submitted['order_id'], AS_OF+timedelta(seconds=13))
    assert first == second
    with isolated_db.get_session() as session:
        after = ([(r.currency,r.amount) for r in session.execute(select(PortfolioOpeningCashBalance).where(PortfolioOpeningCashBalance.account_id == source)).scalars()],
                 [(r.symbol,r.quantity,r.unit_cost) for r in session.execute(select(PortfolioOpeningPosition).where(PortfolioOpeningPosition.account_id == source)).scalars()],
                 session.execute(select(PortfolioTrade.id).where(PortfolioTrade.account_id == source)).scalars().all())
        assert before == after
        assert len(session.execute(select(PaperFillRecord)).scalars().all()) == 1
        assert len(session.execute(select(PortfolioTrade).where(PortfolioTrade.account_id == paper_id)).scalars().all()) == 1


def test_late_audit_failure_rolls_back_fill_trade_and_order(isolated_db):
    import pytest
    from sqlalchemy import event
    from src.storage import TradingAuditRecord
    from src.trading.market_replay import MarketReplay
    paper_id, _, submitted = _submit_with_quotes(isolated_db)
    def fail(mapper, connection, target):
        if target.action == 'fill': raise RuntimeError('late fill audit failure')
    event.listen(TradingAuditRecord, 'before_insert', fail)
    try:
        with pytest.raises(RuntimeError, match='late fill audit'):
            _replay_at(isolated_db, submitted['order_id'], AS_OF+timedelta(seconds=12))
    finally:
        event.remove(TradingAuditRecord, 'before_insert', fail)
    with isolated_db.get_session() as session:
        assert session.execute(select(PaperFillRecord)).scalars().all() == []
        assert session.execute(select(PortfolioTrade).where(PortfolioTrade.account_id == paper_id)).scalars().all() == []
        assert session.execute(select(PaperOrderRecord.status).where(PaperOrderRecord.order_id == submitted['order_id'])).scalar_one() == 'submitted'


def test_first_eligible_unmarketable_quote_is_not_skipped(isolated_db):
    from src.storage import PaperQuoteEventRecord
    from src.trading.market_replay import MarketReplay
    _, _, submitted = _submit_with_quotes(isolated_db, post_ask=9.50)
    with isolated_db.get_session() as session:
        session.add(PaperQuoteEventRecord(event_id='later-better', market='cn', symbol='600519', source='synthetic-test',
            event_at=(AS_OF+timedelta(seconds=20)).replace(tzinfo=None), available_at=(AS_OF+timedelta(seconds=21)).replace(tzinfo=None),
            bid=9.47, ask=9.48, limit_down=8.55, limit_up=10.45, quality='good'))
        session.commit()
    result = _replay_at(isolated_db, submitted['order_id'], AS_OF+timedelta(seconds=22))
    assert result == {'status': 'wait', 'reason': 'outside_limit', 'quote_event_id': 'after'}


def test_unavailable_future_quote_is_never_selected(isolated_db):
    from src.trading.market_replay import MarketReplay
    _, _, submitted = _submit_with_quotes(isolated_db)
    result = _replay_at(isolated_db, submitted['order_id'], AS_OF+timedelta(seconds=10))
    assert result == {'status': 'wait', 'reason': 'eligible_quote_missing'}


@pytest.mark.parametrize("age_seconds", [120, 121])
def test_matching_rechecks_persisted_quote_age(isolated_db, age_seconds):
    _, _, submitted = _submit_with_quotes(isolated_db)
    matched = _replay_at(isolated_db, submitted["order_id"], AS_OF + timedelta(seconds=10 + age_seconds))
    if age_seconds == 120:
        assert matched["status"] == "filled"
    else:
        assert matched == {"status": "wait", "reason": "eligible_quote_missing"}


def test_two_connections_only_one_fill(isolated_db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import get_ident
    from sqlalchemy import event
    from src.trading.market_replay import MarketReplay
    _, _, submitted = _submit_with_quotes(isolated_db)
    connections = set()
    def track(connection, record, proxy): connections.add((get_ident(), id(connection)))
    event.listen(isolated_db._engine, 'checkout', track)
    try:
        with patch('src.trading.market_replay._utc_now', return_value=AS_OF+timedelta(seconds=12)):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: MarketReplay(isolated_db).run_order(submitted['order_id']), range(2)))
    finally:
        event.remove(isolated_db._engine, 'checkout', track)
    assert len({t for t, c in connections}) >= 2
    assert len({c for t, c in connections}) >= 2
    assert results[0] == results[1]
    with isolated_db.get_session() as session:
        assert len(session.execute(select(PaperFillRecord)).scalars().all()) == 1


def test_expiry_at_exact_close_prevents_fill(isolated_db):
    from src.trading.market_replay import MarketReplay
    from datetime import timezone
    _, _, submitted = _submit_with_quotes(isolated_db)
    with isolated_db.get_session() as session:
        close = session.execute(select(PaperOrderRecord.expires_at).where(PaperOrderRecord.order_id == submitted['order_id'])).scalar_one()
    result = _replay_at(isolated_db, submitted['order_id'], close.replace(tzinfo=AS_OF.tzinfo))
    assert result['status'] == 'expired'
    with isolated_db.get_session() as session:
        assert session.execute(select(PaperFillRecord)).scalars().all() == []


def test_legacy_fill_has_unknown_effective_time_after_upgrade(tmp_path, monkeypatch):
    import sqlite3
    from sqlalchemy import inspect, text
    from src.config import Config
    from src.storage import DatabaseManager
    path = tmp_path/'old.db'
    conn=sqlite3.connect(path)
    conn.execute('CREATE TABLE paper_fills (id INTEGER PRIMARY KEY, fill_id TEXT NOT NULL UNIQUE, order_id TEXT NOT NULL UNIQUE, quote_event_id TEXT NOT NULL, quantity FLOAT NOT NULL, price FLOAT NOT NULL, fees FLOAT NOT NULL, taxes FLOAT NOT NULL, ledger_trade_id INTEGER NOT NULL UNIQUE, created_at DATETIME NOT NULL)')
    conn.execute("INSERT INTO paper_fills VALUES (1,'legacy','legacy-order','legacy-quote',1,1,0,0,99,'2026-01-01 10:00:00')")
    conn.commit(); conn.close()
    monkeypatch.setenv('DATABASE_PATH', str(path)); monkeypatch.setenv('ENV_FILE', str(tmp_path/'empty.env'))
    DatabaseManager.reset_instance(); Config.reset_instance()
    try:
        db=DatabaseManager.get_instance()
        with db.get_session() as session:
            row=session.execute(select(PaperFillRecord).where(PaperFillRecord.fill_id=='legacy')).scalar_one()
            assert row.effective_at is None
        DatabaseManager.reset_instance(); db=DatabaseManager.get_instance()
        with db.get_session() as session:
            assert session.execute(select(PaperFillRecord.effective_at).where(PaperFillRecord.fill_id=='legacy')).scalar_one() is None
        assert 'paper_quote_events' in inspect(db._engine).get_table_names()
    finally:
        DatabaseManager.reset_instance(); Config.reset_instance()


def test_persisted_fill_is_visible_only_after_effective_and_recorded_time(isolated_db):
    from src.services.trading_context_service import TradingContextService
    paper_id, proposal, submitted = _submit_with_quotes(isolated_db)
    result = _replay_at(isolated_db, submitted['order_id'], AS_OF+timedelta(seconds=12))
    assert result['status'] == 'filled'
    service = TradingContextService(isolated_db)
    before = service.build_context_with_provenance(proposal, as_of=AS_OF+timedelta(seconds=11))
    after = service.build_context_with_provenance(proposal, as_of=AS_OF+timedelta(seconds=13))
    assert dict(before.context.account.cash_by_currency)['CNY'] == 50000
    assert dict(after.context.account.cash_by_currency)['CNY'] == 49044.99
    assert sum(lot.quantity for lot in after.context.position.lots) == 300
    assert after.daily_execution_stats.filled_trade_count == 1


def _context_at(isolated_db, proposal, as_of):
    from src.services.trading_context_service import TradingContextService
    return TradingContextService(isolated_db).build_context_with_provenance(proposal, as_of=as_of)


def _filled_world(isolated_db):
    paper_id, proposal, submitted = _submit_with_quotes(isolated_db)
    result = _replay_at(isolated_db, submitted['order_id'], AS_OF + timedelta(seconds=12))
    assert result['status'] == 'filled'
    return paper_id, proposal


def _insert_paper_fill(isolated_db, paper_id, order_id, *, fill_id, effective_at, created_at,
                       trade_uid=None, ledger_trade_id=None):
    """Insert a paper fill plus its ledger trade; paper fill rows are immutable once written."""
    from src.storage import PaperFillRecord, PortfolioTrade
    with isolated_db.get_session() as session:
        if ledger_trade_id is None:
            trade = PortfolioTrade(
                account_id=paper_id, trade_uid=trade_uid or f'paper:{fill_id}',
                symbol='600519', market='cn', currency='CNY', side='buy',
                quantity=100.0, price=9.5, fee=5.01, tax=0.0,
                trade_date=SESSION_DATE, created_at=created_at)
            session.add(trade)
            session.flush()
            ledger_trade_id = trade.id
        session.add(PaperFillRecord(
            fill_id=fill_id, order_id=order_id, quote_event_id='manual-quote',
            quantity=100.0, price=9.5, fees=5.01, taxes=0.0,
            ledger_trade_id=ledger_trade_id, effective_at=effective_at, created_at=created_at))
        session.commit()


def test_fill_is_hidden_until_it_is_both_effective_and_recorded(isolated_db):
    import pytest
    _, proposal = _filled_world(isolated_db)
    effective_only = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=11))
    recorded = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=13))
    assert dict(effective_only.context.account.cash_by_currency)['CNY'] == 50000
    assert effective_only.daily_execution_stats.filled_trade_count == 0
    assert dict(recorded.context.account.cash_by_currency)['CNY'] == pytest.approx(49044.99)
    assert sum(lot.quantity for lot in recorded.context.position.lots) == 300
    assert recorded.daily_execution_stats.filled_trade_count == 1
    assert recorded.daily_execution_stats.filled_local_notional == pytest.approx(955.01)


def test_fill_not_yet_effective_stays_hidden(isolated_db):
    paper_id, proposal, submitted = _submit_with_quotes(isolated_db)
    _insert_paper_fill(
        isolated_db, paper_id, submitted['order_id'], fill_id='fill-future-effective',
        effective_at=(AS_OF + timedelta(seconds=20)).replace(tzinfo=None),
        created_at=(AS_OF + timedelta(seconds=12)).replace(tzinfo=None))
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=13))
    assert dict(result.context.account.cash_by_currency)['CNY'] == 50000
    assert sum(lot.quantity for lot in result.context.position.lots) == 200
    assert result.daily_execution_stats.filled_trade_count == 0


def test_legacy_fill_without_effective_time_stays_locked(isolated_db):
    paper_id, proposal, submitted = _submit_with_quotes(isolated_db)
    _insert_paper_fill(
        isolated_db, paper_id, submitted['order_id'], fill_id='fill-legacy',
        effective_at=None,
        created_at=(AS_OF + timedelta(seconds=12)).replace(tzinfo=None))
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=13))
    assert dict(result.context.account.cash_by_currency)['CNY'] == 50000
    assert sum(lot.quantity for lot in result.context.position.lots) == 200
    assert result.daily_execution_stats.filled_trade_count is None


def test_fill_with_mismatched_trade_uid_is_not_visible(isolated_db):
    paper_id, proposal, submitted = _submit_with_quotes(isolated_db)
    _insert_paper_fill(
        isolated_db, paper_id, submitted['order_id'], fill_id='fill-mismatch',
        effective_at=(AS_OF + timedelta(seconds=10)).replace(tzinfo=None),
        created_at=(AS_OF + timedelta(seconds=12)).replace(tzinfo=None),
        trade_uid='paper:another-fill')
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=13))
    assert dict(result.context.account.cash_by_currency)['CNY'] == 50000
    assert sum(lot.quantity for lot in result.context.position.lots) == 200
    assert result.daily_execution_stats.filled_trade_count is None


def test_orphan_fill_without_ledger_trade_is_ignored(isolated_db):
    paper_id, proposal, submitted = _submit_with_quotes(isolated_db)
    _insert_paper_fill(
        isolated_db, paper_id, submitted['order_id'], fill_id='fill-orphan',
        effective_at=(AS_OF + timedelta(seconds=10)).replace(tzinfo=None),
        created_at=(AS_OF + timedelta(seconds=12)).replace(tzinfo=None),
        ledger_trade_id=9999)
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=13))
    assert dict(result.context.account.cash_by_currency)['CNY'] == 50000
    assert result.daily_execution_stats.filled_trade_count == 0


def test_reversed_fill_is_not_counted_as_daily_fill(isolated_db):
    from src.storage import PortfolioEventReversal
    paper_id, proposal = _filled_world(isolated_db)
    with isolated_db.get_session() as session:
        fill = session.execute(select(PaperFillRecord)).scalar_one()
        session.add(PortfolioEventReversal(
            account_id=paper_id,
            event_type='trade',
            event_id=fill.ledger_trade_id,
            reason='synthetic',
            created_at=(AS_OF + timedelta(seconds=13)).replace(tzinfo=None),
        ))
        session.commit()
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=14))
    assert result.daily_execution_stats.filled_trade_count == 0


def test_utc_as_of_resolves_the_same_fill_visibility(isolated_db):
    from datetime import timezone
    _, proposal = _filled_world(isolated_db)
    as_of = (AS_OF + timedelta(seconds=13)).astimezone(timezone.utc)
    result = _context_at(isolated_db, proposal, as_of)
    assert dict(result.context.account.cash_by_currency)['CNY'] == 49044.99
    assert result.daily_execution_stats.session_date == SESSION_DATE


# --- Same-day second order after a proven first fill -------------------------------
#
# A paper account's reconciliation snapshot records the ledger state at its own as-of
# point. A paper fill that happens afterwards must not make that snapshot stale: the
# immutable fill receipt is the evidence for the change. These tests pin the behaviour
# that a second same-day order is accepted and matched, and that every unexplained
# change still blocks the account.

SECOND_SYMBOL = '600036'
SECOND_HASH = 'b' * 64


def _seed_second_symbol_proposal(isolated_db, paper_id):
    """Second same-day proposal on another symbol of the same paper account."""
    from tests.test_trading_context_service import (
        _seed_consensus_and_evidence,
        _seed_instrument,
        _seed_proposal_row,
    )
    from src.trading.contracts import TradeProposal
    with isolated_db.get_session() as session:
        _seed_instrument(session, market='cn', symbol=SECOND_SYMBOL, currency='CNY')
        run_id = _seed_consensus_and_evidence(
            session, evidence_hash=SECOND_HASH, market='cn', symbol=SECOND_SYMBOL)
        proposal = TradeProposal(
            proposal_id='prop-cn-2',
            account_id=paper_id,
            symbol=SECOND_SYMBOL,
            market='cn',
            side='buy',
            quantity=100.0,
            limit_price=9.5,
            evidence_pack_hash=SECOND_HASH,
            consensus_run_id=run_id,
        )
        _seed_proposal_row(session, proposal)
        session.commit()
    return proposal


def _seed_second_symbol_quotes(isolated_db):
    from src.storage import PaperQuoteEventRecord
    with isolated_db.get_session() as session:
        for name, offset in (('before2', -10), ('after2', 30)):
            session.add(PaperQuoteEventRecord(
                event_id=name, market='cn', symbol=SECOND_SYMBOL, source='synthetic-test',
                event_at=(AS_OF + timedelta(seconds=offset)).replace(tzinfo=None),
                available_at=(AS_OF + timedelta(seconds=offset + 1)).replace(tzinfo=None),
                bid=9.48, ask=9.49, limit_down=8.55, limit_up=10.45, quality='good'))
        session.commit()


def _create_other_paper_account(isolated_db):
    from src.storage import PortfolioAccount
    with isolated_db.get_session() as session:
        account = PortfolioAccount(
            owner_id='user-1', name='Paper Other', broker='paper',
            market='cn', base_currency='CNY', is_active=True)
        session.add(account)
        session.commit()
        return account.id


def _seed_order_for_account(isolated_db, *, order_id, intent_id, proposal_id, account_id, status):
    """A paper order plus its intent and proposal, owned by one account."""
    from src.storage import OrderIntentRecord, PaperOrderRecord, TradeProposalRecord
    payload = {
        'proposal_id': proposal_id,
        'account_id': account_id,
        'symbol': '600519',
        'market': 'cn',
        'side': 'buy',
        'quantity': 100.0,
        'limit_price': 9.5,
        'evidence_pack_hash': 'a' * 64,
    }
    with isolated_db.get_session() as session:
        session.add(TradeProposalRecord(
            proposal_id=proposal_id, account_id=account_id, source='manual',
            payload_json=json.dumps(payload, sort_keys=True), status='new',
            expires_at=(AS_OF + timedelta(minutes=30)).replace(tzinfo=None),
            created_at=(AS_OF - timedelta(minutes=5)).replace(tzinfo=None)))
        session.add(OrderIntentRecord(
            intent_id=intent_id, proposal_id=proposal_id,
            client_order_id='paper:' + proposal_id,
            payload_json=json.dumps(payload, sort_keys=True), risk_decision_hash='f' * 64,
            worst_case_cny_notional=100.0,
            created_at=(AS_OF - timedelta(minutes=5)).replace(tzinfo=None)))
        session.add(PaperOrderRecord(
            order_id=order_id, client_order_id='paper:' + proposal_id, intent_id=intent_id,
            status=status,
            submitted_at=(AS_OF - timedelta(seconds=5)).replace(tzinfo=None),
            expires_at=(AS_OF + timedelta(minutes=30)).replace(tzinfo=None),
            created_at=(AS_OF - timedelta(seconds=5)).replace(tzinfo=None),
            updated_at=(AS_OF - timedelta(seconds=5)).replace(tzinfo=None)))
        session.commit()


def _add_fill_on_paper_account(isolated_db, paper_id, *, fill_id, order_id,
                               effective_at, created_at):
    """A fill receipt whose ledger trade lands on the paper account."""
    from src.storage import PaperFillRecord, PortfolioTrade
    with isolated_db.get_session() as session:
        trade = PortfolioTrade(
            account_id=paper_id, trade_uid=f'paper:{fill_id}', symbol='600519', market='cn',
            currency='CNY', side='buy', quantity=100.0, price=9.5, fee=5.01, tax=0.0,
            trade_date=SESSION_DATE, created_at=created_at)
        session.add(trade)
        session.flush()
        session.add(PaperFillRecord(
            fill_id=fill_id, order_id=order_id, quote_event_id='manual-quote',
            quantity=100.0, price=9.5, fees=5.01, taxes=0.0,
            ledger_trade_id=trade.id, effective_at=effective_at, created_at=created_at))
        session.commit()


def test_second_same_day_order_is_accepted_after_the_first_fill(isolated_db):
    from src.services.order_application_service import OrderApplicationService
    paper_id, _, submitted1 = _submit_with_quotes(isolated_db)
    first = _replay_at(isolated_db, submitted1['order_id'], AS_OF + timedelta(seconds=12))
    assert first['status'] == 'filled', first
    proposal2 = _seed_second_symbol_proposal(isolated_db, paper_id)
    _seed_second_symbol_quotes(isolated_db)
    with patch('src.services.order_application_service._utc_now',
               return_value=AS_OF + timedelta(seconds=20)):
        result2 = OrderApplicationService(isolated_db).submit_to_paper(proposal2.proposal_id)
    assert result2['status'] == 'submitted', result2
    second = _replay_at(isolated_db, result2['order_id'], AS_OF + timedelta(seconds=32))
    assert second['status'] == 'filled', second
    with isolated_db.get_session() as session:
        assert len(session.execute(select(PaperFillRecord)).scalars().all()) == 2
        assert len(session.execute(
            select(PortfolioTrade).where(PortfolioTrade.account_id == paper_id)).scalars().all()) == 2


def test_pre_submitted_second_order_is_matched_after_the_first_fill(isolated_db):
    from src.services.order_application_service import OrderApplicationService
    paper_id, _, submitted1 = _submit_with_quotes(isolated_db)
    proposal2 = _seed_second_symbol_proposal(isolated_db, paper_id)
    _seed_second_symbol_quotes(isolated_db)
    with patch('src.services.order_application_service._utc_now', return_value=AS_OF):
        result2 = OrderApplicationService(isolated_db).submit_to_paper(proposal2.proposal_id)
    assert result2['status'] == 'submitted', result2
    first = _replay_at(isolated_db, submitted1['order_id'], AS_OF + timedelta(seconds=12))
    assert first['status'] == 'filled', first
    second = _replay_at(isolated_db, result2['order_id'], AS_OF + timedelta(seconds=32))
    assert second['status'] == 'filled', second


def test_fill_receipt_of_another_account_does_not_explain_the_change(isolated_db):
    paper_id, proposal = _filled_world(isolated_db)
    other_id = _create_other_paper_account(isolated_db)
    _seed_order_for_account(isolated_db, order_id='order-foreign', intent_id='intent-foreign',
                             proposal_id='prop-foreign', account_id=other_id, status='filled')
    _add_fill_on_paper_account(
        isolated_db, paper_id, fill_id='fill-foreign', order_id='order-foreign',
        effective_at=(AS_OF + timedelta(seconds=13)).replace(tzinfo=None),
        created_at=(AS_OF + timedelta(seconds=14)).replace(tzinfo=None))
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=15))
    assert result.context.account.reconciliation_status == 'blocking'


def test_fill_receipt_of_an_expired_order_does_not_explain_the_change(isolated_db):
    paper_id, proposal = _filled_world(isolated_db)
    _seed_order_for_account(isolated_db, order_id='order-expired', intent_id='intent-expired',
                             proposal_id='prop-expired', account_id=paper_id, status='expired')
    _add_fill_on_paper_account(
        isolated_db, paper_id, fill_id='fill-expired', order_id='order-expired',
        effective_at=(AS_OF + timedelta(seconds=13)).replace(tzinfo=None),
        created_at=(AS_OF + timedelta(seconds=14)).replace(tzinfo=None))
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=15))
    assert result.context.account.reconciliation_status == 'blocking'


def test_reversal_after_the_baseline_still_blocks(isolated_db):
    from src.storage import PortfolioEventReversal
    paper_id, proposal = _filled_world(isolated_db)
    with isolated_db.get_session() as session:
        fill = session.execute(select(PaperFillRecord)).scalar_one()
        session.add(PortfolioEventReversal(
            account_id=paper_id, event_type='trade', event_id=fill.ledger_trade_id,
            reason='synthetic',
            created_at=(AS_OF + timedelta(seconds=13)).replace(tzinfo=None),
        ))
        session.commit()
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=14))
    assert result.context.account.reconciliation_status == 'blocking'


def test_unexplained_cash_flow_after_the_baseline_still_blocks(isolated_db):
    from src.storage import PortfolioCashLedger
    paper_id, proposal = _filled_world(isolated_db)
    with isolated_db.get_session() as session:
        session.add(PortfolioCashLedger(
            account_id=paper_id, event_date=SESSION_DATE, direction='out', amount=1.0,
            currency='CNY', note='synthetic',
            created_at=(AS_OF + timedelta(seconds=13)).replace(tzinfo=None)))
        session.commit()
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=14))
    assert result.context.account.reconciliation_status == 'blocking'


def test_future_fill_evidence_is_not_an_increment_and_does_not_block(isolated_db):
    paper_id, proposal, submitted = _submit_with_quotes(isolated_db)
    _insert_paper_fill(
        isolated_db, paper_id, submitted['order_id'], fill_id='fill-future-recon',
        effective_at=(AS_OF + timedelta(seconds=20)).replace(tzinfo=None),
        created_at=(AS_OF + timedelta(seconds=12)).replace(tzinfo=None))
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=13))
    assert result.context.account.reconciliation_status == 'matched'


def test_historical_as_of_before_the_fill_stays_reconciled(isolated_db):
    _, proposal = _filled_world(isolated_db)
    before = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=11))
    assert before.context.account.reconciliation_status == 'matched'
    assert dict(before.context.account.cash_by_currency)['CNY'] == 50000


def test_paper_account_cannot_borrow_the_source_account_snapshot(isolated_db):
    from src.storage import PortfolioReconciliationSnapshot
    paper_id, proposal = _filled_world(isolated_db)
    with isolated_db.get_session() as session:
        session.query(PortfolioReconciliationSnapshot).filter(
            PortfolioReconciliationSnapshot.account_id == paper_id).delete()
        session.commit()
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=13))
    assert result.context.account.reconciliation_status != 'matched'


def test_fill_rollback_restores_the_invalidated_position_cache(isolated_db):
    import pytest
    from sqlalchemy import event
    from src.storage import PortfolioPosition, TradingAuditRecord
    paper_id, _, submitted = _submit_with_quotes(isolated_db)
    with isolated_db.get_session() as session:
        session.add(PortfolioPosition(
            account_id=paper_id, cost_method='fifo', symbol='600519', market='cn',
            currency='CNY', quantity=200.0, avg_cost=8.0, total_cost=1600.0, last_price=9.5,
            market_value_base=1900.0, unrealized_pnl_base=300.0, valuation_currency='CNY',
            updated_at=(AS_OF - timedelta(minutes=1)).replace(tzinfo=None)))
        session.commit()

    def fail(mapper, connection, target):
        if target.action == 'fill':
            raise RuntimeError('late fill audit failure')

    event.listen(TradingAuditRecord, 'before_insert', fail)
    try:
        with pytest.raises(RuntimeError, match='late fill audit'):
            _replay_at(isolated_db, submitted['order_id'], AS_OF + timedelta(seconds=12))
    finally:
        event.remove(TradingAuditRecord, 'before_insert', fail)
    with isolated_db.get_session() as session:
        assert session.execute(select(PaperFillRecord)).scalars().all() == []
        assert session.execute(
            select(PortfolioTrade).where(PortfolioTrade.account_id == paper_id)).scalars().all() == []
        cached = session.execute(
            select(PortfolioPosition).where(PortfolioPosition.account_id == paper_id)).scalars().all()
        assert len(cached) == 1
        assert cached[0].quantity == 200.0

# --- receipt evidence: frozen proposal, currency contract and point in time ---


def _seed_evidence_order(isolated_db, *, order_id='order-evidence',
                         intent_id='intent-evidence', proposal_id='prop-evidence',
                         account_id, status='filled', proposal_created_at=None,
                         intent_created_at=None, order_submitted_at=None,
                         order_expires_at=None, proposal_market='cn'):
    """A paper order with its intent and proposal, recorded at the given times."""
    from src.storage import OrderIntentRecord, PaperOrderRecord, TradeProposalRecord
    payload = {
        'proposal_id': proposal_id,
        'account_id': account_id,
        'symbol': '600519',
        'market': proposal_market,
        'side': 'buy',
        'quantity': 100.0,
        'limit_price': 9.5,
        'evidence_pack_hash': 'a' * 64,
    }
    proposal_created = proposal_created_at or (AS_OF - timedelta(minutes=5)).replace(tzinfo=None)
    intent_created = intent_created_at or (AS_OF - timedelta(minutes=5)).replace(tzinfo=None)
    submitted_at = order_submitted_at or (AS_OF - timedelta(seconds=5)).replace(tzinfo=None)
    expires_at = order_expires_at or (AS_OF + timedelta(minutes=30)).replace(tzinfo=None)
    with isolated_db.get_session() as session:
        session.add(TradeProposalRecord(
            proposal_id=proposal_id, account_id=account_id, source='manual',
            payload_json=json.dumps(payload, sort_keys=True), status='new',
            expires_at=expires_at, created_at=proposal_created))
        session.add(OrderIntentRecord(
            intent_id=intent_id, proposal_id=proposal_id,
            client_order_id='paper:' + proposal_id,
            payload_json=json.dumps(payload, sort_keys=True), risk_decision_hash='f' * 64,
            worst_case_cny_notional=100.0, created_at=intent_created))
        session.add(PaperOrderRecord(
            order_id=order_id, client_order_id='paper:' + proposal_id, intent_id=intent_id,
            status=status, submitted_at=submitted_at, expires_at=expires_at,
            created_at=submitted_at, updated_at=submitted_at))
        session.commit()


def _add_evidence_fill(isolated_db, paper_id, *, order_id, fill_id='fill-evidence',
                       effective_at=None, created_at=None, symbol='600519', market='cn',
                       currency='CNY', side='buy', quantity=100.0, price=9.5,
                       fee=5.01, tax=0.0, trade_date=SESSION_DATE):
    """A fill receipt and its ledger trade, with the ledger fields under test."""
    from src.storage import PaperFillRecord, PortfolioTrade
    fill_effective = effective_at or (AS_OF + timedelta(seconds=10)).replace(tzinfo=None)
    fill_created = created_at or (AS_OF + timedelta(seconds=12)).replace(tzinfo=None)
    with isolated_db.get_session() as session:
        trade = PortfolioTrade(
            account_id=paper_id, trade_uid=f'paper:{fill_id}', symbol=symbol,
            market=market, currency=currency, side=side, quantity=quantity,
            price=price, fee=fee, tax=tax, trade_date=trade_date, created_at=fill_created)
        session.add(trade)
        session.flush()
        session.add(PaperFillRecord(
            fill_id=fill_id, order_id=order_id, quote_event_id='manual-quote',
            quantity=quantity, price=price, fees=fee, taxes=tax,
            ledger_trade_id=trade.id, effective_at=fill_effective, created_at=fill_created))
        session.commit()


def _evidence_world(isolated_db, *, order_kwargs=None, fill_kwargs=None):
    """A paper account with one same-day receipt whose evidence is under test."""
    paper_id, proposal = _setup_full_cn_world(isolated_db)
    order_kwargs = dict(order_kwargs or {})
    fill_kwargs = dict(fill_kwargs or {})
    _seed_evidence_order(isolated_db, account_id=paper_id, **order_kwargs)
    _add_evidence_fill(isolated_db, paper_id, order_id='order-evidence', **fill_kwargs)
    return paper_id, proposal


def test_consistent_receipt_still_explains_the_change(isolated_db):
    """The control: a receipt that agrees with the frozen evidence explains the change."""
    _, proposal = _evidence_world(isolated_db)
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=15))
    assert result.context.account.reconciliation_status == 'matched'


def test_ledger_currency_contradicting_the_frozen_proposal_does_not_explain_the_change(isolated_db):
    """The ledger currency must match the currency contract of the frozen market."""
    _, proposal = _evidence_world(isolated_db, fill_kwargs={'currency': 'USD'})
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=15))
    assert result.context.account.reconciliation_status == 'blocking'


def test_ledger_direction_contradicting_the_frozen_proposal_does_not_explain_the_change(isolated_db):
    """The ledger direction must match the frozen proposal side."""
    _, proposal = _evidence_world(isolated_db, fill_kwargs={'side': 'sell'})
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=15))
    assert result.context.account.reconciliation_status == 'blocking'


def test_ledger_symbol_contradicting_the_frozen_proposal_does_not_explain_the_change(isolated_db):
    """The ledger symbol must match the frozen proposal symbol."""
    _, proposal = _evidence_world(isolated_db, fill_kwargs={'symbol': '000001'})
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=15))
    assert result.context.account.reconciliation_status == 'blocking'


def test_ledger_market_contradicting_the_frozen_proposal_does_not_explain_the_change(isolated_db):
    """The ledger market must match the frozen proposal market."""
    _, proposal = _evidence_world(isolated_db, fill_kwargs={'market': 'hk'})
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=15))
    assert result.context.account.reconciliation_status == 'blocking'


def test_future_order_records_cannot_back_a_historical_reconciliation(isolated_db):
    """Records written after the queried time cannot explain an earlier reconciliation."""
    future = (AS_OF + timedelta(hours=1)).replace(tzinfo=None)
    _, proposal = _evidence_world(isolated_db, order_kwargs={
        'proposal_created_at': future,
        'intent_created_at': future,
        'order_submitted_at': future,
    })
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=15))
    assert result.context.account.reconciliation_status == 'blocking'


def test_future_proposal_record_cannot_back_a_historical_reconciliation(isolated_db):
    """A proposal recorded after the queried time cannot authorise the receipt."""
    future = (AS_OF + timedelta(hours=1)).replace(tzinfo=None)
    _, proposal = _evidence_world(isolated_db, order_kwargs={
        'proposal_created_at': future,
    })
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=15))
    assert result.context.account.reconciliation_status == 'blocking'


def test_fill_after_the_order_expiry_cannot_explain_the_change(isolated_db):
    """A receipt that lands after the order expiry is not a valid increment."""
    _, proposal = _evidence_world(isolated_db, order_kwargs={
        'order_expires_at': (AS_OF + timedelta(seconds=5)).replace(tzinfo=None),
    })
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=15))
    assert result.context.account.reconciliation_status == 'blocking'


def test_receipt_in_a_market_without_a_currency_contract_is_not_explained(isolated_db):
    """No currency contract for the market means the receipt cannot be proven.

    The frozen proposal, the intent and the ledger trade all agree on a market that
    the platform has no currency contract for. There is no authoritative currency to
    compare the trade against, so the receipt must stay unproven and the account
    must keep blocking instead of trusting the change.
    """
    _, proposal = _evidence_world(
        isolated_db,
        order_kwargs={'proposal_market': 'us'},
        fill_kwargs={'market': 'us', 'currency': 'USD'})
    result = _context_at(isolated_db, proposal, AS_OF + timedelta(seconds=15))
    assert result.context.account.reconciliation_status == 'blocking'


def test_second_same_day_order_is_refused_when_the_receipt_contradicts_the_frozen_proposal(isolated_db):
    """The real risk entry refuses a new order while the receipt contradicts the evidence."""
    from src.services.order_application_service import OrderApplicationService
    paper_id, _ = _evidence_world(isolated_db, fill_kwargs={'currency': 'USD'})
    proposal2 = _seed_second_symbol_proposal(isolated_db, paper_id)
    _seed_second_symbol_quotes(isolated_db)
    with patch('src.services.order_application_service._utc_now',
               return_value=AS_OF + timedelta(seconds=20)):
        result2 = OrderApplicationService(isolated_db).submit_to_paper(proposal2.proposal_id)
    assert result2['status'] == 'rejected', result2
    assert 'ACCOUNT_RECONCILIATION_BLOCKING' in result2['reason_codes'], result2
