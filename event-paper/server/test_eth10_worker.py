"""ETH 永续模拟结算、每日阈值和提交幂等性回归，不访问外部网络。"""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from ledger import DAY, MINUTE, Ledger
from eth10_market import Market
from eth10_worker import KIND, Worker, record, recover, threshold


class Paper(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger=Ledger(str(Path(self.tmp.name)/"paper.sqlite"),"local-test-only")
        self.model=SimpleNamespace(symbol="ETHUSDT",horizon=10,key="test-frozen",lookback=14,alpha=.005,feasible=True)
        self.slot=20_000*DAY
        with self.ledger.connection(write=True) as db:
            db.execute("UPDATE account SET auto_enabled=1,next_auto_at=?,eth10_selective_enabled=1,eth10_selective_since=?",
                       (self.slot,self.slot))
            rows=[(self.model.key,self.slot+d*DAY+n*MINUTE,n/100) for d in range(-10,0) for n in range(100)]
            db.executemany("INSERT INTO eth10_scores VALUES(?,?,?)",rows)

    def signal(self,offset,score,price="100"):
        slot=self.slot+offset*MINUTE
        record(self.ledger,self.model,slot,price,score,lambda:slot+100)

    def test_cap_and_original_close_and_tie_loss(self):
        for i in range(7):
            self.signal(i,1)
            self.signal(i,1)
        with self.ledger.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0],5)
            self.assertEqual(db.execute("SELECT sum(amount) FROM orders").fetchone()[0],5*2000)
        self.ledger.advance(self.slot+100*MINUTE)
        self.signal(10,0)
        with self.ledger.connection() as db:
            rows=db.execute("SELECT * FROM orders ORDER BY entry_time").fetchall()
            self.assertEqual((rows[0]["status"],rows[0]["pnl"],rows[0]["exit_quote_time"]),("loss",-2000,self.slot+10*MINUTE))
            self.assertEqual((rows[-1]["status"],rows[-1]["direction"],rows[-1]["payout"]),("open","down",800))
            self.assertEqual(len(rows),6)
        self.ledger.settings({"eth10_selective_enabled":False})
        first=self.slot+11*MINUTE
        class Feed:
            def server_time(_):return first
            def bars(_,symbol,slot,n):
                self.assertEqual((symbol,slot,n),("ETHUSDT",first,1))
                return [{"close_text":"101"}]
        recover(self.ledger,Feed(),lambda:first)
        history=self.ledger.order_page("history",1,100,kind=KIND)
        self.assertEqual(history["total"],2)
        self.assertEqual(history["summary"]["pnl"],-4)
        self.assertIn(KIND,self.ledger.state()["order_sources"])

    def test_missing_models_and_infeasible_score(self):
        directory=Path(self.tmp.name)
        worker=Worker(self.ledger,object(),directory,clock=lambda:self.slot)
        worker.once(self.slot)
        self.assertEqual(len(self.ledger.state()["extreme_predictions"]),4)
        self.assertEqual(self.ledger.state()["eth10_selective_last"]["status"],"research_pending")
        model=SimpleNamespace(symbol="BTCUSDT",horizon=30,key="infeasible30",lookback=None,alpha=None,feasible=False)
        record(self.ledger,model,self.slot,"200",.701,lambda:self.slot)
        row=self.ledger.state()["extreme_predictions"][1]
        self.assertEqual((row["symbol"],row["horizon_minutes"],row["status"],row["direction"]),("BTCUSDT",30,"infeasible","up"))
        self.assertEqual((row["score"],row["signal"],row["lower"],row["upper"]),(.701,None,None,None))
        self.assertEqual(self.ledger.order_page("open",1,100,kind=KIND)["total"],0)

    def test_four_combinations_share_cap_and_settle_against_own_symbol(self):
        models=[SimpleNamespace(symbol=s,horizon=h,key=f"{s}/{h}",feasible=True,lookback=14,alpha=.005,
                                predict=lambda x: x[0]) for s in ("BTCUSDT","ETHUSDT") for h in (10,30)]
        with self.ledger.connection(write=True) as db:
            for m in models:
                db.execute("INSERT INTO eth10_thresholds VALUES(?,?,?,?,?,?)",(m.key,self.slot,.1,.9,14,20160))
        current=self.slot
        class Feed:
            def minutes(_,slot,symbols):
                self.assertEqual(symbols,["BTCUSDT","ETHUSDT"])
                return {"BTCUSDT":("50000",[.95]),"ETHUSDT":("2000",[.05])},{}
        worker=Worker(self.ledger,Feed(),clock=lambda:current)
        worker.load=lambda s,h,slot:next(m for m in models if (m.symbol,m.horizon)==(s,h))
        worker.once(current)
        worker.once(current)
        self.assertEqual(self.ledger.order_page("open",1,100)["total"],4)
        self.ledger.settings({"strategy_amounts":{KIND:31.23}})
        current+=MINUTE
        worker.once(current)
        rows=self.ledger.state()["extreme_predictions"]
        self.assertEqual([r["status"] for r in rows],["order","position","position","position"])
        current=self.slot+30*MINUTE
        self.ledger.advance(current)
        price={"BTCUSDT":"50001","ETHUSDT":"2010"}
        class DueFeed:
            def server_time(_):return current
            def bars(_,s,slot,limit):return [{"close_text":price[s]}]
        recover(self.ledger,DueFeed(),lambda:current)
        with self.ledger.connection() as db:
            closed=db.execute("SELECT symbol,duration_sec,status,pnl,entry_price,exit_price FROM orders ORDER BY entry_time,symbol,duration_sec").fetchall()
            self.assertEqual(tuple(closed[0]),("BTCUSDT",600,"win",1600,"50000","50001"))
            self.assertEqual(tuple(closed[1]),("BTCUSDT",1800,"win",1700,"50000","50001"))
            self.assertEqual(tuple(closed[2]),("ETHUSDT",600,"loss",-2000,"2000","2010"))
            self.assertEqual(tuple(closed[3]),("ETHUSDT",1800,"loss",-2000,"2000","2010"))
            self.assertEqual(tuple(closed[4]),("BTCUSDT",600,"win",2498,"50000","50001"))

    def test_original_eth_identifier_survives_upgrade(self):
        self.signal(0,1)
        with self.ledger.connection(write=True) as db:
            db.execute("UPDATE orders SET client_id=?",(f"{KIND}:{self.slot}",))
            db.execute("DELETE FROM eth10_scores WHERE slot=?",(self.slot,))
        self.signal(0,1)
        self.assertEqual(self.ledger.order_page("open",1,20)["total"],1)
        self.assertEqual(self.ledger.state()["eth10_selective_last"]["status"],"already_opened")

    def test_prediction_outside_thresholds_keeps_direction_without_an_order(self):
        self.signal(0,.6)
        pred=self.ledger.state()["eth10_selective_last"]
        self.assertEqual((pred["status"],pred["direction"],pred["signal"],pred["score"]),("no_signal","up",None,.6))
        self.assertEqual(self.ledger.order_page("open",1,100)["total"],0)

    def test_log_crossing_after_commit_and_never_replay_missed_close(self):
        late = self.slot + MINUTE
        with self.assertLogs(level="INFO") as logs:
            record(self.ledger, self.model, self.slot, "100", 1, lambda:late)
            record(self.ledger, self.model, self.slot, "100", 1, lambda:late)
            record(self.ledger, self.model, late, "101", .6, lambda:late)
            record(self.ledger, self.model, late+MINUTE, "102", 0, lambda:late+MINUTE+50)
        self.assertEqual(len(logs.output), 2)
        self.assertIn("direction=up result=missed_close delay_ms=60000", logs.output[0])
        self.assertIn("direction=down result=order delay_ms=50", logs.output[1])
        with self.ledger.connection() as db:
            rows = db.execute("SELECT direction,entry_time FROM orders").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("down", late+MINUTE)])

    def test_daily_threshold_fixed_and_other_model_isolated(self):
        with self.ledger.connection(write=True) as db:
            lo,hi,d,n=threshold(db,self.slot,self.model)
            self.assertEqual((d,n),(10,1000))
            db.execute("INSERT INTO eth10_scores VALUES(?,?,?)",(self.model.key,self.slot,.99999))
            self.assertEqual(threshold(db,self.slot+MINUTE,self.model),(lo,hi,d,n))
            self.assertEqual(threshold(db,self.slot,SimpleNamespace(key="new",lookback=14,alpha=.005)),(None,None,0,0))

    def test_closed_agg_page_boundaries(self):
        market=Market(lambda:self.slot)
        rows=[dict(T=self.slot-MINUTE+i,a=501+i,m=False,p="100",q="2") for i in range(1000)]
        second=[dict(T=self.slot-1,a=1501,m=True,p="100",q="100"),dict(T=self.slot,a=1502,m=True,p="100",q="1")]
        pages=[rows,second];queries=[]
        def fetch(path,**query):
            queries.append(query)
            return pages.pop(0)
        market.fetch=fetch
        flow=market.flow(self.slot)
        self.assertEqual(queries[-1]["fromId"],1501)
        self.assertEqual(flow["all"],[190000,210000])
        self.assertEqual(flow["late"],[-10000,10000])
        self.assertEqual(flow["small"],[200000,200000])
    def test_taker_window_close_time(self):
        market=Market(lambda:self.slot)
        begin=self.slot-1440*MINUTE
        def fetch(path,**query):
            if path.endswith("takerlongshortRatio"):
                return [{"buySellRatio":"1.1","timestamp":t-5*MINUTE} for t in range(begin,self.slot,5*MINUTE)]
            return [{"longShortRatio":"1.4","timestamp":t} for t in range(begin,self.slot,5*MINUTE)]
        market.fetch=fetch
        market.read_metrics(self.slot)
        self.assertEqual(max(market.metrics["ETHUSDT"]),self.slot-5*MINUTE)
        self.assertEqual(market.metrics["ETHUSDT"][self.slot-5*MINUTE]["sum_taker_long_short_vol_ratio"],1.1)
