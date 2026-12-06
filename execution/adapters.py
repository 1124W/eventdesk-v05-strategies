"""Exchange adapter contract. Real Binance/HiBT adapters are not implemented.

Event-contract trading endpoints for both venues are UNVERIFIED by official
documentation (docs/platform-capabilities.md), so the only implementation is
execution.mock_exchange.MockExchange. Do not add real endpoints here until
the platform documents them.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal

# Exchange-side order status vocabulary every adapter must map into.
EXCHANGE_STATUSES = frozenset({"open", "settled", "cancelled", "rejected"})
RESULTS = frozenset({"win", "lose", "draw"})


class SubmitUncertain(Exception):
    """The request may or may not have reached the exchange (timeout, lost reply)."""


class OrderRejected(Exception):
    """The exchange definitively refused the order; nothing was opened."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


class DuplicateClientOrderId(Exception):
    """The exchange already holds this client order id. Treated as uncertain:
    the executor must query instead of marking the order rejected."""


class QueryFailed(Exception):
    """An order query did not produce an answer; nothing can be concluded."""


@dataclass(frozen=True)
class OrderRequest:
    account_id: str
    client_order_id: str
    symbol: str
    direction: str
    period_minutes: int
    amount: Decimal
    # The signal's validity deadline. A real adapter must not let the venue
    # accept the order after it: cap the request timeout to it and pass it
    # as a server-side expiry if the venue documents one.
    expires_at_ms: int | None = None


@dataclass(frozen=True)
class ExchangeOrder:
    account_id: str
    client_order_id: str
    exchange_order_id: str
    symbol: str
    direction: str
    period_minutes: int
    amount: Decimal
    status: str
    created_ms: int
    result: str | None = None


class ExchangeAdapter(ABC):
    """One adapter per venue. Must never retry a submit on its own."""

    exchange: str

    @abstractmethod
    def submit(self, request: OrderRequest) -> ExchangeOrder:
        """Place exactly one order. Raises OrderRejected, DuplicateClientOrderId
        or SubmitUncertain; any other exception is also treated as uncertain."""

    @abstractmethod
    def query_order(self, account_id: str, client_order_id: str) -> ExchangeOrder | None:
        """Return the order, or None when the exchange definitively has no such
        client order id. Raise QueryFailed when no definitive answer exists."""

    @abstractmethod
    def list_orders(self, account_id: str, since_ms: int) -> list[ExchangeOrder]:
        """All event-contract orders of the account created at or after since_ms.
        Raise QueryFailed when the list may be incomplete."""
