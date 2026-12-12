import hashlib
import io
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from .feeds import SOURCES, Result, Source, Story
from .monitor import NewsMonitor
from .providers import _rpc_sse, read_authorized
from .rules import assess, topic_for


FEEDS = {s.id:s for s in SOURCES}
OPEN = "香港交易所歡迎亞洲首批比特幣現貨ETF上市"
STOP = "香港交易所宣布即時暫停所有現貨比特幣 ETF 交易"
T = 1795446000000


class ChineseSources(unittest.TestCase):
    def test_authoritative_hk_statement_and_risk_sentiment(self):
        self.assertEqual((assess("hkex_cn",OPEN).direction, assess("hkex_cn",STOP).direction), ("up","down"))
        for bad in (OPEN.replace("比特幣","虛擬資產"), OPEN+"周年", OPEN.replace("歡迎","考慮"),
                    OPEN.replace("首批","一隻"),STOP+"？",STOP.replace("所有","部分")):
            self.assertFalse(assess("hkex_cn", bad).material)
        self.assertFalse(assess("hkex_cn",STOP,"上述公告僅供演練").material)
        for src in ("jin10","toutiao","chinanews"):
            self.assertEqual(assess(src,OPEN).family, assess("hkex_cn",OPEN).family)
            self.assertFalse(assess(src,OPEN).material)
            self.assertEqual(assess(src,"美国证监会正式批准多只现货比特币ETF上市").direction,"up")
            self.assertEqual(assess(src,"传闻美国证监会正式批准多只现货比特币ETF上市").direction,"")
        for src,title in (("toutiao","黄仁勋回归，BTC 大涨"),("nvidia","NVIDIA Board Reinstates Jensen Huang"),
                          ("nvidia_cn","NVIDIA 董事会恢复黄仁勋总裁职务")):
            self.assertFalse(assess(src,title).direction)
            self.assertEqual(topic_for(src,title,None),"科技与人物")

    def test_authorized_vendors_without_environment_are_never_polled(self):
        def unexpected(*args):
            self.fail("credentialless vendor request")
        with tempfile.TemporaryDirectory() as temp, patch.dict("os.environ",clear=True):
            m=NewsMonitor(Path(temp),sources=[FEEDS["jin10"]],fetcher=unexpected)
            try:
                self.assertEqual(m.poll(),[])
                for feed in m.snapshot()["feeds"]:
                    self.assertEqual((feed["configured"],feed["connection_status"],feed["last_checked"],feed["ok"]),
                                     (False,"needs_credentials",None,None))
            finally:
                m.close()

    def test_secondary_does_not_consume_key_and_links_to_later_confirmation(self):
        with tempfile.TemporaryDirectory() as temp:
            headlines = {"chinanews":[],"hkex_cn":[]}
            at = [T]
            def fetch(src,*args):
                return Result(tuple(headlines[src.id]))
            m=NewsMonitor(temp,sources=[FEEDS[k] for k in headlines],fetcher=fetch,clock=lambda:at[0],poll_ms=1)
            try:
                m.poll()
                for i,key in enumerate(("chinanews","hkex_cn")):
                    at[0]+=1000
                    headlines[key].append(Story(key,OPEN,"","https://"+FEEDS[key].hosts[0]+"/news",at[0],str(at[0])))
                    got=m.poll()
                    self.assertEqual(len(got),i)
                article=next(e for e in m.snapshot()["events"] if e["source_id"]=="chinanews")
                self.assertEqual(article["action"],"not_material")
                self.assertEqual(article["related_primary"]["source"],FEEDS["hkex_cn"].name)
                self.assertEqual(m.poll(),got)
            finally:
                m.close()

    def test_jin10_session_negotiation_and_empty_title(self):
        import json
        reply={"status":200,"data":{"items":[{"id":"11","title":"","content":"【测试快讯】新闻标题",
            "time":"2026-11-23T23:00:00+08:00","url":"https://flash.jin10.com/detail/11"}]}}
        def exchange(url, headers, body, method="POST"):
            self.assertEqual(headers["Authorization"], "Bearer test-only")
            if method=="DELETE":
                return {},{}
            if body["method"]=="initialize":
                return {"id":1,"result":{"protocolVersion":"2025-06-18"}},{"mcp-session-id":"test"}
            self.assertEqual(headers["Mcp-Session-Id"],"test")
            if body["method"]=="notifications/initialized":
                return {},{}
            self.assertEqual(body["params"]["name"],"list_flash")
            return {"id":2,"result":{"content":[{"type":"text","text":json.dumps(reply)}]}},{}
        with patch.dict("os.environ",{"ARC_JIN10_MCP_TOKEN":"test-only"}), patch("news_events.providers._exchange",exchange):
            item,=read_authorized(FEEDS["jin10"]).items
            self.assertEqual((item.title,item.published),("【测试快讯】新闻标题",T))
        stream=io.BytesIO(b': keepalive\n\ndata: {"method":"notice"}\n\ndata: {"id":2,"result":{}}\n\n')
        self.assertEqual(_rpc_sse(stream,2)["id"],2)

    def test_jin10_missing_id_uses_normalized_official_url(self):
        url="https://flash.jin10.com/detail/20261129101045633800"
        flash={"id":None,"title":None,"content":"一条简短快讯","time":"2026-11-29T10:10:45+08:00","url":url}
        rows=[dict(flash,url=url+"?utm_source=a#first"), dict(flash,url=url+"?utm_medium=b"),
              dict(flash,id="native",url=url+"1")]
        rows.extend(dict(flash,id=ident,url=bad) for ident in (None,"invalid")
                    for bad in (None,"", "  ","detail/123","http://flash.jin10.com/detail/1",
                                "https://not-jin10.example/1","https://flash.jin10.com@example.org/f","https://[invalid"))
        with patch.dict("os.environ",{"ARC_JIN10_MCP_TOKEN":"test-only"}), patch(
                "news_events.providers._list_flashes",return_value=rows):
            original,native=read_authorized(FEEDS["jin10"]).items
        self.assertEqual(original.url,url)
        self.assertEqual(original.key,hashlib.sha256(("jin10|"+url).encode()).hexdigest())
        self.assertEqual(original.title,flash["content"])
        self.assertEqual(native.key,hashlib.sha256(b"jin10|native").hexdigest())

    def test_company_original_and_translation_are_linked_but_generate_no_btc_signal(self):
        english = "NVIDIA Board Reinstates Jensen Huang as President, CEO and Board Director"
        chinese = "NVIDIA 董事会恢复黄仁勋总裁、首席执行官及董事会成员职务"
        at = [T]
        items = {"nvidia":[],"nvidia_cn":[]}
        with tempfile.TemporaryDirectory() as temp:
            m=NewsMonitor(temp,sources=[FEEDS[k] for k in items],clock=lambda:at[0],poll_ms=1,
                          fetcher=lambda s,*unused:Result(tuple(items[s.id])))
            try:
                m.poll()
                for src,title,advance in (("nvidia",english,1000),("nvidia_cn",chinese,65*60_000)):
                    at[0]+=advance
                    items[src]=[Story(src,title,"","https://"+FEEDS[src].hosts[0]+"/release",at[0],str(at[0]))]
                    self.assertFalse(m.poll())
                related = next(e for e in m.snapshot()["events"] if e["source_id"]=="nvidia_cn")
                self.assertEqual(related["related_primary"]["title"],english)
                self.assertEqual(related["action"],"uncertain")
            finally:
                m.close()

    def test_retired_toutiao_is_not_polled_or_shown_but_history_is_preserved(self):
        retired=Source("toutiao","Retired source","https://open.toutiao.com/",("toutiao.com",))
        self.assertNotIn("toutiao",FEEDS)
        called=[]
        with tempfile.TemporaryDirectory() as temp, patch.dict("os.environ",clear=True):
            m=NewsMonitor(temp,fetcher=lambda source,*args:(called.append(source.id) or Result(())),clock=lambda:T)
            try:
                with closing(m._db()) as db, db:
                    db.execute("INSERT INTO feeds(id,source,url) VALUES(?,?,?)",(retired.id,retired.name,retired.url))
                    m._record(db,retired,Story("retired-story","Archived title","",retired.url,T-1000,str(T-1000)),T,True)
                self.assertEqual(m.poll(),[])
                self.assertNotIn("toutiao",called)
                snapshot=m.snapshot()
                self.assertNotIn("toutiao",[row["id"] for row in snapshot["feeds"]])
                self.assertNotIn("toutiao",[row["source_id"] for row in snapshot["events"]])
                self.assertEqual(m.article("retired-story")["title"],"Archived title")
            finally:
                m.close()
        with patch("news_events.providers._exchange") as exchange:
            with self.assertRaisesRegex(ValueError,"已移除"):
                read_authorized(retired)
            exchange.assert_not_called()


if __name__=="__main__":
    unittest.main()
