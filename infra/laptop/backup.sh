#!/usr/bin/env bash
# Encrypted backup of the laptop host (#148, owner decision D4). Run in WSL:
#   bash infra/laptop/backup.sh
#
# Writes to $JARVIS_BACKUP_DIR (a Windows folder, so it survives a WSL reset):
#   jarvis-<UTC time>.dump.age          pg_dump -Fc of the database
#   jarvis-<UTC time>.checkpoints.age   the signed audit checkpoint file (ADR 0015)
#   jarvis-<UTC time>.sha256            checksums of the two files above
# Both are encrypted to $JARVIS_BACKUP_RECIPIENT (an age public key); the
# private key stays offline in your password manager. The database dump is
# streamed straight into age: no plaintext copy touches the disk.
#
# The keyrings are NOT in the backup (a backup that holds its own keys
# protects nothing). Without the keys in your password manager a restored
# database is unreadable (ADR 0009).
#
# Phase 6 (Track D) schedules this, copies it off-site and alerts on failure.
set -euo pipefail

AGE=${AGE:-age}
ENV_FILE=$(realpath -m "${JARVIS_ENV_FILE:-$HOME/.jarvis/laptop.env}")
setting() { sed -n "s/^$1=//p" "$ENV_FILE" 2>/dev/null | tail -n 1; }
JARVIS_BACKUP_DIR=${JARVIS_BACKUP_DIR:-$(setting JARVIS_BACKUP_DIR)}
JARVIS_BACKUP_RECIPIENT=${JARVIS_BACKUP_RECIPIENT:-$(setting JARVIS_BACKUP_RECIPIENT)}
OUT=${JARVIS_BACKUP_DIR:?set JARVIS_BACKUP_DIR (for example /mnt/c/Users/<you>/Documents/JarvisBackups)}
RECIPIENT=${JARVIS_BACKUP_RECIPIENT:?set JARVIS_BACKUP_RECIPIENT (your age public key, age1...)}
OUT=$(realpath -m "$OUT")  # before the cd below, so a relative path works
# One backup, restore or check at a time (#150): the same lock as
# backup-cycle.sh.
LOCK=${JARVIS_BACKUP_LOCK:-$HOME/.jarvis/backup.lock}
if [ "${JARVIS_BACKUP_LOCK_HELD:-}" != 1 ]; then  # the cycle holds it
  mkdir -p "$(dirname "$LOCK")"
  exec 9>"$LOCK"
  flock -n 9 || { echo "another backup, restore or check is running" >&2; exit 3; }
fi
cd "$(dirname "$0")"
[ -f "$ENV_FILE" ] || { echo "missing $ENV_FILE (copy infra/laptop/laptop.env.example)" >&2; exit 1; }
# shellcheck disable=SC2206  # extra compose flags, split on spaces on purpose
COMPOSE=(docker compose -f compose.yaml --env-file "$ENV_FILE" ${JARVIS_COMPOSE_ARGS:-})

case "$RECIPIENT" in
  age1*) ;;
  *) echo "JARVIS_BACKUP_RECIPIENT must be an age public key (age1...)" >&2; exit 1 ;;
esac
command -v "${AGE%% *}" >/dev/null || { echo "age not found: sudo apt install age" >&2; exit 1; }

mkdir -p "$OUT"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
base="$OUT/jarvis-$stamp"
trap 'rm -f "$base".*.partial' EXIT

# The checkpoint file (ids and hashes only; it may not exist yet) must match
# the dump: the hourly job appends to it and records it in the database, so a
# run during the dump would make a good backup fail its restore check. Read
# it before and after the dump and retry until it didn't change.
checkpoints() {
  "${COMPOSE[@]}" exec -T core sh -c \
    'f=/var/lib/jarvis/audit/checkpoints.jsonl; if [ -f "$f" ]; then cat "$f"; fi'
}
for attempt in 1 2 3; do
  before=$(checkpoints)
  "${COMPOSE[@]}" exec -T db pg_dump -U jarvis -d jarvis --format=custom \
    | $AGE -r "$RECIPIENT" -o "$base.dump.age.partial"
  after=$(checkpoints)
  [ "$before" = "$after" ] && break
  if [ "$attempt" = 3 ]; then
    echo "the checkpoint file kept changing during the dump; run the backup again" >&2
    exit 1
  fi
done
printf '%s\n' "$after" | $AGE -r "$RECIPIENT" -o "$base.checkpoints.age.partial"

mv "$base.dump.age.partial" "$base.dump.age"
mv "$base.checkpoints.age.partial" "$base.checkpoints.age"
(cd "$OUT" && sha256sum "jarvis-$stamp.dump.age" "jarvis-$stamp.checkpoints.age") >"$base.sha256"
echo "backup written: jarvis-$stamp (.dump.age, .checkpoints.age, .sha256)"
