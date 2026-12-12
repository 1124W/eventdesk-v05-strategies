"""Arc Paper API. All orders and all funds in this service are simulated."""
import argparse
import asyncio
import ipaddress
import json
import logging
import os
import signal
import ssl
import threading
import time
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from ledger import Ledger, Problem, now_ms
from market import CandleCache, receive_quotes


class LoginLimiter:
    def __init__(self):
        self.attempts=OrderedDict()
        self.lock=threading.Lock()

    def check(self, address):
        current=time.monotonic()
        with self.lock:
            arr=self.attempts.setdefault(address,deque())
            self.attempts.move_to_end(address)
            while arr and current-arr[0]>60:
                arr.popleft()
            if len(arr)>=12:raise Problem(429,"登录尝试过于频繁，请一分钟后重试")
            arr.append(current)
            if len(self.attempts)>2048:self.attempts.popitem(last=False)

    def clear(self, address):
        with self.lock:self.attempts.pop(address,None)


class PaperHTTP(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=True

    def __init__(self, address, ledger):
        super().__init__(address,Handler)
        self.ledger=ledger
        self.limits=LoginLimiter()
        self.candles=CandleCache()
        self.tls=None

    def get_request(self):
        sock,peer=super().get_request()
        sock.settimeout(18)
        if self.tls is not None:
            # The worker performs the handshake on first read, not the main accept loop.
            sock=self.tls.wrap_socket(sock,server_side=True,do_handshake_on_connect=False)
        return sock,peer


class Handler(BaseHTTPRequestHandler):
    server_version="ArcPaper/1"
    sys_version=""

    def log_message(self, fmt, *args):
        pass

    def reply(self, status, data):
        raw=json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode("utf8")
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Length",str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def body(self):
        if self.headers.get_content_type()!="application/json":
            raise Problem(415,"请求需要使用 JSON")
        try:
            size=int(self.headers.get("Content-Length","0"))
            if not 0<=size<=8192:raise Problem(413,"请求内容过大")
            val=json.loads(self.rfile.read(size).decode("utf8"))
        except (UnicodeError,ValueError):
            raise Problem(400,"JSON 内容无效")
        if not isinstance(val,dict):raise Problem(400,"请求必须是 JSON 对象")
        return val

    @staticmethod
    def integer(value):
        try:return int(value)
        except (ValueError,TypeError):raise Problem(400,"请求中的整数无效")

    def handle_api(self):
        if len(self.path)>1500:raise Problem(414,"地址过长")
        target=urlsplit(self.path)
        path=target.path
        method=self.command
        ledger=self.server.ledger
        if method=="GET" and path=="/":
            return {"ok":True,"service":"弧线模拟盘 API","mode":"paper",
                    "web":os.environ.get("ARC_WEB_URL", "/ios/"),
                    "admin":os.environ.get("ARC_ADMIN_URL", "/admin/"),
                    "health":"/api/health"}
        if method=="GET" and path=="/api/health":
            with ledger.connection() as db:
                online=any(q["online"] for q in ledger.market_quotes(db,now_ms()).values())
            return {"ok":True,"service":"arc-paper","mode":"paper","market_online":online,"server_time":now_ms()}
        if method=="POST" and path=="/api/login":
            data=self.body()
            peer=self.client_address[0]
            self.server.limits.check(peer)
            result=ledger.login(data.get("username"),data.get("password"))
            self.server.limits.clear(peer)
            return result
        auth=self.headers.get("Authorization","")
        token=auth[7:] if auth.startswith("Bearer ") else ""
        if not ledger.authenticated(token):raise Problem(401,"登录已过期，请重新登录")
        if method=="POST" and path=="/internal/admin/delete-manual-order":
            if not ipaddress.ip_address(self.client_address[0]).is_loopback or "X-Forwarded-For" in self.headers:
                raise Problem(404,"接口不存在")
            if target.query:
                raise Problem(400,"接口不接受查询参数")
            body=self.body()
            if set(body)!={"id","expected_status"}:
                raise Problem(400,"请指定手动订单及确认时的状态")
            return ledger.delete_manual_order(body["id"],body["expected_status"])
        if method=="GET" and path=="/api/state":return ledger.state()
        if method=="GET" and path=="/api/equity-curve":return ledger.equity_curve()
        if method=="POST" and path=="/api/logout":return ledger.logout(token)
        if method=="POST" and path=="/api/password":
            body=self.body()
            peer=self.client_address[0]
            self.server.limits.check(peer)
            result=ledger.change_password(token,body.get("old_password"),body.get("new_password"))
            self.server.limits.clear(peer)
            return result
        if method=="POST" and path=="/api/orders":return ledger.create_order(self.body())
        if method in ("PATCH","POST") and path=="/api/settings":return ledger.settings(self.body())
        if method=="GET" and path=="/api/strategy-orders":
            try:
                query=parse_qs(target.query,strict_parsing=True,keep_blank_values=True,max_num_fields=4)
                if set(query)-{"kind","after","limit","duration_sec"} or any(len(v)!=1 for v in query.values()):
                    raise ValueError
                return ledger.desktop_orders(query.get("kind",[""])[0],
                    int(query["after"][0]) if "after" in query else None,int(query.get("limit",["50"])[0]),
                    int(query["duration_sec"][0]) if "duration_sec" in query else None)
            except ValueError:
                raise Problem(400,"策略订单查询参数无效")
        try:
            q={k:v[0] for k,v in parse_qs(target.query,max_num_fields=8).items()}
        except ValueError:raise Problem(400,"请求参数过多")
        if method=="GET" and path=="/api/orders":
            return ledger.order_page(q.get("status","history"),self.integer(q.get("page",1)),self.integer(q.get("size",30)),
                                     self.integer(q["from"]) if "from" in q else None,
                                     self.integer(q["to"]) if "to" in q else None,q.get("symbol"),q.get("kind"))
        if method=="GET" and path=="/api/automation" and ledger.automation:
            return ledger.automation.report()
        if method=="GET" and path=="/api/news-reaction" and ledger.automation:
            from news_reaction import reaction
            ids = parse_qs(target.query,keep_blank_values=True,max_num_fields=8)
            if set(ids)!={"id"} or len(ids["id"])!=1:
                raise Problem(400,"请指定一篇已采集新闻")
            return reaction(ledger.automation.news_monitor,self.server.candles,ids["id"][0])
        if method=="GET" and path=="/api/automation/decisions" and ledger.automation:
            return ledger.automation.history(q.get("kind","regular"),self.integer(q.get("size",30)))
        if method=="GET" and path=="/api/strategy/decisions":
            return ledger.strategy_history(self.integer(q.get("size",30)))
        if method=="GET" and path=="/api/candles":
            return self.server.candles.get(q.get("symbol","BTCUSDT"),q.get("type","M1"),self.integer(q.get("limit",120)),
                                           self.integer(q["start"]) if "start" in q else None)
        raise Problem(404,"接口不存在")

    def dispatch(self):
        try:
            try:
                answer=self.handle_api()
                status=200
            except Problem as exc:
                answer={"error":str(exc)};status=exc.status
            except Exception:
                logging.exception("Failed to serve paper account request")
                answer={"error":"服务暂不可用，请稍后重试"};status=503
            self.reply(status,answer)
        except (BrokenPipeError,ConnectionResetError,TimeoutError,OSError):
            pass

    do_GET=dispatch
    do_POST=dispatch
    do_PATCH=dispatch


def schedule(ledger, stopping):
    last_prune=0
    while not stopping.is_set():
        try:
            ledger.advance()
            if time.monotonic()-last_prune>300:
                ledger.prune()
                last_prune=time.monotonic()
        except Exception:logging.exception("Paper account scheduler iteration failed")
        stopping.wait(.5)


def start_legacy_workers(ledger, automation, stopping):
    from automation_worker import factor_loop, news_loop, regular_loop
    from meeting_worker import start as start_meeting
    from hibt_pricing import start as start_hibt_pricing
    from eth10_worker import start as start_eth10
    from aqt_worker import start as start_aqt
    from kit30m_worker import start as start_kit30m
    from resonance_worker import start as start_resonance
    threading.Thread(target=lambda:asyncio.run(receive_quotes(ledger,stopping)),daemon=True,name="price-feed").start()
    start_hibt_pricing(ledger, stopping)
    threading.Thread(target=regular_loop,args=(automation,stopping),daemon=True,name="btc-half-hour").start()
    threading.Thread(target=factor_loop,args=(automation,stopping),daemon=True,name="btc-factor7").start()
    start_meeting(automation, stopping)
    start_resonance(ledger, stopping)
    start_eth10(ledger, stopping)
    start_aqt(ledger, stopping)
    start_kit30m(ledger, stopping)
    threading.Thread(target=news_loop,args=(automation,stopping),daemon=True,name="btc-news").start()


def main(argv=None):
    from guard_worker import start as start_guard
    parser=argparse.ArgumentParser(description="弧线模拟盘 · 多端共享账本与行情")
    parser.add_argument("--host",default="127.0.0.1")
    parser.add_argument("--port",type=int,default=18746)
    parser.add_argument("--db",default="paper.sqlite")
    parser.add_argument("--cert")
    parser.add_argument("--key")
    args=parser.parse_args(argv)
    if bool(args.cert)!=bool(args.key):parser.error("TLS 证书和私钥必须成对指定")
    if args.host not in ("127.0.0.1","localhost") and not args.cert:
        parser.error("公网监听需要 --cert 和 --key；TLS 反向代理请使用回环监听")
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o077)
    try:
        ledger = Ledger(args.db, os.environ.get("ARC_INITIAL_PASSWORD"))
    except ValueError as exc:
        parser.error(str(exc))
    if not ledger.guard_only:
        from automation import Automation
        automation = Automation(ledger)
    http=PaperHTTP((args.host,args.port),ledger)
    if args.cert:
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version=ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(args.cert,args.key)
        http.tls=ctx
    stopping=threading.Event()
    def finish(_sig,_frame):
        stopping.set()
        threading.Thread(target=http.shutdown,daemon=True).start()
    signal.signal(signal.SIGINT,finish)
    if hasattr(signal,"SIGTERM"):signal.signal(signal.SIGTERM,finish)
    threading.Thread(target=schedule,args=(ledger,stopping),daemon=True,name="paper-scheduler").start()
    if not ledger.guard_only:
        start_legacy_workers(ledger, automation, stopping)
    start_guard(ledger, stopping)
    logging.info("Arc Paper listening on %s:%s",args.host,args.port)
    try:http.serve_forever(poll_interval=.5)
    finally:
        stopping.set()
        http.server_close()


if __name__=="__main__":
    main()
