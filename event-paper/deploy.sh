#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

if [[ ! -f .env ]]; then
    printf '%s\n' 'Copy .env.example to .env and set ARC_INITIAL_PASSWORD for a new ledger.' >&2
    exit 1
fi

docker compose up --detach --build
