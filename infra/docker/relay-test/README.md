# Relay test rig (#538)

The relay path of ADR 0030 Design A, end to end in containers on one machine. It's free: no VPS, no domain, no real CA.

```
bash infra/docker/relay-test/run.sh
```

| Container | Role |
|---|---|
| `relay` | The "VPS": `python -m jarvis_relay`, ports 443 and 8443 on the rig network only |
| `pebble` | Fake ACME CA (Let's Encrypt's test server), validating TLS-ALPN-01 on port 443 |
| `challtestsrv` | Fake DNS for Pebble: every name resolves to the relay |
| `laptop` | The connector, plus the stand-in core on `127.0.0.1` |
| `lego` | ACME client in the laptop's network namespace; gets the laptop's certificate through the relay |
| `client` | Runs `check_rig.py` (below) |

`check_rig.py` passes only if all of these hold:
- HTTPS through the relay verifies against Pebble's root alone, so the certificate came by ACME through the relay.
- The core sees the client's own address.
- A client-sent PROXY header is refused.
- A connector key the relay doesn't hold is refused.
- The laptop has no reachable port.

Everything secret is generated per run by `init_rig.py` and lives in a volume the script removes at the end. Images are pinned by digest. Nothing is published to the host.

It is not in CI; run it by hand when the relay changes. The in-process tests and the evals (`services/relay/tests`, `evals/security/test_relay_evals.py`) run in CI.
