import hashlib
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
from pathlib import Path

from .feeds import SOURCES, date_ms, fetch, transient
from .rules import VERSION, CHINESE_MEDIA, assess, topic_for


TTL_MS = 10 * 60_000
GROUP_MS = 36 * 3_600_000


class NewsMonitor:
    def __init__(self, state_dir, *, sources=SOURCES, fetcher=fetch, clock=None, poll_ms=60_000):
        self.sources = tuple(sources)
        self.enabled = {s.id for s in self.sources if all(os.environ.get(name,"").strip() for name in s.credentials)}
        self.fetcher = fetcher
        self.clock = clock or (lambda: time.time_ns() // 1_000_000)
        self.started_at = self.clock()
        self.poll_ms = poll_ms
        self.warm = set()
        self.active = set()
        self.poll_lock = threading.Lock()
        self.ready = threading.Event()
        self.inflight = {}
        self.closed = False
        self.pool = ThreadPoolExecutor(max_workers=max(1,len(self.sources)), thread_name_prefix="official-feed")
        folder = Path(state_dir)
        folder.mkdir(parents=True, exist_ok=True)
        self.database = folder / "official-btc-news.sqlite3"
        with closing(self._db()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS feeds (
                  id TEXT PRIMARY KEY, source TEXT NOT NULL, url TEXT NOT NULL, ok INTEGER,
                  last_checked INTEGER, last_success INTEGER, latest_published INTEGER,
                  count INTEGER, error TEXT, etag TEXT, modified TEXT, next_check INTEGER DEFAULT 0,
                  failures INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS articles (
                  article_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, source TEXT NOT NULL,
                  title TEXT NOT NULL, excerpt TEXT NOT NULL, url TEXT, raw_date TEXT,
                  published_at INTEGER, observed_at INTEGER NOT NULL,
                  direction TEXT, material INTEGER NOT NULL, reason TEXT NOT NULL, action TEXT NOT NULL,
                  event_id TEXT, event_key TEXT, model_version TEXT NOT NULL,
                  baseline INTEGER, process_start INTEGER);
                CREATE INDEX IF NOT EXISTS news_observed ON articles(observed_at);
                CREATE TABLE IF NOT EXISTS clusters (
                  event_id TEXT PRIMARY KEY, event_key TEXT NOT NULL, published_at INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS news_event_family ON clusters(event_key,published_at);
                CREATE INDEX IF NOT EXISTS news_signals ON articles(action,published_at);
                CREATE INDEX IF NOT EXISTS news_family_articles ON articles(event_key,published_at) WHERE material=1;
                CREATE INDEX IF NOT EXISTS news_source_family ON articles(source_id,event_key,published_at) WHERE event_key IS NOT NULL;
            """)
            db.executemany("INSERT OR IGNORE INTO feeds(id,source,url) VALUES(?,?,?)",
                           [(s.id, s.name, s.url) for s in self.sources])
            columns = {row[1] for row in db.execute("PRAGMA table_info(articles)")}
            for name in ("baseline", "process_start"):
                if name not in columns:
                    db.execute("ALTER TABLE articles ADD COLUMN " + name + " INTEGER")

    def _db(self):
        db = sqlite3.connect(str(self.database), timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def _record(self, db, source, story, observed, first_pass):
        if db.execute("SELECT 1 FROM articles WHERE article_id=?", (story.key,)).fetchone():
            return
        verdict = assess(source.id, story.title, story.summary)
        date = story.published
        event_id = None
        known = False
        if verdict.material and story.url and date is not None and date <= observed:
            known = db.execute("""SELECT event_id FROM clusters WHERE event_key=? AND published_at BETWEEN ? AND ?
                                  ORDER BY ABS(published_at-?),event_id LIMIT 1""",
                               (verdict.family, date-GROUP_MS, date+GROUP_MS, date)).fetchone()
            if known:
                event_id = known["event_id"]
            else:
                event_id = hashlib.sha256(f"{VERSION}|{verdict.family}|{date}".encode()).hexdigest()
                db.execute("INSERT INTO clusters VALUES(?,?,?)", (event_id, verdict.family, date))
        if date is None:
            action = "missing_publication_time"
        elif date > observed:
            action = "future"
        elif verdict.exercise:
            action = "exercise"
        elif first_pass:
            action = "baseline"
        elif date < self.started_at:
            action = "before_start"
        elif observed - date >= TTL_MS:
            action = "stale"
        elif not story.url:
            action = "missing_official_url"
        elif not verdict.direction:
            action = "uncertain"
        elif not verdict.material:
            action = "not_material"
        elif known:
            action = "duplicate"
        else:
            action = "eligible"
        db.execute("""INSERT INTO articles(article_id,source_id,source,title,excerpt,url,raw_date,
            published_at,observed_at,direction,material,reason,action,event_id,event_key,model_version,
            baseline,process_start) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (story.key, source.id, source.name, story.title, story.summary, story.url, story.raw_date,
                    date, observed, verdict.direction or None, int(verdict.material), verdict.reason,
                    action, event_id, verdict.family or None, VERSION, int(first_pass), self.started_at))
        return event_id if action == "eligible" else None

    def _accept(self, source, result, observed):
        first = source.id not in self.warm
        eligible = []
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not result.unchanged:
                for item in sorted(result.items, key=lambda row: row.published or 0):
                    event_id = self._record(db, source, item, observed, first)
                    if event_id:
                        eligible.append(event_id)
                past = [item.published for item in result.items if item.published is not None and item.published <= observed]
                db.execute("UPDATE feeds SET count=?,latest_published=?,etag=?,modified=? WHERE id=?",
                           (len(result.items), max(past, default=None), result.etag, result.modified, source.id))
            db.execute("""UPDATE feeds SET ok=1,error=NULL,failures=0,last_checked=?,last_success=?,next_check=?
                          WHERE id=?""", (observed, observed, observed+max(self.poll_ms,source.min_interval_ms), source.id))
        self.warm.add(source.id)
        self.active.update(eligible)

    def _failed(self, source, error, observed):
        with closing(self._db()) as db, db:
            row = db.execute("SELECT failures FROM feeds WHERE id=?", (source.id,)).fetchone()
            failures = row["failures"] + 1
            base = min(15_000, self.poll_ms) if transient(error) else self.poll_ms
            limit = 5 * 60_000 if transient(error) else 15 * 60_000
            delay = min(limit, base * 2 ** min(failures-1, 12))
            retry = getattr(error, "headers", None)
            if retry:
                hint = str(retry.get("Retry-After", "")).strip()
                if hint.isdigit():
                    delay = max(delay, min(int(hint[:12]) * 1000, 2**53))
                elif hint:
                    stamp = date_ms(hint)
                    if stamp is not None:
                        delay = max(delay, stamp-observed)
            db.execute("UPDATE feeds SET ok=0,last_checked=?,next_check=?,failures=?,error=? WHERE id=?",
                       (observed, observed+delay, failures, f"{type(error).__name__}: {str(error)[:180]}", source.id))

    def _read(self, source, cached):
        try:
            result = self.fetcher(source, cached["etag"] or "", cached["modified"] or "")
            return self.clock(), result, None
        except Exception as exc:
            return self.clock(), None, exc

    def _harvest(self):
        completed = []
        for source in self.sources:
            future = self.inflight.get(source.id)
            if future is not None and future.done():
                observed, result, error = future.result()
                completed.append((observed, source, result, error))
        for observed, source, result, error in sorted(completed, key=lambda item:item[0]):
            # Drop the in-flight handle only after its SQLite transaction commits.
            if error is None:
                self._accept(source, result, observed)
            else:
                self._failed(source, error, observed)
            del self.inflight[source.id]

    def poll(self, now_ms=None):
        """One-shot collector: wait for due sources and return this process's live signals."""
        return self._poll(now_ms, block=True)

    def poll_ready(self, now_ms=None):
        """Execution path: schedule due readers but never wait for their network I/O."""
        return self._poll(now_ms, block=False)

    def _poll(self, now_ms, block):
        now = self.clock() if now_ms is None else now_ms
        if not self.poll_lock.acquire(blocking=False):
            return []
        try:
            if self.closed:
                return []
            self.ready.clear()
            self._harvest()
            with closing(self._db()) as db:
                due = {r["id"]: r for r in db.execute("SELECT * FROM feeds WHERE next_check<=?", (now,))}
            for source in self.sources:
                if source.id in self.enabled and source.id in due and source.id not in self.inflight:
                    future = self.pool.submit(self._read, source, due[source.id])
                    self.inflight[source.id] = future
                    future.add_done_callback(lambda _future: self.ready.set())
            if block and self.inflight:
                wait(tuple(self.inflight.values()))
            self._harvest()
            checked = max(now, self.clock())
            with closing(self._db()) as db:
                rows = db.execute("""SELECT event_id,event_key,direction,published_at,observed_at,
                                    published_at+? AS expires_at,source,source_id,title,url,model_version
                                    FROM articles WHERE action='eligible' AND published_at>=? AND observed_at>=?
                                    AND published_at>? AND published_at<=? ORDER BY observed_at,event_id""",
                                  (TTL_MS, self.started_at, self.started_at, checked-TTL_MS, checked))
                signals = [dict(row) for row in rows if row["event_id"] in self.active]
                self.active.intersection_update(row["event_id"] for row in signals)
                return signals
        finally:
            self.poll_lock.release()

    def wait_ready(self, stopping, timeout=15):
        deadline = time.monotonic() + timeout
        while not stopping.is_set():
            left = deadline-time.monotonic()
            if left <= 0 or self.ready.wait(min(.25,left)):
                break

    def close(self):
        with self.poll_lock:
            self.closed = True
            self.ready.set()
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.inflight.clear()

    def article(self, article_id):
        with closing(self._db()) as db:
            db.execute("PRAGMA query_only=ON")
            row = db.execute("""SELECT article_id,title,source,url,published_at,observed_at
                FROM articles WHERE article_id=?""",(article_id,)).fetchone()
            return dict(row) if row is not None else None

    def snapshot(self):
        with closing(self._db()) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            spec = {source.id:source for source in self.sources}
            # Keep historical articles for audit, but retired subscriptions must
            # not reappear as a credential/setup card from a previous process.
            feeds = [dict(row) for row in db.execute(
                "SELECT id,source,url,ok,last_checked,last_success,latest_published,count,error,failures,next_check FROM feeds ORDER BY id")
                     if row["id"] in spec]
            for row in feeds:
                source = spec.get(row["id"])
                row["configured"] = row["id"] in self.enabled
                if not row["configured"]:
                    row["ok"] = None
                if row["ok"] is not None:
                    row["ok"] = bool(row["ok"])
                row["connection_status"] = ("needs_credentials" if not row["configured"] else "pending"
                                            if row["ok"] is None else "online" if row["ok"] else "error")
                row["detail"] = source.detail if source else ""
                row["setup_url"] = source.setup_url if source else ""
            source_ids = tuple(spec)
            placeholders = ",".join("?" for _ in source_ids) or "NULL"
            recent = db.execute("""WITH ranked AS (
                SELECT *,ROW_NUMBER() OVER(PARTITION BY source_id
                    ORDER BY observed_at DESC,published_at DESC,article_id) AS rn FROM articles
                WHERE source_id IN (""" + placeholders + """))
                SELECT article_id,event_id,event_key,source,source_id,title,url,published_at,raw_date,
                       observed_at,direction,material,reason,action,model_version
                FROM ranked WHERE rn<=10 ORDER BY observed_at DESC,published_at DESC,article_id LIMIT 100""", source_ids)
            events = [dict(row) for row in recent]
            for event in events:
                event["material"] = bool(event["material"])
                event["assessment"] = {"up":"利多倾向", "down":"利空倾向"}.get(event["direction"], "不确定")
                event["topic"] = topic_for(event["source_id"],event["title"],event["event_key"])
                event["confirmation"] = "secondary" if event["source_id"] in CHINESE_MEDIA else "primary"
                if event["confirmation"]=="secondary" and event["event_key"] and event["published_at"] is not None:
                    date = event["published_at"]
                    related = db.execute("""SELECT source,title,url,published_at FROM articles
                        WHERE material=1 AND event_key=? AND published_at BETWEEN ? AND ?
                        ORDER BY ABS(published_at-?),article_id LIMIT 1""",
                        (event["event_key"],date-GROUP_MS,date+GROUP_MS,date)).fetchone()
                    if related:
                        event["related_primary"] = dict(related)
                if (event["event_key"] or "").startswith("nvidia-leadership-") and event["source_id"]!="nvidia" and event["published_at"]:
                    date = event["published_at"]
                    release = db.execute("""SELECT source,title,url,published_at FROM articles WHERE source_id='nvidia'
                        AND event_key=? AND published_at BETWEEN ? AND ? ORDER BY published_at LIMIT 1""",
                        (event["event_key"],date-GROUP_MS,date)).fetchone()
                    if release:
                        event["related_primary"] = dict(release)
            return {"feeds":feeds, "events":events}
