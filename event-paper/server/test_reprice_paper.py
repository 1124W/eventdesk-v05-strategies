import json
from pathlib import Path
import runpy
import tempfile
import unittest

from ledger import Ledger, Problem, now_ms


run = runpy.run_path(str(Path(__file__).resolve().parents[1] / "windows" / "reprice_paper.py"))["run"]


class PaperRepriceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "paper.sqlite"
        self.ledger = Ledger(str(self.path), "unit-test")

    def seed(self):
        fixtures = [
            ("win10","resonance",600,100,800,"win",80),
            ("loss30","resonance",1800,100,850,"loss",-100),
            ("holding","resonance",1800,100,850,"open",None),
            ("future","resonance",600,100,800,"pending",None),
            ("tie","factor7",1800,1000,853,"tie",0),
            ("void","regular",1800,1000,853,"void",0),
            ("hidden",None,600,1000,853,"win",853),
            ("reversed",None,1800,1000,853,"revoked",853),
            ("legacy",None,60,1000,853,"win",853),
        ]
        with self.ledger.connection(write=True) as db:
            # 这些测试代表可配置策略本金发布之前的真实 v1 迁移入口。
            db.execute("ALTER TABLE account DROP COLUMN strategy_amounts")
            for key,kind,duration,amount,rate,status,pnl in fixtures:
                signal = '{"params":{"Lots":1,"MaLong":42}}' if kind == "resonance" else None
                db.execute("""INSERT INTO orders(id,client_id,symbol,direction,source,created_at,entry_time,
                    expire_time,auto_kind,duration_sec,amount,payout,status,pnl,signal_json,history_deleted_at)
                    VALUES(?,?,'BTCUSDT','up',?,0,0,1000,?,?,?,?,?,?,?,?)""",
                    (key,key,"auto" if kind else "manual",kind,duration,amount,rate,status,pnl,signal,
                     1001 if key in ("hidden","reversed") else None))
            db.execute("INSERT INTO manual_order_reversal VALUES('reversed',1001,'win',3000,2147,1000,147)")
            db.execute("""UPDATE account SET available=10000,pnl=1686,resonance_params='{"Lots":1,"MaLong":42}'""")

    def test_change_only_accounting_values_and_idempotence(self):
        self.seed()
        with self.ledger.connection(write=True) as db:
            db.execute("UPDATE account SET available=100000,default_amount=1600")
        preview = run(self.path, "preview")
        self.assertFalse(preview["applied"])
        self.assertEqual(preview["changed_orders"], 9)
        self.assertEqual(run(self.path, "verify")["changed_orders"], 9)
        applied = run(self.path, "apply")
        self.assertEqual((applied["pnl_delta_cents"],applied["locked_delta_cents"]), (34639,49800))
        self.assertEqual(applied["after_cents"],
                         dict(available=84839,locked=50000,equity=134839,pnl=36325,order_pnl=36325,orders=9))
        self.assertFalse(run(self.path, "apply")["applied"])
        self.assertEqual(run(self.path, "verify")["changed_orders"], 0)
        with self.ledger.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM paper_reprice_audit").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT available_after FROM manual_order_reversal").fetchone()[0], 2147)
            self.assertEqual(tuple(db.execute("SELECT payout,pnl,status FROM orders WHERE id='reversed'").fetchone()),
                             (850,21250,"revoked"))
            self.assertEqual(tuple(db.execute("SELECT payout,pnl FROM orders WHERE id='legacy'").fetchone()), (853,21325))
            for row in db.execute("SELECT amount,signal_json FROM orders WHERE auto_kind='resonance'"):
                self.assertEqual((row[0],json.loads(row[1])["params"]), (25000,{"Lots":250,"MaLong":42}))
            self.assertEqual(json.loads(db.execute("SELECT resonance_params FROM account").fetchone()[0]),
                             {"Lots":250,"MaLong":42})

    def test_absolute_reset_does_not_reprice_previous_cash(self):
        self.seed()
        with self.ledger.connection(write=True) as db:
            db.execute("INSERT INTO balance_audit(changed_at,old_available,new_available) VALUES(1002,7200,10000)")
        result = run(self.path, "apply")
        self.assertEqual(result["after_cents"],
                         dict(available=10000,locked=50000,equity=60000,pnl=36325,order_pnl=36325,orders=9))
        with self.ledger.connection() as db:
            self.assertEqual(db.execute("SELECT new_available FROM balance_audit").fetchone()[0], 10000)

    def test_reset_between_entry_and_expiry_and_before_reversal(self):
        self.seed()
        with self.ledger.connection(write=True) as db:
            db.execute("INSERT INTO balance_audit(changed_at,old_available,new_available) VALUES(1002,7200,10000)")
            db.execute("UPDATE orders SET expire_time=1100 WHERE id='win10'")
            db.execute("UPDATE orders SET created_at=1100 WHERE id='holding'")
            db.execute("UPDATE manual_order_reversal SET reversed_at=1300 WHERE order_id='reversed'")
            # 重设之后旧胜单到账 180 分，持仓冻结 100 分，已结算手动单反冲 853 分。
            db.execute("UPDATE account SET available=9227")
        result = run(self.path, "apply")
        self.assertEqual(result["available_delta_cents"], (45000 - 180) - (25000 - 100) - (21250 - 853))
        self.assertEqual(result["after_cents"]["available"], 8750)
        self.assertEqual(result["pnl_delta_cents"], 34639)

    def test_cash_reconciliation_detects_delayed_settlement(self):
        self.seed()
        with self.ledger.connection(write=True) as db:
            db.execute("DELETE FROM orders WHERE id!='win10'")
            db.execute("INSERT INTO balance_audit(changed_at,old_available,new_available) VALUES(1002,7200,10000)")
            db.execute("UPDATE account SET available=10180,pnl=80")
        result = run(self.path, "apply")
        self.assertEqual(result["after_cents"]["available"], 55000)
        self.assertEqual(result["after_cents"]["pnl"], 20000)

    def test_conflicting_legacy_cash_is_rejected_atomically(self):
        self.seed()
        with self.ledger.connection(write=True) as db:
            db.execute("INSERT INTO balance_audit(changed_at,old_available,new_available) VALUES(1002,7200,10000)")
            db.execute("UPDATE account SET available=10001")
        with self.assertRaisesRegex(ValueError, "结算时间"):
            run(self.path, "apply")
        with self.ledger.connection() as db:
            self.assertEqual(tuple(db.execute("SELECT amount,payout,pnl FROM orders WHERE id='win10'").fetchone()),
                             (100,800,80))

    def test_replay_uses_batch_posting_date(self):
        self.seed()
        with self.ledger.connection(write=True) as db:
            db.execute("DELETE FROM orders WHERE id!='hidden'")
            db.execute("""UPDATE orders SET auto_kind='factor7_replay',signal_json='{"batch_id":"A"}'""")
            db.execute("CREATE TABLE historical_replay_receipt(batch_id TEXT PRIMARY KEY,applied_ms INTEGER)")
            db.execute("INSERT INTO historical_replay_receipt VALUES('A',1010)")
            db.execute("INSERT INTO balance_audit(changed_at,old_available,new_available) VALUES(1002,7200,10000)")
            db.execute("UPDATE account SET available=10853,pnl=853")
        self.assertEqual(run(self.path, "apply")["after_cents"]["available"], 30000)

    def test_insufficient_funds_roll_back(self):
        self.seed()
        with self.ledger.connection(write=True) as db:
            db.execute("UPDATE account SET available=1")
        with self.assertRaises(ValueError):
            run(self.path,"apply")
        self.assertEqual(run(self.path,"verify")["changed_orders"],9)
        with self.ledger.connection() as db:
            self.assertEqual(db.execute("SELECT available FROM account").fetchone()[0],1)

    def test_old_request_retries_and_future_manual_principal(self):
        stamp = now_ms()
        self.ledger.record_quote("BTCUSDT", "100", stamp)
        def manual(key, amount):
            return self.ledger.create_order(dict(symbol="BTCUSDT", direction="up", duration_sec=600,
                                                 client_id=key, amount=amount), instant=stamp)["order"]
        old = manual("old-manual-order", 20)
        with self.ledger.connection(write=True) as db:
            db.execute("ALTER TABLE account DROP COLUMN strategy_amounts")
        run(self.path, "apply")
        self.ledger = Ledger(str(self.path),"unused")
        replay = manual("old-manual-order", 20)
        self.assertEqual((replay["id"], replay["amount"]), (old["id"], 250))
        with self.assertRaises(Problem):
            manual("old-manual-order", 19)
        for key, amount in (("manual-min", 5), ("manual-max", 2000), ("manual-cents", 5.01)):
            self.assertEqual(manual(key, amount)["amount"], amount)
        for amount in (4.99, 2000.01, 5.001):
            with self.assertRaises(Problem):
                manual("outside-range", amount)
            with self.assertRaises(Problem):
                self.ledger.settings({"default_amount": amount})
        self.ledger.settings({"default_amount": 305.01})
        self.assertFalse(run(self.path, "apply")["applied"])
        self.assertEqual(run(self.path, "verify")["changed_orders"], 0)
        self.assertEqual(self.ledger.state()["default_amount"], 305.01)
        with self.ledger.connection() as db:
            self.assertEqual(dict(db.execute("SELECT client_id,amount FROM orders")),
                             {"old-manual-order":25000, "manual-min":500, "manual-max":200000, "manual-cents":501})

    def check_variable_orders_preserved(self):
        self.ledger.settings({"strategy_amounts":{"resonance":35.67},
                              "resonance_params":{"MaLong":80}, "default_amount":19.99})
        slot = now_ms() // 60000 * 60000
        with self.ledger.connection(write=True) as db:
            extreme = self.ledger.insert_order(db,"BTCUSDT","up",2000,600,
                        f"eth10_selective:BTCUSDT:600:{slot}","auto",slot+2,
                        eth10_close=True,entry_ms=slot,auto_kind="eth10_selective")
            db.execute("UPDATE orders SET status='open',entry_price='100',entry_quote_time=? WHERE id=?",
                       (slot,extreme["id"]))
            row = db.execute("SELECT * FROM orders WHERE id=?",(extreme["id"],)).fetchone()
            self.ledger.settle(db,row,"win",1600,{"price":"101","tick_at":slot+600000})
            resonance = self.ledger.insert_order(db,"ETHUSDT","down",3567,1800,
                        f"resonance:ETHUSDT:1800:{slot}","auto",slot+2,
                        resonance_open=True,entry_ms=slot,auto_kind="resonance")
            db.execute("""UPDATE orders SET status='open',entry_price='200',entry_quote_time=?,
                        signal_json='{"params":{"Lots":35.67,"MaLong":80}}' WHERE id=?""",
                       (slot,resonance["id"]))
        with self.ledger.connection() as db:
            previous = list(db.iterdump())
        for mode in ("preview","verify","apply","apply"):
            report=run(self.path,mode)
            self.assertEqual(report["changed_orders"],0)
            self.assertFalse(report["changed_settings"] or report["policy_snapshot_required"] or report["applied"])
            self.assertEqual(report["before_cents"],report["after_cents"])
        with self.ledger.connection() as db:
            self.assertEqual(list(db.iterdump()),previous)

    def test_variable_strategy_orders_on_new_database_without_v1_snapshot(self):
        self.check_variable_orders_preserved()

    def test_variable_strategy_orders_after_v1_snapshot(self):
        self.seed()
        with self.ledger.connection(write=True) as db:
            db.execute("UPDATE account SET available=100000")
        self.assertEqual(run(self.path,"apply")["changed_orders"],9)
        self.ledger=Ledger(str(self.path),"unused")
        self.check_variable_orders_preserved()


if __name__ == "__main__":
    unittest.main()
