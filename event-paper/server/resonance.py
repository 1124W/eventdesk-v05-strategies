"""布林通道、CCI、MACD 共振与双均线交叉。只依赖 Python 标准库。

on_close 接收已收盘的一分钟 K 线，其时间戳为该分钟的开盘时刻（毫秒）。
下一分钟开盘时再调用 on_open 或 event_direction。二者均不接收当根高低价。
"""
from collections import deque
from dataclasses import dataclass
from decimal import Decimal, localcontext
from math import fsum, isfinite, sqrt, ulp
from numbers import Integral, Real


MINUTE = 60_000
PAPER_STAKE_U = 250


# 一、Params：周期单位均为一分钟 K 线根数；Lots 为单次开仓数量。
@dataclass(frozen=True)
class Params:
    BollLen: int = 20
    BollK: float = 2.0
    CciLen: int = 14
    MacdFast: int = 12
    MacdSlow: int = 26
    MacdSignal: int = 9
    MaShort: int = 20
    MaLong: int = 60
    EnableLong: bool = True
    EnableShort: bool = True
    Lots: float = PAPER_STAKE_U

    def __post_init__(self):
        for name in ("BollLen", "CciLen", "MacdFast", "MacdSlow", "MacdSignal", "MaShort", "MaLong"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Integral) or value < 1:
                raise ValueError(f"{name} 须为正整数")
        if self.MacdFast >= self.MacdSlow or self.MaShort >= self.MaLong:
            raise ValueError("快线周期必须小于对应的慢线周期")
        for name in ("BollK", "Lots"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(value) or value <= 0:
                raise ValueError(f"{name} 须为有限正数")
        if not isinstance(self.EnableLong, bool) or not isinstance(self.EnableShort, bool):
            raise ValueError("方向开关须为布尔值")

    @property
    def warmup(self):
        # MACD 慢线和信号线有两层平滑；还要多一根才能比较 [1] 和 [2]。
        return 1 + max(self.BollLen, self.CciLen, self.MacdSlow + self.MacdSignal - 1, self.MaLong)


# 二、Vars：一根已收盘 K 线上的指标及确认结果，不含下一根的报价。
@dataclass(frozen=True)
class Vars:
    time: int
    close: float
    Mid: float
    Std: float
    Upper: float
    Lower: float
    CCI: float
    DIF: float
    DEA: float
    MaS: float
    MaL: float
    ready: bool
    golden_cross: bool
    death_cross: bool
    long_signal: bool
    short_signal: bool
    close_long: bool
    close_short: bool


@dataclass(frozen=True)
class Fill:
    time: int
    action: str
    price: float
    lots: float


def _minute(stamp):
    if isinstance(stamp, bool) or not isinstance(stamp, Integral) or stamp < 0 or stamp % MINUTE:
        raise ValueError("时间戳须为对齐到分钟的 Unix 毫秒")
    return int(stamp)


def _mean(window):
    # 相同报价的均值必须仍是该报价；先移除公共报价可避免产生虚假的均线交叉。
    anchor = window[0]
    return anchor + fsum(v - anchor for v in window) / len(window)


def _ma_order(short, long, long_window, short_period):
    # 价格刻度上的两个均线数学相等时，分别计算的浮点均值可能相差一个 ULP。
    # 极接近才按十进制价格把两个窗口的和交叉相乘；真正极小的价差也保留方向。
    if abs(short - long) > 4 * max(ulp(short), ulp(long)):
        return 1 if short > long else -1
    if long_window.count(long_window[0]) == len(long_window):
        return 0
    quotes = [Decimal(str(close)) for close in long_window]
    with localcontext() as ctx:
        # 覆盖价格的有效刻度、窗口求和及随后乘以周期的全部十进制位。
        ctx.prec = (max(q.adjusted() for q in quotes) - min(q.as_tuple().exponent for q in quotes)
                    + 2 * len(str(len(quotes))) + 2)
        left = sum(quotes[-short_period:]) * len(quotes)
        right = sum(quotes) * short_period
    return (left > right) - (left < right)


# 三、Events：指标只在收盘事件更新；开盘事件独立处理趋势持仓。
class Events:
    def __init__(self, params=None):
        self.params = params if params is not None else Params()
        p = self.params
        self._windows = {size: deque(maxlen=size) for size in (p.BollLen, p.MaShort, p.MaLong)}
        self._typical = deque(maxlen=p.CciLen)
        self._af = 2 / (p.MacdFast + 1)
        self._as = 2 / (p.MacdSlow + 1)
        self._ad = 2 / (p.MacdSignal + 1)
        self._reset_history()
        self.position = "flat"
        self._last_open = None

    def _reset_history(self):
        for window in self._windows.values():
            window.clear()
        self._typical.clear()
        self._count = 0
        self._fast = self._slow = 0.0
        self._last_ohlc = None
        self._ma_side = None
        self.vars = None

    def on_close(self, time_ms, open_price, high, low, close):
        """提交完整 OHLC。缺失一分钟即重新预热，重复的相同收盘消息可安全重放。"""
        stamp = _minute(time_ms)
        open_price, high, low, close = ohlc = tuple(map(float, (open_price, high, low, close)))
        if (not all(isfinite(v) and v > 0 for v in ohlc)
                or low > min(open_price, close) or high < max(open_price, close)):
            raise ValueError("OHLC 价格无效")
        prev = self.vars
        if prev is not None:
            if stamp == prev.time and ohlc == self._last_ohlc:
                return prev
            if stamp <= prev.time:
                raise ValueError("收盘时间倒序或同一分钟数据冲突")
            if stamp != prev.time + MINUTE:
                self._reset_history()
                prev = None

        p = self.params
        self._count += 1
        self._last_ohlc = ohlc
        for window in self._windows.values():
            window.append(close)
        means = {size: _mean(window) if len(window) == size else float("nan")
                 for size, window in self._windows.items()}
        mid, short, long = means[p.BollLen], means[p.MaShort], means[p.MaLong]
        std = (sqrt(fsum((v - mid) ** 2 for v in self._windows[p.BollLen]) / p.BollLen)
               if self._count >= p.BollLen else float("nan"))

        # 同一窗口内的每个 TP 都减去同一个 TpMa，使用平均绝对偏差。
        tp = (high + low + close) / 3
        self._typical.append(tp)
        cci = 0.0
        if len(self._typical) == p.CciLen:
            tp_mean = _mean(self._typical)
            deviation = fsum(abs(v - tp_mean) for v in self._typical) / p.CciLen
            if deviation:
                cci = (tp - tp_mean) / (0.015 * deviation)

        # 快慢 EMA 都以首根收盘价为种子；第一根 DIF = DEA = 0。
        if prev is None:
            self._fast = self._slow = close
            dif = dea = 0.0
        else:
            self._fast += self._af * (close - self._fast)
            self._slow += self._as * (close - self._slow)
            dif = self._fast - self._slow
            dea = prev.DEA + self._ad * (dif - prev.DEA)

        ready = self._count >= p.warmup
        side = _ma_order(short, long, self._windows[p.MaLong], p.MaShort) if self._count >= p.MaLong else None
        golden = ready and self._ma_side <= 0 and side > 0
        death = ready and self._ma_side >= 0 and side < 0
        self._ma_side = side
        bullish = (ready and dif > dea and dif > prev.DIF and cci > 0 and cci > prev.CCI
                   and close > mid and mid > prev.Mid)
        bearish = (ready and dif < dea and dif < prev.DIF and cci < 0 and cci < prev.CCI
                   and close < mid and mid < prev.Mid)
        close_long = ready and (cci < 0 or close < mid) and dif < dea
        close_short = ready and (cci > 0 or close > mid) and dif > dea
        self.vars = Vars(stamp, close, mid, std, mid + p.BollK * std, mid - p.BollK * std,
                         cci, dif, dea, short, long, ready, golden, death, bullish, bearish,
                         close_long, close_short)
        return self.vars

    def event_direction(self, open_ms, blocked_at_open=False):
        """返回固定到期事件合约的候选方向。是否已有该期限持单由账本决定。"""
        stamp = _minute(open_ms)
        v = self.vars
        if v is None or stamp != v.time + MINUTE or blocked_at_open:
            return None
        if self.params.EnableLong and v.golden_cross and v.long_signal:
            return "up"
        if self.params.EnableShort and v.death_cross and v.short_signal:
            return "down"
        return None

    def on_open(self, open_ms, open_price, blocked_at_open=False):
        """趋势持仓按开盘价开平，每根至多一笔；不用于提前平掉事件合约。

        blocked_at_open 只接收开盘时已知的停牌/不可成交状态。仅靠分钟历史
        OHLC，要到收盘才知道整根是否一字，不能倒推开盘时不可成交。
        """
        stamp = _minute(open_ms)
        price = float(open_price)
        if not isfinite(price) or price <= 0:
            raise ValueError("开盘价须为有限正数")
        if self._last_open is not None and stamp < self._last_open:
            raise ValueError("开盘时间倒序")
        if stamp == self._last_open:
            return None
        self._last_open = stamp
        v = self.vars
        if blocked_at_open or v is None or v.time + MINUTE != stamp or not v.ready:
            return None
        if self.position == "flat":
            direction = self.event_direction(stamp)
            if direction is None:
                return None
            self.position = "long" if direction == "up" else "short"
            action = "open_" + self.position
        elif self.position == "long" and v.death_cross and v.close_long:
            self.position, action = "flat", "close_long"
        elif self.position == "short" and v.golden_cross and v.close_short:
            self.position, action = "flat", "close_short"
        else:
            return None
        return Fill(stamp, action, price, self.params.Lots)


def event_direction(bars, open_ms, params=None, blocked_at_open=False):
    """供后台批量历史适配器调用。已封闭 K 线可用字典或 [毫秒,O,H,L,C,...]。"""
    stamp = _minute(open_ms)
    engine = Events(params)
    for row in bars:
        if isinstance(row, dict):
            when = row["time"] if "time" in row else row["open_time"]
            open_price, high, low, close = (row[k] for k in ("open", "high", "low", "close"))
        else:
            when, open_price, high, low, close = row[:5]
        if when >= stamp:
            raise ValueError("信号输入包含当根或未来 K 线")
        engine.on_close(when, open_price, high, low, close)
    return engine.event_direction(stamp, blocked_at_open)
