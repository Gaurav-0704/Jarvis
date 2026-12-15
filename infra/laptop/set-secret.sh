#!/usr/bin/env bash
# Fill or replace one secret you type yourself (hidden), in WSL:
#   bash infra/laptop/set-secret.sh anthropic_api_key
#   bash infra/laptop/set-secret.sh google_client_secret
#   bash infra/laptop/set-secret.sh twilio_api_key_secret
#   bash infra/laptop/set-secret.sh bootstrap_token     # Enter alone empties it
#
# Only these four can be set here. Keyrings and database passwords are made
# by init-secrets.sh and never replaced: a replaced encryption key makes the
# data unreadable (ADR 0009), and rotation has its own procedure.
# Nothing is printed and the value never goes on a command line. The file is
# written through a short-lived container (owner 10001, mode 0400).
#
# The file is rewritten in place (same inode), never replaced by a rename:
# Docker Desktop (WSL2) bind-mounts a secret file by inode, and a renamed
# file leaves the core's mount stale, so `restart` and `up -d` then fail with
# "error mounting ... no such file or directory" (#605). A running core keeps
# the old value until it is recreated, so this recreates it and says so.
#
# For tests: JARVIS_ENV_FILE, JARVIS_COMPOSE_ARGS ("-p name").
set -euo pipefail

DIR=${JARVIS_SECRETS_DIR:-$HOME/.jarvis/secrets}
IMAGE=${JARVIS_IMAGE:-jarvis-core:laptop}
NAME=${1:?usage: set-secret.sh anthropic_api_key|google_client_secret|twilio_api_key_secret|bootstrap_token}

case "$NAME" in
  anthropic_api_key) PATTERN='^(|sk-ant-[A-Za-z0-9_-]{30,})$' ;;
  google_client_secret) PATTERN='^(|[A-Za-z0-9_-]{20,})$' ;;
  twilio_api_key_secret) PATTERN='^(|[A-Za-z0-9]{32})$' ;;
  bootstrap_token) PATTERN='^(|[A-Za-z0-9]{20,})$' ;;
  *) echo "set-secret: $NAME can't be set here (made once by init-secrets.sh)" >&2; exit 1 ;;
esac
[ -d "$DIR" ] || { echo "set-secret: $DIR missing: run init-secrets.sh first" >&2; exit 1; }

printf '%s (input hidden, Enter alone leaves it empty): ' "$NAME" >&2
IFS= read -rs value || true
echo >&2
[[ $value =~ $PATTERN ]] || { echo "set-secret: that doesn't look like a $NAME; nothing written" >&2; exit 1; }

# The value goes to the container on stdin, never as an argument. It is
# staged in a temp file first (a leftover temp file, or a symlink in its
# place, is removed, never followed), so a value cut short on the way in
# never reaches the live secret. Then it is copied over the live file's
# contents (same inode). If that copy fails partway, the live secret may be
# empty or partial: the script says so, and the value stays in the temp file
# (root, 0600) until a rerun, which replaces it. A symlink in the live
# secret's place is refused, not followed.
TMPNAME=.$NAME.tmp
rc=0
printf '%s' "$value" | docker run --rm -i --user 0 -v "$DIR:/s" --entrypoint sh "$IMAGE" -c "
  set -e
  umask 077
  [ ! -L /s/$NAME ] || { echo 'set-secret: $NAME is a symlink; nothing written' >&2; exit 1; }
  rm -f /s/$TMPNAME
  set -C
  cat > /s/$TMPNAME
  set +C
  if [ -f /s/$NAME ]; then
    cat /s/$TMPNAME > /s/$NAME || exit 3
    rm -f /s/$TMPNAME
  else
    mv /s/$TMPNAME /s/$NAME
  fi
  chown 10001:10001 /s/$NAME
  chmod 0400 /s/$NAME
" || rc=$?
unset value
if [ "$rc" = 3 ]; then
  echo "set-secret: writing $NAME failed partway: $NAME in $DIR may now be empty or partial." >&2
  echo "The new value is still in $DIR/$TMPNAME (root, 0600). Run 'bash infra/laptop/set-secret.sh $NAME' again; it replaces that file." >&2
  exit 1
elif [ "$rc" != 0 ]; then
  echo "set-secret: $NAME was not written (docker exited with $rc); the old value is unchanged." >&2
  exit 1
fi
echo "set $NAME."

# Only the core mounts these four. If it is running, recreate it (a plain
# restart keeps the old value) so it reads the new one. Compose's own
# messages are shown on failure; they never carry a secret's value.
ENV_FILE=${JARVIS_ENV_FILE:-$HOME/.jarvis/laptop.env}
# shellcheck disable=SC2206  # extra compose flags, split on spaces on purpose
COMPOSE=(docker compose -f "$(dirname "$0")/compose.yaml" --env-file "$ENV_FILE" ${JARVIS_COMPOSE_ARGS:-})
RECREATE="docker compose -f infra/laptop/compose.yaml --env-file $ENV_FILE up -d --force-recreate --no-deps core"
if [ ! -f "$ENV_FILE" ]; then
  echo "no $ENV_FILE, so the core isn't set up here; it reads $NAME when it starts."
  exit 0
fi
running=$("${COMPOSE[@]}" ps -q --status running core) || {
  echo "set-secret: $NAME is set, but checking whether the core runs failed (above). To make it read the new value, run:" >&2
  echo "  $RECREATE" >&2
  exit 1
}
if [ -n "$running" ]; then
  echo "recreating the core so it reads the new $NAME..."
  err=$("${COMPOSE[@]}" up -d --force-recreate --no-deps core 2>&1 >/dev/null) || {
    echo "set-secret: $NAME is set, but recreating the core failed:" >&2
    echo "$err" >&2
    echo "Retry with: $RECREATE" >&2
    exit 1
  }
  echo "recreated the core; it now reads the new $NAME."
else
  echo "the core isn't running; it reads $NAME when it starts:"
  echo "  $RECREATE"
fi
