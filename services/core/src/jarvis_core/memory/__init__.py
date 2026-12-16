"""Long-term memory (Phase 13, ADR 0046).

- :mod:`.terms`: words for the keyed keyword index (any script).
- :mod:`.gate`: the write gate. Only the owner's own words become memory;
  anything else is at most a suggestion. Every write goes through it.
- :mod:`.store`: add, supersede, accept, dismiss, forget, search, export.
"""
