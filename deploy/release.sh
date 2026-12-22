#!/usr/bin/env bash
set -euo pipefail

archive=${1:?archive required}
commit=${2:?commit required}
mode=${3:-migrate}
[[ "$commit" =~ ^[a-f0-9]{40}$ ]]
[[ ! -e "/var/lib/cs2-inventory/pre-deploy-$commit" ]] || { echo "Existing backup, refusing overwrite" >&2; exit 2; }
[[ "$mode" == migrate || "$mode" == --no-migrations ]] || { echo "Invalid release mode" >&2; exit 2; }
base=/opt/cs2-inventory
exec 9<"$base/releases"
flock -n 9
release="$base/releases/$commit"
current="$base/current"
old=$(readlink -f "$current" 2>/dev/null || true)
state=/var/lib/cs2-inventory
backup="$state/pre-deploy-$commit"
legacy_active=$(systemctl is-active cs2-inventory.service 2>/dev/null || true)

db_backup_ready=0
units_ready=0
switched=0
rollback() {
  code=$?
  if [[ $code -ne 0 ]]; then
    systemctl stop cs2-inventory-web cs2-inventory-worker cs2-inventory-schedule.timer cs2-inventory-schedule.service cs2-inventory-cleanup.timer cs2-inventory-cleanup.service cs2-inventory-extra-scan.timer cs2-inventory-extra-scan.service >/dev/null 2>&1 || true
    if [[ "$switched" == 1 && -n "$old" && -d "$old" ]]; then ln -sfn "$old" "$current.rollback"; mv -Tf "$current.rollback" "$current"; fi
    if [[ "$db_backup_ready" == 1 && "$mode" == migrate && -f "$backup/cs2_inventory.db" ]]; then
      rm -f "$state/cs2_inventory.db-wal" "$state/cs2_inventory.db-shm"
      cp -f "$backup/cs2_inventory.db" "$state/cs2_inventory.db"
      chown cs2inventory:cs2inventory "$state/cs2_inventory.db"
    fi
    if [[ "$units_ready" == 1 ]]; then
      systemctl disable cs2-inventory-extra-scan.timer >/dev/null 2>&1 || true
      for unit in web.service worker.service schedule.service schedule.timer cleanup.service cleanup.timer extra-scan.service extra-scan.timer; do
        src="$backup/cs2-inventory-$unit"
        if [[ -f "$src" ]]; then
          cp -f "$src" "/etc/systemd/system/cs2-inventory-$unit"
        else
          rm -f "/etc/systemd/system/cs2-inventory-$unit"
        fi
      done
      systemctl daemon-reload
    fi
    if [[ "$legacy_active" == "active" ]]; then
      systemctl enable --now cs2-inventory.service || true
    else
      systemctl restart cs2-inventory-web cs2-inventory-worker || true
      systemctl start cs2-inventory-schedule.timer || true
      systemctl start cs2-inventory-cleanup.timer || true
      if [[ -f /etc/systemd/system/cs2-inventory-extra-scan.timer ]]; then systemctl enable --now cs2-inventory-extra-scan.timer; fi
    fi
    echo "ROLLBACK old=$old exit=$code" >&2
  fi
  exit "$code"
}

install -d -o cs2inventory -g cs2inventory -m 0750 "$state"
install -d -o root -g root -m 0755 "$release"
install -d -o root -g root -m 0700 "$backup"
trap rollback EXIT
systemctl stop cs2-inventory-extra-scan.timer cs2-inventory-extra-scan.service >/dev/null 2>&1 || true
systemctl stop cs2-inventory-web cs2-inventory-worker cs2-inventory-schedule.timer
systemctl stop cs2-inventory-schedule.service cs2-inventory-cleanup.timer cs2-inventory-cleanup.service >/dev/null 2>&1 || true
if [[ -f "$state/cs2_inventory.db" ]]; then
  umask 077
  python3 - "$state/cs2_inventory.db" "$backup/cs2_inventory.db" <<'PY'
import sqlite3, sys
source = sqlite3.connect(sys.argv[1])
target = sqlite3.connect(sys.argv[2])
with target:
    source.backup(target)
assert target.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
assert not target.execute("PRAGMA foreign_key_check").fetchone()
target.close(); source.close()
PY
  umask 022
  db_backup_ready=1
fi
for unit in web.service worker.service schedule.service schedule.timer cleanup.service cleanup.timer extra-scan.service extra-scan.timer; do
  src="/etc/systemd/system/cs2-inventory-$unit"
  [[ -f "$src" ]] && cp -a "$src" "$backup/cs2-inventory-$unit"
done
units_ready=1

tar -xzf "$archive" -C "$release"
chown -R root:root "$release"
python3 -I -B "$release/scripts/storage_summary.py"
python3 -m venv "$base/venv"
"$base/venv/bin/pip" install --disable-pip-version-check -q -r "$release/requirements.txt"
if [[ "$mode" == migrate ]]; then
(cd "$release" && PYTHONPATH="$release/src" CS2_STATE_DIR="$state" \
  INVENTORY_OBSERVATION_CACHE="$state/observations.json" \
  "$base/venv/bin/alembic" upgrade head)
PYTHONPATH="$release/src" CS2_STATE_DIR="$state" INVENTORY_OBSERVATION_CACHE="$state/observations.json" \
  "$base/venv/bin/python" -m cs2_inventory.cli init-db
analysis_args=()
if [[ -n "${CS2_HISTORY_INPUT:-}" ]]; then
  analysis_args+=(--history "$CS2_HISTORY_INPUT")
fi
PYTHONPATH="$release/src" CS2_STATE_DIR="$state" "$base/venv/bin/python" "$release/scripts/backfill_analysis.py" "${analysis_args[@]}"
fi
PYTHONPATH="$release/src" CS2_STATE_DIR="$state" INVENTORY_OBSERVATION_CACHE="$state/observations.json" \
  "$base/venv/bin/python" -m cs2_inventory.reporting_backfill --diagnostics-only
for db_file in "$state"/cs2_inventory.db{,-wal,-shm} "$state/observations.json"; do
  if [[ -f "$db_file" ]]; then chown cs2inventory:cs2inventory "$db_file"; chmod 0640 "$db_file"; fi
done

install -o root -g root -m 0644 "$release/deploy/cs2-inventory-web.service" /etc/systemd/system/
install -o root -g root -m 0644 "$release/deploy/cs2-inventory-worker.service" /etc/systemd/system/
install -o root -g root -m 0644 "$release/deploy/cs2-inventory-schedule.service" /etc/systemd/system/
install -o root -g root -m 0644 "$release/deploy/cs2-inventory-schedule.timer" /etc/systemd/system/
install -o root -g root -m 0644 "$release/deploy/cs2-inventory-cleanup.service" /etc/systemd/system/
install -o root -g root -m 0644 "$release/deploy/cs2-inventory-cleanup.timer" /etc/systemd/system/
for unit in extra-scan.timer extra-scan.service; do
  install -o root -g root -m 0644 "$release/deploy/cs2-inventory-$unit" /etc/systemd/system/
done
ln -sfn "$release" "$current.next"
switched=1
mv -Tf "$current.next" "$current"
systemctl daemon-reload
systemctl disable --now cs2-inventory.service >/dev/null 2>&1 || true
systemctl enable cs2-inventory-web cs2-inventory-worker cs2-inventory-schedule.timer cs2-inventory-cleanup.timer
systemctl restart cs2-inventory-web cs2-inventory-worker
systemctl start cs2-inventory-schedule.timer
systemctl start cs2-inventory-cleanup.timer
systemctl enable --now cs2-inventory-extra-scan.timer

healthy=0
for _ in $(seq 1 30); do
  if ready=$(curl -fsS http://127.0.0.1:5060/ready); then healthy=1; break; fi
  sleep 1
done
test "$healthy" -eq 1
echo "$ready"
for unit in web.service worker.service schedule.timer cleanup.timer extra-scan.timer; do
  systemctl is-active --quiet "cs2-inventory-$unit"
  systemctl is-enabled --quiet "cs2-inventory-$unit"
done
echo "DEPLOYED_COMMIT=$commit"
echo "OLD_RELEASE=$old"
echo "NEW_RELEASE=$release"
trap - EXIT
