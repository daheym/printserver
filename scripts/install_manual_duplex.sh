#!/bin/bash
# Enable or restore the two existing local HP queues without restarting CUPS.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $EUID == 0 ]] || { echo "Run with sudo." >&2; exit 1; }
export CUPS_SERVER=/run/cups/cups.sock
queues=(HP_LaserJet_CP1525N HP_Laserjet_2100TN)
backend=/usr/lib/cups/backend/always-available
filter=/usr/lib/cups/filter/manual_duplex.py
tmpfiles=/etc/tmpfiles.d/printserver-duplex.conf
backup=/var/backups/printserver-duplex
mode=${1:-install}
[[ $mode == install || $mode == restore ]] || { echo "Use install or restore." >&2; exit 1; }
for queue in "${queues[@]}"; do
    lpstat -v "$queue" | grep -q 'always-available://' || { echo "Unexpected backend for $queue" >&2; exit 1; }
    jobs=$(lpstat -o "$queue")
    [[ -z "$jobs" ]] || { echo "$queue still has jobs." >&2; exit 1; }
done

snapshot() {
    install -d -m 700 "$1"
    for queue in "${queues[@]}"; do
        cp "/etc/cups/ppd/$queue.ppd" "$1/"
    done
    cp "$backend" "$1/"
    if [[ -f $filter ]]; then cp "$filter" "$1/"; fi
    if [[ -f $tmpfiles ]]; then cp "$tmpfiles" "$1/"; fi
}

restore() {
    local src=$1
    for queue in "${queues[@]}"; do
        lpadmin -p "$queue" -P "$src/$queue.ppd"
    done
    install -m 755 "$src/always-available" "$backend"
    if [[ -f $src/manual_duplex.py ]]; then
        install -m 755 "$src/manual_duplex.py" "$filter"
    else
        rm -f "$filter"
    fi
    if [[ -f $src/printserver-duplex.conf ]]; then
        install -m 644 "$src/printserver-duplex.conf" "$tmpfiles"
    else
        rm -f "$tmpfiles"
    fi
}

if [[ $mode == restore ]]; then
    [[ -f $backup/always-available ]] || { echo "No backup found." >&2; exit 1; }
    restore "$backup"
    echo "Restored original HP drivers and backend."
    exit 0
fi

for bin in /usr/bin/qpdf /usr/lib/cups/filter/{pdftopdf,pdftops,hpps,gstoraster,hpcups}; do
    [[ -x $bin ]] || { echo "Missing $bin" >&2; exit 1; }
done
work=$(mktemp -d /var/backups/printserver-install.XXXXXXXX)
trap 'rm -rf "$work"' EXIT
snapshot "$work/previous"
for queue in "${queues[@]}"; do
    python3 scripts/duplex_ppd.py "$queue" "$work/previous/$queue.ppd" "$work/$queue.ppd"
    cupstestppd -W filters "$work/$queue.ppd" > "$work/validation" || { cat "$work/validation"; exit 1; }
done
if [[ ! -d $backup ]]; then cp -a "$work/previous" "$backup"; fi
trap 'trap - ERR; echo "Installation failed. Restoring snapshot." >&2; restore "$work/previous"; exit 1' ERR
printf '%s\n' 'd /run/printserver-duplex 2750 lp lpadmin -' > "$tmpfiles"
systemd-tmpfiles --create "$tmpfiles"
install -m 755 manual_duplex.py "$filter"
install -m 755 always-available-backend "$backend"
for queue in "${queues[@]}"; do
    cupstestppd "$work/$queue.ppd" > "$work/validation"
    lpadmin -p "$queue" -P "$work/$queue.ppd"
done
trap - ERR
echo "Manual duplex installed. Original HP configuration in $backup."
