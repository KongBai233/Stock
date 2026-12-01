"""Pure simulation expectations; all quotes and fees are synthetic."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal
import pytest
from src.trading.contracts import OrderIntent, PaperOrder, PaperMarketEvent

NOW = datetime(2026, 8, 13, 2, 0, tzinfo=timezone.utc)


def order(side='buy', limit=10.1):
    return PaperOrder(order_id='o', intent=OrderIntent(intent_id='i', proposal_id='p', client_order_id='c', account_id=1, symbol='600519', market='cn', side=side, quantity=100, limit_price=limit), submitted_at=NOW)


def event(ts=NOW+timedelta(seconds=1), bid=9.99, ask=10):
    return PaperMarketEvent(event_id='q', market='cn', symbol='600519', timestamp=ts, bid=bid, ask=ask)


def fee():
    from src.trading.fee_models import PaperFeePolicy
    return PaperFeePolicy(tick=Decimal('0.01'), currency_places=2, commission_rate=Decimal('0.0003'), minimum_commission=Decimal('5'), transfer_rate=Decimal('0'), levy_rate=Decimal('0'), buy_tax_rate=Decimal('0'), sell_tax_rate=Decimal('0.0005'), fixed_fee=Decimal('0'))


def test_full_fill_uses_adverse_slippage_and_tick():
    from src.trading.paper_broker import PaperBroker
    decision = PaperBroker().simulate(order(), event(), fee())
    assert decision.status == 'fill'
    assert decision.price == Decimal('10.01')
    assert decision.quantity == Decimal('100')
    assert decision.fees == Decimal('5.00')


def test_limit_missing_spread_and_old_quote_wait():
    from src.trading.paper_broker import PaperBroker
    broker = PaperBroker()
    assert broker.simulate(order(limit=10), event(), fee()).status == 'wait'
    assert broker.simulate(order(), event(ts=NOW), fee()).status == 'wait'
    assert broker.simulate(order(), event(bid=None), fee()).status == 'wait'
    assert broker.simulate(order(), event(), None).status == 'wait'


def test_sell_slippage_rounds_against_customer_and_never_crosses_limit():
    from src.trading.paper_broker import PaperBroker
    result = PaperBroker().simulate(order(side='sell', limit=9.98), event(), fee())
    assert result.status == 'fill'
    assert result.price == Decimal('9.98')
    assert PaperBroker().simulate(order(side='sell', limit=9.99), event(), fee()).status == 'wait'
