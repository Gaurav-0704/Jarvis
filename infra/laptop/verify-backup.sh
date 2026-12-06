#!/usr/bin/env bash
# Restore drill without restoring (Phase 6 slice 3, #150). Run in WSL:
#   bash infra/laptop/verify-backup.sh /mnt/c/.../jarvis-20261205T030000Z /dev/shm/age.key
#
# Checks a backup without touching the live database: the checksums match,
# the whole dump decrypts with your key (age authenticates every chunk) and
# pg_restore reads every entry, and the checkpoint file decrypts. Nothing is
# written to disk in plain text (the streams go straight into pg_restore,
# whose output is /dev/null, and a line count). For a full restore, use restore.sh on a fresh
# stack (test-laptop-stack.sh shows the whole cycle).
#
# Like restore.sh, it never copies or deletes the key file you pass; delete
# a temporary copy yourself afterwards.
set -euo pipefail

AGE=${AGE:-age}
USAGE="usage: verify-backup.sh <backup path without extension> <age identity file>"
BASE=$(realpath -m "${1:?$USAGE}")
IDENTITY=$(realpath -m "${2:?$USAGE}")
ENV_FILE=$(realpath -m "${JARVIS_ENV_FILE:-$HOME/.jarvis/laptop.env}")
# One backup, restore or check at a time (#150): the same lock as
# backup-cycle.sh.
LOCK=${JARVIS_BACKUP_LOCK:-$HOME/.jarvis/backup.lock}
mkdir -p "$(dirname "$LOCK")"
exec 9>"$LOCK"
flock -n 9 || { echo "another backup, restore or check is running" >&2; exit 3; }
cd "$(dirname "$0")"
trap 'echo "reminder: delete the age private key now if it is a temporary copy: rm $IDENTITY" >&2' EXIT
# shellcheck disable=SC2206  # extra compose flags, split on spaces on purpose
COMPOSE=(docker compose -f compose.yaml --env-file "$ENV_FILE" ${JARVIS_COMPOSE_ARGS:-})

for f in "$BASE.dump.age" "$BASE.checkpoints.age" "$BASE.sha256"; do
  [ -f "$f" ] || { echo "missing $f" >&2; exit 1; }
done
(cd "$(dirname "$BASE")" && sha256sum --check --quiet "$(basename "$BASE").sha256")
echo "ok - checksums match"

# The whole stream: age authenticates every chunk and pg_restore reads every
# entry (its SQL output goes to /dev/null inside the db container). A cut or
# corrupted file fails here, not only one with a bad table of contents.
$AGE -d -i "$IDENTITY" "$BASE.dump.age" \
  | "${COMPOSE[@]}" exec -T db pg_restore -f /dev/null
echo "ok - the whole dump decrypts and pg_restore reads every entry"
entries=$($AGE -d -i "$IDENTITY" "$BASE.dump.age" \
  | "${COMPOSE[@]}" exec -T db pg_restore --list | grep -c ' TABLE DATA ' || true)
[ "${entries:-0}" -gt 0 ] || { echo "FAIL - the dump has no table data" >&2; exit 1; }
echo "ok - it has $entries tables with data"

lines=$($AGE -d -i "$IDENTITY" "$BASE.checkpoints.age" | wc -l)
echo "ok - the checkpoint file decrypts ($lines lines)"
echo "backup $(basename "$BASE") verified"
