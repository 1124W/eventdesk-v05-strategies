#!/usr/bin/env bash
set -euo pipefail

mkdir -p /data/paper
chmod 700 /data/paper

echo "[arc-backend] Starting Arc Paper ledger & strategy service on 127.0.0.1:18746..."
python3 /app/server/server.py \
  --host 127.0.0.1 \
  --port 18746 \
  --db /data/paper/ledger.sqlite &
PAPER_PID=$!

# Wait up to 15s for 127.0.0.1:18746 to accept connections
python3 - << 'EOF'
import socket, time, sys
for _ in range(30):
    try:
        with socket.create_connection(("127.0.0.1", 18746), timeout=1.0):
            sys.exit(0)
    except OSError:
        time.sleep(0.5)
print("Warning: 18746 still warming up", file=sys.stderr)
EOF

echo "[arc-backend] Starting Arc iOS / Mobile PWA gateway on 0.0.0.0:18749..."
python3 -B /app/ops/ios_gateway.py \
  --bind 0.0.0.0 \
  --port 18749 \
  --upstream-port 18746 \
  --static-dir /app/ios_web &

echo "[arc-backend] Starting Arc Paper admin console on 0.0.0.0:18747..."
exec python3 -B /app/admin_web/admin_server.py \
  --bind 0.0.0.0 \
  --port 18747 \
  --upstream-port 18746
