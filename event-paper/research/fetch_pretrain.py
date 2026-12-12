"""Verify Binance's public monthly checksums and build the BTCUSDT spot M1 training file."""
import argparse
import csv
import gzip
import hashlib
import json
import math
import os
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import requests


BASE = "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1m/"
# Last complete calendar month before the HiBT validation and live tests.
END = int(datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp() * 1000)
CACHE = Path(tempfile.gettempdir()) / "arc-event-pretrain"


def archive(directory, month):
    name = f"BTCUSDT-1m-{month}.zip"
    path = directory / name
    for attempt in range(4):
        try:
            with requests.Session() as session:
                check = session.get(BASE + name + ".CHECKSUM", timeout=20)
                check.raise_for_status()
                wanted, filename = check.text.strip().split()
                if filename.lstrip("*") != name or len(wanted) != 64:
                    raise ValueError("Unexpected checksum file for " + name)
                if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == wanted:
                    return path, wanted
                result = session.get(BASE + name, timeout=(10, 50))
                result.raise_for_status()
                if hashlib.sha256(result.content).hexdigest() != wanted:
                    raise ValueError("Archive SHA256 mismatch for " + name)
                tmp = path.with_suffix(".part")
                tmp.write_bytes(result.content)
                os.replace(tmp, path)
                return path, wanted
        except (requests.RequestException, ValueError):
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def build(directory):
    import io
    directory.mkdir(parents=True, exist_ok=True)
    months = [f"{year}-{month:02}" for year in range(2017, 2027) for month in range(1, 13)
              if (2017, 8) <= (year, month) <= (2026, 10)]
    output = directory / "BTCUSDT-spot-pretrain.csv.gz"
    tmp = output.with_suffix(".part")
    manifest = []
    prev = first = None
    count = missing = irregular = 0
    with ThreadPoolExecutor(max_workers=4) as pool, gzip.open(tmp, "wt", encoding="ascii", newline="", compresslevel=2) as dst:
        writer = csv.writer(dst, lineterminator="\n")
        writer.writerow(("time", "open", "high", "low", "close"))
        for path, checksum in pool.map(lambda month: archive(directory, month), months):
            start_count = count
            with zipfile.ZipFile(path) as z, z.open(path.stem + ".csv") as source:
                for row in csv.reader(io.TextIOWrapper(source, encoding="ascii", newline="")):
                    stamp = int(row[0])
                    close = int(row[6])
                    # Newer public spot archives use microseconds. Early archives contain
                    # genuine partial and off-grid bars around interruptions, which are excluded.
                    if stamp >= 10**15:
                        if stamp % 1000:
                            irregular += 1
                            continue
                        stamp, close = stamp // 1000, close // 1000
                    if stamp >= END:
                        break
                    if stamp % 60000 or close != stamp + 59999:
                        irregular += 1
                        continue
                    if prev is not None and stamp <= prev:
                        raise ValueError(f"Misordered candle at {path.name} {stamp}")
                    o, h, l, c = map(float, row[1:5])
                    if not (0 < l <= min(o, c) <= max(o, c) <= h and math.isfinite(h)):
                        raise ValueError(f"Invalid candle at {path.name} {stamp}")
                    if prev is not None:
                        missing += (stamp - prev) // 60000 - 1
                    if first is None:
                        first = stamp
                    prev = stamp
                    count += 1
                    writer.writerow((stamp, *row[1:5]))
            manifest.append(dict(url=BASE + path.name, sha256=checksum, included=count-start_count))
            if len(manifest) % 12 == 0:
                print(f"{len(manifest)}/{len(months)} months, {count:,} minutes", flush=True)
    if not count:
        raise ValueError("Empty pretraining corpus")
    os.replace(tmp, output)
    meta = dict(source="Binance spot BTCUSDT M1", rows=count, missing_minutes=missing, excluded_nonstandard_rows=irregular,
                first_utc=datetime.fromtimestamp(first/1000, timezone.utc).isoformat(),
                last_utc=datetime.fromtimestamp(prev/1000, timezone.utc).isoformat(), archives=manifest)
    (directory / "manifest.json").write_text(json.dumps(meta, indent=2), encoding="utf8")
    print(f"{output} | {count:,} minutes | {missing:,} missing", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=CACHE)
    build(parser.parse_args().cache)
