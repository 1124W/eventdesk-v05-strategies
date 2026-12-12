"""23:00 Asia/Shanghai market and settled-P&L digest. Never posts in --dry-run."""
import argparse
import http.client
import json
import math
import os
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

BJ = timezone(timedelta(hours=8))
HOUR = 3_600_000
SYMBOLS = ("BTCUSDT", "ETHUSDT")
DATABASE = Path("/var/lib/arc-paper/ledger.sqlite")
DELIVERIES = Path("/var/lib/arc-paper-daily-report/deliveries.sqlite")
WEBHOOK_HOST = "qyapi.weixin.qq.com"


def cutoff_for(day):
    return datetime.combine(day, time(23), BJ)


def index_bars(symbol, end):
    # Share the exchange's symbol, timestamp and OHLC decoding with the trading app.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
    try:
        from market import CandleCache
    finally:
        sys.path.pop(0)
    return CandleCache.fetch(symbol, "H1", end - 1)


def describe_market(symbol, bars, end):
    start = end - 23 * HOUR
    by_time = {bar["time"]: bar for bar in bars if start <= bar["time"] < end}
    if set(by_time) != set(range(start, end, HOUR)):
        raise ValueError("hourly index candles incomplete")
    ordered = [by_time[t] for t in range(start, end, HOUR)]
    for b in ordered:
        prices = [b[k] for k in ("open", "high", "low", "close")]
        if not all(math.isfinite(p) and p > 0 for p in prices):
            raise ValueError("invalid index price")
        if b["low"] > min(b["open"], b["close"]) or b["high"] < max(b["open"], b["close"]):
            raise ValueError("invalid index range")
    open_price, close = ordered[0]["open"], ordered[-1]["close"]
    high = max(b["high"] for b in ordered)
    low = min(b["low"] for b in ordered)
    ret = (close / open_price - 1) * 100
    last_four = (close / ordered[-4]["open"] - 1) * 100
    if high == low:
        location = "全天价格持平"
    else:
        position = (close - low) / (high - low)
        location = "收于日内区间" + ("上三分之一" if position >= 2/3 else
                                  "下三分之一" if position <= 1/3 else "中段")
    return (f"**{symbol[:3]}** {close:,.2f} USDT，日内 {ret:+.2f}%，近四小时 {last_four:+.2f}%\n"
            f">区间 {low:,.2f}–{high:,.2f}，{location}。")


def ledger_section(db_path, end):
    midnight = end - 23 * HOUR
    # The ledger stores terminal status and the contractual expiry, not posting time.
    # Group the realized P&L by expiry and explicitly state this convention in the report.
    sql = """SELECT symbol, status, expire_time >= ? AS today,
                    COUNT(*) AS n, COUNT(pnl) AS with_pnl, SUM(pnl) AS cents
               FROM orders
              WHERE status IN ('win','loss','tie','void') AND expire_time >= ? AND expire_time < ?
              GROUP BY symbol, status, today"""
    uri = db_path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn:
        rows = conn.execute(sql, (midnight, end - 24 * HOUR, end)).fetchall()
    counts = dict.fromkeys(("win", "loss", "tie", "void"), 0)
    by_symbol = dict.fromkeys(SYMBOLS, 0)
    today_pnl = rolling_pnl = rolling_count = 0
    for symbol, status, today, count, with_pnl, cents in rows:
        if count != with_pnl:
            raise ValueError("terminal ledger row lacks pnl")
        rolling_pnl += cents
        rolling_count += count
        if today:
            today_pnl += cents
            counts[status] += count
            by_symbol[symbol] = by_symbol.get(symbol, 0) + cents
    decisive = counts["win"] + counts["loss"]
    rate = f"{counts['win'] / decisive:.1%}" if decisive else "—"
    return (f"**今日已结算 {sum(counts.values())} 笔，净盈亏 {today_pnl/100:+,.2f} U**\n"
            f"胜 {counts['win']}／负 {counts['loss']}／平 {counts['tie']}／作废 {counts['void']}，胜率 {rate}\n"
            f"BTC {by_symbol['BTCUSDT']/100:+,.2f} U，ETH {by_symbol['ETHUSDT']/100:+,.2f} U\n"
            f"上次截止至今（24 小时）{rolling_count} 笔，净盈亏 {rolling_pnl/100:+,.2f} U")


def build_report(cutoff, db_path, fetch=index_bars):
    end = int(cutoff.timestamp() * 1000)
    sections = [f"**弧线事件日报 · {cutoff:%Y-%m-%d}**\n北京时间 00:00 至 23:00"]
    missing = []
    for symbol in SYMBOLS:
        try:
            sections.append(describe_market(symbol, fetch(symbol, end), end))
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
            sections.append(f"**{symbol[:3]}** 完整指数小时线暂缺，今日行情待核。")
            missing.append(symbol)
    try:
        sections.append(ledger_section(db_path, end))
    except (sqlite3.Error, OSError, ValueError):
        sections.append("**账户盈亏** 账本暂不可读，今日净额待核。")
        missing.append("ledger")
    sections.append("行情取自 HiBT 已收盘指数小时线。盈亏来自弧线事件账本，按到期时间归属，区间含起点、不含截止点。")
    return "\n\n".join(sections), missing


def webhook_target(value):
    # Never put URLs or provider response text in logs; either could echo credentials.
    parsed = urlsplit(value.strip())
    key = parse_qs(parsed.query, keep_blank_values=True)
    if (parsed.scheme != "https" or parsed.netloc != WEBHOOK_HOST or
            parsed.path != "/cgi-bin/webhook/send" or parsed.fragment or
            set(key) != {"key"} or len(key["key"]) != 1 or not key["key"][0]):
        raise ValueError("invalid enterprise WeChat webhook")
    return parsed.path + "?" + parsed.query


class NotAccepted(Exception):
    """DNS/TLS handshake failed before POST, or provider explicitly rejected it."""


def post_report(target, text):
    raw = json.dumps({"msgtype": "markdown", "markdown": {"content": text}},
                     ensure_ascii=False).encode("utf-8")
    conn = http.client.HTTPSConnection(WEBHOOK_HOST, timeout=12)
    try:
        try:
            conn.connect()
        except OSError:
            raise NotAccepted("connection failed before POST") from None
        conn.request("POST", target, body=raw, headers={"Content-Type": "application/json; charset=utf-8"})
        resp = conn.getresponse()
        if resp.status != 200:
            raise ValueError(f"HTTP {resp.status}, delivery unknown")
        result = json.loads(resp.read(32_768))["errcode"]
        if type(result) is not int:
            raise ValueError("invalid acknowledgement")
        if result:
            raise NotAccepted(f"provider rejected errcode {result}")
    finally:
        conn.close()


def deliver(when, text, db_path, sender):
    # The robot API has no idempotency key. Reserve durably before the POST.
    # A timeout after writing or a crash before the ack must never lead to a second POST.
    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS deliveries(
            day TEXT PRIMARY KEY, status TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        day = when.date().isoformat()
        def save(status):
            db.execute("UPDATE deliveries SET status=?,updated_at=? WHERE day=?",
                       (status, datetime.now(BJ).isoformat(), day))
            db.commit()
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT status FROM deliveries WHERE day=?", (day,)).fetchone()
        if existing and existing[0] != "retryable":
            db.commit()
            return existing[0]
        db.execute("INSERT OR IGNORE INTO deliveries VALUES(?,?,?)",
                   (day, "sending", datetime.now(BJ).isoformat()))
        save("sending")
        try:
            sender(text)
        except NotAccepted:
            save("retryable")
            raise
        except Exception:
            save("uncertain")
            return "uncertain"
        save("accepted")
        return "accepted"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DATABASE)
    parser.add_argument("--state", type=Path, default=DELIVERIES)
    parser.add_argument("--dry-run", action="store_true", help="Print without opening the delivery database or webhook.")
    parser.add_argument("--date", type=date.fromisoformat, help="Completed reporting date for --dry-run.")
    args = parser.parse_args(argv)
    now = datetime.now(BJ)
    cutoff = cutoff_for(now.date())
    if args.dry_run:
        cutoff = cutoff_for(args.date) if args.date else cutoff if cutoff <= now else cutoff - timedelta(days=1)
        if cutoff > now:
            parser.error("requested cutoff has not happened")
    elif args.date:
        parser.error("--date requires --dry-run")
    elif not cutoff <= now < cutoff + timedelta(minutes=15):
        print("Outside the 23:00 reporting window.")
        return 0
    text, missing = build_report(cutoff, args.db)
    if args.dry_run:
        print(text)
        return int(bool(missing))
    if missing and now < cutoff + timedelta(minutes=4):
        print("Waiting for complete inputs:", ", ".join(missing), file=sys.stderr)
        return 1
    try:
        target = webhook_target(os.environ.get("WECOM_WEBHOOK_URL", ""))
        status = deliver(cutoff, text, args.state, lambda message: post_report(target, message))
    except (NotAccepted, ValueError, OSError, sqlite3.Error) as exc:
        # Raw URL/HTTP exceptions may include the webhook path.
        print(f"Daily report failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    print(f"{cutoff.date()} delivery={status}" + (f" incomplete={','.join(missing)}" if missing else ""))
    # A retained reservation or ambiguous send requires manual investigation, not another POST.
    return 0 if status == "accepted" else 2


if __name__ == "__main__":
    sys.exit(main())
