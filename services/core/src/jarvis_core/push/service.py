"""Store subscriptions and send Web Push notifications (issue #32).

Security properties:
- **Fixed payloads only.** Callers pick a :class:`Kind`. There's no
  free-text parameter, so no message content, names or data can leak into a
  push (which passes through third-party push services).
- **Known push services only.** The server POSTs only to https endpoints on
  the browser vendors' push hosts, and never follows redirects. Otherwise a
  stored subscription would be a server-side request forgery primitive.
- **Encrypted at rest.** Endpoint and keys are envelope-encrypted, bound to
  the owner and device. Subscriptions are deleted when their device is
  revoked, or when the push service reports them gone (404/410).
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from urllib.parse import urlsplit

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from jarvis_core import gate
from jarvis_core.db.models import Approval, PushSubscription
from jarvis_core.push.webpush import Vapid, WebPushError, b64u_decode, encrypt
from jarvis_core.settings import Settings
from jarvis_guardian import crypto, egress
from jarvis_guardian.crypto import CryptoError

logger = logging.getLogger(__name__)

# Push services of the major browsers: the egress allowlist's push hosts
# (#69). Exact hosts or a dot-prefixed suffix.
ALLOWED_PUSH_HOSTS = egress.ALLOWED_HOSTS[egress.Purpose.PUSH]

REMINDER_INTERVAL = timedelta(hours=2)
REMINDER_CAP = 5
TTL_SECONDS = 12 * 3600
MAX_AUTH_FAILURES = 3


class Kind(StrEnum):
    """The only notifications the system can send."""

    APPROVAL_WAITING = "approval_waiting"
    TEST = "test"
    BUDGET_WARNING = "budget_warning"
    BUDGET_STOPPED = "budget_stopped"
    MORNING_BRIEF = "morning_brief"
    NUDGE = "nudge"
    EVENING_WRAP_UP = "evening_wrap_up"
    AUDIT_ALERT = "audit_alert"
    SECURITY_ALERT = "security_alert"
    SECURITY_REPORT = "security_report"
    EGRESS_BLOCKED = "egress_blocked"
    GOOGLE_DISCONNECTED = "google_disconnected"
    EMERGENCY_ALERT = "emergency_alert"


_PAYLOADS: dict[Kind, dict[str, str]] = {
    Kind.APPROVAL_WAITING: {
        "title": "Approval waiting",
        "body": "Open the app to review it.",
        "url": "/approvals",
    },
    Kind.TEST: {
        "title": "Test notification",
        "body": "Push notifications are working.",
        "url": "/settings",
    },
    Kind.BUDGET_WARNING: {
        "title": "Model budget at 80%",
        "body": "Open Settings to see model spend.",
        "url": "/settings",
    },
    Kind.BUDGET_STOPPED: {
        "title": "Model budget reached",
        "body": "Model calls are paused until the budget resets.",
        "url": "/settings",
    },
    # Daily checklist (#55). Fixed text: a push never carries checklist content.
    Kind.MORNING_BRIEF: {
        "title": "Your morning brief",
        "body": "Open the app to see today.",
        "url": "/tasks",
    },
    Kind.NUDGE: {
        "title": "Still on your list",
        "body": "Open the app to see what's open.",
        "url": "/tasks",
    },
    Kind.EVENING_WRAP_UP: {
        "title": "Your evening wrap-up",
        "body": "Open the app to see what's left.",
        "url": "/tasks",
    },
    # Audit log verification failed (#18): fixed text, no details.
    Kind.AUDIT_ALERT: {
        "title": "Activity log check failed",
        "body": "Your activity log may have been changed. Open Settings.",
        "url": "/settings",
    },
    # Guardian monitor (#143) and weekly report (#146): fixed text, never the
    # finding itself.
    Kind.SECURITY_ALERT: {
        "title": "Security alert",
        "body": "Something needs a look. Open Settings, Security.",
        "url": "/settings",
    },
    Kind.SECURITY_REPORT: {
        "title": "Your weekly security report",
        "body": "Open Settings, Security to see it.",
        "url": "/settings",
    },
    # The egress allowlist refused a request (#69): once per host per day.
    Kind.EGRESS_BLOCKED: {
        "title": "Blocked a network request",
        "body": "The assistant stopped a connection to an unknown site. See Activity.",
        "url": "/activity",
    },
    # Google refused the stored grant (revoked or expired): sync stopped.
    Kind.GOOGLE_DISCONNECTED: {
        "title": "Gmail sync stopped",
        "body": "Google no longer accepts the connection. Reconnect in Settings.",
        "url": "/settings",
    },
    # The repeated emergency alarm (ADR 0038, owner decision 2026-12-06): a
    # serious finding nobody has marked as seen. Sent with high urgency; the
    # tag makes each repeat replace the last one and alert again.
    Kind.EMERGENCY_ALERT: {
        "title": "Urgent security alert",
        "body": "Open the app now. This repeats until you mark it as seen.",
        "url": "/settings",
        "tag": "emergency-alert",
    },
}
# Kinds the push services should deliver at once, even to a sleeping device.
_HIGH_URGENCY = frozenset({Kind.EMERGENCY_ALERT})


def payload(kind: Kind) -> bytes:
    """The fixed JSON payload for ``kind``."""
    return json.dumps(_PAYLOADS[kind], separators=(",", ":")).encode()


class PushNotConfiguredError(RuntimeError):
    """VAPID settings are missing."""


class InvalidSubscriptionError(ValueError):
    """The endpoint or keys are unacceptable."""


@dataclass(frozen=True)
class SubscriptionData:
    """Decrypted subscription."""

    endpoint: str
    p256dh: str
    auth: str


def vapid_from(settings: Settings) -> Vapid:
    """The configured VAPID identity, or :class:`PushNotConfiguredError`."""
    if settings.vapid_private_key is None or not settings.vapid_subject:
        raise PushNotConfiguredError
    return Vapid(settings.vapid_private_key.get_secret_value(), settings.vapid_subject)


def check_endpoint(endpoint: str) -> None:
    """Reject anything but https on a known push service host."""
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError as exc:  # malformed port
        raise InvalidSubscriptionError("malformed endpoint") from exc
    host = (parts.hostname or "").lower()
    # Any "@" in the authority means userinfo (even an empty user, "https://:x@").
    if parts.scheme != "https" or port not in (None, 443) or "@" in parts.netloc:
        raise InvalidSubscriptionError("endpoint must be https on the default port")
    if not any(
        host == h or (h.startswith(".") and host.endswith(h))
        for h in ALLOWED_PUSH_HOSTS
    ):
        raise InvalidSubscriptionError("endpoint is not a known push service")


def _aad(owner_id: uuid.UUID, device_id: uuid.UUID) -> bytes:
    return f"push_subscription:{owner_id}:{device_id}".encode()


def _hash(endpoint: str) -> bytes:
    return hashlib.sha256(endpoint.encode()).digest()


def subscribe(
    db: Session,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    device_id: uuid.UUID,
    data: SubscriptionData,
) -> PushSubscription:
    """Store (or replace) the device's subscription.

    Only ever touches the caller's own rows. An endpoint already registered
    to another owner is refused, so nobody can take over someone else's
    subscription by replaying its endpoint (rule 10).
    """
    check_endpoint(data.endpoint)
    if len(b64u_decode(data.p256dh)) != 65 or len(b64u_decode(data.auth)) != 16:
        raise InvalidSubscriptionError("invalid subscription keys")
    endpoint_hash = _hash(data.endpoint)
    holder = db.scalar(
        select(PushSubscription.owner_id).where(
            PushSubscription.endpoint_hash == endpoint_hash
        )
    )
    if holder is not None and holder != owner_id:
        raise InvalidSubscriptionError("endpoint belongs to another account")
    db.execute(
        delete(PushSubscription).where(
            PushSubscription.owner_id == owner_id,
            (PushSubscription.device_id == device_id)
            | (PushSubscription.endpoint_hash == endpoint_hash),
        )
    )
    blob = json.dumps(data.__dict__).encode()
    row = PushSubscription(
        owner_id=owner_id,
        device_id=device_id,
        endpoint_hash=_hash(data.endpoint),
        data_enc=crypto.encrypt(blob, settings.keyring(), _aad(owner_id, device_id)),
    )
    db.add(row)
    db.flush()
    return row


def unsubscribe(db: Session, *, owner_id: uuid.UUID, device_id: uuid.UUID) -> None:
    """Remove the device's subscription, if any."""
    db.execute(
        delete(PushSubscription).where(
            PushSubscription.owner_id == owner_id,
            PushSubscription.device_id == device_id,
        )
    )


@dataclass(frozen=True)
class DeviceStatus:
    """What Settings shows about push on one device. No endpoint or keys:
    only the SHA-256 of the endpoint, so the app can tell whether the
    browser's current subscription is the one the server holds."""

    subscribed: bool
    endpoint_sha256: str | None = None
    last_delivered_at: datetime | None = None
    failing: bool = False


def device_status(
    db: Session, *, owner_id: uuid.UUID, device_id: uuid.UUID
) -> DeviceStatus:
    """Push state of this device: subscribed, which endpoint (as a hash),
    when the push service last accepted a notification for it, and whether
    the last attempts failed."""
    row = db.scalar(
        select(PushSubscription).where(
            PushSubscription.owner_id == owner_id,
            PushSubscription.device_id == device_id,
        )
    )
    if row is None:
        return DeviceStatus(subscribed=False)
    return DeviceStatus(
        subscribed=True,
        endpoint_sha256=row.endpoint_hash.hex(),
        last_delivered_at=row.last_success_at,
        failing=row.failure_count > 0,
    )


def _decrypt(row: PushSubscription, settings: Settings) -> SubscriptionData:
    raw = crypto.decrypt(
        row.data_enc, settings.keyring(), _aad(row.owner_id, row.device_id)
    )
    return SubscriptionData(**json.loads(raw))


# A transport takes (endpoint, headers, body) and returns the HTTP status.
Transport = Callable[[str, dict[str, str], bytes], int]


def http_transport(endpoint: str, headers: dict[str, str], body: bytes) -> int:
    """POST to the push service through the egress allowlist (10 s timeout,
    push hosts only, no redirects). Returns the status, or 0 on any failure:
    one flaky delivery must never abort a batch."""
    try:
        with egress.client(egress.Purpose.PUSH, timeout=10.0) as client:
            return client.post(endpoint, content=body, headers=headers).status_code
    except (egress.HTTPError, ValueError):
        return 0


@dataclass
class SendResult:
    """Outcome of one send to an owner's devices."""

    sent: int = 0
    failed: int = 0
    removed: int = 0
    # Per device: "sent", "failed" or "removed" (ids only).
    by_device: dict[uuid.UUID, str] = field(default_factory=dict)


def send(
    db: Session,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    kind: Kind,
    now: datetime,
    transport: Transport | None = None,
) -> SendResult:
    """Send ``kind`` to every subscription of ``owner_id``."""
    vapid = vapid_from(settings)
    post = transport or http_transport
    body = payload(kind)
    result = SendResult()
    rows = db.scalars(
        select(PushSubscription).where(PushSubscription.owner_id == owner_id)
    ).all()
    for row in rows:
        try:
            sub = _decrypt(row, settings)
            check_endpoint(sub.endpoint)  # defence in depth: re-check stored data
            encrypted = encrypt(body, b64u_decode(sub.p256dh), b64u_decode(sub.auth))
        except (InvalidSubscriptionError, WebPushError, CryptoError, ValueError):
            # Undecryptable (key removed) or no longer acceptable: drop it.
            db.delete(row)
            result.removed += 1
            result.by_device[row.device_id] = "removed"
            continue
        try:
            with egress.acting_for(owner_id):  # a block is audited for them
                status = post(
                    sub.endpoint,
                    {
                        "Authorization": vapid.authorization(sub.endpoint),
                        "Content-Encoding": "aes128gcm",
                        "Content-Type": "application/octet-stream",
                        "TTL": str(TTL_SECONDS),
                        "Urgency": "high" if kind in _HIGH_URGENCY else "normal",
                    },
                    encrypted,
                )
        except Exception:  # a custom transport must not abort the batch either
            status = 0
        if 200 <= status < 300:
            row.last_success_at = now
            row.failure_count = 0
            result.sent += 1
            result.by_device[row.device_id] = "sent"
        elif status in (404, 410) or (
            status in (401, 403) and row.failure_count + 1 >= MAX_AUTH_FAILURES
        ):
            # Gone, or persistently rejected (e.g. VAPID key rotated): the app
            # sees "not subscribed" and re-subscribes with the current key.
            db.delete(row)
            result.removed += 1
            result.by_device[row.device_id] = "removed"
        else:
            row.failure_count += 1
            result.failed += 1
            result.by_device[row.device_id] = "failed"
            logger.warning("push delivery failed", extra={"status": status})
    db.flush()
    return result


def remind_pending_approvals(
    db: Session,
    settings: Settings,
    *,
    now: datetime,
    transport: Transport | None = None,
) -> int:
    """Nudge owners about pending approvals they haven't opened yet.

    At most every :data:`REMINDER_INTERVAL`, :data:`REMINDER_CAP` times per
    approval, and never for approvals that are seen, decided or expired.
    Returns the number of approvals nudged. The job worker runs it every
    pass (#197); ``python -m jarvis_core.push remind`` runs it once.

    * **Kill switch:** an owner whose kill switch is on gets no reminder,
      and their approvals keep their count for when it is off.
    * **No burst after a sleep:** one push per owner per run, and an
      approval is due again only :data:`REMINDER_INTERVAL` after its last
      reminder, so a laptop waking up sends one reminder, not a backlog.
    * **Push not set up:** nothing is sent or counted.
    * **Nothing delivered:** an owner with no device subscribed, or whose
      every send failed, keeps the count, so turning push on later still
      brings the reminders (slice 3 review).
    """
    try:
        vapid_from(settings)
    except PushNotConfiguredError:
        return 0
    due = db.scalars(
        select(Approval)
        .where(
            Approval.status == "pending",
            Approval.seen_at.is_(None),
            Approval.notified_count < REMINDER_CAP,
            (Approval.expires_at.is_(None)) | (Approval.expires_at > now),
            (Approval.last_notified_at.is_(None))
            | (Approval.last_notified_at <= now - REMINDER_INTERVAL),
        )
        .with_for_update(skip_locked=True)
    ).all()
    stopped = {o for o in {a.owner_id for a in due} if gate.kill_switch_on(db, o)}
    due = [a for a in due if a.owner_id not in stopped]
    reached: set[uuid.UUID] = set()
    for owner in {a.owner_id for a in due}:
        # One push per owner per run, however many approvals are waiting.
        result = send(
            db,
            settings,
            owner_id=owner,
            kind=Kind.APPROVAL_WAITING,
            now=now,
            transport=transport,
        )
        if result.sent:
            reached.add(owner)
    nudged = [a for a in due if a.owner_id in reached]
    for approval in nudged:
        approval.notified_count += 1
        approval.last_notified_at = now
    db.flush()
    return len(nudged)
