"""AQT 2026 重训版 10min/30min 极值策略（49 因子纯永续 1m K 线 + 5 种子 LightGBM + 28 天滚动分位数）。

与原版 eth10_selective 并排独立运行，支持模拟盘与实盘自动跟单同台对比。
严格对齐 aqt_infer.py 训练端口径：
- 仅使用币安 U 本位永续已收盘 1m K 线（open, high, low, close, volume, trades, taker_buy_volume）
- 至少维护 12,000 根连续 1m K 线以保证 EMA480 / RSI120 递推误差 < 1e-6
- 入场价为信号 K 线收盘后的下一根 1m 开盘价（无首笔成交时回退至信号 K 线收盘价），结算价为到期分钟开盘价，平价计亏
- 每个子模型（BTCUSDT/ETHUSDT × 10m/30m）独立维护 28 天评分簿与最多 5 笔并发上限
"""
from __future__ import annotations

from decimal import Decimal
import json
import logging
import math
from pathlib import Path
import threading
import time
from urllib.request import Request, urlopen

from aqt_infer import (
    AqtModel,
    Bar,
    DAY_MS,
    FAPI_KLINES,
    MINUTE_MS,
    RECOMMENDED_HISTORY,
    WARMUP,
    decide,
    feature_rows,
    fill_gaps,
    load_bars_csv,
)
from ledger import DAY, MINUTE, now_ms, strategy_stake_cents

KIND = "aqt_selective"
BUNDLE_DIR = Path(__file__).resolve().parents[1] / "research" / KIND
COMBINATIONS = (("BTCUSDT", 10), ("BTCUSDT", 30), ("ETHUSDT", 10), ("ETHUSDT", 30))
SYMBOLS = ("BTCUSDT", "ETHUSDT")
SUBMODEL_CAPACITY = 5
MAX_BUFFER_BARS = 13_600
KEEP_SCORE_DAYS = 40


def save_prediction_status(db, symbol: str, horizon: int, slot: int, state: str, **values) -> None:
    detail = dict(
        symbol=symbol,
        horizon_minutes=horizon,
        slot=slot,
        status=state,
        score=None,
        direction=None,
        signal=None,
        lower=None,
        upper=None,
    )
    detail.update(values)
    payload = json.dumps(detail, ensure_ascii=False, allow_nan=False)
    db.execute(
        """INSERT INTO aqt_prediction(symbol,horizon_minutes,slot,detail) VALUES(?,?,?,?)
           ON CONFLICT(symbol,horizon_minutes) DO UPDATE SET slot=excluded.slot,detail=excluded.detail
           WHERE aqt_prediction.slot<=excluded.slot""",
        (symbol, horizon, slot, payload),
    )


def settle_due(ledger, db, symbol: str, slot: int, price_text: str) -> None:
    close = Decimal(str(price_text))
    if not close.is_finite() or close <= 0:
        raise ValueError("AQT 永续合约结算价格无效")
    orders = db.execute(
        """SELECT * FROM orders WHERE auto_kind=? AND symbol=? AND expire_time=? AND status='open'""",
        (KIND, symbol, slot),
    ).fetchall()
    for order in orders:
        entered = Decimal(order["entry_price"])
        win = close != entered and (close > entered) == (order["direction"] == "up")
        pnl = (order["amount"] * order["payout"] + 500) // 1000 if win else -order["amount"]
        ledger.settle(
            db,
            order,
            "win" if win else "loss",
            pnl,
            {"price": str(price_text), "tick_at": slot},
            reason="同价按AQT策略规则计亏" if close == entered else "",
        )


def admit_order(ledger, db, model: AqtModel, slot: int, price_text: str, side: str, details: dict, now: int, account) -> str:
    symbol, horizon = model.symbol, model.horizon
    duration = horizon * 60
    existing = db.execute(
        """SELECT 1 FROM orders WHERE auto_kind=? AND symbol=? AND duration_sec=? AND entry_time=? LIMIT 1""",
        (KIND, symbol, duration, slot),
    ).fetchone()
    if existing:
        return "already_opened"
    active = db.execute(
        """SELECT COUNT(*) FROM orders WHERE auto_kind=? AND symbol=? AND duration_sec=? AND status IN ('pending','open')""",
        (KIND, symbol, duration),
    ).fetchone()[0]
    if active >= SUBMODEL_CAPACITY:
        return "position"
    budget = ledger.auto_budget(db, account, now)
    if budget.get("drawdown_halted"):
        return "drawdown_halt"
    if ledger.daily_cap_reached(budget):
        return "daily_cap"
    amount = strategy_stake_cents(account, KIND)
    if account["available"] < amount:
        return "balance"
    order = ledger.insert_order(
        db,
        symbol,
        side,
        amount,
        duration,
        f"{KIND}:{symbol}:{duration}:{slot}",
        "auto",
        now,
        entry_ms=slot,
        aqt_close=True,
        auto_kind=KIND,
    )
    signal = dict(
        details,
        decision_time=slot,
        market_source="币安 USDT 本位永续合约 1m",
        price_basis=f"{symbol} 分钟开盘基准价",
        symbol=symbol,
        horizon_minutes=horizon,
        direction=side,
        summary="AQT 2026重训 · 49因子五模型28天分位数",
        duration_sec=duration,
    )
    db.execute(
        """UPDATE orders SET status='open',auto_kind=?,strategy_id=?,signal_time=?,entry_price=?,
           entry_quote_time=?,signal_json=? WHERE id=?""",
        (
            KIND,
            f"aqt_{symbol}_{horizon}m",
            slot,
            str(price_text),
            slot,
            json.dumps(signal, ensure_ascii=False),
            order["id"],
        ),
    )
    return "order"


class AqtMarketFeed:
    """增量维护每个币种 >= 12,000 根已收盘永续 1m K 线，并提取当前整分钟开盘基准价。"""

    def __init__(self, clock=now_ms, bundle_dir: Path = BUNDLE_DIR, endpoint: str = FAPI_KLINES):
        self.clock = clock
        self.bundle_dir = Path(bundle_dir)
        self.endpoint = endpoint
        self._bars: dict[str, dict[int, Bar]] = {}
        self._close_texts: dict[tuple[str, int], str] = {}

    def _seed_from_verify_raw(self, symbol: str, slot: int) -> None:
        if symbol in self._bars:
            return
        self._bars[symbol] = {}
        raw_csv = self.bundle_dir / "verify_raw" / f"{symbol}_1m.csv"
        if not raw_csv.is_file():
            return
        try:
            loaded = load_bars_csv(str(raw_csv))
            if loaded and slot - loaded[-1].ts <= 12 * DAY:
                self._bars[symbol] = {b.ts: b for b in loaded if b.ts < slot}
        except Exception:
            logging.warning("AQT verify_raw 预热切片跳过 %s", symbol, exc_info=True)

    def _request_klines(self, symbol: str, start_ms: int, limit: int = 1500) -> list:
        url = f"{self.endpoint}?symbol={symbol}&interval=1m&startTime={start_ms}&limit={limit}"
        req = Request(url, headers={"User-Agent": "arc-aqt-worker/1.0"})
        with urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if not isinstance(payload, list):
            raise ValueError("币安永续 K 线返回格式异常")
        return payload

    def price_at(self, symbol: str, target_slot: int) -> str:
        """读取到期分钟 target_slot 的开盘价（若未开出则回退至上一分钟收盘价）。"""
        rows = self._request_klines(symbol, target_slot - MINUTE, limit=3)
        open_map = {}
        close_map = {}
        for r in rows:
            ts = int(r[0])
            if ts > 10**14:
                ts //= 1000
            open_map[ts] = str(r[1])
            close_map[ts] = str(r[4])
        if target_slot in open_map:
            return open_map[target_slot]
        if (target_slot - MINUTE) in close_map:
            return close_map[target_slot - MINUTE]
        raise ValueError(f"{symbol} 缺少 {target_slot} 结算分钟 K 线")

    def sync(self, symbol: str, slot: int) -> tuple[list[Bar], str]:
        """同步到分钟边界 slot（要求最后一根已收盘 K 线为 slot - 60_000），返回 (连续 Bar 列表, 入场/结算价格文本)。"""
        self._seed_from_verify_raw(symbol, slot)
        store = self._bars[symbol]
        min_needed_start = slot - (RECOMMENDED_HISTORY + 120) * MINUTE
        if not store or min(store) > min_needed_start + 60 * MINUTE:
            cursor = min_needed_start
        else:
            cursor = max(store) + MINUTE

        open_at_slot: str | None = None
        last_needed = slot - MINUTE
        pages = 0
        while cursor <= slot and pages < 14:
            pages += 1
            rows = self._request_klines(symbol, cursor, limit=1500)
            if not rows:
                break
            max_seen = cursor - MINUTE
            for r in rows:
                b = Bar.from_binance(r)
                max_seen = max(max_seen, b.ts)
                if b.ts < slot:
                    store[b.ts] = b
                    self._close_texts[(symbol, b.ts)] = str(r[4])
                elif b.ts == slot:
                    open_at_slot = str(r[1])
            if max_seen < cursor:
                break
            cursor = max_seen + MINUTE
            if last_needed in store and open_at_slot is not None:
                break

        if last_needed not in store:
            raise ValueError(f"{symbol} 最新收盘分钟线 {last_needed} 尚未就绪")

        # 修剪过老的内存 K 线与价格文本
        if len(store) > MAX_BUFFER_BARS:
            cutoff = slot - MAX_BUFFER_BARS * MINUTE
            for k in [t for t in store if t < cutoff]:
                store.pop(k, None)
                self._close_texts.pop((symbol, k), None)

        ordered = [store[t] for t in sorted(store) if t < slot]
        price_text = open_at_slot or self._close_texts.get((symbol, last_needed)) or f"{store[last_needed].close:.8f}".rstrip("0").rstrip(".")
        return ordered, price_text


class AqtWorker:
    def __init__(self, ledger, feed=None, folder: Path = BUNDLE_DIR, clock=now_ms):
        self.ledger = ledger
        self.clock = clock
        self.folder = Path(folder)
        self.feed = feed if feed is not None else AqtMarketFeed(clock=clock, bundle_dir=self.folder)
        self.submodels: dict[tuple[str, int], tuple[str, AqtModel, object]] = {}
        self._last_pruned_day: int | None = None

    def _ensure_loaded(self, symbol: str, horizon: int, slot: int):
        key = (symbol, horizon)
        if key in self.submodels:
            return self.submodels[key]
        model_name = f"{symbol}_{horizon}m"
        model_dir = self.folder / model_name
        meta_path = model_dir / "model_meta.json"
        if not meta_path.is_file():
            return None
        model = AqtModel(str(model_dir))
        book = model.new_book()
        seed_csv = model_dir / "score_seed.csv"
        if seed_csv.is_file():
            book.load_csv(str(seed_csv))
        min_slot = (slot // DAY - KEEP_SCORE_DAYS) * DAY
        with self.ledger.connection() as db:
            saved = db.execute(
                "SELECT slot,score FROM aqt_scores WHERE model=? AND slot>=? ORDER BY slot",
                (model_name, min_slot),
            ).fetchall()
        for ts_val, sc_val in saved:
            book.scores[int(ts_val)] = float(sc_val)
        book._cache.clear()
        self.submodels[key] = (model_name, model, book)
        return self.submodels[key]

    def _note(self, symbol: str, horizon: int, slot: int, state: str, **values) -> None:
        with self.ledger.connection(write=True) as db:
            save_prediction_status(db, symbol, horizon, slot, state, **values)

    def recover(self) -> None:
        now = self.clock()
        with self.ledger.connection() as db:
            targets = db.execute(
                """SELECT DISTINCT symbol,expire_time FROM orders
                   WHERE auto_kind=? AND status='open' AND expire_time<=?
                   ORDER BY expire_time,symbol LIMIT 12""",
                (KIND, now),
            ).fetchall()
        for symbol, target in targets:
            try:
                price_text = self.feed.price_at(symbol, int(target))
                with self.ledger.connection(write=True) as db:
                    settle_due(self.ledger, db, symbol, int(target), price_text)
            except Exception:
                logging.warning("AQT 到期结算稍后重试 %s @ %s", symbol, target, exc_info=True)

    def once(self, slot: int) -> bool:
        bar_ts = slot - MINUTE
        with self.ledger.connection() as db:
            done = {
                (r[0], r[1]): json.loads(r[2])
                for r in db.execute("SELECT symbol,horizon_minutes,detail FROM aqt_prediction WHERE slot=?", (slot,))
            }

        finished = True
        for symbol in SYMBOLS:
            sub_pair = []
            for horizon in (10, 30):
                try:
                    loaded = self._ensure_loaded(symbol, horizon, slot)
                except Exception:
                    logging.exception("AQT 模型加载失败 %s %sm", symbol, horizon)
                    self._note(symbol, horizon, slot, "model_unavailable", detail="AQT 模型校验失败")
                    finished = False
                    continue
                if loaded is None:
                    self._note(symbol, horizon, slot, "research_pending", detail="缺少子模型文件")
                    continue
                prev = done.get((symbol, horizon), {})
                if prev.get("score") is not None and prev.get("slot") == slot:
                    continue
                sub_pair.append((horizon, *loaded))

            if not sub_pair:
                continue

            try:
                raw_bars, price_text = self.feed.sync(symbol, slot)
            except Exception as exc:
                for horizon, _, _, _ in sub_pair:
                    self._note(symbol, horizon, slot, "data_unavailable", detail=str(exc)[:180])
                finished = False
                continue

            with self.ledger.connection(write=True) as db:
                settle_due(self.ledger, db, symbol, slot, price_text)

            filled = fill_gaps(raw_bars)
            if not filled or filled[-1].ts != bar_ts or len(filled) <= WARMUP:
                for horizon, _, _, _ in sub_pair:
                    self._note(symbol, horizon, slot, "warming", detail="正在补齐连续永续 1m K 线预热窗口")
                finished = False
                continue

            last_ts_list = [book.last_ts() for _, _, _, book in sub_pair]
            if any(t is None for t in last_ts_list):
                start_idx = WARMUP
            else:
                oldest_last = min(t for t in last_ts_list if t is not None)
                start_idx = next((i for i, b in enumerate(filled) if b.ts > oldest_last), len(filled) - 1)
                start_idx = max(WARMUP, min(start_idx, len(filled) - 1))

            new_db_scores: list[tuple[str, int, float]] = []
            latest_eval: dict[int, tuple[float, dict]] = {}
            for _, feats, extra in feature_rows(filled, start=start_idx, with_regime=False):
                if not extra["ready"]:
                    if extra["ts"] == bar_ts:
                        for horizon, _, _, _ in sub_pair:
                            latest_eval[horizon] = (math.nan, extra)
                    continue
                ts_cur = int(extra["ts"])
                for horizon, model_name, model, book in sub_pair:
                    if ts_cur not in book.scores or ts_cur == bar_ts:
                        prob, _ = model.score(feats)
                        if ts_cur not in book.scores:
                            book.add(ts_cur, prob)
                            new_db_scores.append((model_name, ts_cur, prob))
                        if ts_cur == bar_ts:
                            latest_eval[horizon] = (prob, extra)

            with self.ledger.connection(write=True) as db:
                if new_db_scores:
                    db.executemany(
                        "INSERT OR IGNORE INTO aqt_scores(model,slot,score) VALUES(?,?,?)",
                        new_db_scores,
                    )
                cur_day = slot // DAY
                if self._last_pruned_day != cur_day:
                    cutoff_slot = (cur_day - KEEP_SCORE_DAYS) * DAY
                    db.execute("DELETE FROM aqt_scores WHERE slot<?", (cutoff_slot,))
                    for _, _, _, book in sub_pair:
                        book.prune(KEEP_SCORE_DAYS)
                    self._last_pruned_day = cur_day

                now = self.clock()
                account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
                for horizon, model_name, model, book in sub_pair:
                    if horizon not in latest_eval:
                        save_prediction_status(db, symbol, horizon, slot, "warming", detail="当根 K 线未就绪")
                        continue
                    score, extra = latest_eval[horizon]
                    if not math.isfinite(score):
                        save_prediction_status(db, symbol, horizon, slot, "warming", detail="当根成交量为 0，跳过打分")
                        continue
                    lo, hi = book.thresholds(bar_ts // DAY_MS)
                    thresholds_ready = math.isfinite(lo) and math.isfinite(hi) and lo < hi
                    raw_side = decide(score, extra, book, filters=None) if thresholds_ready else None
                    side = "up" if raw_side == "LONG" else ("down" if raw_side == "SHORT" else None)
                    details = dict(
                        model_id=model_name,
                        bar_time=bar_ts,
                        score=score,
                        direction=("up" if score > 0.5 else "down" if score < 0.5 else None),
                        signal=side,
                        close_price=str(price_text),
                        lower=lo if thresholds_ready else None,
                        upper=hi if thresholds_ready else None,
                        lookback_days=model.lookback_days,
                        alpha_each_tail=model.alpha,
                        f_gap=int(extra.get("f_gap", 0)),
                    )
                    if not thresholds_ready:
                        outcome = "warming"
                    elif account["drawdown_halted"]:
                        outcome = "drawdown_halt"
                    elif not (account["aqt_selective_enabled"] and account["auto_enabled"] and account["next_auto_at"]):
                        outcome = "ready"
                    elif not (slot <= now < slot + MINUTE) or slot < account["aqt_selective_since"]:
                        outcome = "missed_close"
                    elif extra.get("f_gap"):
                        outcome = "gap_guard"
                    elif side is None:
                        outcome = "no_signal"
                    else:
                        outcome = admit_order(self.ledger, db, model, slot, price_text, side, details, now, account)
                        account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
                    save_prediction_status(db, symbol, horizon, slot, outcome, **details)
                    if side is not None:
                        logging.info(
                            "AQT极值实时信号 model=%s slot_ms=%s direction=%s result=%s score=%.6f",
                            model_name,
                            slot,
                            side,
                            outcome,
                            score,
                        )
        return finished

    def run(self, stopping: threading.Event) -> None:
        done = None
        while not stopping.is_set():
            slot = self.clock() // MINUTE * MINUTE
            try:
                self.recover()
            except Exception:
                logging.exception("AQT 到期结算恢复暂未完成")
            try:
                if slot != done and self.once(slot):
                    done = slot
            except Exception:
                logging.exception("AQT 极值策略本轮评估异常")
            stopping.wait(min(10.0, max(0.25, (slot + MINUTE - self.clock()) / 1000.0)))


def start(ledger, stopping: threading.Event) -> None:
    worker = AqtWorker(ledger)
    threading.Thread(target=worker.run, args=(stopping,), daemon=True, name="aqt-extreme-paper").start()
