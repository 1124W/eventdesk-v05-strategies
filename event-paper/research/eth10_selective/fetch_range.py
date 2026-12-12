"""Download Binance USD-M daily data with resumable per-file checksum verification."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
import shutil
import threading
import time

import requests

BASE = "https://data.binance.vision/data/futures/um/daily/"
MIRROR = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/futures/um/daily/"
local = threading.local()


def session(direct):
    if not hasattr(local, "clients"):
        local.clients = {}
    if direct not in local.clients:
        client = requests.Session()
        client.trust_env = not direct
        client.headers.update({"User-Agent": "ETH10-research/1.0"})
        local.clients[direct] = client
    return local.clients[direct]


def transfer(dest, path, roots):
    target = dest / path
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = target.with_suffix(".part")
    cached = next((root / path for root in roots if (root / path).is_file()), None)
    for attempt in range(7):
        try:
            url = (BASE if attempt % 2 == 0 else MIRROR) + path.as_posix()
            client = session(direct=attempt % 2 == 0)
            with client.get(url + ".CHECKSUM", timeout=(10, 25)) as res:
                res.raise_for_status()
                expected = res.text.strip().split()[0].lower()
                if len(expected) != 64:
                    raise ValueError("Invalid official checksum")
            h = sha256()
            if cached:
                with cached.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1 << 20), b""):
                        h.update(chunk)
                if h.hexdigest() == expected:
                    shutil.copyfile(cached, scratch)
                    scratch.replace(target)
                    return
                h = sha256()
                cached = None
            with client.get(url, stream=True, timeout=(12, 35)) as res:
                res.raise_for_status()
                with scratch.open("wb") as out:
                    for chunk in res.iter_content(1 << 18):
                        out.write(chunk)
                        h.update(chunk)
            if h.hexdigest() != expected:
                raise ValueError("Archive checksum mismatch")
            scratch.replace(target)
            return
        except (OSError, requests.RequestException, ValueError, IndexError) as err:
            if attempt == 6:
                raise RuntimeError(f"{path}: {err}") from err
            time.sleep(min(10, 2 ** attempt))


def inputs(symbol, day):
    return [Path(f"klines/{symbol}/1m/{symbol}-1m-{day}.zip"),
            Path(f"metrics/{symbol}/{symbol}-metrics-{day}.zip"),
            Path(f"aggTrades/{symbol}/{symbol}-aggTrades-{day}.zip")]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archives", required=True, type=Path)
    p.add_argument("--cache", action="append", type=Path, default=[])
    p.add_argument("--start", type=date.fromisoformat, required=True)
    p.add_argument("--end", type=date.fromisoformat, required=True)
    p.add_argument("--jobs", type=int, default=12)
    args = p.parse_args()
    paths = [path for i in range((args.end-args.start).days) for sym in ("BTCUSDT","ETHUSDT")
             for path in inputs(sym, args.start + timedelta(days=i))]
    missing = [p for p in paths if not (args.archives / p).exists()]
    failures = []
    print(f"{len(paths)} required, {len(missing)} to fetch", flush=True)
    with ThreadPoolExecutor(args.jobs) as pool:
        futures = {pool.submit(transfer, args.archives, path, args.cache): path for path in missing}
        for i, fut in enumerate(as_completed(futures), 1):
            try:
                fut.result()
            except Exception as err:
                print("FAILED", err, flush=True)
                failures.append(str(err))
            if i % 60 == 0:
                print(f"{i}/{len(missing)} ({len(failures)} failures), last: {futures[fut]}", flush=True)
    if failures:
        raise SystemExit(f"{len(failures)} unresolved archives")
    print("ALL ARCHIVES READY", flush=True)


if __name__ == "__main__":
    main()
