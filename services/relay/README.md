# services/relay

The TLS-passthrough relay of ADR 0030 Design A (Phase 10 slice 5, #538). It gives the owner's laptop a public address. The laptop opens no port, and nothing in the middle holds a key that decrypts the traffic.

```
phone ──TLS (laptop's cert)──▶ relay :443 ──tunnel (laptop dialled out)──▶ connector ──▶ core 127.0.0.1
                               reads SNI only                               (services/worker)
```

## What it does
- **Routes by SNI only.** It reads the TLS records holding the ClientHello and takes the one `server_name` (`clienthello.py`). It refuses anything else: no SNI, plaintext, a non-ClientHello, or a client's own PROXY header. It forwards the bytes it read unchanged.
- **Never terminates TLS.** It has no certificate for a laptop's name. The client's TLS ends in the core with the laptop's own certificate, which the laptop gets by ACME (ADR 0030 point 4).
- **Client address by PROXY protocol v2** (`proxy_v2.py`). The header goes in front of each stream, so the core can rate-limit per address. The core may trust it only on the connector's loopback listener (#542).
- **Laptops authenticate with Ed25519** (`wire.py`). The relay holds only each laptop's public key. Every connection signs a fresh 32-byte nonce, bound to its role, name and stream id, so a captured signature can't be replayed.
- **No admin API, no payload logs, no client-address logs.** Configuration is one TOML file (`config.py`). SIGHUP reloads it. A laptop removed, or given a new key, loses its tunnel and every open stream at once. That is how a stolen connector key is cut off. A handshake begun before the change is checked against the new key, with no gap to race.
- **Limits:** clients get 3 s to send a ClientHello. At most 1024 can be mid-handshake, and at most 8 of them from one address. One address may hold at most 16 of a laptop's streams. The tunnel port allows at most 256 unauthenticated connections, with 10 s for each step. Each laptop gets 256 streams (configurable) and 10 s to pick one up. A stream ends after 5 minutes with no bytes either way.
- **Not defended:** slow clients from many addresses (128 or more, at 8 each) can still fill the 1024 handshake slots (slowloris). This is inherent in a public TLS front door. The fix, if it's ever needed, is a per-address cap at the VPS firewall.

## Tunnel protocol (`wire.py`)
The connector keeps one **control** connection to the relay's tunnel port, over TLS with the relay's own name. For each client the relay sends `open <stream id>` on it. The connector then dials a **data** connection for that stream. The relay writes the PROXY v2 header and the client's ClientHello into it, then copies bytes both ways.

Each connection starts with `hello` → `challenge` (nonce) → `auth` (signature) → `ok`. Frames are a 4-byte length plus JSON, at most 4 KiB.

**A deviation from ADR 0030, to review:** the ADR says "a multiplexed stream protocol". This slice uses one outbound TLS connection per stream instead:
- **Kept:** the outbound-only and key-auth properties.
- **Gained:** each stream gets TCP's own flow control, and there is no multiplexer code to get wrong (window accounting, head-of-line blocking).
- **Cost:** one extra connection setup between laptop and relay per client stream, about 1-2 round trips. If that latency matters later, a multiplexer can replace the data connections without changing the relay's client side.

## Config
```toml
[relay]
public_listen = "[::]:443"
tunnel_listen = "[::]:8443"
tunnel_cert = "/etc/jarvis-relay/tunnel.crt"   # the relay's own name
tunnel_key = "/etc/jarvis-relay/tunnel.key"
max_streams_per_laptop = 256

[[laptop]]
name = "jarvis.example.org"
public_key = "<from: python -m jarvis_worker keygen <key-file>>"
```
Run it with `python -m jarvis_relay relay.toml`.

## Tests
- `tests/test_parsers.py`: ClientHello, PROXY v2, auth binding, config.
- `tests/test_relay.py`: relay, connector and a stand-in core end to end in one process, with real sockets and TLS.
- `evals/security/test_relay_evals.py`: stolen connector key, forged client address, a relay that can't read traffic. Each eval has a positive control.
- `infra/docker/relay-test/`: the same path in containers, with a fake VPS, a fake ACME CA (Pebble) issuing the laptop's certificate by TLS-ALPN-01 through the relay, and a client. Run it with `bash infra/docker/relay-test/run.sh`.

`jarvis_relay.standin` is a stand-in for the core, used by the tests and the rig. It is not the core.

Deployment needs a VPS and a domain, an owner purchase (D1, D11). See `docs/self-hosting/relay.md`.
