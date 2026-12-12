"""复现 BTC/ETH 极值研究的 75 个 float32 特征及五个 LightGBM 二分类器。生产仅用标准库。"""
import hashlib
import json
import math
import statistics
import struct
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path

MINUTE = 60_000
WINDOWS = (3, 5, 15, 30, 60, 240)
RATIOS = ("count_long_short_ratio", "count_toptrader_long_short_ratio",
          "sum_toptrader_long_short_ratio", "sum_taker_long_short_vol_ratio")
BUCKETS = ("all", "small", "medium", "large", "late")
FEATURES = (["a_body", "a_range", "a_upper_wick", "a_lower_wick", "a_position"]
            + [f"a_{name}_{w}" for w in WINDOWS for name in
               ("ret", "vol", "position", "sma_gap", "volume_ratio", "rsi")]
            + [f"b_{name}_{w}" for w in (1, 5, 15, 60) for name in ("imb", "trade_size", "divergence")]
            + [f"d2_z_{name}" for name in RATIOS] + ["d2_global_change_60"]
            + [f"e_{bucket}_{w}" for w in (1, 15) for bucket in BUCKETS]
            + ["fg_day_sin", "fg_day_cos", "fg_week_sin", "fg_week_cos", "fg_peer_ret_5",
               "fg_peer_ret_60", "fg_peer_imb_15"])
SEEDS = (7, 108, 209, 310, 411)


def ratio(x, y, neutral=0.0):
    return x/y if y else neutral


def imbalance(bars):
    return ratio(sum(2*b["taker_quote"]-b["quote"] for b in bars), sum(b["quote"] for b in bars))


def features(slot, primary, peer, metrics, flows):
    # 输入收盘时间一律为 open_time + 60 秒；不连续的 K 线不得拼接。
    for bars, required in ((primary, 241), (peer, 61)):
        if len(bars) < required or any(row["slot"] != slot-(i*MINUTE) for i,row in enumerate(reversed(bars[-required:]))):
            raise ValueError("永续合约分钟线不足或不连续")
    last = primary[-1]
    close, opening, hi, lo = (last[n] for n in ("close", "open", "high", "low"))
    vector = [close/opening-1, hi/lo-1, (hi-max(opening,close))/opening,
              (min(opening,close)-lo)/opening, ratio(close-lo, hi-lo, .5)]
    for w in WINDOWS:
        scope = primary[-w:]
        changes = [b["close"]/a["close"]-1 for a,b in zip(primary[-w-1:-1],scope)]
        lowest, highest = min(b["low"] for b in scope), max(b["high"] for b in scope)
        vector.extend([close/primary[-w-1]["close"]-1, statistics.pstdev(changes),
                       ratio(close-lowest,highest-lowest,.5), close/statistics.fmean(b["close"] for b in scope)-1,
                       ratio(last["quote"],statistics.fmean(b["quote"] for b in scope),1),
                       ratio(sum(max(x,0) for x in changes),sum(abs(x) for x in changes),.5)])
    for w in (1,5,15,60):
        scope = primary[-w:]
        imb = imbalance(scope)
        ret = close/primary[-w-1]["close"]-1
        vector.extend([imb, math.log1p(ratio(sum(b["quote"] for b in scope),sum(b["count"] for b in scope))),
                       (1 if ret>0 else -1 if ret<0 else 0)-imb])

    # 与研究面板相同，以各 UTC 分钟收盘前 1 秒为发布截止点，向前取可见指标。
    times = sorted(metrics)
    stamps = [slot-i*MINUTE for i in reversed(range(1440))]
    obs = [bisect_right(times,t-1000)-1 for t in stamps]
    if sum(ix >= 0 for ix in obs) < 240 or obs[-61] < 0:
        raise ValueError("多空比历史不足")
    logged = {key: [math.log(metrics[times[i]][key]) for i in obs if i>=0] for key in RATIOS}
    for key in RATIOS:
        v = logged[key]
        vector.append(ratio(v[-1]-statistics.fmean(v),statistics.pstdev(v)))
    v = logged[RATIOS[0]]
    vector.append(v[-1]-v[-61])
    for w in (1,15):
        window = [flows[slot-i*MINUTE] for i in range(w)]
        for bucket in BUCKETS:
            vector.append(ratio(sum(f[bucket][0] for f in window),sum(f[bucket][1] for f in window)))
    dt = datetime.fromtimestamp(slot/1000,timezone.utc)
    minute = dt.hour*60+dt.minute
    for phase in (minute/1440,(dt.weekday()+minute/1440)/7):
        vector.extend([math.sin(2*math.pi*phase),math.cos(2*math.pi*phase)])
    vector.extend([peer[-1]["close"]/peer[-w-1]["close"]-1 for w in (5,60)])
    vector.append(imbalance(peer[-15:]))
    if not all(map(math.isfinite,vector)):
        raise ValueError("存在无效研究特征")
    return struct.unpack("<75f",struct.pack("<75f",*vector))


def load_trees(data):
    # 本研究固定使用 binary logistic、无类别特征、有限值、单棵树/迭代。
    head, *parts = data.decode("ascii").split("\nTree=")
    fields = dict(line.split("=",1) for line in head.splitlines() if "=" in line)
    if (fields.get("objective") != "binary sigmoid:1" or fields.get("num_tree_per_iteration")!="1"
            or fields.get("feature_names","").split()!=FEATURES or not parts):
        raise ValueError("冻结模型的目标或特征顺序不匹配")
    trees=[]
    for part in parts:
        raw=dict(line.split("=",1) for line in part.split("\n\n",1)[0].splitlines()[1:] if "=" in line)
        idx, left, right = ([int(x) for x in raw[k].split()] for k in ("split_feature","left_child","right_child"))
        cuts, leaves = ([float(x) for x in raw[k].split()] for k in ("threshold","leaf_value"))
        decisions = [int(x) for x in raw["decision_type"].split()]
        if (any(flag & 1 or (flag>>2)&3 == 1 for flag in decisions) or len(idx)+1!=len(leaves)
                or not (len(idx)==len(cuts)==len(left)==len(right)==len(decisions))
                or any(i<0 or i>=75 for i in idx) or any(not math.isfinite(v) for v in (*cuts,*leaves))):
            raise ValueError("不支持此 LightGBM 树结构")
        for parent, (lc,rc) in enumerate(zip(left,right)):
            if any(not (-len(leaves)<=child<0 or parent<child<len(idx)) for child in (lc,rc)):
                raise ValueError("LightGBM 子节点无效")
        trees.append((idx,cuts,left,right,leaves))
    return trees


def model_score(trees, row):
    total=0.
    for idx,cuts,left,right,leaves in trees:
        node=0 if idx else -1
        while node>=0:
            node=left[node] if row[idx[node]]<=cuts[node] else right[node]
        total+=leaves[~node]
    return 1/(1+math.exp(-total))


class Frozen:
    def __init__(self, directory, raw):
        summary=json.loads(raw)
        self.symbol = summary["symbol"]
        self.horizon = summary["horizon_minutes"]
        self.feasible = summary["status"] == "EVALUATED"
        if (summary["status"] not in ("EVALUATED", "INFEASIBLE") or self.symbol not in ("BTCUSDT", "ETHUSDT")
                or summary["feature_version"]!="reconstructed-75-v1" or summary["model_seeds"]!=list(SEEDS)
                or self.horizon not in (10,30) or summary["concurrency"]!=5
                or summary["stake"]!=1 or summary["payout"]!={10:.8,30:.85}[self.horizon] or summary["round_trip_cost_per_stake"]!=0):
            raise ValueError("冻结研究元数据不匹配")
        expected_dates={"train_start":"2023-05-25T00:00:00+00:00","cut":"2026-01-01T00:00:00+00:00",
                        "end_exclusive":"2026-06-11T00:00:00+00:00"}
        if (any(summary.get(k)!=date for k,date in expected_dates.items()) or summary.get("feature_count")!=75
                or set(summary["model_sha256"])!={f"model-{seed}.txt" for seed in SEEDS}):
            raise ValueError("冻结研究时间窗或模型清单不匹配")
        rule=summary["rule"]
        self.lookback = self.alpha = None
        if self.feasible:
            self.lookback, self.alpha = rule["lookback_days"], rule["alpha_each_tail"]
            if self.lookback not in (14,28) or not .0015<=self.alpha<=.0065 or not 10.2<=rule["training_trades_per_day"]<=12:
                raise ValueError("冻结参数未达到训练约束")
        elif rule is not None:
            raise ValueError("无可行组合的模型不允许配置交易阈值")
        self.key=hashlib.sha256(raw).hexdigest()
        self.models=[]
        for seed in SEEDS:
            name=f"model-{seed}.txt"
            b=(Path(directory)/name).read_bytes()
            if hashlib.sha256(b).hexdigest()!=summary["model_sha256"][name]:
                raise ValueError("冻结模型摘要不匹配")
            self.models.append(load_trees(b))

    def predict(self, vector):
        return sum(model_score(m,vector) for m in self.models)/len(self.models)
