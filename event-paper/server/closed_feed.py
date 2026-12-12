"""Warm the trading engine with closed HiBT BTC index minutes independently of settlement."""
import asyncio
import inspect
import json
import logging
import math
import threading
import time

import websockets

from ledger import ENTRY_WINDOW, MINUTE, now_ms
from market import CandleCache, WS_URL


TOPIC = "btc_usdt.indexCandle.M1"


class ClosedIndexFeed:
    def __init__(self):
        self.changed = threading.Condition()
        self.refresh = threading.Event()
        self.closed = {}
        self.forming = None
        self.last_push = 0

    def _trim(self):
        for stamp in sorted(self.closed)[:-128]:
            del self.closed[stamp]

    def disconnect(self):
        with self.changed:
            self.forming = None
            self.last_push = 0
        self.refresh.set()

    def observe(self, row, push_ms):
        opened = int(row[4])
        prices = list(map(float, row[:4]))
        if (len(prices) != 4 or opened % MINUTE or not opened <= push_ms < opened + MINUTE
                or any(not math.isfinite(v) or v <= 0 for v in prices)):
            return
        bar = dict(zip(("open", "high", "low", "close"), prices), time=opened)
        with self.changed:
            if push_ms <= self.last_push:
                return
            previous = self.forming
            if previous is not None and opened != previous["time"]:
                # The verified feed sends a cumulative OHLC update in the last second, then
                # rolls to the next minute. Never infer a final close over a reconnect or a gap.
                if opened == previous["time"] + MINUTE and self.last_push >= opened - 1000:
                    self.closed[previous["time"]] = previous
                    self._trim()
                    self.changed.notify_all()
                else:
                    self.refresh.set()
            self.forming = bar
            self.last_push = push_ms

    def seed(self, cache):
        boundary = now_ms() // MINUTE * MINUTE
        snapshot = cache.get("BTCUSDT", "M1", 96, start=boundary - MINUTE)
        if snapshot["stale"] or snapshot["fetched_at"] < boundary:
            return
        with self.changed:
            for row in snapshot["bars"]:
                if row["time"] % MINUTE == 0 and row["time"] < boundary:
                    self.closed[row["time"]] = row
            self._trim()
            self.changed.notify_all()

    def refresh_loop(self, stopping):
        cache = CandleCache()
        while not stopping.is_set():
            self.refresh.clear()
            try:
                self.seed(cache)
            except Exception as exc:
                logging.warning("BTC closed-minute REST refresh failed (%s)", type(exc).__name__)
            self.refresh.wait(120)

    def get(self, symbol, period, limit, start):
        if symbol != "BTCUSDT" or period != "M1":
            raise ValueError("The strategy uses BTC M1 only")
        times = range(start - (limit-1)*MINUTE, start+MINUTE, MINUTE)
        deadline = time.monotonic() + max(0, (start + MINUTE + ENTRY_WINDOW - 300 - now_ms()) / 1000)
        with self.changed:
            if not all(t in self.closed for t in times):
                self.refresh.set()
                self.changed.wait_for(lambda: all(t in self.closed for t in times),
                                      timeout=max(0, deadline-time.monotonic()))
            bars = [self.closed[t] for t in times if t in self.closed]
        return {"bars": bars, "stale": len(bars) != limit, "fetched_at": now_ms()}

    async def websocket_loop(self, stopping):
        retry = 1
        while not stopping.is_set():
            began = time.monotonic()
            try:
                settings = {"open_timeout": 12, "close_timeout": 3, "ping_interval": 20, "ping_timeout": 15}
                if "proxy" in inspect.signature(websockets.connect).parameters:
                    settings["proxy"] = None
                async with websockets.connect(WS_URL, **settings) as ws:
                    await ws.send(json.dumps({"event": "sub", "topic": TOPIC}))
                    while not stopping.is_set():
                        reply = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
                        if reply.get("type") == TOPIC:
                            self.observe(reply["data"], int(reply["ts"]))
                        elif reply.get("type") == "error":
                            raise ValueError("BTC index candle subscription rejected")
            except Exception as exc:
                self.disconnect()
                logging.warning("BTC closed-minute WebSocket disconnected (%s)", type(exc).__name__)
                if time.monotonic() - began > 60:
                    retry = 1
                await asyncio.sleep(retry)
                retry = min(30, retry*2)

    def start(self, stopping):
        threading.Thread(target=self.refresh_loop, args=(stopping,), daemon=True, name="btc-closed-rest").start()
        threading.Thread(target=lambda: asyncio.run(self.websocket_loop(stopping)),
                         daemon=True, name="btc-closed-ws").start()
