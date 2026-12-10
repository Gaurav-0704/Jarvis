#!/usr/bin/env bash
# Relay rig end to end, locally, in containers (#538). Free: no VPS, no
# domain, no real CA. Needs Docker with compose. Exit 0 only if every check
# passes. Always tears the rig down, volumes included.
#   bash infra/docker/relay-test/run.sh
set -euo pipefail
cd "$(dirname "$0")"
compose=(docker compose -f compose.yaml)
cleanup() { "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || true; }
trap cleanup EXIT
cleanup

"${compose[@]}" build init
"${compose[@]}" run --rm init
"${compose[@]}" up -d challtestsrv pebble relay laptop
for _ in $(seq 60); do
  "${compose[@]}" logs relay | grep -q "connector connected" && break
  sleep 1
done
# Pebble validates TLS-ALPN-01 at jarvis.example.test:443, which its DNS
# (challtestsrv) points at the relay, which routes it to the laptop.
if ! "${compose[@]}" run --rm lego; then
  "${compose[@]}" logs relay laptop pebble
  exit 1
fi
status=0
"${compose[@]}" run --rm client || status=$?
if [ "$status" -ne 0 ]; then
  "${compose[@]}" logs relay laptop
fi
exit "$status"
