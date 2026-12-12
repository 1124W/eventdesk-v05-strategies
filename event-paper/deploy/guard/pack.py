"""Build the 20 U paper-only AQT 30m master ZIP with the Guard shadow model."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "eventdesk-guard/"
DEPLOY = "deploy/guard/"
FILES = (
    "server/guard_model.json", "server/guard_forward.py",
    "server/ledger.py", "server/server.py", "server/market.py", "server/resonance.py",
    "server/guard_worker.py", "server/guard_engine.py", "server/aqt_infer.py",
    "admin_web/admin_server.py", "admin_web/admin_store.py", "admin_web/cluster_master.py",
    "admin_web/jin10_mcp.py", "admin_web/research_dashboard.py", "ops/ios_gateway.py",
)
GUARD_FILES = ("deploy.sh", "start.sh", "Dockerfile", "Dockerfile.dockerignore",
               "compose.yaml", "nginx.conf", "README.md")
AQT_FILES = ("model_meta.json", "score_seed.csv", "model-7.txt", "model-108.txt",
             "model-209.txt", "model-310.txt", "model-411.txt")


def contents():
    paths = list(FILES) + [DEPLOY + p for p in GUARD_FILES]
    for symbol in ("BTCUSDT", "ETHUSDT"):
        paths.extend(f"research/aqt_selective/{symbol}_30m/{name}" for name in AQT_FILES)
    for directory in ("admin_web/static", "ios_web"):
        paths.extend(f"{directory}/{p.name}" for p in (ROOT / directory).iterdir()
                     if p.suffix in {".html", ".css", ".js", ".webmanifest", ".png"}
                     and not p.name.startswith("."))
    for name in sorted(paths):
        path = ROOT / name
        if path.is_symlink() or path.resolve() != path:
            raise ValueError(f"Symlink rejected: {name}")
        payload = path.read_bytes()
        if name == "server/guard_model.json":
            shadow = json.loads(payload)
            if shadow["policy"]["horizons"] != [30]:
                raise ValueError("This release is for the 30-minute shadow model only")
            shadow["trees"] = {"30": shadow["trees"]["30"]}
            payload = (json.dumps(shadow, sort_keys=True, separators=(",", ":")) + "\n").encode()
        if not name.startswith("research/") and path.suffix not in {".png", ".json"}:
            payload = payload.replace(b"\r\n", b"\n")
        if path.suffix == ".py":
            compile(payload, name, "exec")
        if path.suffix == ".json":
            json.loads(payload)
        yield name, payload


def build(output):
    files = dict(contents())
    for name in ("server/guard_worker.py", "server/guard_engine.py", "server/guard_model.json",
                 "server/server.py", "admin_web/admin_server.py", "admin_web/static/index.html",
                 "admin_web/static/app.js", "ios_web/index.html"):
        if not files.get(name):
            raise ValueError(f"Missing release file: {name}")
    files["deploy.sh"] = b'#!/usr/bin/env bash\nexec bash "$(dirname "$0")/deploy/guard/deploy.sh" "$@"\n'
    files["README.md"] = files[DEPLOY + "README.md"]
    files["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n"
        for name, data in sorted(files.items())).encode("utf-8")
    with zipfile.ZipFile(output, "x") as archive:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(PREFIX + name)
            info.create_system = 3
            info.external_attr = (0o100755 if name.endswith(".sh") else 0o100644) << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(output) as archive:
        if archive.testzip():
            raise ValueError("Release ZIP integrity check failed")
    print(hashlib.sha256(output.read_bytes()).hexdigest(), output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__,
                                     epilog="Example: python3 deploy/guard/pack.py ../eventdesk-guard-master-20u.zip")
    parser.add_argument("output", type=Path, help="Path to a new .zip file")
    build(parser.parse_args().output)
