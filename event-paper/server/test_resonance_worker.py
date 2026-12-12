import concurrent.futures
import random
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from ledger import Ledger, MINUTE, Problem
from resonance import Events, Params
from resonance_worker import MinuteStream, _fallback, _read_config, _record


class MemoryCandles:
    def __init__(self, bars, stale=False):
        self.bars, self.stale = bars, stale

    def get(self, symbol, period, limit, start):
        return {"stale": self.stale, "bars": self.bars}


class ResonancePaperTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name)/"test.sqlite")
        self.ledger = Ledger(self.path, "unit-test")
        self.slot = 1_800_000_000_000
        self.clock = self.slot - 4*MINUTE
        with self.ledger.connection(write=True) as db:
            db.execute("UPDATE account SET auto_enabled=1,next_auto_at=1")

    def settings(self, data):
        with patch("ledger.now_ms", return_value=self.clock):
            return self.ledger.settings(data)

    def record(self, slot=None, direction="up", price="100", last="100", delay=15, spent=4, config=None):
        slot = self.slot if slot is None else slot
        _record(self.ledger, "BTCUSDT", slot, slot+delay, slot+delay+40, Decimal(price), Decimal(last),
                config or _read_config(self.ledger), direction, lambda: slot+delay+40+spent)

    def test_default_off_persisted_params_and_independent_switch(self):
        state = self.ledger.state()
        self.assertFalse(state["resonance_enabled"])
        self.assertEqual(state["resonance_params"]["MaLong"], 60)
        self.assertEqual(state["resonance_params"]["Lots"], 250)
        with self.ledger.connection(write=True) as db:
            db.execute("""UPDATE account SET resonance_params='{"Lots":1}'""")
        self.settings({"resonance_enabled":True,"resonance_params":{"Lots":250}})
        config = _read_config(self.ledger)
        self.clock += 2_000
        self.settings({"resonance_enabled":True,"resonance_params":{"Lots":250}})
        self.assertEqual(_read_config(self.ledger), config)
        self.ledger = Ledger(self.path, "ignored")
        self.assertTrue(self.ledger.state()["resonance_active"])
        self.assertFalse(self.ledger.state()["modes_configured"])
        for patch_data in ({"Lots":1},{"Lots":0.009},{"BollLen":True},{"MaLong":501},{"MacdFast":50},{"evil":1}):
            with self.assertRaises(Problem):
                self.settings({"resonance_params":patch_data})
        self.settings({"resonance_params":{"EnableShort":False}})
        self.record(config=config)
        self.assertEqual(self.ledger.state()["positions"], [])
        self.settings({"auto_enabled":False})
        self.assertTrue(self.ledger.state()["resonance_enabled"])
        self.assertFalse(self.ledger.state()["resonance_active"])

    def test_concurrency_payout_single_position_and_restart_settlement(self):
        self.settings({"resonance_enabled":True})
        original = self.ledger.state()["balance"]
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: self.record(), range(4)))
        state = self.ledger.state()
        self.assertEqual(state["locked"], 500)
        self.assertTrue(all(o["amount"] == o["signal"]["params"]["Lots"] == 250 for o in state["positions"]))
        self.assertEqual({o["duration_sec"]:o["rate"] for o in state["positions"]},{600:.8,1800:.85})
        self.record(self.slot+MINUTE)
        self.assertEqual(len(self.ledger.state()["positions"]), 2)
        first_target = self.slot+10*MINUTE
        self.record(first_target, price="110", last="110")
        self.assertEqual(self.ledger.state()["resonance_last"]["BTCUSDT"]["orders"],{"600":"order","1800":"position"})
        self.settings({"resonance_enabled":False})
        self.ledger = Ledger(self.path, "unused")
        with self.ledger.connection() as db:
            first = db.execute("SELECT * FROM orders WHERE entry_time=? AND duration_sec=600",(self.slot,)).fetchone()
            self.assertEqual((first["status"],first["pnl"]), ("win",20000))
        # 普通 HiBT 手动单的目标秒处理器不能提前改写本策略的目标分钟开盘结算。
        self.ledger.advance(self.slot+40*MINUTE)
        self.assertEqual(len(self.ledger.state()["positions"]), 2)
        bars=[{"time":self.slot+20*MINUTE,"open":110},{"time":self.slot+30*MINUTE,"open":90}]
        _fallback(self.ledger,MemoryCandles(bars,True),self.slot+40*MINUTE)
        self.assertEqual(len(self.ledger.state()["positions"]), 2)
        _fallback(self.ledger,MemoryCandles(bars),self.slot+40*MINUTE)
        _fallback(self.ledger,MemoryCandles(bars),self.slot+40*MINUTE)
        history = self.ledger.order_page("history",1,100,kind="resonance")
        self.assertEqual((history["total"],history["summary"]["ties"],history["summary"]["losses"]), (3,1,1))
        self.assertAlmostEqual(self.ledger.state()["balance"], original+200-250)

    def test_amount_update_before_signal_preserves_stream_and_limits_reservations(self):
        self.settings({"resonance_enabled":True})
        config=_read_config(self.ledger)
        self.clock+=MINUTE
        self.settings({"strategy_amounts":{"resonance":15.63},"balance":30})
        self.assertEqual(_read_config(self.ledger),config)
        self.record(config=config)
        state=self.ledger.state()
        self.assertEqual(state["resonance_last"]["BTCUSDT"]["orders"],{"600":"order","1800":"balance"})
        order=state["positions"][0]
        self.assertEqual((order["amount"],order["signal"]["params"]["Lots"],state["balance"]),(15.63,15.63,14.37))
        self.settings({"strategy_amounts":{"resonance":100}})
        self.record(self.slot+10*MINUTE,direction=None,price="101",last="101",config=config)
        self.assertEqual(self.ledger.order_page("history",1,10,kind="resonance")["summary"]["pnl"],12.50)

    def test_first_packet_only_and_shared_daily_cap(self):
        self.settings({"resonance_enabled":True,"target_daily":1})
        self.record(delay=1700)
        self.assertEqual(self.ledger.state()["resonance_last"]["BTCUSDT"]["status"], "missed_open")
        self.record()
        self.assertFalse(self.ledger.state()["positions"])
        self.record(self.slot+MINUTE,last="101")
        self.assertEqual(self.ledger.state()["resonance_last"]["BTCUSDT"]["status"], "price_moved")
        self.record(self.slot+2*MINUTE)
        self.assertEqual(self.ledger.state()["resonance_last"]["BTCUSDT"]["orders"],{"600":"order","1800":"daily_cap"})
        self.clock = self.slot+2*MINUTE+500
        self.settings({"resonance_enabled":False})
        self.settings({"resonance_enabled":True})
        self.record(self.slot+MINUTE)
        self.assertEqual(len(self.ledger.state()["positions"]),1)

    def test_missing_minute_waits_then_uses_immediately_preceding_close(self):
        self.settings({"resonance_enabled":True})
        self.record()
        target=self.slot+10*MINUTE
        _fallback(self.ledger,MemoryCandles([{"time":target-3*MINUTE,"open":101}]),target+4*MINUTE)
        self.assertEqual(len(self.ledger.state()["positions"]),2)
        bars=[{"time":target-3*MINUTE,"open":101},{"time":target+3*MINUTE,"open":102}]
        _fallback(self.ledger,MemoryCandles(bars),target+4*MINUTE)
        self.assertEqual(len(self.ledger.state()["positions"]),2)
        bars.append({"time":target-MINUTE,"open":102,"close":99})
        _fallback(self.ledger,MemoryCandles(bars),target+4*MINUTE)
        _fallback(self.ledger,MemoryCandles(bars),target+4*MINUTE)
        result=self.ledger.order_page("history",1,100,kind="resonance")
        self.assertEqual((result["summary"]["voids"],result["summary"]["pnl"]), (0,-250))
        self.assertEqual((result["items"][0]["exit_quote_time"],result["items"][0]["exit_price"]),
                         (target-1,99))
        self.assertIn("前一分钟收盘价",result["items"][0]["exit_price_basis"])
        self.assertEqual(len(self.ledger.state()["positions"]),1)

    def test_real_rollover_uses_confirmed_previous_close_only(self):
        self.settings({"resonance_enabled":True})
        params = Params()
        bars=[]
        e=Events(params)
        price=100.0
        rng=random.Random(1234)
        for i in range(240):
            price += rng.uniform(-.9,.9)
            ts=self.slot+i*MINUTE
            bar={"time":ts,"open":price,"high":price+1,"low":price-1,"close":price}
            bars.append(bar)
            e.on_close(ts, price,price+1,price-1,price)
            if e.event_direction(ts+MINUTE):
                break
        target=ts+MINUTE
        expected=e.event_direction(target)
        self.assertIn(expected,("up","down"))
        stream=MinuteStream(self.ledger,"ETHUSDT",_read_config(self.ledger),lambda:target-800)
        stream.seed(bars[:-1])
        stream.observe([price,price+1,price-1,price,ts],target-980)
        stream.observe([99,99,99,99,target],target+19)
        positions=self.ledger.state()["positions"]
        self.assertEqual(len(positions),2)
        self.assertTrue(all(o["direction"]==expected and o["entry_price"]==99 and o["entry_time"]==target for o in positions))


if __name__ == "__main__":
    unittest.main()
