"""Compare BTC index minute-open outcomes with first-received quotes in two exact second pairs."""
import argparse
import csv
import gzip
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from statistics import median

BJ = timezone(timedelta(hours=8))
GRID, EXPIRY = 600, 300  # seconds


def label(seconds):
    return datetime.fromtimestamp(seconds, BJ).isoformat(timespec="seconds")


def rows(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def price(raw):
    value = Decimal(raw)
    if not value.is_finite() or value <= 0:
        raise ValueError("Invalid index price")
    return value


def read_quotes(path):
    result = {}
    for row in rows(path):
        if row.get("symbol", "BTCUSDT") != "BTCUSDT":
            continue
        sec = int(row["sec"])
        tick_at = int(row["tick_at"])
        if tick_at // 1000 != sec:
            raise ValueError("tick_at must fall in its UTC Unix second bucket")
        if sec in result:
            raise ValueError("The snapshot must contain the ledger's first-received quote per second")
        result[sec] = price(row["price"])
    if not result:
        raise ValueError("No BTC second quotes")
    return result


def read_opens(path):
    result = {}
    for row in rows(path):
        if row.get("symbol", "BTCUSDT") != "BTCUSDT":
            continue
        ms = int(row["time"])
        if ms % 60000:
            raise ValueError("Nonaligned M1 timestamp")
        if ms//1000 in result:
            raise ValueError("Duplicate M1 candle")
        result[ms//1000] = price(row["open"])
    return result


def outcome(entry, exit_price):
    if entry is None or exit_price is None:
        return None
    return (exit_price > entry) - (exit_price < entry)


def deltas(values):
    return {"median_points": str(median(values)), "max_points": str(max(values))} if values else None


def compare(opens, quotes, start, end):
    # Both variants must fit completely in the identical extraction window. No target may borrow
    # a quote from an adjacent second, including when exactly one side is absent.
    grid = list(range((start + GRID-1)//GRID*GRID, end-EXPIRY-4, GRID))
    details = []
    for d in grid:
        o, c = opens.get(d), opens.get(d+EXPIRY)
        record = {"decision": label(d), "proxy": outcome(o,c), "quotes": {}}
        for offset in (1,4):
            a, b = quotes.get(d+offset), quotes.get(d+EXPIRY+offset)
            record["quotes"][offset] = dict(side=outcome(a,b),entry_missing=a is None,exit_missing=b is None,
                                             entry_delta=abs(a-o) if a is not None and o is not None else None,
                                             exit_delta=abs(b-c) if b is not None and c is not None else None)
        details.append(record)
    report = {"window_start":label(start),"window_end_exclusive":label(end),"grid_points":len(grid),
              "first_decision":details[0]["decision"] if details else None,
              "last_decision":details[-1]["decision"] if details else None,
              "missing_minute_pairs":sum(r["proxy"] is None for r in details),"offsets":{}}
    for off in (1,4):
        valid = [r for r in details if r["proxy"] is not None and r["quotes"][off]["side"] is not None]
        cells = [[0]*3 for _ in range(3)]
        for r in valid:
            cells[r["proxy"]+1][r["quotes"][off]["side"]+1] += 1
        report["offsets"][off] = dict(pairs=len(valid), excluded=len(grid)-len(valid),
            entry_missing=sum(r["quotes"][off]["entry_missing"] for r in details),
            exit_missing=sum(r["quotes"][off]["exit_missing"] for r in details),
            both_missing=sum(r["quotes"][off]["entry_missing"] and r["quotes"][off]["exit_missing"] for r in details),
            directions_same=sum(cells[i][i] for i in range(3)),
            up_down_flips=cells[0][2]+cells[2][0],
            tie_changes=cells[0][1]+cells[1][0]+cells[1][2]+cells[2][1],
            matrix_down_tie_up=cells,
            entry_abs_delta=deltas([r["quotes"][off]["entry_delta"] for r in valid]),
            exit_abs_delta=deltas([r["quotes"][off]["exit_delta"] for r in valid]))
    common = [r for r in details if r["proxy"] is not None and all(r["quotes"][off]["side"] is not None for off in (1,4))]
    report["both_offsets_paired"] = len(common)
    report["actual_sides_changed_between_offsets"] = sum(r["quotes"][1]["side"]!=r["quotes"][4]["side"] for r in common)
    report["decisions"] = [dict(time=r["decision"],minute=r["proxy"],plus1=r["quotes"][1]["side"],
                                plus4=r["quotes"][4]["side"]) for r in details]
    return report


def unix(text):
    dt=datetime.fromisoformat(text)
    if dt.tzinfo is None or dt.microsecond:
        raise ValueError("Use ISO time with a timezone, aligned to seconds")
    return int(dt.timestamp())


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticks",type=Path,required=True)
    parser.add_argument("--minutes",type=Path,required=True)
    parser.add_argument("--start",type=unix,help="Inclusive extraction boundary; defaults to earliest BTC quote second")
    parser.add_argument("--end",type=unix,help="Exclusive extraction boundary; defaults to last BTC quote second + 1")
    args=parser.parse_args()
    ticks=read_quotes(args.ticks)
    print(json.dumps(compare(read_opens(args.minutes),ticks,
                             min(ticks) if args.start is None else args.start,
                             max(ticks)+1 if args.end is None else args.end),indent=2))
