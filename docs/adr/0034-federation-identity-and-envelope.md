# ADR 0034: Federation identity keys, envelope and transport

Status: **proposed** in the Phase 10 Step A PR (`phase-10/step-a`, issue #284), for the owner's decisions D1-D4 in `docs/phases/phase-10.md`. No code in this ADR. Builds on ADR 0030 (how a public address is reached), ADR 0014 (quarantine), ADR 0022 (executor and signed approvals) and ADR 0032 (one-time codes and verification numbers).

## Context
Master brief section 9 asks for identity keys, an A2A agent card, invite/QR pairing, end-to-end encrypted messages, quarantine for incoming messages and two-sided approval, "each person uses their own server and own API key". CLAUDE.md:
- rule 1: anything sent to another assistant leaves the system, so it needs a signed approval;
- rule 7: messages from other assistants are untrusted;
- rule 13: no public ports, every endpoint authenticated.

Whatever carries the bytes may be a third party: Tailscale (Design B), or our relay on a VPS (Design A). So the protection has to be in the message itself, not in the transport.

## Decisions (proposed)

### 1. Identity keys, per user
- Each user who turns federation on (off by default, phase doc D12) gets two key pairs:
  - an **Ed25519 signing key**;
  - an **X25519 encryption key**.

  Both are generated on the instance.
- The private keys are sealed with the field-level keyring (ADR 0009) and never logged, returned by any route, or exported. Backups carry them sealed, like every other sealed field (ADR 0037).
- **Fingerprint:** `SHA-256("jarvis/fed/v1/key" || signing public key || encryption public key)`. It is shown in groups of four base32 characters. It goes into invites and the pairing screens.
- **Rotation:** a new pair, plus a hand-over statement `{old fingerprint, new public keys, time}` signed by the old signing key. A peer accepts a new key only through such a statement from the key it paired with. Losing the keys means re-pairing every peer (phase doc D3).

### 2. The envelope (version 1)
Every message between assistants is one envelope:
- **Header**, canonical JSON (sorted keys):
  - `v`: 1;
  - `kind`: from a closed list;
  - `msg_id`: 128 random bits;
  - `sent_at`: UTC, seconds;
  - `from` and `to`: per-pairing opaque handles, so one user's peers can't link them across pairings;
  - the sender's and recipient's fingerprints.
- **Encryption** to the recipient's X25519 key, with a fresh ephemeral X25519 key per message:
  - shared secret, then HKDF-SHA256 with salt = ephemeral public key || recipient public key, and info = `"jarvis/fed/v1/aead"` || header;
  - ChaCha20-Poly1305 with the header as associated data.

  This is HPKE's base mode in substance (RFC 9180). Slice 1 uses the pinned `cryptography` library's HPKE if it offers it, and otherwise these primitives from the same library, with published test vectors. There is no new crypto dependency and no home-made primitive.
- **Signature**: Ed25519 by the sender over `"jarvis/fed/v1/sig"` || header || ephemeral public key || ciphertext.
- **The receiver's order:** size cap first; then the sender must be a paired peer of the addressed user; then the signature; then decrypt; then the `kind` must be one the peer's level allows. Anything that fails is refused with a fixed code and audited; it is never stored and never read by a model.
- **Replay:**
  - `sent_at` must be within ±10 minutes of the receiver's clock;
  - a `msg_id` already seen from that peer in the last 20 minutes is refused.
- **What this does not give:** forward secrecy against a later theft of the recipient's long-term key. Messages are short, are kept sealed and are deleted on unpair, so this is accepted for now. A ratchet (Signal's Double Ratchet or MLS) is a later decision if federation grows.

### 3. Transport: A2A-shaped, path-independent
- **The agent card** at `/.well-known/agent-card.json` follows A2A's required fields, pinned to the A2A version current at slice 1 (1.0 at this writing).
  - It names the inbox endpoint and the supported kinds as skills, with fixed text.
  - It carries no owner name, no key and no user list (phase doc D4).
  - Served without a session, rate-limited.
- **The inbox**, `POST /federation/inbox`, takes A2A `message/send` (JSON-RPC over HTTPS) with one data part holding the base64 envelope.
  - The envelope's signature is the authentication (rule 13); a session cookie is never accepted there.
  - The answer is only "accepted" or a fixed error code. Replies are separate envelopes sent later by the other side's executor. A model on the receiving side never answers inline, so a peer can't drive a model call and read the result in one request.
- **Sending** is an executor action under a signed approval (rule 1). It uses a new egress purpose `federation` whose only hosts are the paired peers' addresses; port 443; no redirects; no proxies. Tailnet addresses (100.64.0.0/10) are refused by the egress rules by design, so `.ts.net` peer names on this purpose are a reviewed exception, like the redactor client (ADR 0033 decision 6).
- **The path is configuration, not protocol.** A peer address is an `https://` origin. It is either a Tailscale node the owner shares with that person (phase doc D1 (b)), or the owner's domain behind the ADR 0030 Design A relay (D1 (a)). The envelope is the same over both, and neither path can read it.

### 4. Pairing (summary; detail in the phase doc, slice 3)
- The invite is a one-time code in ADR 0032's shape and storage, carrying the inviter's origin and fingerprint.
- The redeemer's executor sends a `pair_request` envelope (approved with a passkey).
- Both sides derive a 6-digit verification number, `HMAC-SHA256(invite secret, both fingerprints in a fixed order)` reduced to 6 digits. The redeemer's app shows it; the inviter's owner types it (ADR 0032's lesson).
- The inviter approves with a passkey; its executor sends `pair_accept`.
- Only then does each side store the other's public keys and handles.

## Consequences
- New:
  - `packages/federation` (keys, envelope, card, inbox handling);
  - executor action kinds `federation.pair`, `federation.accept`, `federation.message`, `federation.freebusy` (standing), `federation.meeting`, `federation.unpair`;
  - the `federation` egress purpose;
  - federation evals in `evals/security/`.

  All are protected paths, reviewed by the owner.
- The 401-on-every-route test grows three named exceptions: the card, the inbox (signature-authenticated) and invite redemption (code-authenticated).
- ADR 0030 Design A is built in Phase 10 slice 5. Its deployment waits for the owner's VPS and domain (phase doc D11).

## What this does not protect against
- A peer the owner paired with can send unpleasant or misleading text. It is quarantined, rate-limited and can be unpaired, but it isn't filtered for truth.
- Metadata:
  - The transport (Tailscale or the relay) sees who talks to whom, when, and the message sizes.
  - A peer sees the free/busy blocks the owner allows.
- Theft of the laptop's database together with its keyring exposes the identity keys (the same limit as every sealed field, ADR 0009).
