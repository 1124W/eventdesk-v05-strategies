"""补取模拟订单的 HiBT 同源指数报价，缺价时保留原订单继续等待。"""
import logging
import os
import sqlite3
import threading
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from ledger import HIBT_GENERIC, HIBT_TARGET_SECOND, MINUTE, QUOTE_GRACE_MS, Problem, now_ms
from market import CandleCache

PREVIOUS_CLOSE = "HiBT 指数前一分钟收盘价（补价）"
ARCHIVED_SECOND = "HiBT 指数目标秒首条报价（归档）"
MINUTE_OPEN = "HiBT 指数目标分钟开盘价"


def archive_for(ledger):
    if os.name == "nt":
        return Path(ledger.filename).resolve().parent.parent / "history" / "hibt-seconds.sqlite"
    return Path("/var/lib/arc-paper-history/hibt-seconds.sqlite")


def second_quote(db, symbol, target, basis):
    sec = target // 1000
    row = db.execute("SELECT price,tick_at FROM tick WHERE symbol=? AND sec=?", (symbol,sec)).fetchone()
    if row is None:
        return None
    price, stamp = row
    if not sec*1000 <= stamp < (sec+1)*1000 or not Decimal(price).is_finite() or Decimal(price) <= 0:
        raise ValueError("HiBT 目标秒归档报价无效")
    return {"price":price, "tick_at":stamp, "basis":basis}


def previous_close(bars, target):
    boundary = target // MINUTE * MINUTE
    for bar in bars:
        if bar["time"] == boundary-MINUTE:
            price = Decimal(str(bar["close"]))
            if not price.is_finite() or price <= 0:
                raise ValueError("HiBT 历史指数分钟收盘价无效")
            return {"price":str(price), "tick_at":boundary-1, "basis":PREVIOUS_CLOSE}
    return None


def resolve_quote(ledger, archive_path, cache, symbol, target, *, now=None):
    """优先精确到目标秒。只允许紧邻且已结束的官方 M1 补价。"""
    now = now_ms() if now is None else now
    if now < target:
        return None
    with ledger.connection() as db:
        quote = second_quote(db,symbol,target,HIBT_TARGET_SECOND)
    if quote or now < target+QUOTE_GRACE_MS:
        return quote
    if archive_path.is_file():
        with closing(sqlite3.connect(archive_path.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as archive:
            quote = second_quote(archive,symbol,target,ARCHIVED_SECOND)
        if quote:
            return quote
    # 行情接收器会接纳迟到 60 秒的精确指数；等这个窗口结束才采用分钟补价。
    if now < (target//1000+1)*1000+60_000:
        return None
    boundary = target//MINUTE*MINUTE
    packet = cache.get(symbol, "M1", 500, start=boundary)
    return None if packet["stale"] else previous_close(packet["bars"], target)


def reconcile(ledger, archive_path, cache, now, after=""):
    # 游标轮询让长期缺价的订单也不会阻塞后面订单；每轮最多发八次历史请求。
    target_col = "CASE status WHEN 'open' THEN expire_time ELSE entry_time END"
    with ledger.connection() as db:
        rows = db.execute(f"""SELECT id,status,symbol,{target_col} AS target FROM orders
            WHERE id>? AND status IN ('pending','open') AND {HIBT_GENERIC} AND {target_col}<=?
            ORDER BY id LIMIT 8""", (after,now-QUOTE_GRACE_MS)).fetchall()
    for row in rows:
        try:
            quote = resolve_quote(ledger,archive_path,cache,row["symbol"],row["target"],now=now)
            if quote is None:
                continue
            with ledger.connection(write=True) as db:
                current = db.execute(f"""SELECT * FROM orders WHERE id=? AND status=? AND symbol=?
                    AND {target_col}=? AND {HIBT_GENERIC}""",
                    (row["id"],row["status"],row["symbol"],row["target"])).fetchone()
                if current is not None:
                    # 历史查询期间可能收到目标秒报价，写入前再核对一次本地行情。
                    hot = second_quote(db,row["symbol"],row["target"],HIBT_TARGET_SECOND)
                    ledger.apply_index_quote(db,current,hot or quote)
        except (Problem, sqlite3.Error, OSError, ValueError, ArithmeticError):
            logging.warning("暂未核实 %s 在 %d 的 HiBT 指数价格，下轮重试",row["symbol"],row["target"])
    return rows[-1]["id"] if len(rows)==8 else ""


def start(ledger, stopping):
    def run():
        cache, archive, after = CandleCache(), archive_for(ledger), ""
        while not stopping.is_set():
            try:
                after = reconcile(ledger,archive,cache,now_ms(),after)
            except Exception:
                logging.exception("HiBT 补价查询中断，下轮重试")
            stopping.wait(5)
    threading.Thread(target=run, name="hibt-price-recovery", daemon=True).start()
