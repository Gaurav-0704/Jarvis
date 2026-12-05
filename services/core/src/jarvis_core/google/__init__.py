"""Google, read-only (Phase 3 slice 3, ADR 0021): the Gmail connection, its
incremental sync, the quarantined inbox reader and disconnect = delete.

Only ``gmail.readonly`` is ever requested (CLAUDE.md rule 3). Every request
goes through the egress allowlist (#69): ``oauth2.googleapis.com`` and
``gmail.googleapis.com`` only. Nothing here assumes a hosting platform
(ADR 0017): the redirect URI and the keys are configuration.
"""
