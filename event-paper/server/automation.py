"""Transactional execution and observations for the two paper-only BTC order streams."""
import hashlib
import json
import os
import re
from pathlib import Path

from consensus_observation import mix_snapshot, snapshot as consensus_snapshot, timing_snapshot

from ledger import MINUTE, SYMBOLS, Problem, now_ms, strategy_stake_cents


REGULAR = "regular"
NEWS = "news"
FACTOR7 = "factor7"
MEETING = "meeting_mfpi"
KINDS = (REGULAR, NEWS, FACTOR7, MEETING)
PERIOD = 30 * MINUTE
BAR = 5 * MINUTE
WINDOW = 45_000
NEWS_MAX_AGE = 10 * MINUTE
NEWS_COOLDOWN = 5 * MINUTE
NEWS_CLUSTER = 36 * 60 * MINUTE
MODEL_ID = "btc-library-30m-v1"
FACTOR_MODEL_ID = "btc-regime-factor-mix-30m-v1"
MESSAGES = {
    "evaluating": "正在检查已收盘的 5 分钟指数线", "order": "已提交 30 分钟订单",
    "no_signal": "未满足开仓条件", "missing_bars": "收盘行情不完整",
    "model_unavailable": "策略参数不可用", "late": "已超过本次开仓窗口",
    "offline": "缺少新鲜指数报价", "clock_skew": "目标秒报价已到达",
    "paused": "自动已暂停", "stale": "新闻已过期或早于本次启用",
    "daily_cap": "已达当日自动单总上限", "drawdown_halt": "已触发风控回撤熔断", "position": "同类自动仓或旧版自动仓尚未平仓",
    "cooldown": "同类订单仍在冷却期", "balance": "可用模拟余额不足",
    "interrupted": "本次评估中断",
    "baseline": "已用最近收盘行情预热，下一个完整分钟开始接收新信号",
}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def decision_dict(row):
    if row is None:
        return None
    detail = json.loads(row["details"])
    message = MESSAGES[row["status"]]
    detail.update(kind=row["kind"], decision_time=row["decision_time"], checked_at=row["checked_at"],
                  status=row["status"], order_id=row["order_id"], message=message)
    return detail


class Automation:
    def __init__(self, ledger, clock=now_ms):
        self.ledger = ledger
        self.clock = clock
        self.boot = clock()
        self.model_info = None
        self.consensus_path = Path(os.environ.get("ARC_CONSENSUS_SNAPSHOT", "/var/lib/arc-paper-consensus/latest.json"))
        self.news_monitor = None
        with ledger.connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS automation_control(
                id INTEGER PRIMARY KEY CHECK(id=1), activated_at INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS automation_decision(
                kind TEXT NOT NULL, key TEXT NOT NULL, event_key TEXT, published_at INTEGER, decision_time INTEGER NOT NULL,
                checked_at INTEGER NOT NULL, status TEXT NOT NULL, details TEXT NOT NULL, order_id TEXT,
                PRIMARY KEY(kind,key))""")
            db.execute("""CREATE INDEX IF NOT EXISTS automation_decision_time
                          ON automation_decision(kind,decision_time DESC,checked_at DESC)""")
            db.execute("""CREATE INDEX IF NOT EXISTS automation_news_family ON automation_decision(kind,event_key,published_at)""")
            db.execute("""CREATE TABLE IF NOT EXISTS automation_observation(
                          slot INTEGER PRIMARY KEY, checked_at INTEGER NOT NULL, payload TEXT NOT NULL)""")
            first = db.execute("INSERT OR IGNORE INTO automation_control(id,activated_at) VALUES (1,?)", (self.boot,)).rowcount
            if first:
                db.execute("""UPDATE account SET next_auto_at=? WHERE auto_enabled=1 AND next_auto_at>0""",
                           (self.next_slot(self.boot),))
            # Never replay the currently open slot on process startup. Each process also checks its own boot time.
            db.execute("""UPDATE automation_decision SET status='interrupted',checked_at=?
                          WHERE status='evaluating' AND decision_time<=?""", (self.boot, self.boot-WINDOW))
        ledger.automation = self

    @staticmethod
    def next_slot(now):
        return (now // PERIOD + 1) * PERIOD

    @staticmethod
    def set_activation(db, now):
        db.execute("UPDATE automation_control SET activated_at=? WHERE id=1", (now,))

    @staticmethod
    def pause(db, now):
        db.execute("UPDATE automation_decision SET status='paused',checked_at=? WHERE status='evaluating'", (now,))

    @staticmethod
    def active(account):
        return bool(account["auto_enabled"] and account["next_auto_at"])

    @classmethod
    def kind_active(cls, account, kind):
        if kind not in KINDS or not cls.active(account):
            return False
        if kind == REGULAR:
            return not account["modes_configured"]
        if kind in (FACTOR7, MEETING):
            return bool(account[kind+"_enabled"])
        return True

    def claim(self):
        with self.ledger.connection(write=True) as db:
            now = self.clock()
            slot = now // PERIOD * PERIOD
            account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            if not self.kind_active(account,REGULAR) or account["next_auto_at"] > slot:
                return None
            db.execute("UPDATE account SET next_auto_at=? WHERE id=1", (slot+PERIOD,))
            if slot < self.boot:
                return None
            db.execute("""UPDATE automation_decision SET status='interrupted',checked_at=?
                          WHERE kind='regular' AND status='evaluating' AND decision_time<?""", (now, slot))
            status = "late" if now >= slot+WINDOW else "evaluating"
            details = encoded({"strategy_id": MODEL_ID, "bar_time": slot-BAR, "interval": "M5"})
            inserted = db.execute("""INSERT OR IGNORE INTO automation_decision
                 (kind,key,decision_time,checked_at,status,details) VALUES ('regular',?,?,?,?,?)""",
                                  (str(slot), slot, now, status, details)).rowcount
            return slot if inserted and status == "evaluating" else None

    def risk(self, db, account, kind, now, symbol, entry, amount):
        if not self.kind_active(account,kind):
            return "paused"
        if account["available"] < amount:
            return "balance"
        budget = self.ledger.auto_budget(db, account, now)
        if budget.get("drawdown_halted"):
            return "drawdown_halt"
        if self.ledger.daily_cap_reached(budget):
            return "daily_cap"
        if db.execute("""SELECT 1 FROM orders WHERE source='auto' AND (auto_kind=? OR auto_kind IS NULL)
                         AND status IN ('pending','open') LIMIT 1""", (kind,)).fetchone():
            return "position"
        previous = db.execute("SELECT MAX(created_at) FROM orders WHERE auto_kind=?", (kind,)).fetchone()[0]
        cooldown = PERIOD if kind in (REGULAR,FACTOR7) else NEWS_COOLDOWN
        if previous is not None and now < previous+cooldown:
            return "cooldown"
        quote = self.ledger.quotes(db,now)[symbol]
        if not quote["online"] or now-quote["time"] > 2500:
            return "offline"
        if quote["time"]//1000 >= entry//1000:
            return "clock_skew"
        return None

    def submit(self, db, account, kind, key, details, now, *, entry_ms=None, duration_sec=PERIOD//1000):
        symbol = details["symbol"]
        entry = now+1000 if entry_ms is None else entry_ms
        amount = strategy_stake_cents(account, kind)
        reason = self.risk(db, account, kind, now, symbol, entry, amount)
        if reason:
            return reason, None
        client_key = kind + ":" + hashlib.sha256(key.encode("utf-8")).hexdigest()
        order = self.ledger.insert_order(db, symbol, details["direction"], amount,
                                         duration_sec, client_key, "auto", now, entry_ms=entry, auto_kind=kind)
        order_id = order["id"]
        db.execute("""UPDATE orders SET auto_kind=?,signal_time=?,strategy_id=?,model_sha256=?,signal_json=?
                      WHERE id=?""", (kind, details["decision_time"], details["strategy_id"],
                                     details.get("model_sha256"), encoded(details), order_id))
        return "order", order_id

    def previous_regular_expiry(self):
        return self.previous_expiry(REGULAR)

    def previous_expiry(self, kind):
        with self.ledger.connection() as db:
            row = db.execute("""SELECT MAX(expire_time) FROM orders WHERE auto_kind=?
                                AND status IN ('pending','open')""", (kind,)).fetchone()
            return row[0]

    def claim_factor(self):
        with self.ledger.connection(write=True) as db:
            now = self.clock()
            slot = now//BAR*BAR
            account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            if not self.kind_active(account,FACTOR7) or slot < max(account["factor7_since"], self.boot):
                return None
            status = "evaluating" if now < slot+WINDOW else "late"
            db.execute("""UPDATE automation_decision SET status='interrupted',checked_at=?
                          WHERE kind='factor7' AND status='evaluating' AND decision_time<?""",(now,slot))
            details = dict(strategy_id=FACTOR_MODEL_ID,interval="M5",scheme="first_m5",
                           bar_time=slot-BAR,decision_time=slot,symbol="BTCUSDT",duration_sec=1800,
                           summary="七因子 · 每 5 分钟检查")
            claimed = db.execute("""INSERT OR IGNORE INTO automation_decision
                (kind,key,decision_time,checked_at,status,details) VALUES ('factor7',?,?,?,?,?)""",
                (str(slot),slot,now,status,encoded(details))).rowcount
            return slot if claimed and status=="evaluating" else None

    def finish_factor(self, slot, evaluation=None, digest=None, skip=None):
        with self.ledger.connection(write=True) as db:
            now = self.clock()
            prior = db.execute("SELECT * FROM automation_decision WHERE kind='factor7' AND key=?",
                               (str(slot),)).fetchone()
            if prior is None or prior["status"] != "evaluating":
                return None
            account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            details = json.loads(prior["details"])
            order_id = None
            if not self.kind_active(account,FACTOR7) or slot < account["factor7_since"]:
                status = "paused"
            elif not slot <= now < slot+WINDOW:
                status = "late"
            elif skip in ("model_unavailable","missing_bars","interrupted"):
                status = skip
            elif (not isinstance(evaluation,dict) or evaluation.get("version") != FACTOR_MODEL_ID
                  or evaluation.get("scheme") != "first_m5" or "direction" not in evaluation
                  or evaluation["direction"] not in (None,"up","down")
                  or not re.fullmatch("[0-9a-f]{64}",digest or "")):
                status = "model_unavailable"
            else:
                details.update({field:evaluation.get(field) for field in
                                ("regime","params","direction","confidence","probability_up","reason","version")})
                details["model_sha256"] = digest
                status = "no_signal"
                if details["direction"]:
                    status, order_id = self.submit(db,account,FACTOR7,str(slot),details,now)
            db.execute("""UPDATE automation_decision SET status=?,checked_at=?,details=?,order_id=?
                          WHERE kind='factor7' AND key=?""",(status,now,encoded(details),order_id,str(slot)))
            return status

    def has_observation(self, slot):
        with self.ledger.connection() as db:
            return db.execute("SELECT 1 FROM automation_observation WHERE slot=?", (slot,)).fetchone() is not None

    def observe(self, slot, evaluation, digest):
        now = self.clock()
        payload = {k: evaluation.get(k) for k in ("regime","candidate","params","direction","confidence","reason","version")}
        payload.update(decision_time=slot, checked_at=now, strategy_id=evaluation.get("strategy"), model_sha256=digest,
                       bar_time=slot-BAR, interval="M5")
        with self.ledger.connection(write=True) as db:
            db.execute("INSERT OR IGNORE INTO automation_observation VALUES(?,?,?)", (slot,now,encoded(payload)))
            db.execute("DELETE FROM automation_observation WHERE slot<?", (slot-90*24*60*MINUTE,))

    def finish(self, slot, evaluation=None, digest=None, skip=None):
        with self.ledger.connection(write=True) as db:
            now = self.clock()
            prior = db.execute("SELECT * FROM automation_decision WHERE kind='regular' AND key=?", (str(slot),)).fetchone()
            if prior is None or prior["status"] != "evaluating":
                return None
            account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            detail = json.loads(prior["details"])
            detail.update(decision_time=slot, model_sha256=digest, symbol="BTCUSDT", duration_sec=1800,
                          market_source="HiBT U本位 BTC/USDT 指数")
            order_id = None
            if not self.kind_active(account,REGULAR):
                status = "paused"
            elif not slot <= now < slot+WINDOW:
                status = "late"
            elif skip in ("missing_bars", "model_unavailable", "interrupted"):
                status = skip
            elif (not isinstance(evaluation, dict) or not re.fullmatch("[0-9a-f]{64}", digest or "")
                  or evaluation.get("direction") not in (None, "up", "down")
                  or evaluation.get("version") != MODEL_ID or not isinstance(evaluation.get("strategy"),str)
                  or not isinstance(evaluation.get("params"), dict)):
                status = "model_unavailable"
            else:
                for field in ("regime", "candidate", "params", "confidence", "direction", "reason", "version"):
                    detail[field] = evaluation.get(field)
                detail.update(strategy_id=evaluation["strategy"], summary="BTC 30 分钟行情策略")
                if detail["direction"] is None:
                    status = "no_signal"
                else:
                    status, order_id = self.submit(db, account, REGULAR, str(slot), detail, now)
            db.execute("""UPDATE automation_decision SET status=?,checked_at=?,details=?,order_id=?
                          WHERE kind='regular' AND key=?""", (status,now,encoded(detail),order_id,str(slot)))
            return status

    @staticmethod
    def news_details(signal):
        if not isinstance(signal, dict) or signal.get("direction") not in ("up", "down"):
            return None
        for key, maximum in (("event_id",256),("event_key",512),("title",1024),("source",256),("url",4096)):
            if not isinstance(signal.get(key),str) or not 0 < len(signal[key]) <= maximum:
                return None
        for key in ("published_at", "observed_at", "expires_at"):
            if type(signal.get(key)) is not int or not 0 < signal[key] < 253402300799999:
                return None
        details = {k: signal[k] for k in ("event_id","event_key","source","title","url","direction",
                                           "published_at","observed_at","expires_at")}
        details.update(strategy_id=signal.get("model_version") or "official-btc-news-v1",
                       params={"max_age_sec":NEWS_MAX_AGE//1000, "cooldown_sec":NEWS_COOLDOWN//1000},
                       symbol="BTCUSDT", duration_sec=1800, summary="BTC 即时事件新闻模拟单")
        return details

    def news(self, signal):
        details = self.news_details(signal)
        if details is None:
            return "invalid"
        with self.ledger.connection(write=True) as db:
            now = self.clock()
            key = details["event_id"]
            seen = self.find_event(db, details)
            if seen:
                return "duplicate"
            account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            since = max(self.boot, db.execute("SELECT activated_at FROM automation_control WHERE id=1").fetchone()[0])
            published, observed = details["published_at"], details["observed_at"]
            details["decision_time"] = now
            order_id = None
            if not self.active(account):
                status = "paused"
            elif not (since <= published <= observed <= now < min(published+NEWS_MAX_AGE, details["expires_at"])):
                status = "stale"
            else:
                status, order_id = self.submit(db, account, NEWS, key, details, now)
            db.execute("""INSERT INTO automation_decision(kind,key,event_key,published_at,decision_time,checked_at,status,details,order_id)
                          VALUES ('news',?,?,?,?,?,?,?,?)""", (key,details["event_key"],published,now,now,status,encoded(details),order_id))
            return status

    @staticmethod
    def find_event(db, item):
        event_id = item.get("event_id")
        published = item.get("published_at")
        if not event_id or not isinstance(published,int):
            return None
        return db.execute("""SELECT status,order_id FROM automation_decision WHERE kind='news'
                             AND (key=? OR (event_key=? AND published_at BETWEEN ? AND ?))
                             ORDER BY (key=?) DESC,ABS(published_at-?) LIMIT 1""",
                          (event_id,item.get("event_key"),published-NEWS_CLUSTER,published+NEWS_CLUSTER,event_id,published)).fetchone()

    @staticmethod
    def latest(db, kind):
        row = db.execute("""SELECT * FROM automation_decision WHERE kind=?
                            ORDER BY decision_time DESC,checked_at DESC,rowid DESC LIMIT 1""", (kind,)).fetchone()
        return decision_dict(row)

    @staticmethod
    def stats(db, kind):
        rows = db.execute("""SELECT status,count(*) qty,sum(pnl) pnl,sum(amount) stake FROM orders
                             WHERE auto_kind=? GROUP BY status""",(kind,))
        result = dict(count=0, wins=0, losses=0, ties=0, voids=0, open_count=0, pnl=0, total_stake=0)
        labels = {"win":"wins", "loss":"losses", "tie":"ties", "void":"voids"}
        for row in rows:
            if row["status"] in ("pending","open"):
                result["open_count"] += row["qty"]
            else:
                result[labels[row["status"]]] = row["qty"]
                result["count"] += row["qty"]
                result["pnl"] += row["pnl"] or 0
                result["total_stake"] += row["stake"]
        result["pnl"] /= 100
        result["total_stake"] /= 100
        decisive = result["wins"] + result["losses"]
        result["win_rate"] = result["wins"]/decisive if decisive else None
        return result

    def report(self):
        now = self.clock()
        consensus = consensus_snapshot(self.consensus_path, now)
        mix = mix_snapshot(self.consensus_path.with_name("mix_latest.json"), now)
        timing = timing_snapshot(self.consensus_path.with_name("timing_latest.json"), now)
        news_snapshot = self.news_monitor.snapshot() if self.news_monitor else {"feeds":[], "events":[]}
        with self.ledger.connection(snapshot=True) as db:
            result = {kind: {"latest": self.latest(db,kind), "stats": self.stats(db,kind)} for kind in KINDS}
            observation = db.execute("SELECT payload FROM automation_observation ORDER BY slot DESC LIMIT 1").fetchone()
            result[REGULAR].update(model=self.model_info, observation=json.loads(observation[0]) if observation else None)
            events = []
            for item in news_snapshot.get("events", [])[:100]:
                row = self.find_event(db,item)
                events.append(dict(item,execution_status=row["status"] if row else None, order_id=row["order_id"] if row else None))
            result[NEWS].update(feeds=news_snapshot.get("feeds", [])[:20], events=events)
            account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            result.update(self.ledger.mode_state(account), auto_enabled=bool(account["auto_enabled"]))
            result[FACTOR7].update(enabled=self.kind_active(account,FACTOR7),strategy_id=FACTOR_MODEL_ID,
                                   scheme="first_m5",interval_sec=300)
            from meeting_worker import observation_report
            result[MEETING].update(observation_report(db, account, self, now))
            budget = self.ledger.auto_budget(db,account,now)
            result.update(server_time=now, dual_model=consensus, mix_observation=mix, timing_observation=timing, policy={
                "duration_sec":1800, "regular_interval_sec":1800, "regular_entry_window_sec":WINDOW//1000,
                "news_cooldown_sec":NEWS_COOLDOWN//1000, "news_max_age_sec":NEWS_MAX_AGE//1000,
                "max_open_per_kind":1, "open_limits":{REGULAR:1,NEWS:1,FACTOR7:1,MEETING:2},
                "daily_cap":budget["daily_cap"], "orders_today":budget["orders_today"],
                "timezone":"Asia/Shanghai", "version":MODEL_ID})
            return result

    def history(self, kind, size):
        if kind not in KINDS or not 1 <= size <= 100:
            raise Problem(400, "请指定有效的自动策略来源及 1 至 100 条记录")
        with self.ledger.connection() as db:
            rows = db.execute("""SELECT * FROM automation_decision WHERE kind=?
                                 ORDER BY decision_time DESC,checked_at DESC,rowid DESC LIMIT ?""", (kind,size))
            return {"items":[decision_dict(r) for r in rows]}

    def strategy_state(self, db, account, now, budget, origin):
        kinds = [REGULAR] if not account["modes_configured"] else [
            kind for kind in (FACTOR7,MEETING) if account[kind+"_enabled"]]
        latest = [self.latest(db,kind) for kind in kinds]
        last = max((item for item in latest if item),key=lambda item:item["checked_at"],default={})
        ids = {REGULAR:MODEL_ID,FACTOR7:FACTOR_MODEL_ID,MEETING:"mfpi_l2_30m"}
        signal = max((db.execute("SELECT MAX(signal_time) FROM orders WHERE auto_kind=?",
                                 (kind,)).fetchone()[0] or 0 for kind in kinds),default=0)
        return {"id":"+".join(ids[k] for k in kinds) or "none", "symbol":"BTCUSDT/ETHUSDT" if MEETING in kinds else "BTCUSDT",
                "duration_sec":1800, "cooldown_sec":0 if MEETING in kinds else 1800,
                "entry_window_ms":WINDOW, "daily_cap":budget["daily_cap"], "configured_daily_cap":account["target_daily"],
                "today_orders":budget["orders_today"], "cap_origin":origin, "last_signal_time":signal or None,
                "last_decision_time":last.get("decision_time"), "last_status":last.get("status"),
                "last_message":last.get("message"), "last_model_sha256":last.get("model_sha256")}
