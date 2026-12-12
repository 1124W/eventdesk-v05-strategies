#!/usr/bin/env bash
# Run from the repository or the extracted master ZIP.
set -euo pipefail
cd "$(dirname "$0")"
umask 077
compose() {
    docker compose -p eventdesk-guard --env-file .env -f compose.yaml "$@"
}
docker compose version >/dev/null
if [[ ! -f .env ]]; then
    if [[ $# -gt 0 ]]; then
        echo 'Missing deploy/guard/.env. Use bash deploy/guard/deploy.sh for initial setup.' >&2
        exit 1
    fi
    existing=$(docker volume ls -q --filter label=com.docker.compose.project=eventdesk-guard)
    if [[ -n "$existing" ]]; then
        echo 'Existing guard volumes found. Restore the original deploy/guard/.env before updating.' >&2
        exit 1
    fi
    python3 - <<'PY'
import secrets
values = {
    'GUARD_PORT': '18000',
    'GUARD_IOS_PORT': '18001',
    'ARC_INITIAL_PASSWORD': secrets.token_urlsafe(18),
    'ARC_CLUSTER_TOKEN': secrets.token_urlsafe(32),
}
with open('.env', 'x', encoding='ascii') as out:
    for name, value in values.items():
        print(name, value, sep='=', file=out)
PY
    echo 'Created private deploy/guard/.env (admin initial password is in ARC_INITIAL_PASSWORD).'
fi
chmod 600 .env
if [[ $# -gt 0 ]]; then
    compose "$@"
    exit 0
fi
compose config -q
compose up -d --build --wait --wait-timeout 180
compose ps
compose exec -T gateway nginx -t
compose exec -T backend python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:18746/api/health',timeout=4).read().decode())"
echo 'Guard paper master is ready on loopback.'
compose port gateway 80
compose port gateway 81
