"""Laptop side of the relay (ADR 0030 Design A, Phase 10 slice 5, #538).

The connector dials the relay out of the laptop (CLAUDE.md rule 13: the laptop
listens on nothing public), proves itself with an Ed25519 key made on the
laptop, and joins each client stream the relay announces to the core's local
listener. It passes bytes through unchanged: the client's TLS ends in the core,
with the laptop's own certificate.
"""
