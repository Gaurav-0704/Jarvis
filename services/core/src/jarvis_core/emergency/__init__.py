"""Emergency calls to the owner (Phase 8, ADR 0038).

The owner's own verified number, a passkey-signed standing approval, and an
escalation job that queues a call when a Guardian finding of a calling kind
stays unacknowledged. The call itself is placed only by the executor, which
re-verifies the standing approval first. No agent or model can cause a call.
"""
