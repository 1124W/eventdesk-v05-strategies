"""Prepare a full-history minute panel with restartable daily aggregation and bounded RAM."""
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
import time

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from prepare import archive, load_day
from features import SYMBOLS, make_panel


def paths(cache, symbol, day):
    stem = f"{symbol}-{day.date()}"
    return cache / (stem + ".bars.parquet"), cache / (stem + ".metrics.parquet")


def aggregate_day(archives, cache, symbol, day):
    bars, metrics = load_day(archives, symbol, day, fetch=False)
    for frame, path in zip((bars, metrics), paths(cache, symbol, day)):
        scratch = path.with_suffix(".tmp")
        frame.to_parquet(scratch, index=True)
        scratch.replace(path)


def aggregate_all(archives, cache, days, jobs, await_archives):
    cache.mkdir(parents=True, exist_ok=True)
    todo = [(sym, day) for day in days for sym in SYMBOLS
            if not all(p.is_file() for p in paths(cache, sym, day))]
    complete = 2 * len(days) - len(todo)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {}
        while todo or futures:
            for sym, day in list(todo):
                if len(futures) >= jobs:
                    break
                try:
                    for kind in ("klines", "metrics", "aggTrades"):
                        archive(archives, kind, sym, day, fetch=False)
                except FileNotFoundError:
                    if await_archives:
                        continue
                    raise
                todo.remove((sym, day))
                futures[pool.submit(aggregate_day, archives, cache, sym, day)] = (sym, day)
            if not futures:
                time.sleep(5)
                continue
            done, _ = wait(futures, return_when=FIRST_COMPLETED)
            for fut in done:
                item = futures.pop(fut)
                try:
                    fut.result()
                except Exception as exc:
                    raise RuntimeError(f"Failed to prepare {item[0]} on {item[1].date()}") from exc
                complete += 1
                if complete % 20 == 0:
                    print(f"Aggregated {complete}/{2*len(days)} symbol-days", flush=True)


def write_panel(cache, days, out):
    # Compute calendar months separately. Two days of prefix supply the 1,440-bar
    # maximum lookback, metric as-of join, and peer features across each month edge.
    scratch = out.with_suffix(".preparing.parquet")
    writer = None
    try:
        for _, group in pd.Series(days, index=days).groupby(days.strftime("%Y-%m"), sort=True):
            first, last = group.iloc[0], group.iloc[-1]
            history = days[(days >= first - pd.Timedelta(days=2)) & (days <= last)]
            bars, metrics = {}, {}
            for sym in SYMBOLS:
                files = [paths(cache, sym, day) for day in history]
                bars[sym] = pd.concat([pd.read_parquet(b) for b, _ in files]).sort_index()
                metrics[sym] = pd.concat([pd.read_parquet(m) for _, m in files]).sort_index()
                if bars[sym].index.has_duplicates or metrics[sym].index.has_duplicates:
                    raise ValueError(f"Duplicate timestamps for {sym} in {first.date()} chunk")
            panel = make_panel(bars, metrics)
            # Raw archive day D ends at D+1 00:00. Preserve that row exactly once.
            panel = panel.loc[(panel.ts > first) & (panel.ts <= last + pd.Timedelta(days=1))]
            batch = pa.Table.from_pandas(panel, preserve_index=False)
            if writer is None:
                writer = pq.ParquetWriter(scratch, batch.schema)
            writer.write_table(batch)
            print(f"Panel through {last.date()}: {len(panel)} rows in this chunk", flush=True)
    finally:
        if writer is not None:
            writer.close()
    scratch.replace(out)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archives", required=True, type=Path)
    p.add_argument("--cache", required=True, type=Path)
    p.add_argument("--from-date", required=True)
    p.add_argument("--until", required=True)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--jobs", type=int, default=2)
    p.add_argument("--wait-for-download", action="store_true")
    args = p.parse_args()
    days = pd.date_range(args.from_date, args.until, freq="D", inclusive="left", tz="UTC")
    if days.empty or not days.equals(days.normalize()):
        p.error("Expected a non-empty range of UTC calendar days")
    aggregate_all(args.archives, args.cache, days, args.jobs, args.wait_for_download)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_panel(args.cache, days, args.output)


if __name__ == "__main__":
    main()
