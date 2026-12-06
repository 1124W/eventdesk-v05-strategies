"""EventDesk public-market strategy monitor and offline packaged self-test."""
from __future__ import annotations

import argparse
import json
import math
import queue
import sys
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tkinter import ttk


MFPI = "MFPI L2 · BTC / ETH"
SEVEN = "原版七因子 · BTC"
SYMBOLS = {MFPI: ("BTCUSDT", "ETHUSDT"), SEVEN: ("BTCUSDT",)}
SOURCES = {MFPI: "Binance 现货 · 1 分钟 K 线", SEVEN: "HiBT 指数 · 5 分钟 K 线"}
DIRECTIONS = {"up": "看涨", "down": "看跌"}
REGIMES = {"bull": "牛市", "bear": "熊市", "range": "震荡", "unknown": "未识别"}
SUCCESS = {
    "up_cross": "看涨评分上穿 0.60", "down_cross": "看跌评分上穿 0.60",
    "no_cross": "评分未上穿阈值", "collision": "双向评分同时上穿，跳过本次",
    "no_validated_edge": "本次市况未启用", "rule_inactive": "概率未达冻结模型阈值",
    "rule_signal": "概率达到冻结模型阈值", "before_model_cutoff": "数据早于模型生效时间",
}
WAITS = {
    "paused": "监控已暂停",
    "selected": "等待当前策略重新检查",
    "late": "等待下一个分钟收盘", "before_window": "等待收盘数据发布",
    "outside_window": "等待下一个 5 分钟检查点", "crossed_slot": "读取跨过检查点，等待下次评估",
    "startup_baseline": "启动基线已记录，等待下一个检查点", "duplicate_signal": "此检查点的候选已记录",
    "recovery_baseline": "行情已恢复，等待下一个检查点",
}
ERRORS = {
    "clock_mismatch": "本机与行情服务器时间不一致", "missing_bars": "收盘 K 线缺失或格式异常",
    "market_unavailable": "公开行情读取失败", "rate_limited": "行情服务暂时限流",
    "model_unavailable": "模型读取或校验失败", "provider_error": "行情源执行失败",
    "invalid_result": "行情源返回了无法识别的结果",
    "http_error": "行情服务返回 HTTP 错误", "feed_unavailable": "行情源不可用",
    "model_error": "冻结模型校验失败", "invalid_clock": "本机时间无效",
}


def now_ms():
    return time.time_ns() // 1_000_000


def local_time(stamp):
    return datetime.fromtimestamp(stamp / 1000).strftime("%m-%d %H:%M:%S") if stamp else "—"


def display_deadline(expires_ms, strategy):
    window_ms = 15000 if strategy == MFPI else 45000
    remaining_ms = max(0, min(window_ms, expires_ms - now_ms()))
    return time.monotonic() + remaining_ms / 1000


@dataclass
class SymbolState:
    strategy: str
    symbol: str
    reason: str = ""
    error: str = ""
    direction: str | None = None
    expires_ms: int = 0
    expires_monotonic: float = 0
    evaluated_ms: int = 0
    confirmed_ms: int = 0
    candidate_ms: int = 0
    candidate_direction: str | None = None
    market_info: str = ""

    def update(self, result):
        previous_error = bool(self.error)
        reason = result.get("reason", "invalid_result")
        stamp = result.get("decision_ms")
        direction = result.get("direction")
        if (result.get("symbol") != self.symbol or not isinstance(reason, str)
                or reason not in SUCCESS and reason not in WAITS and reason not in ERRORS
                or direction not in (None, "up", "down")):
            reason = "invalid_result"
        confirmed = result.get("last_success_ms")
        if reason != "invalid_result" and type(confirmed) is int and confirmed > self.confirmed_ms:
            self.confirmed_ms = confirmed
            self.error = ""
            if self.strategy == SEVEN and result.get("regime") in REGIMES:
                self.market_info = REGIMES[result["regime"]]
        if reason == "duplicate_signal" and self.direction and stamp == self.evaluated_ms and not self.error:
            return
        self.reason, self.direction = reason, None
        if reason in WAITS:
            return
        if reason in ERRORS:
            self.error = result.get("diagnostic_message") or ERRORS[reason]
            status = result.get("http_status")
            if type(status) is int and str(status) not in self.error:
                self.error += f" (HTTP {status})"
            return
        if type(stamp) is not int or stamp <= 0:
            self.error = ERRORS["invalid_result"]
            return
        self.error = ""
        self.evaluated_ms = stamp
        self.confirmed_ms = confirmed or stamp
        if self.strategy == SEVEN and previous_error and direction:
            # The provider may have been recreated while the display retained its last feed error.
            self.reason, direction = "recovery_baseline", None
        self.direction = direction
        up, down = result.get("up_score"), result.get("down_score")
        if self.strategy == MFPI and isinstance(up, (int, float)) and isinstance(down, (int, float)):
            self.market_info = f"涨 {up:.3f}  /  跌 {down:.3f}"
        else:
            self.market_info = REGIMES.get(result.get("regime"), "—")
        if direction:
            self.expires_ms = result.get("valid_until_ms") or stamp + (15000 if self.strategy == MFPI else 45000)
            deadline = result.get("_display_deadline")
            if deadline is None:
                deadline = display_deadline(self.expires_ms, self.strategy)
            self.expires_monotonic = min(self.expires_monotonic, deadline) if self.candidate_ms == stamp else deadline
            self.candidate_ms, self.candidate_direction = stamp, direction

    def display(self, clock_ms):
        if self.error:
            return "行情或模型异常", self.error, "#a33d23"
        if self.direction:
            if clock_ms >= self.expires_ms:
                self.expires_monotonic = 0
            if self.evaluated_ms <= clock_ms < self.expires_ms and time.monotonic() < self.expires_monotonic:
                return DIRECTIONS[self.direction], SUCCESS[self.reason], "#07674f" if self.direction == "up" else "#995018"
            return "等待检查点", "上次候选的有效窗口已结束", "#40576b"
        if self.reason in SUCCESS:
            return "无方向", SUCCESS[self.reason], "#40576b"
        return "等待检查点", WAITS.get(self.reason, "尚未完成首次评估"), "#40576b"


def make_source(strategy, symbol):
    if strategy == MFPI:
        if __package__:
            from .mfpi_source import MfpiSource
        else:
            from mfpi_source import MfpiSource
        return MfpiSource(symbol)
    if __package__:
        from .seven_source import SevenFactorSource
    else:
        from seven_source import SevenFactorSource
    return SevenFactorSource()


def fetch_batch(strategy, symbols, generation, cancelled, sources, messages):
    try:
        for symbol in symbols:
            if cancelled.is_set():
                break
            try:
                if symbol not in sources:
                    sources[symbol] = make_source(strategy, symbol)
                result = sources[symbol].fetch()
                if not isinstance(result, dict):
                    raise ValueError("Invalid result")
                if result.get("direction") and result.get("valid_until_ms") is not None:
                    # Account for time spent in the UI queue, even when the wall clock moves backwards.
                    result = dict(result, _display_deadline=display_deadline(result["valid_until_ms"], strategy))
            except Exception:
                result = {"symbol": symbol, "direction": None, "reason": "provider_error"}
            messages.put((generation, symbol, result))
    finally:
        messages.put((generation, None, None))


class Monitor:
    def __init__(self, root):
        self.root = root
        root.title("EventDesk · 策略监控 v0.5.2")
        root.minsize(590, 430)
        root.geometry("800x455")
        self.strategy = tk.StringVar(value=MFPI)
        self.active = True
        self.busy = False
        self.pending = False
        self.timer = None
        self.generation = 0
        self.cancelled = threading.Event()
        self.sources = {}
        self.messages = queue.Queue()
        self.cards = {}
        self.states = {}
        self.history = {}

        frame = ttk.Frame(root, padding=(22, 16))
        frame.pack(fill="both", expand=True)
        header = ttk.Frame(frame)
        header.pack(fill="x")
        ttk.Label(header, text="策略监控", font=("Microsoft YaHei UI", 21, "bold")).pack(side="left")
        self.clock = ttk.Label(header)
        self.clock.pack(side="right")
        ttk.Label(frame, text="30 分钟事件合约  ·  公开行情信号").pack(anchor="w", pady=(3, 14))
        controls = ttk.Frame(frame)
        controls.pack(fill="x")
        ttk.Label(controls, text="策略").pack(side="left", padx=(0, 7))
        picker = ttk.Combobox(controls, textvariable=self.strategy, values=tuple(SYMBOLS), state="readonly", width=23)
        picker.pack(side="left")
        picker.bind("<<ComboboxSelected>>", self.switch)
        self.toggle_button = ttk.Button(controls, command=self.toggle, text="暂停监控")
        self.toggle_button.pack(side="left", padx=(12, 5))
        self.refresh_button = ttk.Button(controls, command=self.refresh, text="立即检查")
        self.refresh_button.pack(side="left")
        self.health = ttk.Label(frame)
        self.health.pack(anchor="w", pady=(13, 6))
        self.card_frame = ttk.Frame(frame)
        self.card_frame.pack(fill="x", expand=False)
        self._rebuild()
        self.timer = root.after(0, self.refresh)
        self.pump_timer = root.after(100, self.pump)
        root.protocol("WM_DELETE_WINDOW", self.close)

    def _rebuild(self):
        strategy = self.strategy.get()
        for child in self.card_frame.winfo_children():
            child.destroy()
        self.states, self.cards = {}, {}
        self.card_frame.columnconfigure(0, weight=1)
        self.card_frame.columnconfigure(1, weight=int(len(SYMBOLS[strategy]) == 2))
        for column, symbol in enumerate(SYMBOLS[strategy]):
            key = (strategy, symbol)
            if key not in self.history:
                self.history[key] = SymbolState(strategy, symbol)
            else:
                state = self.history[key]
                state.direction = None
                state.reason = "selected" if self.active else "paused"
            self.states[symbol] = self.history[key]
            card = ttk.Labelframe(self.card_frame, text=symbol, padding=(12, 9))
            card.grid(row=0, column=column, sticky="nsew", padx=(0 if column == 0 else 5, 5 if column == 0 else 0))
            card.columnconfigure(0, weight=1)
            ttk.Label(card, text=SOURCES[strategy]).grid(row=0, column=0, sticky="w")
            status = ttk.Label(card, font=("Microsoft YaHei UI", 18, "bold"))
            status.grid(row=1, column=0, sticky="w", pady=(5, 2))
            reason = ttk.Label(card, wraplength=245)
            reason.grid(row=2, column=0, sticky="w")
            ttk.Separator(card).grid(row=3, column=0, sticky="ew", pady=8)
            detail = ttk.Label(card, justify="left")
            detail.grid(row=4, column=0, sticky="w")
            self.cards[symbol] = status, reason, detail
        self.render()

    def render(self):
        stamp = now_ms()
        self.clock.configure(text="本机时间  " + local_time(stamp))
        mode = "监控中" if self.active else "已暂停"
        work = " · 正在检查" if self.busy else ""
        self.health.configure(text=f"{mode}{work}")
        self.refresh_button.configure(state="disabled" if self.busy else "normal")
        for symbol, state in self.states.items():
            status, reason, detail = self.cards[symbol]
            title, note, color = state.display(stamp)
            status.configure(text=title, foreground=color)
            reason.configure(text=note)
            candidate = local_time(state.candidate_ms)
            if state.candidate_direction:
                candidate += "  " + DIRECTIONS[state.candidate_direction]
            metric = "上次评分" if state.strategy == MFPI else "上次市况"
            detail.configure(text=f"上次成功评估  {local_time(state.confirmed_ms)}\n{metric}  {state.market_info or '—'}\n最近候选  {candidate}")

    def _cancel_timer(self):
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None

    def _invalidate(self):
        self._cancel_timer()
        self.cancelled.set()
        self.cancelled = threading.Event()
        self.generation += 1
        self.sources = {}
        self.pending = False

    def switch(self, _event=None):
        self._invalidate()
        self._rebuild()
        if self.active:
            self.refresh()

    def toggle(self):
        self.active = not self.active
        self._invalidate()
        self.toggle_button.configure(text="暂停监控" if self.active else "开始监控")
        if self.active:
            self.refresh()
        else:
            for state in self.states.values():
                state.direction = None
                state.reason = "paused"
            self.render()

    def refresh(self):
        self._cancel_timer()
        if self.busy:
            self.pending = True
            return
        self.busy = True
        self.pending = False
        strategy = self.strategy.get()
        threading.Thread(target=fetch_batch, daemon=True, args=(strategy, SYMBOLS[strategy], self.generation,
                         self.cancelled, self.sources, self.messages)).start()
        self.render()

    def _consume(self, generation, symbol, result):
        if symbol is not None:
            if generation == self.generation and symbol in self.states:
                self.states[symbol].update(result)
            return
        self.busy = False
        if self.pending:
            self.refresh()
        elif self.active:
            self.timer = self.root.after(3000, self.refresh)

    def pump(self):
        while True:
            try:
                message = self.messages.get_nowait()
            except queue.Empty:
                break
            self._consume(*message)
        self.render()
        self.pump_timer = self.root.after(250, self.pump)

    def close(self):
        self._invalidate()
        self.root.after_cancel(self.pump_timer)
        self.root.destroy()


def check_mfpi():
    if __package__:
        from . import meeting_signal
    else:
        import meeting_signal
    rows = []
    for index in range(2000):
        close = 100 + .002 * index + .3 * math.sin(index / 9) + .7 * math.sin(index / 77)
        if index == 1999:
            close -= 2
        opening = rows[-1][4] if rows else close
        rows.append([index * 60000, opening, max(opening, close) + .03, min(opening, close) - .03,
                     close, 100 + index % 11])
    answer = meeting_signal.predict(rows, 120000000)
    for key, expected in (("up_score", .6703322860118699), ("down_score", .3293409295681038)):
        if not math.isclose(answer[key], expected, rel_tol=0, abs_tol=1e-10):
            raise ValueError(f"MFPI golden fixture mismatch for {key}")
    if answer["reason"] != "up_cross" or answer["direction"] != 1:
        raise ValueError("MFPI golden direction mismatch")
    return {"model_sha256": meeting_signal.MODEL_SHA256, "reason": answer["reason"],
            "up_score": answer["up_score"], "down_score": answer["down_score"]}


def check_seven():
    if __package__:
        from . import seven_source
    else:
        import seven_source
    return seven_source.self_test()


def main(argv=None):
    parser = argparse.ArgumentParser(description="EventDesk v0.5.2 策略监控")
    parser.add_argument("--self-test", nargs="?", const="-", metavar="JSON", help="离线校验两个冻结模型，可将结果写入 JSON")
    args = parser.parse_args(argv)
    if args.self_test is not None:
        report = {"ok": True, "version": "0.5.2", "checks": {}}
        for name, check in (("mfpi_l2", check_mfpi), ("seven_factor", check_seven)):
            try:
                outcome = {"ok": True, **check()}
                report["checks"][name] = outcome
                if not outcome["ok"]:
                    report["ok"] = False
            except Exception as exc:
                report["ok"] = False
                report["checks"][name] = {"ok": False, "error": str(exc)}
        output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.self_test != "-":
            Path(args.self_test).write_text(output, encoding="utf-8")
        elif sys.stdout is not None:
            print(output, end="")
        return int(not report["ok"])
    root = tk.Tk()
    Monitor(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
