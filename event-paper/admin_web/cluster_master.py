"""Persist the V7 paper workers' self-reported health, independently of the ledger."""
import hmac
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from admin_store import AdminError


HEARTBEAT_ONLINE_TTL = 20.0


def _validate_node_id(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", raw):
        raise AdminError(400, "节点 ID 仅允许字母、数字、下划线、点或连字符（最长 64 位）")
    return raw


class ClusterMasterService:
    def __init__(self, database, token, clock=time.time):
        self.database = Path(database)
        self.clock = clock
        if not re.fullmatch(r"[!-~]{32,256}", token):
            raise ValueError("ARC_CLUSTER_TOKEN must contain 32–256 printable ASCII characters without spaces")
        self._token = token
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS paper_workers (
                    node_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    version TEXT NOT NULL,
                    uptime_sec INTEGER NOT NULL,
                    last_heartbeat_at REAL NOT NULL
                )
            """)

    def verify_agent_token(self, token):
        if not token.isascii() or not hmac.compare_digest(token, self._token):
            raise AdminError(403, "节点身份校验失败")

    def agent_heartbeat(self, body):
        state = body.get("state")
        if not isinstance(state, dict):
            raise AdminError(400, "缺少子服务器状态")
        node_id = _validate_node_id(state.get("node_id"))
        name = state.get("name", node_id)
        version = state.get("version", "")
        uptime = state.get("uptime_sec")
        if not isinstance(name, str) or not name.isprintable() or len(name) > 60:
            raise AdminError(400, "节点名称无效")
        if not isinstance(version, str) or len(version) > 64 or not version.isprintable():
            raise AdminError(400, "节点版本无效")
        if type(uptime) is not int or not 0 <= uptime < 2**63:
            raise AdminError(400, "节点运行时间无效")

        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            db.execute("""
                INSERT INTO paper_workers(node_id, name, version, uptime_sec, last_heartbeat_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    name=excluded.name, version=excluded.version,
                    uptime_sec=excluded.uptime_sec, last_heartbeat_at=excluded.last_heartbeat_at
            """, (node_id, name.strip() or node_id, version, uptime, now))
        return {"ok": True, "node_id": node_id, "server_time": now}

    def state(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.row_factory = sqlite3.Row
            nodes = [dict(row) for row in db.execute("SELECT * FROM paper_workers ORDER BY name, node_id")]
        now = self.clock()
        for node in nodes:
            age = max(0, now - node["last_heartbeat_at"])
            node["online"] = age <= HEARTBEAT_ONLINE_TTL
            node["heartbeat_age_sec"] = round(age, 1)
        summary = {
            "total_nodes": len(nodes),
            "online_nodes": sum(1 for node in nodes if node["online"]),
        }
        return {"enabled": True, "nodes": nodes, "summary": summary, "server_time": now}

    def delete_node(self, body):
        node_id = _validate_node_id(body.get("node_id"))
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT last_heartbeat_at FROM paper_workers WHERE node_id=?", (node_id,)).fetchone()
            if row is None:
                raise AdminError(404, "未找到该子服务器节点")
            if self.clock() - row[0] <= HEARTBEAT_ONLINE_TTL:
                raise AdminError(409, "该节点仍在线，请先停止子节点")
            db.execute("DELETE FROM paper_workers WHERE node_id=?", (node_id,))
        return {"ok": True, "node_id": node_id}
