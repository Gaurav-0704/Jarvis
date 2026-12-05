# ADR 0030: How the phone reaches the laptop core (outbound relay design)

Status: **accepted by the owner, 2026-12-05** (decision D1 in `docs/phases/phase-04.md`): Design B for v1.0, Design A built in Phase 10. Phase 4 Step A, issue #151. Follows ADR 0017. No code in this ADR.

## Context
ADR 0017 made the owner's laptop the v1.0 server and kept `CLAUDE.md` rule 13: no listening port on the laptop, outbound connections only, every endpoint authenticated. Phones must still reach the core from anywhere. ADR 0017 asked for a relay that "carries end-to-end protected traffic and holds no keys or data", and left open who runs it, its threat model, and how pairing keys are made and revoked.

Three facts constrain the design:
1. **The web app is served by the core, same origin** (ADR 0005). Whoever serves the JavaScript controls what the page does. So encryption added inside the app, carried by a relay that terminates TLS, protects nothing in a browser: the relay would serve the code. **TLS must end on the laptop.**
2. **Passkeys are bound to a host name** (`rp_id`, ADR 0002), and sessions to a non-extractable key with DPoP proofs checked on the path (ADR 0016). Whatever path we pick must give the phone and the laptop's own browser one stable host name with a valid certificate.
3. **Hosting facts** (checked 2026-12-04; Railway's from its support answers, not its versioned docs): Railway's HTTP edge terminates TLS on 443; its TCP proxy passes TLS through only on a port Railway assigns. Cloudflare Tunnel terminates TLS at Cloudflare's edge. Tailscale Funnel and a private tailnet keep TLS / WireGuard on the device.

## Options
- **A. Self-run TLS-passthrough relay.**
- **B. Private tailnet (Tailscale, no Funnel).**
- C. Cloudflare Tunnel: rejected, it reads the traffic (fails ADR 0017).
- D. Railway as relay: rejected for v1.0; TLS passthrough only on an assigned non-443 port.

## Design A: TLS-passthrough relay
```
phone ──TLS (ends on laptop)──► relay :443 ──[same bytes inside an outbound tunnel]──► laptop connector ──► core (127.0.0.1)
                                    ▲                                                     │
                                    └───────── laptop dials out, authenticates by key ─────┘
```
1. **Relay** (`services/relay`, small, first-party): listens on 443 on a VPS with a public IPv4. It reads only the TLS ClientHello's server name, looks up the one laptop registered for that name, and copies bytes both ways over that laptop's tunnel. It never terminates TLS, has no certificate for the name, logs no payload bytes, and has no admin API (configuration is a file on the VPS).
2. **Laptop connector** (`services/worker`): dials the relay outbound (TLS to the relay's own name, then a multiplexed stream protocol), authenticates with an Ed25519 key made on the laptop; the relay holds only the public key. Reconnects with backoff. Opens one local loopback connection per incoming stream to the core's TLS listener.
3. **Real client address**: the relay prepends a PROXY protocol v2 header to each stream; the core trusts it only on the connector's loopback listener, so ADR 0013's per-address limits keep working (it replaces Railway's `X-Real-IP`).
4. **Certificate only the laptop can get**: the laptop runs ACME (TLS-ALPN-01 through the relay, or DNS-01). The owner's DNS has `CAA 0 issue "letsencrypt.org; accounturi=<laptop's ACME account>"` and `CAA 0 issuewild ";"` (RFC 8657). The relay receives the name's traffic and could otherwise pass a challenge; without the laptop's account key it can't get a certificate. Certificate Transparency monitoring (owner step) catches anything else.
5. **Revocation**: replace the laptop key (relay config change) to cut a stolen connector off; revoke a phone with the existing device revoke (ADR 0002), which kills its sessions.
6. **When the laptop is away**: the relay closes the connection at once (it has no certificate, so it can't show a page). The app shell cached by the service worker shows the offline screen (phase doc D6).

## Design B: private tailnet
1. A Tailscale container runs next to the core on the laptop (outbound only, WireGuard). `tailscale serve` (or the core itself with a `tailscale cert` certificate) serves the core on the laptop's `*.ts.net` name, reachable only inside the tailnet.
2. Each phone runs the Tailscale app and joins the owner's tailnet. **Device approval** and **Tailnet Lock** are on, so neither a stolen Tailscale login nor Tailscale's coordination server can add a node unseen.
3. Client address: the device's tailnet address, read from the socket; ADR 0013 per-address limits apply per device.
4. Revocation: remove the device from the tailnet and revoke it in Jarvis (both).
5. When the laptop is away: the connection fails; the cached shell shows the offline screen.
6. Federation (Phase 10) still needs a public address: Design A is built then.

## Decision
**Design B (private tailnet) for v1.0**, built in Phase 4 slice 2, with device approval and Tailnet Lock on. **Design A (TLS-passthrough relay) is the accepted design for a public address**, built in Phase 10 when federation needs one. Owner decision D1, 2026-12-05.

## Consequences (both designs)
- `rp_id` and allowed origins become the laptop host name (configuration, ADR 0017). Staging keeps its own name and passkeys.
- No component in the middle holds a key that decrypts traffic; a test (Design A) or Tailnet Lock (Design B) is the evidence.
- The core's 401-on-every-route test, DPoP and step-up are unchanged; they matter more under Design A, where the core is reachable from the internet through the relay.
- Pairing (#45) runs on top of either path.
- New evals: `#154` (forged client address, stolen connector key, revoked device, WebSocket Origin), each with a positive control.

## What this does not protect against
- Malware running as the owner on the laptop (it can read the keys and the database).
- Availability: the relay operator or Tailscale can drop traffic; the laptop sleeping makes Jarvis unavailable.
- Metadata: the relay (A) sees client addresses, the server name, timing and sizes; Tailscale (B) sees which devices are in the tailnet and when they connect.
