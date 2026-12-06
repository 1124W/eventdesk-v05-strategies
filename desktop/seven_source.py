"""Expose the frozen seven-factor public-data signal to the desktop monitor."""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass

if __package__:
    from . import factor7_source as legacy
else:
    import factor7_source as legacy


PRICE_SOURCE = "HiBT BTC/USDT 官方指数 M5"
MESSAGES = {
    "startup_baseline": "已记录启动时的检查点，等待下一个检查点。",
    "recovery_baseline": "七因子行情与模型已恢复，等待下一检查点。",
    "duplicate_signal": "本检查点已报告候选。",
}


@dataclass(frozen=True)
class _Failure:
    reason: str
    message: str
    http_status: int | None


class SevenFactorSource:
    def __init__(self, session=None, clock=time.time):
        self._session = session
        self._clock = clock
        self._provider = None
        self._startup_slot = self._current_slot()
        self._recovery_slot = None
        self._last_candidate_slot = 0
        self._last_success_slot = 0
        self._last_success_ms = None
        self._error = None

    def _current_slot(self):
        try:
            now = self._clock()
            if isinstance(now, bool) or not math.isfinite(now) or now <= 0:
                return None
            return int(now * 1000) // legacy.BAR_MS * legacy.BAR_MS
        except (TypeError, ValueError, OverflowError):
            return None

    def _result(self, slot, reason, message, *, direction=None, meta=None):
        meta = meta or {}
        probability = meta.get("p_up")
        status = "error" if self._error else "ok" if self._last_success_ms is not None else "waiting"
        severity = {"error": "error", "ok": "ok", "waiting": "info"}[status]
        return {
            "symbol": "BTCUSDT", "decision_ms": slot, "direction": direction,
            "reason": reason, "reason_text": message, "period_minutes": 30,
            "price_source": PRICE_SOURCE, "up_score": probability,
            "down_score": None if probability is None else 1 - probability,
            "regime": meta.get("regime"), "last_success_ms": self._last_success_ms,
            "feed_status": status, "diagnostic_severity": severity, "diagnostic_message": message,
            "http_status": self._error.http_status if self._error else None,
            "valid_until_ms": slot + legacy.WINDOW_END_MS if slot is not None else None,
        }

    def fetch(self):
        try:
            if self._provider is None:
                self._provider = legacy.Factor7Source(session=self._session, clock=self._clock)
            payload = self._provider.fetch()
        except legacy.Factor7SourceError as exc:
            self._error = _Failure(exc.reason, str(exc), exc.http_status)
            return self._result(self._current_slot(), exc.reason, str(exc))

        meta = payload["factor7_meta"]
        slot = meta["slot"]
        if self._startup_slot is None:
            self._startup_slot = slot
        # A timed-out window and a cache hit can both return a valid payload.
        # Only a new, complete inference confirms recovery.
        if meta["closed_bars"] == legacy.LOOKBACK and slot > self._last_success_slot:
            if self._error is not None:
                self._recovery_slot = slot
            self._last_success_slot = slot
            self._last_success_ms = payload["generated_at"]
            self._error = None
        if self._error is not None:
            return self._result(slot, self._error.reason, self._error.message)

        reason = meta["reason_code"]
        direction = meta["direction"]
        if direction:
            if slot <= self._startup_slot:
                reason = "startup_baseline"
            elif slot == self._recovery_slot:
                reason = "recovery_baseline"
            elif slot <= self._last_candidate_slot:
                reason = "duplicate_signal"
            else:
                self._last_candidate_slot = slot
            if reason != "rule_signal":
                direction = None
        return self._result(slot, reason, MESSAGES.get(reason, meta["reason"]),
                            direction=direction, meta=meta)


def _fixture(slot):
    """Deterministic OHLC vector used by the v0.5 frozen-model tests."""
    rng = random.Random(52)
    bars = []
    close = 60_000.0
    for i in range(legacy.LOOKBACK):
        opening = close
        close = opening + rng.uniform(-10, 10) + .35
        bars.append({"time": slot - (legacy.LOOKBACK - i) * legacy.BAR_MS,
                     "open": opening, "high": max(opening, close) + rng.uniform(.1, 5),
                     "low": min(opening, close) - rng.uniform(.1, 5), "close": close})
    return bars


def self_test():
    """Validate the bundled fingerprint and a golden inference without network I/O."""
    slot = 1_796_112_000_000
    source = legacy.Factor7Source()
    result = source._evaluate(_fixture(slot), slot)["result"]
    if (result["reason"] != "rule_signal" or result["direction"] != "up"
            or not math.isclose(result["probability_up"], .5758933646297771,
                                rel_tol=0, abs_tol=1e-12)):
        raise ValueError("七因子冻结模型的离线推理结果不一致。")
    return {"ok": True, "model_sha256": legacy.MODEL_SHA256,
            "model_version": legacy.MODEL_VERSION, "reason": result["reason"],
            "direction": result["direction"], "up_score": result["probability_up"]}
