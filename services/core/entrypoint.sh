#!/bin/sh
# Container entrypoint (#18, ADR 0015).
#
# The image runs as the unprivileged user 10001. Railway mounts volumes owned
# by root, so with a volume for the audit checkpoint file the owner sets
# RAILWAY_RUN_UID=0 and the container starts as root. In that case only, this
# script hands the checkpoint directory to 10001 and drops to it (no new
# privileges) before running the command. Started as 10001 (the default),
# it just runs the command.
set -eu
if [ "$(id -u)" = "0" ]; then
  if [ -n "${JARVIS_AUDIT_CHECKPOINT_PATH:-}" ]; then
    dir=$(dirname "$JARVIS_AUDIT_CHECKPOINT_PATH")
    mkdir -p "$dir"
    chown 10001:10001 "$dir"
    chmod 0700 "$dir"
    if [ -e "$JARVIS_AUDIT_CHECKPOINT_PATH" ]; then
      chown 10001:10001 "$JARVIS_AUDIT_CHECKPOINT_PATH"
    fi
  fi
  exec setpriv --reuid=10001 --regid=10001 --clear-groups --no-new-privs -- "$@"
fi
exec "$@"
