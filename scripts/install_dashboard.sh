#!/bin/bash
# Raspberry Pi OS Bookworm. Run as the print server owner while the queues are idle.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
user=$(id -un)
test "$user" != root
test -s "$HOME/.tapo_credentials"
base=/opt/print-dashboard
etc=/etc/print-dashboard
private="$HOME/.config/printserver"
state=/var/lib/printserver
host=$(hostname -s)
iface=$(ip -o -4 addr show scope global | awk '$2=="wlan0"||$2=="eth0"{print $4; exit}')
lan=$(python3 -c 'import ipaddress,sys; i=ipaddress.IPv4Interface(sys.argv[1]);assert i.ip.is_private and i.network.prefixlen>=16; print(i.network)' "$iface")
addr=$(echo "$iface" | cut -d/ -f1)
[[ "$host" =~ ^[a-zA-Z0-9-]+$ && "$user" =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ && "$HOME" == "/home/$user" ]]
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
queues_idle() {
    local pending
    pending=$(lpstat -o) || return 1
    if [[ -n "$pending" ]]; then echo "Jobs pending. Wait until printing finishes." >&2; return 1; fi
}
queues_idle
if ! getent passwd printdash >/dev/null; then
    sudo useradd --system --no-create-home --user-group --home-dir /nonexistent \
        --shell /usr/sbin/nologin --groups lpadmin printdash
fi
test "$(getent passwd printdash | cut -d: -f7)" = /usr/sbin/nologin
id -nG printdash | tr ' ' '\n' | grep -qx lpadmin
if [[ ! -x "$base/venv/bin/hypercorn" ]]; then
    test ! -e "$base"
    sudo install -d -o "$user" -m 755 "$base"
    (umask 022
     python3 -m venv "$base/venv"
     "$base/venv/bin/python" -m pip install --only-binary=:all: --no-deps -r deploy/dashboard.lock)
    sudo chown -R root:root "$base"
    sudo chmod -R go-w "$base"
fi
"$base/venv/bin/python" -m pip check
"$base/venv/bin/python" -B -m unittest test_dashboard_access test_dashboard_tls test_manual_duplex test_power_gated_backend
sudo install -d -o root -g root -m 700 "$etc"
install -d -m 700 "$private"
chmod 600 "$HOME/.tapo_credentials"
if [[ -f .mail_credentials ]]; then chmod 600 .mail_credentials; fi
if ! sudo test -s "$etc/password-hash"; then
    "$base/venv/bin/python" -B - "$private/dashboard-password" "$tmp" <<'PY'
from pathlib import Path
import secrets,sys
from werkzeug.security import generate_password_hash
password = secrets.token_urlsafe(24)
with Path(sys.argv[1]).open("x") as f:
    f.write(password+"\n")
(Path(sys.argv[2]) / "password-hash").write_text(generate_password_hash(password))
PY
    sudo install -m 600 "$tmp/password-hash" "$etc/password-hash"
fi
if ! sudo test -s "$etc/session"; then
    openssl rand -out "$tmp/session" 48
    sudo install -m 600 "$tmp/session" "$etc/session"
fi
printf 'DASHBOARD_INTERFACE=%s\nDASHBOARD_HOST=%s\n' "$iface" "$host" >"$tmp/interface"
sudo install -m 600 "$tmp/interface" "$etc/interface"
sudo install -m 700 scripts/dashboard_tls.sh "$base/"
sudo "$base/dashboard_tls.sh" --setup "$etc"
sudo openssl x509 -in "$etc/ca/cert.pem" -outform DER >"$tmp/printserver-ca.crt"
install -m 600 "$tmp/printserver-ca.crt" "$private/"
sudo systemd-analyze verify deploy/print-dashboard-renew.{service,timer}
sudo install -m 644 deploy/print-dashboard-renew.{service,timer} /etc/systemd/system/
sudo install -d -o root -g root -m 755 "$base/app" "$base/app/scripts" \
    "$base/app/scripts/templates" "$base/app/scripts/static"
sudo install -m 644 dashboard_access.py power_snapshot.py runtime_config.py config.py manual_duplex.py "$base/app"
sudo install -m 644 scripts/web_dashboard.py "$base/app/scripts/"
sudo install -m 644 scripts/templates/*.html "$base/app/scripts/templates/"
sudo install -m 644 scripts/static/*.svg scripts/static/dashboard.css scripts/static/dashboard.js "$base/app/scripts/static/"
sed -e "s|/home/pi/|$HOME/|" -e "s|^IPAddressAllow=192.168.178.0/24|IPAddressAllow=$lan|" \
    web-dashboard.service >"$tmp/web-dashboard.service"
sudo systemd-analyze verify "$tmp/web-dashboard.service"
sudo install -d -m 755 /etc/systemd/system/cups-tapo.service.d
echo "d /run/printserver-power 2750 $user printdash - -" >"$tmp/printserver-power.conf"
sudo install -m 644 "$tmp/printserver-power.conf" /etc/tmpfiles.d/
sudo systemd-tmpfiles --create /etc/tmpfiles.d/printserver-power.conf
sudo install -d -m 2770 -o "$user" -g printdash "$state"
# The manager owns the shared state. Neither service executes code from that directory.
queues_idle
sudo systemctl stop web-dashboard.service 2>/dev/null || true
sudo systemctl stop cups-tapo.service
for file in runtime_config.json auto_off_triggered_jobs.json; do
    if [[ -f "$file" && ! -L "$file" ]]; then
        test ! -e "$state/$file"
        sudo install -o "$user" -g printdash -m 660 "$file" "$state/$file"
        cmp "$file" "$state/$file"
        mv "$file" "$private/$file.before-dashboard-$(date +%s)"
    fi
    if [[ ! -L "$file" ]]; then ln -s "$state/$file" "$file"; fi
done
sudo install -m 644 deploy/shared-state.conf /etc/systemd/system/cups-tapo.service.d/
sudo install -m 644 "$tmp/web-dashboard.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable web-dashboard.service
sudo systemctl start cups-tapo.service
sudo systemctl start web-dashboard.service
sudo systemctl enable --now print-dashboard-renew.timer
echo "Dashboard at https://$addr:5443/"
echo "Password in $private/dashboard-password"
echo "Trust this public CA on your devices: $private/printserver-ca.crt"
openssl x509 -inform DER -noout -fingerprint -sha256 -enddate -in "$private/printserver-ca.crt"
