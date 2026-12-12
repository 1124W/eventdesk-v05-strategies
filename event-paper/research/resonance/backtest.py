"""三指标共振事件合约回放。输入已冻结的交易所 M1，所有金额按账本的整数分运算。"""

import argparse
import csv
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "server"))
from resonance import Events, PAPER_STAKE_U, Params

M = 60_000
DAY = 1440 * M
RATES = {10: 800, 30: 850}


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="minutes")


def as_ms(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None or stamp.second or stamp.microsecond:
        raise ValueError(f"Expected timestamp with zone on a minute boundary: {value}")
    return int(stamp.timestamp() * 1000)


def stake_cents(lots):
    if lots != PAPER_STAKE_U:
        raise ValueError(f"三指标共振事件合约每单固定 {PAPER_STAKE_U} USDT")
    return PAPER_STAKE_U * 100


@dataclass
class Stats:
    entries: int = 0
    wins: int = 0
    losses: int = 0
    ties: int = 0
    voids: int = 0
    flat_candidate_count: int = 0
    overlap_skipped: int = 0
    pnl: int = 0
    peak: int = 0
    drawdown: int = 0

    def record(self, status, delta):
        if status == "win":
            self.wins += 1
        elif status == "loss":
            self.losses += 1
        elif status == "tie":
            self.ties += 1
        elif status == "void":
            self.voids += 1
        else:
            raise ValueError(status)
        self.pnl += delta
        self.peak = max(self.peak, self.pnl)
        self.drawdown = max(self.drawdown, self.peak - self.pnl)

    def summary(self, stake):
        trades = self.wins + self.losses + self.ties
        return dict(
            entries=self.entries,
            trades=trades,
            wins=self.wins,
            losses=self.losses,
            ties=self.ties,
            voids=self.voids,
            pending=self.entries - trades - self.voids,
            win_rate_pct=round(100 * self.wins / trades, 4) if trades else None,
            net_units=self.pnl / 100,
            max_drawdown_units=self.drawdown / 100,
            return_on_staked_pct=round(100 * self.pnl / (stake * trades), 4) if trades else None,
            flat_candidate_count=self.flat_candidate_count,
            overlap_skipped=self.overlap_skipped,
        )


@dataclass
class ContractBook:
    minutes: int
    stake: int
    start_by_days: dict
    retrospective: bool = False
    order: tuple | None = None
    windows: dict = field(init=False)

    def __post_init__(self):
        self.windows = {d: Stats() for d in self.start_by_days}

    def relevant(self, entry):
        return (self.windows[d] for d, begin in self.start_by_days.items() if entry >= begin)

    def expire(self, now, price):
        # 未见到期分钟开盘价时作废，不能借用后面一根的价格。
        if self.order is None:
            return None
        entry, direction, entry_price = self.order
        due = entry + self.minutes * M
        if now < due:
            return None
        self.order = None
        if now > due or price is None:
            status, delta = "void", 0
        elif price == entry_price:
            status, delta = "tie", 0
        elif (price > entry_price) == (direction == "up"):
            status, delta = "win", (self.stake * RATES[self.minutes] + 500) // 1000
        else:
            status, delta = "loss", -self.stake
        for stats in self.relevant(entry):
            stats.record(status, delta)
        return (entry, due, direction, entry_price, price if now == due else None, status, delta / 100)

    def open(self, ts, price, direction, flat):
        if self.retrospective and flat:
            return
        if self.order is not None:
            for stats in self.relevant(ts):
                stats.overlap_skipped += 1
            return
        self.order = (ts, direction, price)
        for stats in self.relevant(ts):
            stats.entries += 1
            # 此字段仅为事后统计；正式账本的成交从不取决于该值。
            stats.flat_candidate_count += int(flat)


def analyze(candles, params, end, days, exchange, symbol, writer=None):
    starts = {d: end - d * DAY for d in days}
    coverage = {
        d: {"count": 0, "first": None, "last": None, "signals": 0, "flat_signals": 0} for d in days
    }
    events = Events(params)
    stake = stake_cents(params.Lots)
    books = [
        ContractBook(duration, stake, starts, retro) for duration in RATES for retro in (False, True)
    ]
    prior = None
    n = 0
    for ts, o, h, l, c in candles:
        if prior is not None and ts <= prior:
            raise ValueError("行情乱序或重复")
        prior = ts
        if ts >= end:
            break
        n += 1
        # 信号先使用已收盘状态产生，整个当前 K 线直到本循环的最后一步才送入指标。
        direction = events.event_direction(ts)
        observed_flat = o == h == l
        for days_, begin in starts.items():
            if ts < begin:
                continue
            s = coverage[days_]
            s["count"] += 1
            if s["first"] is None:
                s["first"] = ts
            s["last"] = ts
            s["signals"] += int(direction is not None)
            s["flat_signals"] += int(bool(direction and observed_flat))
        for book in books:
            record = book.expire(ts, o)
            if writer and record and not book.retrospective and record[0] >= min(starts.values()):
                writer.writerow((exchange, symbol, book.minutes, *record))
            if direction:
                book.open(ts, o, direction, observed_flat)
        events.on_close(ts, o, h, l, c)
    # 日报截止前已到期但数据停更属于作废；恰在截止时及之后到期保持待结。
    for book in books:
        record = book.expire(end - 1, None)
        if writer and record and not book.retrospective and record[0] >= min(starts.values()):
            writer.writerow((exchange, symbol, book.minutes, *record))
    rows = []
    for duration in RATES:
        official, retrospective = [b for b in books if b.minutes == duration]
        for d, begin in starts.items():
            cov = coverage[d]
            rows.append(
                dict(
                    exchange=exchange,
                    symbol=symbol,
                    duration_minutes=duration,
                    window_days=d,
                    start_utc=iso(begin),
                    end_utc=iso(end),
                    available_start_utc=iso(cov["first"]) if cov["count"] else None,
                    available_end_exclusive_utc=iso(cov["last"] + M) if cov["count"] else None,
                    bars=cov["count"],
                    expected_bars=d * 1440,
                    coverage_pct=round(100 * cov["count"] / (d * 1440), 4),
                    complete=cov["count"] == d * 1440,
                    signals=cov["signals"],
                    flat_signal_count=cov["flat_signals"],
                    payout=RATES[duration] / 1000,
                    **official.windows[d].summary(stake),
                    retrospective_flat=retrospective.windows[d].summary(stake),
                )
            )
    return rows, n


def load_candles(path):
    with gzip.open(path, "rt", encoding="ascii", newline="") as f:
        r = csv.reader(f)
        if next(r) != ["ts", "open", "high", "low", "close"]:
            raise ValueError("Invalid M1 header")
        for t, o, h, l, c in r:
            yield int(t), float(o), float(h), float(l), float(c)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--inputs", type=Path, required=True, help="含 inputs.json 及四个 M1 CSV.gz 的目录")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--orders", type=Path, help="可选：写出正式口径已结算和作废订单逐笔明细")
    p.add_argument("--params", type=Path, help="与后台 Params 同名字段的 JSON 对象")
    p.add_argument("--windows", type=int, nargs="+", default=[365, 180, 30])
    args = p.parse_args()
    if any(d <= 0 for d in args.windows) or len(set(args.windows)) != len(args.windows):
        p.error("窗口天数无效")
    params = Params(**(json.loads(args.params.read_text(encoding="utf-8-sig")) if args.params else {}))
    stake_cents(params.Lots)
    manifest = json.loads((args.inputs / "inputs.json").read_text(encoding="utf-8"))
    end = as_ms(manifest["end_utc"])
    report = dict(
        as_of_utc=iso(end),
        default_params=asdict(Params()),
        params=asdict(params),
        candle_minutes=1,
        enabled_market="hibt",
        windows_days=args.windows,
        method_version=1,
        price_bases={
            "hibt": "HiBT index M1 open",
            "binance": "Binance spot M1 open (research comparison)",
        },
        win_rate_definition="wins / (wins+losses+ties)",
        pnl_definition="win: stake * payout rounded half-up to cents; loss: -stake; tie/void: 0",
        execution="Latest fully closed M1 indicators; next M1 open; expiry target M1 open; one independent fixed-term position per market, symbol and horizon.",
        live_difference="Live HiBT requires timely observed opening quotes and skips unavailable entries. Historical M1 opens are idealized proxies; the backtest has no push timing, bid/ask or independent at-open halt flags.",
        coverage_definition="Actual M1 rows divided by expected minutes in the requested UTC window; no forward filling. Missing target price voids the order. Missing bars reset indicator warm-up.",
        flat_definition="Main replay uses no end-of-bar information at entry. Source lacks at-open halt flags. retrospective_flat reruns the full book skipping bars later seen to have O=H=L.",
        sample_definition="Windows use entry timestamps. Only outcomes available strictly before as_of_utc are counted. Pending and void excluded from win rate.",
        core_sha256=hashlib.sha256(
            (HERE.parents[1] / "server" / "resonance.py").read_bytes()
        ).hexdigest(),
        input_manifest_sha256=hashlib.sha256((args.inputs / "inputs.json").read_bytes()).hexdigest(),
        datasets=[],
        rows=[],
    )
    out_file = args.orders.open("w", encoding="utf-8", newline="") if args.orders else None
    try:
        writer = csv.writer(out_file) if out_file else None
        if writer:
            writer.writerow(
                (
                    "exchange",
                    "symbol",
                    "minutes",
                    "entry_ms",
                    "due_ms",
                    "direction",
                    "entry_price",
                    "expiry_price",
                    "status",
                    "pnl_units",
                )
            )
        for desc in manifest["datasets"]:
            path = args.inputs / desc["file"]
            if (
                path.parent != args.inputs
                or hashlib.sha256(path.read_bytes()).hexdigest() != desc["sha256"]
            ):
                raise ValueError(f"Input verification failed: {desc['file']}")
            rows, n = analyze(
                load_candles(path), params, end, args.windows, desc["exchange"], desc["symbol"], writer
            )
            if n != desc["count"]:
                raise ValueError("行数与冻结清单不一致")
            report["datasets"].append({k: v for k, v in desc.items() if k != "sources"})
            report["rows"].extend(rows)
            print(desc["exchange"], desc["symbol"], n, "bars processed", flush=True)
    finally:
        if out_file:
            out_file.close()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_name(args.out.name + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(args.out)


if __name__ == "__main__":
    main()
