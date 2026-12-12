"""Run the Arc Paper API, web admin, or one scheduled consensus observation on Windows."""
import argparse
import logging
import os
from pathlib import Path
import secrets
import signal
import sys
import threading


PROJECT = Path(__file__).resolve().parents[1]


def port_number(text):
    port = int(text)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("The port must be between 1 and 65535.")
    return port


def run_admin(args, research, reports):
    sys.path.insert(0, str(PROJECT / "admin_web"))
    from admin_server import AdminHTTP, Upstream

    os.environ.update({
        "ARC_ADMIN_RESEARCH": str(reports / "summary_web.json"),
        "ARC_ADMIN_STRATEGY_COMPARISON": str(reports / "comparison.json"),
        "ARC_ADMIN_NEWS_RESEARCH": str(reports / "news_research.json"),
        "ARC_ADMIN_RESEARCH_ORDERS": str(research / "research_orders.sqlite"),
        "ARC_ADMIN_TREE_RESEARCH": str(research / "tree_research.sqlite"),
        "ARC_ADMIN_TIMING_TRADES": str(research / "timing_trades.sqlite"),
    })
    with AdminHTTP(args.admin_port, Upstream(args.paper_port), public_origin=args.origin) as service:
        def stop(_signal, _frame):
            threading.Thread(target=service.shutdown, daemon=True).start()

        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)
        logging.info("Web administration listening on 127.0.0.1:%d", service.server_port)
        service.serve_forever(poll_interval=0.5)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--component", choices=("paper", "admin", "consensus"), required=True)
    parser.add_argument("--data", type=Path, required=True, help="Root directory of the restored databases")
    parser.add_argument("--research", type=Path, help="Research SQLite directory (default: DATA/research)")
    parser.add_argument("--reports", type=Path, default=PROJECT / "admin_web", help="Research JSON directory")
    parser.add_argument("--paper-port", type=port_number, default=18746)
    parser.add_argument("--admin-port", type=port_number, default=18747)
    parser.add_argument("--origin", default="https://paper.example.com", help="Public HTTPS admin origin")
    args = parser.parse_args(argv)
    if args.admin_port == args.paper_port:
        parser.error("The admin and paper API must use different ports.")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sys.path.insert(0, str(PROJECT))
    data = args.data.resolve()
    ledger = data / "paper" / "ledger.sqlite"
    consensus = data / "consensus"
    if args.component == "admin":
        run_admin(args, (args.research or data / "research").resolve(), args.reports.resolve())
    elif args.component == "paper":
        if not ledger.is_file() or ledger.stat().st_size == 0:
            if not os.environ.get("ARC_INITIAL_PASSWORD"):
                parser.error("Restore DATA/paper/ledger.sqlite or set ARC_INITIAL_PASSWORD to create a new account.")
            ledger.parent.mkdir(parents=True, exist_ok=True)
        # Restored ledgers keep their account. Never initialize an incomplete ledger with a public default.
        if not os.environ.get("ARC_INITIAL_PASSWORD"):
            os.environ["ARC_INITIAL_PASSWORD"] = secrets.token_urlsafe(32)
        os.environ["ARC_CONSENSUS_SNAPSHOT"] = str(consensus / "latest.json")
        sys.path.insert(0, str(PROJECT / "server"))
        from server import main as run_paper
        run_paper(["--host", "127.0.0.1", "--port", str(args.paper_port), "--db", str(ledger)])
    else:
        from consensus30.worker import main as observe
        observe(["--state-dir", str(consensus), "--ledger", str(ledger),
                 "--archive", str(data / "history" / "hibt-seconds.sqlite")])


if __name__ == "__main__":
    main()
