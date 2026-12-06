#!/bin/sh
# The sidecar's entrypoint (#233 reviews). Refuse to start unless serve.json
# proxies to the core's fixed address on JARVIS_TAILNET_PREFIX and nowhere
# else, with no Funnel (Funnel would put the core on the public internet:
# CLAUDE.md rule 13). Then hand over to Tailscale's own containerboot.
# With TS_CHECK_ONLY=1 it only checks.
set -eu
prefix=${JARVIS_TAILNET_PREFIX:?JARVIS_TAILNET_PREFIX is not set}
config=${TS_SERVE_CONFIG:-/config/serve.json}
refuse() {
  echo "refusing to start: $*" >&2
  exit 1
}

# The prefix is three dotted octets and nothing else, so it can go into a
# regular expression safely once its dots are escaped.
printf '%s\n' "$prefix" | grep -Eqx '[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}' \
  || refuse "JARVIS_TAILNET_PREFIX must be three dotted numbers, like 172.30.47"
expected="http://${prefix}.3:8000"
quoted=$(printf '%s' "$expected" | sed 's/[.]/\\./g')

[ -r "$config" ] || refuse "${config} is missing"
if grep -Eqi 'AllowFunnel|"Funnel"' "$config"; then
  refuse "${config} enables Funnel (public exposure is never allowed)"
fi
proxies=$(grep -Eo '"Proxy"[[:space:]]*:[[:space:]]*"[^"]*"' "$config" | wc -l | tr -d ' ')
[ "$proxies" = 1 ] || refuse "${config} must have exactly one Proxy handler (found ${proxies})"
grep -Eq "\"Proxy\"[[:space:]]*:[[:space:]]*\"${quoted}\"" "$config" \
  || refuse "${config} must proxy to ${expected} (the core's address on JARVIS_TAILNET_PREFIX=${prefix})"

if [ "${TS_CHECK_ONLY:-0}" = 1 ]; then
  echo "serve config matches ${expected}"
  exit 0
fi
exec /usr/local/bin/containerboot
