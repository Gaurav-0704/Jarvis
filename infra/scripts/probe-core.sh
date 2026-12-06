#!/usr/bin/env bash
# Start a core image and check it: /health is 200, framework docs are off,
# the web app is served at /app/ while API paths still need auth, and the
# process does not run as root. Then the root start path (#116): started as
# root with a volume at /data, the entrypoint must drop to 10001:10001 with
# no new privileges and hand /data/audit to the app, which can write a
# checkpoint there.
#   bash infra/scripts/probe-core.sh <image> [extra docker run args...]
set -euo pipefail
IMAGE="$1"; shift
NAME="jarvis-probe-$$"
ROOT_NAME="jarvis-probe-root-$$"
VOLUME="jarvis-probe-data-$$"
PORT="${PROBE_PORT:-18000}"
ROOT_PORT="${PROBE_ROOT_PORT:-18001}"

cleanup() {
  docker rm -f "$NAME" "$ROOT_NAME" >/dev/null 2>&1 || true
  docker volume rm -f "$VOLUME" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker run -d --name "$NAME" -p "127.0.0.1:${PORT}:8000" \
  -e JARVIS_ENVIRONMENT=test "$@" "$IMAGE" >/dev/null

for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then break; fi
  sleep 1
done

fail() { echo "probe failed: $*"; docker logs "$NAME" | tail -50; exit 1; }

# No database here, so no job worker: it reads "off" (#95).
[ "$(curl -s "http://127.0.0.1:${PORT}/health")" = '{"status":"ok","worker":"off"}' ] || fail "/health"
for path in /docs /redoc /openapi.json; do
  # Print the status code on its own last line (portable; no /dev/null output).
  code=$(curl -s -w '\n%{http_code}' "http://127.0.0.1:${PORT}${path}" | tail -n1)
  [ "$code" = "404" ] || fail "$path returned $code"
done
# Web app (#33): / redirects to /app/, and app routes serve the shell with a
# CSP. (API auth with the web app mounted is covered by tests/test_web.py;
# this probe has no database.)
code=$(curl -s -w '\n%{http_code}' "http://127.0.0.1:${PORT}/" | tail -n1)
[ "$code" = "307" ] || fail "/ returned $code (want 307)"
headers=$(curl -s -D - "http://127.0.0.1:${PORT}/app/tasks" | tr -d '\r' || true)
echo "$headers" | grep -qi "^content-security-policy: default-src 'self'" || fail "/app/tasks missing CSP"
echo "$headers" | head -n1 | grep -q " 200" || fail "/app/tasks not 200"
echo "$headers" | grep -q 'id="root"' || fail "/app/tasks did not serve the app shell"
uid=$(docker exec "$NAME" id -u)
[ "$uid" != "0" ] || fail "container runs as root"
# Both start paths run as 10001:10001 (#116).
ids=$(docker exec "$NAME" awk '/^Uid:/{u=$2} /^Gid:/{g=$2} END{print u":"g}' /proc/1/status)
[ "$ids" = "10001:10001" ] || fail "default path runs as $ids (want 10001:10001)"
# Package data must ship in the image: default policy and migration template.
docker exec "$NAME" python -c "
from importlib import resources
from jarvis_guardian.policy import default_policy
assert default_policy().rules
assert resources.files('jarvis_core.migrations').joinpath('script.py.mako').is_file()
" || fail "package data missing from image"
echo "probe ok: /health 200, docs 404, web app at /app/ with CSP, uid $uid, package data present"

# --- Root start path (#116), as Railway starts it with a volume
# (RAILWAY_RUN_UID=0). A throwaway audit key: the checkpoint path needs one.
CHECKPOINT=/data/audit/checkpoints.jsonl
AUDIT_KEY="p1:$(head -c 32 /dev/urandom | base64 | tr -d '\n')"
docker volume create "$VOLUME" >/dev/null
root_env=(--user 0 -v "$VOLUME:/data" -e JARVIS_ENVIRONMENT=test
  -e "JARVIS_AUDIT_CHECKPOINT_PATH=$CHECKPOINT" -e "JARVIS_AUDIT_KEYS=$AUDIT_KEY")
docker run -d --name "$ROOT_NAME" -p "127.0.0.1:${ROOT_PORT}:8000" \
  "${root_env[@]}" "$@" "$IMAGE" >/dev/null
NAME="$ROOT_NAME"  # fail() shows this container's logs from here on
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${ROOT_PORT}/health" >/dev/null 2>&1; then break; fi
  sleep 1
done
[ "$(curl -s "http://127.0.0.1:${ROOT_PORT}/health")" = '{"status":"ok","worker":"off"}' ] \
  || fail "root path: /health"
status=$(docker exec "$ROOT_NAME" cat /proc/1/status)
field() { echo "$status" | awk -v k="$1:" '$1==k{print $2}'; }
[ "$(field Uid)" = "10001" ] || fail "root path: pid 1 uid $(field Uid) (want 10001)"
[ "$(field Gid)" = "10001" ] || fail "root path: pid 1 gid $(field Gid) (want 10001)"
[ "$(field NoNewPrivs)" = "1" ] || fail "root path: NoNewPrivs $(field NoNewPrivs) (want 1)"
groups=$(echo "$status" | awk '$1=="Groups:"{$1=""; print}' | tr -d ' \t')
[ -z "$groups" ] || fail "root path: supplementary groups kept ($groups)"
audit_dir=$(docker exec "$ROOT_NAME" stat -c '%u:%g %a' /data/audit)
[ "$audit_dir" = "10001:10001 700" ] \
  || fail "root path: /data/audit is $audit_dir (want 10001:10001 700)"
# The app writes its checkpoint with the same code and identity: the same
# image, started as root through the same entrypoint (this probe has no
# database, so the checkpoint job itself has no chain to anchor).
docker run --rm "${root_env[@]}" "$IMAGE" python -c "
import os
from datetime import UTC, datetime
from pathlib import Path

from jarvis_core import audit_checkpoint as cp
from jarvis_core.settings import get_settings
from jarvis_guardian.audit import AuditKeys

ring = get_settings().audit_keyring()
keys = AuditKeys.derive(ring.keys, ring.primary)
path = Path(os.environ['JARVIS_AUDIT_CHECKPOINT_PATH'])
cp.append_line(path, cp.sign(keys, 'probe', 1, '0' * 64, datetime.now(UTC)))
assert cp.read_file(path, keys).latest['probe'].seq == 1
assert (os.getuid(), os.getgid()) == (10001, 10001)
" || fail "root path: checkpoint write"
file=$(docker exec "$ROOT_NAME" stat -c '%u:%g %a' "$CHECKPOINT")
[ "$file" = "10001:10001 600" ] \
  || fail "root path: checkpoint file is $file (want 10001:10001 600)"
echo "probe ok: root path runs as 10001:10001 with NoNewPrivs, /data/audit 0700, checkpoint written"
