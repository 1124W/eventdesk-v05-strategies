"""Authorized Jin10 flashes from its official MCP service."""
import hashlib
import json
import os
import time
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .feeds import MAX_BYTES, Result, Story, clean_text, date_ms, safe_link


class _FixedEndpoint(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _rpc_sse(response, expected):
    lines = []
    total = 0
    deadline = time.monotonic()+10
    while total < MAX_BYTES and time.monotonic() < deadline:
        line = response.readline(min(65536, MAX_BYTES-total+1))
        total += len(line)
        clean = line.rstrip(b"\r\n")
        if clean.startswith(b"data:"):
            lines.append(clean[5:].lstrip(b" "))
        elif not clean and lines:
            value = json.loads(b"\n".join(lines))
            if isinstance(value, dict) and value.get("id") == expected:
                return value
            lines.clear()
        if not line:
            break
    raise ValueError("金十未返回对应的请求结果")


def _exchange(url, headers, body, *, method="POST"):
    payload = json.dumps(body).encode() if body is not None else None
    request = Request(url, data=payload, headers=headers, method=method)
    with build_opener(_FixedEndpoint()).open(request, timeout=6) as response:
        if response.status in (202,204) or method=="DELETE":
            return {}, response.headers
        if response.headers.get_content_type()=="text/event-stream":
            data = _rpc_sse(response, body.get("id"))
        else:
            raw = response.read(MAX_BYTES+1)
            if len(raw)>MAX_BYTES:
                raise ValueError("资讯响应超出上限")
            data = json.loads(raw) if raw else {}
        return data, response.headers


def _list_flashes(source, token):
    headers = {"Authorization":"Bearer "+token,"Content-Type":"application/json",
               "Accept":"application/json, text/event-stream"}
    def rpc(method, params, seq=None):
        body = {"jsonrpc":"2.0","method":method,"params":params}
        if seq is not None:
            body["id"] = seq
        reply, meta = _exchange(source.url, headers, body)
        if seq is not None and (reply.get("id")!=seq or "result" not in reply):
            raise ValueError("金十 MCP 调用失败，请核对令牌权限和服务配额")
        return reply.get("result",{}), meta

    handshake, meta = rpc("initialize", {"protocolVersion":"2025-11-25","capabilities":{},
                           "clientInfo":{"name":"ArcEventNews","version":"1.0"}},1)
    version = handshake.get("protocolVersion")
    if version not in ("2025-03-26","2025-06-18","2025-11-25"):
        raise ValueError("金十 MCP 协议版本无法识别")
    headers["MCP-Protocol-Version"] = version
    session = meta.get("mcp-session-id")
    if session:
        headers["Mcp-Session-Id"] = session
    try:
        rpc("notifications/initialized", {})
        result, _ = rpc("tools/call", {"name":"list_flash","arguments":{}},2)
        if result.get("isError"):
            raise ValueError("金十快讯读取失败，请核对工具权限和配额")
        answer = result.get("structuredContent")
        if answer is None:
            text = next((part["text"] for part in result.get("content",[]) if part.get("type")=="text"), "")
            answer = json.loads(text)
        if answer.get("status")!=200 or not isinstance(answer.get("data",{}).get("items"),list):
            raise ValueError("金十快讯未返回有效条目列表")
        return answer["data"]["items"]
    finally:
        if session:
            try:
                _exchange(source.url, headers, None, method="DELETE")
            except (OSError,ValueError):
                pass


def _story(source, ident, title, url, published, rawdate):
    title = clean_text(title or "")
    if source.id=="jin10" and (not isinstance(url,str) or not url.strip().lower().startswith("https://")):
        return None
    try:
        link = safe_link(source, url)
    except ValueError:
        return None
    if source.id=="jin10" and not ident:
        ident = link
    if not title or not link or not ident:
        return None
    key = hashlib.sha256((source.id+"|"+str(ident)).encode()).hexdigest()
    return Story(key, title[:180], "", link, published, str(rawdate or "")[:90])


def read_authorized(source):
    if source.id != "jin10":
        raise ValueError("该资讯来源已移除或不受支持")
    token = os.environ.get(source.credentials[0],"").strip()
    if not token:
        raise ValueError("缺少资讯服务授权")
    if source.id=="jin10":
        items = {}
        for item in _list_flashes(source, token):
            rawdate = item.get("time")
            story = _story(source,item.get("id"),item.get("title") or item.get("content"),item.get("url"),
                           date_ms(rawdate),rawdate)
            if story:
                items.setdefault(story.key,story)
        return Result(tuple(items.values()))

