#!/bin/sh
# The laptop (#538): the connector dials out to the relay; nothing listens
# beyond 127.0.0.1. Until the certificate exists, the connector's target drops
# the PROXY header and passes bytes to lego's TLS-ALPN-01 responder (127.0.0.1:5001);
# then the stand-in core takes over with the certificate Pebble issued.
set -eu
python -m jarvis_worker connect /shared/connector.toml &
python /rig/strip_proxy.py 127.0.0.1:8443 127.0.0.1:5001 &
strip=$!
cert=/shared/lego/certificates/jarvis.example.test.crt
key=/shared/lego/certificates/jarvis.example.test.key
while [ ! -s "$cert" ] || [ ! -s "$key" ]; do sleep 1; done
kill "$strip"
wait "$strip" 2>/dev/null || true
echo "laptop: certificate issued, serving the stand-in core"
exec python -m jarvis_relay.standin 127.0.0.1:8443 "$cert" "$key"
