"""Forward-only MFPI L2 decisions using public Binance spot market data."""
import json
import math
import threading
import time
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from typing import NamedTuple
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

if __package__:
    from .meeting_signal import MINUTE, MODEL_ID, predict
else:
    from meeting_signal import MINUTE, MODEL_ID, predict


HISTORY = 2000
WINDOW_MS = 15_000
MAX_CLOCK_OFFSET_MS = 5000
MAX_CLOCK_RTT_MS = 3000
PRICE_SOURCE = "Binance 现货已收盘 1 分钟 K 线"
PUBLIC_BASES = ("https://data-api.binance.vision", "https://api.binance.com")


class _FeedError(Exception):
    """Carries a displayable reason code without exposing transport errors."""


class _ClockSample(NamedTuple):
    exchange_ms: int
    sent_ms: int
    sent_mono: float

    @classmethod
    def validate(cls, data, sent_ms, received_ms, sent_mono, received_mono):
        exchange_ms = data.get("serverTime") if isinstance(data, dict) else None
        round_trip_ms = (received_mono - sent_mono) * 1000
        # The exchange stamped this request somewhere between send and receive.
        # Bound the entire possible clock-offset interval and reject wall-clock jumps.
        if (type(exchange_ms) is not int or not 0 <= round_trip_ms <= MAX_CLOCK_RTT_MS
                or received_ms < sent_ms or abs(received_ms - sent_ms - round_trip_ms) > 50
                or exchange_ms - received_ms < -MAX_CLOCK_OFFSET_MS
                or exchange_ms - sent_ms > MAX_CLOCK_OFFSET_MS):
            raise _FeedError("clock_mismatch")
        return cls(exchange_ms, sent_ms, sent_mono)


def _retry_delay(header, fallback):
    try:
        seconds = float(header)
    except (ValueError, TypeError):
        try:
            seconds = parsedate_to_datetime(header).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError, AttributeError):
            seconds = fallback
    return max(1, seconds) if math.isfinite(seconds) else fallback


class _PublicMarket:
    """Share Binance's Retry-After across both symbols and public hosts."""

    def __init__(self):
        self.lock = threading.Lock()
        self.retry_until = 0.0

    def read(self, path, query, deadline):
        route = path + ("?" + urlencode(query) if query else "")
        reason = "market_unavailable"
        for base in PUBLIC_BASES:
            with self.lock:
                if time.monotonic() < self.retry_until:
                    raise _FeedError("rate_limited")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _FeedError("late")
            request = Request(base + route, headers={"User-Agent": "EventDesk-MFPI/1",
                                                     "Accept": "application/json",
                                                     "Cache-Control": "no-cache"})
            try:
                requested = time.time_ns() // 1_000_000
                sent_mono = time.monotonic()
                with urlopen(request, timeout=min(3.0, remaining)) as response:
                    payload = response.read(1_000_001)
                    headers = getattr(response, "headers", None)
                if len(payload) > 1_000_000:
                    raise ValueError("Oversized market response")
                data = json.loads(payload)
                if path == "/api/v3/time":
                    if headers and headers.get("Age", "0").strip() != "0":
                        reason = "clock_mismatch"
                        continue
                    try:
                        return _ClockSample.validate(data, requested, time.time_ns() // 1_000_000,
                                                     sent_mono, time.monotonic())
                    except _FeedError:
                        reason = "clock_mismatch"
                        continue
                return data
            except HTTPError as exc:
                try:
                    if exc.code in (418, 429):
                        delay = _retry_delay(exc.headers.get("Retry-After"), 120 if exc.code == 418 else 60)
                        with self.lock:
                            self.retry_until = max(self.retry_until, time.monotonic() + delay)
                        raise _FeedError("rate_limited") from exc
                finally:
                    exc.close()
            except (OSError, ValueError, HTTPException):
                continue
        raise _FeedError(reason)


_public_market = _PublicMarket()


class MfpiSource:
    """One symbol's closed candles and last decision. No credentials or trade interface."""

    def __init__(self, symbol, *, read=None, clock=None, monotonic=time.monotonic):
        if symbol not in ("BTCUSDT", "ETHUSDT"):
            raise ValueError("MFPI L2 supports BTCUSDT and ETHUSDT")
        self.symbol = symbol
        self._read = read or _public_market.read
        self._clock = clock or (lambda: time.time_ns() // 1_000_000)
        self._monotonic = monotonic
        self._bars = []
        self._last_result = None
        self._last_deadline = 0.0
        self._lock = threading.Lock()

    def _closed(self, slot, exchange_ms, deadline):
        first = slot - HISTORY * MINUTE
        bars = [row for row in self._bars if first <= row[0] < slot]
        if bars and bars[0][0] != first:
            bars = []
        start = bars[-1][0] + MINUTE if bars else first
        while start < slot:
            if self._monotonic() >= deadline:
                raise _FeedError("late")
            end = min(start + 1000 * MINUTE, slot)
            page = self._read("/api/v3/klines", {"symbol": self.symbol, "interval": "1m",
                              "startTime": start, "endTime": end - 1, "limit": 1000}, deadline)
            if not isinstance(page, list) or len(page) != (end - start) // MINUTE:
                raise _FeedError("missing_bars")
            for index, row in enumerate(page):
                expected = start + index * MINUTE
                if (not isinstance(row, list) or len(row) < 9 or type(row[0]) is not int or type(row[6]) is not int
                        or row[0] != expected or row[6] != expected + MINUTE - 1 or row[6] >= exchange_ms):
                    raise _FeedError("missing_bars")
                try:
                    o, h, low, c, v = map(float, row[1:6])
                except (TypeError, ValueError, OverflowError) as exc:
                    raise _FeedError("missing_bars") from exc
                if (not all(map(math.isfinite, (o, h, low, c, v)))
                        or not 0 < low <= min(o, c) <= max(o, c) <= h or v < 0):
                    raise _FeedError("missing_bars")
                bars.append((expected, o, h, low, c, v))
            start = end
        self._bars = bars
        return bars

    def _empty(self, slot, reason):
        return {"symbol": self.symbol, "decision_ms": slot, "direction": None, "reason": reason,
                "up_score": None, "down_score": None, "period_minutes": 30,
                "price_source": PRICE_SOURCE, "strategy_id": MODEL_ID, "valid_until_ms": slot + WINDOW_MS}

    def fetch(self):
        started = self._clock()
        slot = started // MINUTE * MINUTE
        with self._lock:
            requested = self._clock()
            remaining_ms = slot + WINDOW_MS - requested
            if remaining_ms <= 0 or requested < slot:
                return self._empty(slot, "late")
            if self._last_result and self._last_result["decision_ms"] == slot:
                if requested >= self._last_result["valid_until_ms"] or self._monotonic() >= self._last_deadline:
                    return self._empty(slot, "late")
                return self._last_result.copy()
            sent_mono = self._monotonic()
            deadline = sent_mono + remaining_ms / 1000
            try:
                response = self._read("/api/v3/time", {}, deadline)
                received = self._clock()
                received_mono = self._monotonic()
                if not slot <= received < slot + WINDOW_MS or received_mono >= deadline:
                    raise _FeedError("late")
                sample = response if isinstance(response, _ClockSample) else _ClockSample.validate(
                    response, requested, received, sent_mono, received_mono)
                # Only the observed exchange time can establish that the minute closed.
                if sample.exchange_ms < slot:
                    raise _FeedError("clock_mismatch")
                # Earliest possible expiry assumes the exchange stamped at request start.
                # No network time (including the reply leg) extends the decision window.
                market_remaining_ms = slot + WINDOW_MS - sample.exchange_ms
                valid_until = min(slot + WINDOW_MS, sample.sent_ms + market_remaining_ms)
                deadline = min(deadline, sample.sent_mono + market_remaining_ms / 1000)
                if received >= valid_until or received_mono >= deadline:
                    raise _FeedError("late")
                bars = self._closed(slot, sample.exchange_ms, deadline)
            except _FeedError as exc:
                return self._empty(slot, str(exc))
            except (OSError, ValueError, HTTPException):
                return self._empty(slot, "market_unavailable")
            try:
                decision = predict(bars, slot)
            except (OSError, ValueError, KeyError, ArithmeticError):
                return self._empty(slot, "model_unavailable")
            if not slot <= self._clock() < valid_until or self._monotonic() >= deadline:
                return self._empty(slot, "late")
            result = self._empty(slot, decision["reason"])
            result.update(direction={1: "up", -1: "down", 0: None}[decision["direction"]],
                          up_score=decision["up_score"], down_score=decision["down_score"])
            result["valid_until_ms"] = valid_until
            self._last_result = result
            self._last_deadline = deadline
            return result.copy()
