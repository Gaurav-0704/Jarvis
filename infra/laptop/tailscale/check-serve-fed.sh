#!/bin/sh
# The federation node's entrypoint (Phase 10 slice 2, ADR 0034, D1 (b)).
# This is the node the owner shares with a peer, so it must expose the
# federation paths and nothing else. Refuse to start unless serve-fed.json:
#  - has no Funnel (never public: CLAUDE.md rule 13);
#  - has exactly the allowed handlers, each proxying to the core's fixed
#    address on JARVIS_TAILNET_PREFIX with the same path, and no "/" handler
#    (the app, /auth and every other route stay unreachable).
# Then hand over to Tailscale's containerboot. With TS_CHECK_ONLY=1 it only
# checks.
set -eu
prefix=${JARVIS_TAILNET_PREFIX:?JARVIS_TAILNET_PREFIX is not set}
config=${TS_SERVE_CONFIG:-/config/serve.json}
refuse() {
  echo "refusing to start: $*" >&2
  exit 1
}

printf '%s\n' "$prefix" | grep -Eqx '[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}' \
  || refuse "JARVIS_TAILNET_PREFIX must be three dotted numbers, like 172.30.47"
core="http://${prefix}.3:8000"
quoted=$(printf '%s' "$core" | sed 's/[.]/\\./g')

[ -r "$config" ] || refuse "${config} is missing"
if grep -Eqi 'AllowFunnel|"Funnel"' "$config"; then
  refuse "${config} enables Funnel (public exposure is never allowed)"
fi
# Every handler key, and every proxy target.
handlers=$(grep -Eo '"/[^"]*"[[:space:]]*:[[:space:]]*\{' "$config" | grep -Eo '"/[^"]*"' | tr -d '"' | sort)
allowed=$(printf '%s\n' /.well-known/agent-card.json /federation/inbox | sort)
[ "$handlers" = "$allowed" ] \
  || refuse "${config} must serve exactly: $(echo "$allowed" | tr '\n' ' ')"
proxies=$(grep -Eo '"Proxy"[[:space:]]*:[[:space:]]*"[^"]*"' "$config" | wc -l | tr -d ' ')
[ "$proxies" = 2 ] || refuse "${config} must have exactly two Proxy handlers (found ${proxies})"
for path in $allowed; do
  qpath=$(printf '%s' "$path" | sed 's/[.]/\\./g')
  grep -Eq "\"${qpath}\"[[:space:]]*:[[:space:]]*\{[[:space:]]*\"Proxy\"[[:space:]]*:[[:space:]]*\"${quoted}${qpath}\"" "$config" \
    || refuse "${config}: ${path} must proxy to ${core}${path}"
done

if [ "${TS_CHECK_ONLY:-0}" = 1 ]; then
  echo "federation serve config matches ${core}"
  exit 0
fi
exec /usr/local/bin/containerboot
