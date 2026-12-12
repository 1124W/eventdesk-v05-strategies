import csv
import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from trend import main


class TrendCLITests(unittest.TestCase):
    def test_single_file_manifest_and_at_open_halt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / "hibt-BTCUSDT-1m.csv.gz"
            prices = [100] * 8 + [104, 104, 105, 106, 107, 111, 104, 103, 102]
            with gzip.open(file, "wt", encoding="ascii", newline="") as stream:
                w = csv.writer(stream)
                w.writerow(("ts", "open", "high", "low", "close"))
                for i, c in enumerate(prices):
                    # 第 9 分钟开盘时并不知道其最终是一字柱。
                    spread = 0 if i == 9 else 1
                    w.writerow((i * 60_000, c, c + spread, c - spread, c))
            params = root / "params.json"
            params.write_text(json.dumps(dict(BollLen=3, CciLen=3, MacdFast=2, MacdSlow=4,
                                              MacdSignal=2, MaShort=3, MaLong=5, Lots=2.5)))
            manifest = {"end_utc": "1970-01-01T00:17:00Z", "datasets": [{
                "file": file.name, "sha256": hashlib.sha256(file.read_bytes()).hexdigest(), "count": len(prices)
            }]}
            (root / "inputs.json").write_text(json.dumps(manifest), encoding="utf-8")
            output = root / "fills.csv"

            for source in (file, root):
                main(["--inputs", str(source), "--params", str(params), "--out", str(output)])
                with output.open(encoding="utf-8", newline="") as f:
                    rows = list(csv.DictReader(f))
                self.assertEqual([(r["action"], int(r["time_ms"]), float(r["price"]), float(r["lots"])) for r in rows],
                                 [("open_long", 9*60_000, 104, 2.5), ("close_long", 16*60_000, 102, 2.5)])
                self.assertEqual(rows[0]["dataset"], file.name)
                self.assertEqual(rows[0]["time_utc"], "1970-01-01T00:09+00:00")

            blocked = root / "blocked.csv"
            blocked.write_text(f"dataset,ts\n{file.name},{9 * 60_000}\n", encoding="utf-8")
            main(["--inputs", str(file), "--params", str(params), "--blocked-opens", str(blocked), "--out", str(output)])
            with output.open(encoding="utf-8", newline="") as f:
                self.assertEqual(list(csv.DictReader(f)), [])
            previous = output.read_bytes()
            manifest["datasets"][0]["count"] += 1
            (root / "inputs.json").write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "行数"):
                main(["--inputs", str(root), "--params", str(params), "--out", str(output)])
            self.assertEqual(output.read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
