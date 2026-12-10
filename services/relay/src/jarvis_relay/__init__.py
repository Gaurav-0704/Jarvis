"""TLS-passthrough relay (ADR 0030 Design A, Phase 10 slice 5, #538).

The relay gives the owner's laptop a public address without a listening port
on the laptop and without holding any key that decrypts the traffic:

- it reads only the TLS ClientHello's server name (:mod:`.clienthello`);
- it copies the client's bytes, unchanged, to the one laptop registered for
  that name, over a tunnel the laptop dialled out to and authenticated with an
  Ed25519 key (:mod:`.wire`; the relay holds only the public key);
- it puts a PROXY protocol v2 header in front of each stream so the laptop
  knows the client's address (:mod:`.proxy_v2`).

The laptop side (the connector) is in ``services/worker``.
"""
