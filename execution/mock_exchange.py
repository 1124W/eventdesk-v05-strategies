"""In-memory event-contract exchange with fault injection, for offline tests.

The mock outlives an OrderExecutor instance, so a test can drop the executor
(a simulated crash) and start a new one against the same exchange state.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import replace
from decimal import Decimal
from typing import Callable

from .adapters import (DuplicateClientOrderId, ExchangeAdapter, ExchangeOrder, OrderRejected,
                       OrderRequest, QueryFailed, SubmitUncertain)

# Fault kinds for inject(). Each is consumed by the next matching call.
TIMEOUT_NOT_RECEIVED = "timeout_not_received"      # submit: nothing created, caller times out
ACCEPTED_RESPONSE_LOST = "accepted_response_lost"  # submit: order created, reply lost
CRASH_AFTER_ACCEPT = "crash_after_accept"          # submit: order created, then the caller process dies
QUERY_TIMEOUT = "query_timeout"                    # query/list: no answer
SUBMIT_FAULTS = frozenset({TIMEOUT_NOT_RECEIVED, ACCEPTED_RESPONSE_LOST, CRASH_AFTER_ACCEPT})


class SimulatedCrash(BaseException):
    """Stands in for the process being killed. BaseException so that no
    `except Exception` in the executor can swallow it, like a real kill."""


class MockExchange(ExchangeAdapter):
    def __init__(self, exchange: str = "binance", clock_ms: Callable[[], int] | None = None,
                 periods: frozenset[int] = frozenset({10, 30})):
        self.exchange = exchange
        self.clock_ms = clock_ms or (lambda: time.time_ns() // 1_000_000)
        self.periods = periods
        self.orders: dict[tuple[str, str], ExchangeOrder] = {}
        self.rejected_accounts: dict[str, str] = {}
        self.submit_calls: list[OrderRequest] = []
        self.query_calls: list[tuple[str, str]] = []
        self._faults: deque[tuple[str, str | None]] = deque()
        self._sequence = 0
        self._lock = threading.Lock()

    # ---- fault injection -------------------------------------------------
    def reject_account(self, account_id: str, code: str = "insufficient_balance") -> None:
        self.rejected_accounts[account_id] = code

    def inject(self, fault: str, account_id: str | None = None) -> None:
        """Queue a one-shot fault for the next call (optionally for one account)."""
        self._faults.append((fault, account_id))

    def _take_fault(self, kinds: frozenset[str] | set[str], account_id: str) -> str | None:
        for index, (fault, target) in enumerate(self._faults):
            if fault in kinds and target in (None, account_id):
                del self._faults[index]
                return fault
        return None

    # ---- venue-side state changes for reconciliation tests ---------------
    def settle(self, account_id: str, client_order_id: str, result: str) -> None:
        key = (account_id, client_order_id)
        self.orders[key] = replace(self.orders[key], status="settled", result=result)

    def cancel(self, account_id: str, client_order_id: str) -> None:
        key = (account_id, client_order_id)
        self.orders[key] = replace(self.orders[key], status="cancelled")

    def place_external(self, request: OrderRequest) -> ExchangeOrder:
        """An order placed outside this ledger (e.g. manually in the app)."""
        return self._create(request)

    def drop(self, account_id: str, client_order_id: str) -> None:
        del self.orders[(account_id, client_order_id)]

    # ---- adapter contract ------------------------------------------------
    def _create(self, request: OrderRequest) -> ExchangeOrder:
        self._sequence += 1
        order = ExchangeOrder(request.account_id, request.client_order_id,
                              f"{self.exchange}-{self._sequence}", request.symbol, request.direction,
                              request.period_minutes, Decimal(request.amount), "open", self.clock_ms())
        self.orders[(request.account_id, request.client_order_id)] = order
        return order

    def submit(self, request: OrderRequest) -> ExchangeOrder:
        with self._lock:
            self.submit_calls.append(request)
            fault = self._take_fault(SUBMIT_FAULTS, request.account_id)
            if fault == TIMEOUT_NOT_RECEIVED:
                raise SubmitUncertain("mock: request timed out before the exchange received it")
            if (request.account_id, request.client_order_id) in self.orders:
                raise DuplicateClientOrderId(request.client_order_id)
            if request.expires_at_ms is not None and self.clock_ms() >= request.expires_at_ms:
                raise OrderRejected("expired")
            if request.account_id in self.rejected_accounts:
                raise OrderRejected(self.rejected_accounts[request.account_id])
            if request.period_minutes not in self.periods:
                raise OrderRejected("unsupported_period")
            order = self._create(request)
            if fault == ACCEPTED_RESPONSE_LOST:
                raise SubmitUncertain("mock: accepted but the response was lost")
            if fault == CRASH_AFTER_ACCEPT:
                raise SimulatedCrash("mock: process killed after the exchange accepted")
            return order

    def query_order(self, account_id: str, client_order_id: str) -> ExchangeOrder | None:
        with self._lock:
            self.query_calls.append((account_id, client_order_id))
            if self._take_fault({QUERY_TIMEOUT}, account_id):
                raise QueryFailed("mock: query timed out")
            return self.orders.get((account_id, client_order_id))

    def list_orders(self, account_id: str, since_ms: int) -> list[ExchangeOrder]:
        with self._lock:
            if self._take_fault({QUERY_TIMEOUT}, account_id):
                raise QueryFailed("mock: list timed out")
            return sorted((order for (owner, _), order in self.orders.items()
                           if owner == account_id and order.created_ms >= since_ms),
                          key=lambda order: (order.created_ms, order.client_order_id))
