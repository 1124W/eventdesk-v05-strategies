"""Download, hash-check and extract public Binance USD-M 1m archives."""
from pathlib import Path
import calendar, concurrent.futures, hashlib, io, sys, time, urllib.request, zipfile

def fetch(url):
    with urllib.request.urlopen(url, timeout=35) as r:
        return r.read()

def one(key):
    pair, series, ym = key
    folder = root / series
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{pair}-1m-{ym}"
    file = folder / (name + ".csv")
    if file.exists() and file.with_suffix(".sha256").exists():
        if hashlib.sha256(file.read_bytes()).hexdigest() == file.with_suffix(".sha256").read_text().split()[0]:
            return
    url = f"https://data.binance.vision/data/futures/um/monthly/{series}/{pair}/1m/{name}.zip"
    for attempt in range(3):
        try:
            expected = fetch(url+".CHECKSUM").decode().split()[0]
            z = fetch(url)
            if hashlib.sha256(z).hexdigest()!=expected: raise ValueError("archive checksum")
            raw = zipfile.ZipFile(io.BytesIO(z)).read(name+".csv")
            n = calendar.monthrange(*map(int,ym.split("-")))[1]*1440
            if len(raw.splitlines()) not in (n,n+1):
                print("GAP: reindex and reject missing observations", key, n, len(raw.splitlines()), flush=True)
            file.write_bytes(raw)
            file.with_suffix(".sha256").write_text(hashlib.sha256(raw).hexdigest()+" "+expected+" "+url)
            print("OK",*key,flush=True)
            return
        except Exception as exc:
            print("retry",*key,str(exc),flush=True)
            time.sleep(1+attempt)
    return key

if __name__ == "__main__":
    root = Path(sys.argv[1])
    months = [f"{y}-{m:02}" for y in (2026,2025,2024,2023) for m in range(1,13) if sys.argv[2]<=f"{y}-{m:02}"<=sys.argv[3]]
    keys = [(p,s,m) for m in months for p in ("BTCUSDT","ETHUSDT") for s in ("klines","indexPriceKlines")]
    with concurrent.futures.ThreadPoolExecutor(5) as workers:
        errors=list(filter(None,workers.map(one,keys)))
    if errors: raise SystemExit(errors)
