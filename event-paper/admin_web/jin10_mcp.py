"""Small, server-side MCP client for the Jin10 financial-data service."""
import json
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs

from admin_store import AdminError


PROTOCOL = "2025-11-25"
DEFAULT_URL = "https://mcp.jin10.com/mcp"
TOOLS = {"get_quote", "get_kline", "list_flash", "search_flash", "list_news",
         "search_news", "get_news", "list_calendar"}


class Jin10MCP:
    def __init__(self, token, url=DEFAULT_URL, timeout=18):
        self.token = token.strip()
        self.url = url
        self.timeout = timeout
        self.lock = threading.RLock()
        self.session = None
        self.next_id = 1
        self.available_tools = set()
        self.available_resources = set()
        self.cache = {}

    def _request(self, method, params=None, notification=False):
        request_id = None if notification else self.next_id
        if not notification:
            self.next_id += 1
        payload = {"jsonrpc": "2.0", "method": method}
        if request_id is not None:
            payload["id"] = request_id
        if params is not None:
            payload["params"] = params
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream",
                   "Authorization": "Bearer " + self.token,
                   "MCP-Protocol-Version": PROTOCOL}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        req = urllib.request.Request(self.url, json.dumps(payload,separators=(",",":"),ensure_ascii=False).encode(), headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
                session = response.headers.get("Mcp-Session-Id")
                if session:
                    self.session = session
        except urllib.error.HTTPError as exc:
            detail = exc.read(800).decode("utf-8", "replace")
            raise AdminError(502, "金十数据服务请求失败", upstream_status=exc.code,
                             upstream_detail=detail[:300])
        except (urllib.error.URLError, TimeoutError, OSError):
            raise AdminError(503, "暂时无法连接金十数据服务")
        if notification or not raw.strip():
            return {}
        content_type = response.headers.get_content_type()
        if content_type == "text/event-stream" or raw.lstrip().startswith("event:"):
            candidates = [line[5:].strip() for line in raw.splitlines() if line.startswith("data:")]
            if not candidates:
                raise AdminError(502, "金十数据服务返回了无法识别的事件流")
            raw = candidates[-1]
        try:
            message = json.loads(raw)
        except (ValueError, TypeError):
            raise AdminError(502, "金十数据服务返回格式无效")
        if not isinstance(message, dict):
            raise AdminError(502, "金十数据服务返回格式无效")
        if "error" in message:
            error = message.get("error") or {}
            text = error.get("message") if isinstance(error,dict) else None
            raise AdminError(502, text or "金十数据 MCP 协议错误")
        return message.get("result") or {}

    def initialize(self):
        with self.lock:
            if self.available_tools:
                return
            self._request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                "clientInfo": {"name": "arc-paper-admin", "version": "1.0"}})
            self._request("notifications/initialized", notification=True)
            listed = self._request("tools/list")
            resources = self._request("resources/list")
            self.available_tools = {item.get("name") for item in listed.get("tools",[]) if isinstance(item,dict)}
            self.available_resources = {item.get("uri") for item in resources.get("resources",[]) if isinstance(item,dict)}
            missing = TOOLS - self.available_tools
            if missing:
                self.available_tools.clear()
                raise AdminError(502, "金十数据服务缺少预期工具", missing=sorted(missing))

    def tool(self, name, arguments=None, ttl=60):
        key = (name, json.dumps(arguments or {}, sort_keys=True, ensure_ascii=False))
        with self.lock:
            cached = self.cache.get(key)
            if cached and cached[0] > time.monotonic():
                return cached[1]
            self.initialize()
            result = self._request("tools/call", {"name": name, "arguments": arguments or {}})
            if result.get("isError"):
                text = "金十数据查询失败"
                for item in result.get("content",[]):
                    if isinstance(item,dict) and isinstance(item.get("text"),str):
                        text = item["text"][:300]
                        break
                raise AdminError(502, text)
            structured = result.get("structuredContent")
            if not isinstance(structured,dict):
                raise AdminError(502, "金十数据未返回结构化内容")
            self.cache[key] = (time.monotonic()+ttl, structured)
            return structured

    def codes(self):
        key = ("resource", "quote://codes")
        with self.lock:
            cached = self.cache.get(key)
            if cached and cached[0] > time.monotonic():
                return cached[1]
            self.initialize()
            result = self._request("resources/read", {"uri": "quote://codes"})
            contents = result.get("contents", [])
            if not contents or not isinstance(contents[0],dict):
                raise AdminError(502, "金十报价代码资源为空")
            item = contents[0]
            value = item.get("structuredContent")
            if not isinstance(value,dict):
                try:
                    value = json.loads(item.get("text", ""))
                except (ValueError,TypeError):
                    raise AdminError(502, "金十报价代码资源格式无效")
            self.cache[key] = (time.monotonic()+86400, value)
            return value


def _one(query, name, required=False, maximum=500):
    values = query.get(name, [])
    if not values:
        if required:
            raise AdminError(400, "缺少参数："+name)
        return None
    if len(values)!=1 or not isinstance(values[0],str) or not values[0] or len(values[0])>maximum:
        raise AdminError(400, "参数格式无效："+name)
    return values[0]


def query_jin10(client, raw_query):
    query = parse_qs(raw_query, keep_blank_values=False, strict_parsing=False)
    view = _one(query,"view",True,30)
    allowed = {"view","cursor","keyword","code","time","count","id"}
    if not set(query) <= allowed:
        raise AdminError(400,"金十查询包含未声明参数")
    if view == "codes":
        return client.codes()
    if view in ("flash","news"):
        args = {}
        cursor = _one(query,"cursor")
        if cursor: args["cursor"] = cursor
        return client.tool("list_"+view,args,60)
    if view in ("search_flash","search_news"):
        args = {"keyword":_one(query,"keyword",True,100)}
        cursor = _one(query,"cursor")
        if cursor and view=="search_news": args["cursor"] = cursor
        return client.tool(view,args,90)
    if view == "calendar":
        return client.tool("list_calendar",{},600)
    if view == "quote":
        return client.tool("get_quote",{"code":_one(query,"code",True,30).upper()},10)
    if view == "kline":
        args = {"code":_one(query,"code",True,30).upper()}
        period = _one(query,"time",False,20)
        count = _one(query,"count",False,5)
        if period: args["time"] = period
        if count:
            try: args["count"] = int(count)
            except ValueError: raise AdminError(400,"K 线数量必须是整数")
            if not 1 <= args["count"] <= 500: raise AdminError(400,"K 线数量超出范围")
        return client.tool("get_kline",args,30)
    if view == "article":
        return client.tool("get_news",{"id":_one(query,"id",True,100)},300)
    raise AdminError(400,"未知的金十数据视图")
