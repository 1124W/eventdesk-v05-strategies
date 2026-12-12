"""旧版 250 U 一次性迁移。重试只复核 v1 快照中的订单，新版策略本金沿用各笔入账值。"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from ledger import MIN_MANUAL_CENTS, MAX_MANUAL_CENTS, TERM_PAYOUTS, now_ms

# v1 历史快照必须使用创建时的迁移金额，不能跟随新版开仓默认值。
PAPER_STAKE_U = 250
PAPER_STAKE_CENTS = PAPER_STAKE_U * 100
POLICY = "all-existing-250U_auto-250U_manual-5-2000U_v1"


def result_pnl(status, amount, rate):
    if status == "win":
        return (amount * rate + 500) // 1000
    if status == "loss":
        return -amount
    if status in ("tie", "void"):
        return 0
    if status in ("pending", "open"):
        return None
    raise ValueError(f"无法识别历史订单状态 {status!r}")


def account_totals(db):
    available, pnl = db.execute("SELECT available,pnl FROM account WHERE id=1").fetchone()
    locked, order_pnl, count = db.execute("""SELECT
        COALESCE(SUM(CASE WHEN status IN ('pending','open') THEN amount END),0),
        COALESCE(SUM(CASE WHEN status!='revoked' THEN pnl END),0),COUNT(*) FROM orders""").fetchone()
    return dict(available=available, locked=locked, equity=available+locked, pnl=pnl,
                order_pnl=order_pnl, orders=count)


def adjustments(db):
    changes = []
    pnl_delta = locked_delta = 0
    has_snapshot = bool(db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_stake250_history'"
    ).fetchone())
    # 已支持独立本金的账本无需首次 v1 固定金额迁移，也不能把当下订单误作旧快照。
    columns = {row["name"] for row in db.execute("PRAGMA table_info(account)")}
    first_run = not has_snapshot and "strategy_amounts" not in columns
    history = {r[0] for r in db.execute("SELECT order_id FROM paper_stake250_history")} if has_snapshot else set()
    for row in db.execute("""SELECT o.id,o.status,r.original_status,o.auto_kind,o.duration_sec,
        o.amount,o.payout,o.pnl,o.signal_json FROM orders o LEFT JOIN manual_order_reversal r
        ON r.order_id=o.id ORDER BY o.id"""):
        if not first_run and row["id"] not in history:
            if not MIN_MANUAL_CENTS <= row["amount"] <= MAX_MANUAL_CENTS:
                raise ValueError(f"快照范围外订单 {row['id']} 本金越界，需核对交易记录")
            continue
        status = row["original_status"] if row["status"] == "revoked" else row["status"]
        rate = TERM_PAYOUTS.get(row["duration_sec"], row["payout"])
        resonance = row["auto_kind"] == "resonance"
        amount = PAPER_STAKE_CENTS
        pnl = result_pnl(status, amount, rate)
        if (pnl is None) != (row["pnl"] is None):
            raise ValueError(f"订单 {row['id']} 的结算状态和账面盈亏不符")
        signal_json = row["signal_json"]
        if resonance and signal_json:
            signal = json.loads(signal_json)
            params = signal.setdefault("params", {})
            if params.get("Lots") != PAPER_STAKE_U:
                params["Lots"] = PAPER_STAKE_U
                signal_json = json.dumps(signal, ensure_ascii=False, separators=(",", ":"))
        if (amount,rate,pnl,signal_json) == (row["amount"],row["payout"],row["pnl"],row["signal_json"]):
            continue
        changes.append((amount,rate,pnl,signal_json,row["id"]))
        # 撤销单已冲回；仅隐藏的历史单仍已记入账户。以前的手工调账保留原始记录。
        if row["status"] != "revoked" and pnl is not None:
            pnl_delta += pnl - row["pnl"]
        if row["status"] in ("pending", "open"):
            locked_delta += amount - row["amount"]
    return changes, pnl_delta, locked_delta, first_run


def available_adjustment(db, changes, pnl_delta, locked_delta):
    """只调整最后一次绝对设定可用余额之后实际入账的现金流。"""
    reset = db.execute("SELECT changed_at,new_available FROM balance_audit ORDER BY id DESC LIMIT 1").fetchone()
    if not reset:
        return pnl_delta - locked_delta
    if not changes:
        return 0
    cutoff, reset_balance = reset
    revised = {order_id: (amount, pnl) for amount, _, pnl, _, order_id in changes}
    receipts = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='historical_replay_receipt'").fetchone():
        receipts = dict(db.execute("SELECT batch_id,applied_ms FROM historical_replay_receipt"))
    known_cash = correction = 0
    undated = []
    for row in db.execute("""SELECT o.id,o.created_at,o.entry_time,o.expire_time,o.entry_price,o.status,
        o.amount,o.pnl,o.auto_kind,o.signal_json,r.reversed_at,r.original_status
        FROM orders o LEFT JOIN manual_order_reversal r ON r.order_id=o.id"""):
        amount, pnl = row["amount"], row["pnl"]
        new_amount, new_pnl = revised.get(row["id"], (amount, pnl))
        stake_change = new_amount - amount
        profit_change = (new_pnl or 0) - (pnl or 0)
        if row["auto_kind"] == "factor7_replay":
            # 回放订单的开仓日是研究样本日期，导入时才一次性把净盈亏计入账户。
            batch = json.loads(row["signal_json"] or "{}").get("batch_id")
            if batch not in receipts:
                raise ValueError(f"回放订单 {row['id']} 缺少批次入账时间，无法核对重设后的余额")
            if receipts[batch] > cutoff:
                known_cash += pnl
                correction += profit_change
            continue
        created_after = row["created_at"] > cutoff
        if created_after:
            known_cash -= amount
            correction -= stake_change
        reversed_at = row["reversed_at"]
        status = row["original_status"] if row["status"] == "revoked" else row["status"]
        if status not in ("pending", "open"):
            # 目标报价时间给出最早结算时刻。离线补结算可能晚于到期时间。
            earliest = row["entry_time"] if status == "void" and row["entry_price"] is None else row["expire_time"]
            receipt, receipt_change = amount + pnl, stake_change + profit_change
            if created_after or earliest > cutoff:
                known_cash += receipt
                correction += receipt_change
            elif reversed_at is None or reversed_at > cutoff:
                if receipt or receipt_change:
                    undated.append((receipt, receipt_change))
        if reversed_at is not None and reversed_at > cutoff:
            if status in ("pending", "open"):
                known_cash += amount
                correction += stake_change
            else:
                known_cash -= pnl
                correction -= profit_change
    if any(change for _, change in undated):
        # 老账本没有存实际结算时间。用当前余额反推重设后到账的旧本金和盈利。
        # 退款与胜单回款非负，合计为零或全部到账时可唯一判定其位于重设的哪一侧。
        observed = db.execute("SELECT available FROM account WHERE id=1").fetchone()[0]
        remaining_cash = observed - reset_balance - known_cash
        if remaining_cash == sum(cash for cash, _ in undated) and all(cash > 0 for cash, change in undated if change):
            correction += sum(change for _, change in undated)
        elif remaining_cash or any(cash <= 0 and change for cash, change in undated):
            raise ValueError("余额重设前后的旧订单缺少实际结算时间，无法唯一核对可用余额；已取消迁移")
    return correction


def run(path, mode):
    if mode not in ("preview","apply","verify"):
        raise ValueError("未知操作")
    writing = mode == "apply"
    uri = Path(path).resolve().as_uri() + ("?mode=rw" if writing else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
        before = account_totals(db)
        changes, pnl_delta, locked_delta, first_run = adjustments(db)
        available_delta = available_adjustment(db, changes, pnl_delta, locked_delta)
        update_params = False
        if first_run and any(column["name"] == "resonance_params" for column in db.execute("PRAGMA table_info(account)")):
            params = json.loads(db.execute("SELECT resonance_params FROM account WHERE id=1").fetchone()[0])
            if params.get("Lots") != PAPER_STAKE_U:
                params["Lots"] = PAPER_STAKE_U
                update_params = True
        manual_default = db.execute("SELECT default_amount FROM account WHERE id=1").fetchone()[0]
        update_default = first_run and manual_default != PAPER_STAKE_CENTS
        if not first_run and not MIN_MANUAL_CENTS <= manual_default <= MAX_MANUAL_CENTS:
            raise ValueError("手动默认本金越界，请核对设置")
        after = dict(before, available=before["available"]+available_delta,
                     locked=before["locked"]+locked_delta, equity=before["equity"]+available_delta+locked_delta,
                     pnl=before["pnl"]+pnl_delta, order_pnl=before["order_pnl"]+pnl_delta)
        result = dict(mode=mode, changed_orders=len(changes), changed_settings=update_params or update_default,
                      policy_snapshot_required=first_run, changed_manual_default=update_default,
                      pnl_delta_cents=pnl_delta, locked_delta_cents=locked_delta,
                      available_delta_cents=available_delta, before_cents=before,
                      after_cents=after, applied=False)
        if writing and (first_run or changes or update_params):
            if after["available"] < 0:
                raise ValueError("重算后余额不足以冻结现有仓位，已取消整个迁移")
            if first_run:
                # 用订单 ID 冻结迁移范围。此后所有策略和手动订单均保留各自的原始本金和信号。
                db.execute("""CREATE TABLE paper_stake250_history(
                    order_id TEXT PRIMARY KEY REFERENCES orders(id), original_amount INTEGER NOT NULL)""")
                db.execute("INSERT INTO paper_stake250_history SELECT id,amount FROM orders")
            db.executemany("UPDATE orders SET amount=?,payout=?,pnl=?,signal_json=? WHERE id=?", changes)
            db.execute("UPDATE account SET available=?,pnl=? WHERE id=1", (after["available"],after["pnl"]))
            if update_params:
                db.execute("UPDATE account SET resonance_params=? WHERE id=1",
                           (json.dumps(params, separators=(",",":")),))
            if update_default:
                db.execute("UPDATE account SET default_amount=? WHERE id=1", (PAPER_STAKE_CENTS,))
            if account_totals(db) != after or adjustments(db)[0]:
                raise ValueError("重新核对余额、冻结金额及逐单盈亏失败，已取消整个迁移")
            result["applied"] = True
            db.execute("""CREATE TABLE IF NOT EXISTS paper_reprice_audit(
                id INTEGER PRIMARY KEY, applied_at INTEGER NOT NULL, policy TEXT NOT NULL,
                summary TEXT NOT NULL)""")
            db.execute("INSERT INTO paper_reprice_audit(applied_at,policy,summary) VALUES(?,?,?)",
                       (now_ms(),POLICY,json.dumps(result,sort_keys=True)))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("preview","apply","verify"))
    parser.add_argument("--db", required=True, type=Path)
    args = parser.parse_args()
    result = run(args.db, args.mode)
    print(json.dumps(result, indent=2))
    return int(args.mode == "verify" and bool(result["changed_orders"] or result["changed_settings"]
                                               or result["policy_snapshot_required"]))


if __name__ == "__main__":
    raise SystemExit(main())
