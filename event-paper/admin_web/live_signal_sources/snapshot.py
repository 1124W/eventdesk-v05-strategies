"""Persistent mutually selected strategy execution; no network or credentials here."""
from __future__ import annotations

import math
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

BEIJING = timezone(timedelta(hours=8))
SUPPORTED_SYMBOLS = frozenset({"BTCUSDT", "ETHUSDT"})
ATTEMPT_STATUSES = ("paper", "submitting", "submitted", "failed", "unknown")
ACTIVE_STATUSES = ("paper", "submitting", "submitted", "unknown")
SOURCE_KINDS = frozenset({"hibt", "factor7"})
TARGET_EXCHANGES = frozenset({"binance", "hibt"})
FACTOR7_MODEL_VERSION = "btc-regime-factor-mix-30m-v1"
FACTOR7_MODEL_SHA256 = "be4fb3fb47eb3a5695cfcf757b5f9c724a187c15d55220d4b32afce49cdebafa"


class SnapshotError(ValueError):
    """An untrusted source snapshot did not pass structural checks."""


@dataclass(frozen=True)
class Order:
    source_id: str
    symbol: str
    direction: str
    opened_at: float
    expires_at: float
    duration_seconds: int
    source_status: str
    source_amount: str | None = None
    payout_ratio: str | None = None
    source_result: str | None = None
    source_pnl: str | None = None
    source_kind: str = "hibt"
    model_version: str | None = None
    model_sha256: str | None = None

    @property
    def period_minutes(self) -> float:
        return self.duration_seconds / 60

    @property
    def semantic_key(self) -> str:
        return f"{self.source_kind}:{self.symbol}:{self.direction}:{round(self.opened_at * 1000)}"

    @property
    def ledger_key(self) -> str:
        return f"{self.source_kind}:{self.source_id}"


@dataclass(frozen=True)
class Settings:
    amount: Any = "5"
    mode: str = "paper"
    freshness_seconds: int = 60
    max_daily_orders: int = 20
    symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT")
    max_open_orders: int = 1
    target_exchange: str = "binance"

    def validate(self, enabled: bool = True) -> Decimal:
        if self.mode not in {"paper", "live"}:
            raise ValueError("跟单模式必须是 paper 或 live。")
        if not isinstance(self.target_exchange, str) or self.target_exchange not in TARGET_EXCHANGES:
            raise ValueError("目标平台必须是 binance 或 hibt。")
        if (not self.symbols or not set(self.symbols) <= SUPPORTED_SYMBOLS):
            raise ValueError("仅支持 BTCUSDT / ETHUSDT。")
        for value, label in ((self.freshness_seconds, "新单时效"),
                             (self.max_daily_orders, "每日笔数"),
                             (self.max_open_orders, "同时持仓数")):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{label}必须是正整数。")
        if self.freshness_seconds > 300:
            raise ValueError("新单时效最多为 300 秒。")
        try:
            amount = Decimal(str(self.amount))
        except (InvalidOperation, ValueError):
            amount = Decimal("NaN")
        if not amount.is_finite() or amount <= 0:
            if enabled:
                raise ValueError("跟单金额必须是有限正数。")
            return Decimal("0")
        return amount


def _optional_decimal(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
        return format(number, "f") if number.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def parse_snapshot(payload: dict, now: float, source_kind: str = "hibt") -> tuple[int, list[Order]]:
    if not isinstance(source_kind, str) or source_kind not in SOURCE_KINDS:
        raise SnapshotError("未知策略来源。")
    expected_source, expected_basis = (("executed_dual_ledger", "ledger_exact_v1") if source_kind == "hibt"
                                       else ("factor7_live_signal", "closed_candle_v1"))
    if (not isinstance(payload, dict) or type(payload.get("schema")) is not int
            or payload["schema"] != 1
            or payload.get("source") != expected_source
            or payload.get("time_basis") != expected_basis
            or type(payload.get("generated_at")) is not int
            or payload["generated_at"] <= 0
            or not isinstance(payload.get("orders"), list)):
        raise SnapshotError("执行账本结构不匹配；本次快照未用于跟单。")
    if source_kind == "factor7" and (
            payload.get("model_version") != FACTOR7_MODEL_VERSION
            or payload.get("model_sha256") != FACTOR7_MODEL_SHA256):
        raise SnapshotError("七因子模型版本或校验值不匹配；拒绝此信号快照。")
    generated = payload["generated_at"]
    if generated > int((now + 15) * 1000):
        raise SnapshotError("来源快照时间超前，请检查本机时钟。")
    orders = []
    seen_ids = set()
    for row in payload["orders"]:
        if not isinstance(row, dict):
            raise SnapshotError("执行账本含非对象订单。")
        source_id = row.get("id")
        if (not isinstance(source_id, str) or not source_id.strip()
                or len(source_id) > 256
                or any(ord(char) < 32 for char in source_id)):
            raise SnapshotError("执行账本存在无效订单 ID。")
        if source_id in seen_ids:
            raise SnapshotError("执行账本内出现重复 ID；拒绝整个快照。")
        seen_ids.add(source_id)
        if (not isinstance(row.get("symbol"), str) or row["symbol"] not in SUPPORTED_SYMBOLS
                or not isinstance(row.get("direction"), str) or row["direction"] not in {"up", "down"}
                or not isinstance(row.get("status"), str) or row["status"] not in {"open", "settled"}
                or type(row.get("entryTime")) is not int
                or row["entryTime"] <= 0
                or type(row.get("durationSec")) is not int
                or not 0 < row["durationSec"] <= 86400
                or type(row.get("expireTime")) is not int
                or row["expireTime"] != row["entryTime"] + row["durationSec"] * 1000
                or row["entryTime"] > generated):
            raise SnapshotError("执行账本订单字段不匹配；拒绝整个快照。")
        if source_kind == "factor7" and (not source_id.startswith("F7:")
                or row["symbol"] != "BTCUSDT" or row["durationSec"] != 1800):
            raise SnapshotError("七因子仅接受 F7 前缀的 BTC 30 分钟信号。")
        result = row.get("result")
        orders.append(Order(
            source_id, row["symbol"], "LONG" if row["direction"] == "up" else "SHORT",
            row["entryTime"] / 1000, row["expireTime"] / 1000,
            row["durationSec"], row["status"],
            _optional_decimal(row.get("amount")), _optional_decimal(row.get("rate")),
            result if isinstance(result, str) and result in {"win", "lose", "draw", "tie"} else None,
            _optional_decimal(row.get("pnl")),
            source_kind,
            FACTOR7_MODEL_VERSION if source_kind == "factor7" else None,
            FACTOR7_MODEL_SHA256 if source_kind == "factor7" else None,
        ))
    return generated, sorted(orders, key=lambda order: (order.opened_at, order.source_id))


def _safe_details(value: Any) -> str:
    text = str(value or "")[:400]
    if re.search(r"csrftoken|p20t|authorization|cookie|x-token", text, re.I):
        return "接口返回的信息含登录字段，详情已隐藏。"
    return text


