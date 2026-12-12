"""Closed Binance spot, premium and realized funding data for the paired model."""
import json
import math
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .features import MINUTE, SYMBOLS, prices, timestamp

SPOT_HOSTS = ("https://api.binance.com", "https://data-api.binance.vision")
FUTURES_HOSTS = ("https://fapi.binance.com", "https://www.binance.com")
MAX_BYTES = 1_500_000


class MarketDataError(ValueError):
    """No complete, verified input window is available for this signal."""


def get_public(path, params, hosts, validate):
    for host in hosts:
        request = Request(host + path + "?" + urlencode(params),
                          headers={"Accept": "application/json", "User-Agent": "ArcMarket/1.0"})
        try:
            with urlopen(request, timeout=4) as response:
                body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise ValueError("Exchange response exceeded the row budget")
            rows = json.loads(body)
            if not isinstance(rows, list) or not rows:
                raise ValueError("Expected public market rows")
            return validate(rows)
        except (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError, OverflowError):
            continue
    raise MarketDataError(f"Official endpoints returned no valid {path} window for {params['symbol']}")


def minutes(raw, signal, first, spot):
    if not isinstance(raw, list) or not raw or len(raw) > 1000:
        raise ValueError("Invalid kline response")
    result = {}
    for row in raw:
        stamp = timestamp(row[0])
        if stamp + MINUTE > signal or stamp < first:
            continue
        if (len(row) != 12 or stamp % MINUTE or stamp in result
                or timestamp(row[6]) != stamp + MINUTE - 1):
            raise ValueError("Invalid or duplicate closed kline")
        prices(row, signed=not spot)
        if spot:
            if not all(math.isfinite(v) and v >= 0 for v in (float(row[i]) for i in (5, 7, 8, 9))):
                raise ValueError("Invalid traded volume or order flow")
        result[stamp] = row
    return result


def continuous(by_time, signal, minimum):
    stamps = sorted(by_time)[-1000:]
    if (len(stamps) < minimum or
            any(stamp != signal - (len(stamps) - i) * MINUTE for i, stamp in enumerate(stamps))):
        raise ValueError("Trailing completed minutes are missing")
    return [by_time[t] for t in stamps]


def snapshots(directory, symbol):
    files = []
    for path in directory.glob(f"{symbol}-*.json"):
        value = path.stem.removeprefix(symbol + "-")
        if value.isascii() and value.isdecimal():
            files.append((int(value), path))
    return sorted(files, reverse=True)


def load_cache(directory, symbol, signal):
    for last, path in snapshots(directory, symbol):
        if not 0 <= signal - MINUTE - last <= 300 * MINUTE:
            continue
        try:
            if path.stat().st_size > MAX_BYTES:
                continue
            raw = json.loads(path.read_bytes())
            rows = minutes(raw, last + MINUTE, last - 999 * MINUTE, spot=True)
            continuous(rows, last + MINUTE, 600)
            return rows
        except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError):
            continue
    return {}


def store_cache(directory, symbol, signal, rows):
    # Separate version names prevent an older overlapping run from rolling the cache back.
    target = directory / f"{symbol}-{signal - MINUTE}.json"
    with tempfile.NamedTemporaryFile(dir=directory, prefix=f".{symbol}-", suffix=".part",
                                     delete=False, mode="w", encoding="ascii") as stream:
        temporary = Path(stream.name)
        try:
            json.dump(rows, stream, separators=(",", ":"), allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    for _, old in snapshots(directory, symbol)[2:]:
        old.unlink(missing_ok=True)


def spot_rows(symbol, signal, directory):
    params = {"symbol": symbol, "interval": "1m", "endTime": signal - 1, "limit": 1000}
    cached = load_cache(directory, symbol, signal)
    if cached:
        last = max(cached)
        if last == signal - MINUTE:
            return continuous(cached, signal, 600)
        first = last - MINUTE
        def merge(fresh):
            received = minutes(fresh, signal, first, spot=True)
            return continuous({**cached, **received}, signal, 600)
        try:
            rows = get_public("/api/v3/klines", {**params, "startTime": first}, SPOT_HOSTS, merge)
        except MarketDataError:
            rows = None
    else:
        rows = None
    if rows is None:
        def rebuild(fresh):
            return continuous(minutes(fresh, signal, signal - 1000 * MINUTE, spot=True), signal, 600)
        rows = get_public("/api/v3/klines", params, SPOT_HOSTS, rebuild)
    store_cache(directory, symbol, signal, rows)
    return rows


def premium_rows(symbol, signal):
    params = {"symbol": symbol, "interval": "1m", "endTime": signal - 1, "limit": 120}
    def validate(raw):
        observed = minutes(raw, signal, signal - 120 * MINUTE, spot=False)
        # Input features require precisely the trailing 60. Earlier returned minutes are optional.
        continuous({t: row for t, row in observed.items() if t >= signal-60*MINUTE}, signal, 60)
        return [observed[t] for t in sorted(observed)]
    return get_public("/fapi/v1/premiumIndexKlines", params, FUTURES_HOSTS, validate)


def funding_rows(symbol, signal):
    first, last = signal - 4*24*60*MINUTE, signal - MINUTE
    params = {"symbol": symbol, "startTime": first, "endTime": last, "limit": 100}
    def validate(raw):
        values = {}
        for row in raw:
            if row["symbol"] != symbol:
                raise ValueError("Funding symbol mismatch")
            stamp = timestamp(row["fundingTime"])
            if not first <= stamp <= last:
                continue
            if stamp in values or not math.isfinite(float(row["fundingRate"])):
                raise ValueError("Invalid realized funding observation")
            values[stamp] = row
        if len(values) < 3 or last - max(values) > 24*60*MINUTE:
            raise ValueError("Published funding history incomplete or stale")
        return [values[t] for t in sorted(values)]
    return get_public("/fapi/v1/fundingRate", params, FUTURES_HOSTS, validate)


def fetch_inputs(signal_ms, cache_dir):
    """Return raw (spot, premium, funding) dicts for BTC and ETH, or raise ValueError."""
    if (isinstance(signal_ms, bool) or not isinstance(signal_ms, int) or signal_ms <= 0
            or signal_ms % MINUTE or signal_ms > time.time_ns() // 1_000_000):
        raise MarketDataError("Signal must be a completed exchange-minute boundary")
    directory = Path(cache_dir)
    directory.mkdir(parents=True, exist_ok=True)
    spot, premium, funding = {}, {}, {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = []
        for symbol in SYMBOLS:
            jobs.append((spot, symbol, pool.submit(spot_rows, symbol, signal_ms, directory)))
            jobs.append((premium, symbol, pool.submit(premium_rows, symbol, signal_ms)))
            jobs.append((funding, symbol, pool.submit(funding_rows, symbol, signal_ms)))
        for output, symbol, job in jobs:
            output[symbol] = job.result()
    return spot, premium, funding
