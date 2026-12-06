#!/usr/bin/env bash
# Restore a backup made by backup.sh into a FRESH laptop stack (#148). Run in WSL:
#   bash infra/laptop/restore.sh /mnt/c/.../jarvis-20261205T030000Z /dev/shm/age.key
#
# - The first argument is the backup's path without the extension.
# - The second is your age private key. Put a copy on a RAM disk (/dev/shm)
#   for the restore and delete it yourself afterwards (the script reminds you
#   on exit; it doesn't delete a file you pass it, in case it is your only
#   copy). It is never copied anywhere else.
# - Refuses if the checkpoint volume already holds a file: an older backup
#   must not replace newer signed checkpoints.
# - The secrets in $JARVIS_SECRETS_DIR must hold the SAME keyrings as when
#   the backup was made (from your password manager): the database's text
#   is sealed with them (ADR 0009) and the audit chain is keyed (ADR 0015).
# - Refuses if the database already has tables: restore never overwrites.
#
# Steps: checksums, database, app role and grants (migrate), checkpoint file,
# then a read-only audit check of every owner's chain against that file.
# Start the core afterwards with `docker compose ... up -d`.
set -euo pipefail

AGE=${AGE:-age}
USAGE="usage: restore.sh <backup path without extension> <age identity file>"
# Resolved before the cd below, so relative paths work.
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
# On every exit, success or failure: the private key file is still there.
trap 'echo "reminder: delete the age private key now if it is a temporary copy: rm $IDENTITY" >&2' EXIT
[ -f "$ENV_FILE" ] || { echo "missing $ENV_FILE (copy infra/laptop/laptop.env.example)" >&2; exit 1; }
# shellcheck disable=SC2206  # extra compose flags, split on spaces on purpose
COMPOSE=(docker compose -f compose.yaml --env-file "$ENV_FILE" ${JARVIS_COMPOSE_ARGS:-})

for f in "$BASE.dump.age" "$BASE.checkpoints.age" "$BASE.sha256"; do
  [ -f "$f" ] || { echo "missing $f" >&2; exit 1; }
done
(cd "$(dirname "$BASE")" && sha256sum --check --quiet "$(basename "$BASE").sha256")

"${COMPOSE[@]}" up -d --wait db
tables=$("${COMPOSE[@]}" exec -T db psql -U jarvis -d jarvis -tAc \
  "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
if [ "$tables" != "0" ]; then
  echo "refusing: the database already has $tables tables (restore needs a fresh volume)" >&2
  exit 1
fi
# Past the refusal: one-off core containers below take the core's fixed
# tailnet address, so a core left running (and its sidecar) is stopped.
"${COMPOSE[@]}" stop core tailscale >/dev/null 2>&1 || true
# The live checkpoint file is the evidence of a rollback: a restored older
# backup must never overwrite newer signed checkpoints. Removing it is a
# deliberate step (`docker volume rm <project>_audit-checkpoints`), not a
# side effect of wiping only the database.
existing=$("${COMPOSE[@]}" run --rm -T --no-deps --entrypoint sh core -c \
  'f=/var/lib/jarvis/audit/checkpoints.jsonl; if [ -e "$f" ]; then echo present; fi')
if [ -n "$existing" ]; then
  echo "refusing: the audit-checkpoints volume already holds a checkpoint file (newer signed checkpoints would be lost); remove that volume deliberately first" >&2
  exit 1
fi

# The dump grants to jarvis_app, a cluster role the dump doesn't carry.
"${COMPOSE[@]}" exec -T db psql -U jarvis -d jarvis -v ON_ERROR_STOP=1 -qc \
  "DO \$\$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'jarvis_app') THEN CREATE ROLE jarvis_app NOLOGIN; END IF; END \$\$"

$AGE -d -i "$IDENTITY" "$BASE.dump.age" \
  | "${COMPOSE[@]}" exec -T db pg_restore -U jarvis -d jarvis --single-transaction --exit-on-error

# Migrations to head (a no-op on a current dump), grants, the app role's login.
"${COMPOSE[@]}" run --rm migrate

# The checkpoint file back into its volume, then the read-only check.
$AGE -d -i "$IDENTITY" "$BASE.checkpoints.age" \
  | "${COMPOSE[@]}" run --rm -T --no-deps --entrypoint sh core -c \
      'umask 077; cat > /var/lib/jarvis/audit/checkpoints.jsonl'
"${COMPOSE[@]}" run --rm -T --no-deps core \
  python -m jarvis_core.audit_verify /var/lib/jarvis/audit/checkpoints.jsonl
echo "restore done and the audit log verifies. Start the core: docker compose -f infra/laptop/compose.yaml up -d"
