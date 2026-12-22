"""Every text column is encrypted or explicitly not sensitive (ADR 0009).

A new String, Text or JSONB column fails this test until it is either
registered as sealed (``jarvis_core.db.models``: ``sealed.register``) or
added to ``NOT_SENSITIVE`` below with the reason it can't hold personal
text. Reviewers check the reason.
"""

from __future__ import annotations

from sqlalchemy import String, Text
from sqlalchemy.dialects.postgresql import JSONB

from jarvis_core.db import sealed
from jarvis_core.db.models import Base

CODE = "a fixed set of codes (checked by a constraint or enum)"
REF = "typed ids only (Ref grammar: kind:uuid, names, dates)"

NOT_SENSITIVE: dict[str, str] = {
    "approvals.action": "an action name from the policy vocabulary (email.draft)",
    "approvals.risk": CODE,
    "approvals.status": CODE,
    "audit_log.actor": "an actor id (user:<uuid>, agent:<name>, system)",
    "audit_log.action": "an action name",
    "audit_log.target": REF + "; audit targets must be a Ref",
    "audit_log.details": "ids, counts and codes; strings pass the DLP filter; "
    "hash-chained, so it can't be sealed without breaking verification",
    "audit_log.prev_hash": "the SHA-256 hash of the previous entry",
    "audit_log.hash": "this entry's chain hash (SHA-256 or HMAC-SHA256, hex)",
    "audit_log.hash_kid": "the id of the audit key that made the hash (#18)",
    "audit_checkpoints.head": "a chain hash (hex) written to the checkpoint file",
    "dpop_proofs.jkt": "the thumbprint of a client public key (#17)",
    "device_links.jkt": "the thumbprint of the new device's public key (#45), "
    "a hash, not a secret: only the holder of the private key can use it",
    "device_links.match_code": "six random digits the owner compares on two "
    "screens (#45); worthless after the link ends and gives no access",
    "device_links.status": "a fixed state of the link flow (open, verified, ...)",
    "native_handoffs.jkt": "the thumbprint of the native app's public key (#263), "
    "a hash, not a secret: only the holder of the private key can use it",
    "native_handoffs.kind": "a fixed ceremony kind (link, step_up, approve)",
    "native_handoffs.status": "a fixed state of the hand-off (open, done, ...)",
    "native_handoffs.verifier_hash": "the SHA-256 of the app's PKCE verifier "
    "(#263); the verifier itself never leaves the app until the claim",
    "federation_identities.fingerprint": "a hash of the user's public keys "
    "(ADR 0034), shown to peers at pairing; not a secret",
    "federation_seen_messages.sender": "a random per-pairing handle (128 bits)",
    "federation_seen_messages.msg_id": "a random message id (128 bits, hex)",
    "federation_peers.my_handle": "a random per-pairing handle (128 bits)",
    "federation_peers.their_handle": "a random per-pairing handle (128 bits)",
    "federation_peers.fingerprint": "a hash of a peer's public keys (ADR 0034)",
    "federation_peers.level": CODE,
    "federation_peers.status": CODE,
    "federation_peers.role": CODE,  # "inviter" or "redeemer"
    "peer_messages.msg_id": "the sender's message id (hex): random, or the "
    "sender's approval id; no personal text",
    "peer_messages.kind": CODE + " (the envelope kinds, ADR 0034)",
    "peer_messages.read_status": CODE + " (pending, read, refused, skipped)",
    "federation_peers.verification_number": "six digits the redeemer's owner "
    "reads to the inviter's (ADR 0034); worthless once the pairing ends",
    "federation_invites.status": CODE,
    "sessions.jkt": "the thumbprint of the client public key the session is "
    "bound to (#17)",
    "auth_challenges.purpose": CODE,
    "calendar_events.status": CODE,
    "calendar_events.source_ref": REF,
    "checklist_items.ref": REF,
    "checklist_items.section": CODE,
    "commitments.direction": CODE,
    "commitments.status": CODE,
    "commitments.source_ref": REF,
    "decisions.source_ref": REF,
    "held_items.kind": CODE,
    "held_items.reason": CODE,
    "held_items.status": CODE,
    "jobs.kind": CODE,
    "jobs.key": "a date or date-time slot key (2026-11-25T10:00)",
    "jobs.status": CODE,
    "jobs.last_error": "an exception type name only, never its message",
    "jobs.outcome": "a short outcome code (items:5, paused)",
    "llm_budget_alerts.period": CODE,
    "llm_budget_alerts.level": CODE,
    "llm_usage.role": CODE,
    "llm_usage.model": "a model id from the price table",
    "llm_usage.status": CODE,
    "verifier_eval_runs.status": CODE,
    "verifier_eval_runs.failure": "an error code or class name, never text",
    "verifier_eval_runs.report": "counts, rates and costs for synthetic "
    "fixtures; no owner data, fixture text or verifier notes",
    "llm_usage.provider_request_id": "the provider's request id (req_...), "
    "shape-checked before it is stored; no content",
    "messages.role": CODE,
    "people.name_hash": "a keyed HMAC of owner id + name (ADR 0009)",
    "people.status": CODE,
    "person_facts.kind": CODE,
    "person_facts.status": CODE,
    "person_facts.source_ref": REF,
    "push_subscriptions.data_enc": "already envelope-encrypted by the push service "
    "(AES-256-GCM, bound to owner and device)",
    "settings.assistant_name": "the assistant's name, a user setting; restricted "
    "characters, no personal data expected",
    "settings.time_zone": "an IANA zone name",
    "task_runs.status": CODE,
    "task_runs.outcome": CODE,
    "tasks.status": CODE,
    "plan_confirmations.status": CODE,
    "tasks.scope_kinds": "item kind codes",
    "tasks.ceo": CODE,
    "engineering_items.kind": CODE,
    "engineering_items.status": CODE,
    "engineering_items.labels": "label codes from a fixed set",
    "content_drafts.kind": CODE,
    "content_drafts.status": CODE,
    "business_results.kind": CODE,
    "web_pages.status": CODE,
    "web_pages.error": CODE,
    "web_pages.content_type": CODE,
    "web_pages.flags": CODE,  # flag codes (hidden:<reason>, suspect), never page text
    "web_pages.read_status": CODE,
    "web_pages.read_error": CODE,
    "verifications.stakes": CODE,
    "verifications.confidence": CODE,
    "verifications.levels": "levels with problem and flag codes only",
    "verifications.subject": CODE,
    "verifications.l1_reasons": "reason codes",
    "verifications.l1_flags": "flag codes",
    "verifications.claims": "claim refs and source refs (ids only)",
    # Google (Phase 3 slice 3, ADR 0021)
    "google_connections.status": CODE,
    "google_connections.scope": "the granted OAuth scope URL, checked to be "
    "exactly gmail.readonly",
    "google_connections.history_id": "Gmail's numeric change counter",
    "google_connections.last_sync_outcome": "a short outcome code (ok, "
    "needs_reconnect, error:<type name>)",
    "oauth_states.state_hash": "SHA-256 of the one-time OAuth state",
    "email_messages.gmail_id": "Gmail's opaque message id (hex), to dedupe "
    "and to delete",
    "email_messages.thread_id": "Gmail's opaque thread id (hex)",
    "email_messages.flags": "converter flag codes only (hidden_text, "
    "external_styles, ...)",
    "email_messages.read_status": CODE,
    "email_items.kind": CODE,
    "email_items.at_time": "a time of day, HH:MM, checked by code",
    "email_items.currency": CODE,
    "email_items.status": CODE,
    "egress_blocks.host_digest": "SHA-256 of a refused host name",
    "deletion_receipts.service": CODE,
    "deletion_receipts.counts": "numbers of deleted rows by table name",
    "deletion_receipts.revocation": CODE,
    # Signed approvals and the executor (slice 4, ADR 0022)
    "approvals.payload_hash": "SHA-256 (hex) of the canonical proposal",
    "approvals.nonce": "random hex mixed into the approval challenge",
    "approvals.mode": CODE,
    "approvals.source_ref": REF,
    "approvals.assertion": "a WebAuthn assertion (authenticator data, client "
    "data with the challenge hash and origin, signature, credential id); no "
    "owner text",
    "approvals.exec_status": CODE,
    "approvals.exec_ref": "the id Google gave the created draft or event",
    "approvals.exec_error": "an error code or exception type name, never text",
    "outbound_events.kind": CODE,
    "outbound_events.recipient_digest": "keyed SHA-256 of a recipient; no address",
    # Emergency calls (Phase 8 slice 1, ADR 0038)
    "emergency_numbers.number_hash": "keyed hash of the owner's number, not the number",
    "emergency_codes.code_hash": "keyed hash of a one-time code; never the code",
    "emergency_calls.status": CODE,
    "emergency_calls.reason": "a refusal or error code, never text",
    "emergency_calls.provider_ref": "the telephony provider's call id",
    "freebusy_answers.status": CODE,
    "freebusy_answers.reason": "a refusal or error code, never text",
    "federation_meetings.role": CODE + " (sent or received)",
    "federation_meetings.status": CODE,
    "federation_meetings.reason": "a refusal or error code, never text",
    "federation_meetings.msg_id": "an envelope id (128-bit hex, checked)",
    "federation_meetings.event_ref": "the Google event id (from the row's own id)",
    "shared_lists.list_id": "an id of 24 lower-case letters (checked)",
    "shared_lists.origin": "which side started the list (a code)",
    "shared_list_items.item_id": "an id of 24 lower-case letters (checked)",
    "shared_list_items.source_ref": "a ref (approval: or peer_message: and an id)",
    "shared_list_changes.list_id": "an id of 24 lower-case letters (checked)",
    "shared_list_changes.status": "a status code",
    "shared_list_changes.reason": "a reason code",
    "google_connections.calendar_id": "the id Google gave the assistant's own calendar",
    "oauth_states.scope": "the requested OAuth scope URLs",
    "deletion_receipts.audit_hash": "the chain hash of the audit entry that "
    "records the disconnect",
    # Memory (Phase 13, ADR 0046): the text and names are sealed.
    "memory_items.kind": CODE,
    "memory_items.status": CODE,
    "memory_items.trust": CODE,
    "memory_items.sensitivity": CODE,
    "memory_items.topic": CODE,
    "memory_items.source_refs": "a list of refs (message:, capture:, user: "
    "and the original email:/web: ref of an accepted suggestion, with ids)",
    "memory_entities.kind": CODE,
    "memory_entities.name_hash": "a keyed HMAC of owner id + name (ADR 0009)",
    "memory_links.rel": CODE,
    "memory_links.source_ref": REF,
    "memory_terms.term_hash": "a keyed HMAC of owner id + one normalised word "
    "(ADR 0046 blind index); without the key it reveals no word",
    "memory_vectors.model": "an embedding model id and weights tag set by code "
    "(e.g. e5-small/384), never user input",
    "memory_settings.topics_off": "a list of topic codes (checked by the API)",
    "memory_settings.digest": CODE,
    "memory_events.event": CODE,
    "memory_events.actor": CODE,
    "memory_cursors.thread": "the literal main or a task id, set by code",
}


def _text_columns() -> set[str]:
    return {
        f"{table.name}.{column.name}"
        for table in Base.metadata.tables.values()
        for column in table.columns
        if isinstance(column.type, String | Text | JSONB)
    }


def _sealed() -> set[str]:
    return {f"{m.__tablename__}.{c}" for m, cols in sealed.SEALED.items() for c in cols}


def test_every_text_column_is_sealed_or_explained() -> None:
    columns = _text_columns()
    assert len(columns) > 40  # control: the scan sees the schema
    unexplained = sorted(columns - _sealed() - set(NOT_SENSITIVE))
    assert unexplained == [], (
        f"seal these columns or add them to NOT_SENSITIVE with a reason: {unexplained}"
    )


def test_the_allowlist_has_no_stale_or_contradictory_entries() -> None:
    columns = _text_columns()
    assert sorted(set(NOT_SENSITIVE) - columns) == []  # no stale names
    assert sorted(set(NOT_SENSITIVE) & _sealed()) == []  # sealed or listed, not both
    assert all(len(reason) >= 10 for reason in NOT_SENSITIVE.values())


def test_sealed_columns_are_text() -> None:
    """Ciphertext is longer than the plain value: no length-capped column."""
    tables = Base.metadata.tables
    for name in _sealed():
        table, column = name.split(".")
        assert isinstance(tables[table].c[column].type, Text), name
