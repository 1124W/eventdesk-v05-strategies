"""Calibrate independent BTC/ETH rules with one pooled five-model ensemble per maturity."""
import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd

from backtest import SEEDS, Window, calibration_grid, evaluate, fit_scores, read_assets, select_rule, utc_day
from features import FEATURES, SYMBOLS

START, CUT, END = map(utc_day, ('2023-05-25','2026-01-01','2026-06-11'))
RATES = {10: .8, 30: .85}


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False), encoding='utf-8')


def train_30(panel, destination, jobs):
    destination.parent.mkdir(exist_ok=True, parents=True)
    assets = read_assets(panel, START, CUT, END)
    models = {}
    eth_scores, counts = fit_scores(assets, CUT, jobs, models, horizon=pd.Timedelta(minutes=30))
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp)/'result'
        stage.mkdir()
        for name, data in models.items():
            (stage/name).write_bytes(data)
        np.save(stage/'eth_scores.npy', eth_scores)
        write_json(stage/'training.json', dict(horizon_minutes=30, cut=CUT.isoformat(), training_rows=counts,
                                              panel_sha256=digest(panel), model_sha256={n:digest(stage/n) for n in models}))
        stage.rename(destination)




def score_frame(frame, models, jobs):
    matrix = frame[FEATURES].to_numpy(dtype=np.float32)
    scored = np.full(len(frame), np.nan)
    for start in range(0, len(frame), 65_536):
        block = matrix[start:start+65_536]
        valid = np.isfinite(block).all(axis=1)
        if not valid.any():
            continue
        rows = block[valid]
        total = np.zeros(len(rows))
        for model in models:
            total += model.predict(rows, num_threads=jobs)
        scored[start:start+len(block)][valid] = total / len(models)
    return scored


def load_native(directory, summary):
    models = []
    for seed in SEEDS:
        path = directory/f'model-{seed}.txt'
        if digest(path) != summary['model_sha256'][path.name]:
            raise ValueError(f'Incorrect checkpoint for {path.name}')
        models.append(lgb.Booster(model_str=path.read_text(encoding='utf-8')))
    return models


def settlement_curve(trades):
    dates = pd.date_range(CUT, END, freq='D', inclusive='left')
    if trades.empty:
        return [dict(date_utc=d.strftime('%Y-%m-%d'),trades=0,wins=0,equity=0.,drawdown=0.) for d in dates]
    ordered = trades.sort_values(['expiry_time','entry_time'], kind='stable').copy()
    # 1U 档胜负可用整数分精确累计，避免浮点舍入影响历史净值和回撤。
    cents = np.rint(100*ordered.net_pnl).astype(np.int64)
    ordered['equity_cents'] = cents.cumsum()
    ordered['peak_cents'] = np.maximum.accumulate(ordered.equity_cents.clip(lower=0))
    ordered['date'] = pd.to_datetime(ordered.expiry_time,utc=True).dt.normalize()
    by_day = ordered.groupby('date').agg(trades=('win','size'),wins=('win','sum'),
                                         equity=('equity_cents','last'),peak=('peak_cents','last')).reindex(dates)
    by_day[['equity','peak']] = by_day[['equity','peak']].ffill().fillna(0)
    by_day[['trades','wins']] = by_day[['trades','wins']].fillna(0)
    return [dict(date_utc=d.strftime('%Y-%m-%d'), trades=int(r.trades), wins=int(r.wins),
                 equity=int(r.equity)/100, drawdown=int(r.peak-r.equity)/100) for d,r in by_day.iterrows()]


def joint_backtest(signals, lane_order, output):
    from heapq import heappop, heappush
    from scipy.stats import binomtest

    order = {key:i for i,key in enumerate(lane_order)}
    ordered = pd.concat(signals,ignore_index=True)
    ordered['priority'] = ordered.lane.map(order)
    ordered = ordered.sort_values(['entry_time','priority']).reset_index(drop=True)
    active = []
    accepted = []
    for r in ordered.itertuples():
        while active and active[0] <= r.entry_time:
            heappop(active)
        if len(active) == 5:
            continue
        heappush(active,r.expiry_time)
        accepted.append(r.Index)
    # 同一决策分钟最多在每组开一笔。若多组同秒到期，按开仓时点与固定组顺序处理。
    trades = ordered.loc[accepted].sort_values(['expiry_time','entry_time','priority'],kind='stable').copy()
    trades.drop(columns='priority',inplace=True)
    cents = np.rint(100*trades.net_pnl).astype(np.int64)
    equity = cents.cumsum()
    drawdown = equity.clip(lower=0).cummax()-equity
    trades['cumulative_pnl'] = equity/100
    trades['drawdown'] = drawdown/100
    trades.to_csv(output/'joint_trades.csv',index=False)
    n = len(trades)
    wins = int(trades.win.sum())
    interval = binomtest(wins,n).proportion_ci(method='wilson') if n else None
    days = (END-CUT).days
    stats = dict(calendar_days=days,trades=n,wins=wins,losses=n-wins,ties=int(trades.tie.sum()),
                 long=int(trades.direction.eq('UP').sum()),short=int(trades.direction.eq('DOWN').sum()),
                 win_rate=wins/n if n else None,wilson95=[interval.low,interval.high] if n else None,
                 trades_per_day=n/days,net_ev_per_stake=cents.sum()/(100*n) if n else None,
                 net_pnl_stakes=int(cents.sum())/100,max_drawdown_stakes=int(drawdown.max())/100 if n else 0.,
                 raw_signals=len(ordered),skipped_cap=len(ordered)-n)
    curve = settlement_curve(trades)
    pd.DataFrame(curve).to_csv(output/'joint_daily.csv',index=False)
    return dict(status='EVALUATED',holdout=stats,curve=curve,concurrency=5,
                decision_priority=list(lane_order),by_lane={k:int(trades.lane.eq(k).sum()) for k in lane_order})


def run_suite(panel, source10, source30, output, jobs):
    raw10 = json.loads((source10/'summary.json').read_bytes())
    meta30 = json.loads((source30/'training.json').read_bytes())
    sha = digest(panel)
    if meta30['panel_sha256']!=sha or meta30['cut']!=CUT.isoformat():
        raise ValueError('30m models were trained with a different input or cut')
    if (raw10['feature_count']!=len(FEATURES) or raw10['model_seeds']!=list(SEEDS)
            or not all(raw10[k]==v.isoformat() for k,v in [('train_start',START),('cut',CUT),('end_exclusive',END)])
            or digest(Path(raw10['input_panel']))!=sha):
        raise ValueError('10m frozen release does not match the supplied research panel')
    pools = {10:(source10,raw10), 30:(source30,meta30)}
    models = {h:load_native(d,m) for h,(d,m) in pools.items()}
    lanes = []
    signals = []
    output.parent.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(dir=output.parent,prefix='.suite-') as scratch:
        stage = Path(scratch)/'release'
        stage.mkdir()
        for symbol in SYMBOLS:
            frame = pd.read_parquet(panel,filters=[('symbol','==',symbol)],columns=['ts','close',*FEATURES])
            frame = frame.set_index('ts').sort_index().loc[lambda x:(x.index>=START)&(x.index<END)]
            if frame.index.has_duplicates or not frame.index.is_monotonic_increasing:
                raise ValueError('Invalid source minutes')
            targets = frame[['close']]
            for h,(src,meta) in pools.items():
                lane = f'{symbol}-{h}'
                local = stage/lane
                local.mkdir()
                if h==30 and symbol=='ETHUSDT':
                    scores = np.load(src/'eth_scores.npy',allow_pickle=False)
                    if len(scores)!=len(frame):raise ValueError('30m score index mismatch')
                else:
                    scores = score_frame(frame,models[h],jobs)
                train = Window(targets,scores,START,CUT,h)
                grid = calibration_grid(train)
                winner = select_rule(grid)
                grid.to_csv(local/'training_grid.csv',index=False)
                for name in meta['model_sha256']:
                    shutil.copyfile(src/name, local/name)
                info = dict(symbol=symbol,horizon_minutes=h,concurrency=5,stake=1,payout=RATES[h],
                            round_trip_cost_per_stake=0.,break_even=1/(1+RATES[h]),train_start=START.isoformat(),
                            cut=CUT.isoformat(),end_exclusive=END.isoformat(),model_seeds=list(SEEDS),
                            training_rows=meta['training_rows'],feature_count=len(FEATURES),
                            input_panel_sha256=sha,feature_version='reconstructed-75-v1',
                            model_sha256=meta['model_sha256'],status='INFEASIBLE',rule=None,holdout=None)
                curve = []
                if winner is not None:
                    lookback, alpha = int(winner.lookback),float(winner.alpha)
                    test = Window(targets,scores,CUT,END,h)
                    trades,daily,stats = evaluate(test,lookback,alpha,RATES[h],0.)
                    # 作为联合回放的输入保留全部合法信号，交给账户统一裁剪并发。
                    all_hits,_,_ = evaluate(test,lookback,alpha,RATES[h],0.,cap=h)
                    all_hits.insert(0,'lane',lane)
                    signals.append(all_hits)
                    trades.to_csv(local/'trades.csv',index=False)
                    daily.to_csv(local/'daily.csv',index=False)
                    curve = settlement_curve(trades)
                    info.update(status='EVALUATED',rule=dict(lookback_days=lookback,alpha_each_tail=alpha,
                                training_wr=float(winner.wr),training_trades_per_day=float(winner.trades_per_day)),holdout=stats)
                if symbol=='ETHUSDT' and h==10:
                    pd.testing.assert_frame_equal(pd.read_csv(local/'trades.csv'),pd.read_csv(source10/'trades.csv'))
                    pd.testing.assert_frame_equal(pd.read_csv(local/'training_grid.csv'),pd.read_csv(source10/'training_grid.csv'))
                write_json(local/'summary.json',info)
                lanes.append({**{k:info[k] for k in ('symbol','horizon_minutes','payout','status','rule','holdout')},
                              'curve':curve,'feasible_candidates':int(grid.in_band.sum())})
                print(lane,info['status'],info['holdout'],flush=True)
            del frame, targets
        lane_order=[f'{s}-{h}' for s in SYMBOLS for h in pools]
        joint=joint_backtest(signals,lane_order,stage) if signals else dict(status='INFEASIBLE',holdout=None,curve=[])
        write_json(stage/'report.json',dict(schema_version=1,name='10min/30min极值',train_start=START.isoformat(),
                   cut=CUT.isoformat(),end_exclusive=END.isoformat(),stake=1,lanes=lanes,joint=joint))
        stage.rename(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest='action',required=True)
    train = commands.add_parser('train-30')
    run = commands.add_parser('evaluate')
    for cmd in (train,run):
        cmd.add_argument('--panel', type=Path, required=True)
        cmd.add_argument('--out', type=Path, required=True)
        cmd.add_argument('--jobs', type=int, default=7)
    run.add_argument('--frozen-10', type=Path, required=True)
    run.add_argument('--trained-30', type=Path, required=True)
    args = parser.parse_args()
    if args.action=='train-30':
        train_30(args.panel,args.out,args.jobs)
    else:
        run_suite(args.panel,args.frozen_10,args.trained_30,args.out,args.jobs)
