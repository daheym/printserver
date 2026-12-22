#!/bin/bash
# Called by the installer (--setup) or the dashboard renewal timer (--renew).
set -euo pipefail
umask 077
mode=${1:?expected --setup or --renew}
[[ "$mode" == --setup || "$mode" == --renew ]]
cd "${2:?expected dashboard configuration directory}"
exec 9<.
flock -x 9
host=$(sed -n 's/^DASHBOARD_HOST=//p' interface)
addr=$(sed -n 's/^DASHBOARD_INTERFACE=\([^/]*\)\/.*/\1/p' interface)
[[ "$host" =~ ^[a-zA-Z0-9-]+$ && "$addr" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]
tmp=$(mktemp -d .tls.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT

new_cert() {
    openssl req -config /dev/null -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
        -noenc -sha256 -addext subjectKeyIdentifier=hash "$@"
}
matches_key() {
    openssl x509 -in "$1" -pubkey -noout >"$tmp/pub.pem" &&
        openssl pkey -in "$2" -pubout | cmp -s - "$tmp/pub.pem"
}
verify_dashboard() {
    local name
    matches_key "$1" "$2" || return 1
    openssl verify -x509_strict -purpose sslserver -trusted ca/cert.pem \
        -verify_ip "$addr" "$1" || return 1
    for name in "$host.local" "$host" "$host.fritz.box" localhost; do
        openssl x509 -in "$1" -noout -checkhost "$name" | grep -q 'does match' || return 1
    done
    openssl x509 -in "$1" -noout -checkip 127.0.0.1 | grep -q 'does match'
}

# Only the installer may create the trust anchor. Never replace a partial CA.
if [[ ! -e ca && "$mode" == --setup ]]; then
    mkdir "$tmp/ca"
    new_cert -x509 -days 3653 -subj "/CN=Print Server CA ($host)" \
        -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
        -addext 'keyUsage=critical,keyCertSign,cRLSign' -addext extendedKeyUsage=serverAuth \
        -keyout "$tmp/ca/key.pem" -out "$tmp/ca/cert.pem"
    mv "$tmp/ca" ca
fi
matches_key ca/cert.pem ca/key.pem
openssl verify -x509_strict -check_ss_sig -trusted ca/cert.pem ca/cert.pem
if [[ -f cert.pem && -f key.pem ]] && verify_dashboard cert.pem key.pem >/dev/null 2>&1 &&
        openssl x509 -in cert.pem -noout -checkend $((30*86400)) >/dev/null; then
    exit 0
fi

if ! openssl x509 -in ca/cert.pem -noout -checkend $((31*86400)) >/dev/null; then
    echo "Dashboard CA expires soon. Replace the CA and update client trust." >&2
    exit 1
fi
new_cert -CA ca/cert.pem -CAkey ca/key.pem -days 365 -subj "/CN=$host.local" \
    -addext 'basicConstraints=critical,CA:FALSE' -addext 'keyUsage=critical,digitalSignature' \
    -addext extendedKeyUsage=serverAuth -addext authorityKeyIdentifier=keyid:always \
    -addext "subjectAltName=DNS:$host.local,DNS:$host,DNS:$host.fritz.box,DNS:localhost,IP:$addr,IP:127.0.0.1" \
    -keyout "$tmp/key.pem" -out "$tmp/cert.pem"
verify_dashboard "$tmp/cert.pem" "$tmp/key.pem"
if [[ -e cert.pem || -e key.pem ]]; then
    backup=$(mktemp -d previous-tls.XXXXXXXX)
    cp -p cert.pem key.pem "$backup/"
    echo "Previous dashboard certificate and key saved in $PWD/$backup"
fi
mv "$tmp/key.pem" key.pem
mv "$tmp/cert.pem" cert.pem
if [[ "$mode" == --renew ]]; then
    systemctl try-restart web-dashboard.service
fi
