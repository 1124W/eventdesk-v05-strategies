"""Restore the Arc paper ledger and research databases from the two Linux backup archives.

Requires Python 3.14+ for the standard library Zstandard reader. The output must be a
new directory. Repeating an import with the same sources leaves deployed data alone.
"""
import argparse
from compression import zstd
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tarfile
import tempfile


DATABASES = {
    "/var/lib/arc-paper/ledger.sqlite": "paper/ledger.sqlite",
    "/var/lib/arc-paper/news-events/official-btc-news.sqlite3": "paper/news-events/official-btc-news.sqlite3",
    "/var/lib/arc-paper-history/hibt-seconds.sqlite": "history/hibt-seconds.sqlite",
    "/var/lib/arc-binance-seconds/binance-spot-seconds.sqlite": "history/binance-spot-seconds.sqlite",
    "/var/lib/arc-paper-consensus/forward.sqlite": "consensus/forward.sqlite",
    "/var/lib/arc-paper-consensus/timing_forward.sqlite": "consensus/timing_forward.sqlite",
    "/var/lib/arc-paper-consensus/mix_observations.sqlite": "consensus/mix_observations.sqlite",
    "/opt/arc-paper-admin/research_orders.sqlite": "research/research_orders.sqlite",
    "/opt/arc-paper-admin/tree_research.sqlite": "research/tree_research.sqlite",
    "/opt/arc-paper-admin/timing_trades.sqlite": "research/timing_trades.sqlite",
}
BASE = "recovery-data.tar.zst"
DELTA = "cutover.tar.zst"
RECEIPT = "arc-restore.json"


def archive_hash(directory, name, manifest_name):
    values = []
    for line in (directory / manifest_name).read_text("ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if match and match[2] == name:
            values.append(match[1])
    with (directory / name).open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if values != [actual]:
        raise ValueError(f"归档校验失败：{name}")
    return actual


def read_index(archive, index_name):
    with tarfile.open(archive, "r|zst", stream=True) as tar:
        for member in tar:
            if member.name.removeprefix("./") == index_name:
                if not member.isfile() or member.size > 32 * 1024 * 1024:
                    raise ValueError(f"索引格式无效：{archive.name}")
                with tar.extractfile(member) as data:
                    return json.load(data)
    raise ValueError(f"归档缺少索引：{archive.name}")


def select_snapshots(directory):
    selected = {}
    for archive, index_name, key in ((BASE, "sqlite/index.json", "databases"), (DELTA, "index.json", "sqlite")):
        index = read_index(directory / archive, index_name)
        if index.get("errors") or index.get("scan_errors"):
            raise ValueError(f"源端索引报告了扫描错误：{archive}")
        seen = set()
        for row in index[key]:
            source = row["path"]
            if source not in DATABASES:
                continue
            name = row["snapshot"]
            if source in seen or row["quick_check"] != "ok" or not re.fullmatch(r"db-\d+\.sqlite\.zst", name):
                raise ValueError(f"数据库索引无效：{source}")
            seen.add(source)
            selected[source] = (archive, "sqlite/" + name)
        for removed in index.get("indexed_db_paths_missing_now", []):
            selected.pop(removed, None)
    if selected.keys() != DATABASES.keys():
        raise ValueError("备份中缺少预期的业务数据库：" + ", ".join(sorted(DATABASES.keys() - selected.keys())))
    if len(set(selected.values())) != len(selected):
        raise ValueError("多个源路径指向同一归档成员")
    return selected


def validate_database(path, paper_ledger):
    if paper_ledger:
        # Ledger.login() stores the paper site's own session digests in this table.
        # Transfer the account and its ledger, then require a fresh login on Windows.
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA secure_delete=ON")
            with db:
                db.execute("DELETE FROM session")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError(f"SQLite 完整性检查失败：{path.name}")


def restore(backup, output):
    backup = backup.resolve(strict=True)
    output = output.absolute()
    if output.is_symlink() or output.is_junction():
        raise ValueError("输出不能指向链接或目录联接点")
    output = output.resolve()
    if output == backup or backup in output.parents:
        raise ValueError("请选择原始备份文件夹以外的输出目录")
    hashes = {BASE: archive_hash(backup, BASE, "source-artifacts-sha256.txt"),
              DELTA: archive_hash(backup, DELTA, "cutover-SHA256.txt")}
    if output.exists():
        marker = output / RECEIPT
        if marker.is_file():
            report = json.loads(marker.read_text("utf-8"))
            complete = all((output / name).is_file() for name in DATABASES.values())
            if report.get("format") == 1 and report.get("archives") == hashes and complete:
                print(f"已从同一备份恢复过，保留已有数据：{output}")
                return
        raise FileExistsError(f"输出已存在。请指定新的数据目录：{output}")

    selected = select_snapshots(backup)
    output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix=".arc-import-", dir=output.parent) as tmp:
        staged = Path(tmp) / "data"
        rows = []
        for archive in (BASE, DELTA):
            pending = {member: source for source, (layer, member) in selected.items() if layer == archive}
            with tarfile.open(backup / archive, "r|zst", stream=True) as tar:
                for member in tar:
                    source = pending.pop(member.name.removeprefix("./"), None)
                    if not source:
                        continue
                    if not member.isfile():
                        raise ValueError(f"数据库快照不是文件：{source}")
                    relative = DATABASES[source]
                    target = staged / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with tar.extractfile(member) as blob, zstd.ZstdFile(blob, "rb") as raw, target.open("xb") as dst:
                        shutil.copyfileobj(raw, dst, length=1024 * 1024)
                    validate_database(target, relative == "paper/ledger.sqlite")
                    rows.append({"source": source, "file": relative, "archive": archive,
                                 "bytes": target.stat().st_size, "quick_check": "ok"})
                    print(f"已校验 {relative}", flush=True)
                    if not pending:
                        break
            if pending:
                raise ValueError(f"{archive} 缺少 {len(pending)} 份索引所列的快照")
        report = {"format": 1, "archives": hashes, "databases": rows, "paper_sessions_cleared": True}
        (staged / RECEIPT).write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
        staged.rename(output)
    print(f"已恢复 {len(rows)} 个数据库：{output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup", type=Path, required=True, help="含基础及增量归档和 SHA-256 清单的备份目录")
    parser.add_argument("--output", type=Path, required=True, help="新建的 Windows 数据目录")
    args = parser.parse_args()
    try:
        restore(args.backup, args.output)
    except (OSError, ValueError, KeyError, tarfile.TarError, sqlite3.Error, zstd.ZstdError) as error:
        parser.exit(1, f"恢复失败：{error}\n")
