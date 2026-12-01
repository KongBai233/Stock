"""Pure paper match decision; no network, persistence, or live broker port."""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from src.trading.contracts import PaperOrder, PaperMarketEvent
from src.trading.fee_models import PaperFeePolicy


@dataclass(frozen=True)
class MatchDecision:
    status: str
    reason: str
    quantity: Decimal | None = None
    price: Decimal | None = None
    fees: Decimal | None = None
    taxes: Decimal | None = None


class PaperBroker:
    def simulate(self, order: PaperOrder, event: PaperMarketEvent, fee_profile: PaperFeePolicy | None) -> MatchDecision:
        def wait(reason):
            return MatchDecision(status='wait', reason=reason)
        if not isinstance(order, PaperOrder) or not isinstance(event, PaperMarketEvent):
            return wait('invalid_input')
        if not isinstance(fee_profile, PaperFeePolicy):
            return wait('fee_policy_missing')
        if any(not isinstance(t, datetime) or t.tzinfo is None or t.utcoffset() is None for t in (order.submitted_at, event.timestamp)):
            return wait('timestamp_unknown')
        if event.timestamp <= order.submitted_at:
            return wait('not_after_submission')
        if event.market != order.intent.market or event.symbol != order.intent.symbol:
            return wait('instrument_mismatch')
        if event.bid is None or event.ask is None:
            return wait('bid_or_ask_missing')
        bid, ask = Decimal(str(event.bid)), Decimal(str(event.ask))
        if bid <= 0 or ask <= 0 or bid > ask:
            return wait('invalid_spread')
        side = order.intent.side
        candidate = ask * Decimal('1.0005') if side == 'buy' else bid * Decimal('0.9995')
        rounding = ROUND_CEILING if side == 'buy' else ROUND_FLOOR
        price = (candidate / fee_profile.tick).to_integral_value(rounding=rounding) * fee_profile.tick
        limit_price = Decimal(str(order.intent.limit_price))
        if (side == 'buy' and price > limit_price) or (side == 'sell' and price < limit_price):
            return wait('outside_limit')
        quantity = Decimal(str(order.intent.quantity))
        fees, taxes = fee_profile.costs(quantity, price, side)
        return MatchDecision(status='fill', reason='matched', quantity=quantity, price=price, fees=fees, taxes=taxes)
