"""Price previously admitted signals on HiBT without re-estimating their original models."""
import argparse
import csv
import gzip
import hashlib
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
INDEX = HERE.parents[2] / "outputs/hibt_history"
MINUTE = 60_000
URL = "https://fapi.hibt0.com/open-api/v2/market/indexCandle"
SYMBOLS = ("BTCUSDT", "ETHUSDT")
BJ = timezone(timedelta(hours=8))


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj,ensure_ascii=False,allow_nan=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(path)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def price(value):
    n = Decimal(str(value))
    if not n.is_finite() or n <= 0:
        raise ValueError("Expected positive finite index price")
    return n


def fetch_minute(key):
    import requests
    symbol, stamp = key
    params = dict(symbol=symbol[:3].lower()+"_usdt", type="M1", limit=1, start=stamp)
    for attempt in range(3):
        try:
            response = requests.get(URL, params=params, timeout=(6,15))
            response.raise_for_status()
            reply = response.json()
            if reply.get("code") != 0 or not isinstance(reply.get("data"), list):
                raise ValueError("Unexpected HiBT response")
            matches = [r for r in reply["data"] if int(r[4]) == stamp]
            if len(matches)>1:
                raise ValueError("Duplicate M1")
            if not matches:
                return {"symbol":symbol, "time":stamp, "open":None, "source":"official_api", "absence":"no_exact_candle"}
            o,h,l,c=(price(v) for v in matches[0][:4])
            if not l <= min(o,c) <= max(o,c) <= h:
                raise ValueError("Invalid OHLC")
            return {"symbol":symbol, "time":stamp, "open":str(o), "source":"official_api"}
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(1+attempt)


def keys(orders):
    expected = set()
    ids = set()
    for r in orders:
        key=(r["symbol"],r["signal_ms"])
        if (key in ids or key[0] not in SYMBOLS or key[1]%MINUTE or r["direction"] not in (1,-1)
                or r["original_outcome"] not in ("win","loss","tie") or r["entry_ms"] != key[1]+MINUTE
                or r["settlement_ms"] != r["entry_ms"]+30*MINUTE):
            raise ValueError("Unexpected original signal or contract times")
        ids.add(key)
        for leg in ("entry_ms","settlement_ms"):
            expected.add((key[0],r[leg]))
    return expected


def archive(orders):
    needed = keys(orders)
    found = {}
    files = {}
    for symbol in SYMBOLS:
        for p in sorted(INDEX.glob(symbol+"-index-M1-*.csv.gz")):
            files[p.name] = sha(p)
            with gzip.open(p,"rt",newline="",encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    t=int(row["time"])
                    key=(symbol,t)
                    if key not in needed:
                        continue
                    opening=price(row["open"])
                    if key in found and Decimal(found[key]["open"]) != opening:
                        raise ValueError("M1 snapshots disagree")
                    found[key]={"symbol":symbol,"time":t,"open":str(opening),"source":p.name}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for row in pool.map(fetch_minute, sorted(needed-found.keys())):
            found[row["symbol"],row["time"]] = row
    snapshot=dict(endpoint=URL, retrieved_at=datetime.now(BJ).isoformat(timespec="seconds"), local_archives=files,
                  minutes=[found[k] for k in sorted(needed)])
    save(HERE/"consensus_minutes.json",snapshot)


def exact_quotes(orders, supplied):
    needed=keys(orders)
    quotes={}
    origins={}
    def add(symbol, sec, tick, value, source):
        k=(symbol,sec*1000)
        if k not in needed:
            return
        if tick//1000 != sec:
            raise ValueError("Exchange timestamp and quote bucket disagree")
        quote={"price":str(price(value)), "tick_at":tick,"source":source}
        if k in quotes and (quotes[k]["tick_at"]!=tick or Decimal(quotes[k]["price"])!=Decimal(quote["price"])):
            raise ValueError("Quotes disagree")
        quotes[k]=quote
    for symbol in SYMBOLS:
        for p in sorted(INDEX.glob(symbol+"-index-seconds-*.csv.gz")):
            origins[p.name]=sha(p)
            with gzip.open(p,"rt",newline="",encoding="utf-8-sig") as f:
                for r in csv.DictReader(f):
                    add(r.get("symbol",symbol),int(r["sec"]),int(r["tick_at"]),r["price"],p.name)
    if supplied is not None:
        origins[supplied.name]=sha(supplied)
        for r in read(supplied):
            add(r["symbol"],int(r["sec"]),int(r["tick_at"]),r["price"],supplied.name)
    return quotes,origins


def outcome(entry, settlement, direction):
    if entry is None or settlement is None:
        return "unknown"
    delta=(Decimal(settlement)-Decimal(entry))*direction
    return "win" if delta > 0 else "loss" if delta < 0 else "tie"


def summary(rows):
    def counts(values):
        c=Counter(values)
        wins,losses=c["win"],c["loss"]
        net=(wins*21250-losses*25000)/100 if len(values)>c["unknown"] else None
        return dict(orders=len(values),paired=len(values)-c["unknown"],wins=wins,losses=losses,
                    ties=c["tie"],unknown=c["unknown"],win_rate=wins/(wins+losses) if wins+losses else None,
                    net_u=net,ledger_payout_net_u=net)
    groups=dict(original_binance=counts([r["original_outcome"] for r in rows]),
                hibt_m1=counts([r["minute"]["outcome"] for r in rows]),hibt_exact_second=counts([r["second"]["outcome"] for r in rows]),
                hibt_best_available=counts([r["outcome"] for r in rows]))
    groups["matching_binance_outcomes"] = sum(r["outcome"]==r["original_outcome"] for r in rows)
    return groups


def check(admissions, supplied=None):
    orders=read(admissions)
    needed=keys(orders)
    cached=HERE/"consensus_minutes.json"
    snap=read(cached)
    quotes,origins=exact_quotes(orders,supplied)
    minutes={(r["symbol"],r["time"]):r for r in snap["minutes"]}
    if len(minutes)!=len(snap["minutes"]) or set(minutes)!=needed:
        raise ValueError("Frozen M1 snapshot and original timestamps disagree")
    result=[]
    for order in orders:
        a,b=[(order["symbol"],order[leg]) for leg in ("entry_ms","settlement_ms")]
        raw_a,raw_b=minutes[a],minutes[b]
        tick_a,tick_b=quotes.get(a,{}),quotes.get(b,{})
        m1={"entry":raw_a["open"],"settlement":raw_b["open"],"entry_source":raw_a["source"],"settlement_source":raw_b["source"]}
        second={"entry":tick_a.get("price"),"settlement":tick_b.get("price"),"entry_tick_ms":tick_a.get("tick_at"),
                "settlement_tick_ms":tick_b.get("tick_at"),"entry_source":tick_a.get("source"),"settlement_source":tick_b.get("source")}
        for pair in (m1,second):
            pair["outcome"]=outcome(pair["entry"],pair["settlement"],order["direction"])
        basis="exact_second" if second["outcome"]!="unknown" else "minute_open" if m1["outcome"]!="unknown" else "missing"
        result.append(dict(**order,minute=m1,second=second,basis=basis,outcome=(second if basis=="exact_second" else m1)["outcome"]))
    return dict(study="legacy_logistic_gbm_admissions",symbol="BTCUSDT/ETHUSDT",duration_seconds=1800,stake_u=250,
                winning_payout=.85,method="保留旧模型有记录的同向确认信号及方向。入场为信号+1分钟，到期为信号+31分钟。比较同秒首报与同分钟开盘价，两端同口径方可判定。该子样本与参数选择无关。",
                profit_basis="每单 250 U，30 分钟胜单按 85% 净赚 212.50 U，负单亏 250 U，平局退本。原币安记录提供胜负结果。",
                sources=dict(official_minute=URL,observations_sha256=sha(admissions),minutes_sha256=sha(cached),second_archives=origins),
                summary=summary(result),by_symbol={s:summary([r for r in result if r["symbol"]==s]) for s in SYMBOLS},
                rows=result)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh-minutes",action="store_true",help="Read missing exact minutes from the public HiBT index")
    parser.add_argument("--seconds",type=Path,help="Optional first-quote-per-second ledger extract")
    args=parser.parse_args()
    data=HERE/"consensus_admissions.json"
    if args.refresh_minutes:
        archive(read(data))
    save(HERE/"consensus_hibt.json",check(data,args.seconds))
