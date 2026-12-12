"""Guard. No network, no external ML runtime. All times are UTC epoch minutes."""
import math
import struct
from resonance import PAPER_STAKE_U

WINDOWS = (3, 10, 30, 60, 120, 240)
FEATURES = ["eth", "tod_s", "tod_c", "sigma", "last", "body", "flow", "vol_spike"]
FEATURES += [f"{kind}{w}" for w in WINDOWS
             for kind in ("move", "er", "pos", "flow", "vol", "mean")]
PAIRS = ("BTCUSDT", "ETHUSDT")
PAYOUT = {10: 80, 30: 85}
MAX_PER_DAY = 16
LOSS_STAKES = 5
MAX_DAILY_LOSS = LOSS_STAKES * PAPER_STAKE_U * 100  # USDT cents
PAUSE = 120
HISTORY = 241


def inputs(symbol, bars):
    """Binance futures rows ending at the close of the signal minute, in ascending order."""
    bars = bars[-HISTORY:]
    if len(bars) != HISTORY or symbol not in PAIRS:
        raise ValueError("行情预热不足")
    if any(int(b[0])-int(a[0]) != 60000 for a,b in zip(bars,bars[1:])):
        raise ValueError("分钟行情不连续")
    close, high, low, volume, signed = [], [], [], [], []
    for row in bars:
        op, hi, lo, cl, v, buy = map(float, (row[1],row[2],row[3],row[4],row[5],row[9]))
        if not (0 < lo <= min(op,cl) <= max(op,cl) <= hi and 0 <= buy <= v and v > 0
                and all(map(math.isfinite, (op,hi,lo,cl,v,buy)))):
            raise ValueError("永续分钟线无效")
        close.append(cl)
        high.append(hi)
        low.append(lo)
        volume.append(v)
        signed.append(2*buy-v)
    ret = [math.log(b/a) for a,b in zip(close,close[1:])]
    sigma = math.sqrt(sum(r*r for r in ret[-60:])/60) + 1e-9
    phase = 2*math.pi*((int(bars[-1][0])//60000)%1440)/1440
    x = [float(symbol == 'ETHUSDT'), math.sin(phase), math.cos(phase), sigma, ret[-1]/sigma,
         (cl/op-1)/sigma, signed[-1]/v, v/(sum(volume[-60:])/60)]
    for w in WINDOWS:
        move = math.log(cl/close[-w-1])
        v_sum = sum(volume[-w:])
        floor = min(low[-w:])
        x.extend([move/(sigma*math.sqrt(w)), move/(sum(map(abs, ret[-w:]))+1e-9),
                  (cl-floor)/(max(high[-w:])-floor+1e-9), sum(signed[-w:])/v_sum,
                  math.sqrt(sum(r*r for r in ret[-w:])/w)/sigma,
                  (cl/(sum(close[-w:])/w)-1)/sigma])
    return [struct.unpack("<f",struct.pack("<f",v))[0] for v in x]


def score(trees, x):
    if len(x) != len(FEATURES) or not all(map(math.isfinite, x)):
        raise ValueError("无效特征")
    total = 0.
    for nodes in trees:
        i = 0
        while len(nodes[i]) > 1:
            feature, cut, left, right = nodes[i]
            i = left if x[feature] <= cut else right
        total += nodes[i][0]
    return 1/(1+math.exp(-total))


def direction(p, er, policy):
    side = 1 if p >= 0.5 else -1
    if max(p,1-p) < policy["threshold"]:
        return 0
    mode = policy["mode"]
    if mode == "all":
        return side
    if mode == "range":
        return side if abs(er)<0.2 else 0
    if mode == "brake":
        return 0 if er*side <= -0.35 else side
    if mode == "trend":
        return side if er*side >= 0.35 else 0
    raise ValueError("未知市场状态规则")


def block_reason(minute, last, active=False, *, daily_loss_cents=MAX_DAILY_LOSS):
    """Last orders in descending entry order: (entry_min, expiry_min, signed cents).
    P&L belongs to the entry day (UTC+8). Cooldown crosses midnight.
    """
    if active:
        return "已有模拟持仓或到期价待核对"
    day = (minute+480)//1440
    today = [p for t,_,p in last if (t+480)//1440==day]
    if len(today)>=MAX_PER_DAY:
        return "当日笔数上限"
    if sum(today)<=-daily_loss_cents:
        return f"当日净亏损达到 {daily_loss_cents/100:g} U"
    if len(last)>=3 and all(row[2]<0 for row in last[:3]) and minute<last[0][1]+PAUSE:
        return "连续亏损冷却中"
    return ""
