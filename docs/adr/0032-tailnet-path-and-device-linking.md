# ADR 0032: The tailnet path, per-device rate limits, and linking a new device

Status: proposed in the Phase 4 slice 2 PR (`phase-04/slice-2-phone-path`), for the owner's review. Issues #151, #153, #201, #45 (parts 1 and 2). Builds Design B of ADR 0030, which the owner chose on 2026-12-05 (D1, D2).

## Context
Slice 1 (ADR 0031) runs the core on the laptop. The core is reachable only on `127.0.0.1`. This slice adds three things:
- the path from the phone (a private tailnet, ADR 0030 Design B);
- rate limits per device behind that path (#201; behind Docker Desktop every client otherwise shares one bucket);
- a way to add the phone that a stolen code can't abuse (#45).

## Decisions

| # | Decision | Alternatives considered | Why |
|---|---|---|---|
| 1 | **A Tailscale sidecar container** (`tailscale/tailscale`, pinned by digest, 1.104.7) on the laptop stack. It runs `tailscale serve`: HTTPS on 443 on the laptop's tailnet name, proxied to the core. Userspace networking, state in a named volume, **no auth key**: the owner signs it in once from the login link in its log. No Funnel | Tailscale on Windows plus a published port; an auth key in a secret file | The core keeps no listening port on the laptop's own network. The certificate is Tailscale's, for the tailnet name, issued to that node. A one-time interactive login means no long-lived key to store |
| 2 | **The sidecar reaches the core by fixed address** on its own internal network (`tailnet`, `172.30.47.0/29`: sidecar `.2`, core `.3`) | Proxying to `http://core:8000` | The sidecar also sits on the `egress` network. A name lookup could reach the core there, from an address the core doesn't trust. The fixed address is checked by a repo test |
| 3 | **`JARVIS_CLIENT_IP_SOURCE=proxy` with `JARVIS_TRUSTED_PROXIES`** (exact addresses only, no networks or wildcards). The core uses the **rightmost** `X-Forwarded-For` entry, and only when the socket peer is a trusted proxy. Any other peer, or a proxied request with no header, is keyed by its socket peer (never a free pass). Whether the header arrives is logged once per process, with no address | Trusting `X-Forwarded-For` from anyone; the leftmost entry; `Tailscale-User-Login` (one value for all of a user's devices) | Tailscale's own code (v1.104.7, `addProxyForwardedHeaders`) **sets** (overwrites) `X-Forwarded-For` to the connecting device's tailnet address, and strips client-supplied `Tailscale-User-*` headers. The rightmost entry is right whether the proxy appends or overwrites |
| 4 | **Linking a new device (#45)**: a signed-in device starts a link (step-up). A 12-character code (4 lookup + 8 secret, about 59 bits, 30-letter alphabet) is shown once, as a QR code and typed. It lasts 10 minutes, works once, and allows at most 5 wrong secrets. The new device redeems it and registers a passkey, which is **kept pending** on the link with the thumbprint of the new device's DPoP key, plus a 6-digit match number. The owner compares the number and confirms on a signed-in device (step-up); confirming writes the same `auth.device.add` entry as any new passkey, so the Guardian monitor sees it. The new device then claims its session **with a proof from the same key**, once | The code alone signs the new device in; the passkey is added before confirmation | #45: a stolen code alone is never enough. The pending passkey can't sign in. The claim is bound to the key the new device committed to, so learning the link id doesn't help |
| 5 | **The code is stored as hashes only**: a SHA-256 of the lookup part (domain-separated), a salt plus scrypt of the secret part (as for recovery codes, ADR 0013). It is never logged or audited. Rate limits: redeeming 5 per 15 minutes per client, polling the claim 40 per minute | A plain hash of the whole code | A database dump can't turn a live code back into its secret quickly. The limits stop guessing from one client |
| 6 | **The device name is untrusted text** shown on the owner's screen. It follows the assistant-name character rules (letters, digits, marks, space . ' -; 64 characters), is sealed at rest, and is shown only inside quotes as a name | Free text | #45. An evals case shows an instruction-shaped name changes nothing |
| 7 | **The QR code holds `https://<tailnet name>/app/#link=<code>`**: the code is in the fragment, which never reaches a server. The app reads it once and removes it from the address bar | The code in the query string | No server log or Referer ever holds it |
| 8 | **The QR code is drawn with views** (`qrcode-generator` 2.0.4, MIT, no dependencies) | An image, SVG or data URL | The CSP (ADR 0005) needs no change |
| 9 | **Refusing a link is `DELETE /auth/links/{id}`** and needs no step-up | A `/reject` path; step-up to refuse | Refusing must always be possible. The app-surface eval forbids any route containing "reject" until the executor's approval flow owns that word |
| 10 | **Google on the laptop**: client id and redirect URI from `laptop.env`, the client secret as a secret file (empty means off). `set-secret.sh` fills the API key, the Google secret or the bootstrap token, typed hidden. It refuses keyrings and passwords | Editing the files by hand | The redirect URI lives on the tailnet name. The helper never puts a value on a command line |

## After the independent review (same PR)
- **IPv6 per device.** Tailnet IPv6 addresses (`fd7a:115c:a1e0::/48`) share one /64, and devices prefer IPv6. Through the proxy, an IPv6 address is keyed whole (/128), not by /64. Direct peers keep the /64 rule (ADR 0013). Test with two addresses in one /64.
- **A claimed session starts outside the step-up window.** Claiming proves only the DPoP key, so revoking devices, starting a link or adding a passkey from the new device asks for a passkey check first.
- **End states.**
  - A new link cancels only links still waiting. A confirmed link already added its device, so it is never cancelled.
  - When a confirmed link's claim window passes, the new device is told it was **added** and should sign in with its passkey, not "nothing was added".
  - A failed passkey check at verify ends the link (it no longer stays "redeemed" until it expires).
  - A claim after the new device was revoked ends the link, with an audit entry.
- **Restore and the stack test.** One-off core containers take the core's fixed address. `restore.sh` stops a running core only after its refusal checks, and the stack test uses its own subnet (`JARVIS_TAILNET_PREFIX`).
- **Not changed (accepted):**
  - Revoking a device doesn't cancel links it started. Confirming still needs another signed-in device and a passkey check.
  - A hit on a live 4-character lookup with a wrong secret costs more time than a miss. That shows a live prefix exists, but the attempt cap, the rate limit and the 10-minute life make it useless.

## After the coordinator's re-review (same PR)
- **The owner types the number; it is never shown on the signed-in device.** Comparing two numbers fails when an attacker redeems the code first: the owner's phone got a refusal, yet the laptop showed a waiting device with a number. Now:
  - the status endpoint never returns the number;
  - confirm needs the number typed in (spaces ignored);
  - a wrong number answers 400 `match_wrong` with the tries left, and three close the link.
- **A code redeemed twice closes the link.** The correct code for a link that was already redeemed answers 409 `code_already_used`. A link still waiting is closed (`auth.link.reuse`). The second device is told plainly not to confirm anything. Only the holder of the whole code learns this, so it is not an oracle.
- **Starts are serialised per owner** (a transaction advisory lock), so concurrent starts leave one open code.
- **Ended links are purged** by the sweep a day after they expire (the sealed name, the pending public key and credential id, the thumbprint). The audit log keeps the ids.
- **The sidecar refuses to start** when `JARVIS_TAILNET_PREFIX` and `serve.json` disagree (`tailscale/check-serve.sh` as its entrypoint). A repo test runs the script; the stack test runs the real container.

## What this does not protect against
- **Tailscale itself.** The coordination server could add a node to the tailnet. Tailnet Lock (an owner step) stops that. DERP relays see only WireGuard ciphertext.
- **A device already on the tailnet** reaches the core's public auth routes, like any client. It needs a passkey, a recovery code or a confirmed link to get further.
- **A thief holding an unlocked, signed-in device** can confirm a link they started themselves. Step-up (a passkey check) is the control.
- **Not checked live:** the X-Forwarded-For behaviour is confirmed from Tailscale's source and with a stand-in proxy in the stack test. A real tailnet is an owner check: the core's log line `trusted proxy client address` must show `x_forwarded_for_present: true`.

## Consequences
- New public routes: `POST /auth/link/{options,verify,claim}`, all rate limited. New protected routes: `POST /auth/links`, `GET /auth/links/{id}`, `POST /auth/links/{id}/confirm`, `DELETE /auth/links/{id}`.
- Migration 0029 (`device_links`).
- The core publishes `127.0.0.1:8000` only for checks on the laptop. The laptop's browser uses the tailnet name like the phone does, because passkeys are bound to that name.
- New evals: `link_device` (20 cases, each ending in a control that a real link still works). The stack test also covers per-device limits through a stand-in proxy, with an untrusted-sender control.
