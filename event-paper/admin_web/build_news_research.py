"""One-off event-time study: align archived news releases with Binance BTC minute bars."""
import http.client, json, math, sqlite3, statistics, time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

NEWS = Path("/var/lib/arc-paper/news-events/official-btc-news.sqlite3")
OUTPUT = Path("/opt/arc-paper-admin/news_research.json")
WINDOWS = (5,15,30,60)

def category(source,title):
    text=(source+" "+title).lower()
    rules=[("BTC 与加密政策",("bitcoin","btc","比特币","crypto","加密","etf")),
           ("美联储与利率",("federal reserve","fomc","interest rate","美联储","利率","降息","加息")),
           ("通胀数据",("inflation","cpi","pce","通胀","物价")),
           ("就业数据",("payroll","employment","jobless","就业","非农","失业")),
           ("监管与政府",("sec ","justice","white house","treasury","监管","司法部","白宫","财政部")),
           ("科技公司",("nvidia","英伟达","科技","semiconductor","芯片")),
           ("交易平台",("coinbase","exchange outage","交易平台"))]
    return next((name for name,terms in rules if any(term in text for term in terms)),"综合财经")

def fetch(conn,start):
    query=urlencode({"symbol":"BTCUSDT","interval":"1m","startTime":start,"limit":61})
    for attempt in range(3):
        try:
            conn.request("GET","/api/v3/klines?"+query,headers={"Accept":"application/json","User-Agent":"ArcPaperResearch/1"})
            response=conn.getresponse(); raw=response.read()
            if response.status==200: return conn,json.loads(raw)
            if response.status in (418,429): time.sleep(2**attempt)
        except (OSError,TimeoutError,http.client.HTTPException):
            try: conn.close()
            except OSError: pass
            conn=http.client.HTTPSConnection("api.binance.com",timeout=15)
            time.sleep(.4*(attempt+1))
    return conn,None

def summarize(rows):
    result={"count":len(rows)}
    for window in WINDOWS:
        values=[r["returns"][str(window)] for r in rows if r["returns"].get(str(window)) is not None]
        result[str(window)]={"count":len(values),"mean_pct":round(statistics.fmean(values),4) if values else None,
            "median_pct":round(statistics.median(values),4) if values else None}
        if window==30:
            result[str(window)].update(up=sum(v>.1 for v in values),down=sum(v<-.1 for v in values),neutral=sum(abs(v)<=.1 for v in values))
    thirty=result["30"]
    labeled=thirty.get("up",0)+thirty.get("down",0)
    dominant=max(thirty.get("up",0),thirty.get("down",0))/labeled if labeled else 0
    avg=thirty.get("mean_pct")
    result["exploratory_bias"]=("up" if avg and avg>0 else "down") if thirty["count"]>=20 and abs(avg or 0)>=.15 and dominant>=.60 else None
    result["dominance"] = round(dominant,4) if labeled else None
    return result

def main():
    now=int(time.time()*1000)
    with sqlite3.connect(NEWS) as db:
        rows=db.execute("""select article_id,source_id,source,title,url,published_at,direction,reason
                           from articles where published_at is not null and published_at between ? and ?
                           order by published_at""",(1420070400000,now-3600000)).fetchall()
    conn=http.client.HTTPSConnection("api.binance.com",timeout=15)
    output=[]; cache={}
    for index,row in enumerate(rows):
        article,source_id,source,title,url,published,direction,reason=row
        start=((published+59999)//60000)*60000
        if start not in cache:
            conn,bars=fetch(conn,start); cache[start]=bars; time.sleep(.06)
        bars=cache[start]
        if not bars or len(bars)<6: continue
        by_open={int(bar[0]):bar for bar in bars}
        base=by_open.get(start)
        if not base: continue
        price=float(base[1]); returns={}
        for window in WINDOWS:
            target=by_open.get(start+(window-1)*60000)
            returns[str(window)]=round((float(target[4])/price-1)*100,5) if target else None
        output.append({"article_id":article,"source_id":source_id,"source":source,"title":title,"url":url,
            "published_at":published,"category":category(source,title),"rule_direction":direction,
            "rule_reason":reason,"entry_price":price,"returns":returns})
    conn.close()
    groups=defaultdict(list)
    for item in output: groups[item["category"]].append(item)
    report={"version":"news-event-study-v1","generated_at":now,"market":"Binance BTCUSDT spot",
        "method":"新闻发布后的下一根完整分钟开盘为基准，比较第 5/15/30/60 分钟收盘；30 分钟涨跌超过 ±0.10% 才计入方向。结果是事后反应统计，不是实时预测。",
        "sample_count":len(output),"archive_count":len(rows),"summary":summarize(output),
        "categories":[dict(category=name,**summarize(items)) for name,items in sorted(groups.items(),key=lambda x:(-len(x[1]),x[0]))],
        "recent":list(reversed(output[-80:]))}
    temp=OUTPUT.with_suffix('.tmp'); temp.write_text(json.dumps(report,ensure_ascii=False,separators=(',',':')))
    temp.chmod(0o644); temp.replace(OUTPUT)
    print(json.dumps({"archive":len(rows),"matched":len(output),"categories":len(groups)}))

if __name__=="__main__": main()
