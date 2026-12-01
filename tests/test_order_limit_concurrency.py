"""Concurrent paper admission on independent SQLite connections."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import json
from unittest.mock import patch
import pytest
from sqlalchemy import select, func
from tests.test_trading_context_service import isolated_db, _setup_full_cn_world, _seed_proposal_row, _cn_market_events, AS_OF
from src.services.trading_context_service import TradingContextService
from src.storage import OrderIntentRecord, PaperOrderRecord


@pytest.mark.parametrize('existing_count,existing_notional,blocked_reason', [(1, 1200.0, 'DAILY_NOTIONAL_LIMIT_EXCEEDED'), (2, 10.0, 'DAILY_ORDER_COUNT_EXCEEDED')])
def test_concurrent_proposals_cannot_exceed_remaining_capacity(isolated_db, existing_count, existing_notional, blocked_reason):
    from src.services.order_application_service import OrderApplicationService
    paper_id, buy = _setup_full_cn_world(isolated_db)
    sell = replace(buy, proposal_id='parallel-sell', side='sell')
    with isolated_db.get_session() as session:
        _seed_proposal_row(session, sell)
        for i in range(existing_count):
            old = replace(buy, proposal_id=f'old-{i}', symbol='600000')
            _seed_proposal_row(session, old, status='submitted', created_at=AS_OF-timedelta(hours=2))
            session.add(OrderIntentRecord(intent_id=f'old-i-{i}', proposal_id=old.proposal_id, client_order_id=f'old-c-{i}',
                payload_json=json.dumps({'market':'cn','symbol':'600000','side':'buy','quantity':1}),
                risk_decision_hash='a'*64, worst_case_cny_notional=existing_notional, created_at=AS_OF-timedelta(hours=2)))
            session.flush()
            session.add(PaperOrderRecord(order_id=f'old-o-{i}', intent_id=f'old-i-{i}', client_order_id=f'old-c-{i}',
                status='cancelled', submitted_at=AS_OF-timedelta(hours=2), expires_at=AS_OF+timedelta(hours=1),
                created_at=AS_OF-timedelta(hours=2), updated_at=AS_OF-timedelta(hours=1)))
        session.commit()
    original = TradingContextService.build_context_with_provenance
    def synthetic(self, proposal, **kwargs):
        return original(self, proposal, market_events=_cn_market_events(), session_limits=(8.55,10.45), **kwargs)
    from sqlalchemy import event
    import threading
    checkouts = set()
    def track_connection(connection, record, proxy):
        checkouts.add((threading.get_ident(), id(connection)))
    event.listen(isolated_db._engine, 'checkout', track_connection)
    try:
        with patch('src.services.order_application_service._utc_now', return_value=AS_OF), patch.object(TradingContextService, 'build_context_with_provenance', synthetic):
            service = OrderApplicationService(isolated_db)
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(service.submit_to_paper, (buy.proposal_id, sell.proposal_id)))
    finally:
        event.remove(isolated_db._engine, 'checkout', track_connection)
    assert len({thread for thread, _ in checkouts}) >= 2
    assert len({connection for _, connection in checkouts}) >= 2
    assert sorted(item['status'] for item in results) == ['rejected', 'submitted']
    assert blocked_reason in next(item for item in results if item['status']=='rejected')['reason_codes']
    with isolated_db.get_session() as session:
        assert session.execute(select(func.count()).select_from(OrderIntentRecord)).scalar_one() == existing_count + 1
