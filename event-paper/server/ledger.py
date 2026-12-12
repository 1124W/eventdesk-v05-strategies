"""The shared paper account. Money is stored as integer USDT cents."""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from resonance import PAPER_STAKE_U, Params as ResonanceParams

SYMBOLS = {"BTCUSDT": 853, "ETHUSDT": 850}
TERM_PAYOUTS = {600: 800, 1800: 850}
KIT30M_KINDS = ("kit30m_s1_us", "kit30m_s1", "kit30m_s3_rev", "kit30m_s4")
DESKTOP_STRATEGIES = ("eth10_selective", "aqt_selective", "kit30m_s1_us", "kit30m_s1", "factor7", "kit30m_s3_rev", "kit30m_s4", "meeting_mfpi")
PAPER_STAKE_CENTS = PAPER_STAKE_U * 100
MIN_MANUAL_CENTS = 500
MAX_MANUAL_CENTS = 200_000
DEFAULT_STRATEGY_CENTS = dict.fromkeys((
    "guard_selective", "eth10_selective", "aqt_selective", "factor7", "meeting_mfpi",
    *KIT30M_KINDS, "resonance", "regular", "news",
), PAPER_STAKE_CENTS)
ORDER_SOURCES = {
    "guard_selective":"AQT 30 分钟 · Guard 风控",
    "eth10_selective":"10min/30min极值",
    "aqt_selective":"10min/30min极值·AQT重训",
    "kit30m_s1_us":"S1极值回归·美盘尾盘",
    "kit30m_s1":"S1震荡极值回归",
    "kit30m_s3_rev":"S3压缩假突破(ETH)",
    "kit30m_s4":"S4双币极值共振",
    "resonance":"三指标共振", "meeting_mfpi":"MFPI L2 模拟预测",
    "factor7":"七因子", "factor7_replay":"七因子历史回放",
    "regular":"常规策略", "news":"新闻即时单",
    "manual":"手动开单", "legacy_auto":"历史自动开单",
}
DURATIONS = {60, 180, 300, 600, 900, 1800, 3600}
QUOTE_GRACE_MS = 15_000
HIBT_TARGET_SECOND = "HiBT 指数目标秒首条报价"
HIBT_GENERIC = "(auto_kind IS NULL OR auto_kind NOT IN ('guard_selective','meeting_mfpi','resonance','eth10_selective','aqt_selective','kit30m_s1_us','kit30m_s1','kit30m_s3_rev','kit30m_s4'))"
MAX_QUOTE_AGE_MS = 8_000
SESSION_MS = 30 * 86400_000
PASSWORD_ROUNDS = 240_000
MINUTE = 60_000
DAY = 86_400_000
BEIJING_OFFSET = 8 * 3_600_000
DEFAULT_TARGET = 200
AUTO_DURATION = 300
AUTO_COOLDOWN = 300_000
ENTRY_WINDOW = 8_000
STRATEGY_ID = "hibt-index-m1-v1"
STRATEGY_MESSAGES = {
    "evaluating": "正在核对已收盘的 BTC 指数线",
    "order": "信号通过，已提交 5 分钟 BTC 模拟订单",
    "no_signal": "本分钟没有满足条件的信号",
    "paused": "自动开仓已暂停",
    "late": "已超过本分钟开仓窗口，跳过",
    "missing_bars": "官方收盘分钟线不足或不连续，跳过",
    "offline": "BTC 逐秒指数未及时更新，跳过",
    "clock_skew": "行情时钟偏差导致下一秒价格已到达，跳过",
    "balance": "可用模拟余额不足，跳过",
    "cooldown": "距上次自动开仓不足 5 分钟",
    "daily_cap": "已达北京时间当日自动开仓上限",
    "drawdown_halt": "已触发风控回撤熔断，自动开仓已暂停",
    "model_unavailable": "模型未就绪，跳过",
    "interrupted": "本分钟评估中断，跳过",
}


class Problem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def now_ms():
    return time.time_ns() // 1_000_000


def published_payout_rates():
    return {str(seconds): per_mille / 1000 for seconds, per_mille in TERM_PAYOUTS.items()}


def configured_strategy_stakes(account):
    # Preserve explicit overrides. Guard was never configurable and can be stale in old snapshots.
    return {**DEFAULT_STRATEGY_CENTS, **json.loads(account["strategy_amounts"]),
            "guard_selective": DEFAULT_STRATEGY_CENTS["guard_selective"]}


def strategy_stake_cents(account, kind):
    if kind not in DEFAULT_STRATEGY_CENTS:
        raise Problem(400, "策略不支持配置开仓金额")
    return configured_strategy_stakes(account)[kind]


def paper_resonance_params(stored, stake_cents=PAPER_STAKE_CENTS):
    # 旧参数可能保留已废弃的 Lots 值。对外使用当前账本的策略本金。
    return ResonanceParams(**{**json.loads(stored), "Lots": stake_cents / 100})


def cents(value, minimum=1, maximum=100_000_000):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or not Decimal(minimum).scaleb(-2) <= amount <= Decimal(maximum).scaleb(-2):
            raise ValueError
        result = int(amount * 100)
        if amount != Decimal(result).scaleb(-2):
            raise ValueError
        return result
    except (ValueError, InvalidOperation, TypeError, OverflowError):
        raise Problem(400, "金额需要在允许范围内，最多两位小数")


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf8"), salt, PASSWORD_ROUNDS)


def token_hash(token):
    return hashlib.sha256(token.encode("utf8")).hexdigest()


def next_minute(now):
    return (now // MINUTE + 1) * MINUTE


class Ledger:
    @staticmethod
    def mode_state(account):
        return {"factor7_enabled":bool(account["factor7_enabled"]),
                "meeting_mfpi_enabled":bool(account["meeting_mfpi_enabled"]),
                "modes_configured":bool(account["modes_configured"]),
                "legacy_regular_enabled":bool(account["auto_enabled"] and account["next_auto_at"]
                                              and not account["modes_configured"])}

    def __init__(self, filename, password):
        self.filename = filename
        self.guard_only = os.environ.get("EVENTDESK_GUARD_ONLY") == "1"
        self.automation = None
        parent = os.path.dirname(os.path.abspath(filename))
        os.makedirs(parent, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS account (
                    id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL,
                    salt BLOB NOT NULL, password_hash BLOB NOT NULL,
                    available INTEGER NOT NULL CHECK(available>=0), pnl INTEGER NOT NULL DEFAULT 0,
                    default_amount INTEGER NOT NULL, auto_enabled INTEGER NOT NULL DEFAULT 0,
                    target_daily INTEGER NOT NULL, next_auto_at INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS session (
                    digest TEXT PRIMARY KEY, expires_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tick (
                    symbol TEXT NOT NULL, sec INTEGER NOT NULL, tick_at INTEGER NOT NULL,
                    price TEXT NOT NULL, PRIMARY KEY(symbol,sec)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY, client_id TEXT NOT NULL UNIQUE, symbol TEXT NOT NULL,
                    direction TEXT NOT NULL, amount INTEGER NOT NULL, duration_sec INTEGER NOT NULL,
                    payout INTEGER NOT NULL, source TEXT NOT NULL, status TEXT NOT NULL,
                    created_at INTEGER NOT NULL, entry_time INTEGER NOT NULL,
                    expire_time INTEGER NOT NULL, entry_price TEXT, exit_price TEXT,
                    entry_quote_time INTEGER, exit_quote_time INTEGER, pnl INTEGER, reason TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS orders_status_entry ON orders(status,entry_time);
                CREATE INDEX IF NOT EXISTS orders_status_expiry ON orders(status,expire_time);
                CREATE INDEX IF NOT EXISTS orders_chronology ON orders(created_at DESC,id DESC);
                CREATE INDEX IF NOT EXISTS orders_history_entry ON orders(entry_time DESC,id DESC);
                CREATE INDEX IF NOT EXISTS orders_symbol_entry ON orders(symbol,entry_time DESC,id DESC);
                CREATE TABLE IF NOT EXISTS balance_audit (
                    id INTEGER PRIMARY KEY, changed_at INTEGER NOT NULL, old_available INTEGER NOT NULL,
                    new_available INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS manual_order_reversal (
                    order_id TEXT PRIMARY KEY REFERENCES orders(id), reversed_at INTEGER NOT NULL,
                    original_status TEXT NOT NULL, available_before INTEGER NOT NULL,
                    available_after INTEGER NOT NULL, pnl_before INTEGER NOT NULL, pnl_after INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS strategy_install (
                    id INTEGER PRIMARY KEY CHECK(id=1), cap_origin TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS strategy_decisions (
                    minute INTEGER PRIMARY KEY, status TEXT NOT NULL, checked_at INTEGER NOT NULL,
                    model_sha256 TEXT, order_id TEXT
                );
                CREATE INDEX IF NOT EXISTS orders_auto_time ON orders(source,created_at DESC);
            """)
            db.execute("BEGIN IMMEDIATE")
            account_columns = {row["name"] for row in db.execute("PRAGMA table_info(account)")}
            for retired in ("ceyi_follow_enabled", "app_follow_enabled"):
                if retired in account_columns:
                    db.execute(f"UPDATE account SET {retired}=0 WHERE {retired}!=0")
            for name in ("modes_configured", "factor7_enabled", "factor7_since",
                         "meeting_mfpi_enabled", "meeting_mfpi_since",
                         "resonance_enabled","resonance_since",
                         "eth10_selective_enabled","eth10_selective_since",
                         "aqt_selective_enabled","aqt_selective_since",
                         "guard_selective_enabled","guard_selective_since",
                         "kit30m_s1_us_enabled","kit30m_s1_us_since",
                         "kit30m_s1_enabled","kit30m_s1_since",
                         "kit30m_s3_rev_enabled","kit30m_s3_rev_since",
                         "kit30m_s4_enabled","kit30m_s4_since"):
                if name not in account_columns:
                    db.execute("ALTER TABLE account ADD COLUMN " + name + " INTEGER NOT NULL DEFAULT 0")
            if "resonance_params" not in account_columns:
                db.execute("ALTER TABLE account ADD COLUMN resonance_params TEXT NOT NULL DEFAULT '{}'")
            if "strategy_amounts" not in account_columns:
                db.execute("ALTER TABLE account ADD COLUMN strategy_amounts TEXT NOT NULL DEFAULT '{}'")
            for col_def in (
                ("max_drawdown_pct", "REAL NOT NULL DEFAULT 0"),
                ("risk_capital", "INTEGER NOT NULL DEFAULT 0"),
                ("peak_equity", "INTEGER NOT NULL DEFAULT 0"),
                ("drawdown_halted", "INTEGER NOT NULL DEFAULT 0"),
                ("drawdown_halted_at", "INTEGER NOT NULL DEFAULT 0"),
                ("drawdown_halt_reason", "TEXT NOT NULL DEFAULT ''"),
                ("daily_200_migrated", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_def[0] not in account_columns:
                    db.execute(f"ALTER TABLE account ADD COLUMN {col_def[0]} {col_def[1]}")
            # 每个品种只保留最近一个已处理分钟。检查、双期限写单和推进游标在同一事务中。
            db.execute("""CREATE TABLE IF NOT EXISTS resonance_checkpoint(
                symbol TEXT PRIMARY KEY, slot INTEGER NOT NULL, detail TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS eth10_checkpoint(
                id INTEGER PRIMARY KEY CHECK(id=1), slot INTEGER NOT NULL, detail TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS kit30m_checkpoint(
                symbol TEXT PRIMARY KEY, slot INTEGER NOT NULL, detail TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS extreme_prediction(
                symbol TEXT NOT NULL, horizon_minutes INTEGER NOT NULL, slot INTEGER NOT NULL,
                detail TEXT NOT NULL, PRIMARY KEY(symbol,horizon_minutes)) WITHOUT ROWID""")
            db.execute("""CREATE TABLE IF NOT EXISTS eth10_scores(
                model TEXT NOT NULL, slot INTEGER NOT NULL, score REAL NOT NULL,
                PRIMARY KEY(model,slot)) WITHOUT ROWID""")
            db.execute("""CREATE TABLE IF NOT EXISTS eth10_thresholds(
                model TEXT NOT NULL, day INTEGER NOT NULL, lower REAL, upper REAL,
                history_days INTEGER NOT NULL, history_scores INTEGER NOT NULL,
                PRIMARY KEY(model,day)) WITHOUT ROWID""")
            db.execute("""CREATE TABLE IF NOT EXISTS aqt_prediction(
                symbol TEXT NOT NULL, horizon_minutes INTEGER NOT NULL, slot INTEGER NOT NULL,
                detail TEXT NOT NULL, PRIMARY KEY(symbol,horizon_minutes)) WITHOUT ROWID""")
            db.execute("""CREATE TABLE IF NOT EXISTS guard_prediction(
                symbol TEXT NOT NULL, horizon_minutes INTEGER NOT NULL, slot INTEGER NOT NULL,
                detail TEXT NOT NULL, PRIMARY KEY(symbol,horizon_minutes)) WITHOUT ROWID""")
            db.execute("""CREATE TABLE IF NOT EXISTS aqt_scores(
                model TEXT NOT NULL, slot INTEGER NOT NULL, score REAL NOT NULL,
                PRIMARY KEY(model,slot)) WITHOUT ROWID""")
            new_account = not db.execute("SELECT 1 FROM account WHERE id=1").fetchone()
            if new_account:
                if not password:
                    raise ValueError("Set ARC_INITIAL_PASSWORD to initialize a new ledger.")
                salt = secrets.token_bytes(16)
                db.execute("""INSERT OR IGNORE INTO account
                    (id,username,salt,password_hash,available,default_amount,target_daily,auto_enabled)
                    VALUES (1,'admin',?,?,?,?,?,1)""",
                           (salt,password_hash(password,salt),100_000_000,PAPER_STAKE_CENTS,DEFAULT_TARGET))
            if not db.execute("SELECT 1 FROM strategy_install WHERE id=1").fetchone():
                columns = {r["name"] for r in db.execute("PRAGMA table_info(orders)")}
                for name, kind in (("signal_time", "INTEGER"), ("strategy_id", "TEXT"), ("model_sha256", "TEXT")):
                    if name not in columns:
                        db.execute("ALTER TABLE orders ADD COLUMN " + name + " " + kind)
                # Legacy databases did not record whether a limit of 22 had been explicitly selected.
                db.execute("INSERT INTO strategy_install VALUES (1,?)", ("default" if new_account else "legacy",))
                db.execute("UPDATE account SET next_auto_at=? WHERE auto_enabled=1 AND next_auto_at>0",
                           (next_minute(now_ms()),))
            columns = {r["name"] for r in db.execute("PRAGMA table_info(orders)")}
            for name in ("auto_kind", "signal_json", "entry_price_basis", "exit_price_basis"):
                if name not in columns:
                    db.execute("ALTER TABLE orders ADD COLUMN " + name + " TEXT")
            if "history_deleted_at" not in columns:
                db.execute("ALTER TABLE orders ADD COLUMN history_deleted_at INTEGER")
            db.execute("CREATE INDEX IF NOT EXISTS orders_kind_status ON orders(auto_kind,status,entry_time)")
            if self.guard_only:
                # Dedicated paper deployment. Never take over a legacy order without its pricing worker.
                if db.execute("""SELECT 1 FROM orders WHERE status IN ('pending','open')
                                 AND COALESCE(auto_kind,'') != 'guard_selective' LIMIT 1""").fetchone():
                    raise ValueError("存在旧策略或手动未平仓订单。请保留原服务结算并为精简版使用独立数据卷。")
                legacy = ("factor7", "meeting_mfpi", "resonance", "eth10_selective", "aqt_selective", *KIT30M_KINDS)
                clear = ",".join(f"{k}_enabled=0,{k}_since=0" for k in legacy)
                db.execute(f"UPDATE account SET {clear},modes_configured=1 WHERE id=1")
                # A first switch from the full profile must not inherit an active account.
                if "guard_only_profile" not in account_columns:
                    db.execute("ALTER TABLE account ADD COLUMN guard_only_profile INTEGER NOT NULL DEFAULT 0")
                db.execute("""UPDATE account SET auto_enabled=0,next_auto_at=0,guard_selective_enabled=0,
                              guard_selective_since=0,guard_only_profile=1 WHERE guard_only_profile=0""")
            elif "guard_only_profile" in account_columns:
                db.execute("UPDATE account SET guard_only_profile=0")
            self._install_desktop_feed(db)
            acct_row = db.execute("SELECT available,target_daily,peak_equity,daily_200_migrated FROM account WHERE id=1").fetchone()
            if acct_row:
                cap_row = db.execute("SELECT cap_origin FROM strategy_install WHERE id=1").fetchone()
                cap_origin = cap_row[0] if cap_row else "default"
                if not acct_row["daily_200_migrated"]:
                    if acct_row["target_daily"] == 144 and cap_origin != "configured":
                        db.execute("UPDATE account SET target_daily=?,daily_200_migrated=1 WHERE id=1", (DEFAULT_TARGET,))
                    else:
                        db.execute("UPDATE account SET daily_200_migrated=1 WHERE id=1")
                if acct_row["peak_equity"] <= 0:
                    open_locked = db.execute("SELECT COALESCE(SUM(amount),0) FROM orders WHERE status IN ('pending','open')").fetchone()[0]
                    db.execute("UPDATE account SET peak_equity=? WHERE id=1", (acct_row["available"] + open_locked,))

    @staticmethod
    def _install_desktop_feed(db):
        # Keep one latest revision per order. AUTOINCREMENT never reuses a cursor
        # after a settlement replaces a row. Everything commits with the ledger write.
        db.execute("""CREATE TABLE IF NOT EXISTS desktop_order_revision(
            seq INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL UNIQUE, kind TEXT NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS desktop_kind_seq ON desktop_order_revision(kind,seq)")
        # SQLite 不会更新同名旧触发器。在安装事务里替换定义，之前发出的游标继续有效。
        kinds_sql = ",".join(f"'{kind}'" for kind in DESKTOP_STRATEGIES)
        for event, suffix in (("INSERT", "insert"), ("UPDATE OF auto_kind,status,amount,entry_time,expire_time,"
                              "duration_sec,entry_price,exit_price,entry_quote_time,exit_quote_time,pnl,reason,history_deleted_at", "update")):
            db.execute(f"DROP TRIGGER IF EXISTS desktop_order_{suffix}")
            db.execute(f"""CREATE TRIGGER desktop_order_{suffix}
                AFTER {event} ON orders WHEN NEW.source='auto' AND NEW.auto_kind IN ({kinds_sql})
                BEGIN
                    DELETE FROM desktop_order_revision WHERE order_id=NEW.id;
                    INSERT INTO desktop_order_revision(order_id,kind) VALUES (NEW.id,NEW.auto_kind);
                END""")
        db.execute(f"""INSERT INTO desktop_order_revision(order_id,kind)
            SELECT id,auto_kind FROM orders o WHERE source='auto' AND auto_kind IN ({kinds_sql})
            AND NOT EXISTS(SELECT 1 FROM desktop_order_revision r WHERE r.order_id=o.id)
            ORDER BY created_at,id""")

    def desktop_orders(self, kind, after, limit, duration_sec=None):
        if kind not in DESKTOP_STRATEGIES or not 1 <= limit <= 100:
            raise Problem(400, "策略或分页大小无效")
        if duration_sec is not None and duration_sec not in TERM_PAYOUTS:
            raise Problem(400, "策略订单周期需为 600 或 1800 秒")
        if after is not None and not 0 <= after <= 2**63-1:
            raise Problem(400, "订单游标无效")
        with self.connection(snapshot=True) as db:
            account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            active = bool(account["auto_enabled"] and account["next_auto_at"] and account[kind+"_enabled"])
            select = """SELECT r.seq,o.* FROM desktop_order_revision r JOIN orders o ON o.id=r.order_id
                        WHERE r.kind=? AND o.auto_kind=r.kind AND o.source='auto'"""
            params = [kind]
            if duration_sec is not None:
                select += " AND o.duration_sec=?"
                params.append(duration_sec)
            if after is None:
                rows = list(reversed(db.execute(select+" ORDER BY r.seq DESC LIMIT ?", [*params,limit]).fetchall()))
                more = False
            else:
                rows = db.execute(select+" AND r.seq>? ORDER BY r.seq LIMIT ?", [*params,after,limit+1]).fetchall()
                more = len(rows) > limit
                rows = rows[:limit]
            items = [dict(self.order_dict(r), seq=r["seq"], hidden=r["history_deleted_at"] is not None) for r in rows]
            return {"items":items, "next_cursor":rows[-1]["seq"] if rows else (after or 0),
                    "has_more":more, "enabled":active, "mode":"paper", "snapshot":after is None}

    @contextmanager
    def connection(self, write=False, snapshot=False):
        db = sqlite3.connect(self.filename, timeout=8, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            if write or snapshot:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def login(self, name, password):
        if not isinstance(name,str) or not isinstance(password,str) or len(name)>128 or len(password)>256:
            raise Problem(400, "账号或密码格式无效")
        with self.connection() as db:
            account=db.execute("SELECT username,salt,password_hash FROM account WHERE id=1").fetchone()
        match=hmac.compare_digest(password_hash(password,account["salt"]),account["password_hash"])
        if not match or name!=account["username"]:
            raise Problem(401,"账号或密码错误")
        now=now_ms()
        with self.connection(write=True) as db:
            current=db.execute("SELECT password_hash FROM account WHERE id=1").fetchone()
            if not hmac.compare_digest(current["password_hash"],account["password_hash"]):
                raise Problem(401,"登录信息已变更，请使用新密码")
            next_at = self.automation.next_slot(now) if self.automation else next_minute(now)
            activated = db.execute("UPDATE account SET next_auto_at=? WHERE id=1 AND auto_enabled=1 AND next_auto_at=0",
                                   (next_at,)).rowcount
            if self.automation and activated:
                self.automation.set_activation(db, now)
            return self.new_session(db,now)

    @staticmethod
    def new_session(db, now):
        token=secrets.token_urlsafe(36)
        db.execute("DELETE FROM session WHERE expires_at<=?",(now,))
        db.execute("INSERT INTO session VALUES (?,?)",(token_hash(token),now+SESSION_MS))
        return {"token":token,"expires_at":now+SESSION_MS}

    def change_password(self, token, old_password, new_password):
        if not isinstance(old_password,str) or len(old_password)>256:
            raise Problem(400,"当前密码格式无效")
        if not isinstance(new_password,str) or not 6<=len(new_password)<=128:
            raise Problem(400,"新密码长度需要为 6 至 128 个字符")
        with self.connection() as db:
            account=db.execute("SELECT salt,password_hash FROM account WHERE id=1").fetchone()
        if not hmac.compare_digest(password_hash(old_password,account["salt"]),account["password_hash"]):
            raise Problem(403,"当前密码不正确")
        salt=secrets.token_bytes(16)
        digest=password_hash(new_password,salt)
        now=now_ms()
        with self.connection(write=True) as db:
            active=db.execute("SELECT 1 FROM session WHERE digest=? AND expires_at>?",(token_hash(token),now)).fetchone()
            if not active:
                raise Problem(401,"登录已过期，请重新登录")
            updated=db.execute("UPDATE account SET salt=?,password_hash=? WHERE id=1 AND password_hash=?",
                               (salt,digest,account["password_hash"])).rowcount
            if not updated:
                raise Problem(409,"密码已变更，请重新登录")
            db.execute("DELETE FROM session")
            return self.new_session(db,now)

    def authenticated(self, token):
        if not token or len(token)>160:
            return False
        with self.connection() as db:
            return db.execute("SELECT 1 FROM session WHERE digest=? AND expires_at>?",
                              (token_hash(token),now_ms())).fetchone() is not None

    def logout(self, token):
        with self.connection(write=True) as db:
            db.execute("DELETE FROM session WHERE digest=?",(token_hash(token),))
        return {"ok":True}

    def record_quote(self, symbol, price, tick_at):
        try:
            value=Decimal(str(price))
            stamp=int(tick_at)
        except (InvalidOperation,TypeError,ValueError,OverflowError):
            return
        if symbol not in SYMBOLS or not value.is_finite() or value<=0 or abs(stamp-now_ms())>60000:
            return
        with self.connection(write=True) as db:
            # The first received index quotation for a specified second is immutable.
            db.execute("INSERT OR IGNORE INTO tick(symbol,sec,tick_at,price) VALUES (?,?,?,?)",
                       (symbol,stamp//1000,stamp,str(value)))

    @staticmethod
    def quotes(db, now):
        out={}
        for sym in SYMBOLS:
            q=db.execute("SELECT tick_at,price FROM tick WHERE symbol=? ORDER BY sec DESC LIMIT 1",(sym,)).fetchone()
            out[sym]={"price":float(q["price"]) if q else None,"time":q["tick_at"] if q else None,
                      "online":bool(q and -2000 <= now-q["tick_at"]<=MAX_QUOTE_AGE_MS)}
        return out

    def market_quotes(self, db, now):
        if not self.guard_only:
            return self.quotes(db, now)
        # Guard uses the Binance index at minute boundaries, never outbound HiBT tick data.
        out = {}
        for row in db.execute("SELECT symbol,slot,detail FROM guard_prediction ORDER BY slot DESC"):
            price = json.loads(row["detail"]).get("index_price")
            if type(price) in (int, float) and 0 < price < float("inf"):
                out.setdefault(row["symbol"], {"price":price, "time":row["slot"],
                                               "online":0 <= now - row["slot"] < 2*MINUTE})
        return out

    @staticmethod
    def order_dict(row):
        signal = None
        if row["signal_json"]:
            signal = json.loads(row["signal_json"])
        elif row["signal_time"] is not None:
            signal = {"strategy_id": row["strategy_id"], "model_sha256": row["model_sha256"],
                      "decision_time": row["signal_time"], "bar_time": row["signal_time"] - MINUTE,
                      "market_source": "HiBT U本位 BTC/USDT 指数", "interval": "M1",
                      "direction": row["direction"], "symbol": row["symbol"], "duration_sec": row["duration_sec"],
                      "summary": "BTC 1 分钟指数策略 · 5 分钟到期"}
        kind = row["auto_kind"]
        if row["source"] == "auto" and kind in (None, "ceyi_follow", "app_follow"):
            kind = "legacy_auto"
        return {"id":row["id"],"symbol":row["symbol"],"direction":row["direction"],
                "amount":row["amount"]/100,"duration_sec":row["duration_sec"],"rate":row["payout"]/1000,
                "source":row["source"],"kind":kind or "manual",
                "status":row["status"],"created_at":row["created_at"],
                "entry_time":row["entry_time"],"expire_time":row["expire_time"],
                "entry_price":float(row["entry_price"]) if row["entry_price"] else None,
                "exit_price":float(row["exit_price"]) if row["exit_price"] else None,
                "entry_quote_time":row["entry_quote_time"],"exit_quote_time":row["exit_quote_time"],
                "entry_price_basis":row["entry_price_basis"],"exit_price_basis":row["exit_price_basis"],
                "pnl":row["pnl"]/100 if row["pnl"] is not None else None,"reason":row["reason"],"signal":signal}

    def insert_order(self, db, symbol, direction, amount, duration, client_id, source, now, *, entry_ms=None,
                     forward_spot=False, resonance_open=False, eth10_close=False, aqt_close=False, kit30m_close=False,
                     guard_close=False, auto_kind=None):
        if self.guard_only and auto_kind != "guard_selective":
            raise Problem(403,"精简版仅允许采用 Guard 风控的 AQT 模拟开仓")
        if guard_close or auto_kind == "guard_selective":
            if (not guard_close or auto_kind != "guard_selective" or source != "auto"
                    or any((forward_spot, resonance_open, eth10_close, aqt_close, kit30m_close))
                    or symbol not in SYMBOLS or direction not in ("up", "down") or duration not in TERM_PAYOUTS
                    or entry_ms is None or entry_ms % MINUTE or not entry_ms <= now < entry_ms + MINUTE
                    or client_id != f"guard_selective:{symbol}:{duration}:{entry_ms}"):
                raise ValueError("Guard 仅接受本分钟有效的 AQT 模拟信号")
        if auto_kind is not None and (source != "auto" or auto_kind not in DEFAULT_STRATEGY_CENTS):
            raise Problem(400,"无效的自动策略来源")
        configured = None
        if source == "auto":
            account = db.execute("SELECT strategy_amounts FROM account WHERE id=1").fetchone()
            configured = strategy_stake_cents(account, auto_kind or "regular")
        previous=db.execute("SELECT * FROM orders WHERE client_id=?",(client_id,)).fetchone()
        if previous:
            if previous["status"] == "revoked":
                raise Problem(409,"此请求对应的手动订单已撤销")
            if previous["history_deleted_at"] is not None:
                raise Problem(409,"此请求对应的手动订单已从历史记录删除")
            valid_amounts = {previous["amount"]}
            if source != previous["source"] or (auto_kind and previous["auto_kind"] not in (None,auto_kind)):
                raise Problem(409,"同一请求标识已用于另一笔订单")
            if source == "auto":
                # 策略设置可能在重试前改变；原订单始终按入账本金返回。
                valid_amounts.add(configured)
            if source == previous["source"] == "manual" and amount not in valid_amounts:
                # 旧客户端重试迁移前已入账的请求时，仍需按当初请求的本金识别同一笔订单。
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_stake250_history'").fetchone():
                    prior = db.execute("SELECT original_amount FROM paper_stake250_history WHERE order_id=?",
                                       (previous["id"],)).fetchone()
                    if prior:
                        valid_amounts.add(prior[0])
            if (previous["symbol"],previous["direction"],previous["duration_sec"]) != (symbol,direction,duration) or amount not in valid_amounts:
                raise Problem(409,"同一请求标识已用于另一笔订单")
            return self.order_dict(previous)
        if source == "auto" and amount != configured:
            raise Problem(400,"自动订单本金与对应策略金额不一致")
        if guard_close:
            account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            if not (account["auto_enabled"] and account["next_auto_at"] and account["guard_selective_enabled"]
                    and account["guard_selective_since"] <= entry_ms and not account["drawdown_halted"]):
                raise Problem(409, "AQT 模拟开仓暂停或本分钟信号早于启动时间")
            if self.daily_cap_reached(self.auto_budget(db, account, now)):
                raise Problem(409, "当日模拟开仓已达上限")
            blocked = self.guard_risk(db, entry_ms)["blocked"]
            if blocked:
                raise Problem(409, blocked)
        if source == "manual" and not MIN_MANUAL_CENTS <= amount <= MAX_MANUAL_CENTS:
            raise Problem(400,"手动下单金额须在 5 至 2000 USDT 之间")
        if forward_spot and (source != "auto" or not client_id.startswith("meeting_mfpi:") or
                             entry_ms is None or entry_ms <= now):
            raise ValueError("Forward spot pricing requires a reserved future paper entry")
        if resonance_open and (source != "auto" or not client_id.startswith("resonance:") or
                               duration not in (600,1800) or entry_ms is None or entry_ms % MINUTE or
                               not entry_ms - 2000 <= now < entry_ms + 2000):
            raise ValueError("共振策略仅接受实时分钟开盘")
        if eth10_close and (source != "auto" or symbol not in SYMBOLS or duration not in (600, 1800) or
                            entry_ms is None or entry_ms % MINUTE or client_id != f"eth10_selective:{symbol}:{duration}:{entry_ms}"
                            or not entry_ms <= now < entry_ms+MINUTE):
            raise ValueError("极值策略仅接受本分钟刚完成的 BTC 或 ETH 永续合约收盘价")
        if aqt_close and (source != "auto" or symbol not in SYMBOLS or duration not in (600, 1800) or auto_kind != "aqt_selective"
                          or entry_ms is None or entry_ms % MINUTE or client_id != f"aqt_selective:{symbol}:{duration}:{entry_ms}"
                          or not entry_ms <= now < entry_ms + MINUTE):
            raise ValueError("AQT极值策略仅接受本分钟刚完成的永续合约信号")
        if kit30m_close and (source != "auto" or symbol not in SYMBOLS or duration != 1800 or auto_kind not in KIT30M_KINDS
                             or entry_ms is None or entry_ms % MINUTE or client_id != f"{auto_kind}:{symbol}:{duration}:{entry_ms}"):
            raise ValueError("30m优选策略仅接受整分钟收盘信号")
        if not (forward_spot or resonance_open or eth10_close or aqt_close or kit30m_close or guard_close) and not self.quotes(db,now)[symbol]["online"]:
            raise Problem(503,"指数报价暂未更新，恢复后可开仓")
        changed=db.execute("UPDATE account SET available=available-? WHERE id=1 AND available>=?",(amount,amount)).rowcount
        if not changed:
            raise Problem(409,"可用模拟余额不足")
        uid=uuid4().hex
        entry=now+1000 if entry_ms is None else entry_ms
        db.execute("""INSERT INTO orders
                   (id,client_id,symbol,direction,amount,duration_sec,payout,source,auto_kind,status,created_at,entry_time,expire_time)
                   VALUES (?,?,?,?,?,?,?,?,?,'pending',?,?,?)""",
                   (uid,client_id,symbol,direction,amount,duration,
                    TERM_PAYOUTS.get(duration, 850 if forward_spot else SYMBOLS[symbol]),
                    source,auto_kind,now,entry,entry+duration*1000))
        return self.order_dict(db.execute("SELECT * FROM orders WHERE id=?",(uid,)).fetchone())

    def create_order(self, body, instant=None):
        symbol=body.get("symbol")
        direction=body.get("direction")
        duration=body.get("duration_sec")
        client_id=body.get("client_id")
        if not isinstance(symbol,str) or symbol not in SYMBOLS or direction not in ("up","down"):
            raise Problem(400,"币种或方向无效")
        if type(duration) is not int or duration not in DURATIONS:
            raise Problem(400,"到期期限无效")
        if not isinstance(client_id,str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,100}",client_id):
            raise Problem(400,"请提供唯一请求标识")
        amount=cents(body.get("amount"),100)
        with self.connection(write=True) as db:
            order=self.insert_order(db,symbol,direction,amount,duration,client_id,"manual",instant or now_ms())
        return {"order":order}

    def delete_manual_order(self, order_id, expected_status):
        if not isinstance(order_id, str) or not re.fullmatch(r"[0-9a-f]{32}", order_id):
            raise Problem(400, "订单编号格式无效")
        if expected_status not in ("pending", "open", "win", "loss", "tie", "void"):
            raise Problem(400, "请提供待撤销订单的当前状态")
        with self.connection(write=True) as db:
            order = db.execute("SELECT source,auto_kind,status,amount,pnl FROM orders WHERE id=?",
                               (order_id,)).fetchone()
            if order is None:
                raise Problem(404, "订单不存在")
            if order["source"] != "manual" or order["auto_kind"] is not None:
                raise Problem(409, "仅可撤销手动订单")
            if order["status"] != "revoked":
                if order["status"] != expected_status:
                    raise Problem(409, "订单状态已变更，请刷新后重新确认撤销")
                if order["status"] in ("pending", "open"):
                    balance_delta, pnl_delta = order["amount"], 0
                else:
                    if order["pnl"] is None:
                        raise Problem(409, "缺少已结算盈亏，无法撤销此笔订单")
                    balance_delta = pnl_delta = -order["pnl"]
                available, pnl = db.execute("SELECT available,pnl FROM account WHERE id=1").fetchone()
                if available + balance_delta < 0:
                    raise Problem(409, "可用余额不足以冲回此笔订单的盈利")
                stamp = now_ms()
                db.execute("""INSERT INTO manual_order_reversal
                    (order_id,reversed_at,original_status,available_before,available_after,pnl_before,pnl_after)
                    VALUES (?,?,?,?,?,?,?)""",
                    (order_id,stamp,order["status"],available,available+balance_delta,pnl,pnl+pnl_delta))
                db.execute("UPDATE account SET available=available+?,pnl=pnl+? WHERE id=1",
                           (balance_delta,pnl_delta))
                db.execute("""UPDATE orders SET status='revoked',history_deleted_at=COALESCE(history_deleted_at,?)
                              WHERE id=?""",(stamp,order_id))
            audit = db.execute("""SELECT original_status,available_after-available_before AS balance_delta,
                pnl_after-pnl_before AS pnl_delta FROM manual_order_reversal WHERE order_id=?""",(order_id,)).fetchone()
        return {"ok": True, "id": order_id, "original_status": audit["original_status"],
                "balance_delta": audit["balance_delta"]/100, "pnl_delta": audit["pnl_delta"]/100}

    def settings(self, body):
        kit_switches = {f"{k}_enabled" for k in KIT30M_KINDS}
        allowed={"balance","default_amount","target_daily","auto_enabled","factor7_enabled",
                 "meeting_mfpi_enabled","resonance_enabled","resonance_params","eth10_selective_enabled",
                 "aqt_selective_enabled","guard_selective_enabled","max_drawdown_pct","risk_capital","reset_drawdown_halt","strategy_amounts"} | kit_switches
        if self.guard_only:
            allowed = {"auto_enabled","guard_selective_enabled","target_daily","max_drawdown_pct",
                       "risk_capital","reset_drawdown_halt"}
        if not isinstance(body,dict) or not body or not set(body).issubset(allowed):
            raise Problem(400,"设置字段无效")
        with self.connection(write=True) as db:
            ts=now_ms()
            old=db.execute("SELECT * FROM account WHERE id=1").fetchone()
            change={}
            stakes = configured_strategy_stakes(old)
            overrides = {}
            if "strategy_amounts" in body:
                patch = body["strategy_amounts"]
                if not isinstance(patch,dict) or not patch or "guard_selective" in patch or not set(patch) <= DEFAULT_STRATEGY_CENTS.keys():
                    raise Problem(400,"策略金额字段无效")
                overrides = {key:cents(value,MIN_MANUAL_CENTS,MAX_MANUAL_CENTS) for key,value in patch.items()}
            if "eth10_selective_enabled" in body:
                if type(body["eth10_selective_enabled"]) is not bool:
                    raise Problem(400,"10min/30min极值开关须为布尔值")
                change["eth10_selective_enabled"] = int(body["eth10_selective_enabled"])
            if "aqt_selective_enabled" in body:
                if type(body["aqt_selective_enabled"]) is not bool:
                    raise Problem(400,"AQT重训极值开关须为布尔值")
                change["aqt_selective_enabled"] = int(body["aqt_selective_enabled"])
            if "guard_selective_enabled" in body:
                if type(body["guard_selective_enabled"]) is not bool:
                    raise Problem(400,"AQT 30 分钟模拟策略开关须为布尔值")
                change["guard_selective_enabled"] = int(body["guard_selective_enabled"])
                if change["guard_selective_enabled"]:
                    change["modes_configured"] = 1
            for k_sw in kit_switches:
                if k_sw in body:
                    if type(body[k_sw]) is not bool:
                        raise Problem(400,"30分钟优选策略开关须为布尔值")
                    change[k_sw] = int(body[k_sw])
            if "resonance_enabled" in body:
                if type(body["resonance_enabled"]) is not bool:
                    raise Problem(400,"共振策略开关须为布尔值")
                change["resonance_enabled"] = int(body["resonance_enabled"])
            if "resonance_params" in body:
                patch=body["resonance_params"]
                existing=asdict(paper_resonance_params(old["resonance_params"]))
                if not isinstance(patch,dict) or not patch or not set(patch)<=set(existing):
                    raise Problem(400,"共振策略参数无效")
                if "Lots" in patch:
                    lots = cents(patch["Lots"],MIN_MANUAL_CENTS,MAX_MANUAL_CENTS)
                    if "resonance" in overrides and overrides["resonance"] != lots:
                        raise Problem(400,"共振策略的两项金额设置必须一致")
                    overrides["resonance"] = lots
                    # Lots 作为旧接口的金额别名；只改本金无需重新激活共振指标。
                    patch = {k:v for k,v in patch.items() if k != "Lots"}
                try:
                    params=ResonanceParams(**{**existing,**patch})
                except (TypeError,ValueError,OverflowError) as exc:
                    raise Problem(400,str(exc))
                if params.warmup>500:
                    raise Problem(400,"预热期不能超过 HiBT 每次提供的 500 根分钟线")
                if existing!=asdict(params):
                    change["resonance_params"]=json.dumps({k:v for k,v in asdict(params).items() if k != "Lots"},
                                                         sort_keys=True,separators=(",",":"))
            if any(stakes[key] != value for key,value in overrides.items()):
                change["strategy_amounts"] = json.dumps({**stakes,**overrides},sort_keys=True,separators=(",",":"))
            if "balance" in body:
                value=cents(body["balance"],0,100_000_000_000_00)
                if value != old["available"]:
                    change["available"]=value
                    db.execute("INSERT INTO balance_audit(changed_at,old_available,new_available) VALUES (?,?,?)",
                               (ts,old["available"],value))
            if "default_amount" in body:
                change["default_amount"]=cents(body["default_amount"],MIN_MANUAL_CENTS,MAX_MANUAL_CENTS)
            if "target_daily" in body:
                count=body["target_daily"]
                if type(count) is not int or not 0<=count<=1_000_000_000:
                    raise Problem(400,"每日单量须为大于等于 0 的整数（0 表示无上限）")
                change["target_daily"]=count
                db.execute("UPDATE strategy_install SET cap_origin='configured' WHERE id=1")
            if "max_drawdown_pct" in body:
                raw_dd = body["max_drawdown_pct"]
                if type(raw_dd) not in (int, float) or isinstance(raw_dd, bool):
                    raise Problem(400,"回撤熔断百分比须为 0 至 99.9 的数值（0 表示不启用）")
                dd_val = round(float(raw_dd), 2)
                if not (dd_val == 0.0 or 0.1 <= dd_val <= 99.9):
                    raise Problem(400,"回撤熔断百分比须为 0（不启用）或 0.1% 至 99.9% 之间")
                change["max_drawdown_pct"] = dd_val
            if "risk_capital" in body:
                rc_raw = body["risk_capital"]
                if rc_raw in (0, 0.0, "0"):
                    change["risk_capital"] = 0
                else:
                    change["risk_capital"] = cents(rc_raw, 500, 100_000_000_000_00)
            if "reset_drawdown_halt" in body and type(body["reset_drawdown_halt"]) is not bool:
                raise Problem(400,"解除回撤熔断标志须为布尔值")
            if "auto_enabled" in body:
                enabled=body["auto_enabled"]
                if type(enabled) is not bool:
                    raise Problem(400,"自动开单开关值无效")
                change["auto_enabled"]=int(enabled)
            modes = ("factor7_enabled", "meeting_mfpi_enabled")
            for field in modes:
                if field in body:
                    if type(body[field]) is not bool:
                        raise Problem(400,"策略模式开关值无效")
                    change[field]=int(body[field])
                    change["modes_configured"]=1
            if self.automation and change.get("modes_configured") and not old["modes_configured"]:
                db.execute("""UPDATE automation_decision SET status='paused',checked_at=?
                              WHERE kind='regular' AND status='evaluating'""", (ts,))
            if self.automation and body.get("factor7_enabled") is False:
                db.execute("""UPDATE automation_decision SET status='paused',checked_at=?
                              WHERE kind='factor7' AND status='evaluating'""", (ts,))
            selecting = any(body.get(field) is True for field in modes)
            if selecting and "auto_enabled" not in body:
                change["auto_enabled"]=1
            enabled=change.get("auto_enabled",old["auto_enabled"])
            if not enabled:
                change["next_auto_at"]=0
                db.execute("UPDATE strategy_decisions SET status='paused',checked_at=? WHERE status='evaluating'", (ts,))
                if self.automation:
                    self.automation.pause(db, ts)
            elif not old["auto_enabled"] or (selecting and not old["next_auto_at"]):
                change["next_auto_at"]=self.automation.next_slot(ts) if self.automation else next_minute(ts)
                if self.automation:
                    self.automation.set_activation(db, ts)
            active = bool(enabled and change.get("next_auto_at",old["next_auto_at"]))
            was_active = bool(old["auto_enabled"] and old["next_auto_at"])
            for field, since in (("factor7_enabled","factor7_since"),
                                 ("meeting_mfpi_enabled","meeting_mfpi_since"),
                                 ("resonance_enabled","resonance_since"),("eth10_selective_enabled","eth10_selective_since"),
                                 ("aqt_selective_enabled","aqt_selective_since"),
                                 ("guard_selective_enabled","guard_selective_since"),
                                 *((f"{k}_enabled", f"{k}_since") for k in KIT30M_KINDS)):
                was_on = bool(was_active and old[field])
                now_on = bool(active and change.get(field,old[field]))
                if was_on != now_on or (field=="resonance_enabled" and now_on and "resonance_params" in change):
                    change[since] = ts if now_on else 0
            reset_peak = (
                "available" in change
                or "risk_capital" in change
                or body.get("reset_drawdown_halt") is True
                or (body.get("auto_enabled") is True and old["drawdown_halted"])
                or ("max_drawdown_pct" in change and old["drawdown_halted"])
            )
            if self.guard_only and old["drawdown_halted"] and body.get("reset_drawdown_halt") is not True:
                if body.get("auto_enabled") is True:
                    raise Problem(409,"请先确认解除回撤熔断")
                reset_peak = False
            if reset_peak:
                open_locked = db.execute("SELECT COALESCE(SUM(amount),0) FROM orders WHERE status IN ('pending','open')").fetchone()[0]
                new_avail = change.get("available", old["available"])
                change["peak_equity"] = new_avail + open_locked
                change["drawdown_halted"] = 0
                change["drawdown_halted_at"] = 0
                change["drawdown_halt_reason"] = ""
            if change:
                db.execute("UPDATE account SET "+",".join(k+"=?" for k in change)+" WHERE id=1",list(change.values()))
            if "max_drawdown_pct" in change and not reset_peak:
                self.check_drawdown_breaker(db, ts)
        return self.state()

    def check_drawdown_breaker(self, db, now=None):
        ts = now or now_ms()
        acct = db.execute("SELECT available,peak_equity,risk_capital,max_drawdown_pct,drawdown_halted,auto_enabled FROM account WHERE id=1").fetchone()
        if not acct:
            return False
        locked = db.execute("SELECT COALESCE(SUM(amount),0) FROM orders WHERE status IN ('pending','open')").fetchone()[0]
        equity = int(acct["available"]) + int(locked)
        peak = max(int(acct["peak_equity"] or 0), equity)
        if peak != acct["peak_equity"]:
            db.execute("UPDATE account SET peak_equity=? WHERE id=1", (peak,))
        limit_pct = float(acct["max_drawdown_pct"] or 0.0)
        base_cap = int(acct["risk_capital"] or 0) or peak
        if limit_pct <= 0 or base_cap <= 0 or equity >= peak:
            return bool(acct["drawdown_halted"])
        dd_cents = peak - equity
        dd_pct = dd_cents / base_cap * 100.0
        if dd_pct + 1e-9 >= limit_pct and not acct["drawdown_halted"]:
            base_label = f"风控基准本金 {base_cap/100:.2f} U" if int(acct["risk_capital"] or 0) > 0 else f"净值峰值 {peak/100:.2f} U"
            reason = (
                f"触发风控回撤熔断：较峰值回撤 {dd_cents/100:.2f} U（占{base_label}的 {dd_pct:.2f}%），"
                f"已达设定阈值 {limit_pct:g}%，已自动停止全部策略开单"
            )
            db.execute(
                """UPDATE account SET auto_enabled=0,next_auto_at=0,drawdown_halted=1,
                   drawdown_halted_at=?,drawdown_halt_reason=? WHERE id=1""",
                (ts, reason),
            )
            db.execute("UPDATE strategy_decisions SET status='paused',checked_at=? WHERE status='evaluating'", (ts,))
            if self.automation:
                self.automation.pause(db, ts)
            return True
        return bool(acct["drawdown_halted"])

    def settle(self, db, order, status, profit, quote=None, reason=""):
        basis = quote["basis"] if quote and "basis" in quote.keys() else None
        db.execute("""UPDATE orders SET status=?,pnl=?,exit_price=?,exit_quote_time=?,exit_price_basis=?,reason=? WHERE id=?""",
                   (status,profit,quote["price"] if quote else None,quote["tick_at"] if quote else None,basis,reason,order["id"]))
        db.execute("UPDATE account SET available=available+?,pnl=pnl+? WHERE id=1",
                   (order["amount"]+profit,profit))
        self.check_drawdown_breaker(db)

    def apply_index_quote(self, db, order, quote):
        # 调用者已在写事务中重新读取有效订单，价格和盈亏只提交一次。
        if order["status"] == "pending":
            db.execute("""UPDATE orders SET status='open',entry_price=?,entry_quote_time=?,entry_price_basis=?
                          WHERE id=?""", (quote["price"],quote["tick_at"],quote["basis"],order["id"]))
            return
        entry, exit_price = Decimal(order["entry_price"]), Decimal(quote["price"])
        if exit_price == entry:
            self.settle(db, order, "tie", 0, quote)
        elif (exit_price > entry) == (order["direction"] == "up"):
            profit = (order["amount"]*order["payout"]+500)//1000
            self.settle(db, order, "win", profit, quote)
        else:
            self.settle(db, order, "loss", -order["amount"], quote)

    def advance(self, now=None):
        now=now or now_ms()
        with self.connection(write=True) as db:
            for phase, time_col in (("pending","entry_time"),("open","expire_time")):
                # 仅选有目标秒报价的单，缺价老单不能挤占本次处理的名额。
                due=db.execute(f"""SELECT o.*,t.price AS target_price,t.tick_at AS target_stamp
                                   FROM orders o JOIN tick t ON t.symbol=o.symbol AND t.sec=o.{time_col}/1000
                                   WHERE o.status=? AND {HIBT_GENERIC} AND o.{time_col}<=?
                                   ORDER BY o.{time_col} LIMIT 1000""", (phase,now)).fetchall()
                for order in due:
                    self.apply_index_quote(db, order, {"price":order["target_price"], "tick_at":order["target_stamp"],
                                                       "basis":HIBT_TARGET_SECOND})

    @staticmethod
    def guard_risk(db, now):
        """Read the same risk snapshot for the dashboard and the order transaction."""
        from guard_engine import MAX_DAILY_LOSS, MAX_PER_DAY, PAUSE, block_reason
        local_day_start = ((now + BEIJING_OFFSET) // DAY) * DAY - BEIJING_OFFSET
        rows = db.execute("""SELECT entry_time, expire_time, pnl FROM orders
                             WHERE auto_kind='guard_selective' AND status IN ('win','loss')
                             ORDER BY entry_time DESC LIMIT ?""", (max(3, MAX_PER_DAY),)).fetchall()
        last = [(entry//MINUTE, expiry//MINUTE, pnl) for entry,expiry,pnl in rows]
        active = db.execute("""SELECT 1 FROM orders WHERE auto_kind='guard_selective'
                               AND status IN ('pending','open') LIMIT 1""").fetchone() is not None
        stats = db.execute("""SELECT COUNT(*), COALESCE(SUM(pnl),0) FROM orders
                              WHERE auto_kind='guard_selective' AND status IN ('pending','open','win','loss')
                              AND entry_time>=? AND entry_time<?""", (local_day_start, local_day_start+DAY)).fetchone()
        return {"blocked":block_reason(now//MINUTE, last, active), "today_orders":stats[0],
                "today_pnl":stats[1]/100, "max_daily":MAX_PER_DAY,
                "daily_stop":MAX_DAILY_LOSS/100, "pause_minutes":PAUSE}

    @staticmethod
    def daily_cap_reached(budget):
        cap = int(budget.get("daily_cap") or 0)
        return cap > 0 and int(budget.get("orders_today") or 0) >= cap

    @staticmethod
    def auto_budget(db, account, decision):
        local_day_start = ((decision + BEIJING_OFFSET) // DAY) * DAY - BEIJING_OFFSET
        today = db.execute("""SELECT count(*) FROM orders WHERE source='auto'
                              AND created_at>=? AND created_at<?""",
                           (local_day_start, local_day_start + DAY)).fetchone()[0]
        previous = db.execute("""SELECT created_at,signal_time FROM orders WHERE source='auto'
                                 ORDER BY created_at DESC LIMIT 1""").fetchone()
        configured_cap = int(account["target_daily"])
        halted = bool(account["drawdown_halted"]) if "drawdown_halted" in account.keys() else False
        return {"orders_today": today, "daily_cap": configured_cap,
                "unlimited_daily": configured_cap == 0,
                "drawdown_halted": halted,
                "last_created": previous["created_at"] if previous else None,
                "last_signal_ms": ((previous["signal_time"] or (previous["created_at"] // MINUTE * MINUTE))
                                   if previous else None)}

    def claim_strategy_minute(self):
        """Persist consumption before network I/O. A crashed or late worker cannot replay an entry."""
        with self.connection(write=True) as db:
            now = now_ms()
            decision = now // MINUTE * MINUTE
            account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            if not account["auto_enabled"] or not 0 < account["next_auto_at"] <= decision:
                return None
            db.execute("UPDATE account SET next_auto_at=? WHERE id=1", (decision + MINUTE,))
            db.execute("""UPDATE strategy_decisions SET status='interrupted',checked_at=?
                          WHERE status='evaluating' AND minute<?""", (now, decision))
            budget = self.auto_budget(db, account, decision)
            if now >= decision + ENTRY_WINDOW:
                status = "late"
            elif budget.get("drawdown_halted"):
                status = "drawdown_halt"
            elif self.daily_cap_reached(budget):
                status = "daily_cap"
            elif budget["last_created"] is not None and budget["last_created"] + AUTO_COOLDOWN >= decision + ENTRY_WINDOW:
                status = "cooldown"
            elif account["available"] < strategy_stake_cents(account,"regular"):
                status = "balance"
            else:
                status = "evaluating"
            added = db.execute("INSERT OR IGNORE INTO strategy_decisions(minute,status,checked_at) VALUES(?,?,?)",
                               (decision, status, now)).rowcount
            if not added or status != "evaluating":
                return None
            budget["decision"] = decision
            return budget

    def finish_strategy_minute(self, decision, signal=None, model_sha256=None, skip=None):
        """Record the evaluation and any resulting order together under a single writer lock."""
        with self.connection(write=True) as db:
            now = now_ms()
            evaluation = db.execute("SELECT status FROM strategy_decisions WHERE minute=?", (decision,)).fetchone()
            if not evaluation or evaluation["status"] != "evaluating":
                return None
            account = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            order_id = None
            if not account["auto_enabled"] or not account["next_auto_at"]:
                status = "paused"
            elif not decision <= now < decision + ENTRY_WINDOW:
                status = "late"
            elif skip is not None:
                if skip not in ("missing_bars", "model_unavailable", "interrupted"):
                    raise ValueError("Unexpected strategy skip reason")
                status = skip
            elif not model_sha256 or not re.fullmatch(r"[0-9a-f]{64}", model_sha256):
                status = "model_unavailable"
            else:
                quote = self.quotes(db, now)["BTCUSDT"]
                budget = self.auto_budget(db, account, decision)
                amount = strategy_stake_cents(account,"regular")
                if not quote["online"] or now - quote["time"] > 2500 or quote["time"] < decision - 1000:
                    status = "offline"
                elif signal is None:
                    status = "no_signal"
                elif quote["time"] // 1000 >= (now + 1000) // 1000:
                    status = "clock_skew"
                elif signal not in (("BTCUSDT", "up"), ("BTCUSDT", "down")):
                    status = "model_unavailable"
                elif budget.get("drawdown_halted"):
                    status = "drawdown_halt"
                elif self.daily_cap_reached(budget):
                    status = "daily_cap"
                elif budget["last_created"] is not None and now < budget["last_created"] + AUTO_COOLDOWN:
                    status = "cooldown"
                elif account["available"] < amount:
                    status = "balance"
                else:
                    order = self.insert_order(db, signal[0], signal[1], amount, AUTO_DURATION,
                                              "strategy:" + str(decision), "auto", now, auto_kind="regular")
                    order_id = order["id"]
                    db.execute("UPDATE orders SET signal_time=?,strategy_id=?,model_sha256=? WHERE id=?",
                               (decision, STRATEGY_ID, model_sha256, order_id))
                    status = "order"
            db.execute("UPDATE strategy_decisions SET status=?,checked_at=?,model_sha256=?,order_id=? WHERE minute=?",
                       (status, now, model_sha256, order_id, decision))
            return status

    def earliest_signal_submission(self, last_created):
        with self.connection() as db:
            tick = db.execute("SELECT sec FROM tick WHERE symbol='BTCUSDT' ORDER BY sec DESC LIMIT 1").fetchone()
        # Wait until the target next-second quote is still unknown in local clock time.
        last_quote_second = tick["sec"] * 1000 if tick else 0
        return max(last_quote_second, last_created + AUTO_COOLDOWN if last_created is not None else 0)

    def strategy_history(self, size):
        if self.automation:
            return self.automation.history("regular", size)
        if not 1 <= size <= 100:
            raise Problem(400, "记录条数需要为 1 至 100")
        with self.connection() as db:
            rows = db.execute("SELECT * FROM strategy_decisions ORDER BY minute DESC LIMIT ?", (size,))
            return {"items": [{"decision_time": r["minute"], "bar_time": r["minute"]-MINUTE, "status": r["status"],
                               "message": STRATEGY_MESSAGES[r["status"]], "checked_at": r["checked_at"],
                               "strategy_id": STRATEGY_ID, "model_sha256": r["model_sha256"], "order_id": r["order_id"]}
                              for r in rows]}

    def prune(self):
        now=now_ms()
        with self.connection(write=True) as db:
            db.execute("DELETE FROM tick WHERE sec<?",(now//1000-3*3600,))
            db.execute("DELETE FROM session WHERE expires_at<=?",(now,))
            db.execute("DELETE FROM strategy_decisions WHERE minute<?", (now-14*DAY,))

    def state(self):
        now=now_ms()
        with self.connection(snapshot=True) as db:
            a=db.execute("SELECT * FROM account WHERE id=1").fetchone()
            opened=db.execute("SELECT * FROM orders WHERE status IN ('pending','open') ORDER BY created_at DESC,id DESC").fetchall()
            count=db.execute("""SELECT COUNT(*) FROM orders WHERE status NOT IN ('pending','open')
                                AND history_deleted_at IS NULL""").fetchone()[0]
            locked=sum(r["amount"] for r in opened)
            quotes=self.market_quotes(db,now)
            budget = self.auto_budget(db, a, now)
            origin = db.execute("SELECT cap_origin FROM strategy_install WHERE id=1").fetchone()[0]
            latest = db.execute("SELECT * FROM strategy_decisions ORDER BY minute DESC LIMIT 1").fetchone()
            last_signal = db.execute("""SELECT signal_time FROM orders WHERE source='auto' AND signal_time IS NOT NULL
                                        ORDER BY created_at DESC LIMIT 1""").fetchone()
            strategy = {"id": STRATEGY_ID, "symbol": "BTCUSDT", "duration_sec": AUTO_DURATION,
                        "cooldown_sec": AUTO_COOLDOWN // 1000, "entry_window_ms": ENTRY_WINDOW,
                        "daily_cap": budget["daily_cap"], "configured_daily_cap": a["target_daily"], "cap_origin": origin,
                        "today_orders": budget["orders_today"], "last_decision_time": latest["minute"] if latest else None,
                        "last_status": latest["status"] if latest else None,
                        "last_message": STRATEGY_MESSAGES[latest["status"]] if latest else None,
                        "last_model_sha256": latest["model_sha256"] if latest else None,
                        "last_signal_time": last_signal["signal_time"] if last_signal else None}
            if self.automation:
                strategy = self.automation.strategy_state(db, a, now, budget, origin)
            next_auto = a["next_auto_at"] or None
            if a["modes_configured"]:
                interval = MINUTE if (a["guard_selective_enabled"] or a["meeting_mfpi_enabled"] or a["resonance_enabled"] or a["eth10_selective_enabled"] or a["aqt_selective_enabled"] or any(a[f"{k}_enabled"] for k in KIT30M_KINDS)) else 5*MINUTE if a["factor7_enabled"] else None
                next_auto = ((now//interval+1)*interval
                             if a["auto_enabled"] and interval and next_auto else None)
            latest = {(r["symbol"], r["horizon_minutes"]): json.loads(r["detail"]) for r in
                      db.execute("SELECT symbol,horizon_minutes,detail FROM extreme_prediction")}
            predictions = [latest.get((symbol, minutes), {
                "symbol": symbol, "horizon_minutes": minutes, "slot": None, "status":"research_pending",
                "score": None, "direction": None, "signal": None, "lower": None, "upper": None,
            }) for symbol in ("BTCUSDT","ETHUSDT") for minutes in (10,30)]
            aqt_latest = {(r["symbol"], r["horizon_minutes"]): json.loads(r["detail"]) for r in
                          db.execute("SELECT symbol,horizon_minutes,detail FROM aqt_prediction")}
            aqt_predictions = [aqt_latest.get((symbol, minutes), {
                "symbol": symbol, "horizon_minutes": minutes, "slot": None, "status": "research_pending",
                "score": None, "direction": None, "signal": None, "lower": None, "upper": None,
            }) for symbol in ("BTCUSDT","ETHUSDT") for minutes in (10,30)]
            guard_predictions = [
                dict(json.loads(r["detail"]),symbol=r["symbol"],horizon_minutes=r["horizon_minutes"],slot=r["slot"])
                for r in db.execute("SELECT * FROM guard_prediction ORDER BY slot DESC,symbol,horizon_minutes")]
            if self.guard_only:
                latest_guard = guard_predictions[0] if guard_predictions else {}
                strategy = {"id":"guard_selective", "today_orders":budget["orders_today"],
                            "daily_cap":budget["daily_cap"], "configured_daily_cap":a["target_daily"],
                            "last_decision_time":latest_guard.get("slot"), "last_status":latest_guard.get("status"),
                            "last_message":latest_guard.get("detail")}
            curr_eq = a["available"] + locked
            peak_eq = max(int(a["peak_equity"] or 0), curr_eq)
            risk_cap = int(a["risk_capital"] or 0)
            dd_base = risk_cap if risk_cap > 0 else peak_eq
            curr_dd_pct = ((peak_eq - curr_eq) / dd_base * 100.0) if (dd_base > 0 and curr_eq < peak_eq) else 0.0
            stakes = configured_strategy_stakes(a)
            # Guard has no manual ticket. Keep the full profile's saved manual amount intact.
            default_amount = stakes["guard_selective"] if self.guard_only else a["default_amount"]
            return {"order_sources":ORDER_SOURCES, "strategy_amounts":{k:v/100 for k,v in stakes.items()},
                    "guard_only":self.guard_only,
                    "guard_selective_enabled":bool(a["guard_selective_enabled"]),
                    "guard_selective_active":bool(a["guard_selective_enabled"] and a["auto_enabled"] and a["next_auto_at"]
                                                  and not a["drawdown_halted"]),
                    "guard_predictions":guard_predictions,
                    "guard_risk":self.guard_risk(db, now),
                    "eth10_selective_enabled":bool(a["eth10_selective_enabled"]),
                    "eth10_selective_active":bool(a["eth10_selective_enabled"] and a["auto_enabled"] and a["next_auto_at"]),
                    "aqt_selective_enabled":bool(a["aqt_selective_enabled"]),
                    "aqt_selective_active":bool(a["aqt_selective_enabled"] and a["auto_enabled"] and a["next_auto_at"]),
                    "aqt_predictions":aqt_predictions,
                    "max_drawdown_pct":float(a["max_drawdown_pct"] or 0.0),
                    "risk_capital":risk_cap/100,
                    "peak_equity":peak_eq/100,
                    "current_drawdown_pct":round(curr_dd_pct, 4),
                    "drawdown_halted":bool(a["drawdown_halted"]),
                    "drawdown_halted_at":a["drawdown_halted_at"] or None,
                    "drawdown_halt_reason":a["drawdown_halt_reason"] or "",
                    **{f"{k}_enabled": bool(a[f"{k}_enabled"]) for k in KIT30M_KINDS},
                    **{f"{k}_active": bool(a[f"{k}_enabled"] and a["auto_enabled"] and a["next_auto_at"]) for k in KIT30M_KINDS},
                    "kit30m_last":{row["symbol"]:json.loads(row["detail"]) for row in db.execute("SELECT symbol,detail FROM kit30m_checkpoint")},
                    "extreme_predictions":predictions, "eth10_selective_last":predictions[2],
                    "server_time":now,"balance":a["available"]/100,"locked":locked/100,
                    "equity":(a["available"]+locked)/100,"pnl":a["pnl"]/100,
                    "default_amount":default_amount/100,"auto_enabled":bool(a["auto_enabled"]),
                    "target_daily":a["target_daily"],"next_auto_at":next_auto,**self.mode_state(a),
                    "resonance_enabled":bool(a["resonance_enabled"]),
                    "resonance_active":bool(a["resonance_enabled"] and a["auto_enabled"] and a["next_auto_at"]),
                    "resonance_params":asdict(paper_resonance_params(a["resonance_params"],stakes["resonance"])),
                    "payout_rates":published_payout_rates(),
                    "resonance_last":{row["symbol"]:json.loads(row["detail"]) for row in db.execute("SELECT symbol,detail FROM resonance_checkpoint")},
                    "quotes":quotes,"online":any(q["online"] for q in quotes.values()), "strategy":strategy,
                    "positions":[self.order_dict(r) for r in opened],"history_count":count}

    def order_page(self, status, page, size, start=None, end=None, symbol=None, kind=None):
        if status not in ("open","history") or not 1<=page<=1_000_000 or not 1<=size<=100:
            raise Problem(400,"分页参数无效")
        if any(value is not None and (type(value) is not int or not 0<=value<=253402300799999)
               for value in (start,end)):
            raise Problem(400,"筛选时间必须是有效 Unix 毫秒时间戳")
        if start is not None and end is not None and start>=end:
            raise Problem(400,"开始时间应早于结束时间")
        if symbol is not None and symbol not in SYMBOLS:
            raise Problem(400,"筛选币种无效")
        condition = "IN" if status=="open" else "NOT IN"
        filters = ["status "+condition+" ('pending','open')"]
        if status=="history":
            filters.append("history_deleted_at IS NULL")
        params = []
        if kind in ORDER_SOURCES and kind not in ("legacy_auto", "manual"):
            filters.append("auto_kind=?")
            params.append(kind)
        elif kind=="legacy_auto":
            filters.append("source='auto' AND (auto_kind IS NULL OR auto_kind IN ('app_follow','ceyi_follow'))")
        elif kind=="manual":
            filters.append("auto_kind IS NULL AND source='manual'")
        elif kind is not None:
            raise Problem(400, "订单来源无效")
        for expression,value in (("entry_time>=?",start),("entry_time<?",end),("symbol=?",symbol)):
            if value is not None:
                filters.append(expression)
                params.append(value)
        where = " WHERE "+" AND ".join(filters)
        with self.connection(snapshot=True) as db:
            if status=="history":
                totals=db.execute("""SELECT COUNT(*) count,
                    COUNT(CASE WHEN status='win' THEN 1 END) wins,
                    COUNT(CASE WHEN status='loss' THEN 1 END) losses,
                    COUNT(CASE WHEN status='tie' THEN 1 END) ties,
                    COUNT(CASE WHEN status='void' THEN 1 END) voids,
                    COALESCE(SUM(pnl),0) pnl,COALESCE(SUM(amount),0) total_stake FROM orders"""+where,params).fetchone()
                summary=dict(totals)
                total=summary["count"]
                decisive=summary["wins"]+summary["losses"]
                summary["win_rate"]=summary["wins"]/decisive if decisive else None
                summary["pnl"]/=100
                summary["total_stake"]/=100
            else:
                totals=db.execute("""SELECT COUNT(*) count,
                    COUNT(CASE WHEN direction='up' THEN 1 END) up_count,
                    COUNT(CASE WHEN direction='down' THEN 1 END) down_count,
                    COALESCE(SUM(amount),0) total_stake FROM orders"""+where,params).fetchone()
                summary=dict(totals)
                total=summary["count"]
                summary["total_stake"]/=100
            records=db.execute("SELECT * FROM orders"+where+" ORDER BY entry_time DESC,id DESC LIMIT ? OFFSET ?",
                               params+[size,(page-1)*size]).fetchall()
            result={"items":[self.order_dict(r) for r in records],"total":total,"page":page,"size":size,"summary":summary}
            return result

    def equity_curve(self, max_points=240):
        """Build cumulative settled PnL curves from real simulated orders, overall and per strategy kind."""
        with self.connection(snapshot=True) as db:
            rows = db.execute("""
                SELECT id, source, auto_kind, entry_time, expire_time, pnl
                FROM orders
                WHERE status NOT IN ('pending', 'open') AND history_deleted_at IS NULL
                ORDER BY expire_time ASC, id ASC
            """).fetchall()

        def classify(row):
            ak = row["auto_kind"]
            if ak in ORDER_SOURCES and ak not in ("legacy_auto", "manual"):
                return ak
            if ak is None and row["source"] == "manual":
                return "manual"
            return "legacy_auto"

        grouped = {"all": []}
        for r in rows:
            grouped["all"].append(r)
            k = classify(r)
            grouped.setdefault(k, []).append(r)

        def build_series(series_id, items):
            if not items:
                return {"id": series_id, "orders": 0, "net_u": 0.0, "max_drawdown_u": 0.0, "points": []}
            start_ms = min(int(r["entry_time"]) for r in items)
            raw = [{"time_ms": start_ms, "net_u": 0.0, "drawdown_u": 0.0, "orders": 0}]
            cum = 0
            peak = 0
            max_dd = 0
            settled = 0
            # Aggregate simultaneous settlements so step curve is strictly monotonic in time
            by_ts = {}
            for r in items:
                ts = int(r["expire_time"])
                pnl_c = int(r["pnl"] or 0)
                if ts not in by_ts:
                    by_ts[ts] = [0, 0]
                by_ts[ts][0] += pnl_c
                by_ts[ts][1] += 1
            for ts in sorted(by_ts):
                delta, cnt = by_ts[ts]
                cum += delta
                settled += cnt
                if cum > peak:
                    peak = cum
                dd = peak - cum
                if dd > max_dd:
                    max_dd = dd
                raw.append({
                    "time_ms": ts,
                    "net_u": round(cum / 100.0, 2),
                    "drawdown_u": round(dd / 100.0, 2),
                    "orders": settled,
                })
            # Downsample cleanly if very long while preserving first, peak, trough, and last
            points = raw
            if len(raw) > max_points:
                step = max(1, (len(raw) - 2) // (max_points - 2))
                keep = {0, len(raw) - 1}
                best_idx = max(range(len(raw)), key=lambda i: raw[i]["net_u"])
                worst_idx = min(range(len(raw)), key=lambda i: raw[i]["net_u"])
                keep.add(best_idx)
                keep.add(worst_idx)
                for idx in range(0, len(raw), step):
                    keep.add(idx)
                points = [raw[i] for i in sorted(keep)]
            return {
                "id": series_id,
                "orders": len(items),
                "net_u": round(cum / 100.0, 2),
                "max_drawdown_u": round(max_dd / 100.0, 2),
                "points": points,
            }

        all_series = build_series("all", grouped["all"])
        others = [build_series(k, v) for k, v in grouped.items() if k != "all"]
        others.sort(key=lambda s: (-s["net_u"], -s["orders"], s["id"]))
        series = [all_series, *others]

        non_empty = [s for s in series if s["orders"] > 0]
        if not non_empty:
            best_id = "all"
        else:
            best = max(non_empty, key=lambda s: (s["net_u"], 1 if s["id"] == "all" else 0, s["orders"]))
            best_id = best["id"]

        return {
            "best_id": best_id,
            "total_settled": len(rows),
            "series": series,
        }
