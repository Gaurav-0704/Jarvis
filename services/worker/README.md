# services/worker

Not a separate process any more. ADR 0017 moved the whole core onto the owner's laptop, so the work the brief gave the "laptop worker" now runs in the core itself:
- heavy research;
- model calls through the gateway on the API key.

The stack is `infra/laptop/` (Phase 4 slice 1).

The phone path is a private Tailscale tailnet (ADR 0030, Phase 4 slice 2): a sidecar container next to the core. Like everything on the laptop it connects outbound only and never opens a public port (CLAUDE.md rule 13).

## The relay connector (`jarvis_worker`, Phase 10 slice 5, #538)
This is the laptop side of the public relay (ADR 0030 Design A, `services/relay`). The connector:
- dials the relay out of the laptop over TLS, checking the relay's own name;
- proves itself with an Ed25519 key made on the laptop;
- joins each client stream the relay announces to the core's local listener.

It passes bytes through unchanged: the client's TLS ends in the core. If the connection drops, it reconnects with capped, jittered backoff.

```
python -m jarvis_worker keygen /path/to/connector.key   # never overwrites; prints the relay config line
python -m jarvis_worker connect connector.toml
```

```toml
[connector]
relay = "relay.example.org:8443"
relay_ca = ""                      # empty = the system's roots
name = "jarvis.example.org"
key_file = "connector.key"         # owner-only (0600), refused otherwise
target = "127.0.0.1:8443"          # the core's loopback PROXY-v2 listener (#542)
```

It is not in the laptop stack yet (#542): nothing uses it until the owner has a VPS and a domain (D1, D11).
