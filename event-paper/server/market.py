"""HiBT public index data, used only as a price source for simulated contracts."""
import asyncio
import inspect
import json
import logging
import math
import ssl
import threading
import time
from collections import OrderedDict
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ledger import Problem, SYMBOLS, now_ms


WS_URL = "wss://fapi.hibt0.com/v2/ws"
CANDLE_URL = "https://fapi.hibt0.com/open-api/v2/market/indexCandle"
INDEX_TOPICS = {symbol[:3].lower()+"_usdt.index": symbol for symbol in SYMBOLS}
PERIODS = {"M1","M3","M5","M15","M30","H1"}


async def receive_quotes(ledger, stopping):
    import websockets  # Only the legacy HiBT stream uses this third-party package.
    failure_delay=1
    while not stopping.is_set():
        opened=time.monotonic()
        try:
            kwargs={"open_timeout":12,"close_timeout":3,"ping_interval":20,"ping_timeout":15}
            # v15 defaults to the OS proxy. This service speaks directly to the public market feed.
            if "proxy" in inspect.signature(websockets.connect).parameters:
                kwargs["proxy"]=None
            async with websockets.connect(WS_URL,**kwargs) as ws:
                for topic in INDEX_TOPICS:
                    await ws.send(json.dumps({"event":"sub","topic":topic}))
                logging.info("Connected to the public HiBT index feed")
                while not stopping.is_set():
                    payload=json.loads(await asyncio.wait_for(ws.recv(),timeout=20))
                    kind=payload.get("type")
                    if kind=="error":
                        raise ValueError("HiBT rejected index subscription")
                    if kind in INDEX_TOPICS:
                        quote=payload.get("data",{})
                        if isinstance(quote,dict):
                            ledger.record_quote(INDEX_TOPICS[kind],quote.get("price"),quote.get("time"))
        except Exception as exc:
            logging.warning("Public index feed disconnected (%s); retrying",type(exc).__name__)
            if time.monotonic()-opened>60:
                failure_delay=1
            await asyncio.sleep(failure_delay)
            failure_delay=min(30,failure_delay*2)


class CandleCache:
    def __init__(self):
        self.cache=OrderedDict()
        self.lock=threading.Lock()
        self.refresh_locks={(s,p):threading.Lock() for s in SYMBOLS for p in PERIODS}

    @staticmethod
    def fetch(symbol, period, start):
        query={"symbol":symbol[:3].lower()+"_usdt","type":period,"limit":500}
        if start is not None:
            query["start"]=start
        request=Request(CANDLE_URL+"?"+urlencode(query),headers={"User-Agent":"ArcPaper/1.0","Accept":"application/json"})
        with urlopen(request,timeout=8,context=ssl.create_default_context()) as response:
            data=json.loads(response.read(1_000_000))
        if data.get("code")!=0 or not isinstance(data.get("data"),list):
            raise ValueError("Invalid candle response")
        mapped={}
        for row in data["data"]:
            if not isinstance(row,list) or len(row)<5:
                raise ValueError("Invalid candle row")
            prices=list(map(float,row[:4]))
            stamp=int(row[4])
            if stamp<=0 or any(not math.isfinite(n) or n<=0 for n in prices):
                raise ValueError("Invalid candle value")
            mapped[stamp]=dict(zip(("open","high","low","close"),prices),time=stamp)
        return [mapped[when] for when in sorted(mapped)]

    def get(self, symbol, period, limit, start=None):
        if symbol not in SYMBOLS or period not in PERIODS or not 1<=limit<=500:
            raise Problem(400,"行情请求参数无效")
        if start is not None and (start<=0 or start>now_ms()+86400_000):
            raise Problem(400,"历史行情时间边界无效")
        key=(symbol,period,start)
        stale=False
        with self.refresh_locks[(symbol,period)]:
            now=now_ms()
            with self.lock:
                record=self.cache.get(key)
            if not record or now-record[0]>(60000 if start is not None else 7000):
                try:
                    values=self.fetch(symbol,period,start)
                    record=(now_ms(),values)
                    with self.lock:
                        self.cache[key]=record
                        self.cache.move_to_end(key)
                        if len(self.cache)>64:self.cache.popitem(last=False)
                except (OSError,ValueError,KeyError,TypeError) as exc:
                    if not record or now-record[0]>3600000:
                        logging.warning("Candle feed unavailable (%s)",type(exc).__name__)
                        raise Problem(503,"官方历史行情暂不可用，请稍后重试")
                    stale=True
            return {"symbol":symbol,"type":period,"bars":record[1][-limit:],"fetched_at":record[0],"stale":stale}

