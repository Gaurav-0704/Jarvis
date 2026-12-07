# ADR 0034: Federation identity keys, envelope and transport

Status: **ADR 0034 accepted by the owner, 2026-12-06** (Phase 10 decisions D1-D4, as recommended in `docs/phases/phase-10.md`). Phase 10 Step A PR (`phase-10/step-a`, issue #284). No code in this ADR. Builds on ADR 0030 (how a public address is reached), ADR 0014 (quarantine), ADR 0022 (executor and signed approvals) and ADR 0032 (one-time codes and verification numbers).

## Context
Master brief section 9 asks for identity keys, an A2A agent card, invite/QR pairing, end-to-end encrypted messages, quarantine for incoming messages and two-sided approval, "each person uses their own server and own API key". CLAUDE.md:
- rule 1: anything sent to another assistant leaves the system, so it needs a signed approval;
- rule 7: messages from other assistants are untrusted;
- rule 13: no public ports, every endpoint authenticated.

Whatever carries the bytes may be a third party: Tailscale (Design B), or our relay on a VPS (Design A). So the protection has to be in the message itself, not in the transport.

## Decisions (accepted 2026-12-06)

### 1. Identity keys, per user
- Each user who turns federation on (off by default, phase doc D12) gets two key pairs:
  - an **Ed25519 signing key**;
  - an **X25519 encryption key**.

  Both are generated on the instance.
- The private keys are sealed with the field-level keyring (ADR 0009) and never logged, returned by any route, or exported. Backups carry them sealed, like every other sealed field (ADR 0037).
- **Fingerprint:** `SHA-256("jarvis/fed/v1/key" || signing public key || encryption public key)`. It is shown in groups of four base32 characters. It goes into invites and the pairing screens.
- **Rotation:** a new pair, plus a hand-over statement `{old fingerprint, new public keys, time}` signed by the old signing key. A peer accepts a new key only through such a statement from the key it paired with. Losing the keys means re-pairing every peer (phase doc D3).
  - As built (slice 3, #302): the hand-over's time must be within the carrying envelope's time window (±10 minutes) and later than the last hand-over accepted, and the keys rotated away from are kept as revoked and never accepted again. Without the window, a stolen old key could sign a hand-over dated far in the future, and every genuine rotation after it would be refused as older (review of #352).

### 2. The envelope (version 1)
Every message between assistants is one envelope:
- **Header**, canonical JSON (sorted keys):
  - `v`: 1;
  - `kind`: from a closed list;
  - `msg_id`: 128 random bits;
  - `sent_at`: UTC, seconds;
  - `from` and `to`: per-pairing opaque handles. The receiver finds the keys from its pairing record by handle.

  No fingerprints: they are the same in every pairing, so they would let the transport link one user's pairings.
- **Encryption** (as built in slice 1): HPKE base mode (RFC 9180) from the pinned `cryptography` library's `hpke` module (50.0.2): X25519, HKDF-SHA256, ChaCha20-Poly1305, to the recipient's X25519 key, with a fresh encapsulated key per message, and with `info` = `"jarvis/fed/v1/hpke\0"` || the header bytes. A ciphertext therefore can't be moved under another header. There is no new crypto dependency and no home-made primitive.
- **Signature**: Ed25519 by the sender over `"jarvis/fed/v1/sig\0"`, then the header and the HPKE ciphertext (which carries the encapsulated key), each with a 4-byte length prefix. The header is signed and checked as the exact bytes sent, never re-serialised. A header is accepted only in its one canonical encoding, and only up to 512 bytes.
- **The receiver's order** (`jarvis_federation.envelope.open_envelope`):
  1. size cap;
  2. framing;
  3. a canonical header;
  4. a kind on the closed list;
  5. the time window (first of the checks that matter: it costs nothing and says nothing about pairings);
  6. the addressed user exists;
  7. the sender is that user's paired peer;
  8. the kind is one the peer's level allows;
  9. the signature: on an unknown handle (steps 6-8 failing) a signature check runs all the same, against a throwaway key, so paired and unknown handles cost the same work (review of #323);
  10. replay;
  11. decryption;
  12. a strict JSON object payload.

  Steps 4-8 are decided **before** the signature, so their codes (`unknown_kind`, `not_for_me`, `unknown_peer`, `kind_not_allowed`, `bad_time`) would tell anyone holding an old envelope whether a pairing still exists and what its level allows. So **the inbox (slice 2) answers every refusal with one generic error** and keeps the specific code only in its own log and audit. Anything refused is never stored and never read by a model.
- **Replay:**
  - `sent_at` must be within ±10 minutes of the receiver's clock;
  - a `msg_id` already seen from that peer is refused. Seen ids are kept in the database (they survive a restart) until `sent_at` plus 12 minutes, so every id that could still pass the time check is remembered.
- **What this does not give:** forward secrecy against a later theft of the recipient's long-term key. Messages are short, are kept sealed and are deleted on unpair, so this is accepted for now. A ratchet (Signal's Double Ratchet or MLS) is a later decision if federation grows.

### 3. Transport: A2A-shaped, path-independent
- **The agent card** at `/.well-known/agent-card.json` follows **A2A 1.0.0** (checked against a2a-protocol.org on 2026-12-06): the required fields `name`, `description`, `supportedInterfaces`, `version`, `capabilities`, `defaultInputModes`, `defaultOutputModes` and `skills`. The endpoint is one entry in `supportedInterfaces` (`url`, `protocolBinding` "JSONRPC", `protocolVersion` "1.0"); 1.0 has no top-level `url` or `protocolVersion`.
  - Fixed text: no owner or assistant name, no key and no user list (phase doc D4).
  - Served without a session, rate-limited, and only on the federation host (the request's Host must be the configured origin's host), so asking the app's own name doesn't reveal the federation node's name.
- **The inbox**, `POST /federation/inbox`, takes the A2A 1.0 JSON-RPC method **`SendMessage`** (JSON-RPC over HTTPS) with one `data` part holding the base64 envelope.
  - Every refusal is the same generic error to the network (above).
  - The envelope's signature is the authentication (rule 13); a session cookie is never accepted there.
  - The answer is only "accepted" or a fixed error code. Replies are separate envelopes sent later by the other side's executor. A model on the receiving side never answers inline, so a peer can't drive a model call and read the result in one request.
- **Sending** is an executor action under a signed approval (rule 1). It uses a new egress purpose `federation` whose only hosts are the paired peers' addresses; port 443; no redirects; no environment proxies.
  - Tailnet addresses (100.64.0.0/10) are refused by the egress rules by design.
  - The tailnet sidecar runs in userspace networking (ADR 0032), so the core reaches the tailnet only through the sidecar's outbound proxy.

  So, on this purpose only, `.ts.net` names the owner paired are a reviewed exception: they connect through that proxy at its fixed address, set in code. It is a named entry in `tests/repo/test_egress_boundary.py`, like the self-audit probe (ADR 0035).
- **The federation node's serve config is checked at start only** (`check-serve-fed.sh`, Phase 10 slice 2): it must be exactly the expected config before Tailscale starts. A change made inside the running container isn't caught until the next start. As defence in depth, the core trusts the node's `X-Forwarded-For` only on the federation paths (`jarvis_core.auth.ratelimit.FEDERATION_PATHS`); any other route it forwarded is keyed by the node's own address. The node is known by the host of `JARVIS_FEDERATION_PROXY`; with more than one trusted proxy and that setting unset, the core refuses to start rather than believe an unidentified node on every route (re-review of #323).
- **Peer origins are checked before any send**, including the first pairing call: `https` on port 443, and never the owner's own tailnet suffix or own instance. An invite can't point the executor into the owner's own network.
- **The path is configuration, not protocol.** A peer address is an `https://` origin. It is either a Tailscale node the owner shares with that person (phase doc D1 (b)), or the owner's domain behind the ADR 0030 Design A relay (D1 (a)). The envelope is the same over both, and neither path can read it.

### 4. Pairing (summary; detail in the phase doc, slice 3)
- **The invite** is a one-time code in ADR 0032's shape, carrying the inviter's origin and fingerprint. It is an invite string read in the redeemer's own app, not a link. Creating it (passkey) is the inviter's approval to give its public keys to the code holder.
  - **Storage, a deviation from ADR 0032's "hashes only"** (slice 3): the lookup part is stored as a keyed hash, but the key derived from the secret part is stored **sealed** (field-level keyring, ADR 0009), not hashed. The inviter needs the key itself, twice: to check each request's HMAC, and to compute the verification number. A hash of it would do neither. The sealed key is cleared the moment the invite ends (5 wrong MACs, 3 wrong numbers) or its pairing is accepted; the sweep deletes the row later (review of #352).
- **Before pairing there is no peer key to check**, so the first exchange is not an envelope. The redeemer's executor (approved with a passkey) calls `POST /federation/pair`, the one pre-pairing route:
  - It is authenticated by the invite code: the lookup part, and an HMAC of the request under the secret part.
  - It is rate-limited, and 5 wrong tries end the invite.
  - The request carries the redeemer's public keys, its handle and a commitment `H(nB)` to a random value.
  - The inviter answers with its public keys, its handle and a random `nA`.
  - The redeemer checks the keys against the invite's fingerprint, then reveals `nB`.
- **Verification number:** `HMAC-SHA256(invite secret, fingerprint A || fingerprint B || nA || nB)`, reduced to 6 digits.
  - Because of the commitment, an attacker holding the invite can't search for keys that give a chosen number: one guess in a million.
  - The redeemer's app shows the number. Its owner tells the inviter's owner over a channel they trust (a call, or in person), and the inviter's owner types it (ADR 0032's lesson).
- The inviter approves with a passkey; its executor sends `pair_accept`, the first envelope. Only then does each side treat the other as a pairing.
  - **As built, a deviation:** each side stores the other's public keys and handle **before** acceptance, in a `pending` peer row (the redeemer once the inviter answers, the inviter once the redeemer commits). The keys are needed to check the fingerprint, to compute the number and to open `pair_accept`. A pending row is never a pairing: the inbox lets it carry only `pair_accept` (to the redeemer), no executor action other than `federation.accept` (the inviter's own acceptance) may use it, and it is deleted when it expires or the number fails 3 times (tested).
  - **Each approval card names the other side**: the redeemer's card shows the inviter's host and key fingerprint from the invite; the inviter's card shows the redeemer's origin and key fingerprint (review of #352).
- **The redeemer's side trusts the invite channel.** The redeemer has no number to type: a `pair_accept` signed by the key the invite's fingerprint names makes its pending row active. So the invite must reach the redeemer over a channel they trust (handed over in person, or in a message from someone they know). If the invite were swapped in transit, the swapper controls both the keys and the number, and no confirmation on the redeemer's side could tell. What does tell is the call itself: the redeemer reads the number to the person they meant to pair with, who has nothing waiting if the invite was swapped. The redeemer's card shows the inviter's host and fingerprint, so a swapped invite is also visible there.

## Consequences
- New:
  - `packages/federation` (keys, envelope, card, inbox handling);
  - executor action kinds `federation.pair`, `federation.accept`, `federation.message`, `federation.freebusy` (standing), `federation.meeting`, `federation.unpair_notice` (optional, when the owner chooses to tell the peer);
  - the `federation` egress purpose;
  - federation evals in `evals/security/`.

  All are protected paths, reviewed by the owner.
- The 401-on-every-route test grows three named exceptions: the card, the inbox (signature-authenticated) and the pairing route `POST /federation/pair` (invite-code-authenticated).
- ADR 0030 Design A is built in Phase 10 slice 5. Its deployment waits for the owner's VPS and domain (phase doc D11).

## What this does not protect against
- A peer the owner paired with can send unpleasant or misleading text. It is quarantined, rate-limited and can be unpaired, but it isn't filtered for truth.
- Metadata:
  - The transport (Tailscale or the relay) sees who talks to whom, when, and the message sizes.
  - A peer sees the free/busy blocks the owner allows.
- Theft of the laptop's database together with its keyring exposes the identity keys (the same limit as every sealed field, ADR 0009).
