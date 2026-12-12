"""Loopback-only Web management API for the Arc Paper simulator."""
import argparse
import gzip
import http.client
import ipaddress
import json
import logging
import math
import os
import signal
import sqlite3
import threading
from contextlib import closing
from decimal import Decimal
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from admin_store import AdminError, Sessions, WindowLimit
from cluster_master import ClusterMasterService
from jin10_mcp import Jin10MCP, query_jin10
from research_dashboard import ResearchDashboard


COOKIE = "__Secure-ArcPaperAdmin"
HTTP_COOKIE = "ArcPaperAdmin"


def extreme_backtest():
    path = Path(__file__).resolve().parents[1] / "research" / "eth10_selective" / "suite" / "report.json"
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        lanes = report["lanes"]
        expected = {(symbol, horizon) for symbol in ("BTCUSDT", "ETHUSDT") for horizon in (10, 30)}
        if report["schema_version"] != 1 or len(lanes) != 4 or {(l["symbol"], l["horizon_minutes"]) for l in lanes} != expected:
            raise ValueError("Invalid lanes")
        for row in lanes:
            if row["status"] not in ("EVALUATED", "INFEASIBLE"):
                raise ValueError("Invalid calibration status")
            if row["status"] == "INFEASIBLE":
                if row["holdout"] is not None or row["rule"] is not None or row["curve"]:
                    raise ValueError("Unexpected holdout for infeasible rule")
            elif not isinstance(row["rule"], dict) or not isinstance(row["holdout"], dict):
                raise ValueError("Missing holdout or rule")
        joint = report.get("joint")
        for row in lanes + ([joint] if joint else []):
            if not isinstance(row["curve"], list):
                raise ValueError("Invalid curve")
            for point in row["curve"]:
                if not isinstance(point["date_utc"], str) or not all(math.isfinite(point[k]) for k in ("equity", "drawdown", "trades", "wins")):
                    raise ValueError("Invalid daily outcome")
        return {k:report[k] for k in ("schema_version", "name", "train_start", "cut", "end_exclusive", "stake", "lanes", "joint") if k in report}
    except FileNotFoundError:
        return {"status": "PENDING", "lanes": []}
    except (OSError, ValueError, TypeError, KeyError):
        raise AdminError(503, "极值策略回测报告暂时无法读取") from None


def accepts_gzip(header):
    for item in header.split(","):
        parts = item.strip().lower().split(";")
        if parts[0] != "gzip":
            continue
        try:
            quality = next((float(p.strip()[2:]) for p in parts[1:]
                            if p.strip().startswith("q=")), 1.0)
            return 0 < quality <= 1
        except ValueError:
            return False
    return False


FILES = {"/": ("index.html", "text/html; charset=utf-8"),
         "/index.html": ("index.html", "text/html; charset=utf-8"),
         "/styles.css": ("styles.css", "text/css; charset=utf-8"),
         "/app.js": ("app.js", "application/javascript; charset=utf-8"),
         "/backtest_30m_baseline.png": ("backtest_30m_baseline.png", "image/png")}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "font-src 'self'; connect-src 'self'; frame-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")


class Upstream:
    def __init__(self, port):
        self.port = port

    def call(self, method, endpoint, body=None, bearer=None):
        headers = {"Accept": "application/json"}
        raw = None
        if body is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
            raw = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if bearer is not None:
            headers["Authorization"] = "Bearer " + bearer
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=13 if endpoint.startswith("/api/news-reaction?") else 8)
        try:
            conn.request(method, endpoint, body=raw, headers=headers)
            response = conn.getresponse()
            payload = response.read(4_194_305)
            if len(payload) > 4_194_304:
                raise AdminError(502, "交易服务返回的数据过大")
            content = json.loads(payload)
            if not isinstance(content, dict):
                raise ValueError
            if response.status != 200:
                if response.status in (400,401,403,404,409,429):
                    message = content.get("error")
                    raise AdminError(response.status, message[:200] if isinstance(message,str) else "交易服务拒绝了请求")
                raise AdminError(503, "交易服务暂不可用，请稍后重试")
            return content
        except (ValueError, UnicodeError, OSError, http.client.HTTPException):
            raise AdminError(503, "无法读取交易服务，请稍后重试")
        finally:
            conn.close()


def canonical_origin(value, allow_http=False):
    parsed = urlsplit(value)
    allowed_schemes = ("https", "http") if allow_http else ("https",)
    if (parsed.scheme not in allowed_schemes or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ("","/") or parsed.query or parsed.fragment):
        raise ValueError
    default_port = 80 if parsed.scheme == "http" else 443
    return parsed.hostname.lower(), parsed.port or default_port


def validated_settings(body, daily_limit=None):
    switches = {
        "auto_enabled", "factor7_enabled", "meeting_mfpi_enabled", "resonance_enabled",
        "eth10_selective_enabled", "aqt_selective_enabled", "guard_selective_enabled",
        "kit30m_s1_us_enabled", "kit30m_s1_enabled", "kit30m_s3_rev_enabled", "kit30m_s4_enabled",
    }
    extra_fields = {"default_amount", "target_daily", "max_drawdown_pct", "risk_capital", "reset_drawdown_halt", "resonance_params", "strategy_amounts"}
    if not body or not set(body).issubset(switches | extra_fields):
        raise AdminError(400, "设置字段无效")
    if "resonance_params" in body and not isinstance(body["resonance_params"], dict):
        raise AdminError(400, "共振策略参数格式无效")
    if any(type(body[key]) is not bool for key in switches.intersection(body)):
        raise AdminError(400, "自动开关应为布尔值")
    if "reset_drawdown_halt" in body and type(body["reset_drawdown_halt"]) is not bool:
        raise AdminError(400, "解除回撤熔断标志须为布尔值")
    if "risk_capital" in body:
        rc = body["risk_capital"]
        if type(rc) not in (int, float) or isinstance(rc, bool) or not (rc == 0 or 5 <= rc <= 1_000_000_000):
            raise AdminError(400, "风控基准本金须为 0（按账户总净值）或 5 至 1,000,000,000 USDT")
        frac_r = Decimal(str(rc)) * 100
        if frac_r != frac_r.to_integral_value():
            raise AdminError(400, "风控基准本金最多允许两位小数")
    amounts = []
    if "default_amount" in body:
        amounts.append(body["default_amount"])
    if "strategy_amounts" in body:
        changes = body["strategy_amounts"]
        valid_strats = {"eth10_selective","aqt_selective","kit30m_s1_us","kit30m_s1","kit30m_s3_rev","kit30m_s4","factor7","meeting_mfpi","resonance","regular","news"}
        if not isinstance(changes, dict) or not changes or set(changes) - valid_strats:
            raise AdminError(400, "请选择有效的模拟开仓策略")
        amounts.extend(changes.values())
    for amount in amounts:
        if type(amount) not in (int, float) or isinstance(amount, bool) or not 5 <= amount <= 2000:
            raise AdminError(400, "每单金额须在 5 至 2,000 USDT 之间")
        fractional = Decimal(str(amount)) * 100
        if fractional != fractional.to_integral_value():
            raise AdminError(400, "每单金额最多允许两位小数")
    if "target_daily" in body:
        td = body["target_daily"]
        if type(td) is not int or isinstance(td, bool) or not 0 <= td <= 1_000_000_000:
            raise AdminError(400, "每日单量须为大于等于 0 的整数（填 0 表示无上限）")
        if daily_limit is not None and td > daily_limit:
            raise AdminError(400, f"每日单数不能超过 {daily_limit}")
    if "max_drawdown_pct" in body:
        dd = body["max_drawdown_pct"]
        if type(dd) not in (int, float) or isinstance(dd, bool):
            raise AdminError(400, "风控回撤百分比须为数值")
        dd_f = round(float(dd), 2)
        if not (dd_f == 0.0 or 0.1 <= dd_f <= 99.9):
            raise AdminError(400, "风控回撤百分比须为 0（关闭）或 0.1% 至 99.9%")
    return body


def order_query(raw):
    try:
        data = parse_qs(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=7) if raw else {}
    except ValueError:
        raise AdminError(400, "订单筛选参数无效")
    if not set(data).issubset({"status","page","size","from","to","symbol","kind"}) or any(len(v)!=1 for v in data.values()):
        raise AdminError(400, "订单筛选字段无效")
    data = {k:v[0] for k,v in data.items()}
    if "kind" in data and data["kind"] not in {"factor7","factor7_replay","meeting_mfpi","resonance","eth10_selective","aqt_selective","guard_selective","kit30m_s1_us","kit30m_s1","kit30m_s3_rev","kit30m_s4","regular","news","legacy_auto","manual"}:
        raise AdminError(400, "订单来源无效")
    if data.get("status","history") not in ("history","open") or ("symbol" in data and data["symbol"] not in ("BTCUSDT","ETHUSDT")):
        raise AdminError(400, "订单类型或筛选币种无效")
    for key,low,high in (("page",1,1000000),("size",1,100),("from",0,253402300799999),("to",0,253402300799999)):
        if key in data:
            value = data[key]
            if not value.isascii() or not value.isdigit() or len(value)>15 or not low<=int(value)<=high:
                raise AdminError(400, "订单页码、条数或时间边界无效")
    if "from" in data and "to" in data and int(data["from"])>=int(data["to"]):
        raise AdminError(400, "筛选开始时间应早于结束时间")
    return urlencode(data)


RESEARCH_FILTERS = {
    "market": ("hibt_transfer","spot_walk_forward"),
    "regime": ("bull","bear","range"),
    "macro": ("bull","bear","transition","unknown"),
    "direction": ("up","down"),
    "outcome": ("win","loss","tie","unknown"),
}

TIMING_FILTERS = {
    "market": ("hibt", "spot"),
    "model": ("library", "factor_mix"),
    "scheme": ("grid_00", "grid_15", "first_m5", "grid_05", "grid_10", "grid_20", "grid_25"),
    "regime": ("all", "bull", "bear", "range"),
}


def timing_trades(path, raw_query):
    try:
        query = parse_qs(raw_query, strict_parsing=True, keep_blank_values=True, max_num_fields=8) if raw_query else {}
    except ValueError:
        raise AdminError(400,"择时明细筛选参数无效")
    if not set(query) <= set(TIMING_FILTERS) | {"page","size","from","to"} or any(len(v)!=1 for v in query.values()):
        raise AdminError(400,"择时明细筛选字段无效")
    data = {k:v[0] for k,v in query.items()}
    filters = {key:data.get(key, options[0]) for key,options in TIMING_FILTERS.items()}
    if any(value not in TIMING_FILTERS[key] for key,value in filters.items()):
        raise AdminError(400,"择时明细筛选值无效")
    pagination = {}
    for key, default, limit in (("page",1,1_000_000),("size",20,100)):
        value = data.get(key,str(default))
        if not value.isascii() or not value.isdigit() or len(value)>7 or not 1<=int(value)<=limit:
            raise AdminError(400,"择时明细分页无效")
        pagination[key]=int(value)
    where = " FROM timing_trades WHERE market=? AND model=? AND scheme=?"
    args = [filters[k] for k in ("market","model","scheme")]
    if filters["regime"]!="all":
        where += " AND regime=?"
        args.append(filters["regime"])
    for key, condition in (("from", "entry_ms>=?"), ("to", "entry_ms<?")):
        if key in data:
            value = data[key]
            if not value.isascii() or not value.isdigit() or len(value)>15 or int(value)>253402300799999:
                raise AdminError(400,"择时明细时间边界无效")
            filters[key] = int(value)
            where += " AND " + condition
            args.append(filters[key])
    if "from" in filters and "to" in filters and filters["from"]>=filters["to"]:
        raise AdminError(400,"筛选开始时间应早于结束时间")
    page, size = pagination["page"], pagination["size"]
    columns = "entry_ms,settlement_ms,direction,regime,model_cutoff_ms,entry_price,settlement_price,pnl_cents"
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        db.row_factory=sqlite3.Row
        db.execute("BEGIN")
        summary = dict(db.execute("""SELECT COUNT(*) AS total,
            COUNT(CASE WHEN pnl_cents>0 THEN 1 END) AS wins,
            COUNT(CASE WHEN pnl_cents<0 THEN 1 END) AS losses,
            COUNT(CASE WHEN pnl_cents=0 THEN 1 END) AS ties,
            COUNT(*)-COUNT(pnl_cents) AS missing, SUM(pnl_cents) AS pnl_cents""" + where, args).fetchone())
        decisive = summary["wins"] + summary["losses"]
        summary["win_rate"] = summary["wins"] / decisive if decisive else None
        records=db.execute("SELECT "+columns+where+" ORDER BY entry_ms DESC LIMIT ? OFFSET ?",[*args,size,(page-1)*size])
        return {"items":[dict(row) for row in records],"total":summary["total"],"summary":summary,
                "filters":filters,"page":page,"size":size}


def research_orders(path, raw_query):
    try:
        query = parse_qs(raw_query,keep_blank_values=True,strict_parsing=True,max_num_fields=10) if raw_query else {}
    except ValueError:
        raise AdminError(400,"回测订单筛选参数无效")
    allowed = set(RESEARCH_FILTERS) | {"id","page","size","from","to"}
    if not set(query) <= allowed or any(len(v) != 1 for v in query.values()):
        raise AdminError(400,"回测订单筛选字段无效")
    filters = {key:items[0] for key,items in query.items()}
    filters.setdefault("market","hibt_transfer")
    if "id" in filters and (set(filters) != {"market","id"} or not 1 <= len(filters["id"]) <= 64):
        raise AdminError(400,"请使用市场和回测订单编号查看详情")
    where, values = [], []
    for field, options in RESEARCH_FILTERS.items():
        if field in filters:
            if filters[field] not in options:
                raise AdminError(400,"回测订单筛选值无效")
            where.append(field+"=?")
            values.append(filters[field])
    numbers = {"page":1,"size":20}
    for key,low,high in (("page",1,1_000_000),("size",1,100),
                         ("from",0,253402300799999),("to",0,253402300799999)):
        if key in filters:
            value = filters[key]
            if not value.isascii() or not value.isdigit() or len(value)>15 or not low <= int(value) <= high:
                raise AdminError(400,"回测订单页码、条数或时间范围无效")
            numbers[key] = int(value)
    if "from" in numbers and "to" in numbers and numbers["from"] >= numbers["to"]:
        raise AdminError(400,"筛选开始时间应早于结束时间")
    for key, condition in (("from","entry_time>=?"),("to","entry_time<?")):
        if key in numbers:
            where.append(condition)
            values.append(numbers[key])

    def item(row):
        data = dict(row)
        data["params"] = json.loads(data["params"])
        return data

    clause = " FROM research_orders WHERE " + " AND ".join(where)
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        db.row_factory = sqlite3.Row
        if "id" in filters:
            row = db.execute("SELECT *"+clause+" AND id=?", [*values,filters["id"]]).fetchone()
            if row is None:
                raise AdminError(404,"未找到这笔回测订单")
            return {"item":item(row)}
        page, size = numbers["page"], numbers["size"]
        total = db.execute("SELECT COUNT(*)"+clause, values).fetchone()[0]
        rows = db.execute("SELECT *"+clause+" ORDER BY entry_time DESC LIMIT ? OFFSET ?",
                          [*values,size,(page-1)*size])
        return {"items":[item(r) for r in rows],"total":total,"page":page,"size":size}


class AdminHTTP(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, port, upstream, static_dir=None, public_origin=None, sessions=None,
                 bind_host="127.0.0.1", cluster_service=None):
        self.upstream = upstream
        self.cluster = cluster_service
        self.sessions = sessions or Sessions()
        self.allow_http = os.environ.get("ARC_ALLOW_HTTP") == "1"
        self.login_limit = WindowLimit(8)
        self.login_global = WindowLimit(60)
        self.api_limit = WindowLimit(300)
        self.static = Path(static_dir) if static_dir else Path(__file__).with_name("static")
        self.research_report = Path(os.environ.get("ARC_ADMIN_RESEARCH",
                                    Path(__file__).resolve().parents[1] / "research/library30/summary_web.json"))
        self.research_orders = Path(os.environ.get("ARC_ADMIN_RESEARCH_ORDERS",
                                    self.research_report.with_name("research_orders.sqlite")))
        self.strategy_comparison = Path(os.environ.get("ARC_ADMIN_STRATEGY_COMPARISON",
            Path(__file__).resolve().parents[1] / "research/adaptive30/comparison.json"))
        self.consensus_research = self.strategy_comparison.with_name("consensus_hibt.json")
        self.news_research = Path(os.environ.get("ARC_ADMIN_NEWS_RESEARCH",
                                  self.strategy_comparison.with_name("news_research.json")))
        local_archive = Path(__file__).resolve().parents[2] / "outputs/binance_btc_research/timing_trades.sqlite"
        self.timing_trades = Path(os.environ.get("ARC_ADMIN_TIMING_TRADES",
            self.strategy_comparison.with_name("timing_trades.sqlite") if os.environ.get("ARC_ADMIN_STRATEGY_COMPARISON") else local_archive))
        adjacent_research = Path(__file__).with_name("tree_research.sqlite")
        local_research = Path(__file__).resolve().parents[2] / "outputs/admin_research_20261203/tree_research.sqlite"
        self.tree_research = Path(os.environ.get("ARC_ADMIN_TREE_RESEARCH",
            adjacent_research if adjacent_research.exists() else local_research))
        self.origin = canonical_origin(public_origin) if public_origin else None
        token = os.environ.get("ARC_JIN10_TOKEN", "")
        self.jin10 = Jin10MCP(token, os.environ.get("ARC_JIN10_MCP_URL", "https://mcp.jin10.com/mcp")) if token else None
        super().__init__((bind_host, port), Handler)

    def get_request(self):
        sock,peer = super().get_request()
        sock.settimeout(15)
        return sock,peer


class Handler(BaseHTTPRequestHandler):
    server_version = "ArcAdmin/1"
    sys_version = ""

    def log_message(self, format, *args):
        # URLs, cookies, credentials and trading data are deliberately excluded from access logs.
        pass

    def _is_plain_http(self):
        return bool(getattr(self.server, "allow_http", False) and self.headers.get("X-Forwarded-Proto", "").lower() != "https"
                    and not self.headers.get("Origin", "").lower().startswith("https://"))

    def handle_cookie(self):
        raw = self.headers.get("Cookie","")
        if len(raw) > 4096:
            return ""
        try:
            jar = SimpleCookie(raw)
            if COOKIE in jar:
                return jar[COOKIE].value
            if getattr(self.server, "allow_http", False) and HTTP_COOKIE in jar:
                return jar[HTTP_COOKIE].value
            return ""
        except CookieError:
            return ""

    def set_handle(self, value, age):
        if self._is_plain_http():
            self.new_cookie = f"{HTTP_COOKIE}={value}; Path=/; Max-Age={age}; HttpOnly; SameSite=Lax"
        else:
            self.new_cookie = f"{COOKIE}={value}; Path=/; Max-Age={age}; HttpOnly; Secure; SameSite=Strict"

    def reply(self, status, payload, mime="application/json; charset=utf-8"):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",",":")).encode("utf-8")
        research = (status == 200 and self.command in ("GET", "HEAD") and
                    urlsplit(self.path).path in ("/api/research-models", "/admin/api/research-models",
                                                "/api/research-dashboard", "/admin/api/research-dashboard"))
        compressed = research and len(payload) > 4096 and accepts_gzip(self.headers.get("Accept-Encoding", ""))
        if compressed:
            payload = gzip.compress(payload, compresslevel=5, mtime=0)
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(payload)))
        if research:
            self.send_header("Vary", "Accept-Encoding")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Security-Policy",CSP)
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("X-Content-Type-Options","nosniff")
        if self.new_cookie:
            self.send_header("Set-Cookie",self.new_cookie)
        if status==429:
            self.send_header("Retry-After","60")
        self.end_headers()
        if self.command!="HEAD":
            self.wfile.write(payload)

    def check_origin(self):
        if self.headers.get("Sec-Fetch-Site","").lower()=="cross-site":
            raise AdminError(403,"跨站管理请求已拒绝")
        origin = self.headers.get("Origin")
        if origin is not None:
            try:
                host = self.headers.get("Host","")
                allow_http = getattr(self.server, "allow_http", False) and self.server.origin is None
                scheme = "http" if (allow_http and origin.lower().startswith("http://")) else "https"
                if self.path.startswith("/admin/") and host in {"198.51.100.10:18443","198.51.100.10:18444"}:
                    expected = canonical_origin("https://"+host)
                else:
                    expected = self.server.origin or canonical_origin(f"{scheme}://{host}", allow_http=allow_http)
                if canonical_origin(origin, allow_http=allow_http) != expected:
                    raise ValueError
            except ValueError:
                raise AdminError(403,"管理请求来源不匹配")

    def body(self, limit=16_384):
        if self.headers.get_content_type()!="application/json" or self.headers.get("Transfer-Encoding") is not None:
            raise AdminError(415,"请使用 application/json 请求")
        try:
            size = int(self.headers.get("Content-Length","0"))
            if not 0 < size <= limit:
                raise AdminError(413 if size>limit else 400,"请求内容长度无效")
            def reject(_):
                raise ValueError
            value = json.loads(self.rfile.read(size).decode("utf-8"),parse_constant=reject)
            if not isinstance(value,dict):
                raise ValueError
        except (ValueError,UnicodeError):
            raise AdminError(400,"JSON 请求无效")
        return value

    def peer(self):
        # Nginx overwrites this header. The socket itself accepts loopback connections only.
        candidate = self.headers.get("X-Real-IP",self.client_address[0])
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            return self.client_address[0]

    def revoke(self, entry):
        if entry:
            try:
                self.server.upstream.call("POST","/api/logout",{},entry["upstream"])
            except AdminError:
                pass

    def api(self, path, raw_query):
        method = self.command
        if path not in ("/api/orders", "/api/research-orders", "/api/timing-trades",
                        "/api/news-reaction", "/api/jin10", "/api/research-dashboard") and raw_query:
            raise AdminError(400,"接口不接受查询参数")
        self.check_origin()
        if path=="/api/login" and method=="POST":
            self.server.login_limit.check(self.peer())
            self.server.login_global.check("all")
            data=self.body()
            if (set(data)!={"username","password"} or not isinstance(data["username"],str)
                    or not isinstance(data["password"],str) or len(data["username"])>128 or len(data["password"])>256):
                raise AdminError(400,"账号或密码格式无效")
            result=self.server.upstream.call("POST","/api/login",data)
            bearer, expires = result.get("token"),result.get("expires_at")
            if not isinstance(bearer,str) or not bearer or len(bearer)>1024 or type(expires) is not int:
                raise AdminError(502,"交易登录会话无效")
            sid,entry,age=self.server.sessions.start(data["username"],bearer,expires)
            self.revoke(self.server.sessions.forget(self.handle_cookie()))
            self.set_handle(sid,age)
            return {"username":entry["username"],"csrf":entry["csrf"]}
        routes={
            ("GET","/api/session"),("POST","/api/logout"),("GET","/api/state"),
            ("GET","/api/automation"),("GET","/api/news-reaction"),
            ("GET","/api/jin10"),
            ("GET","/api/research-30m"),("GET","/api/research-orders"),("GET","/api/strategy-comparison"),
            ("GET","/api/news-research"),("GET","/api/resonance-backtest"),("GET","/api/eth10-backtest"),("GET","/api/extreme-backtest"),("GET","/api/kit30m-backtest"),("GET","/api/aqt-backtest"),
            ("GET","/api/consensus-research"),("GET","/api/timing-trades"),
            ("GET","/api/research-models"),("GET","/api/research-dashboard"),
            ("GET","/api/orders"),("PATCH","/api/settings"),("POST","/api/delete-manual-order"),
            ("GET","/api/equity-curve"),
            ("GET","/api/trading/cluster-state"), ("POST","/api/trading/cluster-node-delete"),
        }
        if (method,path) not in routes:
            raise AdminError(404,"管理接口不存在")
        handle=self.handle_cookie()
        write=method not in ("GET","HEAD")
        entry=self.server.sessions.find(handle,self.headers.get("X-CSRF-Token","") if write else None)
        self.server.api_limit.check(self.server.sessions.key(handle))
        upstream=self.server.upstream
        bearer=entry["upstream"]
        if path in ("/api/trading/cluster-state", "/api/trading/cluster-node-delete"):
            upstream.call("GET", "/api/state", bearer=bearer)
            if self.server.cluster is None:
                if write:
                    raise AdminError(503, "尚未开启集群监控")
                return {"enabled": False, "nodes": [], "summary": {"total_nodes": 0, "online_nodes": 0}}
            if write:
                return self.server.cluster.delete_node(self.body())
            return self.server.cluster.state()
        if path=="/api/logout":
            self.revoke(self.server.sessions.forget(handle))
            self.set_handle("",0)
            return {"ok":True}
        if path=="/api/settings":
            settings = self.body()
            return upstream.call("PATCH","/api/settings",validated_settings(settings),bearer)
        if path=="/api/orders":
            q=order_query(raw_query)
            return upstream.call("GET","/api/orders"+("?" + q if q else ""),bearer=bearer)
        if path=="/api/equity-curve":
            return upstream.call("GET","/api/equity-curve",bearer=bearer)
        if path=="/api/delete-manual-order":
            data=self.body()
            if set(data)!={"id","expected_status"}:
                raise AdminError(400,"请指定手动订单及确认时的状态")
            return upstream.call("POST","/internal/admin/delete-manual-order",data,bearer)
        if path == "/api/automation":
            return upstream.call("GET",path,bearer=bearer)
        if path=="/api/news-reaction":
            return upstream.call("GET","/api/news-reaction?"+raw_query,bearer=bearer)
        if path=="/api/jin10":
            if self.server.jin10 is None:
                raise AdminError(503,"金十数据尚未配置")
            return query_jin10(self.server.jin10,raw_query)
        # Verify the upstream account before returning locally stored research.
        state=upstream.call("GET","/api/state",bearer=bearer)
        if path == "/api/aqt-backtest":
            report = Path(__file__).resolve().parents[1] / "research" / "aqt_selective" / "summary.json"
            try:
                data = json.loads(report.read_text(encoding="utf-8"))
                if not isinstance(data, dict) or not isinstance(data.get("models"), dict):
                    raise ValueError("Invalid aqt report")
                return data
            except (OSError, ValueError):
                raise AdminError(503, "AQT 2026重训版回测报告暂不可用")
        if path == "/api/kit30m-backtest":
            report = Path(__file__).resolve().parents[1] / "research" / "event_contract_30m" / "report.json"
            try:
                data = json.loads(report.read_text(encoding="utf-8"))
                if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
                    raise ValueError("Invalid kit30m report")
                return data
            except (OSError, ValueError):
                raise AdminError(503, "30分钟事件合约多策略回测报告暂不可用")
        if path == "/api/extreme-backtest":
            return extreme_backtest()
        if path == "/api/eth10-backtest":
            report = Path(__file__).resolve().parents[1] / "research" / "eth10_selective" / "frozen" / "summary.json"
            try:
                result = json.loads(report.read_text(encoding="utf-8"))
                if result.get("status") not in ("EVALUATED", "INFEASIBLE"):
                    raise ValueError("Unknown ETH backtest state")
                return {key: result.get(key) for key in ("status", "rule", "holdout", "cut", "end_exclusive", "stake", "payout")}
            except FileNotFoundError:
                return {"status": "PENDING"}
            except (OSError, ValueError, AttributeError):
                raise AdminError(503, "ETH 十分钟回测报告暂时无法读取")
        if path == "/api/resonance-backtest":
            report = Path(__file__).resolve().parents[1] / "research" / "resonance" / "results.json"
            try:
                result = json.loads(report.read_text(encoding="utf-8"))
                if not isinstance(result, dict) or not isinstance(result.get("rows"), list):
                    raise ValueError("Invalid resonance backtest")
                return result
            except (OSError, ValueError):
                raise AdminError(503, "共振策略回测报告暂不可用")
        if path in ("/api/research-models", "/api/research-dashboard"):
            dashboard = ResearchDashboard(self.server.timing_trades, self.server.tree_research, self.server.research_orders)
            try:
                return dashboard.catalog() if path == "/api/research-models" else dashboard.query(raw_query)
            except (OSError,sqlite3.Error,ValueError,TypeError):
                raise AdminError(503,"统一历史研究归档暂不可用")
        if path=="/api/timing-trades":
            try:
                return timing_trades(self.server.timing_trades,raw_query)
            except (OSError,sqlite3.Error):
                raise AdminError(503,"择时逐笔归档暂不可用")
        if path=="/api/consensus-research":
            try:
                report = json.loads(self.server.consensus_research.read_text(encoding="utf-8"))
                if not isinstance(report, dict) or not isinstance(report.get("rows"), list):
                    raise ValueError("Invalid consensus history")
                return report
            except (OSError, ValueError):
                raise AdminError(503,"双模型历史信号记录暂不可用")
        if path=="/api/strategy-comparison":
            try:
                comparison = json.loads(self.server.strategy_comparison.read_text(encoding="utf-8"))
                if not isinstance(comparison, dict) or not isinstance(comparison.get("candidates"), list):
                    raise ValueError("Invalid strategy comparison")
            except (OSError, ValueError):
                raise AdminError(503,"策略对比报告暂不可用")
            try:
                path = self.server.strategy_comparison.with_name("regime_mix.json")
                mix = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(mix, dict) and isinstance(mix.get("regime_policy"), dict):
                    comparison["regime_mix"] = {k: mix.get(k) for k in (
                        "name","version","symbol","method","price_basis","training_cutoff","threshold",
                        "regime_policy","spot_walk_forward","hibt_transfer")}
            except (OSError, ValueError):
                pass
            try:
                timing = json.loads(self.server.strategy_comparison.with_name("timing_comparison.json").read_text(encoding="utf-8"))
                if isinstance(timing, dict) and isinstance(timing.get("models"), list):
                    comparison["timing"] = {k: timing.get(k) for k in (
                        "version","method","price_basis","capital_rule","fixed_offset_minutes","models")}
            except (OSError, ValueError):
                pass
            try:
                early = json.loads(self.server.strategy_comparison.with_name("timing_early_nov.json").read_text(encoding="utf-8"))
                if isinstance(early,dict) and isinstance(early.get("coverage"),dict) and isinstance(early.get("models"),list):
                    comparison["timing_early_nov"] = {k: early.get(k) for k in (
                        "version","start","end_exclusive","method","price_basis","coverage","models")}
            except (OSError, ValueError):
                pass
            return comparison
        if path=="/api/research-orders":
            try:
                return research_orders(self.server.research_orders,raw_query)
            except (sqlite3.Error,OSError,ValueError):
                raise AdminError(503,"回测订单数据暂不可用")
        if path=="/api/research-30m":
            try:
                return json.loads(self.server.research_report.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise AdminError(503,"已冻结模型的回测报告暂不可用")
        if path=="/api/news-research":
            try:
                report=json.loads(self.server.news_research.read_text(encoding="utf-8"))
                if not isinstance(report,dict) or not isinstance(report.get("categories"),list):
                    raise ValueError
                return report
            except (OSError,ValueError):
                raise AdminError(503,"新闻事件反应研究暂不可用")
        if path=="/api/state":
            return state
        if path=="/api/session":
            return {"username":entry["username"],"csrf":entry["csrf"]}
        raise AdminError(404,"管理接口不存在")

    def dispatch(self):
        self.new_cookie=None
        try:
            if len(self.path)>1700:
                raise AdminError(414,"请求地址过长")
            parsed=urlsplit(self.path)
            if parsed.scheme or parsed.netloc:
                raise AdminError(400,"请求地址无效")
            path = parsed.path[len("/admin"):] if parsed.path.startswith("/admin/") else parsed.path
            if path == "/cluster-agent/heartbeat" and self.command == "POST" and self.server.cluster:
                self.server.cluster.verify_agent_token(self.headers.get("X-Cluster-Token", ""))
                return self.reply(200, self.server.cluster.agent_heartbeat(self.body(limit=4096)))
            if path in FILES and self.command in ("GET","HEAD"):
                name,mime=FILES[path]
                try:
                    payload=(self.server.static/name).read_bytes()
                    if name == "index.html" and os.environ.get("EVENTDESK_GUARD_ONLY") == "1":
                        payload = payload.replace(b'<html lang="zh-CN"', b'<html data-guard-only="1" lang="zh-CN"', 1)
                except FileNotFoundError:
                    raise AdminError(404,"页面文件不可用")
                return self.reply(200,payload,mime)
            if not path.startswith("/api/"):
                raise AdminError(404,"页面不存在")
            return self.reply(200,self.api(path,parsed.query))
        except AdminError as exc:
            if exc.status==401 and urlsplit(self.path).path not in ("/api/login", "/admin/api/login"):
                self.server.sessions.forget(self.handle_cookie())
                self.set_handle("",0)
            self.reply(exc.status,dict(error=str(exc),**exc.extra))
        except (BrokenPipeError,ConnectionResetError,TimeoutError):
            return
        except (sqlite3.Error,OSError,ValueError):
            logging.warning("Admin data request could not be completed")
            self.reply(503,{"error":"管理服务暂不可用，请稍后重试"})

    do_GET=do_HEAD=do_POST=do_PATCH=do_PUT=do_DELETE=dispatch


def main():
    parser=argparse.ArgumentParser(description="弧线模拟盘 Web 管理后台")
    parser.add_argument("--bind",default=os.environ.get("ARC_ADMIN_BIND","127.0.0.1"))
    parser.add_argument("--port",type=int,default=18747)
    parser.add_argument("--upstream-port",type=int,default=18746)
    parser.add_argument("--public-origin",default=os.environ.get("ARC_ADMIN_ORIGIN"))
    args=parser.parse_args()
    for port in (args.port,args.upstream_port):
        if not 1<=port<=65535:
            parser.error("端口需要在 1 至 65535 之间")
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    cluster = None
    token = os.environ.get("ARC_CLUSTER_TOKEN")
    if token:
        try:
            cluster = ClusterMasterService(os.environ.get("ARC_CLUSTER_DB", "cluster.sqlite"), token)
        except ValueError as exc:
            parser.error(str(exc))
    try:
        service=AdminHTTP(args.port, Upstream(args.upstream_port),
                          public_origin=args.public_origin, bind_host=args.bind, cluster_service=cluster)
    except ValueError:
        parser.error("public-origin 必须为完整 HTTPS 来源，例如 https://example.com:8443")
    def stop(_signum,_frame):
        threading.Thread(target=service.shutdown,daemon=True).start()
    signal.signal(signal.SIGINT,stop)
    if hasattr(signal,"SIGTERM"):
        signal.signal(signal.SIGTERM,stop)
    logging.info("Web admin listening on %s:%s",args.bind,args.port)
    try:
        service.serve_forever(poll_interval=.5)
    finally:
        service.server_close()


if __name__=="__main__":
    main()
