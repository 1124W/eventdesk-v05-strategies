"""30分钟事件合约优选震荡极值策略组（S1美盘尾盘 / S1全天 / S3 ETH反向假突破 / S4双币共振）。

与 research/event_contract_30m/backtest_30m_event_contract.py 严格保持零未来函数数学等价：
- 30m K线采用 [t_start, t_start+30m) 左闭右开聚合、右边界收盘时刻可见（label='right', closed='left'）
- 48小时（2880分钟，最少720分钟）滚动 30m 收益率 Z-Score（样本标准差 ddof=1）
- Wilder EWM (alpha=1/14, min_periods=14, adjust=False) 计算 30m ADX(14)
- 30m 布林带宽 BBW(20) 在近 100 根（最少 50 根）30m K线内的经验百分位秩 bbw_pct
- 严格 30 分钟无重叠冷却期（同一策略同一币种 30 分钟内仅持有一仓）
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
import logging
import math
import threading
import time
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ledger import KIT30M_KINDS, MINUTE, now_ms, strategy_stake_cents

HORIZON_MIN = 30
DURATION_SEC = 1800
COOLDOWN_MS = 1_800_000
BINANCE_FAPI = "https://fapi.binance.com"
SYMBOLS = ("BTCUSDT", "ETHUSDT")
MAX_HISTORY_BARS = 3200  # > 3000 minutes (100 x 30m bars & 2880m Z-score window)


def _sample_mean_std(values: list[float]) -> tuple[float, float]:
    n = len(values)
    if n < 2:
        return math.nan, math.nan
    mean = sum(values) / n
    var = sum((x - mean) * (x - mean) for x in values) / (n - 1)
    if var <= 0 or not math.isfinite(var):
        return mean, math.nan
    return mean, math.sqrt(var)


def compute_30m_indicators(completed_30m: list[dict[str, float]]) -> tuple[float, float]:
    """
    Given completed 30m bars (ordered chronologically, each with open, high, low, close),
    returns (adx_30m, bbw_pct) at the last completed 30m bar, matching pandas exactly.
    """
    m = len(completed_30m)
    if m == 0:
        return math.nan, math.nan

    # 1. Wilder/EWM ADX(14) matching compute_adx() in backtest_30m_event_contract.py
    period = 14
    alpha = 1.0 / period
    atr_ewm = 0.0
    plus_ewm = 0.0
    minus_ewm = 0.0
    adx_ewm = math.nan
    dx_valid_count = 0
    adx_last = math.nan

    for i, bar in enumerate(completed_30m):
        h, l, c = bar["high"], bar["low"], bar["close"]
        if i == 0:
            plus_dm = 0.0
            minus_dm = 0.0
            tr = h - l
            atr_ewm = tr
            plus_ewm = plus_dm
            minus_ewm = minus_dm
        else:
            prev = completed_30m[i - 1]
            up_move = h - prev["high"]
            down_move = prev["low"] - l
            plus_dm = up_move if (up_move > down_move and up_move > 0.0) else 0.0
            minus_dm = down_move if (down_move > up_move and down_move > 0.0) else 0.0
            tr = max(h - l, abs(h - prev["close"]), abs(l - prev["close"]))
            atr_ewm = alpha * tr + (1.0 - alpha) * atr_ewm
            plus_ewm = alpha * plus_dm + (1.0 - alpha) * plus_ewm
            minus_ewm = alpha * minus_dm + (1.0 - alpha) * minus_ewm

        if i + 1 >= period:
            if atr_ewm > 0.0:
                plus_di = 100.0 * plus_ewm / atr_ewm
                minus_di = 100.0 * minus_ewm / atr_ewm
                denom = plus_di + minus_di
                dx = (100.0 * abs(plus_di - minus_di) / denom) if denom != 0.0 else math.nan
            else:
                dx = math.nan

            if math.isfinite(dx):
                dx_valid_count += 1
                if math.isnan(adx_ewm):
                    adx_ewm = dx
                else:
                    adx_ewm = alpha * dx + (1.0 - alpha) * adx_ewm
            if dx_valid_count >= period and math.isfinite(adx_ewm):
                adx_last = adx_ewm

    # 2. BBW(20) and rolling(100, min_periods=50).rank(pct=True)
    bbw_last_100: list[float] = []
    start_idx = max(19, m - 100)
    for j in range(start_idx, m):
        closes_20 = [completed_30m[k]["close"] for k in range(j - 19, j + 1)]
        sma20, std20 = _sample_mean_std(closes_20)
        if math.isfinite(sma20) and sma20 != 0.0 and math.isfinite(std20):
            bbw_last_100.append((4.0 * std20) / sma20)
        else:
            bbw_last_100.append(math.nan)

    bbw_pct_last = math.nan
    if m >= 20 and bbw_last_100 and math.isfinite(bbw_last_100[-1]):
        valid = [v for v in bbw_last_100 if math.isfinite(v)]
        if len(valid) >= 50:
            cur = bbw_last_100[-1]
            less = sum(1 for v in valid if v < cur)
            equal = sum(1 for v in valid if v == cur)
            avg_rank = less + (equal + 1) / 2.0
            bbw_pct_last = avg_rank / len(valid)

    return adx_last, bbw_pct_last


def evaluate_bar_features(bars_by_open: dict[int, dict[str, Any]], target_open_ms: int) -> dict[str, Any]:
    """
    Computes exact anti-lookahead features at 1m bar `target_open_ms` (which closes at `target_open_ms + 60_000`).
    Matches load_and_prepare() + build_signals() in backtest_30m_event_contract.py.
    """
    cur_bar = bars_by_open.get(target_open_ms)
    if not cur_bar:
        return {"ready": False, "reason": "missing_current_bar"}

    close_now = cur_bar["close"]
    bar_10 = bars_by_open.get(target_open_ms - 10 * MINUTE)
    bar_30 = bars_by_open.get(target_open_ms - 30 * MINUTE)
    ret_10m = (close_now / bar_10["close"] - 1.0) if (bar_10 and bar_10["close"] > 0) else math.nan
    ret_30m = (close_now / bar_30["close"] - 1.0) if (bar_30 and bar_30["close"] > 0) else math.nan

    # Rolling 2880 minutes (min_periods=720) Z-Score of ret_30m
    z_30m = math.nan
    if math.isfinite(ret_30m):
        r30_window: list[float] = []
        start_open = target_open_ms - 2879 * MINUTE
        t = start_open
        while t <= target_open_ms:
            b_now = bars_by_open.get(t)
            b_prev = bars_by_open.get(t - 30 * MINUTE)
            if b_now and b_prev and b_prev["close"] > 0:
                r30_window.append(b_now["close"] / b_prev["close"] - 1.0)
            t += MINUTE
        if len(r30_window) >= 720:
            mean_r, std_r = _sample_mean_std(r30_window)
            if math.isfinite(std_r) and std_r > 0:
                z_30m = (ret_30m - mean_r) / std_r

    # Completed 30m buckets with right-label <= target_open_ms (i.e. bucket [b_start, b_start + 30m) where b_start + 30m <= target_open_ms)
    # Build from earliest available 30m boundary in bars_by_open
    min_open = min(bars_by_open)
    first_bucket = (min_open // COOLDOWN_MS) * COOLDOWN_MS
    last_bucket_end = (target_open_ms // COOLDOWN_MS) * COOLDOWN_MS
    completed_30m: list[dict[str, float]] = []
    b_start = first_bucket
    while b_start + COOLDOWN_MS <= last_bucket_end:
        sub = [bars_by_open[t] for t in range(b_start, b_start + COOLDOWN_MS, MINUTE) if t in bars_by_open]
        if sub:
            completed_30m.append({
                "open": sub[0]["open"],
                "high": max(x["high"] for x in sub),
                "low": min(x["low"] for x in sub),
                "close": sub[-1]["close"],
            })
        b_start += COOLDOWN_MS

    adx_30m, bbw_pct = compute_30m_indicators(completed_30m)
    utc_hour = datetime.fromtimestamp(target_open_ms / 1000.0, tz=timezone.utc).hour

    # Signal S1: Extreme Mean Reversion in ranging market
    s1 = 0
    if math.isfinite(adx_30m) and math.isfinite(z_30m) and adx_30m < 25.0:
        if z_30m > 1.8:
            s1 = -1
        elif z_30m < -1.8:
            s1 = 1

    # Signal S1_US: S1 filtered to US + Late UTC sessions (UTC 14..23 / Beijing 22:00..07:59)
    s1_us = s1 if utc_hour >= 14 else 0

    # Signal S3_REV: Volatility Compression Fakeout Reversal (positive edge on ETHUSDT: 55.35%)
    s3_rev = 0
    if math.isfinite(bbw_pct) and math.isfinite(ret_10m) and bbw_pct < 0.20:
        if ret_10m > 0.0025:
            s3_rev = -1
        elif ret_10m < -0.0025:
            s3_rev = 1

    return {
        "ready": math.isfinite(adx_30m) and math.isfinite(z_30m) and math.isfinite(bbw_pct),
        "open_ms": target_open_ms,
        "close_ms": target_open_ms + MINUTE,
        "close": close_now,
        "close_text": cur_bar["close_text"],
        "utc_hour": utc_hour,
        "ret_10m": ret_10m,
        "ret_30m": ret_30m,
        "z_30m": z_30m,
        "adx_30m": adx_30m,
        "bbw_pct": bbw_pct,
        "s1": s1,
        "s1_us": s1_us,
        "s3_rev": s3_rev,
    }


class IndexKlineFeed:
    """Maintains rolling 53-hour 1-minute index price candles for BTCUSDT & ETHUSDT."""

    def __init__(self) -> None:
        self.bars: dict[str, dict[int, dict[str, Any]]] = {s: {} for s in SYMBOLS}

    @staticmethod
    def _fetch_json(path: str, **params: Any) -> Any:
        url = BINANCE_FAPI + path + "?" + urlencode(params)
        req = Request(url, headers={"User-Agent": "Arc-Paper-Kit30m/1", "Accept": "application/json"})
        with urlopen(req, timeout=8) as resp:
            raw = resp.read(2_500_000)
        return json.loads(raw)

    def _fetch_range(self, symbol: str, start_ms: int, end_ms: int, limit: int) -> list[dict[str, Any]]:
        try:
            rows = self._fetch_json(
                "/fapi/v1/indexPriceKlines",
                pair=symbol,
                interval="1m",
                startTime=start_ms,
                endTime=end_ms,
                limit=limit,
            )
        except Exception:
            rows = self._fetch_json(
                "/fapi/v1/klines",
                symbol=symbol,
                interval="1m",
                startTime=start_ms,
                endTime=end_ms,
                limit=limit,
            )
        if not isinstance(rows, list):
            raise ValueError("K线响应格式异常")
        parsed: list[dict[str, Any]] = []
        for r in rows:
            if not isinstance(r, list) or len(r) < 5:
                continue
            open_t = int(r[0])
            if open_t % MINUTE != 0 or open_t > end_ms:
                continue
            o, h, l, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
            if not all(map(math.isfinite, (o, h, l, c))) or l <= 0:
                continue
            parsed.append({
                "open_ms": open_t,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "close_text": str(r[4]),
            })
        return parsed

    def sync_until(self, closed_slot_ms: int) -> None:
        """Ensures 1m bars up to `target_open_ms = closed_slot_ms - 60_000` are loaded."""
        target_open = closed_slot_ms - MINUTE
        min_needed_open = target_open - 3060 * MINUTE
        for symbol in SYMBOLS:
            store = self.bars[symbol]
            if not store or min(store) > target_open - 2910 * MINUTE:
                # Warmup in 2 pages of ~1550 bars
                mid_open = min_needed_open + 1500 * MINUTE
                for a, b in ((min_needed_open, mid_open - 1), (mid_open, closed_slot_ms - 1)):
                    for item in self._fetch_range(symbol, a, b, 1500):
                        store[item["open_ms"]] = item
            else:
                latest_have = max(store)
                if latest_have < target_open:
                    gap_bars = min(1500, (target_open - latest_have) // MINUTE + 2)
                    start_q = target_open - (gap_bars - 1) * MINUTE
                    for item in self._fetch_range(symbol, start_q, closed_slot_ms - 1, gap_bars):
                        store[item["open_ms"]] = item

            # Prune bars older than MAX_HISTORY_BARS
            cutoff = target_open - MAX_HISTORY_BARS * MINUTE
            for old_k in [k for k in store if k < cutoff]:
                del store[old_k]


STRATEGY_LABELS = {
    "kit30m_s1_us": "S1震荡极值回归 · 美盘尾盘精选 (UTC 14-23)",
    "kit30m_s1": "S1震荡极值均值回归 (全天候)",
    "kit30m_s3_rev": "S3波动率压缩反向假突破 (ETH专项)",
    "kit30m_s4": "S4双币同步震荡极值共振",
}


def settle_due(ledger, db, symbol: str, slot_ms: int, close_text: str) -> None:
    close_dec = Decimal(close_text)
    if not close_dec.is_finite() or close_dec <= 0:
        return
    placeholders = ",".join("?" for _ in KIT30M_KINDS)
    due = db.execute(
        f"""SELECT * FROM orders
            WHERE auto_kind IN ({placeholders}) AND symbol=? AND expire_time<=? AND status='open'""",
        [*KIT30M_KINDS, symbol, slot_ms],
    ).fetchall()
    for order in due:
        entered = Decimal(order["entry_price"])
        if close_dec == entered:
            ledger.settle(db, order, "loss", -order["amount"], {"price": close_text, "tick_at": slot_ms}, reason="同价按回测口径计亏")
        else:
            win = (close_dec > entered) == (order["direction"] == "up")
            pnl = (order["amount"] * order["payout"] + 500) // 1000 if win else -order["amount"]
            ledger.settle(db, order, "win" if win else "loss", pnl, {"price": close_text, "tick_at": slot_ms})


def record_minute(ledger, slot_ms: int, feat_by_symbol: dict[str, dict[str, Any]], clock=now_ms) -> dict[str, Any]:
    """
    Settles due 30m orders and opens non-overlapping 30m orders for any enabled kit30m strategies.
    `slot_ms` is the exact minute-close timestamp (`target_open_ms + 60_000`).
    """
    btc_f = feat_by_symbol.get("BTCUSDT", {})
    eth_f = feat_by_symbol.get("ETHUSDT", {})

    # S4: Dual-coin synchronous S1 resonance
    s4_sig = 0
    if btc_f.get("s1") in (1, -1) and btc_f.get("s1") == eth_f.get("s1"):
        s4_sig = int(btc_f["s1"])

    outcomes: dict[str, Any] = {}
    with ledger.connection(write=True) as db:
        now = clock()
        for sym in SYMBOLS:
            f = feat_by_symbol.get(sym)
            if f and f.get("close_text"):
                settle_due(ledger, db, sym, slot_ms, f["close_text"])

        account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
        auto_active = bool(account["auto_enabled"] and account["next_auto_at"])

        # Candidate signals ordered by historical edge priority!
        candidates: list[tuple[str, str, int]] = []
        for sym, f in (("ETHUSDT", eth_f), ("BTCUSDT", btc_f)):
            if not f or not f.get("ready"):
                continue
            if f["s1_us"] != 0:
                candidates.append(("kit30m_s1_us", sym, f["s1_us"]))
            if f["s1"] != 0:
                candidates.append(("kit30m_s1", sym, f["s1"]))
            if sym == "ETHUSDT" and f["s3_rev"] != 0:
                candidates.append(("kit30m_s3_rev", sym, f["s3_rev"]))
            if s4_sig != 0:
                candidates.append(("kit30m_s4", sym, s4_sig))

        for kind, sym, sig_int in candidates:
            sw_col = f"{kind}_enabled"
            since_col = f"{kind}_since"
            if not (auto_active and account[sw_col] and slot_ms >= account[since_col]):
                outcomes[f"{kind}:{sym}"] = "paused"
                continue

            # Strict 30-minute non-overlapping cooldown per (strategy_kind, symbol)
            recent = db.execute(
                """SELECT 1 FROM orders
                   WHERE auto_kind=? AND symbol=?
                     AND (status IN ('pending','open') OR entry_time > ?)
                   LIMIT 1""",
                (kind, sym, slot_ms - COOLDOWN_MS),
            ).fetchone()
            if recent:
                outcomes[f"{kind}:{sym}"] = "cooldown"
                continue

            account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            budget = ledger.auto_budget(db, account, now)
            if budget.get("drawdown_halted"):
                outcomes[f"{kind}:{sym}"] = "drawdown_halt"
                continue
            if ledger.daily_cap_reached(budget):
                outcomes[f"{kind}:{sym}"] = "daily_cap"
                continue
            amount = strategy_stake_cents(account, kind)
            if account["available"] < amount:
                outcomes[f"{kind}:{sym}"] = "balance"
                continue

            side = "up" if sig_int == 1 else "down"
            f = feat_by_symbol[sym]
            order = ledger.insert_order(
                db,
                sym,
                side,
                amount,
                DURATION_SEC,
                f"{kind}:{sym}:{DURATION_SEC}:{slot_ms}",
                "auto",
                now,
                entry_ms=slot_ms,
                kit30m_close=True,
                auto_kind=kind,
            )
            signal_meta = {
                "strategy_id": kind,
                "decision_time": slot_ms,
                "bar_time": f["open_ms"],
                "market_source": "币安 1 分钟指数 K 线",
                "price_basis": f"{sym} 一分钟收盘价（无重叠 30 分钟冷却）",
                "symbol": sym,
                "horizon_minutes": HORIZON_MIN,
                "duration_sec": DURATION_SEC,
                "direction": side,
                "adx_30m": round(f["adx_30m"], 2) if math.isfinite(f["adx_30m"]) else None,
                "z_30m": round(f["z_30m"], 3) if math.isfinite(f["z_30m"]) else None,
                "bbw_pct": round(f["bbw_pct"], 3) if math.isfinite(f["bbw_pct"]) else None,
                "ret_10m": round(f["ret_10m"], 5) if math.isfinite(f["ret_10m"]) else None,
                "utc_hour": f["utc_hour"],
                "summary": STRATEGY_LABELS[kind],
            }
            db.execute(
                """UPDATE orders
                   SET status='open', auto_kind=?, strategy_id=?, signal_time=?,
                       entry_price=?, entry_quote_time=?, entry_price_basis=?, signal_json=?
                   WHERE id=?""",
                (
                    kind,
                    kind,
                    slot_ms,
                    f["close_text"],
                    slot_ms,
                    "币安 1 分钟指数收盘价",
                    json.dumps(signal_meta, ensure_ascii=False),
                    order["id"],
                ),
            )
            outcomes[f"{kind}:{sym}"] = "order"

        # Save latest diagnostic snapshot per symbol
        for sym in SYMBOLS:
            f = feat_by_symbol.get(sym)
            if not f:
                continue
            snap = {
                "symbol": sym,
                "slot": slot_ms,
                "ready": bool(f.get("ready")),
                "adx_30m": round(f["adx_30m"], 2) if math.isfinite(f.get("adx_30m", math.nan)) else None,
                "z_30m": round(f["z_30m"], 3) if math.isfinite(f.get("z_30m", math.nan)) else None,
                "bbw_pct": round(f["bbw_pct"], 3) if math.isfinite(f.get("bbw_pct", math.nan)) else None,
                "utc_hour": f.get("utc_hour"),
                "signals": {
                    "kit30m_s1_us": f.get("s1_us", 0),
                    "kit30m_s1": f.get("s1", 0),
                    "kit30m_s3_rev": f.get("s3_rev", 0) if sym == "ETHUSDT" else 0,
                    "kit30m_s4": s4_sig,
                },
            }
            db.execute(
                """INSERT INTO kit30m_checkpoint(symbol, slot, detail) VALUES(?,?,?)
                   ON CONFLICT(symbol) DO UPDATE SET slot=excluded.slot, detail=excluded.detail""",
                (sym, slot_ms, json.dumps(snap, ensure_ascii=False)),
            )
    return outcomes


def _loop(ledger, stopping: threading.Event, clock=now_ms) -> None:
    feed = IndexKlineFeed()
    last_slot = 0
    while not stopping.is_set():
        now = clock()
        slot = (now // MINUTE) * MINUTE
        if slot <= last_slot or now - slot < 1500:
            stopping.wait(min(1.0, max(0.2, (slot + 1600 - now) / 1000.0 if slot > last_slot else 1.0)))
            continue
        if now - slot > 45_000:
            last_slot = slot
            stopping.wait(1.0)
            continue
        try:
            feed.sync_until(slot)
            target_open = slot - MINUTE
            feats = {sym: evaluate_bar_features(feed.bars[sym], target_open) for sym in SYMBOLS}
            record_minute(ledger, slot, feats, clock=clock)
            last_slot = slot
        except Exception:
            logging.warning("kit30m minute evaluation skipped; retrying next cycle", exc_info=True)
            stopping.wait(3.0)


def start(ledger, stopping: threading.Event) -> threading.Thread:
    worker = threading.Thread(target=_loop, args=(ledger, stopping), daemon=True, name="kit30m-strategies")
    worker.start()
    return worker
