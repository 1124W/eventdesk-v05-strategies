"""Durable per-account order execution: dedup, explicit states, recovery, reconciliation.

State machine (exec_orders.state):

    PLANNED ──► SUBMITTING ──► ACCEPTED ──► SETTLED / CANCELLED
       │            │   └────► REJECTED
       │            └────────► SUBMIT_UNKNOWN ──query──► ACCEPTED / SETTLED / CANCELLED / REJECTED
       │                              │   └── confirmed absent, still valid, attempts left ──► SUBMITTING
       └── expired / no adapter ──►  NOT_PLACED ◄── confirmed absent, expired or attempts used

Each row is claimed (INSERT under UNIQUE(account_key, decision_key)) and moved
to SUBMITTING in committed transactions BEFORE any request leaves this
process. A crash while SUBMITTING therefore leaves evidence that is turned into
SUBMIT_UNKNOWN at the next start, and an unknown order is only ever submitted
again after the exchange has been asked by client order id and has answered
"no such order". Nothing here opens a network connection itself.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Callable, Iterable, Mapping

from legacy_v05.bridge_core import _safe_details

from .adapters import (DuplicateClientOrderId, ExchangeAdapter, ExchangeOrder, OrderRejected,
                       OrderRequest, SubmitUncertain)
from .signals import Account, OrderPlan, Signal, SignalRejected, plan_orders

PLANNED = "PLANNED"
SUBMITTING = "SUBMITTING"
SUBMIT_UNKNOWN = "SUBMIT_UNKNOWN"
ACCEPTED = "ACCEPTED"
REJECTED = "REJECTED"
NOT_PLACED = "NOT_PLACED"
SETTLED = "SETTLED"
CANCELLED = "CANCELLED"

TRANSITIONS: dict[str, frozenset[str]] = {
    PLANNED: frozenset({SUBMITTING, NOT_PLACED}),
    SUBMITTING: frozenset({ACCEPTED, REJECTED, SUBMIT_UNKNOWN}),
    SUBMIT_UNKNOWN: frozenset({SUBMITTING, ACCEPTED, SETTLED, CANCELLED, REJECTED, NOT_PLACED}),
    ACCEPTED: frozenset({SETTLED, CANCELLED}),
    REJECTED: frozenset(), NOT_PLACED: frozenset(), SETTLED: frozenset(), CANCELLED: frozenset(),
}
TERMINAL_STATES = frozenset(state for state, targets in TRANSITIONS.items() if not targets)
ACTIVE_STATES = frozenset(TRANSITIONS) - TERMINAL_STATES
# Exchange vocabulary (execution.adapters.EXCHANGE_STATUSES) to ledger state.
REMOTE_STATE = {"open": ACCEPTED, "settled": SETTLED, "cancelled": CANCELLED, "rejected": REJECTED}
# Mapping to the v0.5 ledger statuses in legacy_v05/bridge_core.py, for readers of both.
LEGACY_STATUS = {SUBMITTING: "submitting", SUBMIT_UNKNOWN: "unknown", ACCEPTED: "submitted",
                 REJECTED: "failed", SETTLED: "submitted", CANCELLED: "failed", NOT_PLACED: "failed"}


class IllegalTransition(RuntimeError):
    pass


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


class OrderExecutor:
    """One executor per ledger file. SQLite claims also protect against a second process."""

    def __init__(self, db_path: str | Path, adapters: Mapping[str, ExchangeAdapter],
                 clock_ms: Callable[[], int] = _now_ms, *, min_remaining_ms: int = 0,
                 not_found_grace_ms: int = 2000, max_submit_attempts: int = 1):
        if type(max_submit_attempts) is not int or max_submit_attempts < 1:
            raise ValueError("max_submit_attempts 必须是正整数。")
        self.adapters = dict(adapters)
        self.clock_ms = clock_ms
        self.min_remaining_ms = min_remaining_ms
        self.not_found_grace_ms = not_found_grace_ms
        # 1 = never resubmit, even after the exchange confirms absence. Raise it
        # only for a venue whose docs guarantee client-order-id uniqueness.
        self.max_submit_attempts = max_submit_attempts
        self._lock = threading.RLock()
        self._recovered = False
        self.db = sqlite3.connect(str(db_path), timeout=15, check_same_thread=False,
                                  isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self._init_schema()
        # Whatever was mid-submit when the previous process stopped may or may
        # not exist on the exchange. Mark it; recover() asks the exchange.
        for row in self.db.execute("SELECT client_order_id FROM exec_orders WHERE state=?",
                                   (SUBMITTING,)).fetchall():
            self._transition(row["client_order_id"], SUBMIT_UNKNOWN, {SUBMITTING},
                             "上次进程在提交期间中断；须先按客户订单号查单，不会直接重发。")

    def _init_schema(self) -> None:
        with self._tx():
            self.db.execute("""CREATE TABLE IF NOT EXISTS exec_orders (
                client_order_id TEXT PRIMARY KEY, account_key TEXT NOT NULL,
                exchange TEXT NOT NULL, account_id TEXT NOT NULL, decision_key TEXT NOT NULL,
                strategy_id TEXT NOT NULL, strategy_version TEXT NOT NULL, symbol TEXT NOT NULL,
                direction TEXT NOT NULL, period_minutes INTEGER NOT NULL,
                decision_ms INTEGER NOT NULL, valid_until_ms INTEGER NOT NULL, amount TEXT NOT NULL,
                state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, exchange_order_id TEXT,
                result TEXT, details TEXT NOT NULL, created_ms INTEGER NOT NULL,
                updated_ms INTEGER NOT NULL, last_submit_ms INTEGER,
                UNIQUE(account_key, decision_key))""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS exec_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, at_ms INTEGER NOT NULL, kind TEXT NOT NULL,
                client_order_id TEXT, account_key TEXT, decision_key TEXT,
                from_state TEXT, to_state TEXT, details TEXT NOT NULL)""")
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_exec_state ON exec_orders(state)")
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_exec_account ON exec_orders(account_key,created_ms)")

    # ---- persistence helpers ---------------------------------------------
    class _Tx:
        def __init__(self, db):
            self.db = db

        def __enter__(self):
            self.db.execute("BEGIN IMMEDIATE")

        def __exit__(self, kind, value, traceback):
            self.db.execute("COMMIT" if kind is None else "ROLLBACK")
            return False

    def _tx(self) -> "OrderExecutor._Tx":
        return OrderExecutor._Tx(self.db)

    def _event(self, kind: str, details: str, *, client_order_id: str | None = None,
               account_key: str | None = None, decision_key: str | None = None,
               from_state: str | None = None, to_state: str | None = None) -> None:
        self.db.execute("""INSERT INTO exec_events (at_ms,kind,client_order_id,account_key,decision_key,
            from_state,to_state,details) VALUES (?,?,?,?,?,?,?,?)""",
                        (self.clock_ms(), kind, client_order_id, account_key, decision_key,
                         from_state, to_state, _safe_details(details)))

    def _row(self, client_order_id: str) -> dict:
        row = self.db.execute("SELECT * FROM exec_orders WHERE client_order_id=?",
                              (client_order_id,)).fetchone()
        if row is None:
            raise KeyError(client_order_id)
        return dict(row)

    def _transition(self, client_order_id: str, to_state: str, expected: Iterable[str],
                    details: str, **fields) -> bool:
        """Compare-and-set: moves the row only if it is still in an expected state."""
        expected = tuple(expected)
        for state in expected:
            if to_state not in TRANSITIONS[state]:
                raise IllegalTransition(f"{state} -> {to_state}")
        now = self.clock_ms()
        with self._tx():
            row = self.db.execute("SELECT state,account_key,decision_key FROM exec_orders WHERE client_order_id=?",
                                  (client_order_id,)).fetchone()
            if row is None or row["state"] not in expected:
                return False
            assignments = ", ".join(f"{name}=?" for name in fields)
            self.db.execute(f"""UPDATE exec_orders SET state=?, details=?, updated_ms=?
                {', ' + assignments if assignments else ''} WHERE client_order_id=?""",
                            (to_state, _safe_details(details), now, *fields.values(), client_order_id))
            self._event("transition", details, client_order_id=client_order_id,
                        account_key=row["account_key"], decision_key=row["decision_key"],
                        from_state=row["state"], to_state=to_state)
        return True

    def _claim(self, plan: OrderPlan) -> bool:
        """Persist the plan. False when this account already holds this decision."""
        signal, account, now = plan.signal, plan.account, self.clock_ms()
        with self._tx():
            cursor = self.db.execute("""INSERT OR IGNORE INTO exec_orders (client_order_id,account_key,
                exchange,account_id,decision_key,strategy_id,strategy_version,symbol,direction,period_minutes,
                decision_ms,valid_until_ms,amount,state,details,created_ms,updated_ms)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                     (plan.client_order_id, account.account_key, account.exchange,
                                      account.account_id, signal.decision_key, signal.strategy_id,
                                      signal.strategy_version, signal.symbol, signal.direction,
                                      signal.period_minutes, signal.decision_ms, signal.valid_until_ms,
                                      format(plan.amount, "f"), PLANNED, "订单计划已持久登记，尚未发送。", now, now))
            claimed = cursor.rowcount == 1
            if claimed:
                self._event("transition", "订单计划已持久登记。", client_order_id=plan.client_order_id,
                            account_key=account.account_key, decision_key=signal.decision_key,
                            to_state=PLANNED)
            else:
                self._event("duplicate_signal", f"同一账户已登记该策略决策（方向 {signal.direction}），不再下单。",
                            client_order_id=plan.client_order_id, account_key=account.account_key,
                            decision_key=signal.decision_key)
        return claimed

    # ---- public API ------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self.db.close()

    def recover(self) -> list[dict]:
        """Run at start, before handle_signal: finish every non-terminal order."""
        with self._lock:
            rows = self.db.execute(f"""SELECT client_order_id,state FROM exec_orders WHERE state IN
                ({','.join('?' * len(ACTIVE_STATES))}) ORDER BY created_ms, client_order_id""",
                                   tuple(ACTIVE_STATES)).fetchall()
            for row in rows:
                if row["state"] == PLANNED:
                    self._submit(row["client_order_id"])
                elif row["state"] == SUBMIT_UNKNOWN:
                    self._resolve(row["client_order_id"])
                elif row["state"] == ACCEPTED:
                    self._refresh(row["client_order_id"])
            self._recovered = True
            return [self._row(row["client_order_id"]) for row in rows]

    def handle_signal(self, signal: Signal, accounts: list[Account]) -> list[dict]:
        """Plan, claim and submit one signal for every account. One account's
        failure never blocks the others. Returns one outcome per account."""
        with self._lock:
            if not self._recovered:
                raise RuntimeError("启动后须先调用 recover() 处理未完成订单。")
            try:
                plans = plan_orders(signal, accounts, self.clock_ms(), self.min_remaining_ms)
            except SignalRejected as exc:
                with self._tx():
                    self._event("signal_rejected", f"{exc.reason}: {exc}", decision_key=signal.decision_key)
                return [{"account_key": account.account_key, "outcome": "signal_rejected",
                         "reason": exc.reason, "details": str(exc)} for account in accounts]
            outcomes = []
            for plan in plans:
                if not self._claim(plan):
                    existing = self.db.execute("""SELECT * FROM exec_orders WHERE account_key=? AND decision_key=?""",
                                               (plan.account.account_key, signal.decision_key)).fetchone()
                    outcomes.append({**dict(existing), "outcome": "duplicate"})
                    continue
                self._submit(plan.client_order_id)
                outcomes.append({**self._row(plan.client_order_id), "outcome": "claimed"})
            return outcomes

    def resolve_unknown(self) -> list[dict]:
        """Periodic: query every SUBMIT_UNKNOWN order by client order id."""
        with self._lock:
            ids = [row[0] for row in self.db.execute(
                "SELECT client_order_id FROM exec_orders WHERE state=? ORDER BY created_ms", (SUBMIT_UNKNOWN,))]
            for client_order_id in ids:
                self._resolve(client_order_id)
            return [self._row(client_order_id) for client_order_id in ids]

    def order(self, client_order_id: str) -> dict:
        with self._lock:
            return self._row(client_order_id)

    def orders(self, state: str | None = None) -> list[dict]:
        with self._lock:
            clause, params = ("WHERE state=?", (state,)) if state else ("", ())
            return [dict(row) for row in self.db.execute(
                f"SELECT * FROM exec_orders {clause} ORDER BY created_ms, client_order_id", params)]

    def events(self, kind: str | None = None) -> list[dict]:
        with self._lock:
            clause, params = ("WHERE kind=?", (kind,)) if kind else ("", ())
            return [dict(row) for row in self.db.execute(f"SELECT * FROM exec_events {clause} ORDER BY id", params)]

    # ---- submit / resolve ------------------------------------------------
    def _submit(self, client_order_id: str) -> None:
        row = self._row(client_order_id)
        if row["state"] not in (PLANNED, SUBMIT_UNKNOWN):
            return
        adapter = self.adapters.get(row["exchange"])
        now = self.clock_ms()
        if adapter is None:
            if row["state"] == PLANNED:
                self._transition(client_order_id, NOT_PLACED, {PLANNED}, "未配置该平台的交易适配器，未发送请求。")
            return
        if now + self.min_remaining_ms >= row["valid_until_ms"]:
            self._transition(client_order_id, NOT_PLACED, {row["state"]}, "发送前信号已过有效期，不下单、不补单。")
            return
        if row["attempts"] >= self.max_submit_attempts:
            self._transition(client_order_id, NOT_PLACED, {row["state"]}, "已用尽提交次数，不再重发。")
            return
        # Persist intent BEFORE the request can leave this process.
        if not self._transition(client_order_id, SUBMITTING, {row["state"]}, "请求前已持久登记；等待平台响应。",
                                attempts=row["attempts"] + 1, last_submit_ms=now):
            return
        request = OrderRequest(row["account_id"], client_order_id, row["symbol"], row["direction"],
                               row["period_minutes"], Decimal(row["amount"]))
        try:
            ack = adapter.submit(request)
        except OrderRejected as exc:
            self._transition(client_order_id, REJECTED, {SUBMITTING, SUBMIT_UNKNOWN}, f"平台拒绝：{exc.code}")
            return
        except DuplicateClientOrderId:
            self._transition(client_order_id, SUBMIT_UNKNOWN, {SUBMITTING},
                             "平台称客户订单号已存在；须查单确认，不会重发。")
            return
        except SubmitUncertain as exc:
            self._transition(client_order_id, SUBMIT_UNKNOWN, {SUBMITTING}, f"提交结果不确定（{exc}）；须先查单。")
            return
        except Exception as exc:  # Any transport error is uncertain, never a rejection.
            self._transition(client_order_id, SUBMIT_UNKNOWN, {SUBMITTING},
                             f"提交结果不确定（{type(exc).__name__}）；须先查单。")
            return
        if not isinstance(ack, ExchangeOrder) or ack.client_order_id != client_order_id:
            self._transition(client_order_id, SUBMIT_UNKNOWN, {SUBMITTING}, "平台回执与客户订单号不符；须查单。")
            return
        self._apply_remote(client_order_id, ack, {SUBMITTING, SUBMIT_UNKNOWN}, "平台已受理。")

    def _apply_remote(self, client_order_id: str, remote: ExchangeOrder, expected: set[str], details: str) -> None:
        target = REMOTE_STATE.get(remote.status)
        if target is None:
            with self._tx():
                self._event("remote_status_unknown", f"平台状态无法识别：{remote.status}",
                            client_order_id=client_order_id)
            return
        row = self._row(client_order_id)
        mismatched = self._field_mismatch(row, remote)
        if mismatched:
            with self._tx():
                self._event("field_mismatch", f"本地与平台字段不一致：{', '.join(mismatched)}",
                            client_order_id=client_order_id, account_key=row["account_key"])
        if row["state"] == target:
            return
        allowed = {state for state in expected if target in TRANSITIONS[state]}
        if allowed:
            self._transition(client_order_id, target, allowed, details,
                             exchange_order_id=remote.exchange_order_id, result=remote.result)

    @staticmethod
    def _field_mismatch(row: dict, remote: ExchangeOrder) -> list[str]:
        pairs = (("symbol", row["symbol"], remote.symbol), ("direction", row["direction"], remote.direction),
                 ("period_minutes", row["period_minutes"], remote.period_minutes),
                 ("amount", Decimal(row["amount"]), Decimal(remote.amount)),
                 ("exchange_order_id", row["exchange_order_id"] or remote.exchange_order_id,
                  remote.exchange_order_id))
        return [name for name, local, other in pairs if local != other]

    def _resolve(self, client_order_id: str) -> None:
        row = self._row(client_order_id)
        if row["state"] != SUBMIT_UNKNOWN:
            return
        adapter = self.adapters.get(row["exchange"])
        if adapter is None:
            return
        try:
            remote = adapter.query_order(row["account_id"], client_order_id)
        except Exception as exc:
            with self._tx():
                self._event("query_failed", f"查单无结论（{type(exc).__name__}）；保持未知，不重发。",
                            client_order_id=client_order_id, account_key=row["account_key"])
            return
        if remote is not None:
            self._apply_remote(client_order_id, remote, {SUBMIT_UNKNOWN}, "查单确认平台已有此单。")
            return
        now = self.clock_ms()
        if now - (row["last_submit_ms"] or 0) < self.not_found_grace_ms:
            with self._tx():
                self._event("not_found_within_grace", "平台暂未查到此单，仍在可见延迟窗口内；稍后再查。",
                            client_order_id=client_order_id, account_key=row["account_key"])
            return
        with self._tx():
            self._event("confirmed_absent", "平台按客户订单号确认无此单。",
                        client_order_id=client_order_id, account_key=row["account_key"])
        # _submit re-checks validity and the attempt budget, then reuses the same client id.
        self._submit(client_order_id)

    def _refresh(self, client_order_id: str) -> None:
        row = self._row(client_order_id)
        adapter = self.adapters.get(row["exchange"])
        if adapter is None:
            return
        try:
            remote = adapter.query_order(row["account_id"], client_order_id)
        except Exception:
            return  # Reconciliation reports persistent failures.
        if remote is not None:
            self._apply_remote(client_order_id, remote, {ACCEPTED}, "查单更新平台状态。")

    # ---- reconciliation --------------------------------------------------
    def reconcile(self, since_ms: int, accounts: Iterable[Account] = ()) -> list[dict]:
        """Compare the ledger with every listed account's exchange orders.

        Safe progressions (ACCEPTED -> SETTLED, SUBMIT_UNKNOWN found) are applied
        and reported with fixed=True. Real mismatches are only reported.
        """
        with self._lock:
            targets = {(row["exchange"], row["account_id"]) for row in self.db.execute(
                "SELECT DISTINCT exchange,account_id FROM exec_orders WHERE created_ms>=?", (since_ms,))}
            targets |= {(account.exchange, account.account_id) for account in accounts}
            issues: list[dict] = []

            def report(kind, account_key, client_order_id, details, fixed=False):
                issues.append({"kind": kind, "account_key": account_key, "client_order_id": client_order_id,
                               "details": details, "fixed": fixed})
                with self._tx():
                    self._event(f"reconcile:{kind}", details, client_order_id=client_order_id,
                                account_key=account_key)

            for exchange, account_id in sorted(targets):
                account_key = f"{exchange}:{account_id}"
                adapter = self.adapters.get(exchange)
                if adapter is None:
                    report("no_adapter", account_key, None, "未配置该平台适配器，无法对账。")
                    continue
                try:
                    remote = {order.client_order_id: order for order in adapter.list_orders(account_id, since_ms)}
                except Exception as exc:
                    report("query_failed", account_key, None, f"拉取平台订单失败（{type(exc).__name__}）；本账户未对账。")
                    continue
                local = [dict(row) for row in self.db.execute(
                    "SELECT * FROM exec_orders WHERE account_key=? AND created_ms>=?", (account_key, since_ms))]
                local_ids = {row["client_order_id"] for row in local}
                for row in local:
                    cid, state, other = row["client_order_id"], row["state"], remote.get(row["client_order_id"])
                    if state == SUBMITTING:
                        continue  # In flight in this process.
                    if state in (PLANNED, NOT_PLACED, REJECTED):
                        if other is not None:
                            report("exchange_has_unplaced_order", account_key, cid,
                                   f"本地为 {state}，平台却有此单（{other.status}）；须人工核对。")
                        continue
                    if state == SUBMIT_UNKNOWN:
                        if other is not None:
                            self._apply_remote(cid, other, {SUBMIT_UNKNOWN}, "对账发现平台已有此单。")
                            report("resolved_unknown", account_key, cid,
                                   f"未知订单已由对账确认：{self._row(cid)['state']}", fixed=True)
                        continue
                    if other is None:
                        report("missing_on_exchange", account_key, cid, f"本地为 {state}，平台列表无此单。")
                        continue
                    mismatched = self._field_mismatch(row, other)
                    if mismatched:
                        report("field_mismatch", account_key, cid, f"字段不一致：{', '.join(mismatched)}")
                    target = REMOTE_STATE.get(other.status)
                    if target == state and (state != SETTLED or row["result"] == other.result):
                        continue
                    if state == ACCEPTED and target in (SETTLED, CANCELLED):
                        self._apply_remote(cid, other, {ACCEPTED}, "对账同步平台结算状态。")
                        report("status_advanced", account_key, cid, f"ACCEPTED -> {target}", fixed=True)
                    else:
                        report("status_mismatch", account_key, cid,
                               f"本地 {state}/{row['result']}，平台 {other.status}/{other.result}；须人工核对。")
                for cid, other in remote.items():
                    if cid not in local_ids:
                        report("unknown_on_exchange", account_key, cid,
                               f"平台有本账本未登记的订单 {other.exchange_order_id}（{other.symbol} {other.direction}）。")
            return issues
