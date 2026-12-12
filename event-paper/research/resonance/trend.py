"""用已冻结的一分钟 OHLC 回放常规趋势仓，CSV 每一行是一笔开仓或平仓。

python trend.py --inputs ./inputs --out ./trend-fills.csv
python trend.py --inputs ./inputs/hibt-BTCUSDT-1m.csv.gz --params ./params.json --out ./btc-trend.csv

循环先用开盘价处理上一根确认的信号，再送入当根完整指标。输入没有开盘停牌
标记时默认可成交。若有开盘时已知的停牌记录，--blocked-opens 接受 CSV
两列 dataset,ts，分别为行情文件名、受限分钟的 Unix 毫秒时间戳。
"""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import tempfile

from backtest import as_ms, iso, load_candles
from resonance import Events, MINUTE, Params


def replay(candles, params, dataset, writer, blocked=(), end_ms=None):
    engine = Events(params)
    fills = count = 0
    previous = None
    for stamp, opening, high, low, close in candles:
        if previous is not None and stamp <= previous:
            raise ValueError(f"{dataset} 的行情时间倒序或重复")
        if end_ms is not None and stamp >= end_ms:
            raise ValueError(f"{dataset} 有超出冻结截止时刻的行情")
        previous = stamp
        # 此处只能访问开盘价、开盘时已知的限制和前序指标。
        fill = engine.on_open(stamp, opening, blocked_at_open=(dataset, stamp) in blocked)
        if fill:
            writer.writerow((dataset, fill.time, iso(fill.time), fill.action, fill.price, fill.lots))
            fills += 1
        engine.on_close(stamp, opening, high, low, close)
        count += 1
    # 样本结束时保留未平仓状态，不使用最后一根的收盘价伪造成交。
    return count, fills, engine.position


def datasets(source):
    if source.is_file():
        if not source.name.endswith(".csv.gz"):
            raise ValueError("单文件输入须为 .csv.gz")
        return [(source, None, None)]
    with (source / "inputs.json").open(encoding="utf-8-sig") as f:
        manifest = json.load(f)
    end = as_ms(manifest["end_utc"])
    result = []
    for desc in manifest["datasets"]:
        name = desc["file"]
        if Path(name).name != name or not name.endswith(".csv.gz"):
            raise ValueError(f"清单中的文件名无效: {name}")
        file = (source / name).resolve(strict=True)
        if file.parent != source or hashlib.sha256(file.read_bytes()).hexdigest() != desc["sha256"]:
            raise ValueError(f"冻结文件校验失败: {name}")
        result.append((file, int(desc["count"]), end))
    if not result:
        raise ValueError("冻结目录中没有行情文件")
    return result


def read_blocks(path, names):
    blocked = set()
    if path:
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = csv.DictReader(f)
            if rows.fieldnames != ["dataset", "ts"]:
                raise ValueError("开盘受限记录的列须为 dataset,ts")
            for row in rows:
                stamp = int(row["ts"])
                if row["dataset"] not in names or stamp < 0 or stamp % MINUTE:
                    raise ValueError(f"无效开盘受限记录: {row}")
                blocked.add((row["dataset"], stamp))
    return blocked


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--inputs", type=Path, required=True, help="含 inputs.json 的冻结目录或一个 M1 CSV.gz")
    parser.add_argument("--params", type=Path, help="策略参数 JSON，字段与 Params 一致")
    parser.add_argument("--blocked-opens", type=Path, help="可选，开盘时已知的受限分钟 CSV")
    parser.add_argument("--out", type=Path, required=True, help="逐笔开平仓 CSV 输出路径")
    args = parser.parse_args(argv)
    params = Params(**(json.loads(args.params.read_text(encoding="utf-8-sig")) if args.params else {}))
    files = datasets(args.inputs.resolve(strict=True))
    blocks = read_blocks(args.blocked_opens, {p.name for p, _, _ in files})
    output = args.out.resolve()
    protected = [args.params, args.blocked_opens, args.inputs / "inputs.json", *(p for p, _, _ in files)]
    if output in {p.resolve() for p in protected if p}:
        parser.error("输出路径不能覆盖输入文件")
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.NamedTemporaryFile("w", dir=output.parent, encoding="utf-8", newline="", delete=False)
    try:
        with temp:
            writer = csv.writer(temp)
            writer.writerow(("dataset", "time_ms", "time_utc", "action", "price", "lots"))
            for file, expected, end in files:
                count, fills, position = replay(load_candles(file), params, file.name, writer, blocks, end)
                if expected is not None and count != expected:
                    raise ValueError(f"{file.name} 行数与冻结清单不符")
                print(f"{file.name}: bars={count}, fills={fills}, ending_position={position}", flush=True)
        os.replace(temp.name, output)
    finally:
        Path(temp.name).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
