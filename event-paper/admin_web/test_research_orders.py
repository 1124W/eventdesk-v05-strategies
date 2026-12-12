"""Research ledger API checks against the generated model archive and a disposable account."""
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path

from admin_server import AdminHTTP, Upstream
from test_admin import Browser, Ledger, PaperHTTP, serve


class ResearchOrders(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        ledger = Ledger(str(self.folder/"paper.sqlite"),"local-test-password")
        ledger.settings({"auto_enabled":False})
        port = serve(stack,PaperHTTP(("127.0.0.1",0),ledger))
        self.app = AdminHTTP(0,Upstream(port))
        self.client = Browser(serve(stack,self.app))
        self.url = "/api/research-orders"

    def test_timing_archive_filters_paging_and_missing_quotes(self):
        url="/api/timing-trades"
        self.assertEqual(self.client.call("GET",url)[0],401)
        self.client.login()
        self.app.timing_trades=self.folder/"timing.sqlite"
        self.assertEqual(self.client.call("GET",url)[0],503)
        self.assertFalse(self.app.timing_trades.exists())
        with closing(sqlite3.connect(self.app.timing_trades)) as db, db:
            db.execute("""CREATE TABLE timing_trades(market,model,scheme,entry_ms,settlement_ms,direction,regime,
                       model_cutoff_ms,entry_price,settlement_price,pnl_cents,PRIMARY KEY(market,model,scheme,entry_ms)) WITHOUT ROWID""")
            db.executemany("INSERT INTO timing_trades VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                [("spot","factor_mix","grid_15",i,i+1800000,-1,"bear",0,100,None,None) for i in range(5)])
        q="?market=spot&model=factor_mix&scheme=grid_15&regime=bear&size=2"
        first=self.client.call("GET",url+q)[1]
        self.assertEqual((first["total"],[r["entry_ms"] for r in first["items"]]),(5,[4,3]))
        last=self.client.call("GET",url+q+"&page=3")[1]["items"]
        self.assertEqual((len(last),last[0]["entry_ms"],last[0]["pnl_cents"]),(1,0,None))
        self.assertEqual(first["summary"],dict(total=5,wins=0,losses=0,ties=0,missing=5,win_rate=None,pnl_cents=None))
        self.assertEqual(self.client.call("GET",url)[1]["total"],0)
        for raw in ("size=101","page=0","market=other","model=x","scheme=grid_60","page=1&page=2","regime=x","x=1",
                    "from=8&to=8","from=3&to=2","from=","to=-1","to=253402300800000","from=1&from=2"):
            self.assertEqual(self.client.call("GET",url+"?"+raw)[0],400,raw)
        self.assertEqual(self.client.call("POST",url,{})[0],404)

        # Beijing midnight markers, including an order whose settlement falls outside the window.
        start,end=1793462400000,1795795200000
        orders=[(start-1,"bear",600),(start,"bear",175),(start+1,"bear",0),(start+2,"bear",None),
                (start+3,"bear",-250),(end-1,"bear",175),(end,"bear",-900),(start+4,"bull",-1000)]
        with closing(sqlite3.connect(self.app.timing_trades)) as db, db:
            db.executemany("INSERT INTO timing_trades VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                           [("spot","factor_mix","first_m5",ts,ts+1800000,1,regime,0,100,101,pnl)
                            for ts,regime,pnl in orders])
        q="?market=spot&model=factor_mix&scheme=first_m5&regime=bear&size=2"
        window=q+f"&from={start}&to={end}"
        pages=[self.client.call("GET",url+window+f"&page={n}")[1] for n in (1,2,3)]
        self.assertEqual([r["entry_ms"] for p in pages for r in p["items"]],[end-1,start+3,start+2,start+1,start])
        for p in pages:
            self.assertEqual(p["total"],5)
            self.assertEqual(p["summary"],dict(total=5,wins=2,losses=1,ties=1,missing=1,win_rate=2/3,pnl_cents=100))
        self.assertEqual(self.client.call("GET",url+q+f"&to={start}")[1]["total"],1)
        self.assertEqual(self.client.call("GET",url+q+f"&from={end}")[1]["total"],1)
        self.assertEqual(self.client.call("GET",url+window.replace("regime=bear","regime=all"))[1]["total"],6)

    def test_list_login_filters_and_details(self):
        if not self.app.research_orders.is_file():
            self.skipTest("Generated research_orders.sqlite is required")
        self.assertEqual(self.client.call("GET",self.url)[0],401)
        self.client.login()
        request = lambda q: self.client.call("GET",self.url+"?"+q)[:2]
        status, first = request("size=20")
        self.assertEqual((status, first["total"], len(first["items"])),(200,23,20))
        status, last = request("page=2&size=20")
        self.assertEqual((status,len(last["items"])),(200,3))
        trades = first["items"] + last["items"]
        self.assertEqual(len({r["id"] for r in trades}),23)
        self.assertEqual(sum(r["pnl"] for r in trades),-191)
        self.assertTrue(all(a["entry_time"]>b["entry_time"] for a,b in zip(trades,trades[1:])))
        sample = trades[0]
        self.assertEqual(request("id="+sample["id"]),(200,{"item":sample}))
        self.assertEqual(request("market=spot_walk_forward&id="+sample["id"])[0],404)
        for row in trades:
            self.assertEqual(row["expire_time"] - row["entry_time"],1_800_000)
            direction = 1 if row["direction"] == "up" else -1
            expected = "win" if direction*(row["exit_price"]-row["entry_price"])>0 else "loss"
            self.assertEqual(row["outcome"],expected)
        self.assertEqual(request("macro=bull")[1]["total"],0)
        self.assertEqual(request("macro=bear&regime=bull")[1]["total"],7)
        self.assertEqual(request("macro=bear&regime=bear")[1]["total"],16)
        args = "from={0}&to={1}&direction={2}&outcome={3}".format(sample["entry_time"],sample["entry_time"]+1,
                                                                    sample["direction"],sample["outcome"])
        self.assertEqual(request(args)[1]["items"],[sample])
        missing = request("market=spot_walk_forward&outcome=unknown")[1]
        self.assertEqual(missing["total"],5)
        self.assertTrue(all(r["pnl"] is None and r["reason"] for r in missing["items"]))
        self.assertEqual(request("market=spot_walk_forward&size=1")[1]["total"],16758)

    def test_validation_unavailable_file_and_retired_draft(self):
        self.client.login()
        for q in ("size=101","page=0","market=bogus","regime=unknown","outcome=success","macro=",
                  "market=hibt_transfer&market=hibt_transfer","from=9&to=9","id=HB-1&outcome=win","extra=x"):
            self.assertEqual(self.client.call("GET",self.url+"?"+q)[0],400,q)
        for method in ("GET","PUT"):
            self.assertEqual(self.client.call(method,"/api/strategy-draft")[0],404)
        missing = self.folder/"absent.sqlite"
        self.app.research_orders = missing
        self.assertEqual(self.client.call("GET",self.url)[0],503)
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
