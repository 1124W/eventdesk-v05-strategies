#!/bin/sh
# Prepare an isolated service, private CA and HTTPS listener. Run as root on Ubuntu.
set -eu
address=${1:?server IPv4 address required}
case "$address" in *[!0-9.]*|'') echo "IPv4 address required" >&2; exit 2;; esac
base=/opt/arc-paper
conf=/etc/arc-paper
data=/var/lib/arc-paper
getent passwd arc-paper >/dev/null || useradd --system --user-group --home-dir "$data" --shell /usr/sbin/nologin arc-paper
install -d -m 0755 "$base" "$base/server" "$conf"
install -d -m 0750 -o arc-paper -g arc-paper "$data"
install -d -m 0700 "$conf/issuer"
install -d -m 0750 -g arc-paper "$conf/tls"
if [ ! -s "$conf/issuer/ca.key" ]; then
    umask 077
    openssl ecparam -genkey -name prime256v1 -out "$conf/issuer/ca.key"
    openssl req -new -x509 -sha256 -days 3650 -key "$conf/issuer/ca.key" \
      -subj '/CN=Arc Paper App Service Root' -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
      -addext 'keyUsage=critical,keyCertSign,cRLSign' -out "$conf/issuer/ca.pem"
fi
if [ ! -s "$conf/tls/service.pem" ] || ! openssl x509 -checkend 2592000 -noout -in "$conf/tls/service.pem" >/dev/null; then
    umask 077
    openssl ecparam -genkey -name prime256v1 -out "$conf/tls/service.key"
    openssl req -new -sha256 -key "$conf/tls/service.key" -subj "/CN=$address" -out "$conf/tls/service.csr"
    printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature' 'extendedKeyUsage=serverAuth' "subjectAltName=IP:$address" > "$conf/tls/extensions.conf"
    openssl x509 -req -sha256 -days 365 -in "$conf/tls/service.csr" -CA "$conf/issuer/ca.pem" \
       -CAkey "$conf/issuer/ca.key" -CAcreateserial -extfile "$conf/tls/extensions.conf" -out "$conf/tls/service.pem"
fi
chown root:arc-paper "$conf/tls/service.pem" "$conf/tls/service.key"
chmod 0640 "$conf/tls/service.pem" "$conf/tls/service.key"
install -m 0644 "$conf/issuer/ca.pem" "$conf/app-public-ca.crt"
umask 022
[ -x "$base/venv/bin/python" ] || python3 -m venv "$base/venv"
if ! "$base/venv/bin/python" -c 'import websockets' >/dev/null 2>&1; then
    "$base/venv/bin/python" -m pip install --disable-pip-version-check 'websockets==15.0.1'
fi

