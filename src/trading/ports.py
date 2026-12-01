"""Future execution interface. No live execution implementation exists here."""
from typing import Protocol
from .contracts import BrokerOrderReceipt, OrderIntent


class ExecutionBroker(Protocol):
    """Query by client_order_id before retrying an ambiguous submission."""
    broker_id: str

    def get_order(self, client_order_id: str) -> BrokerOrderReceipt | None: ...

    def submit_order(self, intent: OrderIntent, *, confirmation_token: str) -> BrokerOrderReceipt: ...

    def cancel_order(self, broker_order_id: str, *, confirmation_token: str) -> BrokerOrderReceipt: ...
