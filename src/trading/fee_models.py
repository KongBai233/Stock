"""Explicit synthetic or user-provided paper fee and rounding policy."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING


@dataclass(frozen=True)
class PaperFeePolicy:
    tick: Decimal
    currency_places: int
    commission_rate: Decimal
    minimum_commission: Decimal
    transfer_rate: Decimal
    levy_rate: Decimal
    buy_tax_rate: Decimal
    sell_tax_rate: Decimal
    fixed_fee: Decimal

    def __post_init__(self):
        if not isinstance(self.currency_places, int) or isinstance(self.currency_places, bool) or not 0 <= self.currency_places <= 8:
            raise ValueError('currency precision must be between 0 and 8')
        for field in ('tick', 'commission_rate', 'minimum_commission', 'transfer_rate', 'levy_rate', 'buy_tax_rate', 'sell_tax_rate', 'fixed_fee'):
            value = getattr(self, field)
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0 or (field == 'tick' and value == 0):
                raise ValueError(f'invalid {field}')
        quantum = Decimal(1).scaleb(-self.currency_places)
        if self.tick % quantum != 0:
            raise ValueError('tick is incompatible with currency precision')

    @classmethod
    def from_policy_json(cls, policy: dict) -> 'PaperFeePolicy':
        return cls(
            tick=Decimal(str(policy['tick'])), currency_places=policy['currency_places'],
            commission_rate=Decimal(str(policy['commission_rate'])),
            minimum_commission=Decimal(str(policy['min_commission'])),
            transfer_rate=Decimal(str(policy['transfer_fee_rate'])),
            levy_rate=Decimal(str(policy['levy_rate'])),
            buy_tax_rate=Decimal(str(policy['stamp_duty_buy_rate'])),
            sell_tax_rate=Decimal(str(policy['stamp_duty_sell_rate'])),
            fixed_fee=Decimal(str(policy['fixed_fee'])),
        )

    def costs(self, quantity: Decimal, price: Decimal, side: str):
        if side not in ('buy', 'sell'):
            raise ValueError('invalid side')
        gross = quantity * price
        commission = max(gross * self.commission_rate, self.minimum_commission)
        fees = commission + gross * (self.transfer_rate + self.levy_rate) + self.fixed_fee
        taxes = gross * (self.buy_tax_rate if side == 'buy' else self.sell_tax_rate)
        quantum = Decimal(1).scaleb(-self.currency_places)
        return fees.quantize(quantum, rounding=ROUND_CEILING), taxes.quantize(quantum, rounding=ROUND_CEILING)
