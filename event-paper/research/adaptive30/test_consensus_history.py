import unittest

import check_consensus as research


class HistoricalCrosscheck(unittest.TestCase):
    def test_frozen_prices_and_rates_reconcile(self):
        result=research.check(research.HERE/"consensus_admissions.json",research.HERE/"consensus_seconds.json")
        saved=research.read(research.HERE/"consensus_hibt.json")
        self.assertEqual(result,saved)
        self.assertEqual(len(result["rows"]),22)
        totals=result["summary"]
        self.assertEqual(totals["hibt_m1"]["wins"]+totals["hibt_m1"]["losses"],22)
        self.assertEqual(totals["hibt_m1"]["ledger_payout_net_u"],-1337.5)
        self.assertEqual(totals["hibt_m1"]["net_u"],-1337.5)
        self.assertEqual(totals["hibt_exact_second"]["paired"],0)
        self.assertIsNone(totals["hibt_exact_second"]["net_u"])
        for row in result["rows"]:
            self.assertEqual(row["entry_ms"]-row["signal_ms"],60000)
            self.assertEqual(row["settlement_ms"]-row["entry_ms"],1800000)
            self.assertIsNone(row["second"]["entry"])
            self.assertIsNone(row["second"]["settlement"])

    def test_unknown_side_is_never_filled(self):
        self.assertEqual(research.outcome("6.3",None,1),"unknown")
        self.assertEqual(research.outcome(None,"6.3",-1),"unknown")
        self.assertEqual(research.outcome("6.3","6.30",1),"tie")
        self.assertEqual(research.outcome("6.1","6.01",-1),"win")


if __name__=="__main__":
    unittest.main()
