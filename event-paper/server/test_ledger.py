import concurrent.futures
import pathlib
import runpy
import tempfile
import unittest
from unittest.mock import patch

from ledger import Ledger, Problem


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.file=str(pathlib.Path(self.temp.name)/"test.sqlite")
        self.at=1_800_000_000_000
        self.clock=patch("ledger.now_ms",side_effect=lambda:self.at)
        self.clock.start()
        self.book=Ledger(self.file,"test-ledger-password")

    def tearDown(self):
        self.clock.stop()
        self.temp.cleanup()

    def tick(self,price,when=None):
        self.at=when or self.at
        self.book.record_quote("BTCUSDT",price,self.at)

    def order(self,tag="client-0001",side="up",amount=250):
        return self.book.create_order({"client_id":tag,"symbol":"BTCUSDT","direction":side,
                                       "amount":amount,"duration_sec":60})["order"]

    def test_upgrade_strategy_defaults_preserves_orders_and_shared_account(self):
        self.tick(100)
        original = self.order()
        before = self.book.state()
        with self.book.connection(write=True) as db:
            db.execute("ALTER TABLE account DROP COLUMN strategy_amounts")
            db.execute("""UPDATE account SET resonance_params='{"Lots":1,"BollLen":30}'""")
        restarted = Ledger(self.file,"unused")
        after = restarted.state()
        self.assertEqual(after["strategy_amounts"], {
            "guard_selective":1,
            "eth10_selective":20, "aqt_selective":20, "kit30m_s1_us":25, "kit30m_s1":25, "kit30m_s3_rev":25, "kit30m_s4":25, "resonance":250, "regular":250, "news":250, "factor7":250, "meeting_mfpi":250,
        })
        self.assertEqual(after["resonance_params"]["Lots"],250)
        self.assertEqual(after["resonance_params"]["BollLen"],30)
        for key in ("balance","default_amount","locked","equity","pnl","positions","auto_enabled","target_daily"):
            self.assertEqual(after[key],before[key])
        self.assertEqual(after["positions"][0]["id"],original["id"])

    def test_strategy_amount_validation_concurrent_merge_and_resonance_alias(self):
        self.book.settings({"auto_enabled":False})
        start = self.book.settings({"resonance_enabled":True,"auto_enabled":True})
        with self.book.connection() as db:
            since = db.execute("SELECT resonance_since FROM account").fetchone()[0]
        self.at += 2000
        for bad in (None, True, "nan",4.99,2000.01,20.001,"5.00000000000000000000000000001"):
            with self.subTest(bad=bad), self.assertRaises(Problem):
                self.book.settings({"strategy_amounts":{"regular":5,"eth10_selective":bad}})
        for bad in ({},{"manual":20},{"factor7_replay":20},{"legacy_auto":20},{"app_follow":20}):
            with self.subTest(patch=bad), self.assertRaises(Problem):
                self.book.settings({"strategy_amounts":bad})
        with self.assertRaises(Problem):
            self.book.settings({"strategy_amounts":{"resonance":20},"resonance_params":{"Lots":21}})
        self.assertEqual(self.book.state()["strategy_amounts"],start["strategy_amounts"])
        updates = ({"strategy_amounts":{"regular":5,"factor7":2000}}, {"strategy_amounts":{"news":45.67}},
                   {"resonance_params":{"Lots":19.99}})
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(self.book.settings,updates))
        result = self.book.settings({"resonance_params":{"MaLong":80}})
        self.assertEqual(result["strategy_amounts"],{**start["strategy_amounts"],"regular":5,"factor7":2000,"news":45.67,"resonance":19.99})
        self.assertEqual(result["resonance_params"]["Lots"],19.99)
        self.assertEqual(result["resonance_params"]["MaLong"],80)
        self.assertEqual(Ledger(self.file,"ignored").state()["strategy_amounts"],result["strategy_amounts"])
        # 修改指标才需要重新激活；单独改金额不会重新开始本轮共振。
        self.assertLess(since,self.at)
        with self.book.connection() as db:
            self.assertEqual(db.execute("SELECT resonance_since FROM account").fetchone()[0],self.at)
        self.at += 1000
        result=self.book.settings({"strategy_amounts":{"resonance":49.01}})
        with self.book.connection() as db:
            self.assertEqual(db.execute("SELECT resonance_since FROM account").fetchone()[0],self.at-1000)
        self.assertEqual(result["resonance_params"]["Lots"],49.01)

    def test_retry_open_and_settle_with_original_strategy_stake(self):
        self.tick(100)
        self.book.settings({"balance":40.10,"strategy_amounts":{"news":20.05}})
        def reserve(c,request):
            with self.book.connection(write=True) as db:
                return self.book.insert_order(db,"BTCUSDT","up",c,600,request,"auto",self.at,auto_kind="news")
        with self.assertRaises(Problem):
            reserve(25000,"incorrect-size")
        original = reserve(2005,"same-news-signal")
        self.book.settings({"strategy_amounts":{"news":19.99}})
        self.assertEqual(reserve(1999,"same-news-signal"),original)
        self.assertEqual(reserve(2005,"same-news-signal"),original)
        later = reserve(1999,"new-news-signal")
        self.assertEqual((original["amount"],later["amount"]),(20.05,19.99))
        self.book.settings({"strategy_amounts":{"news":2000}})
        self.tick(101,original["entry_time"])
        self.book.advance()
        self.tick(103,original["expire_time"])
        self.book.advance()
        done=self.book.order_page("history",1,20,kind="news")["items"]
        self.assertEqual({(o["amount"],o["pnl"]) for o in done},{(20.05,16.04),(19.99,15.99)})
        self.assertEqual(self.book.state()["balance"],72.13)

    def test_atomic_dedup_and_insufficient_balance(self):
        self.tick("100")
        self.book.settings({"balance":250})
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as workers:
            ids=list(workers.map(lambda _:self.order()["id"],range(10)))
        self.assertEqual(len(set(ids)),1)
        s=self.book.state()
        self.assertEqual((s["balance"],s["locked"],s["equity"]),(0,250,250))
        with self.assertRaises(Problem):self.order("client-0002")
        with self.assertRaises(Problem):self.order(side="down")
        with self.assertRaises(Problem):self.book.settings({"balance":200,"target_daily":-1})
        self.assertEqual(self.book.state()["balance"],0)

    def test_settlement_win_loss_tie_and_no_double_credit(self):
        start=self.at
        self.tick("100")
        self.order();self.order("client-0002","down")
        self.tick("101",start+1000);self.book.advance()
        self.tick("104",start+61000);self.book.advance();self.book.advance()
        rows=self.book.order_page("history",1,10)["items"]
        self.assertEqual({(x["status"],x["pnl"]) for x in rows},{("win",213.25),("loss",-250)})
        self.assertEqual(self.book.state()["balance"],999963.25)
        self.order("client-0003");self.tick("104",start+62000);self.book.advance()
        self.tick("104",start+122000);self.book.advance()
        self.assertEqual(self.book.order_page("history",1,1)["items"][0]["status"],"tie")
        self.assertEqual(self.book.state()["balance"],999963.25)

    def test_missing_exact_quote_waits_after_restart_for_late_quote(self):
        start=self.at
        self.tick("100");self.order()
        self.tick("105",start+2000);self.book.advance()
        self.at=start+20000
        fresh=Ledger(self.file,"unrelated")
        fresh.advance()
        self.assertEqual(fresh.state()["balance"],999750)
        self.assertEqual(fresh.state()["positions"][0]["status"],"pending")
        fresh.record_quote("BTCUSDT","104",start+1000)
        fresh.advance()
        self.at=start+80000
        fresh.advance()
        self.assertEqual(fresh.state()["positions"][0]["status"],"open")
        fresh.record_quote("BTCUSDT","106",start+61000)
        fresh.advance();fresh.advance()
        row=fresh.order_page("history",1,1)["items"][0]
        self.assertEqual((row["status"],row["entry_price"],row["exit_price"]),("win",104,106))
        self.assertEqual(row["entry_price_basis"],row["exit_price_basis"])

    def test_sessions_do_not_trade_or_restart_paused_strategy(self):
        self.tick("100");self.book.advance()
        self.assertFalse(self.book.state()["positions"])
        first=self.book.login("admin","test-ledger-password")
        second=self.book.login("admin","test-ledger-password")
        self.at+=1200
        other=Ledger(self.file,"unused")
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as workers:
            list(workers.map(lambda item:item.advance(),[self.book,other]))
        state=self.book.state()
        self.assertEqual(state["target_daily"],200)
        self.assertEqual(state["positions"],[])
        self.assertEqual(state["next_auto_at"] % 60000,0)
        self.assertEqual(other.state()["positions"],state["positions"])
        self.assertTrue(other.authenticated(first["token"]))
        other.logout(first["token"])
        self.assertFalse(self.book.authenticated(first["token"]))
        self.assertTrue(self.book.authenticated(second["token"]))
        self.book.settings({"auto_enabled":False})
        self.book.login("admin","test-ledger-password")
        self.at+=86400000;self.book.advance()
        self.assertEqual(self.book.state()["history_count"],0)
        self.assertFalse(self.book.state()["auto_enabled"])
        self.assertIsNone(self.book.claim_strategy_minute())
        self.assertFalse(self.book.state()["positions"])

    def test_change_password_replaces_all_sessions(self):
        token1=self.book.login("admin","test-ledger-password")["token"]
        token2=self.book.login("admin","test-ledger-password")["token"]
        for old,new in [("test-ledger-password","123"),("incorrect","new-paper-password")]:
            with self.assertRaises(Problem):self.book.change_password(token1,old,new)
        self.assertTrue(self.book.authenticated(token1))
        changed=self.book.change_password(token1,"test-ledger-password","new-paper-password")
        self.assertTrue(self.book.authenticated(changed["token"]))
        self.assertFalse(self.book.authenticated(token1))
        self.assertFalse(self.book.authenticated(token2))
        with self.assertRaises(Problem):self.book.login("admin","test-ledger-password")
        self.assertTrue(self.book.login("admin","new-paper-password")["token"])

    def test_revoke_settled_manual_order_is_atomic_idempotent_and_reconciles_daily_report(self):
        start = self.at
        self.tick("100")
        win = self.order()
        loss = self.order("manual-loss", "down")
        self.tick("100", start+1000)
        self.book.advance()
        self.tick("102", start+61000)
        self.book.advance()
        # Records hidden by the older history-only feature must be reversed exactly once on request.
        with self.book.connection(write=True) as db:
            db.execute("UPDATE orders SET history_deleted_at=? WHERE id=?", (self.at-1,win["id"]))
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda _: self.book.delete_manual_order(win["id"], "win"), range(3)))
        self.assertEqual(results, [{"ok":True,"id":win["id"],"original_status":"win",
                                    "balance_delta":-213.25,"pnl_delta":-213.25}]*3)
        restarted = Ledger(self.file,"unused")
        for kind in (None, "manual"):
            page = restarted.order_page("history",1,30,symbol="BTCUSDT",kind=kind)
            self.assertEqual([r["status"] for r in page["items"]],["loss"])
            self.assertEqual((page["total"],page["summary"]["wins"],page["summary"]["pnl"]),(1,0,-250))
        state = restarted.state()
        self.assertEqual(state["history_count"],1)
        self.assertEqual((state["balance"],state["locked"],state["equity"],state["pnl"]),(999750,0,999750,-250))
        with self.assertRaises(Problem) as conflict:
            self.order()
        self.assertEqual(conflict.exception.status,409)
        with restarted.connection() as db:
            audit = db.execute("SELECT * FROM manual_order_reversal").fetchall()
            self.assertEqual(len(audit),1)
            self.assertEqual((audit[0]["pnl_before"],audit[0]["pnl_after"]),(-3675,-25000))
        report = runpy.run_path(str(pathlib.Path(__file__).resolve().parents[1]/"ops"/"daily_market_report.py"))
        self.assertIn("已结算 1 笔，净盈亏 -250.00 U",report["ledger_section"](pathlib.Path(self.file),self.at+1))
        self.assertEqual(restarted.delete_manual_order(loss["id"],"loss")["balance_delta"],250)
        self.assertEqual((restarted.state()["balance"],restarted.state()["pnl"]),(1000000,0))

    def test_revocation_rejects_state_change_automatic_and_missing_orders(self):
        start = self.at
        self.tick("100")
        order_id = self.order()["id"]
        def check_error(value, status, expected="win"):
            with self.assertRaises(Problem) as caught:
                self.book.delete_manual_order(value, expected)
            self.assertEqual(caught.exception.status, status)
        check_error(order_id,409)
        self.tick("101",start+1000)
        self.book.advance()
        check_error(order_id,409,"pending")
        self.tick("102",start+61000)
        self.book.advance()
        check_error(order_id,409,"open")
        check_error(order_id,400,None)
        self.book.settings({"balance":100})
        check_error(order_id,409)
        self.assertEqual((self.book.state()["balance"],self.book.state()["pnl"]),(100,213.25))
        with self.book.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM manual_order_reversal").fetchone()[0],0)
        for source, kind in (("auto",None),("auto","regular"),("auto","news"),("manual","regular")):
            with self.book.connection(write=True) as db:
                db.execute("UPDATE orders SET source=?,auto_kind=? WHERE id=?",(source,kind,order_id))
            check_error(order_id,409)
        check_error("f"*32,404)
        check_error(None,400)
        check_error("",400)
        self.assertEqual(self.book.state()["history_count"],1)

    def test_revoking_active_orders_returns_reserved_principal_and_prevents_settlement(self):
        start = self.at
        self.tick("100")
        pending = self.order()
        opened = self.order("active-manual")
        self.assertEqual(self.book.delete_manual_order(pending["id"],"pending")["balance_delta"],250)
        self.tick("101",start+1000)
        self.book.advance()
        self.assertEqual(self.book.delete_manual_order(opened["id"],"open")["pnl_delta"],0)
        self.tick("106",start+61000)
        self.book.advance()
        state = self.book.state()
        self.assertEqual((state["balance"],state["locked"],state["pnl"],state["history_count"]),(1000000,0,0,0))
        self.assertEqual(state["positions"],[])

    def test_revoking_tie_and_void_does_not_move_money(self):
        start = self.at
        self.tick("100")
        tie = self.order()
        self.tick("102",start+1000)
        self.book.advance()
        self.tick("102",start+61000)
        self.book.advance()
        void = self.order("void-manual")
        self.store_legacy_void(void["id"])
        for row, status in ((tie,"tie"),(void,"void")):
            result = self.book.delete_manual_order(row["id"],status)
            self.assertEqual((result["balance_delta"],result["pnl_delta"]),(0,0))
        self.assertEqual(self.book.state()["balance"],1000000)

    def test_settlement_racing_reversal_has_only_one_effect(self):
        start = self.at
        self.tick("100")
        order_id = self.order()["id"]
        self.tick("100",start+1000)
        self.book.advance()
        self.tick("102",start+61000)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            settle = pool.submit(self.book.advance)
            revoke = pool.submit(self.book.delete_manual_order,order_id,"open")
            settle.result()
            try:
                result = revoke.result()
            except Problem as changed:
                self.assertEqual(changed.status,409)
                self.assertEqual(self.book.state()["pnl"],213.25)
                result = self.book.delete_manual_order(order_id,"win")
        self.assertIn(result["original_status"],("open","win"))
        state = self.book.state()
        self.assertEqual((state["balance"],state["pnl"],state["locked"],state["history_count"]),(1000000,0,0,0))

    def test_history_summary_pagination_time_edges_and_symbol(self):
        self.tick("100")
        start=self.at
        first=self.order("history-0001","up")
        second=self.order("history-0002","down")
        self.book.record_quote("ETHUSDT","25",self.at)
        self.book.create_order({"client_id":"history-0003","symbol":"ETHUSDT","direction":"up",
                                "amount":1000,"duration_sec":60})
        self.tick("100",start+1000)
        self.book.record_quote("ETHUSDT","25",self.at)
        self.book.advance()
        self.tick("104",start+61000)
        self.book.record_quote("ETHUSDT","25",self.at)
        self.book.advance()
        void=self.order("history-0004")
        self.store_legacy_void(void["id"])
        before=self.book.order_page("history",1,1,None,start+1000)
        self.assertEqual(before["total"],0)
        self.assertIsNone(before["summary"]["win_rate"])
        a=self.book.order_page("history",1,1,start+1000,start+62000,"BTCUSDT")
        b=self.book.order_page("history",2,1,start+1000,start+62000,"BTCUSDT")
        self.assertEqual([a["items"][0]["id"],b["items"][0]["id"]],sorted([first["id"],second["id"]],reverse=True))
        self.assertEqual(a["summary"],b["summary"])
        self.assertEqual(a["summary"],{"count":2,"wins":1,"losses":1,"ties":0,"voids":0,
                                       "pnl":-36.75,"total_stake":500,"win_rate":0.5})
        all_rows=self.book.order_page("history",1,30)
        self.assertEqual(all_rows["summary"],{"count":4,"wins":1,"losses":1,"ties":1,"voids":1,
                                             "pnl":-36.75,"total_stake":1750,"win_rate":0.5})
        only_void=self.book.order_page("history",1,30,start+62000)
        self.assertEqual(only_void["summary"]["voids"],1)
        self.assertIsNone(only_void["summary"]["win_rate"])
        self.assertIsNone(self.book.order_page("history",1,10,symbol="ETHUSDT")["summary"]["win_rate"])
        for params in [(10,9,None),(None,-3,None),(None,None,"XRPUSDT")]:
            with self.assertRaises(Problem):self.book.order_page("history",1,10,*params)

    def store_legacy_void(self, order_id):
        # 旧版退回记录仍参加分页统计，也可由用户撤销。
        with self.book.connection(write=True) as db:
            row=db.execute("SELECT * FROM orders WHERE id=?",(order_id,)).fetchone()
            self.book.settle(db,row,"void",0,reason="旧版目标秒缺价")


if __name__=="__main__":unittest.main()
