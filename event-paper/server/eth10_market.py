"""币安 USDⓈ-M 官方公开行情。分钟按收盘边界标记，聚合成交按交易所 ID 翻页。"""
import json
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request,urlopen

from eth10_model import BUCKETS, MINUTE, RATIOS, features

BASE="https://fapi.binance.com"
RATIO_API=(("globalLongShortAccountRatio","longShortRatio"),("topLongShortAccountRatio","longShortRatio"),
           ("topLongShortPositionRatio","longShortRatio"),("takerlongshortRatio","buySellRatio"))


class Market:
    def __init__(self, clock):
        self.clock=clock
        self.flows={}
        self.metrics={}
        self.backfilled={}
        self.pause_until=0
        self.lock=threading.Lock()

    def fetch(self, path, **parameters):
        with self.lock:
            if time.monotonic()<self.pause_until:
                raise OSError("币安行情限频冷却")
        url=BASE+path+("?"+urlencode(parameters) if parameters else "")
        try:
            request=Request(url,headers={"User-Agent":"Arc-Paper-ETH10/1","Accept":"application/json"})
            with urlopen(request,timeout=6) as response:
                raw=response.read(2_000_001)
        except HTTPError as exc:
            if exc.code in (429,418):
                try: delay=int(exc.headers.get("Retry-After","120"))
                except ValueError: delay=120
                with self.lock:self.pause_until=max(self.pause_until,time.monotonic()+max(1,delay))
            raise
        if len(raw)>2_000_000:raise ValueError("币安永续行情响应过大")
        return json.loads(raw)

    def server_time(self):
        sent=self.clock()
        ts=self.fetch("/fapi/v1/time")["serverTime"]
        received=self.clock()
        if type(ts) is not int or not sent-2000<=ts<=received+2000:
            raise ValueError("交易所时间与服务器时间不同步")
        return ts

    def bars(self, symbol, slot, n):
        rows=self.fetch("/fapi/v1/klines",symbol=symbol,interval="1m",startTime=slot-n*MINUTE,
                        endTime=slot-1,limit=n)
        if not isinstance(rows,list) or len(rows)!=n:
            raise ValueError("永续合约收盘分钟线未发布")
        bars=[]
        for i,r in enumerate(rows):
            first=slot-(n-i)*MINUTE
            if len(r)<11 or r[0]!=first or r[6]!=first+MINUTE-1:
                raise ValueError("永续合约分钟网格异常")
            b={k:float(r[col]) for k,col in (("open",1),("high",2),("low",3),("close",4),("quote",7),("taker_quote",10))}
            if (not all(map(math.isfinite,b.values())) or b["low"]<=0 or not b["low"]<=b["close"]<=b["high"]
                    or not b["low"]<=b["open"]<=b["high"] or not 0<=b["taker_quote"]<=b["quote"] or int(r[8])<0):
                raise ValueError("永续合约分钟数据异常")
            b.update(slot=first+MINUTE,count=int(r[8]),close_text=str(r[4]))
            bars.append(b)
        return bars

    def flow(self, slot, symbol="ETHUSDT"):
        first=slot-MINUTE
        agg={bucket:[0.,0.] for bucket in BUCKETS}
        query=dict(symbol=symbol,startTime=first,endTime=slot-1,limit=1000)
        last=None
        while True:
            rows=self.fetch("/fapi/v1/aggTrades",**query)
            if not isinstance(rows,list) or len(rows)>1000:raise ValueError("永续聚合成交流格式错误")
            for r in rows:
                stamp,idx,maker=r["T"],r["a"],r["m"]
                if type(stamp) is not int or type(idx) is not int or (last is not None and idx!=last+1):
                    raise ValueError("永续聚合成交流 ID 不连续")
                if stamp>=slot:return agg
                if stamp<first or type(maker) is not bool:raise ValueError("永续聚合成交流时间或方向错误")
                last=idx
                raw=float(r["p"])*float(r["q"])
                if not math.isfinite(raw) or raw<=0:raise ValueError("聚合成交金额无效")
                side=-raw if maker else raw
                names=["all","small" if raw<10_000 else "medium" if raw<100_000 else "large"]
                if stamp%MINUTE>=50_000:names.append("late")
                for name in names:
                    agg[name][0]+=side
                    agg[name][1]+=raw
            if len(rows)<1000:return agg
            query=dict(symbol=symbol,fromId=last+1,limit=1000)

    def read_metrics(self, slot, symbol="ETHUSDT"):
        # 最近 24 小时的 5 分钟指标，留额外一期供窗口左边界向前对齐。
        first=slot-1442*MINUTE-5*MINUTE
        def get(item):
            route,col=item
            rows=self.fetch("/futures/data/"+route, symbol=symbol,period="5m",startTime=first,endTime=slot-1000,limit=500)
            result={}
            for r in rows:
                raw_time=r["timestamp"]
                if type(raw_time) is not int:raise ValueError("永续多空比时间无效")
                # taker 接口时间戳是五分钟区间的起点；Vision 使用该区间的结束时刻。
                # 公开 REST 实测与 Vision 同日逐项对齐，禁止在区间结束前使用该数据。
                t=raw_time+(5*MINUTE if route=="takerlongshortRatio" else 0)
                if t<first or t>slot-1000:continue
                v=float(r[col])
                if not math.isfinite(v) or v<=0 or t in result:
                    raise ValueError("永续市场多空比格式无效")
                result[t]=v
            return result
        with ThreadPoolExecutor(max_workers=4) as pool:
            series=list(pool.map(get,RATIO_API))
        # 丢弃仅部分端点已发布的边界行；下一分钟继续请求，避免拼接四个不同时点。
        common=set.intersection(*(set(s) for s in series))
        if not common or max(common)<slot-10*MINUTE:raise ValueError("近期的四项永续多空比尚未更新")
        self.metrics[symbol]={t:{name:s[t] for name,s in zip(RATIOS,series)} for t in common}

    def _vector(self, symbol, slot, primary, peer, current_flow):
        # 同币种两个期限共用本分钟市场输入，币种之间分别保存指标和逐笔流。
        if primary[-1]["quote"] > 0 and current_flow["all"][1] == 0:
            raise ValueError("该分钟永续聚合成交尚未发布")
        history = self.flows.setdefault(symbol, {})
        history[slot] = current_flow
        start = slot - 14 * MINUTE
        for t in list(history):
            if t < start:
                del history[t]
        # 冷启动或短暂断网后，限量补取已结束的分钟流；只做特征，不回填订单。
        missing = [t for t in range(slot-MINUTE, start-1, -MINUTE) if t not in history]
        if missing and self.backfilled.get(symbol) != slot:
            self.backfilled[symbol] = slot
            for t in missing[:2]:
                flow = self.flow(t, symbol)
                if primary[-1-(slot-t)//MINUTE]["quote"] > 0 and flow["all"][1] == 0:
                    raise ValueError("预热的聚合成交不完整")
                history[t] = flow
        if len(history) != 15:
            return None
        boundary = (slot-1000)//(5*MINUTE) * 5*MINUTE
        cached = self.metrics.get(symbol)
        if not cached or max(cached) < boundary:
            self.read_metrics(slot, symbol)
        return features(slot, primary, peer, self.metrics[symbol], history)

    def minutes(self, slot, symbols):
        """读取两个主合约及交叉资产特征。单边流量或指标故障只暂停受影响币种。"""
        if not slot <= self.server_time() < slot + MINUTE:
            raise ValueError("当前合约分钟收盘尚未确认或已过期")
        prices = {}
        errors = {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            bars = {s:pool.submit(self.bars,s,slot,241) for s in ("BTCUSDT","ETHUSDT")}
            flows = {s:pool.submit(self.flow,slot,s) for s in symbols}
            vectors = {}
            for s in symbols:
                peer = "ETHUSDT" if s == "BTCUSDT" else "BTCUSDT"
                try:
                    primary = bars[s].result()
                    peer_bars = bars[peer].result()
                    prices[s] = primary[-1]["close_text"]
                    vectors[s] = pool.submit(self._vector, s, slot, primary, peer_bars, flows[s].result())
                except Exception as ex:
                    errors[s] = ex
            result = {}
            for s, future in vectors.items():
                try:
                    result[s] = (prices[s], future.result())
                except Exception as ex:
                    errors[s] = ex
        return result, errors
