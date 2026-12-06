"""End-to-end execution-layer invariants on the mock exchange. No network, no credentials."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from execution.adapters import ExchangeAdapter, OrderRequest
from execution.executor import (ACCEPTED, CANCELLED, NOT_PLACED, PLANNED, REJECTED, SETTLED, SUBMIT_UNKNOWN,
                                SUBMITTING, IllegalTransition, OrderExecutor)
from execution.mock_exchange import (ACCEPTED_RESPONSE_LOST, CRASH_AFTER_ACCEPT, QUERY_TIMEOUT,
                                     TIMEOUT_NOT_RECEIVED, MockExchange, SimulatedCrash)
from execution.signals import Account, Signal, client_order_id, signal_from_source

NOW_MS = 1_796_097_600_000
MFPI_VERSION = "5c1f2727a53fc140"
F7_VERSION = "btc-regime-factor-mix-30m-v1"


def mfpi_payload(decision_ms=NOW_MS, direction="up", window_ms=15_000, **updates):
    """Shape of MfpiSource.fetch()."""
    payload = {"symbol": "BTCUSDT", "decision_ms": decision_ms, "direction": direction, "reason": "cross_up",
               "up_score": .7, "down_score": .2, "period_minutes": 30, "price_source": "test",
               "strategy_id": "mfpi_l2_30m", "valid_until_ms": decision_ms + window_ms}
    payload.update(updates)
    return payload


def mfpi_signal(**updates):
    return signal_from_source(mfpi_payload(**updates), strategy_version=MFPI_VERSION)


class HookedExchange(ExchangeAdapter):
    """Wraps the mock to run code just before a submit or to alter the receipt."""

    def __init__(self, inner, before_submit=None, ack=None):
        self.inner, self.exchange = inner, inner.exchange
        self.before_submit, self.ack = before_submit, ack

    def submit(self, request):
        hook, self.before_submit = self.before_submit, None
        if hook:
            hook(request)
        order = self.inner.submit(request)
        return self.ack(order) if self.ack else order

    def query_order(self, account_id, client_order_id):
        return self.inner.query_order(account_id, client_order_id)

    def list_orders(self, account_id, since_ms):
        return self.inner.list_orders(account_id, since_ms)


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "exec.sqlite"
        self.now = NOW_MS + 1_000
        self.binance = MockExchange("binance", clock_ms=lambda: self.now)
        self.hibt = MockExchange("hibt", clock_ms=lambda: self.now)
        self.accounts = [Account("binance", "acct-a", "5"), Account("binance", "acct-b", "10"),
                         Account("hibt", "acct-c", "7.5")]
        self.executor = self.start()

    def start(self, **options):
        executor = OrderExecutor(self.path, {"binance": self.binance, "hibt": self.hibt},
                                 clock_ms=lambda: self.now, **options)
        executor.recover()
        return executor

    def restart(self, **options):
        self.executor.close()
        self.executor = OrderExecutor(self.path, {"binance": self.binance, "hibt": self.hibt},
                                      clock_ms=lambda: self.now, **options)
        return self.executor

    def reopen(self, adapters, **options):
        self.executor.close()
        self.executor = OrderExecutor(self.path, adapters, clock_ms=lambda: self.now, **options)
        self.executor.recover()
        return self.executor

    def tearDown(self):
        self.executor.close()
        self.tmp.cleanup()

    def submits(self):
        return len(self.binance.submit_calls) + len(self.hibt.submit_calls)

    # ---- signals and plans ---------------------------------------------
    def test_valid_signal_places_one_order_per_account(self):
        outcomes = self.executor.handle_signal(mfpi_signal(), self.accounts)
        self.assertEqual([o["state"] for o in outcomes], [ACCEPTED] * 3)
        self.assertEqual(self.submits(), 3)
        request = self.binance.submit_calls[0]
        self.assertEqual((request.symbol, request.direction, request.period_minutes, request.amount),
                         ("BTCUSDT", "up", 30, Decimal("5")))
        self.assertEqual(len({o["client_order_id"] for o in outcomes}), 3)

    def test_same_signal_twice_never_places_a_second_order(self):
        self.executor.handle_signal(mfpi_signal(), self.accounts)
        again = self.executor.handle_signal(mfpi_signal(), self.accounts)
        self.assertEqual([o["outcome"] for o in again], ["duplicate"] * 3)
        # A re-read of the same slot that flipped direction is still the same decision.
        flipped = self.executor.handle_signal(mfpi_signal(direction="down"), self.accounts[:1])
        self.assertEqual(flipped[0]["outcome"], "duplicate")
        self.assertEqual(flipped[0]["direction"], "up")
        self.assertEqual(self.submits(), 3)
        self.assertEqual(len(self.executor.events("duplicate_signal")), 4)

    def test_same_signal_after_process_restart_is_still_deduplicated(self):
        self.executor.handle_signal(mfpi_signal(), self.accounts)
        self.restart().recover()
        again = self.executor.handle_signal(mfpi_signal(), self.accounts)
        self.assertEqual([o["outcome"] for o in again], ["duplicate"] * 3)
        self.assertEqual(self.submits(), 3)

    def test_client_order_id_is_deterministic_and_short(self):
        signal = mfpi_signal()
        first = client_order_id("binance:acct-a", signal.decision_key)
        self.assertEqual(first, client_order_id("binance:acct-a", mfpi_signal().decision_key))
        self.assertNotEqual(first, client_order_id("binance:acct-b", signal.decision_key))
        self.assertRegex(first, r"^ed[0-9a-f]{30}$")
        other_version = signal_from_source(mfpi_payload(), strategy_version="other")
        self.assertNotEqual(first, client_order_id("binance:acct-a", other_version.decision_key))

    def test_expired_signal_is_rejected_and_recorded(self):
        self.now = NOW_MS + 15_000
        outcomes = self.executor.handle_signal(mfpi_signal(), self.accounts)
        self.assertEqual({o["reason"] for o in outcomes}, {"expired"})
        self.assertEqual(self.submits(), 0)
        self.assertEqual(self.executor.orders(), [])
        rejected = self.executor.events("signal_rejected")
        self.assertEqual(len(rejected), 1)
        self.assertIn("expired", rejected[0]["details"])

    def test_signal_margin_and_non_orders_are_rejected_with_reasons(self):
        self.restart(min_remaining_ms=10_000).recover()
        self.now = NOW_MS + 6_000
        self.assertEqual(self.executor.handle_signal(mfpi_signal(), self.accounts)[0]["reason"], "expired")
        self.now = NOW_MS + 1_000
        cases = {"no_direction": mfpi_signal(direction=None, reason="no_cross"),
                 "unsupported_period": mfpi_signal(period_minutes=15),
                 "unsupported_symbol": mfpi_signal(symbol="SOLUSDT"),
                 "future": mfpi_signal(decision_ms=NOW_MS + 60_000)}
        for reason, signal in cases.items():
            with self.subTest(reason):
                self.assertEqual(self.executor.handle_signal(signal, self.accounts)[0]["reason"], reason)
        self.assertEqual(self.submits(), 0)

    def test_ten_minute_contracts_are_supported(self):
        signal = mfpi_signal(period_minutes=10)
        outcomes = self.executor.handle_signal(signal, self.accounts[:1])
        self.assertEqual(outcomes[0]["state"], ACCEPTED)
        self.assertEqual(self.binance.submit_calls[0].period_minutes, 10)
        self.assertIn(":10m:", signal.decision_key)
        # The 30-minute decision at the same instant is a different decision.
        self.assertEqual(self.executor.handle_signal(mfpi_signal(), self.accounts[:1])[0]["state"], ACCEPTED)

    def test_seven_factor_payload_maps_with_explicit_strategy(self):
        payload = {"symbol": "BTCUSDT", "decision_ms": NOW_MS, "direction": "down", "reason": "rule_signal",
                   "period_minutes": 30, "valid_until_ms": NOW_MS + 45_000}
        signal = signal_from_source(payload, strategy_id="factor7", strategy_version=F7_VERSION)
        self.assertEqual(signal.decision_key, f"factor7@{F7_VERSION}:BTCUSDT:30m:{NOW_MS}")
        with self.assertRaises(ValueError):
            signal_from_source(payload, strategy_version=F7_VERSION)

    def test_handle_signal_requires_recovery_first(self):
        self.restart()
        with self.assertRaises(RuntimeError):
            self.executor.handle_signal(mfpi_signal(), self.accounts)

    # ---- multi-account isolation ---------------------------------------
    def test_one_account_rejected_while_others_succeed(self):
        self.binance.reject_account("acct-b", "insufficient_balance")
        self.binance.inject(TIMEOUT_NOT_RECEIVED, account_id="acct-a")
        outcomes = {o["account_key"]: o for o in self.executor.handle_signal(mfpi_signal(), self.accounts)}
        self.assertEqual(outcomes["binance:acct-a"]["state"], SUBMIT_UNKNOWN)
        self.assertEqual(outcomes["binance:acct-b"]["state"], REJECTED)
        self.assertIn("insufficient_balance", outcomes["binance:acct-b"]["details"])
        self.assertEqual(outcomes["hibt:acct-c"]["state"], ACCEPTED)
        # A rejection is final: the same signal again does not retry it.
        self.executor.handle_signal(mfpi_signal(), self.accounts)
        self.assertEqual(self.submits(), 3)

    def test_unsupported_exchange_or_missing_adapter_is_isolated(self):
        executor = self.restart()
        executor.adapters.pop("hibt")
        executor.recover()
        outcomes = {o["account_key"]: o["state"] for o in executor.handle_signal(mfpi_signal(), self.accounts)}
        self.assertEqual(outcomes, {"binance:acct-a": ACCEPTED, "binance:acct-b": ACCEPTED,
                                    "hibt:acct-c": NOT_PLACED})
        with self.assertRaises(ValueError):
            executor.handle_signal(mfpi_signal(), [Account("okx", "x", "1")])

    # ---- submit uncertainty --------------------------------------------
    def test_timeout_then_query_finds_order(self):
        self.binance.inject(ACCEPTED_RESPONSE_LOST, account_id="acct-a")
        outcome = self.executor.handle_signal(mfpi_signal(), self.accounts[:1])[0]
        self.assertEqual(outcome["state"], SUBMIT_UNKNOWN)
        self.assertEqual(len(self.binance.orders), 1)
        self.now += 500  # Inside the visibility grace: a hit is still conclusive.
        resolved = self.executor.resolve_unknown()[0]
        self.assertEqual(resolved["state"], ACCEPTED)
        self.assertEqual(resolved["exchange_order_id"], "binance-1")
        self.assertEqual(len(self.binance.submit_calls), 1)
        self.assertEqual(self.binance.query_calls, [("acct-a", outcome["client_order_id"])])

    def test_timeout_then_query_confirms_absent_and_never_resubmits_by_default(self):
        self.binance.inject(TIMEOUT_NOT_RECEIVED)
        cid = self.executor.handle_signal(mfpi_signal(), self.accounts[:1])[0]["client_order_id"]
        self.now += 500
        self.assertEqual(self.executor.resolve_unknown()[0]["state"], SUBMIT_UNKNOWN)
        self.assertEqual(len(self.executor.events("not_found_within_grace")), 1)
        self.now += 2_000
        self.assertEqual(self.executor.resolve_unknown()[0]["state"], NOT_PLACED)
        self.assertEqual(len(self.binance.submit_calls), 1)
        self.assertEqual(self.binance.query_calls, [("acct-a", cid)] * 2)

    def test_confirmed_absent_resubmits_same_client_id_when_allowed_and_valid(self):
        self.restart(max_submit_attempts=2).recover()
        self.binance.inject(TIMEOUT_NOT_RECEIVED)
        cid = self.executor.handle_signal(mfpi_signal(), self.accounts[:1])[0]["client_order_id"]
        self.now += 3_000
        row = self.executor.resolve_unknown()[0]
        self.assertEqual((row["state"], row["attempts"]), (ACCEPTED, 2))
        self.assertEqual([r.client_order_id for r in self.binance.submit_calls], [cid, cid])
        # Query preceded the resubmit.
        kinds = [e["kind"] for e in self.executor.events() if e["client_order_id"] == cid]
        self.assertLess(kinds.index("confirmed_absent"), max(i for i, k in enumerate(kinds) if k == "transition"))

    def test_confirmed_absent_after_expiry_is_not_placed(self):
        self.restart(max_submit_attempts=3).recover()
        self.binance.inject(TIMEOUT_NOT_RECEIVED)
        self.executor.handle_signal(mfpi_signal(), self.accounts[:1])
        self.now = NOW_MS + 20_000
        self.assertEqual(self.executor.resolve_unknown()[0]["state"], NOT_PLACED)
        self.assertEqual(len(self.binance.submit_calls), 1)

    def test_query_failure_keeps_unknown_and_never_resubmits(self):
        self.restart(max_submit_attempts=2).recover()
        self.binance.inject(TIMEOUT_NOT_RECEIVED)
        self.binance.inject(QUERY_TIMEOUT)
        self.executor.handle_signal(mfpi_signal(), self.accounts[:1])
        self.now += 5_000
        self.assertEqual(self.executor.resolve_unknown()[0]["state"], SUBMIT_UNKNOWN)
        self.assertEqual(len(self.executor.events("query_failed")), 1)
        self.assertEqual(len(self.binance.submit_calls), 1)

    def test_duplicate_client_id_from_exchange_is_resolved_by_query_not_rejected(self):
        signal = mfpi_signal()
        cid = client_order_id("binance:acct-a", signal.decision_key)
        self.binance.place_external(OrderRequest("acct-a", cid, "BTCUSDT", "up", 30, Decimal("5")))
        self.assertEqual(self.executor.handle_signal(signal, self.accounts[:1])[0]["state"], SUBMIT_UNKNOWN)
        self.assertEqual(self.executor.resolve_unknown()[0]["state"], ACCEPTED)

    # ---- crash and restart ---------------------------------------------
    def test_crash_after_exchange_accept_recovers_without_resubmitting(self):
        self.binance.inject(CRASH_AFTER_ACCEPT, account_id="acct-b")
        with self.assertRaises(SimulatedCrash):
            self.executor.handle_signal(mfpi_signal(), self.accounts)
        states = {o["account_key"]: o["state"] for o in self.executor.orders()}
        self.assertEqual(states, {"binance:acct-a": ACCEPTED, "binance:acct-b": SUBMITTING})
        # The process died before acct-c was even planned.
        executor = self.restart()
        self.assertEqual(executor.orders(SUBMIT_UNKNOWN)[0]["account_key"], "binance:acct-b")
        executor.recover()
        self.assertEqual(executor.orders(SUBMIT_UNKNOWN), [])
        self.assertEqual({o["account_key"]: o["state"] for o in executor.orders()},
                         {"binance:acct-a": ACCEPTED, "binance:acct-b": ACCEPTED})
        # The source still emits the signal: only the missing account is placed.
        outcomes = {o["account_key"]: o["outcome"] for o in executor.handle_signal(mfpi_signal(), self.accounts)}
        self.assertEqual(outcomes, {"binance:acct-a": "duplicate", "binance:acct-b": "duplicate",
                                    "hibt:acct-c": "claimed"})
        self.assertEqual([r.account_id for r in self.binance.submit_calls], ["acct-a", "acct-b"])
        self.assertEqual(len(self.hibt.submit_calls), 1)

    def test_crash_before_request_left_resubmits_planned_order_only_if_still_valid(self):
        plan_signal = mfpi_signal()
        self.executor._lock.acquire()
        from execution.signals import plan_orders
        plans = plan_orders(plan_signal, self.accounts[:2], self.now)
        for plan in plans:
            self.executor._claim(plan)  # Crash right after the durable claim.
        self.executor._lock.release()
        self.assertEqual({o["state"] for o in self.executor.orders()}, {PLANNED})
        self.now = NOW_MS + 2_000
        self.restart().recover()
        self.assertEqual({o["state"] for o in self.executor.orders()}, {ACCEPTED})
        self.assertEqual(len(self.binance.submit_calls), 2)

    def test_planned_order_found_after_expiry_is_not_placed(self):
        from execution.signals import plan_orders
        self.executor._claim(plan_orders(mfpi_signal(), self.accounts[:1], self.now)[0])
        self.now = NOW_MS + 60_000
        self.restart().recover()
        self.assertEqual(self.executor.orders()[0]["state"], NOT_PLACED)
        self.assertEqual(self.submits(), 0)

    def test_crash_when_exchange_never_received_is_not_placed_after_expiry(self):
        self.binance.inject(TIMEOUT_NOT_RECEIVED)
        self.executor.handle_signal(mfpi_signal(), self.accounts[:1])
        self.now = NOW_MS + 30 * 60_000
        self.restart(max_submit_attempts=2).recover()
        self.assertEqual(self.executor.orders()[0]["state"], NOT_PLACED)
        self.assertEqual(len(self.binance.submit_calls), 1)

    def test_recovery_refreshes_accepted_orders(self):
        cid = self.executor.handle_signal(mfpi_signal(), self.accounts[:1])[0]["client_order_id"]
        self.binance.settle("acct-a", cid, "win")
        self.restart().recover()
        row = self.executor.order(cid)
        self.assertEqual((row["state"], row["result"]), (SETTLED, "win"))

    def test_claims_are_shared_between_two_executors_on_one_ledger(self):
        other = OrderExecutor(self.path, {"binance": self.binance}, clock_ms=lambda: self.now)
        other.recover()
        try:
            self.executor.handle_signal(mfpi_signal(), self.accounts[:1])
            self.assertEqual(other.handle_signal(mfpi_signal(), self.accounts[:1])[0]["outcome"], "duplicate")
        finally:
            other.close()
        self.assertEqual(len(self.binance.submit_calls), 1)

    # ---- reconciliation ------------------------------------------------
    def test_reconcile_reports_and_applies_safe_progressions(self):
        outcomes = {o["account_key"]: o for o in self.executor.handle_signal(mfpi_signal(), self.accounts)}
        a, b, c = (outcomes[k]["client_order_id"] for k in ("binance:acct-a", "binance:acct-b", "hibt:acct-c"))
        self.binance.settle("acct-a", a, "lose")
        self.binance.drop("acct-b", b)
        self.hibt.cancel("acct-c", c)
        stranger = OrderRequest("acct-a", "manual-1", "ETHUSDT", "down", 10, Decimal("3"))
        self.binance.place_external(stranger)
        issues = self.executor.reconcile(since_ms=NOW_MS)
        found = {(i["kind"], i["client_order_id"], i["fixed"]) for i in issues}
        self.assertEqual(found, {("status_advanced", a, True), ("missing_on_exchange", b, False),
                                 ("status_advanced", c, True), ("unknown_on_exchange", "manual-1", False)})
        self.assertEqual(self.executor.order(a)["result"], "lose")
        self.assertEqual(self.executor.order(c)["state"], CANCELLED)
        self.assertEqual(len(self.executor.events("reconcile:missing_on_exchange")), 1)
        # A clean second pass only repeats the open problems.
        again = {i["kind"] for i in self.executor.reconcile(since_ms=NOW_MS)}
        self.assertEqual(again, {"missing_on_exchange", "unknown_on_exchange"})

    def test_reconcile_resolves_unknown_and_flags_conflicts(self):
        self.binance.inject(ACCEPTED_RESPONSE_LOST, account_id="acct-a")
        self.binance.reject_account("acct-b")
        outcomes = {o["account_key"]: o for o in self.executor.handle_signal(mfpi_signal(), self.accounts[:2])}
        a, b = outcomes["binance:acct-a"]["client_order_id"], outcomes["binance:acct-b"]["client_order_id"]
        # acct-b: the venue rejected, but an order with our id shows up later.
        self.binance.rejected_accounts.clear()
        self.binance.place_external(OrderRequest("acct-b", b, "BTCUSDT", "down", 30, Decimal("10")))
        issues = {i["client_order_id"]: i for i in self.executor.reconcile(since_ms=NOW_MS)}
        self.assertEqual(issues[a]["kind"], "resolved_unknown")
        self.assertEqual(self.executor.order(a)["state"], ACCEPTED)
        self.assertEqual(issues[b]["kind"], "exchange_has_unplaced_order")
        self.assertEqual(self.executor.order(b)["state"], REJECTED)

    def test_reconcile_field_and_settlement_mismatches_are_reported_not_fixed(self):
        cid = self.executor.handle_signal(mfpi_signal(), self.accounts[:1])[0]["client_order_id"]
        self.binance.settle("acct-a", cid, "win")
        self.executor.reconcile(since_ms=NOW_MS)
        self.binance.settle("acct-a", cid, "lose")
        order = self.binance.orders[("acct-a", cid)]
        self.binance.orders[("acct-a", cid)] = order.__class__(**{**order.__dict__, "amount": Decimal("50")})
        kinds = {i["kind"] for i in self.executor.reconcile(since_ms=NOW_MS)}
        self.assertEqual(kinds, {"field_mismatch", "status_mismatch"})
        self.assertEqual(self.executor.order(cid)["result"], "win")

    def test_reconcile_list_failure_concludes_nothing(self):
        self.executor.handle_signal(mfpi_signal(), self.accounts[:1])
        self.binance.inject(QUERY_TIMEOUT)
        issues = self.executor.reconcile(since_ms=NOW_MS)
        self.assertEqual([i["kind"] for i in issues], ["query_failed"])

    # ---- PR #1 review regressions: each reproduces one reported defect ----
    def test_second_executor_does_not_misjudge_a_live_submit(self):
        hooked = HookedExchange(self.binance)
        executor = self.reopen({"binance": hooked})
        seen = {}

        def second_instance_starts(request):
            self.now += 5_000  # Past the not-found grace; the first request is still in flight.
            other = OrderExecutor(self.path, {"binance": self.binance}, clock_ms=lambda: self.now)
            try:
                other.recover()
                other.resolve_unknown()
                seen["state"] = other.order(request.client_order_id)["state"]
            finally:
                other.close()

        hooked.before_submit = second_instance_starts
        outcome = executor.handle_signal(mfpi_signal(), self.accounts[:1])[0]
        self.assertEqual(seen["state"], SUBMITTING)
        self.assertEqual(outcome["state"], ACCEPTED)
        self.assertEqual(len(self.binance.orders), 1)
        self.assertEqual(len(self.binance.submit_calls), 1)

    def test_crash_mid_batch_still_places_later_accounts_without_a_repeat_signal(self):
        self.binance.inject(CRASH_AFTER_ACCEPT, account_id="acct-a")
        with self.assertRaises(SimulatedCrash):
            self.executor.handle_signal(mfpi_signal(), self.accounts)
        self.restart().recover()  # The source does not emit this decision again.
        self.assertEqual({o["account_key"]: o["state"] for o in self.executor.orders()},
                         {"binance:acct-a": ACCEPTED, "binance:acct-b": ACCEPTED, "hibt:acct-c": ACCEPTED})
        self.assertEqual(self.submits(), 3)

    def test_receipt_that_does_not_match_the_request_is_not_accepted(self):
        changes = {"amount": {"amount": Decimal("500")}, "direction": {"direction": "down"},
                   "account": {"account_id": "acct-z"}, "symbol": {"symbol": "ETHUSDT"},
                   "period": {"period_minutes": 10}, "no_exchange_id": {"exchange_order_id": ""}}
        for index, (name, change) in enumerate(changes.items()):
            with self.subTest(name):
                hooked = HookedExchange(self.binance, ack=lambda order, change=change: replace(order, **change))
                executor = self.reopen({"binance": hooked})
                outcome = executor.handle_signal(mfpi_signal(decision_ms=NOW_MS - index), self.accounts[:1])[0]
                self.assertEqual(outcome["state"], SUBMIT_UNKNOWN)
                self.assertTrue(any(e["client_order_id"] == outcome["client_order_id"]
                                    for e in executor.events("receipt_mismatch")))
                # The exchange's own record, fetched by client order id, settles it.
                self.assertEqual(executor.resolve_unknown()[0]["state"], ACCEPTED)

    def test_signal_that_expires_before_the_request_leaves_is_not_sent(self):
        original = self.executor._transition

        def slow_durable_write(client_order_id, to_state, *args, **kwargs):
            moved = original(client_order_id, to_state, *args, **kwargs)
            if to_state == SUBMITTING:
                self.now = NOW_MS + 15_000  # e.g. waited for the ledger lock or fsync
            return moved

        self.executor._transition = slow_durable_write
        outcome = self.executor.handle_signal(mfpi_signal(), self.accounts[:1])[0]
        self.assertEqual(self.submits(), 0)
        self.assertEqual(outcome["state"], NOT_PLACED)

    def test_request_carries_the_signal_deadline_and_the_mock_enforces_it(self):
        self.executor.handle_signal(mfpi_signal(), self.accounts[:1])
        self.assertEqual(self.binance.submit_calls[0].expires_at_ms, NOW_MS + 15_000)
        late = OrderRequest("acct-x", "late-1", "BTCUSDT", "up", 30, Decimal("1"), expires_at_ms=self.now)
        from execution.adapters import OrderRejected
        with self.assertRaises(OrderRejected):
            self.binance.submit(late)

    def test_settled_cancelled_or_unrecognised_receipt_never_sticks_in_submitting(self):
        cases = (("settled", "win", SETTLED), ("cancelled", None, CANCELLED), ("weird", None, SUBMIT_UNKNOWN))
        for index, (status, result, expected) in enumerate(cases):
            with self.subTest(status):
                hooked = HookedExchange(self.binance, ack=lambda order, s=status, r=result:
                                        replace(order, status=s, result=r))
                executor = self.reopen({"binance": hooked})
                outcome = executor.handle_signal(mfpi_signal(decision_ms=NOW_MS - index), self.accounts[:1])[0]
                self.assertEqual(outcome["state"], expected)
                self.assertEqual(executor.orders(SUBMITTING), [])

    def test_one_invalid_account_does_not_block_the_batch(self):
        accounts = [Account("binance", "acct-a", "5"), Account("binance", "acct-bad", "-1"),
                    Account("okx", "acct-x", "5"), Account("hibt", "acct-c", "7.5"),
                    Account("binance", "acct-a", "9")]
        outcomes = self.executor.handle_signal(mfpi_signal(), accounts)
        self.assertEqual([(o["account_key"], o.get("state") or o["outcome"]) for o in outcomes],
                         [("binance:acct-a", ACCEPTED), ("binance:acct-bad", "invalid_account"),
                          ("okx:acct-x", "invalid_account"), ("hibt:acct-c", ACCEPTED),
                          ("binance:acct-a", "invalid_account")])
        self.assertEqual(len(self.executor.events("account_rejected")), 3)
        self.assertEqual(self.submits(), 2)

    # ---- state machine -------------------------------------------------
    def test_illegal_transitions_are_refused_and_terminal_states_are_final(self):
        cid = self.executor.handle_signal(mfpi_signal(), self.accounts[:1])[0]["client_order_id"]
        with self.assertRaises(IllegalTransition):
            self.executor._transition(cid, SUBMITTING, {ACCEPTED}, "x")
        with self.assertRaises(IllegalTransition):
            self.executor._transition(cid, ACCEPTED, {REJECTED}, "x")
        # Compare-and-set: wrong expected state changes nothing.
        self.assertFalse(self.executor._transition(cid, NOT_PLACED, {PLANNED}, "x"))
        self.assertEqual(self.executor.order(cid)["state"], ACCEPTED)

    def test_every_transition_is_audited(self):
        self.binance.inject(ACCEPTED_RESPONSE_LOST)
        cid = self.executor.handle_signal(mfpi_signal(), self.accounts[:1])[0]["client_order_id"]
        self.executor.resolve_unknown()
        path = [(e["from_state"], e["to_state"]) for e in self.executor.events("transition")
                if e["client_order_id"] == cid]
        self.assertEqual(path, [(None, PLANNED), (PLANNED, SUBMITTING), (SUBMITTING, SUBMIT_UNKNOWN),
                                (SUBMIT_UNKNOWN, ACCEPTED)])

    def test_ledger_is_separate_from_v05_ledger_tables(self):
        self.executor.handle_signal(mfpi_signal(), self.accounts[:1])
        with closing(sqlite3.connect(self.path)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"exec_orders", "exec_events"} <= tables)
        self.assertNotIn("ledger", tables)


if __name__ == "__main__":
    unittest.main()
