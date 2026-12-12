"""Read-only research catalog, settlement curves and paginated archival orders.

The simulator ledger is never opened here. The timing archive contains earlier
30-minute payout assumptions. Its historical outcomes are valued at the current rate.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs

from admin_store import AdminError

BJ = timezone(timedelta(hours=8))
MAX_MS = 253402300799999
VERSION = "research-dashboard-v1"
PREFERRED_FACTOR_RUN = "minute_fullhistory:BTCUSDT:factor_mix:h30:c1:delay0"
MARKETS = {"spot": "Binance 现货价格代理", "hibt": "HiBT 指数价格代理"}
MODELS = {"library": "原分市况策略", "factor_mix": "七因子组合",
          "tree": "单决策树", "forest": "随机森林", "boost": "梯度提升树",
          "mfpi": "MFPI 四头线性模型", "router": "震荡/趋势路由"}
REGIMES = {"all", "bull", "bear", "range", "unknown", "trend", "shock"}
DIRECTIONS = {"all", "up", "down"}
OUTCOMES = {"all", "win", "loss", "tie", "unknown"}
SCHEME_LABELS = {"first_m5": "空仓时每 5 分钟检查",
                 **{f"grid_{n:02d}": f":{n:02d} / :{n+30:02d}" for n in range(0, 30, 5)}}
COMMON_LIMITATIONS = [
    "本页是独立历史研究归档，不是账户账本或真实成交收益。",
    "历史已被反复研究，不属于从未接触的未来市场验证。",
    "曲线按所选订单的结算时间累计已知净盈亏，从零开始，不包含初始余额、充值或复利。",
    "未知结果保持缺失；已知盈亏合计及曲线不代表包含未知结果的完整收益。",
    "时间筛选按入场北京时间日期；选中订单的结算可能晚于筛选结束日。",
]


def connect_readonly(path):
    path = Path(path)
    # mode=ro is essential: absent archives must not silently create databases.
    db = sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return db


def parse_filters(raw):
    try:
        query = parse_qs(raw, strict_parsing=True, keep_blank_values=True,
                         max_num_fields=12) if raw else {}
    except ValueError:
        raise AdminError(400, "历史研究筛选参数无效")
    allowed = {"run_id", "market", "model", "regime", "direction", "outcome",
               "from", "to", "page", "size", "max_points"}
    if not set(query) <= allowed or any(len(v) != 1 for v in query.values()):
        raise AdminError(400, "历史研究筛选字段无效")
    result = {k: v[0] for k, v in query.items()}
    if not re.fullmatch(r"[A-Za-z0-9:_-]{1,160}", result.get("run_id", "")):
        raise AdminError(400, "请选择有效的研究方案")
    for key, options in (("market", MARKETS), ("model", MODELS),
                         ("regime", REGIMES), ("direction", DIRECTIONS),
                         ("outcome", OUTCOMES)):
        if key in result and result[key] not in options:
            raise AdminError(400, "历史研究筛选值无效")
    for key in ("regime", "direction", "outcome"):
        result.setdefault(key, "all")
    for key, default, low, high in (("page", 1, 1, 1_000_000),
                                    ("size", 20, 1, 100),
                                    ("max_points", 600, 32, 2000)):
        text = result.get(key, str(default))
        if (not text.isascii() or not text.isdigit() or len(text) > 7
                or not low <= int(text) <= high):
            raise AdminError(400, "历史研究分页或曲线点数无效")
        result[key] = int(text)
    for key in ("from", "to"):
        if key not in result:
            continue
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", result[key], flags=re.ASCII):
            raise AdminError(400, "时间需要使用北京时间 YYYY-MM-DD 日期")
        try:
            day = datetime.strptime(result[key], "%Y-%m-%d").replace(tzinfo=BJ)
            if key == "to":
                day += timedelta(days=1)
            value = int(day.timestamp()*1000)
        except (ValueError, OverflowError, OSError):
            raise AdminError(400, "历史研究时间边界无效")
        if not 0 <= value <= MAX_MS:
            raise AdminError(400, "历史研究时间边界无效")
        result["from_ms" if key == "from" else "to_exclusive_ms"] = value
    if ("from_ms" in result and "to_exclusive_ms" in result
            and result["from_ms"] >= result["to_exclusive_ms"]):
        raise AdminError(400, "筛选开始日期应不晚于结束日期")
    result["timezone"] = "Asia/Shanghai"
    result["time_basis"] = "entry_time; from/to are inclusive Beijing dates"
    return result


def outcome_sql(column="pnl_cents"):
    # Legacy archives have no explicit outcome field; sign is the stored rule.
    return f"CASE WHEN {column} IS NULL THEN 'unknown' WHEN {column}>0 THEN 'win' WHEN {column}<0 THEN 'loss' ELSE 'tie' END"


def _caps(regimes, directions):
    return {"regimes": sorted(set((regimes or "").split(",")) - {""}),
            "directions": ["up" if value == "1" else "down" for value in
                           sorted(set((directions or "").split(",")) - {""})],
            "outcomes": ["win", "loss", "tie", "unknown"],
            "date_timezone": "Asia/Shanghai", "date_basis": "entry",
            "curve_time_basis": "settlement"}


def feature_metadata(meta):
    """Expose only explicit audited feature metadata; never infer from a run name."""
    names = meta.get("feature_names")
    names = names if (isinstance(names, list) and names
                      and all(isinstance(name, str) and name for name in names)
                      and len(set(names)) == len(names)) else []
    count = meta.get("feature_count")
    valid_count = type(count) is int and 1 <= count <= 10000
    if names and (not valid_count or count == len(names)):
        return len(names), names
    if names and valid_count and count != len(names):
        return None, []
    return (count if valid_count else None), []


def research_coverage(meta):
    coverage=meta.get("coverage",{})
    start=coverage.get("start_ms") if isinstance(coverage,dict) else None
    end=coverage.get("end_exclusive_ms") if isinstance(coverage,dict) else None
    if type(start) is int and type(end) is int and 0<=start<end<=MAX_MS:
        return {"research_start_ms":start,"research_end_exclusive_ms":end,
                "research_time_basis":"audited metadata coverage; not first/last order"}
    return {"research_start_ms":None,"research_end_exclusive_ms":None,
            "research_time_basis":"unavailable; observed order bounds are separate"}


class ResearchDashboard:
    def __init__(self, timing_path, tree_path, library_path=None):
        self.timing_path = Path(timing_path)
        self.tree_path = Path(tree_path)
        self.library_path = Path(library_path) if library_path is not None else None

    def _library_catalog(self, db):
        market_map = {"spot_walk_forward": "spot", "hibt_transfer": "hibt"}
        rows = db.execute("""
            SELECT market, COUNT(*) total,
                   MIN(entry_time) first_entry_ms, MAX(entry_time) last_entry_ms,
                   MIN(expire_time) first_settlement_ms, MAX(expire_time) last_settlement_ms,
                   GROUP_CONCAT(DISTINCT regime) regimes,
                   GROUP_CONCAT(DISTINCT CASE WHEN direction='up' THEN '1' ELSE '-1' END) directions
            FROM research_orders GROUP BY market ORDER BY market
        """).fetchall()
        runs = []
        for row in rows:
            mapped = market_map.get(row["market"])
            if not mapped:
                continue
            label = ("原分市况策略 · Binance 现货 6 年滚动归档" if mapped == "spot"
                     else "原分市况策略 · HiBT 指数迁移归档")
            runs.append({
                "id": f"library:{mapped}:library:grid_00",
                "source": "library",
                "market": mapped,
                "model": "library",
                "scheme": "grid_00",
                "label": label,
                "symbol": "BTCUSDT",
                "horizon_minutes": 30,
                "cadence_minutes": 30,
                "delay_minutes": 0,
                "stake_u": 250,
                "payout_net": 0.853,
                "feature_count": None,
                "feature_names": [],
                "coverage": {k: row[k] for k in ("first_entry_ms", "last_entry_ms",
                             "first_settlement_ms", "last_settlement_ms")},
                "orders": row["total"],
                "capabilities": _caps(row["regimes"], row["directions"]),
                "price_basis": ("HiBT BTC 指数 M1 开盘价代理" if mapped == "hibt"
                                else "Binance BTCUSDT 现货 M1 开盘价代理"),
                "pnl_basis": "按归档逐笔结算净盈亏复算，每仓 250 U，胜单净赚 213.25 U，负单亏 250 U，缺价保留未知。",
                "limitations": COMMON_LIMITATIONS + [
                    "数据来自内置 research_orders.sqlite 历史研究归档，不代表实盘账户成交收益。",
                ],
            })
            runs[-1]["coverage"].update(research_coverage({}))
        return runs

    def _timing_catalog(self, db):
        rows = db.execute("""
            SELECT market,model,scheme,COUNT(*) total,MIN(entry_ms) first_entry_ms,
                   MAX(entry_ms) last_entry_ms,MIN(settlement_ms) first_settlement_ms,
                   MAX(settlement_ms) last_settlement_ms,
                   GROUP_CONCAT(DISTINCT regime) regimes,
                   GROUP_CONCAT(DISTINCT direction) directions
            FROM timing_trades GROUP BY market,model,scheme ORDER BY market,model,scheme
        """).fetchall()
        runs = []
        for row in rows:
            market, model, scheme = (row[k] for k in ("market", "model", "scheme"))
            if market not in MARKETS or model not in {"library", "factor_mix"} or scheme not in SCHEME_LABELS:
                continue
            runs.append({
                "id": f"timing:{market}:{model}:{scheme}", "source": "timing",
                "market": market, "model": model, "scheme": scheme,
                "label": f"{MODELS[model]} · {SCHEME_LABELS[scheme]}",
                "symbol": "BTCUSDT", "horizon_minutes": 30,
                "cadence_minutes": 5 if scheme == "first_m5" else 30,
                "delay_minutes": 0, "stake_u": 250, "payout_net": 0.85,
                "feature_count": None, "feature_names": [],
                "coverage": {k: row[k] for k in ("first_entry_ms", "last_entry_ms",
                             "first_settlement_ms", "last_settlement_ms")},
                "orders": row["total"], "capabilities": _caps(row["regimes"], row["directions"]),
                "price_basis": ("HiBT BTC 指数 M1 开盘价代理" if market == "hibt"
                                else "Binance BTCUSDT 现货 M1 开盘价代理"),
                "pnl_basis": "按归档逐笔胜负复算，每仓 250 U，30 分钟胜单按 85% 净赚 212.50 U，负单亏 250 U，平局退本，缺价保留未知。",
                "limitations": COMMON_LIMITATIONS + [
                    "实际可查询覆盖以本数据库逐笔时间为准，不能把旧摘要的计划结束日期视为已有订单。",
                    "没有目标平台指数逐秒报价或真实下单成交验证；不能据此认定实盘收益。",
                ],
            })
            runs[-1]["coverage"].update(research_coverage({}))
        return runs

    def _tree_catalog(self, db):
        rows = db.execute("""
            SELECT r.*,COUNT(t.trade_id) total,MIN(t.entry_ms) first_entry_ms,
                   MAX(t.entry_ms) last_entry_ms,MIN(t.settlement_ms) first_settlement_ms,
                   MAX(t.settlement_ms) last_settlement_ms,
                   GROUP_CONCAT(DISTINCT t.regime) regimes,
                   GROUP_CONCAT(DISTINCT t.direction) directions
            FROM research_runs r LEFT JOIN research_trades t USING(run_id)
            GROUP BY r.run_id ORDER BY r.run_id
        """).fetchall()
        runs = []
        for row in rows:
            if row["market"] not in MARKETS or row["model"] not in {"tree", "forest", "boost", "factor_mix", "mfpi", "router"}:
                continue
            meta = json.loads(row["metadata_json"])
            if not isinstance(meta, dict):
                raise ValueError("Research metadata must be an object")
            feature_count, feature_names = feature_metadata(meta)
            label = row["label"]
            preserve_label = (meta.get("study") == "meeting20261205"
                              and meta.get("display_label_preserved") is True)
            if row["model"] == "forest" and feature_count and not preserve_label:
                label = (f"随机森林 · {feature_count}因子 · 每{row['cadence_minutes']}分钟 · "
                         f"{row['horizon_minutes']}分钟到期")
                if row["delay_minutes"]:
                    label += f" · 延迟{row['delay_minutes']}分钟"
            if row["model"] == "forest" and not preserve_label:
                label += f" · 每仓{row['stake_u']:g}U"
                normalization = meta.get("capital_normalization", {})
                if isinstance(normalization, dict) and normalization.get("applied") is True:
                    label += f" · {row['stake_u']:g}U复算"
            limitations = COMMON_LIMITATIONS + meta.get("limitations", [])
            if meta.get("missing_price_reason") == "exchange_halt_exact_settlement_missing":
                limitations.append("2023-03-24 11:27–14:00 UTC 币安现货停盘，相关订单缺少对应结算价；保留未知结果，不能伪补价格。")
            run = {
                "id": row["run_id"], "source": "tree", "market": row["market"],
                "model": row["model"], "scheme": row["scheme"], "label": label,
                "feature_count": feature_count, "feature_names": feature_names,
                "symbol": row["symbol"], "cadence_minutes": row["cadence_minutes"],
                "delay_minutes": row["delay_minutes"], "horizon_minutes": row["horizon_minutes"],
                "stake_u": row["stake_u"], "payout_net": row["payout_net"],
                "coverage": {k: row[k] for k in ("first_entry_ms", "last_entry_ms",
                             "first_settlement_ms", "last_settlement_ms")},
                "orders": row["total"], "capabilities": _caps(row["regimes"], row["directions"]),
                "price_basis": meta.get("price_basis", "Binance BTCUSDT 现货 M1 开盘价代理，非指数秒级成交"),
                "pnl_basis": meta.get("pnl_basis", "源研究逐笔固定本金净盈亏，整数 cents 归档；不是账户账本"),
                "metadata": meta,
                "limitations": limitations,
            }
            if meta.get("study") == "meeting20261205":
                # Full protocol, monthly source tables and model importances are
                # retained in SQLite/assets. Do not resend them 104 times to the UI.
                display_keys = {"study", "variant", "variant_title", "feature_input_label",
                                "production_enabled", "prospective_validated", "status",
                                "window", "entry_rule", "source_model", "source_statistics"}
                run["metadata"] = {key: value for key, value in meta.items() if key in display_keys}
                run["metadata"]["fold_boundaries"] = [
                    {key: f[key] for key in ("fold", "test_start", "test_end", "last_cal_label_time")}
                    for f in meta.get("fold_boundaries", [])]
            run["coverage"].update(research_coverage(meta))
            runs.append(run)
        return runs

    def catalog(self):
        runs, sources = [], []
        catalog_specs = [
            ("timing", self.timing_path, self._timing_catalog),
            ("tree", self.tree_path, self._tree_catalog),
        ]
        if self.library_path is not None:
            catalog_specs.append(("library", self.library_path, self._library_catalog))
        for name, path, read in catalog_specs:
            try:
                with closing(connect_readonly(path)) as db:
                    group = read(db)
                runs.extend(group)
                sources.append({"id": name, "available": True, "runs": len(group)})
            except (sqlite3.Error, OSError, ValueError, TypeError):
                sources.append({"id": name, "available": False, "runs": 0,
                                "message": "此研究归档暂不可用"})
        latest_factor = sorted(run["id"] for run in runs
            if run["source"] == "tree" and run["model"] == "factor_mix"
            and run["market"] == "spot" and run["symbol"] == "BTCUSDT"
            and run["cadence_minutes"] == 1 and run["horizon_minutes"] == 30
            and run["delay_minutes"] == 0)
        default = (
            PREFERRED_FACTOR_RUN if PREFERRED_FACTOR_RUN in latest_factor
            else next((run["id"] for run in runs if run["id"] == "timing:spot:factor_mix:first_m5"),
                      next((run["id"] for run in runs if run["id"] == "library:spot:library:grid_00"),
                           runs[0]["id"] if runs else None))
        )
        return {
            "version": VERSION, "available": bool(runs), "runs": runs,
            "default_run_id": default, "sources": sources,
            "markets": [{"id": key, "label": label,
                         "models": sorted({r["model"] for r in runs if r["market"] == key})}
                        for key, label in MARKETS.items()],
            "models": [{"id": key, "label": label,
                        "markets": sorted({r["market"] for r in runs if r["model"] == key})}
                       for key, label in MODELS.items()],
            "filter_contract": {"from": "YYYY-MM-DD inclusive Beijing entry date",
                                "to": "YYYY-MM-DD inclusive Beijing entry date",
                                "page_size_max": 100, "curve_points_max": 2000},
        }

    def query(self, raw):
        filters = parse_filters(raw)
        catalog = self.catalog()
        run = next((r for r in catalog["runs"] if r["id"] == filters["run_id"]), None)
        if run is None:
            if not catalog["available"]:
                raise AdminError(503, "历史研究归档暂不可用")
            raise AdminError(404, "未找到这组研究方案，不会替换为其他市场或模型")
        if any(filters.get(key, run[key]) != run[key] for key in ("market", "model")):
            return {"version": VERSION, "available": False,
                    "reason": "unsupported_combination", "message": "该市场与模型组合没有对应研究数据",
                    "run": None, "filters": filters, "items": [], "total": 0,
                    "summary": None, "curve": {"points": [], "raw_points": 0,
                    "returned_points": 0, "downsampled": False},
                    "page": filters["page"], "size": filters["size"]}
        filters["market"], filters["model"] = run["market"], run["model"]
        if filters["regime"] != "all" and filters["regime"] not in run["capabilities"]["regimes"]:
            return self._empty(run, filters, "unsupported_regime")
        path = self.timing_path if run["source"] == "timing" else self.library_path if run["source"] == "library" else self.tree_path
        with closing(connect_readonly(path)) as db:
            return self._query_snapshot(db, run, filters)

    @staticmethod
    def _empty(run, filters, reason):
        return {"version": VERSION, "available": False, "reason": reason,
                "message": "这组研究没有此筛选能力，不能替换为其他数据",
                "run": run, "filters": filters, "items": [], "total": 0,
                "summary": None, "curve": {"points": [], "raw_points": 0,
                "returned_points": 0, "downsampled": False},
                "page": filters["page"], "size": filters["size"]}

    def _query_snapshot(self, db, run, filters):
        if run["source"] == "timing":
            base = ("SELECT CAST(entry_ms AS TEXT) trade_id,entry_ms signal_ms,entry_ms,settlement_ms,"
                    "direction,regime,entry_price,settlement_price,"
                    "CASE WHEN pnl_cents>0 THEN 21250 ELSE pnl_cents END pnl_cents,"
                    + outcome_sql() + " outcome,model_cutoff_ms,NULL p_up,NULL fold FROM timing_trades "
                    "WHERE market=? AND model=? AND scheme=?")
            args = [run["market"], run["model"], run["scheme"]]
        elif run["source"] == "library":
            raw_market = "spot_walk_forward" if run["market"] == "spot" else "hibt_transfer"
            base = ("SELECT id trade_id,entry_time signal_ms,entry_time entry_ms,expire_time settlement_ms,"
                    "CASE WHEN direction='up' THEN 1 ELSE -1 END direction,regime,entry_price,"
                    "exit_price settlement_price,"
                    "CASE WHEN pnl IS NULL THEN NULL ELSE CAST(ROUND(pnl * 100) AS INTEGER) END pnl_cents,"
                    "outcome,NULL model_cutoff_ms,NULL p_up,NULL fold FROM research_orders "
                    "WHERE market=?")
            args = [raw_market]
        else:
            base = ("SELECT trade_id,signal_ms,entry_ms,settlement_ms,direction,regime,entry_price,"
                    "settlement_price,pnl_cents,outcome,NULL model_cutoff_ms,p_up,fold "
                    "FROM research_trades WHERE run_id=?")
            args = [run["id"]]
        where = []
        for key in ("regime", "outcome"):
            if filters[key] != "all":
                where.append(f"{key}=?")
                args.append(filters[key])
        if filters["direction"] != "all":
            where.append("direction=?")
            args.append(1 if filters["direction"] == "up" else -1)
        for key, operator in (("from_ms", ">="), ("to_exclusive_ms", "<")):
            if key in filters:
                where.append("entry_ms"+operator+"?")
                args.append(filters[key])
        clause = " FROM (" + base + ") t" + (" WHERE "+" AND ".join(where) if where else "")
        summary = dict(db.execute("""
            SELECT COUNT(*) orders,
                   SUM(CASE WHEN outcome='win' THEN 1 ELSE 0 END) wins,
                   SUM(CASE WHEN outcome='loss' THEN 1 ELSE 0 END) losses,
                   SUM(CASE WHEN outcome='tie' THEN 1 ELSE 0 END) ties,
                   SUM(CASE WHEN outcome='unknown' THEN 1 ELSE 0 END) unknown,
                   COALESCE(SUM(pnl_cents),0) pnl_cents,
                   COUNT(DISTINCT date(entry_ms/1000,'unixepoch','+8 hours')) active_days,
                   SUM(CASE WHEN direction=1 THEN 1 ELSE 0 END) up_orders,
                   SUM(CASE WHEN direction=-1 THEN 1 ELSE 0 END) down_orders,
                   MIN(entry_ms) first_entry_ms,MAX(entry_ms) last_entry_ms,
                   MIN(settlement_ms) first_settlement_ms,MAX(settlement_ms) last_settlement_ms
        """ + clause, args).fetchone())
        for key in ("wins", "losses", "ties", "unknown", "up_orders", "down_orders"):
            summary[key] = summary[key] or 0
        decisive = summary["wins"]+summary["losses"]
        summary.update({
            "win_rate": summary["wins"]/decisive if decisive else None,
            "win_rate_basis": "wins / (wins + losses); ties and unknown excluded",
            "net_u": summary["pnl_cents"]/100,
            "known_pnl_complete": summary["unknown"] == 0,
            "pnl_basis": run["pnl_basis"],
            "selection_time_basis": "entry Beijing date; curve uses settlement time",
        })
        monthly_rows = db.execute("""
            SELECT strftime('%Y-%m',settlement_ms/1000,'unixepoch','+8 hours') month,
                   COUNT(*) orders,COALESCE(SUM(pnl_cents),0) pnl_cents,
                   SUM(CASE WHEN outcome='win' THEN 1 ELSE 0 END) wins,
                   SUM(CASE WHEN outcome='loss' THEN 1 ELSE 0 END) losses,
                   SUM(CASE WHEN outcome='tie' THEN 1 ELSE 0 END) ties,
                   SUM(CASE WHEN outcome='unknown' THEN 1 ELSE 0 END) unknown
        """ + clause + " GROUP BY month ORDER BY month", args).fetchall()
        by_month = {row["month"]: dict(row) for row in monthly_rows}
        monthly = []
        # The sparse meeting forest has two initial zero-order months. Preserve
        # the declared/selected coverage instead of starting the table in October.
        covered_months = []
        if run.get("metadata", {}).get("study") == "meeting20261205":
            coverage = run["coverage"]
            first = max(coverage["research_start_ms"], filters.get("from_ms", 0))
            stop = min(coverage["research_end_exclusive_ms"],
                       filters.get("to_exclusive_ms", MAX_MS))
            if first < stop:
                covered_months = [datetime.fromtimestamp(value/1000, BJ).strftime("%Y-%m")
                                  for value in (first, stop-1)]
        if by_month or covered_months:
            month = min([*by_month, *covered_months])
            last = max([*by_month, *covered_months])
            while month <= last:
                item = by_month.get(month, {"month": month, "orders": 0, "pnl_cents": 0,
                                           "wins": 0, "losses": 0, "ties": 0, "unknown": 0})
                decisive_month = item["wins"]+item["losses"]
                item.update(net_u=item["pnl_cents"]/100,
                            win_rate=item["wins"]/decisive_month if decisive_month else None,
                            known_pnl_complete=item["unknown"] == 0)
                monthly.append(item)
                year, number = map(int, month.split("-"))
                month = f"{year+1:04d}-01" if number == 12 else f"{year:04d}-{number+1:02d}"
        summary["monthly"] = monthly
        summary["monthly_time_basis"] = "selected orders grouped by settlement Beijing calendar month"
        settlements = db.execute("""
            SELECT settlement_ms,COALESCE(SUM(pnl_cents),0) delta_cents,
                   COUNT(*) orders,SUM(CASE WHEN outcome='unknown' THEN 1 ELSE 0 END) unknown
        """ + clause + " GROUP BY settlement_ms ORDER BY settlement_ms", args).fetchall()
        start = filters.get("from_ms", summary["first_entry_ms"])
        points, drawdown = settlement_curve(settlements, start)
        zero_covered=False
        if not points:
            declared_start=run["coverage"].get("research_start_ms")
            declared_end=run["coverage"].get("research_end_exclusive_ms")
            first=filters.get("from_ms",declared_start)
            stop=filters.get("to_exclusive_ms",declared_end)
            if (declared_start is not None and declared_end is not None and first is not None
                    and stop is not None and declared_start<=first<stop<=declared_end):
                points=[{"time_ms":first,"net_u":0,"drawdown_u":0,"settled_orders":0,
                         "unknown_orders":0,"kind":"origin"},
                        {"time_ms":stop-1,"net_u":0,"drawdown_u":0,"settled_orders":0,
                         "unknown_orders":0,"kind":"range_end"}]
                zero_covered=True
        elif "to_exclusive_ms" in filters and points[-1]["time_ms"]<filters["to_exclusive_ms"]-1:
            points.append({**points[-1],"time_ms":filters["to_exclusive_ms"]-1,"kind":"range_end"})
        assert not points or round(points[-1]["net_u"]*100) == summary["pnl_cents"]
        summary.update(drawdown)
        raw_count = len(points)
        points = downsample_curve(points, filters["max_points"], drawdown)
        page, size = filters["page"], filters["size"]
        rows = db.execute("SELECT *"+clause+" ORDER BY entry_ms DESC,trade_id DESC LIMIT ? OFFSET ?",
                          [*args, size, (page-1)*size]).fetchall()
        items = []
        for record in rows:
            item = dict(record)
            if run.get("metadata", {}).get("study") == "meeting20261205":
                detail = db.execute("SELECT confidence,er60,vol_ratio FROM meeting_signal_details "
                                    "WHERE run_id=? AND trade_id=?",
                                    (run["id"], item["trade_id"])).fetchone()
                if detail:
                    item.update(dict(detail))
                fold = next((f for f in run["metadata"].get("fold_boundaries", [])
                             if f["fold"] == item["fold"]), None)
                if fold:
                    item["model_cutoff_ms"] = fold["last_cal_label_time"]
            item["id"] = run["id"]+":"+item.pop("trade_id")
            item["direction"] = "up" if item["direction"] == 1 else "down"
            item["pnl_u"] = item["pnl_cents"]/100 if item["pnl_cents"] is not None else None
            items.append(item)
        return {
            "version": VERSION, "available": True, "run": run, "filters": filters,
            "summary": summary, "items": items, "total": summary["orders"],
            "page": page, "size": size,
            "curve": {"points": points, "raw_points": raw_count, "returned_points": len(points),
                      "downsampled": len(points) < raw_count,
                      "method": "bucket_min_max_plus_global_drawdown_extrema",
                      "net_basis": "known archived net U; initial point 0; no assumed PnL for unknown",
                      "time_basis": "settlement", "same_timestamp_rule": "sum simultaneous settlements before drawdown",
                      "has_orders":bool(summary["orders"]),
                      "audited_zero_order_interval":zero_covered,
                      "padding":"Known cumulative net stays flat outside selected settlement events; research coverage is disclosed separately",
                      "full_filtered_set": True},
        }


def settlement_curve(rows, start_ms):
    points = ([{"time_ms": start_ms, "net_u": 0, "drawdown_u": 0,
                "settled_orders": 0, "unknown_orders": 0, "kind": "origin"}]
              if rows else [])
    net = peak = max_drawdown = settled = unknown = 0
    peak_index = drawdown_peak = drawdown_trough = 0
    for row in rows:
        net += row["delta_cents"]
        settled += row["orders"]
        unknown += row["unknown"]
        if net > peak:
            peak, peak_index = net, len(points)
        current_drawdown = peak-net
        if current_drawdown > max_drawdown:
            max_drawdown = current_drawdown
            drawdown_peak, drawdown_trough = peak_index, len(points)
        points.append({"time_ms": row["settlement_ms"], "net_u": net/100,
                       "drawdown_u": current_drawdown/100, "settled_orders": settled,
                       "unknown_orders": unknown, "kind": "settlement"})
    return points, {
        "max_drawdown_u": max_drawdown/100,
        "max_drawdown_peak_ms": points[drawdown_peak]["time_ms"] if points else None,
        "max_drawdown_trough_ms": points[drawdown_trough]["time_ms"] if points else None,
    }


def downsample_curve(points, limit, drawdown):
    if len(points) <= limit:
        return points
    low = min(range(len(points)), key=lambda i: points[i]["net_u"])
    high = max(range(len(points)), key=lambda i: points[i]["net_u"])
    kept = {0, len(points)-1, low, high}
    for key in ("max_drawdown_peak_ms", "max_drawdown_trough_ms"):
        candidates = [i for i, point in enumerate(points) if point["time_ms"] == drawdown[key]]
        kept.update(candidates)
    # <=6 global anchors plus two extrema per fixed index bucket.
    buckets = max(1, (limit-6)//2)
    interior = len(points)-2
    for bucket in range(buckets):
        lo = 1+bucket*interior//buckets
        hi = 1+(bucket+1)*interior//buckets
        if lo < hi:
            kept.add(min(range(lo, hi), key=lambda i: points[i]["net_u"]))
            kept.add(max(range(lo, hi), key=lambda i: points[i]["net_u"]))
    return [points[i] for i in sorted(kept)]

