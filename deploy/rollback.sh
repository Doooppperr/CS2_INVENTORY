#!/usr/bin/env bash
set -euo pipefail
target=${1:?previous release path required}
backup=${2:?pre-deploy backup directory required}
mode=${3:---code-only}
[[ "$mode" == --code-only || "$mode" == --restore-database ]] || { echo "Invalid rollback mode" >&2; exit 2; }
exec 9</opt/cs2-inventory/releases
flock -n 9
test -d "$target"
test -d "$backup"
systemctl stop cs2-inventory-extra-scan.timer cs2-inventory-extra-scan.service >/dev/null 2>&1 || true
systemctl stop cs2-inventory-web cs2-inventory-worker cs2-inventory-schedule.timer
systemctl stop cs2-inventory-schedule.service cs2-inventory-cleanup.timer cs2-inventory-cleanup.service >/dev/null 2>&1 || true
if [[ "$mode" == --restore-database ]]; then
test -f "$backup/cs2_inventory.db"
rm -f /var/lib/cs2-inventory/cs2_inventory.db-wal /var/lib/cs2-inventory/cs2_inventory.db-shm
install -o cs2inventory -g cs2inventory -m 0640 "$backup/cs2_inventory.db" /var/lib/cs2-inventory/cs2_inventory.db
fi
systemctl disable cs2-inventory-extra-scan.timer >/dev/null 2>&1 || true
for unit in web.service worker.service schedule.service schedule.timer cleanup.service cleanup.timer extra-scan.service extra-scan.timer; do
  src="$backup/cs2-inventory-$unit"
  if [[ -f "$src" ]]; then
    install -o root -g root -m 0644 "$src" "/etc/systemd/system/cs2-inventory-$unit"
  else
    rm -f "/etc/systemd/system/cs2-inventory-$unit"
  fi
done
ln -sfn "$target" /opt/cs2-inventory/current.rollback
mv -Tf /opt/cs2-inventory/current.rollback /opt/cs2-inventory/current
systemctl daemon-reload
systemctl enable cs2-inventory-web cs2-inventory-worker cs2-inventory-schedule.timer cs2-inventory-cleanup.timer
systemctl restart cs2-inventory-web cs2-inventory-worker
systemctl start cs2-inventory-schedule.timer cs2-inventory-cleanup.timer
if [[ -f "$backup/cs2-inventory-extra-scan.timer" ]]; then systemctl enable --now cs2-inventory-extra-scan.timer; fi
curl -fsS http://127.0.0.1:5060/ready
