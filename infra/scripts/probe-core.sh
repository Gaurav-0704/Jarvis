#!/usr/bin/env bash
# Start a core image and check it: /health is 200, framework docs are off,
# the web app is served at /app/ while API paths still need auth, and the
# process does not run as root.
#   bash infra/scripts/probe-core.sh <image> [extra docker run args...]
set -euo pipefail
IMAGE="$1"; shift
NAME="jarvis-probe-$$"
PORT="${PROBE_PORT:-18000}"

cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; }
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
# Package data must ship in the image: default policy and migration template.
docker exec "$NAME" python -c "
from importlib import resources
from jarvis_guardian.policy import default_policy
assert default_policy().rules
assert resources.files('jarvis_core.migrations').joinpath('script.py.mako').is_file()
" || fail "package data missing from image"
echo "probe ok: /health 200, docs 404, web app at /app/ with CSP, uid $uid, package data present"
