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
cd "$(dirname "$0")"

AGE=${AGE:-age}
ENV_FILE=${JARVIS_ENV_FILE:-$HOME/.jarvis/laptop.env}
setting() { sed -n "s/^$1=//p" "$ENV_FILE" 2>/dev/null | tail -n 1; }
JARVIS_BACKUP_DIR=${JARVIS_BACKUP_DIR:-$(setting JARVIS_BACKUP_DIR)}
JARVIS_BACKUP_RECIPIENT=${JARVIS_BACKUP_RECIPIENT:-$(setting JARVIS_BACKUP_RECIPIENT)}
OUT=${JARVIS_BACKUP_DIR:?set JARVIS_BACKUP_DIR (for example /mnt/c/Users/<you>/Documents/JarvisBackups)}
RECIPIENT=${JARVIS_BACKUP_RECIPIENT:?set JARVIS_BACKUP_RECIPIENT (your age public key, age1...)}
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

"${COMPOSE[@]}" exec -T db pg_dump -U jarvis -d jarvis --format=custom \
  | $AGE -r "$RECIPIENT" -o "$base.dump.age.partial"

# The checkpoint file is ids and hashes only; it may not exist yet.
"${COMPOSE[@]}" exec -T core sh -c \
  'f=/var/lib/jarvis/audit/checkpoints.jsonl; if [ -f "$f" ]; then cat "$f"; fi' \
  | $AGE -r "$RECIPIENT" -o "$base.checkpoints.age.partial"

mv "$base.dump.age.partial" "$base.dump.age"
mv "$base.checkpoints.age.partial" "$base.checkpoints.age"
(cd "$OUT" && sha256sum "jarvis-$stamp.dump.age" "jarvis-$stamp.checkpoints.age") >"$base.sha256"
echo "backup written: jarvis-$stamp (.dump.age, .checkpoints.age, .sha256)"
