#!/usr/bin/env bash
set -euo pipefail
umask 077
export EVENTDESK_GUARD_ONLY=1
: "${ARC_INITIAL_PASSWORD:?Missing initial password}"
mkdir -p /data/paper
chmod 700 /data/paper
pids=()
stop_all() {
    trap - EXIT TERM INT
    if (( ${#pids[@]} )); then
        kill -TERM "${pids[@]}" 2>/dev/null || true
        wait || true
    fi
}
trap stop_all EXIT
trap 'exit 0' TERM INT
python /app/server/server.py --host 127.0.0.1 --port 18746 --db /data/paper/ledger.sqlite &
pids+=("$!")
python /app/ops/ios_gateway.py --bind 0.0.0.0 --port 18749 --upstream-port 18746 --static-dir /app/ios_web &
pids+=("$!")
python /app/admin_web/admin_server.py --bind 0.0.0.0 --port 18747 --upstream-port 18746 &
pids+=("$!")
wait -n
exit 1
