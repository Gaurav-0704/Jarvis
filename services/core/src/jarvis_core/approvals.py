"""Signed approvals (ADR 0022 D2). **Protected path** (approval code, rule 11).

A proposal is canonical data: the action kind and its exact typed payload
(:mod:`jarvis_core.actions`). Approving it is a passkey assertion whose
challenge is a hash of that data, so the signature covers exactly what will
be sent. The assertion is stored; the executor verifies it again before
acting (:func:`challenge_for` is the one definition both use).

* DLP runs when the proposal is made, so the owner approves the redacted
  text they see; the executor refuses a payload that still has a finding.
* Rejecting needs a session only: saying no must be easy.
* Every approve and reject writes a ``Decision`` (permanent decision log)
  and an audit entry. Approving queues the ``execute`` job.
* ``mode`` is ``once``; ``standing`` (Phase 8 D3) is reserved: the hash input
  is versioned so it can be added without touching existing approvals.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from webauthn import generate_authentication_options, options_to_json
from webauthn.helpers.structs import (
    PublicKeyCredentialDescriptor,
    UserVerificationRequirement,
)

from jarvis_core import audit, jobs
from jarvis_core.actions import KINDS, STANDING_KINDS, parse_payload
from jarvis_core.audit import ref
from jarvis_core.auth import service as auth
from jarvis_core.db.models import Approval, Decision, Device
from jarvis_core.settings import Settings
from jarvis_guardian.dlp import Ref, redact

PURPOSE_APPROVAL = "approval"
_NONCE = re.compile(r"[0-9a-f]{32}")
HASH_DOMAIN = b"jarvis/approval/v1\x00"
DEFAULT_TTL = timedelta(days=7)


class ApprovalError(ValueError):
    """The approval can't move on. ``code`` is a stable error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def canonical_payload(payload: dict[str, Any]) -> str:
    """Sorted-key, compact JSON: the one serialisation that is signed."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def canonical_proposal(row: Approval) -> bytes:
    """Everything the owner's signature covers."""
    return canonical_payload(
        {
            "v": 1,
            "approval_id": str(row.id),
            "owner_id": str(row.owner_id),
            "action": row.action,
            "mode": row.mode,
            "payload": json.loads(row.payload or "{}"),
            # UTC whatever the database session's time zone (review round 2).
            "expires_at": (
                row.expires_at.astimezone(UTC).isoformat() if row.expires_at else None
            ),
        }
    ).encode()


def challenge_for(row: Approval) -> bytes:
    """The WebAuthn challenge for ``row``: a hash of the canonical proposal
    with the row's random nonce. A malformed nonce raises
    :class:`ApprovalError` (``bad_nonce``): a refusal, never a retry."""
    if not _NONCE.fullmatch(row.nonce or ""):
        raise ApprovalError("bad_nonce")
    nonce = bytes.fromhex(row.nonce or "")
    return hashlib.sha256(HASH_DOMAIN + nonce + canonical_proposal(row)).digest()


def payload_hash(payload_json: str) -> str:
    """SHA-256 (hex) of the canonical payload."""
    return hashlib.sha256(payload_json.encode()).hexdigest()


# Values of these top-level keys are ids, codes or exact config values, not
# text, and skip the DLP filter (string values only; nested keys of the same
# name are filtered). The executor's recheck uses the same set, so the two
# passes always agree.
DLP_EXEMPT_KEYS: frozenset[str] = frozenset(
    {
        "to",
        "thread_id",
        "time_zone",
        "in_reply_to",
        "repo",  # matched exactly against config (ADR 0040)
        "item_id",
        # Ids and keyed hashes, not text (Phase 8): a hex digest can look
        # like a card number to the filter and be silently redacted.
        "number_id",
        "number_hash",
        # Phase 10: a peer id, and an invite the owner pasted (a code for
        # the inviter's pairing route, never sent itself; only HMACs
        # derived from it leave). Random characters can look like a card
        # or a code to the filter and be silently redacted.
        "peer_id",
        "invite",
        # Phase 10 slice 4d/4e: the row ids a meeting answer or a list
        # apply names (review of 4e): a UUID can hold a digit run.
        "meeting_id",
        "change_id",
    }
)


def _redact_value(value: Any, kinds: list[str], recheck: bool) -> Any:
    if isinstance(value, str):
        result = redact(value, recheck=recheck)
        kinds += [f.kind for f in result.findings]
        return result.text
    if isinstance(value, (list, tuple)):
        return [_redact_value(item, kinds, recheck) for item in value]
    if isinstance(value, dict):
        return {key: _redact_value(item, kinds, recheck) for key, item in value.items()}
    return value


def _redact_strings(
    data: dict[str, Any], *, recheck: bool = False
) -> tuple[dict[str, Any], list[str]]:
    """Every string in ``data``, in lists and nested dicts too (#471),
    through the DLP filter, except the string values of top-level exempt
    id keys. ``recheck`` only for a payload that is already this pass's
    output (propose again), as in the executor (#458)."""
    kinds: list[str] = []
    out = {
        key: value
        if key in DLP_EXEMPT_KEYS and isinstance(value, str)
        else _redact_value(value, kinds, recheck)
        for key, value in data.items()
    }
    return out, kinds


def propose(
    db: Session,
    *,
    owner_id: uuid.UUID,
    actor: str,
    action: str,
    payload: dict[str, Any],
    summary: str,
    target: str,
    source_ref: str | None,
    task_id: uuid.UUID | None = None,
    now: datetime | None = None,
    mode: str = "once",
    ttl: timedelta = DEFAULT_TTL,
    recheck: bool = False,
    verification_id: uuid.UUID | None = None,
) -> Approval:
    """Make a pending proposal. The payload is validated, DLP-redacted (the
    owner sees and approves the redacted version), and stored sealed.
    ``recheck=True`` only when ``payload`` is a stored proposal's payload,
    already redacted (:func:`propose_again`): a first pass over redacted
    text would mangle it (#483 review). ``verification_id``: the desk run
    that checked the proposal, when a verified run made it (Phase 12 D4);
    shown on the card, never part of what is signed."""
    kind = KINDS.get(action)
    if kind is None:
        raise ApprovalError("unknown_action")
    # A standing approval (ADR 0038) is only for a standing kind, and a
    # standing kind is never approved once (or the executor would run it).
    if (mode == "standing") != (action in STANDING_KINDS) or mode not in (
        "once",
        "standing",
    ):
        raise ApprovalError("wrong_mode")
    try:
        typed = parse_payload(action, payload)
    except ValueError:
        raise ApprovalError("invalid_payload") from None
    cleaned, findings = _redact_strings(typed.model_dump(mode="json"), recheck=recheck)
    try:
        typed = parse_payload(action, cleaned)  # still valid after redaction
    except ValueError:
        raise ApprovalError("invalid_payload") from None
    at = now or datetime.now(UTC)
    payload_json = canonical_payload(typed.model_dump(mode="json"))
    row = Approval(
        owner_id=owner_id,
        task_id=task_id,
        action=action,
        target=target,
        summary=summary,
        risk=kind.risk,
        expires_at=at + ttl,
        payload=payload_json,
        payload_hash=payload_hash(payload_json),
        nonce=secrets.token_hex(16),
        mode=mode,
        source_ref=source_ref,
        verification_id=verification_id,
    )
    db.add(row)
    db.flush()
    audit.append(
        db,
        owner_id=owner_id,
        actor=actor,
        action="approval.proposed",
        target=Ref.of("approval", row.id),
        details={
            "action": action,
            "source": Ref(source_ref) if source_ref else None,
            "redacted": sorted(set(findings)),
        },
        now=at,
    )
    return row


def _pending(
    db: Session, owner_id: uuid.UUID, approval_id: uuid.UUID, at: datetime
) -> Approval:
    row = db.scalar(
        select(Approval).where(Approval.id == approval_id).with_for_update()
    )
    if row is None or row.owner_id != owner_id:
        raise ApprovalError("not_found")
    if row.status != "pending":
        raise ApprovalError("not_pending")
    if row.payload is None or row.nonce is None:
        raise ApprovalError("not_executable")  # a Phase 1 record-only approval
    if row.expires_at is not None and row.expires_at <= at:
        row.status = "expired"
        raise ApprovalError("expired")
    return row


def approve_options(
    db: Session,
    settings: Settings,
    principal: auth.Principal,
    approval_id: uuid.UUID,
) -> tuple[uuid.UUID, str]:
    """A passkey challenge over this exact proposal.

    Every refusal is audited (ids and codes only), as in
    :func:`approve_verify`; the caller commits it (#242).

    Each call rotates the proposal's nonce, so opening a new prompt (from
    any session of the same owner) cancels one already showing: that
    prompt's assertion no longer matches and is refused (``payload_changed``).
    This fails closed: the owner opens the prompt again. Nothing is approved
    that the owner didn't sign for (#242)."""
    at = datetime.now(UTC)
    try:
        return _approve_options(db, settings, principal, approval_id, at)
    except ApprovalError as exc:
        audit.append(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="approval.refused",
            target=Ref.of("approval", approval_id),
            details={"reason": exc.code, "step": "options"},
            now=at,
        )
        raise


def _approve_options(
    db: Session,
    settings: Settings,
    principal: auth.Principal,
    approval_id: uuid.UUID,
    at: datetime,
) -> tuple[uuid.UUID, str]:
    row = _pending(db, principal.user_id, approval_id, at)
    # A fresh nonce per ceremony: an assertion for an earlier challenge (an
    # abandoned prompt, a captured one) can never be redeemed later.
    row.nonce = secrets.token_hex(16)
    db.flush()
    creds = list(
        db.scalars(
            select(Device.credential_id).where(
                Device.owner_id == principal.user_id, Device.revoked_at.is_(None)
            )
        )
    )
    challenge = challenge_for(row)
    options = generate_authentication_options(
        rp_id=settings.rp_id,
        challenge=challenge,
        user_verification=UserVerificationRequirement.REQUIRED,
        allow_credentials=[PublicKeyCredentialDescriptor(id=c) for c in creds],
    )
    cid = auth._store_challenge(
        db,
        settings,
        purpose=PURPOSE_APPROVAL,
        challenge=challenge,
        owner_id=principal.user_id,
        data={"session_id": str(principal.session_id), "approval_id": str(row.id)},
    )
    return cid, options_to_json(options)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def approve_verify(
    db: Session,
    settings: Settings,
    principal: auth.Principal,
    *,
    approval_id: uuid.UUID,
    challenge_id: uuid.UUID,
    credential: dict[str, Any],
) -> Approval:
    """Check the passkey assertion, store it, mark approved, queue execution.
    Every refusal is audited (ids and codes only); the caller commits it."""
    at = datetime.now(UTC)
    try:
        return _approve_verify(
            db,
            settings,
            principal,
            approval_id=approval_id,
            challenge_id=challenge_id,
            credential=credential,
            at=at,
        )
    except ApprovalError as exc:
        audit.append(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="approval.refused",
            target=Ref.of("approval", approval_id),
            details={"reason": exc.code},
            now=at,
        )
        raise


def _approve_verify(
    db: Session,
    settings: Settings,
    principal: auth.Principal,
    *,
    approval_id: uuid.UUID,
    challenge_id: uuid.UUID,
    credential: dict[str, Any],
    at: datetime,
) -> Approval:
    try:
        challenge = auth._consume_challenge(db, challenge_id, PURPOSE_APPROVAL)
    except auth.AuthError:
        raise ApprovalError("invalid_challenge") from None
    if (
        challenge.owner_id != principal.user_id
        or challenge.data.get("session_id") != str(principal.session_id)
        or challenge.data.get("approval_id") != str(approval_id)
    ):
        raise ApprovalError("challenge_mismatch")
    row = _pending(db, principal.user_id, approval_id, at)
    if challenge.challenge != challenge_for(row):
        raise ApprovalError("payload_changed")  # edited after the challenge
    try:
        device = auth._verify_assertion(
            db,
            settings,
            challenge,
            credential,
            owner_id=principal.user_id,
            failed_action="approval.assertion_failed",
        )
    except auth.AuthError:
        raise ApprovalError("assertion_rejected") from None
    response = credential.get("response") or {}
    row.assertion = {
        "credential_id": str(credential.get("rawId") or credential.get("id")),
        "authenticator_data": str(response.get("authenticatorData", "")),
        "client_data_json": str(response.get("clientDataJSON", "")),
        "signature": str(response.get("signature", "")),
    }
    row.device_id = device.id
    row.status = "approved"
    row.decided_at = at
    db.add(
        Decision(
            owner_id=principal.user_id,
            title=row.summary,
            reasoning="Approved by the owner with a passkey.",
            source_ref=row.source_ref,
            approval_id=row.id,
        )
    )
    db.flush()
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="approval.approved",
        target=Ref.of("approval", row.id),
        details={"device": ref(device.id)},
        now=at,
    )
    if row.mode != "standing":
        # A standing approval (ADR 0038) runs nothing now: the executor
        # checks it again before each emergency call it allows.
        jobs.enqueue(db, owner_id=principal.user_id, kind="execute", key=str(row.id))
    return row


def withdraw_open(
    db: Session,
    owner_id: uuid.UUID,
    actor: str,
    action: str,
    now: datetime,
    *,
    peer_id: uuid.UUID | None = None,
) -> int:
    """End the owner's open approvals for ``action``: pending ones of any
    mode, and approved standing ones (ADR 0038), at once and without a
    passkey (withdrawing must be easy). The stored signature and nonce are
    cleared, so flipping the status back can't revive it, and the
    ``approval.withdrawn`` entry makes the executor refuse it for good.
    ``peer_id``: only those whose payload names that peer (a per-peer
    standing approval, Phase 10 slice 4c). Returns how many."""
    found = db.scalars(
        select(Approval)
        .where(
            Approval.owner_id == owner_id,
            Approval.action == action,
            (Approval.status == "pending")
            | ((Approval.status == "approved") & (Approval.mode == "standing")),
        )
        .with_for_update()
    ).all()
    rows = [r for r in found if peer_id is None or names_peer(r, peer_id)]
    for row in rows:
        row.status = "rejected"
        row.decided_at = now
        row.assertion = None
        row.nonce = None
        audit.append(
            db,
            owner_id=owner_id,
            actor=actor,
            action="approval.withdrawn",
            target=Ref.of("approval", row.id),
            details={"action": action},
            now=now,
        )
    return len(rows)


def names_peer(row: Approval, peer_id: uuid.UUID) -> bool:
    """Whether the approval's payload (sealed, opened on load) is for
    ``peer_id``."""
    try:
        payload = json.loads(row.payload or "{}")
    except ValueError:
        return False
    return isinstance(payload, dict) and payload.get("peer_id") == str(peer_id)


def reject(db: Session, principal: auth.Principal, approval_id: uuid.UUID) -> Approval:
    """Say no. A session is enough."""
    at = datetime.now(UTC)
    row = _pending(db, principal.user_id, approval_id, at)
    row.status = "rejected"
    row.decided_at = at
    db.add(
        Decision(
            owner_id=principal.user_id,
            title=row.summary,
            reasoning="Rejected by the owner.",
            source_ref=row.source_ref,
            approval_id=row.id,
        )
    )
    db.flush()
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="approval.rejected",
        target=Ref.of("approval", row.id),
        details={},
        now=at,
    )
    return row


# Refusals by a switch the owner can turn off again (#370). Any other refusal
# (a bad signature, a changed payload, a DLP finding) is final.
REPROPOSABLE = frozenset({"outbound_stopped", "kill_switch"})


def propose_again(
    db: Session, principal: auth.Principal, approval_id: uuid.UUID
) -> Approval:
    """A fresh proposal for an approved action a stop switch refused (#370).

    The refused record stays as it was (fail closed, no automatic retry). The
    new proposal has its own nonce, so it needs a new passkey approval: the
    old signature can never run it. Asking twice returns the proposal made
    from it that is still pending; once that one is approved, asking again
    is refused (its own card offers "Propose again" if it is refused too)."""
    at = datetime.now(UTC)
    row = db.scalar(
        select(Approval).where(Approval.id == approval_id).with_for_update()
    )
    if row is None or row.owner_id != principal.user_id:
        raise ApprovalError("not_found")
    if (
        row.status != "approved"
        or row.exec_status != "refused"
        or row.exec_error not in REPROPOSABLE
        or row.mode != "once"
        or row.payload is None
    ):
        raise ApprovalError("not_reproposable")
    # Proposals already made from this one (#401: each names its parent). One
    # still waiting is returned; one approved or run means it was proposed
    # again already, so the old card can't make a second copy (no double send).
    # One rejected or expired doesn't count: the owner may propose again (it
    # still needs a fresh passkey approval). The row lock above serialises
    # concurrent calls, so they end with one pending proposal.
    for child in db.scalars(
        select(Approval)
        .where(
            Approval.proposed_from == row.id,
            Approval.owner_id == principal.user_id,
        )
        .order_by(Approval.created_at.desc())
    ):
        if (
            child.status == "pending"
            and child.exec_status == "none"
            and (child.expires_at is None or child.expires_at > at)
        ):
            return child
        if child.status == "approved":
            raise ApprovalError("not_reproposable")
    fresh = propose(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action=row.action,
        payload=json.loads(row.payload),
        summary=row.summary,
        target=row.target,
        source_ref=row.source_ref,
        task_id=row.task_id,
        now=at,
        recheck=True,  # the stored payload is already redacted (#483 review)
        verification_id=row.verification_id,  # the same proposal, re-offered
    )
    fresh.proposed_from = row.id
    db.flush()
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="approval.proposed_again",
        target=Ref.of("approval", fresh.id),
        details={"from": Ref.of("approval", row.id), "refusal": row.exec_error},
        now=at,
    )
    return fresh


__all__ = [
    "REPROPOSABLE",
    "ApprovalError",
    "approve_options",
    "approve_verify",
    "canonical_payload",
    "canonical_proposal",
    "challenge_for",
    "payload_hash",
    "propose",
    "propose_again",
    "reject",
]
