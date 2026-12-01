from dataclasses import FrozenInstanceError, fields
from datetime import datetime, timezone
from typing import get_type_hints
import math
import pytest

from src.trading.contracts import (TradeProposal, OrderIntent, TradingSafetyState,
    RiskContext, RiskReason, RiskDecision, PaperMarketEvent, PaperOrder, PaperFill,
    BrokerOrderReceipt)
from src.trading.ports import ExecutionBroker


def proposal(**changes):
    values = dict(proposal_id='p1', account_id=1, symbol='600519', market='cn',
                  side='buy', quantity=100.0, limit_price=9.5,
                  evidence_pack_hash='a' * 64, consensus_run_id=2)
    values.update(changes)
    return TradeProposal(**values)


def intent(**changes):
    values = dict(intent_id='i1', proposal_id='p1', client_order_id='c1',
                  account_id=1, symbol='600519', market='hk', side='sell',
                  quantity=100.0, limit_price=9.5)
    values.update(changes)
    return OrderIntent(**values)


@pytest.mark.parametrize('field,value', [
    ('proposal_id', ''), ('symbol', '  '), ('account_id', 0),
    ('account_id', True), ('consensus_run_id', -1), ('market', 'us'),
    ('side', 'short'), ('quantity', 0), ('quantity', -1),
    ('quantity', float('nan')), ('quantity', float('inf')),
    ('limit_price', float('-inf')), ('limit_price', 0),
    ('limit_price', True), ('evidence_pack_hash', 'a' * 63),
    ('evidence_pack_hash', 'g' * 64),
])
def test_invalid_proposal_rejected(field, value):
    with pytest.raises((ValueError, TypeError)):
        proposal(**{field: value})


@pytest.mark.parametrize('field,value', [('intent_id', ''), ('proposal_id', ''),
    ('client_order_id', ' '), ('account_id', -1), ('market', 'us'),
    ('side', 'hold'), ('quantity', math.nan), ('limit_price', -1)])
def test_invalid_intent_rejected(field, value):
    with pytest.raises((ValueError, TypeError)):
        intent(**{field: value})


def test_fixed_fields_and_enum():
    assert [f.name for f in fields(TradeProposal)] == ['proposal_id','account_id','symbol','market','side','quantity','limit_price','evidence_pack_hash','consensus_run_id']
    assert [f.name for f in fields(OrderIntent)] == ['intent_id','proposal_id','client_order_id','account_id','symbol','market','side','quantity','limit_price']
    assert set(TradingSafetyState.__members__) == {'LIVE_DISABLED', 'PAPER_VALIDATION', 'PAPER_ELIGIBLE', 'LIVE_CONFIRM_ONLY', 'LIVE_LIMITED_AUTO', 'HALTED'}
    assert len(set(s.value for s in TradingSafetyState)) == len(TradingSafetyState.__members__)
    with pytest.raises(ValueError): TradingSafetyState('UNKNOWN')


def test_contracts_are_frozen():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    objects = [proposal(), intent(), RiskContext(as_of=now), RiskReason(code='x', message='x'),
        RiskDecision(allowed=False, reasons=(RiskReason(code='x', message='x'),)),
        PaperMarketEvent(event_id='e', market='cn', symbol='600519', timestamp=now, bid=9, ask=10),
        PaperOrder(order_id='o', intent=intent(), submitted_at=now),
        PaperFill(fill_id='f', order_id='o', event_id='e', quantity=100, price=9, fees=0),
        BrokerOrderReceipt(broker_order_id='b', client_order_id='c', status='pending')]
    for obj in objects:
        with pytest.raises(FrozenInstanceError): setattr(obj, fields(obj)[0].name, None)


def test_broker_is_only_a_protocol():
    assert ExecutionBroker._is_protocol
    assert set(('get_order','submit_order','cancel_order')) <= set(ExecutionBroker.__dict__)
    assert get_type_hints(ExecutionBroker.get_order)['return'] == BrokerOrderReceipt | None
    with pytest.raises(TypeError): ExecutionBroker()

def test_other_contracts_reject_invalid_payloads():
    now = datetime.now(timezone.utc)
    with pytest.raises(ValueError): PaperMarketEvent('', 'cn', 'x', now, 1, 2)
    with pytest.raises(ValueError): PaperMarketEvent('e', 'us', 'x', now, 1, 2)
    with pytest.raises(ValueError): PaperFill('f', 'o', 'e', float('nan'), 1, 0)
    with pytest.raises(ValueError): PaperFill('f', 'o', 'e', 1, 1, -1)
    with pytest.raises((TypeError, ValueError)): RiskDecision(True, [RiskReason('x', 'x')])
    with pytest.raises(ValueError): RiskDecision(True, (RiskReason('x', 'x'),))
    with pytest.raises(ValueError): PaperOrder('', intent(), now)
