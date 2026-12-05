#!/bin/sh
# The sidecar's entrypoint (#233 re-review): refuse to start when
# serve.json doesn't proxy to the core's fixed address on
# JARVIS_TAILNET_PREFIX. Otherwise the core would trust a sidecar address
# while serve.json pointed elsewhere (or nowhere). Then hand over to
# Tailscale's own containerboot. With TS_CHECK_ONLY=1 it only checks.
set -eu
prefix=${JARVIS_TAILNET_PREFIX:?JARVIS_TAILNET_PREFIX is not set}
config=${TS_SERVE_CONFIG:-/config/serve.json}
expected="http://${prefix}.3:8000"
# Whitespace-tolerant; dots in the address are escaped for the regex.
quoted=$(printf '%s' "$expected" | sed 's/[.]/\\./g')
if ! grep -Eq "\"Proxy\"[[:space:]]*:[[:space:]]*\"${quoted}\"" "$config"; then
  echo "refusing to start: ${config} must proxy to ${expected} (the core's address on JARVIS_TAILNET_PREFIX=${prefix})" >&2
  exit 1
fi
if [ "${TS_CHECK_ONLY:-0}" = 1 ]; then
  echo "serve config matches ${expected}"
  exit 0
fi
exec /usr/local/bin/containerboot
