"""只读核对首次 250 U 迁移前后的冻结账本。金额单位为 USDT 分。"""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3


def require(condition, message):
    if not condition:
        raise ValueError(message)


def settlement(status, stake, rate):
    if status == "win":
        return (stake * rate + 500) // 1000
    return {"loss": -stake, "tie": 0, "void": 0, "pending": None, "open": None}[status]


def verify_reset_cash(old_account, new_account, flows, reset, ambiguous):
    """重放最近绝对调账之后的两组现金流；用旧余额区分可能迟到的回款。"""
    previous, expected = reset + flows[0], reset + flows[1]
    residual = old_account["available"] - previous
    if residual == 0:
        require(all(old > 0 or current == 0 for old, current in ambiguous), "无法识别零金额迟到回款")
    elif residual == sum(old for old, _ in ambiguous):
        expected += sum(current for _, current in ambiguous)
    else:
        raise ValueError("旧余额无法唯一确认调账前的成交在哪个时点入账")
    require(new_account["available"] == expected, "重放调账后的现金流与新账户余额不符")


def check(before, after):
    old_uri = Path(before).resolve(strict=True).as_uri() + "?mode=ro"
    new_uri = Path(after).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(new_uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("ATTACH DATABASE ? AS prior", (old_uri,))
        db.execute("BEGIN")
        for schema in ("main", "prior"):
            require(db.execute(f"PRAGMA {schema}.quick_check").fetchone()[0] == "ok", "SQLite quick_check 未通过")
        def equal_rows(table, columns="*"):
            current = f'SELECT {columns} FROM main."{table}"'
            original = f'SELECT {columns} FROM prior."{table}"'
            for left, right in ((current, original), (original, current)):
                require(not db.execute(left + " EXCEPT " + right + " LIMIT 1").fetchone(), table + " 内容不符")
        tables = {row[0] for row in db.execute("SELECT name FROM prior.sqlite_master WHERE type='table'")}
        for table in tables - {"account", "orders", "desktop_order_revision", "paper_reprice_audit", "sqlite_sequence"}:
            equal_rows(table)
        previous_audits = 0
        if "paper_reprice_audit" in tables:
            missing = db.execute("SELECT * FROM prior.paper_reprice_audit EXCEPT SELECT * FROM main.paper_reprice_audit LIMIT 1")
            require(not missing.fetchone(), "上次历史重算审计记录不符")
            previous_audits = db.execute("SELECT COUNT(*) FROM prior.paper_reprice_audit").fetchone()[0]
        require(db.execute("SELECT COUNT(*) FROM main.paper_reprice_audit").fetchone()[0] == previous_audits + 1,
                "历史重算应恰好产生一条审计记录")
        def stable_fields(table, excluded):
            return ",".join('"' + row[1] + '"' for row in db.execute(f"PRAGMA prior.table_info({table})")
                            if row[1] not in excluded)
        equal_rows("orders", stable_fields("orders", {"amount", "payout", "pnl", "signal_json"}))
        equal_rows("account", stable_fields("account", {"available", "pnl", "resonance_params", "default_amount"}))
        old = db.execute("SELECT * FROM prior.account WHERE id=1").fetchone()
        new = db.execute("SELECT * FROM main.account WHERE id=1").fetchone()
        require(new["default_amount"] == 25000, "手动默认本金不符")
        if "resonance_params" in old.keys():
            require(dict(json.loads(old["resonance_params"]), Lots=250) == json.loads(new["resonance_params"]),
                    "共振设置不符")
        original_stakes = dict(db.execute("SELECT id,amount FROM prior.orders"))
        require(dict(db.execute("SELECT order_id,original_amount FROM paper_stake250_history")) == original_stakes,
                "迁移前的本金快照不符")
        originals = {row["id"]: row for row in db.execute("SELECT * FROM prior.orders")}
        reversals = {row["order_id"]: row for row in db.execute("SELECT * FROM manual_order_reversal")}
        receipts = dict(db.execute("SELECT batch_id,applied_ms FROM historical_replay_receipt")) if (
            "historical_replay_receipt" in tables
        ) else {}
        reset = db.execute("SELECT changed_at,new_available FROM balance_audit ORDER BY id DESC LIMIT 1").fetchone()
        cutoff = reset["changed_at"] if reset else None
        locked = [0, 0]
        profit = [0, 0]
        flows = [0, 0]
        ambiguous = []
        changed_terms = Counter()
        changed_sources = Counter()
        changed_revisions = set()
        for row in db.execute("SELECT * FROM main.orders"):
            original = originals[row["id"]]
            term, source = row["duration_sec"], row["auto_kind"] or row["source"]
            rate = {600: 800, 1800: 850}.get(term, original["payout"])
            rev = reversals.get(row["id"])
            status = rev["original_status"] if rev else row["status"]
            earned = settlement(status, 25000, rate)
            require((row["amount"], row["payout"], row["pnl"]) == (25000, rate, earned),
                    "逐笔本金、支付率或盈亏不符")
            if row["auto_kind"] == "resonance" and original["signal_json"]:
                signal = json.loads(original["signal_json"])
                signal.setdefault("params", {})["Lots"] = 250
                require(signal == json.loads(row["signal_json"]), "共振信号参数不符")
            else:
                require(row["signal_json"] == original["signal_json"], "其他信号资料发生变化")
            if any(row[k] != original[k] for k in ("amount","payout","pnl","signal_json")):
                changed_terms[term] += 1
                changed_sources[source] += 1
                if row["source"] == "auto" and source in ("factor7", "meeting_mfpi"):
                    changed_revisions.add(row["id"])
            payouts = []
            opened = status in ("pending", "open")
            for i, record in enumerate((original, row)):
                pnl = record["pnl"] or 0
                stake = record["amount"]
                if not rev:
                    profit[i] += pnl
                    if opened:
                        locked[i] += stake
                if cutoff is None:
                    continue
                if source == "factor7_replay":
                    batch = json.loads(record["signal_json"])["batch_id"]
                    if receipts[batch] > cutoff:
                        flows[i] += pnl
                    continue
                if record["created_at"] > cutoff:
                    flows[i] -= stake
                if not opened:
                    earliest = record["entry_time"] if status == "void" and record["entry_price"] is None else record["expire_time"]
                    if record["created_at"] > cutoff or earliest > cutoff:
                        flows[i] += stake + pnl
                    elif rev is None or rev["reversed_at"] > cutoff:
                        payouts.append(stake + pnl)
                if rev and rev["reversed_at"] > cutoff:
                    flows[i] += stake if opened else -pnl
            if payouts:
                ambiguous.append(tuple(payouts))
        require(new["pnl"] - old["pnl"] == profit[1] - profit[0], "累计盈亏差额不符")
        if reset:
            verify_reset_cash(old, new, flows, reset["new_available"], ambiguous)
        else:
            require(new["available"] + locked[1] - old["available"] - locked[0] == profit[1] - profit[0],
                    "账户权益差额不符")
        if "desktop_order_revision" in tables:
            equal_rows("desktop_order_revision","order_id,kind")
            changed = set()
            for oid, new_seq, old_seq in db.execute("""SELECT r.order_id,r.seq,o.seq FROM main.desktop_order_revision r
                    JOIN prior.desktop_order_revision o USING(order_id) WHERE o.seq<>r.seq"""):
                require(new_seq > old_seq, "桌面订单更新游标未前移")
                changed.add(oid)
            require(changed == changed_revisions, "桌面订单更新的范围不符")
        return dict(orders=len(originals), changed_orders=sum(changed_terms.values()),
                    changed_by_duration_seconds=dict(changed_terms), changed_by_source=dict(changed_sources),
                    available_before_cents=old["available"], available_after_cents=new["available"],
                    locked_before_cents=locked[0], locked_after_cents=locked[1],
                    pnl_before_cents=old["pnl"], pnl_after_cents=new["pnl"],
                    revoked_orders=len(reversals), absolute_reset_checked=bool(reset))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    print(json.dumps(check(args.before, args.after), ensure_ascii=False))
