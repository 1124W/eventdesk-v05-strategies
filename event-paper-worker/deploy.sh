#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

if [[ ! -f .env ]]; then
    printf '%s\n' 'Copy .env.example to .env and configure the master, cluster token and worker ID.' >&2
    exit 1
fi
if (( $# )); then
    printf '%s\n' 'Configure this paper worker in .env, then run bash deploy.sh without arguments.' >&2
    exit 2
fi
docker compose up --detach --build
