#!/bin/sh
# The federation node's entrypoint (Phase 10 slice 2, ADR 0034, D1 (b)).
# This is the node the owner shares with a peer, so it must expose the
# federation paths and nothing else. The serve config is not parsed (the
# image has no JSON tool, and a grep can be fooled by escapes such as "\/",
# a raw TCP forward or a second host entry): it must be exactly the expected
# config below, whitespace aside, for JARVIS_TAILNET_PREFIX. Anything else,
# however harmless it looks, is refused. Then hand over to Tailscale's
# containerboot. With TS_CHECK_ONLY=1 it only checks.
set -eu
prefix=${JARVIS_TAILNET_PREFIX:?JARVIS_TAILNET_PREFIX is not set}
config=${TS_SERVE_CONFIG:-/config/serve.json}
refuse() {
  echo "refusing to start: $*" >&2
  exit 1
}

printf '%s\n' "$prefix" | grep -Eqx '[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}' \
  || refuse "JARVIS_TAILNET_PREFIX must be three dotted numbers, like 172.30.47"
[ -r "$config" ] || refuse "${config} is missing"

core="http://${prefix}.3:8000"
expected=$(cat <<EOF
{
  "TCP": { "443": { "HTTPS": true } },
  "Web": {
    "\${TS_CERT_DOMAIN}:443": {
      "Handlers": {
        "/federation/inbox": { "Proxy": "${core}/federation/inbox" },
        "/federation/pair": { "Proxy": "${core}/federation/pair" },
        "/.well-known/agent-card.json": { "Proxy": "${core}/.well-known/agent-card.json" }
      }
    }
  }
}
EOF
)
squash() { tr -d ' \t\r\n'; }
[ "$(squash < "$config")" = "$(printf '%s' "$expected" | squash)" ] \
  || refuse "${config} must be exactly the federation serve config (only the inbox, pairing and the card, to ${core}; no TCP forwards, no Funnel)"

if [ "${TS_CHECK_ONLY:-0}" = 1 ]; then
  echo "federation serve config matches ${core}"
  exit 0
fi
exec /usr/local/bin/containerboot
