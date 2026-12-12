"""Archive the closed BTC index M1 candles available through HiBT's bulk interface."""
import argparse
import csv
import gzip
import hashlib
import io
import json
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import requests

ENDPOINT = "https://fapi.hibt0.com/open-api/v2/market/indexCandle"
BJ = timezone(timedelta(hours=8))
MINUTE = 60_000
BATCH = 5000
PROJECT = Path(__file__).resolve().parents[2]
DEFAULT_DIR = PROJECT / "outputs" / "hibt_history"
BOUNDARY = PROJECT / "outputs" / "hibt_acceptance_20261125" / "history_boundary.json"


def label(stamp):
    return datetime.fromtimestamp(stamp / 1000, BJ).isoformat(timespec="minutes")


def read_page(session, cursor, limit=BATCH):
    params = {"symbol": "btc_usdt", "type": "M1", "start": cursor, "limit": limit}
    for attempt in range(5):
        try:
            response = session.get(ENDPOINT, params=params, timeout=(8, 30))
            if response.status_code == 429:
                time.sleep(max(2 ** attempt, int(response.headers.get("Retry-After", "1"))))
                continue
            response.raise_for_status()
            payload = response.json()
            if payload.get("code") != 0 or not isinstance(payload.get("data"), list):
                raise ValueError("Invalid business status or data format")
            return payload["data"]
        except (requests.Timeout, requests.ConnectionError, requests.HTTPError) as exc:
            if isinstance(exc, requests.HTTPError) and exc.response.status_code < 500:
                raise
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError("Public API rate limit persisted")


def decode(record, cursor):
    o, h, low, c, stamp = record
    stamp = int(stamp)
    if stamp % MINUTE or stamp > cursor:
        raise ValueError(f"Unexpected candle time {stamp} at {cursor}")
    prices = tuple(Decimal(str(value)) for value in (o, h, low, c))
    if not all(value.is_finite() and value > 0 for value in prices):
        raise ValueError(f"Invalid index price at {stamp}")
    if prices[2] > min(prices[0], prices[3]) or prices[1] < max(prices[0], prices[3]):
        raise ValueError(f"Invalid OHLC at {stamp}")
    return stamp, o, h, low, c


def probe(session, stamp):
    data = read_page(session, stamp)
    return {"requested": label(stamp), "limit": BATCH, "rows": len(data),
            "first": data[0] if data else None, "last": data[-1] if data else None}


def archive(destination, end, boundary):
    candles = {}
    pages = []
    cursor = end - MINUTE
    boundary_report = json.loads(boundary.read_text(encoding="utf-8-sig"))
    earliest = boundary_report["earliest_observed"]
    with requests.Session() as session:
        while cursor >= earliest["timestamp_ms"]:
            page = read_page(session, cursor)
            pages.append({"cursor": label(cursor), "rows": len(page)})
            # Old history can be retrieved one minute at a time. Keep those probes
            # separate from the recent bulk archive instead of issuing millions of GETs.
            if len(page) < 2:
                break
            decoded = [decode(record, cursor) for record in page]
            for candle in decoded:
                if candle[0] in candles and candles[candle[0]] != candle:
                    raise ValueError(f"Conflicting candle {candle[0]}")
                candles[candle[0]] = candle
            cursor = min(row[0] for row in decoded) - MINUTE
        if not candles:
            raise RuntimeError("No bulk M1 candles at selected end. Use a recent cutoff or existing archive.")
        times = sorted(candles)
        checks = [probe(session, stamp) for stamp in (
            times[0] - MINUTE, times[0] - 1440 * MINUTE, earliest["timestamp_ms"] - MINUTE,
            earliest["timestamp_ms"], earliest["timestamp_ms"] + MINUTE)]
    gaps = []
    last_contiguous_start = times[0]
    for a, b in zip(times, times[1:]):
        if b - a > MINUTE:
            gaps.append({"first": label(a + MINUTE), "last": label(b - MINUTE),
                         "minutes": (b - a) // MINUTE - 1})
            last_contiguous_start = b
    destination.mkdir(parents=True, exist_ok=True)
    target = destination / "BTCUSDT-index-M1-recent.csv.gz"
    with tempfile.NamedTemporaryFile(dir=destination, suffix=".tmp", delete=False) as raw:
        tmp = Path(raw.name)
        try:
            with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as packed:
                with io.TextIOWrapper(packed, encoding="ascii", newline="") as stream:
                    writer = csv.writer(stream, lineterminator="\n")
                    writer.writerow(("time", "open", "high", "low", "close"))
                    writer.writerows(candles[stamp] for stamp in times)
        except BaseException:
            raw.close()
            tmp.unlink(missing_ok=True)
            raise
    os.replace(tmp, target)
    report = {
        "symbol": "btc_usdt", "feed": "HiBT index price", "period": "M1",
        "endpoint": ENDPOINT, "requested_end_exclusive": label(end),
        "retrieved_at": datetime.now(BJ).isoformat(timespec="seconds"),
        "bulk_first": label(times[0]), "bulk_last": label(times[-1]), "data_rows": len(times),
        "unique_open_times": len(times), "internal_missing_minutes": sum(g["minutes"] for g in gaps),
        "missing_to_requested_end": (end - MINUTE - times[-1]) // MINUTE,
        "gaps": gaps, "last_contiguous_run_begins": label(last_contiguous_start),
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(), "bulk_pages": pages,
        "earliest_observed_single_minute": earliest, "boundary_probes": checks,
        "coverage_note": "CSV contains only returned bulk M1 bars. Historical endpoint probes, including isolated early minutes, are listed separately. No synthetic bars or trade volume.",
    }
    report_path = target.with_name("BTCUSDT-index-M1-recent.manifest.json")
    with tempfile.NamedTemporaryFile(dir=destination, suffix=".tmp", delete=False,
                                     mode="w", encoding="utf-8") as output:
        json.dump(report, output, indent=2, ensure_ascii=False)
        name = output.name
    os.replace(name, report_path)
    print(target, flush=True)
    print(report["bulk_first"], report["bulk_last"], len(times), "rows,", report["internal_missing_minutes"], "missing")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--boundary", type=Path, default=BOUNDARY)
    parser.add_argument("--end", help="Exclusive ISO 8601 timestamp with timezone, on a minute boundary")
    parser.add_argument("--refresh", action="store_true",
                        help="Replace the saved research snapshot with another public API capture")
    args = parser.parse_args()
    end = int(time.time() // 60) * MINUTE
    if args.end:
        chosen = datetime.fromisoformat(args.end)
        if chosen.tzinfo is None or chosen.second or chosen.microsecond:
            parser.error("--end must identify a minute boundary and include the timezone")
        chosen_ms = int(chosen.timestamp() * 1000)
        if chosen_ms > end:
            parser.error("--end must use closed minutes")
        end = chosen_ms
    target = args.cache / "BTCUSDT-index-M1-recent.csv.gz"
    report = target.with_name("BTCUSDT-index-M1-recent.manifest.json")
    if target.exists() and not args.refresh:
        saved = json.loads(report.read_text(encoding="utf-8"))
        if args.end and saved["requested_end_exclusive"] != label(end):
            parser.error("The cached snapshot uses a different cutoff. Choose a new --cache or --refresh.")
        if hashlib.sha256(target.read_bytes()).hexdigest() != saved["sha256"]:
            raise ValueError("Existing archive differs from its manifest")
        print(f"Reusing {target} ({saved['data_rows']} closed candles)")
        return
    archive(args.cache, end, args.boundary)


if __name__ == "__main__":
    main()
