#!/bin/sh
set -eu
if openssl x509 -noout -checkend 2592000 -in /etc/arc-paper/tls/service.pem >/dev/null 2>&1; then
    exit 0
fi
/opt/arc-paper/ops/setup-host.sh 198.51.100.10
systemctl kill --kill-whom=main --signal=HUP arc-paper-https.service
