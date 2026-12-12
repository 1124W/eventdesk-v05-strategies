"""Read exact, completed HiBT BTC index minute closes around a stored publication time."""
import csv
import gzip
import hashlib
import logging
import math
from functools import lru_cache
from pathlib import Path

from ledger import MINUTE, Problem, now_ms


ARCHIVE = "BTCUSDT-index-M1-recent.csv.gz"
ARCHIVE_SHA = "95cd100cb3405d0ab91050f3ae79cbc80739cef3c3690ce3809932e398529059"
HORIZONS = (0, 5, 30, 60)


@lru_cache(maxsize=1)
def frozen_closes():
    installed = Path(__file__).with_name(ARCHIVE)
    path = installed if installed.is_file() else Path(__file__).resolve().parents[2] / "outputs/hibt_history" / ARCHIVE
    try:
        if hashlib.sha256(path.read_bytes()).hexdigest() != ARCHIVE_SHA:
            raise ValueError("Unexpected archive digest")
        with gzip.open(path,"rt",encoding="utf-8-sig",newline="") as source:
            return {int(row["time"])+MINUTE:float(row["close"]) for row in csv.DictReader(source)}
    except (OSError,ValueError,EOFError):
        logging.warning("Pinned HiBT minute archive unavailable; using public candle history")
        return {}


def reaction(monitor, candles, article_id, *, clock=now_ms, archive=frozen_closes):
    if not isinstance(article_id,str) or len(article_id)!=64 or any(ch not in "0123456789abcdef" for ch in article_id):
        raise Problem(400,"新闻编号无效")
    if monitor is None:
        raise Problem(503,"新闻数据暂不可用")
    article = monitor.article(article_id)
    if article is None:
        raise Problem(404,"未找到这篇已采集新闻")
    now = clock()
    published = article["published_at"]
    points = []
    missing = {}
    for minutes in HORIZONS:
        target = published + minutes*MINUTE if published is not None else None
        row = dict(minutes=minutes,target_at=target,price_at=None,price=None,change_pct=None,source=None,
                   status="unknown_time" if target is None else "pending")
        points.append(row)
        if target is None or target > now:
            continue
        # A candle labelled 12:00 closes at 12:01. The partial minute containing the news is excluded.
        boundary = target//MINUTE*MINUTE
        price = archive().get(boundary)
        if price is not None:
            row.update(status="available",price=price,price_at=boundary,source="frozen_m1")
        else:
            row["status"] = "missing"
            missing[boundary] = row
    if missing:
        # A single request spans all four horizons, including feeds that use an exclusive start cursor.
        try:
            packet = candles.get("BTCUSDT","M1",65,start=max(missing))
            for candle in packet["bars"]:
                boundary = candle["time"] + MINUTE
                row = missing.get(boundary)
                price = candle["close"]
                if row is not None and boundary <= min(now,packet["fetched_at"]) and math.isfinite(price) and price > 0:
                    row.update(status="available",price=price,price_at=boundary,source="public_m1")
            if packet.get("stale"):
                for row in missing.values():
                    if row["price"] is None:
                        row["status"] = "unavailable"
        except (Problem,OSError,ValueError):
            for row in missing.values():
                row["status"] = "unavailable"
    base = points[0]["price"]
    if base is not None:
        for row in points:
            if row["price"] is not None:
                row["change_pct"] = (row["price"] / base - 1) * 100
    return dict(article,as_of=now,symbol="BTCUSDT",basis="截至目标时点已收盘的 HiBT 指数 1 分钟 K 线",
                points=points)
