"""Entry point for the Windows scheduled tasks installed by Install.ps1."""
import argparse
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("job", choices=["paper", "admin", "ios", "consensus", "index-history", "binance-history"])
    parser.add_argument("data", type=Path)
    args = parser.parse_args()
    data = args.data.resolve(strict=True)
    logs = data / "logs"
    logs.mkdir(exist_ok=True)
    handler = RotatingFileHandler(logs / (args.job + ".log"), maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(message)s")
    sys.path.insert(0, str(ROOT / "windows"))
    sys.path.insert(0, str(ROOT / "ops"))
    if args.job == "ios":
        import runpy
        sys.argv = [str(ROOT / "windows" / "ios_service.py")]
        runpy.run_path(sys.argv[0], run_name="__main__")
    elif args.job == "index-history":
        from archive_index_ticks import collect
        count = collect(data / "paper/ledger.sqlite", data / "history/hibt-seconds.sqlite", time.time_ns() // 1_000_000)
        logging.info("Stored %d historical index prices", count)
    elif args.job == "binance-history":
        from collect_binance_seconds import main as collect_seconds
        sys.argv = [sys.argv[0], "watch", "--db", str(data / "history/binance-spot-seconds.sqlite")]
        collect_seconds()
    else:
        from run_arc import main as run
        run(["--component", args.job, "--data", str(data)])


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logging.exception("Task failed")
        raise SystemExit(1)
