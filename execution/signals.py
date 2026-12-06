"""Strategy signals to per-account order plans; validity checks happen here."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from legacy_v05.bridge_core import SUPPORTED_SYMBOLS, TARGET_EXCHANGES

SUPPORTED_PERIODS = frozenset({10, 30})
DIRECTIONS = frozenset({"up", "down"})
CLIENT_ORDER_PREFIX = "ed"
# 2 + 30 hex chars = 32: inside Binance's documented 36-character client id
# limit for its other products and plain [0-9a-z] for any venue's charset.
CLIENT_ORDER_HASH_CHARS = 30


class SignalRejected(ValueError):
    """A signal that must not become an order. `reason` is a stable code."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class Signal:
    strategy_id: str
    strategy_version: str
    symbol: str
    direction: str | None
    decision_ms: int
    valid_until_ms: int
    period_minutes: int
    reason: str = ""

    @property
    def decision_key(self) -> str:
        """Identifies the strategy decision, not the direction.

        A later read of the same slot that flips direction must not open a
        second position, so direction is deliberately excluded.
        """
        return (f"{self.strategy_id}@{self.strategy_version}:{self.symbol}:"
                f"{self.period_minutes}m:{self.decision_ms}")


@dataclass(frozen=True)
class Account:
    exchange: str
    account_id: str
    amount: Any

    @property
    def account_key(self) -> str:
        return f"{self.exchange}:{self.account_id}"

    def validated_amount(self) -> Decimal:
        if self.exchange not in TARGET_EXCHANGES:
            raise ValueError("目标平台必须是 binance 或 hibt。")
        if (not isinstance(self.account_id, str) or not self.account_id.strip()
                or len(self.account_id) > 128 or ":" in self.account_id
                or any(ord(char) < 32 for char in self.account_id)):
            raise ValueError("账户标识无效。")
        try:
            amount = Decimal(str(self.amount))
        except (InvalidOperation, ValueError):
            amount = Decimal("NaN")
        if not amount.is_finite() or amount <= 0:
            raise ValueError("下单金额必须是有限正数。")
        return amount


@dataclass(frozen=True)
class OrderPlan:
    account: Account
    signal: Signal
    amount: Decimal
    client_order_id: str


def client_order_id(account_key: str, decision_key: str) -> str:
    """Deterministic: the same account and decision always map to one id."""
    digest = hashlib.sha256(f"{account_key}\n{decision_key}".encode()).hexdigest()
    return CLIENT_ORDER_PREFIX + digest[:CLIENT_ORDER_HASH_CHARS]


def signal_from_source(payload: Mapping[str, Any], *, strategy_version: str,
                       strategy_id: str | None = None) -> Signal:
    """Map a MfpiSource/SevenFactorSource fetch() result to a Signal.

    SevenFactorSource has no `strategy_id`, so the caller passes one. The
    version is always explicit (e.g. the frozen model's SHA-256 prefix).
    """
    if not isinstance(payload, Mapping):
        raise SignalRejected("malformed", "信号不是对象。")
    strategy = strategy_id or payload.get("strategy_id")
    if not isinstance(strategy, str) or not strategy or not isinstance(strategy_version, str) or not strategy_version:
        raise SignalRejected("malformed", "信号缺少策略标识或版本。")
    for name in ("decision_ms", "valid_until_ms", "period_minutes"):
        if type(payload.get(name)) is not int:
            raise SignalRejected("malformed", f"信号字段 {name} 必须是整数。")
    return Signal(strategy, strategy_version, payload.get("symbol"), payload.get("direction"),
                  payload["decision_ms"], payload["valid_until_ms"], payload["period_minutes"],
                  str(payload.get("reason") or ""))


def check_signal(signal: Signal, now_ms: int, min_remaining_ms: int = 0,
                 max_future_ms: int = 5000) -> None:
    """Raise SignalRejected unless this signal may be submitted at now_ms."""
    if signal.symbol not in SUPPORTED_SYMBOLS:
        raise SignalRejected("unsupported_symbol", "仅支持 BTCUSDT / ETHUSDT。")
    if signal.period_minutes not in SUPPORTED_PERIODS:
        raise SignalRejected("unsupported_period", "仅支持 10 分钟和 30 分钟事件合约。")
    if signal.direction is None:
        raise SignalRejected("no_direction", f"信号无方向（{signal.reason or '无原因'}），不下单。")
    if signal.direction not in DIRECTIONS:
        raise SignalRejected("malformed", "信号方向必须是 up 或 down。")
    if signal.decision_ms <= 0 or signal.valid_until_ms <= signal.decision_ms:
        raise SignalRejected("malformed", "信号决策时刻或有效期无效。")
    if signal.decision_ms > now_ms + max_future_ms:
        raise SignalRejected("future", "信号决策时刻超前本机时间，请检查时钟。")
    if now_ms + min_remaining_ms >= signal.valid_until_ms:
        raise SignalRejected("expired", "信号已过有效期，不下单、不补单。")


@dataclass(frozen=True)
class AccountRejected:
    account: Account
    message: str


def plan_orders(signal: Signal, accounts: list[Account], now_ms: int,
                min_remaining_ms: int = 0) -> list[OrderPlan | AccountRejected]:
    """One entry per account, in input order. A bad account only rejects itself;
    SignalRejected (raised) rejects the whole signal."""
    check_signal(signal, now_ms, min_remaining_ms)
    entries: list[OrderPlan | AccountRejected] = []
    seen = set()
    for account in accounts:
        try:
            amount = account.validated_amount()
        except ValueError as exc:
            entries.append(AccountRejected(account, str(exc)))
            continue
        if account.account_key in seen:
            entries.append(AccountRejected(account, f"账户重复：{account.account_key}"))
            continue
        seen.add(account.account_key)
        entries.append(OrderPlan(account, signal, amount,
                                 client_order_id(account.account_key, signal.decision_key)))
    return entries
