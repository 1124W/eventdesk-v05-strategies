"""Check the frozen 30-minute BTC signal and exact target-second sensitivity in the recorded overlap."""
import argparse
import json
from decimal import Decimal
from pathlib import Path

import backtest as bt
from check_target_seconds import label, outcome, read_quotes, rows, price


def read_bars(paths):
    bars, overlaps = {}, 0
    for path in paths:
        for row in rows(path):
            t = int(row["time"])//1000
            if int(row["time"]) != t*1000 or t % 60:
                raise ValueError("Nonaligned minute")
            values = tuple(price(row[k]) for k in ("open","high","low","close"))
            if t in bars:
                if bars[t] != values:
                    raise ValueError("OHLC mismatch between the two index snapshots")
                overlaps += 1
            bars[t] = values
    completed = []
    for t in sorted(bars):
        if t%300 or not all(t+60*i in bars for i in range(5)):
            continue
        window = [bars[t+60*i] for i in range(5)]
        completed.append(dict(time=t*1000,open=float(window[0][0]),high=float(max(r[1] for r in window)),
                              low=float(min(r[2] for r in window)),close=float(window[-1][3])))
    return bars, completed, overlaps


def check(minutes, tail, seconds):
    frozen = json.loads((bt.HERE/"index_results.json").read_text(encoding="utf-8"))
    if bt.io.sha(minutes)!=frozen["index_sha256"] or bt.io.sha(bt.lib.MODEL_PATH)!=frozen["model_sha256"]:
        raise ValueError("Unexpected original HiBT snapshot or model")
    bars, m5, overlaps = read_bars((minutes,tail))
    quotes = read_quotes(seconds)
    start, end = min(quotes), max(quotes)+1
    period = bt.lib.DURATION_SECONDS
    offsets = (1,4)
    model = bt.lib.load_model()
    records = []
    for d in range(start//period*period,end,period):
        result = bt.lib.evaluate(m5,d*1000,model=model)
        if result["regime"]=="unknown":
            raise ValueError("Incomplete frozen model lookback")
        a = bars[d][0] if d in bars else None
        b = bars[d+period][0] if d+period in bars else None
        minute = outcome(a,b)
        leg = {"decision":label(d), "inside_quote_window":start<=d<end,
               "in_original_10d_scored_grid":bt.millis(frozen["start"])<=d*1000 and (d+period)*1000<bt.millis(frozen["end"]),
               "signal":result["direction"],"regime":result["regime"],"candidate":result["candidate"],"reason":result["reason"],
               "minute_entry":str(a) if a is not None else None, "minute_exit":str(b) if b is not None else None,
               "minute_direction":minute,"offsets":{}}
        for offset in offsets:
            start_price, end_price = quotes.get(d+offset), quotes.get(d+period+offset)
            drift = outcome(start_price, end_price)
            leg["offsets"][str(offset)] = {
                "entry":str(start_price) if start_price is not None else None,
                "exit":str(end_price) if end_price is not None else None,
                "direction":drift, "matches_minute":drift==minute if None not in (drift,minute) else None,
                "entry_abs_delta":str(abs(start_price-a)) if None not in (start_price,a) else None,
                "exit_abs_delta":str(abs(end_price-b)) if None not in (end_price,b) else None}
        records.append(leg)
    inside = [r for r in records if r["inside_quote_window"]]
    checks = {}
    for off in map(str,offsets):
        paired = [r for r in inside if r["offsets"][off]["direction"] is not None]
        compared = [r for r in paired if r["minute_direction"] is not None]
        selected = [r for r in paired if r["signal"]]
        wins = sum((1 if r["signal"]=="up" else -1)==r["offsets"][off]["direction"] for r in selected)
        ties = sum(r["offsets"][off]["direction"]==0 for r in selected)
        losses = len(selected)-ties-wins
        def max_delta(column):
            return str(max(Decimal(r["offsets"][off][column]) for r in compared)) if compared else None
        checks[off] = dict(paired=len(paired),unpaired=len(inside)-len(paired),minute_comparable=len(compared),
                           directions_same=sum(r["offsets"][off]["matches_minute"] for r in compared),
                           market_up=sum(r["offsets"][off]["direction"]==1 for r in paired),
                           market_down=sum(r["offsets"][off]["direction"]==-1 for r in paired),
                           market_ties=sum(r["offsets"][off]["direction"]==0 for r in paired),
                           selected_paired=len(selected),selected_unpaired=sum(bool(r["signal"]) for r in inside)-len(selected),
                           wins=wins,losses=losses,ties=ties,win_rate=wins/(wins+losses) if wins+losses else None,
                           max_entry_abs_delta=max_delta("entry_abs_delta"),max_exit_abs_delta=max_delta("exit_abs_delta"))
    return dict(window_start=label(start),window_end_exclusive=label(end), seconds=len(quotes),
                missing_seconds_inside_window=end-start-len(quotes), equal_overlapping_m1_bars=overlaps,
                opportunities_starting_in_window=len(inside),selected=sum(bool(r["signal"]) for r in inside),
                complete_prices_both_offsets=sum(all(r["offsets"][str(o)]["direction"] is not None for o in offsets) for r in inside),
                prior_boundary_decisions=len(records)-len(inside),checks=checks,decisions=records,
                sha256={"original_minutes":bt.io.sha(minutes),"tail_minutes":bt.io.sha(tail),
                        "target_seconds":bt.io.sha(seconds),"frozen_model":bt.io.sha(bt.lib.MODEL_PATH)})


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir",type=Path,required=True)
    folder=parser.parse_args().data_dir
    result=check(folder/"BTCUSDT-index-M1-recent.csv.gz",folder/"BTCUSDT-index-M1-target-seconds-20261126.csv.gz",
                 folder/"BTCUSDT-index-seconds-20261126.csv.gz")
    bt.io.write(bt.HERE/"target_seconds30.json",result)
