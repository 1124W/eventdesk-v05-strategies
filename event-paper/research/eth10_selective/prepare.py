"""Build the BTC/ETH minute panel from Binance USD-M daily public archives."""
import argparse
import hashlib
import tempfile
import time
from contextlib import contextmanager
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zipfile import ZipFile

import numpy as np
import pandas as pd

from features import BUCKETS, RATIOS, SYMBOLS, make_panel

BASE = "https://data.binance.vision/data/futures/um/daily"
MINUTE_MS = 60_000


def transfer(url, scratch):
    headers = {"User-Agent": "ETH10-research/1.0"}
    with urlopen(Request(url+".CHECKSUM", headers=headers), timeout=30) as response:
        expected = response.read().decode("ascii").split()[0].lower()
    digest = hashlib.sha256()
    with urlopen(Request(url, headers=headers), timeout=45) as response, scratch.open("wb") as target:
        while chunk := response.read(128*1024):
            target.write(chunk)
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError(f"SHA256 mismatch in {url}")


def archive(root, kind, symbol, day, fetch):
    tag = day.strftime("%Y-%m-%d")
    part = f"klines/{symbol}/1m/{symbol}-1m-{tag}" if kind == "klines" else f"{kind}/{symbol}/{symbol}-{kind}-{tag}"
    path = root / (part + ".zip")
    if path.is_file():
        return path
    if not fetch:
        raise FileNotFoundError(f"Missing USD-M archive: {path}. Supply the file or pass --fetch.")
    url = f"{BASE}/{part}.zip"
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False) as tmp:
        scratch = Path(tmp.name)
    try:
        for attempt in range(3):
            try:
                transfer(url, scratch)
                break
            except (URLError, TimeoutError, ConnectionError, HTTPException, ValueError) as error:
                if isinstance(error, HTTPError) and error.code < 500 and error.code not in (408, 429):
                    raise
                if attempt == 2:
                    raise
                print(f"Retrying {path.name}: {error}", flush=True)
                time.sleep(2**attempt)
        scratch.replace(path)
    finally:
        scratch.unlink(missing_ok=True)
    return path


@contextmanager
def csv_stream(path):
    with ZipFile(path) as packed:
        names = [name for name in packed.namelist() if name.lower().endswith(".csv")]
        if len(names) != 1:
            raise ValueError(f"Expected one CSV in {path}")
        with packed.open(names[0]) as stream:
            yield stream


def epoch_ms(series):
    values = series.to_numpy(dtype=np.int64)
    return np.where(values >= 10**14, values // 1000, values)


def aggregate_flow(path, day):
    start = day.value // 1_000_000
    measures = {f"{side}_{bucket}": np.zeros(1440) for bucket in BUCKETS for side in ("net", "gross")}
    cols = ["price", "quantity", "transact_time", "is_buyer_maker"]
    with csv_stream(path) as stream:
        for chunk in pd.read_csv(stream, usecols=cols, chunksize=300_000):
            ms = epoch_ms(chunk.transact_time)
            minute = (ms-start) // MINUTE_MS
            if len(minute) and (minute.min() < 0 or minute.max() >= 1440):
                raise ValueError(f"Trade outside archive day in {path}")
            maker = chunk.is_buyer_maker
            if maker.dtype != bool:
                maker = maker.astype(str).str.lower().map({"true": True, "false": False})
                if maker.isna().any():
                    raise ValueError(f"Unrecognized maker flag in {path}")
            gross = (chunk.price * chunk.quantity).to_numpy(dtype=np.float64)
            if not np.isfinite(gross).all() or (gross <= 0).any():
                raise ValueError(f"Invalid trade value in {path}")
            signed = np.where(maker, -gross, gross)
            masks = {"all": slice(None), "small": gross < 10_000,
                     "medium": (gross >= 10_000) & (gross < 100_000), "large": gross >= 100_000,
                     "late": ms % MINUTE_MS >= 50_000}
            for bucket, mask in masks.items():
                indices = minute[mask]
                measures[f"net_{bucket}"] += np.bincount(indices, weights=signed[mask], minlength=1440)
                measures[f"gross_{bucket}"] += np.bincount(indices, weights=gross[mask], minlength=1440)
    close_times = pd.date_range(day + pd.Timedelta(minutes=1), periods=1440, freq="min")
    return pd.DataFrame(measures, index=close_times)


def load_day(root, symbol, day, fetch):
    path = archive(root, "klines", symbol, day, fetch)
    k_cols = ["open_time", "open", "high", "low", "close", "quote_volume", "count", "taker_buy_quote_volume"]
    with csv_stream(path) as stream:
        k = pd.read_csv(stream, usecols=k_cols)
    ms = epoch_ms(k.pop("open_time"))
    k.index = pd.to_datetime(ms, unit="ms", utc=True) + pd.Timedelta(minutes=1)
    if (k.empty or (ms % MINUTE_MS != 0).any() or k.index.has_duplicates
            or k.index.min() <= day or k.index.max() > day + pd.Timedelta(days=1)):
        raise ValueError(f"Invalid minute grid in {path}")
    if not np.isfinite(k.to_numpy()).all() or (k[["open","high","low","close"]] <= 0).any().any():
        raise ValueError(f"Invalid quote in {path}")
    k = k.rename(columns={"quote_volume": "quote", "taker_buy_quote_volume": "taker_quote"})
    path = archive(root, "metrics", symbol, day, fetch)
    with csv_stream(path) as stream:
        metrics = pd.read_csv(stream, usecols=["create_time", "symbol", *RATIOS])
    if not metrics.pop("symbol").eq(symbol).all():
        raise ValueError(f"Incorrect metrics symbol in {path}")
    metrics.index = pd.to_datetime(metrics.pop("create_time"), utc=True)
    flow = aggregate_flow(archive(root, "aggTrades", symbol, day, fetch), day).reindex(k.index)
    flow.loc[flow.gross_all.eq(0) & k.quote.gt(0), :] = np.nan
    return k.join(flow).sort_index(), metrics


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archives", type=Path, required=True, help="Local root with klines/, metrics/, aggTrades/")
    p.add_argument("--from-date", required=True, help="First UTC archive day, inclusive")
    p.add_argument("--until", required=True, help="UTC archive day, exclusive")
    p.add_argument("--output", type=Path, required=True, help="Output parquet")
    p.add_argument("--fetch", action="store_true", help="Download absent daily USD-M archives, verifying SHA256")
    a = p.parse_args()
    days = pd.date_range(a.from_date, a.until, freq="D", inclusive="left", tz="UTC")
    if days.empty or not days.equals(days.normalize()):
        p.error("Use UTC calendar dates with --from-date earlier than --until.")
    bars, metrics = {}, {}
    for symbol in SYMBOLS:
        day_bars, day_metrics = [], []
        for day in days:
            b, m = load_day(a.archives, symbol, day, a.fetch)
            day_bars.append(b)
            day_metrics.append(m)
            if day.day == 1 or day == days[-1]:
                print(symbol, day.date(), flush=True)
        bars[symbol] = pd.concat(day_bars)
        metrics[symbol] = pd.concat(day_metrics).sort_index()
        if metrics[symbol].index.has_duplicates:
            raise ValueError(f"Duplicate metrics timestamp for {symbol}")
    panel = make_panel(bars, metrics)
    a.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=a.output.parent, suffix=".parquet", delete=False) as tmp:
        scratch = Path(tmp.name)
    try:
        panel.to_parquet(scratch, index=False)
        scratch.replace(a.output)
    finally:
        scratch.unlink(missing_ok=True)
    print(f"{len(panel):,} minute rows written to {a.output}")


if __name__ == "__main__":
    main()
