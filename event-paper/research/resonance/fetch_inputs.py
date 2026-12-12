"""下载并冻结两家交易所各自的公开 M1 行情，输出规范 CSV 和来源清单。"""

import argparse
import csv
import gzip
import hashlib
import io
import json
import math
import os
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BINANCE = "https://data.binance.vision/data/spot"
HIBT = "https://fapi.hibt0.com/open-api/v2/market/indexCandle"
M = 60_000
SYMBOLS = ("BTCUSDT", "ETHUSDT")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fetch(url, maximum):
    request = Request(url, headers={"User-Agent": "ArcEvent-Research/1"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=35) as resp:
                data = resp.read(maximum + 1)
            if len(data) > maximum:
                raise ValueError(f"Unexpected response size: {url}")
            return data
        except (OSError, URLError) as exc:
            if isinstance(exc, HTTPError) and exc.code < 500 and exc.code != 429:
                raise
            if attempt == 2:
                raise
            time.sleep(2**attempt)


def iso(ts):
    return datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat(timespec="minutes")


def validated(row):
    t, o, h, l, c = row
    t = int(t)
    prices = tuple(map(float, (o, h, l, c)))
    if (
        t % M
        or not all(math.isfinite(x) for x in prices)
        or not 0 < prices[2] <= min(prices[0], prices[3]) <= max(prices[0], prices[3]) <= prices[1]
    ):
        raise ValueError(f"Invalid candle at {t}")
    return (t, *prices)


def spans(start, end):
    # 完整月份从官方月归档取，最后一个未结束月份从已发布的日归档取。
    cursor = datetime.fromtimestamp(start / 1000, timezone.utc).replace(day=1, hour=0, minute=0)
    until = datetime.fromtimestamp(end / 1000, timezone.utc)
    while cursor < until:
        following = cursor.replace(year=cursor.year + (cursor.month == 12), month=cursor.month % 12 + 1)
        if following <= until:
            yield "monthly", cursor.strftime("%Y-%m")
        else:
            while cursor < until:
                yield "daily", cursor.strftime("%Y-%m-%d")
                cursor += timedelta(days=1)
        cursor = following


def archive(args):
    cache, symbol, period, date = args
    name = f"{symbol}-1m-{date}"
    url = f"{BINANCE}/{period}/klines/{symbol}/1m/{name}.zip"
    path = cache / (name + ".zip")
    check = path.with_suffix(".zip.CHECKSUM")
    if not check.exists():
        check.write_bytes(fetch(url + ".CHECKSUM", 2048))
    digest = check.read_text(encoding="ascii").split()[0].lower()
    if not path.exists() or sha(path.read_bytes()) != digest:
        raw = fetch(url, 32_000_000)
        if sha(raw) != digest:
            raise ValueError(f"Official SHA-256 mismatch: {url}")
        path.write_bytes(raw)
    return {"url": url, "sha256": digest}


def binance(symbol, windows, start, end, cache):
    def sources_for_window(item):
        period, date = item
        try:
            return [archive((cache, symbol, period, date))]
        except HTTPError as exc:
            if period != "monthly" or exc.code != 404:
                raise OSError(f"{exc.code}: {exc.url}") from exc
        # 月归档发布有时晚于月末，使用同所逐日归档补齐。
        current = datetime.strptime(date, "%Y-%m").replace(tzinfo=timezone.utc)
        month = current.month
        result = []
        while current.month == month and current.timestamp() * 1000 < end:
            if (current + timedelta(days=1)).timestamp() * 1000 > start:
                result.append(archive((cache, symbol, "daily", current.strftime("%Y-%m-%d"))))
            current += timedelta(days=1)
        return result

    with ThreadPoolExecutor(3) as pool:
        sources = [s for group in pool.map(sources_for_window, windows) for s in group]

    def rows():
        for source in sources:
            path = cache / source["url"].split("/")[-1]
            with zipfile.ZipFile(path) as z, z.open(path.stem + ".csv") as raw:
                for record in csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig")):
                    if record[0] in ("open_time", "openTime"):
                        continue
                    stamp = int(record[0])
                    scale = 1000 if stamp >= 10**14 else 1
                    stamp //= scale
                    if start <= stamp < end:
                        if int(record[6]) // scale != stamp + M - 1:
                            raise ValueError(f"Inconsistent Binance close time {stamp}")
                        yield validated((stamp, *record[1:5]))

    return rows(), sources


def hibt(symbol, start, end, seed):
    candles = {}
    sources = []
    if seed:
        # 可选的旧归档必须有配套来源、交易所、品种与 SHA-256 校验信息。
        meta = json.loads(seed.with_suffix(".json").read_text(encoding="utf-8-sig"))
        if (
            meta["exchange"] != "hibt"
            or meta["symbol"] != symbol
            or meta["source_url"] != HIBT
            or meta["price_basis"] != "hibt_index"
            or meta["sha256"] != sha(seed.read_bytes())
        ):
            raise ValueError("Seed identity or checksum mismatch")
        with seed.open(encoding="utf-8-sig", newline="") as f:
            for v in csv.DictReader(f):
                bar = validated((v["ts"], v["open"], v["high"], v["low"], v["close"]))
                if start <= bar[0] < end:
                    candles[bar[0]] = bar
        sources.append({"seed": seed.name, "url": HIBT, "sha256": meta["sha256"]})
    cursor = end - M
    while cursor >= start:
        query = urlencode(
            dict(symbol=symbol.lower().replace("usdt", "_usdt"), type="M1", start=cursor, limit=5000)
        )
        raw = fetch(HIBT + "?" + query, 2_000_000)
        payload = json.loads(raw)
        if payload.get("code") != 0 or not isinstance(payload.get("data"), list):
            raise ValueError("Invalid HiBT indexCandle response")
        batch = payload["data"]
        sources.append({"url": HIBT + "?" + query, "sha256": sha(raw), "rows": len(batch)})
        if len(batch) <= 1:
            # 更早时接口只返回一个点，不能当作连续历史，也不按每分钟发送数十万次请求。
            break
        page = [validated((v[4], *v[:4])) for v in batch]
        if any(row[0] > cursor for row in page):
            raise ValueError("HiBT returned a candle after requested cursor")
        for bar in page:
            if bar[0] < start:
                continue
            if bar[0] in candles and bar != candles[bar[0]]:
                raise ValueError(f"HiBT archived/live OHLC conflict at {bar[0]}")
            candles[bar[0]] = bar
        cursor = min(row[0] for row in page) - M
        time.sleep(0.3)
    return (candles[t] for t in sorted(candles)), sources


def save(out, exchange, symbol, rows, sources):
    filename = f"{exchange}-{symbol}-1m.csv.gz"
    path = out / filename
    tmp = path.with_suffix(".tmp")
    count, first, last = 0, None, None
    with tmp.open("wb") as f, gzip.GzipFile(fileobj=f, filename="", mode="wb", mtime=0) as z:
        with io.TextIOWrapper(z, encoding="ascii", newline="") as stream:
            w = csv.writer(stream, lineterminator="\n")
            w.writerow(("ts", "open", "high", "low", "close"))
            for row in rows:
                if last is not None and row[0] <= last:
                    raise ValueError(f"Unordered {filename} candle")
                w.writerow(row)
                first, last, count = (row[0] if first is None else first), row[0], count + 1
    if not count:
        raise ValueError(f"Empty dataset {filename}")
    os.replace(tmp, path)
    result = dict(
        exchange=exchange,
        symbol=symbol,
        file=filename,
        sha256=sha(path.read_bytes()),
        count=count,
        first=iso(first),
        last=iso(last),
        sources=sources,
    )
    print(filename, count, iso(first), iso(last), flush=True)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--end", default="2026-12-07", help="UTC 截止日 00:00，不纳入该分钟或之后的行情")
    p.add_argument("--days", type=int, default=365)
    p.add_argument("--hibt-btc-seed", type=Path)
    args = p.parse_args()
    end = int(datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
    if end > time.time() * 1000 or args.days <= 0:
        p.error("截止日须已结束、天数须为正数")
    # 多取一天专供预热，报表只统计所选窗口之内的交易。
    start = end - (args.days + 1) * 86400000
    args.out.mkdir(parents=True, exist_ok=True)
    cache = args.out / "binance-archives"
    cache.mkdir(exist_ok=True)

    def produce(market):
        exchange, symbol = market
        cached = args.out / f"{exchange}-{symbol}.json"
        if cached.exists():
            known = json.loads(cached.read_text(encoding="utf-8"))
            if (
                known["request_start_ms"] == start
                and known["request_end_ms"] == end
                and sha((args.out / known["file"]).read_bytes()) == known["sha256"]
            ):
                return known
        if exchange == "binance":
            rows, sources = binance(symbol, list(spans(start, end)), start, end, cache)
        else:
            rows, sources = hibt(symbol, start, end, args.hibt_btc_seed if symbol == "BTCUSDT" else None)
        item = save(args.out, exchange, symbol, rows, sources)
        item.update(request_start_ms=start, request_end_ms=end)
        cached.write_text(json.dumps(item, ensure_ascii=False, indent=2), encoding="utf-8")
        return item

    markets = [(ex, sym) for ex in ("hibt", "binance") for sym in SYMBOLS]
    with ThreadPoolExecutor(4) as pool:
        datasets = list(pool.map(produce, markets))
    manifest = {"end_utc": iso(end), "days": args.days, "datasets": datasets}
    tmp = args.out / "inputs.tmp"
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, args.out / "inputs.json")


if __name__ == "__main__":
    main()
