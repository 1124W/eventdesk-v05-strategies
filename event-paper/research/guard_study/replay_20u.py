"""Historical stake sensitivity of the deployed AQT30m paper rule.

Run from event-paper/: python research/guard_study/replay_20u.py DATA_DIR OUT_DIR
Use --baseline-dir to check historical 1 U csv files from supplemental.py.
Each period starts flat. The entry-day loss trigger equals five stakes (5 or
100 U). Net P&L is checked before entry, so losses can cross the trigger.
"""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path

import numpy as np

from choose import confidence, profile, record
from study import VALID, BLIND, END, g, save, stamp
from supplemental import lane, replay


def simulate(signals, prices, first, start, end, stake):
    history, orders = [], []
    skipped, daily = Counter(), Counter()
    daily_loss_cents = stake * g.LOSS_STAKES * 100
    for minute, _, symbol, side, p, er in sorted(signals):
        t = minute + 2
        if t < start or t + 30 >= end:
            continue
        reason = g.block_reason(t, history, active=bool(history and t < history[0][1]),
                                daily_loss_cents=daily_loss_cents)
        if reason:
            skipped[reason] += 1
            continue
        entry, close = prices[symbol][[t-first, t-first+30]]
        if not np.isfinite(entry):
            skipped["missing_entry"] += 1
            continue
        if not np.isfinite(close):
            raise ValueError(f"Unpriced expiry: {symbol} {stamp(t+30)}")
        cents = stake * (g.PAYOUT[30] if (close-entry)*side > 0 else -100)
        history = [(t, t+30, cents)] + history[:19]
        day = str(stamp(t+480).date())
        daily[day] += cents
        orders.append(dict(entry_utc=str(stamp(t)), symbol=symbol, h=30, side=side,
                           p=p, er60=er, entry=float(entry), exit=float(close), pnl=cents/100,
                           minute=t, signal_bar_utc=str(stamp(minute)), stake_u=stake,
                           entry_date_beijing=day, day_net_u=daily[day]/100))
    summary = profile(orders, start, end)
    summary.update(stake_u=stake, daily_loss_u=daily_loss_cents/100,
                   net_per_stake=round(summary["ev"]/stake, 7),
                   block95=confidence(orders,start,end), skipped=dict(skipped),
                   stop_days=sum(v <= -daily_loss_cents for v in daily.values()),
                   worst_day_u=min(daily.values(), default=0)/100)
    return orders, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--threads", type=int, default=5)
    parser.add_argument("--baseline-dir", type=Path)
    args = parser.parse_args()
    if (g.PAYOUT[30], g.MAX_PER_DAY, g.MAX_DAILY_LOSS, g.PAUSE, g.LOSS_STAKES) != (85,16,10000,120,5):
        raise ValueError("Guard policy changed")
    args.out.mkdir(parents=True, exist_ok=True)
    if list(args.out.glob("stake_comparison*")):
        raise FileExistsError("Use a new output folder for another run")
    result = dict(daily_loss_stakes=5, cap=1, max_daily=16, cooldown=120, payout=0.85,
                  split_reset=True, post_hoc=True, entry_delay_after_close_minutes=1)
    for name, start, end in (("apr_aug", VALID, BLIND), ("sep_nov", BLIND, END)):
        first = start - 31*1440
        prices, signals = {}, []
        for pair in g.PAIRS:
            prices[pair], rows = lane(args.data, pair, first, start, end, args.threads)
            signals.extend(rows)
        result[name] = dict(gaps={s:int(np.isnan(p[start-first:]).sum()) for s,p in prices.items()})
        original, _ = replay(signals, prices, first, start, end, 0)
        for stake in (1,20):
            orders, summary = simulate(signals, prices, first, start, end, stake)
            if len(orders) != len(original) or any(
                any(new[k] != (value*stake if k == "pnl" else value) for k,value in old.items())
                for old,new in zip(original,orders)
            ):
                raise ValueError("Mismatch with supplemental 1 U baseline")
            if stake == 1 and args.baseline_dir:
                path = args.baseline_dir / f"aqt_{name}_standard_orders.csv"
                with path.open(encoding="utf8", newline="") as f:
                    prior = list(csv.DictReader(f))
                if prior != [{k:str(v) for k,v in row.items()} for row in original]:
                    raise ValueError("Mismatch with existing trades")
            result[name][f"{stake}u"] = summary
            record(args.out, f"stake_comparison_{name}_{stake}u", orders)
            print(name,stake,json.dumps({k:summary[k] for k in
                  ("n","wins","wr","pnl","dd","worst","block95","stop_days","worst_day_u")}),flush=True)
    save(args.out/"stake_comparison.json",result)


if __name__ == "__main__":
    main()
