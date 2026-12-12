import http.client
import json
import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlencode

from ledger import Ledger, now_ms
from server import PaperHTTP


class DesktopOrdersTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = str(Path(directory.name) / "paper.sqlite")
        self.password = secrets.token_urlsafe(24)
        self.ledger = Ledger(self.database, self.password)
        self.paper = PaperHTTP(("127.0.0.1", 0), self.ledger)
        thread = threading.Thread(target=self.paper.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.paper.server_close)
        self.addCleanup(self.paper.shutdown)
        self.address = self.paper.server_address
        self.prefix = ""
        self.token = None

    def api(self, method, path, expected, body=None):
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        connection = http.client.HTTPConnection(*self.address, timeout=5)
        try:
            connection.request(method, self.prefix + path, json.dumps(body) if body else None, headers)
            response = connection.getresponse()
            data = json.loads(response.read())
            self.assertEqual(response.status, expected, (method, path, data.get("error")))
            return data
        finally:
            connection.close()

    def login(self):
        data = self.api("POST", "/api/login", 200, {"username": "admin", "password": self.password})
        self.token = data["token"]

    def feed(self, kind, **params):
        return self.api("GET", "/api/strategy-orders?" + urlencode({"kind": kind, **params}), 200)

    def add_order(self, label, kind=None, source="auto", duration=1800):
        now = now_ms()
        self.ledger.record_quote("BTCUSDT", "100", now)
        with self.ledger.connection(write=True) as db:
            order = self.ledger.insert_order(db, "BTCUSDT", "up", 25000, duration, label, source, now)
            if kind:
                db.execute("UPDATE orders SET auto_kind=? WHERE id=?", (kind, order["id"]))
        return order["id"]

    def test_auth_validation_and_strategy_switches(self):
        path = "/api/strategy-orders?kind=factor7"
        self.api("GET", path, 401)
        self.token = "missing-session"
        self.api("GET", path, 401)
        self.api("POST", "/api/login", 401, {"username": "admin", "password": "deliberately-invalid"})
        self.login()
        for query in ("", "kind=app_follow", "kind=factor7&after=-1",
                      "kind=factor7&after=9223372036854775808", "kind=factor7&limit=101",
                      "kind=factor7&limit=0", "kind=factor7&limit=bad", "kind=meeting_mfpi&extra=x",
                      "kind=factor7&kind=meeting_mfpi", "kind=eth10_selective&duration_sec=60",
                      "kind=meeting_mfpi&duration_sec=", "kind=meeting_mfpi&duration_sec=x",
                      "kind=eth10_selective&duration_sec=600&duration_sec=1800"):
            with self.subTest(query=query):
                self.api("GET", "/api/strategy-orders?" + query, 400)
        self.ledger.settings({"factor7_enabled": True, "meeting_mfpi_enabled": False})
        self.assertTrue(self.feed("factor7")["enabled"])
        self.assertFalse(self.feed("meeting_mfpi")["enabled"])
        self.ledger.settings({"eth10_selective_enabled": True})
        self.assertTrue(self.feed("eth10_selective", duration_sec=1800)["enabled"])
        self.ledger.settings({"auto_enabled": False})
        self.assertFalse(self.feed("factor7")["enabled"])
        self.assertFalse(self.feed("eth10_selective")["enabled"])
        self.api("POST", "/api/logout", 200)
        self.api("GET", path, 401)

    def test_historical_backfill_paging_and_strategy_isolation(self):
        # Simulate the old schema immediately before installation of the cursor feed.
        with self.ledger.connection(write=True) as db:
            db.execute("DROP TRIGGER desktop_order_insert")
            db.execute("DROP TRIGGER desktop_order_update")
            db.execute("DROP TABLE desktop_order_revision")
        expected = [self.add_order("factor-" + str(i), "factor7") for i in range(5)]
        meeting = self.add_order("meeting", "meeting_mfpi")
        self.add_order("manual", source="manual")
        self.add_order("unclassified")
        self.add_order("apk", "app_follow")
        self.paper.ledger = self.ledger = Ledger(self.database, self.password)
        self.login()
        first = self.feed("factor7", after=0, limit=2)
        second = self.feed("factor7", after=first["next_cursor"], limit=2)
        third = self.feed("factor7", after=second["next_cursor"], limit=2)
        self.assertEqual([p["has_more"] for p in (first, second, third)], [True, True, False])
        items = first["items"] + second["items"] + third["items"]
        self.assertCountEqual([row["id"] for row in items], expected)
        self.assertTrue(all(row["kind"] == "factor7" for row in items))
        self.assertEqual([row["seq"] for row in items], sorted({row["seq"] for row in items}))
        snapshot = self.feed("factor7", limit=2)
        self.assertEqual(snapshot["items"], items[-2:])
        self.assertEqual(snapshot["next_cursor"], third["next_cursor"])
        self.assertFalse(snapshot["has_more"])
        self.assertEqual([row["id"] for row in self.feed("meeting_mfpi")["items"]], [meeting])
        self.paper.ledger = self.ledger = Ledger(self.database, self.password)
        quiet = self.feed("factor7", after=third["next_cursor"])
        self.assertEqual((quiet["items"], quiet["next_cursor"]), ([], third["next_cursor"]))

    def test_upgrade_preserves_cursors_and_tracks_extreme_orders_by_duration(self):
        self.login()
        self.add_order("meeting-30", "meeting_mfpi")
        existing = self.feed("meeting_mfpi", duration_sec=1800)
        # 还原已有生产数据库的触发器范围，保留旧修订表和之前发出的游标。
        with self.ledger.connection(write=True) as db:
            for suffix, event in (("insert", "INSERT"), ("update", "UPDATE")):
                name = "desktop_order_" + suffix
                db.execute("DROP TRIGGER " + name)
                db.execute(f"""CREATE TRIGGER {name} AFTER {event} ON orders
                    WHEN NEW.source='auto' AND NEW.auto_kind IN ('meeting_mfpi','factor7')
                    BEGIN
                        DELETE FROM desktop_order_revision WHERE order_id=NEW.id;
                        INSERT INTO desktop_order_revision(order_id,kind) VALUES (NEW.id,NEW.auto_kind);
                    END""")
        short = self.add_order("extreme-10", "eth10_selective", duration=600)
        long = self.add_order("extreme-30", "eth10_selective")
        self.assertEqual(self.feed("eth10_selective")["items"], [])
        self.paper.ledger = self.ledger = Ledger(self.database, self.password)
        self.assertEqual(self.feed("meeting_mfpi", duration_sec=1800), existing)
        self.assertCountEqual([r["id"] for r in self.feed("eth10_selective")["items"]], [short,long])
        snapshot = self.feed("eth10_selective", duration_sec=1800, limit=1)
        self.assertTrue(snapshot["snapshot"])
        self.assertEqual([r["id"] for r in snapshot["items"]], [long])
        new_short = self.add_order("extreme-next-10", "eth10_selective", duration=600)
        silent = self.feed("eth10_selective", duration_sec=1800, limit=1, after=snapshot["next_cursor"])
        self.assertFalse(silent["snapshot"])
        self.assertEqual((silent["items"], silent["has_more"], silent["next_cursor"]), ([],False,snapshot["next_cursor"]))
        new_long = self.add_order("extreme-next-30", "eth10_selective")
        with self.ledger.connection(write=True) as db:
            order = db.execute("SELECT * FROM orders WHERE id=?", (long,)).fetchone()
            self.ledger.settle(db, order, "win", 21250, {"price": "101", "tick_at": order["expire_time"]})
        delta = self.feed("eth10_selective", duration_sec=1800, limit=1, after=silent["next_cursor"])
        self.assertTrue(delta["has_more"])
        self.assertEqual([r["id"] for r in delta["items"]], [new_long])
        end = self.feed("eth10_selective", duration_sec=1800, limit=1, after=delta["next_cursor"])
        self.assertFalse(end["has_more"])
        self.assertEqual([(r["id"], r["status"]) for r in end["items"]], [(long,"win")])
        self.assertEqual([r["id"] for r in self.feed("eth10_selective", duration_sec=600)["items"]], [short,new_short])
        with self.ledger.connection(write=True) as db:
            db.execute("UPDATE orders SET history_deleted_at=? WHERE id=?", (now_ms(), long))
        hidden = self.feed("eth10_selective", duration_sec=1800, after=end["next_cursor"])
        self.assertEqual([(r["id"], r["hidden"]) for r in hidden["items"]], [(long,True)])
        self.paper.ledger = self.ledger = Ledger(self.database, self.password)
        self.assertEqual(self.feed("eth10_selective", duration_sec=1800, after=hidden["next_cursor"])["items"], [])

    def test_classification_settlement_and_reconnect(self):
        self.login()
        order_id = self.add_order("late-classification")
        self.assertEqual(self.feed("meeting_mfpi")["items"], [])
        with self.ledger.connection(write=True) as db:
            db.execute("UPDATE orders SET auto_kind='meeting_mfpi' WHERE id=?", (order_id,))
        first = self.feed("meeting_mfpi", after=0)
        self.assertEqual([(o["id"], o["status"]) for o in first["items"]], [(order_id, "pending")])
        self.assertEqual(self.feed("factor7")["items"], [])
        cursor = first["next_cursor"]
        with self.ledger.connection(write=True) as db:
            db.execute("UPDATE orders SET status='open',entry_price='100' WHERE id=?", (order_id,))
            order = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
            self.ledger.settle(db, order, "win", 21250, {"price": "101", "tick_at": order["expire_time"]})
        self.login()
        update = self.feed("meeting_mfpi", after=cursor)
        self.assertGreater(update["next_cursor"], cursor)
        self.assertEqual([(o["id"], o["status"], o["pnl"]) for o in update["items"]], [(order_id, "win", 212.5)])
        self.assertEqual(self.feed("meeting_mfpi", after=cursor)["items"], update["items"])
        self.assertEqual(self.feed("meeting_mfpi", after=update["next_cursor"])["items"], [])
        self.assertEqual([o["id"] for o in self.feed("meeting_mfpi")["items"]], [order_id])


if __name__ == "__main__":
    unittest.main()
