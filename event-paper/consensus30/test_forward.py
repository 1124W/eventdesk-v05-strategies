import concurrent.futures
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

if __package__:
    from . import forward
else:
    import forward


class ForwardCases(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s=1_800_000
        self.entry=self.s+60_000
        self.end=self.entry+1_800_000
        self.root=Path(tmp.name)
        self.state=self.root/"observer"
        self.ledger=self.root/"ledger.sqlite"
        with closing(sqlite3.connect(self.ledger)) as db,db:
            db.execute("CREATE TABLE tick(symbol TEXT,sec INTEGER,tick_at INTEGER,price TEXT,PRIMARY KEY(symbol,sec))")
        self.snapshot=dict(id=forward.RULE,status="ok",evaluated_at=self.s,model_version="freeze",
                           symbols={"BTCUSDT":dict(direction="up",reason="signal",logistic_probability=.68,gbm_probability=.61),
                                    "ETHUSDT":dict(direction="down",reason="signal",logistic_probability=.32,gbm_probability=.33)})

    def run_at(self,now,snapshot=None):
        return forward.update(self.state,self.ledger,snapshot,now)

    def tick(self,symbol,when,px):
        with closing(sqlite3.connect(self.ledger)) as db,db:
            db.execute("INSERT INTO tick VALUES(?,?,?,?)",(symbol,when//1000,when,px))

    def observations(self):
        with closing(sqlite3.connect(self.state/"forward.sqlite")) as db:
            db.row_factory=sqlite3.Row
            return [dict(r) for r in db.execute("SELECT * FROM observation ORDER BY symbol")]

    def test_exact_prices_payout_and_read_only_ledger(self):
        self.assertEqual(self.run_at(self.s+4_000,self.snapshot)["added"],2)
        self.assertEqual(self.run_at(self.s+5_000,self.snapshot)["added"],0)
        self.tick("BTCUSDT",self.entry+220,"100.0000000000001")
        self.tick("ETHUSDT",self.entry+499,"8")
        self.assertEqual(self.run_at(self.entry+2_000,{"status":"error"})["legs_resolved"],2)
        self.tick("BTCUSDT",self.end+25,"100.0000000000002")
        self.tick("ETHUSDT",self.end+50,"7")
        before=self.ledger.read_bytes()
        self.run_at(self.end+3_000)
        self.run_at(self.end+4_000)
        self.assertEqual(self.ledger.read_bytes(),before)
        btc,eth=self.observations()
        self.assertEqual((btc["outcome"],btc["pnl_cents"],btc["entry_tick_ms"]),("win",21250,self.entry+220))
        self.assertEqual((eth["outcome"],eth["pnl_cents"]),("win",21250))
        with closing(sqlite3.connect(self.state/"forward.sqlite")) as db, db:
            db.execute("PRAGMA user_version=0")
            db.execute("UPDATE observation SET payout_per_mille=853,pnl_cents=21325 WHERE symbol='BTCUSDT'")
        self.run_at(self.end+5000)
        self.assertEqual(self.observations(), [btc, eth])

    def test_only_exact_second_no_lookback_and_strict_deadline(self):
        self.run_at(self.s,self.snapshot)
        self.tick("BTCUSDT",self.entry-1,"100")
        self.tick("BTCUSDT",self.entry+1000,"90")
        retry=self.run_at(self.entry+14_900)
        self.assertEqual((retry["pending_quotes"],retry["next_retry_ms"]),(2,self.entry+15_000))
        self.run_at(self.entry+15_000)
        self.tick("ETHUSDT",self.entry+177,"7")
        self.tick("BTCUSDT",self.end+901,"105")
        self.tick("ETHUSDT",self.end+88,"6")
        self.run_at(self.end+15_001)
        for obs in self.observations():
            self.assertEqual((obs["entry_state"],obs["settlement_state"],obs["outcome"],obs["pnl_cents"]),
                             ("missing_tick","capture_late","missing",None))

    def test_late_signals_races_and_recovery(self):
        self.assertEqual(self.run_at(self.entry,self.snapshot)["added"],0)
        self.assertEqual(self.run_at(self.s-1,self.snapshot)["added"],0)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            added=list(pool.map(lambda _:self.run_at(self.s+500,self.snapshot)["added"],range(4)))
        self.assertEqual(sum(added),2)
        self.assertEqual(len(self.observations()),2)
        self.ledger.rename(self.root/"offline.sqlite")
        self.assertEqual(self.run_at(self.entry+1_000)["pending_quotes"],2)
        self.assertFalse(self.ledger.exists())
        (self.root/"offline.sqlite").rename(self.ledger)
        self.tick("BTCUSDT",self.entry+3,"5")
        self.tick("ETHUSDT",self.entry+4,"4")
        self.run_at(self.entry+2_000)
        self.tick("BTCUSDT",self.end+4,"4")
        self.tick("ETHUSDT",self.end+4,"4")
        self.run_at(self.end+3_000)
        self.assertEqual([(r["outcome"],r["pnl_cents"]) for r in self.observations()],[("loss",-25000),("tie",0)])

    def test_no_low_confidence_or_disagreement(self):
        self.snapshot["symbols"]["BTCUSDT"]["gbm_probability"]=.5
        self.snapshot["symbols"]["ETHUSDT"]["direction"]="up"
        self.assertEqual(self.run_at(self.s+500,self.snapshot)["added"],0)
        self.assertEqual(self.observations(),[])


if __name__=="__main__":
    unittest.main()
