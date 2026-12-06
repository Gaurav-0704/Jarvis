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
# written through a short-lived container (owner 10001, mode 0400), then the
# core is restarted to read it.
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

# The value goes to the container on stdin, never as an argument.
printf '%s' "$value" | docker run --rm -i --user 0 -v "$DIR:/s" --entrypoint sh "$IMAGE" -c "
  set -e
  umask 077
  cat > /s/.$NAME.tmp
  chown 10001:10001 /s/.$NAME.tmp
  chmod 0400 /s/.$NAME.tmp
  mv /s/.$NAME.tmp /s/$NAME
"
unset value
echo "set $NAME. Restart the core to read it:"
echo "  docker compose -f infra/laptop/compose.yaml --env-file ~/.jarvis/laptop.env up -d --force-recreate core"
