"""Exercise the packaged Windows gateway, admin and paper API on temporary loopback ports."""
import argparse
from contextlib import ExitStack, closing, contextmanager
import http.client
from http.cookies import SimpleCookie
import importlib.util
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time


LOCAL = "127.0.0.1"


def ports():
    with ExitStack() as stack:
        result = []
        for _ in range(3):
            listener = stack.enter_context(socket.socket())
            listener.bind((LOCAL, 0))
            result.append(listener.getsockname()[1])
        return result


@contextmanager
def service(name, command, work, env, port):
    log_path = work / (name + ".log")
    with log_path.open("wb") as log:
        proc = subprocess.Popen(command, cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"{name} 启动失败：{log_path.read_text('utf-8', errors='replace')[-1800:]}")
                try:
                    with socket.create_connection((LOCAL, port), timeout=.2):
                        break
                except OSError:
                    time.sleep(.1)
            else:
                raise TimeoutError(f"{name} 未在 30 秒内就绪")
            yield
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def request(port, method, path, *, context=None, headers=None, payload=None, status=200):
    headers = dict(headers or {})
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    connection = (http.client.HTTPSConnection(LOCAL, port, timeout=18, context=context)
                  if context else http.client.HTTPConnection(LOCAL, port, timeout=18))
    with closing(connection):
        connection.request(method, path, body=body, headers=headers)
        reply = connection.getresponse()
        data = reply.read()
        if reply.status != status:
            raise RuntimeError(f"{method} {path} 返回 HTTP {reply.status}，预期 {status}")
        return reply.headers, data


def copy_ledger(source, target, project, password):
    """Read a consistent SQLite snapshot and change authentication only inside the test copy."""
    # The migration artifact is an offline data directory. A hot WAL must never be ignored.
    if any(source.with_name(source.name + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("请用离线恢复副本运行验收，账本含有活动日志")
    before = source.stat().st_mtime_ns
    target.parent.mkdir(parents=True)
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro&immutable=1", uri=True)) as original:
        with closing(sqlite3.connect(target)) as copy:
            original.backup(copy)
            all_rows = original.execute("SELECT id,history_deleted_at,status FROM orders").fetchall()
            if before != source.stat().st_mtime_ns or any(
                source.with_name(source.name + suffix).exists() for suffix in ("-wal", "-journal")
            ):
                raise ValueError("读取期间源账本发生变化，请使用离线副本")
            wanted = {key for key, removed, status in all_rows if removed is None or status in ("pending", "open")}
            spec = importlib.util.spec_from_file_location("tested_paper_ledger", project / "server/ledger.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            salt = secrets.token_bytes(16)
            with copy:
                copy.execute("UPDATE account SET salt=?,password_hash=?,auto_enabled=0,factor7_enabled=0,"
                             "meeting_mfpi_enabled=0 WHERE id=1",
                             (salt, module.password_hash(password, salt)))
                copy.execute("DELETE FROM session")
    return len(all_rows), wanted


def check_orders(gateway_port, context, session, expected):
    seen = set()
    for status in ("history", "open"):
        page, received = 1, 0
        while True:
            _, data = request(gateway_port, "GET", f"/admin/api/orders?status={status}&size=100&page={page}",
                              context=context, headers=session)
            result = json.loads(data)
            ids = [row["id"] for row in result["items"]]
            if seen.intersection(ids) or len(ids) != len(set(ids)):
                raise ValueError("管理订单分页含重复记录")
            seen.update(ids)
            received += len(ids)
            if received == result["total"]:
                break
            if len(ids) < 100 or received > result["total"]:
                raise ValueError("管理订单分页笔数与接口 total 不一致")
            page += 1
    if seen != expected:
        raise ValueError(f"管理订单与恢复账本不一致：接口 {len(seen)} 笔，预期 {len(expected)} 笔")


def check_reports(reports_dir, gateway_port, context, session):
    checked = []
    for filename, endpoint, key in (
        ("summary_web.json", "research-30m", None),
        ("comparison.json", "strategy-comparison", "candidates"),
        ("consensus_hibt.json", "consensus-research", "rows"),
        ("news_research.json", "news-research", "categories"),
    ):
        path = reports_dir / filename
        if not path.is_file():
            continue
        original = json.loads(path.read_text("utf-8"))
        _, raw = request(gateway_port, "GET", "/admin/api/" + endpoint, context=context, headers=session)
        actual = json.loads(raw)
        if (key is None and original != actual) or (key is not None and original[key] != actual[key]):
            raise ValueError(f"报告内容和原文件不一致：{filename}")
        checked.append(endpoint)
    return checked


def check_site(paper_port, gateway_port, context, password, order_ids, reports_dir):
    origin = f"https://{LOCAL}:{gateway_port}"
    login = {"username": "admin", "password": password}
    headers, _ = request(gateway_port, "GET", "/", context=context, status=302)
    if headers.get("Location") != "/admin/":
        raise ValueError("域名首页未跳转到管理入口")
    headers, page = request(gateway_port, "GET", "/admin/", context=context)
    if "text/html" not in headers.get("Content-Type", "") or b"<html" not in page.lower():
        raise ValueError("管理页面未返回 HTML")
    request(gateway_port, "GET", "/api/orders", context=context, status=404)
    request(gateway_port, "GET", "/admin/api/orders", context=context, status=401)
    headers, data = request(gateway_port, "POST", "/admin/api/login", context=context,
                            headers={"Origin": origin}, payload=login)
    result = json.loads(data)
    if result.get("username") != "admin" or not result.get("csrf"):
        raise ValueError("管理台登录响应无效")
    cookies = SimpleCookie()
    cookies.load(headers.get("Set-Cookie", ""))
    cookie = cookies.get("__Secure-ArcPaperAdmin")
    if not cookie or not cookie["secure"] or not cookie["httponly"] or cookie["samesite"].lower() != "strict":
        raise ValueError("管理台会话 cookie 属性有误")
    session = {"Cookie": f"{cookie.key}={cookie.value}"}
    check_orders(gateway_port, context, session, order_ids)
    reports = check_reports(reports_dir, gateway_port, context, session)
    _, data = request(gateway_port, "GET", "/admin/api/research-models", context=context, headers=session)
    catalog = json.loads(data)
    source_counts = {s["id"]: s["runs"] for s in catalog["sources"] if s["available"]}
    if not catalog["runs"] or not all(source_counts.get(name, 0) > 0 for name in ("timing", "tree")):
        raise ValueError("两套研究归档没有同时出现在模型目录中")

    # Mobile/paper bearer API is checked privately on its own loopback socket.
    _, data = request(paper_port, "POST", "/api/login", payload=login)
    token = json.loads(data)["token"]
    _, data = request(paper_port, "GET", "/api/orders", headers={"Authorization": "Bearer " + token})
    if not isinstance(json.loads(data).get("items"), list):
        raise ValueError("模拟服务订单查询未返回订单列表")
    return source_counts, reports


def verify(project, data):
    sys.dont_write_bytecode = True
    project, data = project.resolve(), data.resolve()
    python = project / "runtime" / "python.exe"
    caddy = project / "gateway" / "caddy.exe"
    runner = project / "windows" / "run_arc.py"
    template = project / "windows" / "Caddyfile"
    research = data / "research"
    ledger = data / "paper/ledger.sqlite"
    for path in (python, caddy, runner, template, ledger, research / "tree_research.sqlite", research / "timing_trades.sqlite"):
        if not path.is_file():
            raise FileNotFoundError(f"缺少验收文件：{path}")
    paper_port, admin_port, gateway_port = ports()
    password = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory(prefix="arc-https-test-") as td, ExitStack() as services:
        work = Path(td).resolve()
        total, order_ids = copy_ledger(ledger, work / "data/paper/ledger.sqlite", project, password)
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "SYSTEMDRIVE",
                                                "PROCESSOR_ARCHITECTURE") if key in os.environ}
        env.update({key: str(work) for key in ("TEMP", "TMP", "APPDATA", "LOCALAPPDATA",
                                               "XDG_CONFIG_HOME", "XDG_DATA_HOME")})
        env["ARC_INITIAL_PASSWORD"] = password
        env["NO_PROXY"] = "localhost,127.0.0.1"
        env["PYTHONUTF8"] = "1"
        base = [str(python), "-B", str(runner), "--data", str(work / "data"),
                "--paper-port", str(paper_port), "--admin-port", str(admin_port),
                "--origin", f"https://{LOCAL}:{gateway_port}"]
        services.enter_context(service("paper", base + ["--component", "paper"], work, env, paper_port))
        services.enter_context(service("admin", base + ["--component", "admin", "--research", str(research)],
                                       work, env, admin_port))
        config = work / "Caddyfile"
        # Exercise the shipped routes. Override only process storage, listeners and the test issuer.
        gateway = template.read_text("utf-8")
        for old, new in (
            ("@@STATE@@", work.as_posix()),
            ("    admin off\n", "    admin off\n    auto_https disable_redirects\n    skip_install_trust\n"),
            ("paper.example.com {", f"https://{LOCAL}:{gateway_port} {{\n    bind {LOCAL}\n    tls internal"),
            ("reverse_proxy 127.0.0.1:18747 {", f"reverse_proxy {LOCAL}:{admin_port} {{"),
        ):
            if old not in gateway:
                raise ValueError("无法将发布版 Caddy 模板映射到隔离测试端口")
            gateway = gateway.replace(old, new)
        config.write_text(gateway, encoding="utf-8")
        services.enter_context(service("caddy", [str(caddy), "run", "--config", str(config)], work, env, gateway_port))
        ca = work / "tls/pki/authorities/local/root.crt"
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=ca)
        counts, reports = check_site(paper_port, gateway_port, context, password, order_ids, project / "admin_web")
    print("HTTPS 管理页、登录 cookie、订单查询、模拟 API 和研究模型目录均通过。")
    print(f"择时研究 {counts['timing']} 组，模型研究 {counts['tree']} 组。")
    print(f"原账本 {total} 笔，历史隐藏 {total-len(order_ids)} 笔，HTTPS 分页核对 {len(order_ids)} 笔。")
    if reports:
        print(f"研究 JSON 接口 {len(reports)} 个通过：" + "、".join(reports))
    else:
        print("发布目录未包含对应的四份研究 JSON，此次仅验证了 SQLite 研究目录。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    args = parser.parse_args()
    verify(args.project, args.data)
