"""Public Binance SPOT 1-second OHLC collector; never reads account credentials.

Only official /api/v3/time and /api/v3/klines are called. Empty/missing seconds
are audited, never forward-filled. A kline with trades=0 is an official empty
bar, NOT evidence of a trade or a HiBT index quote.
"""
import argparse
import gzip
import hashlib
import json
import socket
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

SYMBOLS = ("BTCUSDT", "ETHUSDT")
BASES = ("https://data-api.binance.vision", "https://api.binance.com")
DOC = "https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints"
SCHEMA = """
CREATE TABLE IF NOT EXISTS spot_second(
 symbol TEXT NOT NULL,sec INTEGER NOT NULL,
 open TEXT NOT NULL,high TEXT NOT NULL,low TEXT NOT NULL,close TEXT NOT NULL,
 volume TEXT NOT NULL,quote_volume TEXT NOT NULL,trades INTEGER NOT NULL,
 taker_base TEXT NOT NULL,taker_quote TEXT NOT NULL,close_ms INTEGER NOT NULL,
 source TEXT NOT NULL,observed_ms INTEGER NOT NULL,
 PRIMARY KEY(symbol,sec)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS fetch_log(
 id INTEGER PRIMARY KEY,symbol TEXT NOT NULL,start_sec INTEGER NOT NULL,
 end_exclusive_sec INTEGER NOT NULL,fetched_at_ms INTEGER NOT NULL,
 response_sha256 TEXT NOT NULL,rows INTEGER NOT NULL,response_gzip BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS watch_state(
 symbol TEXT PRIMARY KEY,scan_start_sec INTEGER NOT NULL,
 scan_cursor_sec INTEGER NOT NULL,scan_end_sec INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS gap_queue(
 symbol TEXT NOT NULL,start_sec INTEGER NOT NULL,end_exclusive_sec INTEGER NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0,next_retry_sec INTEGER NOT NULL DEFAULT 0,
 last_status TEXT NOT NULL DEFAULT 'unattempted',
 PRIMARY KEY(symbol,start_sec,end_exclusive_sec),CHECK(start_sec<end_exclusive_sec)) WITHOUT ROWID;
"""


def number(value, positive=False):
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("Non-numeric official kline value")
    if not result.is_finite() or (result <= 0 if positive else result < 0):
        raise ValueError("Invalid official kline number")
    return format(result.normalize(), "f")


def parse_rows(symbol, rows, start, end, observed_ms, source):
    if symbol not in SYMBOLS or not isinstance(rows, list) or len(rows) > 1000:
        raise ValueError("Invalid symbol or official kline response")
    parsed, previous = [], start-1
    for row in rows:
        if not isinstance(row, list) or len(row) < 12:
            raise ValueError("Invalid official kline row")
        opened, closed = int(row[0]), int(row[6])
        # REST defaults to milliseconds. Public archive microseconds are not
        # silently interpreted here; a different importer must declare units.
        if opened % 1000 or not start*1000 <= opened < end*1000 or closed != opened+999:
            raise ValueError("Unexpected 1s kline timestamp or units")
        sec = opened//1000
        if sec <= previous:
            raise ValueError("Duplicate or out-of-order official kline")
        previous = sec
        o, h, low, c = [number(row[i], positive=True) for i in (1, 2, 3, 4)]
        v, q, tb, tq = [number(row[i]) for i in (5, 7, 9, 10)]
        trades = int(row[8])
        if trades < 0 or str(trades) != str(row[8]):
            raise ValueError("Invalid trade count")
        if Decimal(h) < max(map(Decimal, (o, low, c))) or Decimal(low) > min(map(Decimal, (o, h, c))):
            raise ValueError("Invalid OHLC bounds")
        if Decimal(tb) > Decimal(v) or Decimal(tq) > Decimal(q):
            raise ValueError("Invalid taker volume")
        if trades == 0 and (Decimal(v) != 0 or Decimal(q) != 0):
            raise ValueError("Zero-trade bar has nonzero volume")
        parsed.append((symbol, sec, o, h, low, c, v, q, trades, tb, tq, closed, source, observed_ms))
    return parsed


def open_store(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    basis = {"venue": "Binance", "market": "spot", "interval": "1s",
             "symbols": list(SYMBOLS), "timestamp_unit": "UTC second",
             "price_kind": "official 1s OHLC, not HiBT index or next-second fill",
             "no_trade_seconds": "trades=0 is an official empty bar, not a trade tick",
             "missing": "No interpolation or last-price filling", "auth": "none",
             "official_documentation": DOC}
    prior = db.execute("SELECT value_json FROM metadata WHERE key='source'").fetchone()
    if prior and json.loads(prior[0]) != basis:
        db.close()
        raise ValueError("Refusing to mix incompatible price sources")
    db.execute("INSERT OR IGNORE INTO metadata VALUES('source',?)", (json.dumps(basis),))
    db.commit()
    return db


def get_json(base, endpoint, query=None):
    if base not in BASES or endpoint not in ("/api/v3/time", "/api/v3/klines"):
        raise ValueError("Only official public Binance market endpoints are allowed")
    url = base+endpoint+("?" + urllib.parse.urlencode(query) if query else "")
    request = urllib.request.Request(url, headers={"User-Agent": "ArcPublicSecondResearch/1",
                                                   "Accept": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                raw = response.read(2_000_001)
            break
        except urllib.error.HTTPError as error:
            if attempt == 2 or error.code not in (429,500,502,503,504):
                raise
            time.sleep(min(10,max(1,int(error.headers.get("Retry-After","2")))))
        except (urllib.error.URLError,socket.timeout,TimeoutError):
            if attempt == 2:
                raise
            time.sleep(attempt+1)
    if len(raw) > 2_000_000:
        raise ValueError("Oversized market-data response")
    return json.loads(raw), raw


def gaps(db, symbol, start, end, table="spot_second"):
    if table not in ("spot_second", "tick") or symbol not in SYMBOLS or start > end:
        raise ValueError("Invalid coverage query")
    previous = start-1
    result = []
    for row in db.execute(f"SELECT sec FROM {table} WHERE symbol=? AND sec>=? AND sec<? ORDER BY sec",
                          (symbol, start, end)):
        sec = row[0]
        if sec > previous+1:
            result.append((previous+1, sec))
        previous = sec
    if previous+1 < end:
        result.append((previous+1, end))
    return result


def store_response(db, symbol, start, end, raw, rows, observed_ms, source):
    parsed = parse_rows(symbol, rows, start, end, observed_ms, source)
    inserted = 0
    with db:
        for row in parsed:
            existing = db.execute("SELECT * FROM spot_second WHERE symbol=? AND sec=?", row[:2]).fetchone()
            # Source URL and collection time are provenance, not price facts.
            if existing and tuple(existing)[:12] != row[:12]:
                raise ValueError("Official data conflict: preserved old row; no silent overwrite")
            if not existing:
                db.execute("INSERT INTO spot_second VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
                inserted += 1
        db.execute("INSERT INTO fetch_log(symbol,start_sec,end_exclusive_sec,fetched_at_ms,"
                   "response_sha256,rows,response_gzip) VALUES(?,?,?,?,?,?,?)",
                   (symbol, start, end, observed_ms, hashlib.sha256(raw).hexdigest(),
                    len(parsed), gzip.compress(raw, mtime=0)))
    return inserted


def sync_range(db, symbol, start, end, base=BASES[0], max_requests=120, fetch=get_json, page_seconds=300):
    requests = inserted = 0
    # Snapshot the missing ranges. An empty official response leaves a real gap
    # and advances to the next requested range, never an infinite retry/fake fill.
    missing = gaps(db, symbol, start, end)
    for lo, hi in missing:
        cursor = lo
        while cursor < hi:
            if requests >= max_requests:
                return {"symbol": symbol, "requests": requests, "inserted": inserted,
                        "budget_exhausted": True, "remaining_missing_seconds": sum(b-a for a,b in gaps(db,symbol,start,end))}
            stop = min(cursor+page_seconds, hi)
            data, raw = fetch(base, "/api/v3/klines",
                              {"symbol": symbol, "interval": "1s", "startTime": cursor*1000,
                               "endTime": stop*1000-1, "limit": 1000})
            inserted += store_response(db, symbol, cursor, stop, raw, data,
                                       time.time_ns()//1_000_000, base+"/api/v3/klines")
            requests += 1
            cursor = stop
            time.sleep(.15)
    return {"symbol": symbol, "requests": requests, "inserted": inserted,
            "budget_exhausted": False, "remaining_missing_seconds": sum(b-a for a,b in gaps(db,symbol,start,end))}


def audit(db, symbol, start, end, table="spot_second"):
    missing = gaps(db, symbol, start, end, table)
    count = db.execute(f"SELECT COUNT(*) FROM {table} WHERE symbol=? AND sec>=? AND sec<?",
                       (symbol, start, end)).fetchone()[0]
    report = {"symbol": symbol, "start_sec": start, "end_exclusive_sec": end,
              "expected_seconds": end-start, "stored_seconds": count,
              "missing_seconds": sum(b-a for a,b in missing),
              "gaps": [{"start_sec": a, "end_exclusive_sec": b, "seconds": b-a} for a,b in missing],
              "complete_grid": count == end-start}
    if table == "spot_second":
        report["zero_trade_seconds"] = db.execute(
            "SELECT COUNT(*) FROM spot_second WHERE symbol=? AND sec>=? AND sec<? AND trades=0",
            (symbol,start,end)).fetchone()[0]
        report["price_basis"] = "Binance spot official 1s OHLC; zero-trade bar is not an observed trade"
    else:
        report["out_of_second_ticks"] = db.execute(
            "SELECT COUNT(*) FROM tick WHERE symbol=? AND sec>=? AND sec<? AND "
            "(tick_at<sec*1000 OR tick_at>sec*1000+999)",(symbol,start,end)).fetchone()[0]
        report["price_basis"] = "Existing HiBT archive: first received index quote per second, not every exchange tick"
    return report


def stamp(value):
    value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("Use an explicit UTC offset in start/end")
    result = int(value.timestamp())
    if result < 0 or value.microsecond:
        raise ValueError("Use a nonnegative whole second")
    return result


def watch_start(db, symbol, now_sec, lookback_hours):
    first = db.execute("SELECT MIN(sec) FROM spot_second WHERE symbol=?", (symbol,)).fetchone()[0]
    recent = now_sec-int(lookback_hours*3600)
    prior = db.execute("SELECT scan_start_sec FROM watch_state WHERE symbol=?", (symbol,)).fetchone()
    # MIN and persisted scope retain old internal holes; MAX cannot prove coverage.
    values = [recent] + ([first] if first is not None else []) + ([prior[0]] if prior else [])
    return max(0,min(values))


def enqueue_gap(db,symbol,start,end,now_sec,attempts=0,status="unattempted"):
    """Add only uncovered queue segments, preserving existing retry backoff."""
    pending=[(start,end)]
    existing=db.execute("SELECT start_sec,end_exclusive_sec FROM gap_queue WHERE symbol=? "
        "AND start_sec<? AND end_exclusive_sec>? ORDER BY start_sec",(symbol,end,start)).fetchall()
    for a,b in existing:
        pieces=[]
        for lo,hi in pending:
            if hi<=a or lo>=b:
                pieces.append((lo,hi))
            else:
                if lo<a:pieces.append((lo,a))
                if hi>b:pieces.append((b,hi))
        pending=pieces
    delay=min(86400,300*2**min(10,max(0,attempts-1))) if attempts else 0
    for lo,hi in pending:
        db.execute("INSERT INTO gap_queue VALUES(?,?,?,?,?,?)",
                   (symbol,lo,hi,attempts,now_sec+delay,status))


def discover_history(db,symbol,end,lookback_hours,pages=120,page_seconds=300,start=None):
    floor=watch_start(db,symbol,end,lookback_hours)
    if start is not None:floor=min(floor,start)
    state=db.execute("SELECT scan_start_sec,scan_cursor_sec,scan_end_sec FROM watch_state WHERE symbol=?",
                     (symbol,)).fetchone()
    if state is None:
        cursor,epoch_end=floor,end
    else:
        floor=min(floor,state[0]);cursor,epoch_end=state[1],state[2]
        if floor<state[0]:cursor=floor
        if cursor>=epoch_end:cursor,epoch_end=floor,end
    with db:
        for _ in range(pages):
            stop=min(cursor+page_seconds,epoch_end,end)
            if cursor>=stop:break
            for lo,hi in gaps(db,symbol,cursor,stop):
                enqueue_gap(db,symbol,lo,hi,end)
            cursor=stop
        db.execute("INSERT OR REPLACE INTO watch_state VALUES(?,?,?,?)",
                   (symbol,floor,cursor,epoch_end))
    return {"start_sec":floor,"scan_cursor_sec":cursor,"scan_epoch_end_sec":epoch_end}


def fetch_page(db,symbol,start,end,base,fetch):
    data,raw=fetch(base,"/api/v3/klines",{"symbol":symbol,"interval":"1s",
        "startTime":start*1000,"endTime":end*1000-1,"limit":1000})
    inserted=store_response(db,symbol,start,end,raw,data,time.time_ns()//1000000,
                           base+"/api/v3/klines")
    return inserted,len(data)


def process_gap_queue(db,symbol,now_sec,tail_start,budget,retries,base,fetch,deadline=None):
    attempted=inserted=0
    # Retry gaps have their own small allocation, so old empty intervals cannot
    # consume all new-history capacity, and never consume the live-tail budget.
    operation=">0" if retries else "=0"
    queue=db.execute("SELECT start_sec,end_exclusive_sec,attempts FROM gap_queue "
        "WHERE symbol=? AND next_retry_sec<=? AND end_exclusive_sec<=? AND attempts"+operation+
        " ORDER BY next_retry_sec,start_sec LIMIT ?",(symbol,now_sec,tail_start,budget)).fetchall()
    for start,end,attempts in queue:
        if deadline is not None and time.monotonic()>=deadline:break
        remaining=gaps(db,symbol,start,end)
        if not remaining:
            with db:db.execute("DELETE FROM gap_queue WHERE symbol=? AND start_sec=? AND end_exclusive_sec=?",
                               (symbol,start,end))
            continue
        status="partial"
        try:
            count,returned=fetch_page(db,symbol,start,end,base,fetch)
            inserted+=count;status="empty" if returned==0 else "partial"
        except (OSError,urllib.error.URLError):
            status="network_error"
        attempted+=1
        with db:
            db.execute("DELETE FROM gap_queue WHERE symbol=? AND start_sec=? AND end_exclusive_sec=?",
                       (symbol,start,end))
            for lo,hi in gaps(db,symbol,start,end):
                enqueue_gap(db,symbol,lo,hi,now_sec,attempts+1,status)
        if status=="network_error":break
    return {"requests":attempted,"inserted":inserted}


def watch_cycle(db,symbol,end,lookback_hours=24,base=BASES[0],max_requests=120,
                fetch=get_json,tail_seconds=300,tail_requests=2,page_seconds=300,start=None,
                tail_only=False,history_deadline=None):
    if max_requests<4:raise ValueError("Watch needs at least 4 historical requests per pass")
    # Initialize and persist scope BEFORE live rows increase MAX(sec).
    floor=watch_start(db,symbol,end,lookback_hours)
    if start is not None:floor=min(floor,start)
    state=db.execute("SELECT 1 FROM watch_state WHERE symbol=?",(symbol,)).fetchone()
    if state is None:
        with db:db.execute("INSERT INTO watch_state VALUES(?,?,?,?)",(symbol,floor,floor,end))
    tail_start=max(0,end-tail_seconds)
    live_attempted=live_inserted=0
    for lo,hi in reversed(gaps(db,symbol,tail_start,end)):
        while hi>lo and live_attempted<tail_requests:
            first=max(lo,hi-page_seconds)
            status="tail_partial"
            try:
                count,returned=fetch_page(db,symbol,first,hi,base,fetch)
                live_inserted+=count;status="tail_empty" if returned==0 else "tail_partial"
            except (OSError,urllib.error.URLError):
                status="tail_network_error"
            live_attempted+=1
            with db:
                for a,b in gaps(db,symbol,first,hi):
                    enqueue_gap(db,symbol,a,b,end,1,status)
            hi=first
    live={"requests":live_attempted,"inserted":live_inserted,
          "coverage":audit(db,symbol,tail_start,end)}
    if tail_only:return {"symbol":symbol,"live_tail":live}
    scan=discover_history(db,symbol,end,lookback_hours,max_requests,page_seconds,start)
    if history_deadline is None:history_deadline=time.monotonic()+7.5
    retry_budget=max_requests//4
    new=process_gap_queue(db,symbol,end,tail_start,max_requests-retry_budget,False,base,fetch,history_deadline)
    retry=process_gap_queue(db,symbol,end,tail_start,retry_budget,True,base,fetch,history_deadline)
    queued=db.execute("SELECT COUNT(*),COALESCE(SUM(end_exclusive_sec-start_sec),0),MIN(next_retry_sec) "
                      "FROM gap_queue WHERE symbol=?",(symbol,)).fetchone()
    return {"symbol":symbol,"live_tail":live,"historical_new":new,"historical_retry":retry,
            "scan":scan,"queued_intervals":queued[0],"queued_range_seconds":queued[1],
            "next_gap_retry_sec":queued[2],"full_history_complete":False,
            "queue_note":"Persistent unresolved ranges; queue size is not a claim of full historical coverage"}


def watch_symbols(db,end,lookback_hours=24,base=BASES[0],max_requests=120,fetch=get_json,start=None):
    live={}
    # Complete both currencies' independently budgeted live tails first.
    for symbol in SYMBOLS:
        live[symbol]=watch_cycle(db,symbol,end,lookback_hours,base,max_requests,
            fetch=fetch,start=start,tail_only=True)["live_tail"]
    results=[]
    for symbol in SYMBOLS:
        # A slow BTC history request cannot consume ETH's background time.
        item=watch_cycle(db,symbol,end,lookback_hours,base,max_requests,fetch=fetch,
            start=start,tail_requests=0,history_deadline=time.monotonic()+7.5)
        item["live_tail"]=live[symbol]
        results.append(item)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("sync", "watch", "check", "check-hibt"))
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--base", choices=BASES, default=BASES[0])
    parser.add_argument("--start", help="Inclusive timestamp, e.g. 2023-03-24T14:30:00Z")
    parser.add_argument("--end", help="Exclusive timestamp with UTC offset")
    parser.add_argument("--max-requests", type=int, default=120)
    parser.add_argument("--lookback-hours", type=float, default=24)
    parser.add_argument("--poll-seconds", type=int, default=60)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not 1 <= args.max_requests <= 10000 or not .1 <= args.lookback_hours <= 168 or not 10 <= args.poll_seconds <= 3600:
        parser.error("Invalid request budget, lookback or polling interval")
    if args.mode=="watch" and args.max_requests<4:
        parser.error("Watch requires at least 4 historical requests per pass")
    if args.mode in ("check", "check-hibt"):
        if not args.start or not args.end:
            parser.error("Check requires explicit --start and --end")
        start, end = stamp(args.start), stamp(args.end)
        if start >= end:
            parser.error("Start must precede end")
        with closing(sqlite3.connect(args.db.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            db.execute("BEGIN")
            report = [audit(db, s, start, end, "tick" if args.mode == "check-hibt" else "spot_second") for s in SYMBOLS]
    else:
        with closing(open_store(args.db)) as db:
            report = []
            while True:
                clock, _ = get_json(args.base, "/api/v3/time")
                closed_end = int(clock["serverTime"])//1000-2
                start = stamp(args.start) if args.start else None
                end = stamp(args.end) if args.end else closed_end
                if end > closed_end:
                    raise ValueError("Only fully closed seconds with a 2s finalization lag may be collected")
                if args.mode=="watch":
                    report=watch_symbols(db,end,args.lookback_hours,args.base,args.max_requests,start=start)
                else:
                    for symbol in SYMBOLS:
                        first = start if start is not None else watch_start(db,symbol,end,args.lookback_hours)
                        if first >= end:
                            raise ValueError("Start must precede closed-second cutoff")
                        result = sync_range(db,symbol,first,end,args.base,args.max_requests)
                        report.append({**result,"coverage":audit(db,symbol,first,end)})
                print(json.dumps(report[-2:],ensure_ascii=False),flush=True)
                if args.mode != "watch":
                    break
                report = []
                time.sleep(args.poll_seconds)
    if args.report:
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    if args.mode in ("check","check-hibt"):
        print(json.dumps(report,ensure_ascii=False),flush=True)


if __name__ == "__main__":
    main()

