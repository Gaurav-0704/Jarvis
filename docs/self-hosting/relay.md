# A public address through your own relay (optional, not live yet)

**Status:** the relay and the laptop connector are built and tested locally (Phase 10 slice 5, #538). The core can't take relayed traffic yet (#542), so you can't use this page end to end today. It's written down now so the steps and costs are known before anyone spends anything.

**Do you need it?** Only to let assistants or devices **outside your tailnet** reach your instance (federation with a peer who doesn't use Tailscale). Your own phone keeps using the tailnet. The zero-cost path between two Tailscale users is a shared federation node (Phase 10 D1 (b)), with no VPS and no domain.

## What it costs (check before you buy)
| Piece | Cost | Free option and its trade-off |
|---|---|---|
| A small VPS with a public IPv4 | A few dollars a month at most providers | Some clouds have an always-free tier small enough for the relay. Most ask for a card at sign-up, and some reclaim idle machines |
| A domain name you control | Roughly 10-15 dollars a year for common endings | Free subdomain services usually don't let you set CAA records, and step 3 needs them |
| Certificates | Free (Let's Encrypt) | |
| Certificate Transparency monitoring | Free tiers exist for a few domains | |

Prices are the providers'. Nothing here is a quote.

## How it is safe
- The relay sees only the name you connect to, your address, timing and sizes. Traffic is encrypted end to end to your laptop: the relay has no certificate for your name and never decrypts. A test proves this, with a positive control.
- Your laptop opens no port. It dials out to the relay and proves itself with a key made on the laptop; the relay holds only the public half.
- Only your laptop's ACME account can get a certificate for your name (the CAA records in step 3), so the relay operator can't impersonate you. CT monitoring (step 7) catches anything else.

## Steps
1. **VPS.** Rent the smallest Linux VPS with a public IPv4. Use SSH keys only. Open only ports 443 (clients) and 8443 (your laptop's tunnel) in the firewall, plus 80 while step 4 runs.
2. **DNS.** Point two names at the VPS's address:
   - `jarvis.<your domain>`: your instance's public name;
   - `relay.<your domain>`: the tunnel's own name.
3. **CAA.** For `jarvis.<your domain>`, add `0 issue "letsencrypt.org; accounturi=<your laptop's ACME account URL>"` and `0 issuewild ";"` (RFC 8657). The account URL comes from the laptop's ACME setup (#542).
4. **Tunnel certificate.** On the VPS, get a certificate for `relay.<your domain>` with any ACME client (for example `lego` with HTTP-01 on port 80), then close port 80 again.
5. **Laptop key.** On the laptop, run `python -m jarvis_worker keygen <secrets folder>/relay_connector.key`. It prints a `public_key = "..."` line; it never overwrites an existing key.
6. **Install the relay** on the VPS from this repo, hash-locked:
   ```
   python3.13 -m venv /opt/jarvis-relay
   /opt/jarvis-relay/bin/pip install --require-hashes -r services/relay/requirements.txt
   /opt/jarvis-relay/bin/pip install --no-deps services/relay
   ```
   Then write `/etc/jarvis-relay/relay.toml` (see `services/relay/README.md`), with one `[[laptop]]` entry: your public name and the line from step 5.

   Run it as a systemd service with `DynamicUser=yes`, `AmbientCapabilities=CAP_NET_BIND_SERVICE`, `ExecStart=/opt/jarvis-relay/bin/python -m jarvis_relay /etc/jarvis-relay/relay.toml` and `ExecReload=/bin/kill -HUP $MAINPID`.
7. **CT monitoring.** Subscribe to Certificate Transparency alerts for your domain. Any certificate for `jarvis.<your domain>` that your laptop didn't request is an alarm.
8. **Laptop side.** Turn on the connector in the laptop stack and the core's relayed listener (#542, not built yet). That listener binds to loopback inside the connector's own network namespace, and it is the only listener that trusts a PROXY header. Anything else could forge client addresses.

## If the laptop key may be stolen
Make a new key (step 5) and replace `public_key` in `relay.toml`. Then `systemctl reload jarvis-relay`. The old key's tunnel drops at once, and the relay refuses the old key from then on. The evals test this.

A stolen connector key alone gets no plaintext: the thief can receive your name's encrypted traffic, but can't complete TLS without your certificate key. Replace the key anyway, and check CT for unexpected certificates.

## What it does not protect against
- The VPS provider or relay operator dropping or delaying traffic.
- Metadata: who connects, when, and how much.
- Malware on the laptop itself.
