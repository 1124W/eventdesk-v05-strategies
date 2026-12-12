"""State owned exclusively by the Web admin, separate from the paper trading ledger."""
import hashlib
import hmac
import secrets
import threading
import time
from collections import OrderedDict, deque


class AdminError(Exception):
    def __init__(self, status, message, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


def now_ms():
    return time.time_ns() // 1_000_000


class Sessions:
    """Only an opaque handle enters the browser. Upstream bearer credentials live in memory."""
    def __init__(self, idle_seconds=1800, max_seconds=28800, capacity=512, clock=time.monotonic):
        self.idle = idle_seconds
        self.maximum = max_seconds
        self.capacity = capacity
        self.clock = clock
        self.lock = threading.Lock()
        self.entries = OrderedDict()

    @staticmethod
    def key(handle):
        return hashlib.sha256(handle.encode("ascii")).digest()

    def start(self, username, upstream, expires_at):
        now = self.clock()
        remaining = min(self.maximum, (expires_at-now_ms()) / 1000)
        if remaining < 1:
            raise AdminError(502, "交易登录会话无效，请重试")
        handle = secrets.token_urlsafe(32)
        entry = {"username": username, "csrf": secrets.token_urlsafe(32), "upstream": upstream,
                 "idle_until": now+self.idle, "ends": now+remaining}
        with self.lock:
            self.entries[self.key(handle)] = entry
            if len(self.entries) > self.capacity:
                self.entries.popitem(last=False)
        return handle, entry, int(remaining)

    def find(self, handle, csrf=None):
        if not handle or len(handle) > 100 or not handle.isascii():
            raise AdminError(401, "请重新登录管理台")
        key = self.key(handle)
        now = self.clock()
        with self.lock:
            entry = self.entries.get(key)
            if not entry or now >= min(entry["idle_until"],entry["ends"]):
                self.entries.pop(key, None)
                raise AdminError(401, "管理会话已过期，请重新登录")
            if csrf is not None and (not csrf or not csrf.isascii() or not hmac.compare_digest(entry["csrf"], csrf)):
                raise AdminError(403, "页面校验失败，请刷新重试")
            entry["idle_until"] = min(now+self.idle, entry["ends"])
            self.entries.move_to_end(key)
            return entry

    def forget(self, handle):
        if not handle or len(handle) > 100 or not handle.isascii():
            return None
        with self.lock:
            return self.entries.pop(self.key(handle), None)


class WindowLimit:
    def __init__(self, limit, window=60, key_limit=4096):
        self.limit, self.window, self.key_limit = limit, window, key_limit
        self.lock = threading.Lock()
        self.entries = OrderedDict()

    def check(self, key):
        now = time.monotonic()
        with self.lock:
            events = self.entries.setdefault(key, deque())
            self.entries.move_to_end(key)
            while events and now-events[0] >= self.window:
                events.popleft()
            if len(events) >= self.limit:
                raise AdminError(429, "请求过于频繁，请稍后再试")
            events.append(now)
            if len(self.entries) > self.key_limit:
                self.entries.popitem(last=False)

