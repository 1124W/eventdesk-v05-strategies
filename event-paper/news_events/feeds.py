"""Read bounded, public official feeds. Timestamps are Unix milliseconds, never locale guesses."""
import email.utils
import hashlib
import html
import re
import socket
import ssl
import time
from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPSConnection
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPSHandler, Request, build_opener, urlopen
from xml.etree import ElementTree


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    url: str
    hosts: tuple
    setup_url: str = ""
    detail: str = ""
    credentials: tuple = ()
    min_interval_ms: int = 0


SOURCES = (
    Source("sec", "美国证监会 SEC", "https://www.sec.gov/news/pressreleases.rss", ("sec.gov",)),
    Source("fed", "美联储", "https://www.federalreserve.gov/feeds/press_all.xml", ("federalreserve.gov",)),
    Source("whitehouse", "白宫行政行动", "https://www.whitehouse.gov/presidential-actions/feed/", ("whitehouse.gov",)),
    Source("doj", "美国司法部", "https://www.justice.gov/news/rss?m=1", ("justice.gov",)),
    Source("coinbase", "Coinbase 服务状态", "https://status.coinbase.com/history.atom", ("status.coinbase.com", "coinbase.statuspage.io")),
    Source("chinanews", "中国新闻网 · 财经", "https://www.chinanews.com.cn/rss/finance.xml",
           ("chinanews.com.cn","chinanews.com"), "https://www.chinanews.com/rss/", "中文财经滚动报道"),
    Source("nvidia_cn", "英伟达中国 · 官方博客", "https://blogs.nvidia.cn/feed/",
           ("blogs.nvidia.cn",), "https://blogs.nvidia.cn/", "公司人事、产品与科技产业的一手公告"),
    Source("nvidia", "英伟达 · 英文新闻室", "https://nvidianews.nvidia.com/cats/press_release.xml",
           ("nvidianews.nvidia.com",), "https://nvidianews.nvidia.com/rss", "公司英文新闻稿及第一手发布时间"),
    Source("hkex_cn", "香港交易所 · 中文新闻稿", "https://www.hkex.com.hk/Services/RSS-Feeds/News-Releases?sc_lang=zh-HK",
           ("hkex.com.hk",), "https://www.hkex.com.hk/Services/RSS-Feeds?sc_lang=zh-HK",
           "港交所第一手公告 · 关注全市场现货 BTC ETF 准入与交易变更"),
    Source("jin10", "金十快讯", "https://mcp.jin10.com/mcp", ("jin10.com",),
           "https://mcp.jin10.com/app/doc.html", "金十官方 MCP · 7×24 小时财经快讯", ("ARC_JIN10_MCP_TOKEN",)),
)
MAX_BYTES = 3 * 1024 * 1024


@dataclass(frozen=True)
class Story:
    key: str
    title: str
    summary: str
    url: str
    published: int
    raw_date: str


@dataclass(frozen=True)
class Result:
    items: tuple
    etag: str = ""
    modified: str = ""
    unchanged: bool = False


def date_ms(text):
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except (ValueError, TypeError):
        try:
            moment = email.utils.parsedate_to_datetime(text)
        except (ValueError, TypeError, OverflowError):
            return None
    return int(moment.timestamp() * 1000) if moment and moment.tzinfo else None


def clean_text(raw):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", raw or "")).split())


def safe_link(source, link):
    if not link:
        return ""
    bits = urlsplit(urljoin(source.url, link.strip()))
    host = (bits.hostname or "").lower()
    if bits.scheme != "https" or bits.username or bits.password or not any(
            host == h or host.endswith("." + h) for h in source.hosts):
        return ""
    query = urlencode([(k, v) for k, v in parse_qsl(bits.query) if not k.lower().startswith("utm_")])
    return urlunsplit((bits.scheme, bits.netloc, bits.path, query, ""))


def parse_feed(source, raw):
    if b"<!ENTITY" in raw.upper() or len(raw) > MAX_BYTES:
        raise ValueError("Unsupported or oversized feed")
    root = ElementTree.fromstring(raw)
    short = lambda element: element.tag.rpartition("}")[-1]
    if short(root).lower() not in ("rss", "feed", "rdf"):
        raise ValueError("Expected an RSS or Atom document")
    items = []
    for node in root.iter():
        if short(node) not in ("item", "entry"):
            continue
        fields = {}
        for elt in node:
            key = short(elt)
            if key == "link" and elt.get("href"):
                if elt.get("rel", "alternate") == "alternate":
                    fields["link"] = elt.get("href")
            elif key not in fields:
                fields[key] = "".join(elt.itertext()).strip()
        title = clean_text(fields.get("title", ""))[:400]
        if not title:
            continue
        raw_date = fields.get("pubDate") or fields.get("published") or fields.get("date") or ""
        url = safe_link(source, fields.get("link"))
        identity = url or fields.get("guid") or fields.get("id") or (title + "|" + raw_date)
        key = hashlib.sha256((source.id + "|" + identity).encode()).hexdigest()
        summary = clean_text(fields.get("description") or fields.get("summary") or fields.get("content") or "")[:650]
        items.append(Story(key, title, summary, url, date_ms(raw_date), raw_date[:90]))
    return tuple(items)


def _connect_ipv4(address, timeout, source_address=None):
    # Keep the official hostname in Host, CONNECT and TLS SNI; only the dial uses A records.
    deadline = time.monotonic() + timeout
    last_error = OSError("No IPv4 address")
    for family, kind, protocol, _, sockaddr in socket.getaddrinfo(*address, socket.AF_INET, socket.SOCK_STREAM):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("IPv4 connection timed out")
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(remaining)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last_error = exc
            sock.close()
    raise last_error


class _IPv4Connection(HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect_ipv4


class _IPv4HTTPS(HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_IPv4Connection, req, context=self._context)


def transient(exc):
    if isinstance(exc, HTTPError):
        return exc.code in (408, 425, 429, 500, 502, 503, 504)
    reason = exc.reason if isinstance(exc, URLError) else exc
    return isinstance(reason, OSError) and not isinstance(reason, ssl.SSLError)


def _request(source, request, opener, etag, modified):
    # The socket timeout caps idle reads. The elapsed deadline also caps a trickling feed.
    deadline = time.monotonic() + 10
    try:
        response = opener(request, timeout=4)
    except HTTPError as exc:
        if exc.code == 304:
            exc.close()
            return Result((), etag, modified, True)
        exc.close()
        raise
    with response:
        if not safe_link(source, response.geturl()):
            raise ValueError("Feed redirected outside the official domain")
        raw = bytearray()
        while len(raw) <= MAX_BYTES:
            if time.monotonic() >= deadline:
                raise TimeoutError("Feed transfer exceeded elapsed deadline")
            chunk = response.read1(min(64 * 1024, MAX_BYTES + 1 - len(raw)))
            if not chunk:
                break
            raw.extend(chunk)
        items = parse_feed(source,raw)
        return Result(items, response.headers.get("ETag", ""), response.headers.get("Last-Modified", ""))


def fetch(source, etag="", modified=""):
    if source.credentials:
        from .providers import read_authorized
        return read_authorized(source)
    headers = {"User-Agent": "Arc public policy feed reader/1.0", "Accept": "application/atom+xml, application/rss+xml, application/xml, text/xml"}
    if etag:
        headers["If-None-Match"] = etag
    if modified:
        headers["If-Modified-Since"] = modified
    request = Request(source.url, headers=headers)
    try:
        return _request(source, request, urlopen, etag, modified)
    except OSError as exc:
        if isinstance(exc,HTTPError) or not transient(exc):
            raise
    # Retry once for temporary transport failures. HTTP limits and TLS failures do not take this path.
    return _request(source, request, build_opener(_IPv4HTTPS()).open, etag, modified)
