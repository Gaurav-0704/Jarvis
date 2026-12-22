"""ORM models for the Phase 0 base tables.

Rule (CLAUDE.md rule 10): every table has ``owner_id``. For ``users`` the
owner is the user itself (``owner_id == id``). Tests enforce this for every
table in the metadata and in the migrated database.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from jarvis_core.db import sealed

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

DEFAULT_ASSISTANT_NAME = "Jarvis"
DEFAULT_TIME_ZONE = "America/New_York"
# The owner's email reading limit per day (#351), and its bounds.
DEFAULT_EMAIL_DAILY_LIMIT = 40
MAX_EMAIL_DAILY_LIMIT = 200
# ADR 0043 D4: a turn whose model-budget estimate is above this asks first.
MAX_CONFIRM_ABOVE_USD = 100


class Base(DeclarativeBase):
    """Declarative base with a stable constraint naming convention."""

    metadata = MetaData(naming_convention=NAMING)


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _created_at() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


def _owner_fk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


class User(Base):
    """An account. Multi-user ready; Phase 0 has one owner."""

    __tablename__ = "users"
    __table_args__ = (CheckConstraint("owner_id = id", name="owner_is_self"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    created_at: Mapped[datetime] = _created_at()


class Device(Base):
    """A passkey-holding device. Revoking it ends its sessions."""

    __tablename__ = "devices"

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    name: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    credential_id: Mapped[bytes] = mapped_column(
        LargeBinary, nullable=False, unique=True
    )
    public_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    sign_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    created_at: Mapped[datetime] = _created_at()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuthSession(Base):
    """A login session bound to one device. Stores only the token's hash."""

    __tablename__ = "sessions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("devices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, unique=True)
    created_at: Mapped[datetime] = _created_at()
    # Last time this session proved possession of a passkey (login/step-up).
    authenticated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # #17 (ADR 0016): the RFC 7638 thumbprint of the client key this session
    # is bound to. Every request must carry a proof signed by that key. Null
    # only on sessions from before 0024, which are refused.
    jkt: Mapped[str | None] = mapped_column(String(64))
    # Last request on this session; a session idle past the setting ends.
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # "Keep me signed in on this device" (#397, ADR 0041): the idle limit is
    # the kept one (default the whole 7 days); the expiry stays absolute.
    kept: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )


class DpopProof(Base):
    """A proof id (``jti``) already used with one client key (#17), kept
    until the proof is too old to be accepted anyway. Stores a hash only."""

    __tablename__ = "dpop_proofs"
    __table_args__ = (UniqueConstraint("jkt", "jti_hash", name="uq_dpop_proofs_jti"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    jkt: Mapped[str] = mapped_column(String(64), nullable=False)
    jti_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )


class AuthChallenge(Base):
    """A single-use WebAuthn challenge.

    ``owner_id`` is the exception to "NOT NULL owner_id" (ADR 0002): a login
    challenge is issued before anyone is authenticated, so its owner is
    unknown. Registration challenges carry the prospective owner's id. No FK,
    because that user row doesn't exist until registration succeeds.
    """

    __tablename__ = "auth_challenges"

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    challenge: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    # Ceremony state as JSON, sealed: a registration holds the owner's name
    # and the device name until it completes. Read and set it via ``data``.
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def data(self) -> dict[str, Any]:
        """The ceremony state."""
        value: dict[str, Any] = json.loads(self.payload)
        return value

    @data.setter
    def data(self, value: dict[str, Any]) -> None:
        self.payload = json.dumps(value, separators=(",", ":"))


class RecoveryCode(Base):
    """A one-time recovery code (#16, ADR 0013). Never stores the code:
    ``lookup_hash`` is a SHA-256 of its public lookup part (to find candidate
    rows), ``code_hash`` is a 16-byte salt plus the scrypt hash of its secret
    part. Issuing a new set deletes the old one."""

    __tablename__ = "recovery_codes"

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    lookup_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, index=True)
    code_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = _created_at()
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeviceLink(Base):
    """A link-device flow (#45, ADR 0032): a signed-in device issues a short
    one-time code; a new device redeems it, registers a passkey (kept here,
    pending) and waits; the owner confirms on a signed-in device, which adds
    the device; the new device then claims a session with the key it proved.
    Never stores the code: ``lookup_hash`` is a SHA-256 of its lookup part,
    ``code_hash`` a salt plus the scrypt hash of its secret part."""

    __tablename__ = "device_links"

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    created_by_device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )
    lookup_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, index=True)
    code_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    # open, redeemed, verified, confirmed, claimed, rejected, cancelled, failed
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    device_name: Mapped[str | None] = mapped_column(Text)  # sealed
    # Six digits shown on both screens for the owner to compare.
    match_code: Mapped[str | None] = mapped_column(String(8))
    # The new device's DPoP key thumbprint (RFC 7638), proved at verify.
    jkt: Mapped[str | None] = mapped_column(String(64))
    credential_id: Mapped[bytes | None] = mapped_column(LargeBinary)
    public_key: Mapped[bytes | None] = mapped_column(LargeBinary)
    sign_count: Mapped[int | None] = mapped_column(BigInteger)
    new_device_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("devices.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


HANDOFF_KINDS = ("link", "step_up", "approve")
HANDOFF_STATUSES = ("open", "done", "claimed", "failed")


class NativeHandoff(Base):
    """A passkey ceremony run for a native app in the system browser sheet
    (#263, ADR 0023). The result goes back to the app bound to its device key
    (``jkt``) and a verifier only the app holds. Never stores a token, result
    code or verifier: only their SHA-256 hashes."""

    __tablename__ = "native_handoffs"
    __table_args__ = (
        CheckConstraint("kind IN ('link', 'step_up', 'approve')", name="kind_valid"),
        CheckConstraint(
            "status IN ('open', 'done', 'claimed', 'failed')", name="status_valid"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # The app's DPoP key thumbprint (RFC 7638): only it can claim.
    jkt: Mapped[str] = mapped_column(String(64), nullable=False)
    # step_up / approve: the app's session the page acts for.
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE")
    )
    approval_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("approvals.id", ondelete="CASCADE")
    )
    link_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("device_links.id", ondelete="CASCADE")
    )
    # SHA-256 of the ceremony URL's token (step_up / approve only).
    token_hash: Mapped[bytes | None] = mapped_column(
        LargeBinary, unique=True, index=True
    )
    # base64url SHA-256 of the app's verifier (PKCE S256).
    verifier_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # SHA-256 of the one-time result code handed to the app.
    result_hash: Mapped[bytes | None] = mapped_column(
        LargeBinary, unique=True, index=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class UserSettings(Base):
    """Per-owner settings. One row per owner."""

    __tablename__ = "settings"
    __table_args__ = (
        CheckConstraint(
            f"email_daily_limit BETWEEN 0 AND {MAX_EMAIL_DAILY_LIMIT}",
            name="email_daily_limit_valid",
        ),
        CheckConstraint(
            "confirm_above_usd IS NULL OR confirm_above_usd BETWEEN 0 AND "
            f"{MAX_CONFIRM_ABOVE_USD}",
            name="confirm_above_usd_valid",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    assistant_name: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default=DEFAULT_ASSISTANT_NAME,
        server_default=DEFAULT_ASSISTANT_NAME,
    )
    kill_switch: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # IANA name; dates the owner says ("Friday") are read in this zone.
    time_zone: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default=DEFAULT_TIME_ZONE,
        server_default=DEFAULT_TIME_ZONE,
    )
    # The owner's "Daily" task thread, where checklists and briefs go (#55).
    # #70: "stop all outbound". While on, the executor refuses every action
    # (owner-alarm kinds included). Agents keep working and proposing.
    outbound_stopped: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    daily_task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tasks.id", ondelete="SET NULL", use_alter=True),
    )
    # Emails the reader may read per day (#351): 0 pauses reading. The
    # server's JARVIS_GMAIL_READER_DAILY_CAP is the ceiling above it.
    email_daily_limit: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=DEFAULT_EMAIL_DAILY_LIMIT,
        server_default=str(DEFAULT_EMAIL_DAILY_LIMIT),
    )
    # When the app last asked for an email check on open (#349): the
    # server-side debounce.
    email_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # ADR 0043 D4: ask before a turn estimated above this many USD of model
    # budget. NULL means the default (plan_cost.DEFAULT_CONFIRM_ABOVE_USD).
    confirm_above_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class AuditLogEntry(Base):
    """Append-only, hash-chained activity record (written by code only).

    The database rejects UPDATE, DELETE and TRUNCATE on this table (trigger in
    the initial migration). The hash chain is computed by
    ``jarvis_guardian.audit``.
    """

    __tablename__ = "audit_log"
    __table_args__ = (
        UniqueConstraint("owner_id", "seq", name="uq_audit_log_owner_seq"),
        Index("ix_audit_log_owner_ts", "owner_id", "ts"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor: Mapped[str] = mapped_column(String(200), nullable=False)
    action: Mapped[str] = mapped_column(String(200), nullable=False)
    target: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # #18 (ADR 0015): the id of the key whose HMAC made ``hash``. Null on
    # entries written before the audit keys were configured (plain SHA-256).
    hash_kid: Mapped[str | None] = mapped_column(String(32))


class AuditCheckpoint(Base):
    """A record that a signed checkpoint of one owner's audit head was written
    to the external store (#18, ADR 0015). Append-only like ``audit_log``.
    The external file is the anchor; these rows let the verifier tell a
    missing or rolled-back file from a first run."""

    __tablename__ = "audit_checkpoints"
    __table_args__ = (
        UniqueConstraint(
            "owner_id", "seq", "in_file", name="uq_audit_checkpoints_owner_seq"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    # No FK, as for audit_log: the record outlives the rows it describes.
    owner_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    head: Mapped[str] = mapped_column(String(64), nullable=False)
    # Where the owner's keyed chain starts (#18, review H2); null without keys.
    keyed_since: Mapped[int | None] = mapped_column(BigInteger)
    # True: written to the external file. False: a keyed-since record only.
    in_file: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_at: Mapped[datetime] = _created_at()


# --- Phase 1: app shell (issue #28) -----------------------------------------
# Every table carries owner_id (rule 10). Rows are created by services code;
# nothing here executes anything (approvals are records until the executor
# exists, Phase 3).

TASK_STATUSES = ("open", "done", "cancelled")
# Which CEO owns a task (#132); fixed when the task starts.
TASK_CEOS = ("personal", "business", "engineering")
MESSAGE_ROLES = ("user", "assistant", "system")
RISK_LEVELS = ("low", "medium", "high")
APPROVAL_STATUSES = ("pending", "approved", "rejected", "expired")
# What the executor did with an approved action (ADR 0022 D3, D4).
EXEC_STATUSES = ("none", "executing", "executed", "failed", "refused")
APPROVAL_MODES = ("once", "standing")
EVENT_STATUSES = ("proposed", "confirmed", "cancelled")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Task(Base):
    """A unit of work with its own message thread."""

    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(_in("status", TASK_STATUSES), name="status_valid"),
        CheckConstraint(_in("ceo", TASK_CEOS), name="ceo_valid"),
        Index("ix_tasks_owner_created", "owner_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    title: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    # Off the record (Phase 13): nothing in this task is remembered.
    off_the_record: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default="open"
    )
    # What the owner asked for, fixed when the task starts (scope guard, #58).
    scope: Mapped[str | None] = mapped_column(Text)  # sealed
    # Structured scope, fixed with it: the item kinds the request covers
    # (empty: any kind, for tasks the owner made by hand) and the people it
    # is about, one per line (empty: anyone the owner names).
    scope_kinds: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    scope_people: Mapped[str | None] = mapped_column(Text)  # sealed
    # Which CEO works the task: set from the router's hand-off and never
    # changed by a later message in its thread (#132).
    ceo: Mapped[str] = mapped_column(
        String(16), nullable=False, default="personal", server_default="personal"
    )
    # The chat message the task was started from (provenance).
    origin_message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="SET NULL", use_alter=True),
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class Message(Base):
    """A chat message. ``task_id`` NULL means the main chat thread."""

    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint(_in("role", MESSAGE_ROLES), name="role_valid"),
        Index("ix_messages_owner_task_created", "owner_id", "task_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    # Quoted material (an email or page the owner pasted in), not the
    # owner's own words: memory takes it only as a suggestion (Phase 13).
    pasted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = _created_at()


PERSON_STATUSES = ("suggested", "known")
FACT_KINDS = ("want", "date")
FACT_STATUSES = ("suggested", "accepted", "dismissed")


class Person(Base):
    """Someone in the owner's life (#53): a card for their facts and the
    commitments that involve them.

    Third-party personal data: it lives only in the owner's database. There
    is no export endpoint, the text never goes into logs or the audit log,
    and the owner can delete a card. A person first named by an agent is
    ``suggested``; it becomes ``known`` when the owner creates it, accepts
    one of its facts, or accepts a commitment with them.
    """

    __tablename__ = "people"
    __table_args__ = (
        CheckConstraint(_in("status", PERSON_STATUSES), name="status_valid"),
        UniqueConstraint("owner_id", "name_hash", name="uq_people_owner_name"),
        UniqueConstraint("owner_id", "id", name="uq_people_owner_id_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    name: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    # Keyed hash of owner id + normalised name: one card per person per owner
    # without storing the name in the clear (ADR 0009).
    name_hash: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="suggested", server_default="suggested"
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class PersonFact(Base):
    """One fact on a person's card (#53): something they want, or an
    important date. Suggested by agents, kept only once the owner accepts.

    A date is ``month``/``day``, with ``year`` when it's a one-off (a
    yearly date such as a birthday has no year).
    """

    __tablename__ = "person_facts"
    __table_args__ = (
        CheckConstraint(_in("kind", FACT_KINDS), name="kind_valid"),
        CheckConstraint(_in("status", FACT_STATUSES), name="status_valid"),
        CheckConstraint(
            "(kind = 'date') = (month IS NOT NULL AND day IS NOT NULL)",
            name="date_has_day",
        ),
        CheckConstraint("month IS NULL OR month BETWEEN 1 AND 12", name="month_range"),
        CheckConstraint("day IS NULL OR day BETWEEN 1 AND 31", name="day_range"),
        Index("ix_person_facts_person_status", "person_id", "status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    person_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("people.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    month: Mapped[int | None] = mapped_column(Integer)
    day: Mapped[int | None] = mapped_column(Integer)
    year: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="suggested", server_default="suggested"
    )
    source_ref: Mapped[str] = mapped_column(String(80), nullable=False)
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL")
    )
    possible_duplicate_of: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("person_facts.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


COMMITMENT_STATUSES = ("suggested", "open", "done", "dismissed")
COMMITMENT_DIRECTIONS = ("by_me", "to_me", "self")


class Commitment(Base):
    """A promise between the owner and one other person (#52), or a
    reminder for the owner (#74).

    ``by_me``: the owner promised it; ``to_me``: someone promised it to the
    owner; ``self``: a reminder for the owner, where ``who`` is the person
    it's about, or empty. Rows extracted by agents start ``suggested`` and
    count for nothing until the owner accepts them (``open``). ``source_ref``
    is where it came from, such as ``message:<id>`` (rule 6). Written by
    service code only.
    """

    __tablename__ = "commitments"
    __table_args__ = (
        CheckConstraint(_in("status", COMMITMENT_STATUSES), name="status_valid"),
        CheckConstraint(
            _in("direction", COMMITMENT_DIRECTIONS), name="direction_valid"
        ),
        Index("ix_commitments_owner_status_due", "owner_id", "status", "due"),
        # Memory links point here by (owner_id, id) (Phase 13, #401 pattern).
        UniqueConstraint("owner_id", "id", name="uq_commitments_owner_id_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    who: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    what: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    due: Mapped[date | None] = mapped_column(Date)
    direction: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="suggested", server_default="suggested"
    )
    source_ref: Mapped[str] = mapped_column(String(80), nullable=False)
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL")
    )
    # A similar live commitment found when this one was suggested. Shown to
    # the owner to decide; similar suggestions are never silently dropped.
    possible_duplicate_of: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("commitments.id", ondelete="SET NULL")
    )
    # The person card this commitment shows on (#53).
    person_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("people.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


VERIFICATION_STAKES = ("low", "routine", "high")
CONFIDENCES = ("low", "medium", "high")


class Verification(Base):
    """One run of the verification desk (#56): every round is recorded,
    passed or not, so reject rates can be measured. ``message_id`` is the
    message the owner saw, for the run that produced it; rejected rounds
    have none.

    ``levels`` is a list of ``{"level", "passed", "problems", "flags"}``
    with codes only (``I2:no_source``), never free text. ``l1_reasons`` and
    ``l1_flags`` repeat L1's reasons (without item refs) for counting.
    Written by service code.
    """

    __tablename__ = "verifications"
    __table_args__ = (
        CheckConstraint(_in("stakes", VERIFICATION_STAKES), name="stakes_valid"),
        CheckConstraint(_in("confidence", CONFIDENCES), name="confidence_valid"),
        Index("ix_verifications_owner_subject", "owner_id", "subject", "created_at"),
        UniqueConstraint("owner_id", "id", name="uq_verifications_owner_id_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="CASCADE"),
        unique=True,
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL")
    )
    stakes: Mapped[str] = mapped_column(String(16), nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    confidence: Mapped[str] = mapped_column(String(8), nullable=False)
    levels: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    subject: Mapped[str] = mapped_column(String(32), nullable=False)
    round: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    l1_ran: Mapped[bool] = mapped_column(Boolean, nullable=False)
    l1_reasons: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    l1_flags: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    # Provenance (#57): each claim's ref and the source refs it cites (ids
    # only), so the app can link every line of a result to its sources.
    claims: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    created_at: Mapped[datetime] = _created_at()


HELD_STATUSES = ("held", "released", "dismissed")
HELD_REASONS = ("kind_not_in_scope", "person_not_in_scope")


class HeldItem(Base):
    """An item the scope guard held back (#58): outside what the owner asked
    for, so never shown as a suggestion or stored. It waits here until the
    owner releases or dismisses it; nothing releases it automatically.

    ``item`` is the department's item as JSON, sealed. Written by service
    code; only the owner's own action changes ``status``.
    """

    __tablename__ = "held_items"
    __table_args__ = (
        CheckConstraint(_in("status", HELD_STATUSES), name="status_valid"),
        CheckConstraint(_in("reason", HELD_REASONS), name="reason_valid"),
        Index("ix_held_items_owner_task", "owner_id", "task_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    task_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    item: Mapped[str] = mapped_column(Text, nullable=False)  # sealed JSON
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="held", server_default="held"
    )
    created_at: Mapped[datetime] = _created_at()
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


JOB_KINDS = (
    "checklist",
    "morning_brief",
    "nudge",
    "evening_wrap_up",
    "verifier_eval",
    "gmail_sync",
    "email_read",
    "execute",
    "emergency_call",
    "web_read",
    "peer_read",
    "freebusy_answer",
    "meeting_hold",
    "memory_extract",
)
JOB_STATUSES = ("queued", "running", "done", "skipped", "dead")


class Job(Base):
    """A background job (#55): Postgres-backed queue, claimed with SKIP LOCKED.

    ``(owner_id, kind, key)`` is unique, so enqueueing is idempotent: the
    scheduler can ask for "the morning brief for 2026-11-25" any number of
    times and it runs once. A claimed job holds a lease; a worker that dies
    lets the lease lapse and another worker reclaims it. Failures retry
    with backoff up to ``max_attempts``, then the job is ``dead``. Only the
    error's type name is stored, never its message.
    """

    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(_in("kind", JOB_KINDS), name="kind_valid"),
        CheckConstraint(_in("status", JOB_STATUSES), name="status_valid"),
        UniqueConstraint("owner_id", "kind", "key", name="uq_jobs_owner_kind_key"),
        Index("ix_jobs_status_run_at", "status", "run_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    key: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="queued", server_default="queued"
    )
    run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default="3"
    )
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(80))
    outcome: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = _created_at()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


CHECKLIST_SECTIONS = ("overdue", "today", "soon", "open", "date")


class ChecklistItem(Base):
    """One line of an owner's daily checklist (#55), built at local midnight.

    Holds only a reference (``commitment:<id>`` or ``fact:<id>``) and where
    it sits; the text is read from the referenced record when the checklist
    is shown, so nothing personal is copied here in the clear.
    """

    __tablename__ = "checklist_items"
    __table_args__ = (
        CheckConstraint(_in("section", CHECKLIST_SECTIONS), name="section_valid"),
        UniqueConstraint("owner_id", "day", "ref", name="uq_checklist_owner_day_ref"),
        Index("ix_checklist_owner_day", "owner_id", "day"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    day: Mapped[date] = mapped_column(Date, nullable=False)  # owner's local date
    ref: Mapped[str] = mapped_column(String(80), nullable=False)
    section: Mapped[str] = mapped_column(String(16), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = _created_at()


TASK_RUN_STATUSES = ("running", "done", "failed")
# How a finished run ended (#392): set by code when it closes.
TASK_RUN_OUTCOMES = ("answered", "stopped", "failed")


class TaskRun(Base):
    """One Personal CEO run on a task (#51). Written by service code.

    At most one run per task is ``running`` (partial unique index). A
    message that arrives while a run is active sets ``rerun`` instead of
    starting a second run; the active run then takes one more pass with the
    new message. Runs still ``running`` at startup were cut off by a
    restart and are marked ``failed``.
    """

    __tablename__ = "task_runs"
    __table_args__ = (
        CheckConstraint(_in("status", TASK_RUN_STATUSES), name="status_valid"),
        CheckConstraint(
            "outcome IS NULL OR " + _in("outcome", TASK_RUN_OUTCOMES),
            name="outcome_valid",
        ),
        Index(
            "uq_task_runs_one_running",
            "task_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
        Index("ix_task_runs_status", "status"),
        # For the SET NULL when a note is deleted (#392).
        Index("ix_task_runs_note_id", "note_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    task_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="running", server_default="running"
    )
    rerun: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    passes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    started_at: Mapped[datetime] = _created_at()
    # Refreshed by the process working on the run; a stale one means the
    # process is gone (see personal.fail_stale_runs).
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # How it ended (#392), null while running; and the system message that
    # ended a stopped or failed run, if one was left.
    outcome: Mapped[str | None] = mapped_column(String(16))
    note_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="SET NULL")
    )


class Capture(Base):
    """A quick capture (#54): text the owner jotted down to be filed.

    The source record for anything extracted from it: agents see the
    capture's message as ``capture:<id>``, so suggestions cite the capture
    itself (rule 6). The capture opens its own task, and its text is the
    first message in that task's thread. Written by service code only.
    """

    __tablename__ = "captures"
    __table_args__ = (Index("ix_captures_owner_created", "owner_id", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    body: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL")
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="SET NULL"),
        unique=True,
    )
    created_at: Mapped[datetime] = _created_at()


class Approval(Base):
    """A proposed outbound action waiting for the owner's decision.

    A record only: there is no execute path until the executor (Phase 3),
    which verifies a signed approval before acting (rule 1).
    """

    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint(_in("status", APPROVAL_STATUSES), name="status_valid"),
        CheckConstraint(_in("risk", RISK_LEVELS), name="risk_valid"),
        CheckConstraint(_in("exec_status", EXEC_STATUSES), name="exec_status_valid"),
        CheckConstraint(_in("mode", APPROVAL_MODES), name="mode_valid"),
        Index("ix_approvals_owner_created", "owner_id", "created_at"),
        # A proposal made again from a refused one (#370) names its parent,
        # always of the same owner (#401): the key below can only point there.
        UniqueConstraint("owner_id", "id", name="uq_approvals_owner_id_id"),
        ForeignKeyConstraint(
            ["owner_id", "proposed_from"],
            ["approvals.owner_id", "approvals.id"],
            name="fk_approvals_proposed_from_same_owner",
        ),
        Index("ix_approvals_owner_id_proposed_from", "owner_id", "proposed_from"),
        ForeignKeyConstraint(
            ["owner_id", "verification_id"],
            ["verifications.owner_id", "verifications.id"],
            name="fk_approvals_verification_same_owner",
            # Only the link is cleared (owner_id stays): the card then says
            # "Not verified" (PostgreSQL 15+ column list).
            ondelete="SET NULL (verification_id)",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL")
    )
    action: Mapped[str] = mapped_column(String(200), nullable=False)
    target: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    risk: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Push reminders (#32): repeated until seen, decided or expired, capped.
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notified_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # --- Signed approvals (ADR 0022) ---------------------------------------
    # The exact typed request the executor will send, canonical JSON, sealed.
    payload: Mapped[str | None] = mapped_column(Text)  # sealed
    payload_hash: Mapped[str | None] = mapped_column(String(64))
    nonce: Mapped[str | None] = mapped_column(String(32))
    mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="once", server_default="once"
    )
    source_ref: Mapped[str | None] = mapped_column(String(80))
    # The passkey assertion over the proposal (base64url fields), stored so
    # the executor can verify it again before acting.
    assertion: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("devices.id", ondelete="SET NULL")
    )
    exec_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="none", server_default="none"
    )
    exec_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exec_ref: Mapped[str | None] = mapped_column(String(128))
    exec_error: Mapped[str | None] = mapped_column(String(64))
    # The refused approval this one was proposed again from (#370, #401).
    proposed_from: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # The verification desk run of the proposal that made this approval
    # (Phase 12 D4), shown on the card; the same owner's (composite key).
    verification_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class OutboundEvent(Base):
    """One action the executor ran (#70): the rate-limit ledger. Recipients
    are kept only as keyed digests (no addresses)."""

    __tablename__ = "outbound_events"
    __table_args__ = (Index("ix_outbound_events_owner_at", "owner_id", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    approval_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("approvals.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    recipient_digest: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created_at()


class Decision(Base):
    """A decision with its reasoning and provenance (rule 6)."""

    __tablename__ = "decisions"
    __table_args__ = (
        Index("ix_decisions_owner_created", "owner_id", "created_at"),
        UniqueConstraint("owner_id", "id", name="uq_decisions_owner_id_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    title: Mapped[str] = mapped_column(Text, nullable=False)
    reasoning: Mapped[str] = mapped_column(Text, nullable=False)
    source_ref: Mapped[str | None] = mapped_column(Text)
    approval_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("approvals.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()


class CalendarEvent(Base):
    """An event on the assistant's calendar (synced from Phase 3)."""

    __tablename__ = "calendar_events"
    __table_args__ = (
        CheckConstraint(_in("status", EVENT_STATUSES), name="status_valid"),
        CheckConstraint("ends_at >= starts_at", name="ends_after_start"),
        Index("ix_calendar_events_owner_starts", "owner_id", "starts_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    title: Mapped[str] = mapped_column(Text, nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    location: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="proposed", server_default="proposed"
    )
    source_ref: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class PushSubscription(Base):
    """A device's Web Push subscription (#32).

    The endpoint URL and keys are a capability to message the device, so
    they're stored encrypted (envelope encryption, AAD-bound to the row's
    owner and device). endpoint_hash (SHA-256) de-duplicates without
    decrypting. Deleted when the device is revoked.
    """

    __tablename__ = "push_subscriptions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("devices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    endpoint_hash: Mapped[bytes] = mapped_column(
        LargeBinary, nullable=False, unique=True
    )
    data_enc: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _created_at()
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )


USD = Numeric(12, 6)


class LlmUsage(Base):
    """One model call in the spend ledger (#49). Written by the spend guard.

    A row starts ``reserved`` with the call's worst-case cost, then becomes
    ``settled`` (actual cost from the provider's usage) or ``released`` (the
    provider certainly didn't bill). Reserved and settled rows both count
    against the budget, so concurrent calls can't overshoot it.
    """

    __tablename__ = "llm_usage"
    __table_args__ = (
        CheckConstraint("status IN ('reserved', 'settled', 'released')", name="status"),
        CheckConstraint("reserved_usd >= 0", name="reserved_non_negative"),
        CheckConstraint("cost_usd IS NULL OR cost_usd >= 0", name="cost_non_negative"),
        Index("ix_llm_usage_owner_created", "owner_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    created_at: Mapped[datetime] = _created_at()
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    reserved_usd: Mapped[Decimal] = mapped_column(USD, nullable=False)
    cost_usd: Mapped[Decimal | None] = mapped_column(USD)
    input_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    cache_write_5m_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    cache_write_1h_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    cache_read_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    output_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # The provider's request id (``req_…``), for tracing one call in the
    # Console (#63). Null for holds, releases and failures charged at the hold.
    provider_request_id: Mapped[str | None] = mapped_column(String(128))


class LlmBudgetAlert(Base):
    """A budget alert already sent for one period, so each is sent once (#49)."""

    __tablename__ = "llm_budget_alerts"
    __table_args__ = (
        CheckConstraint("period IN ('day', 'month')", name="period"),
        CheckConstraint("level IN ('warn', 'stop')", name="level"),
        UniqueConstraint(
            "owner_id",
            "period",
            "period_start",
            "level",
            name="uq_llm_budget_alerts_once",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    period: Mapped[str] = mapped_column(String(8), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    level: Mapped[str] = mapped_column(String(8), nullable=False)
    created_at: Mapped[datetime] = _created_at()


EVAL_STATUSES = ("queued", "running", "done", "failed")


class VerifierEvalRun(Base):
    """One run of the verifier eval (#62): synthetic fixtures through both
    verifier models, on staging only. The report holds counts, rates and
    costs, never fixture text or verifier notes. Written by service code."""

    __tablename__ = "verifier_eval_runs"
    __table_args__ = (
        CheckConstraint(_in("status", EVAL_STATUSES), name="status_valid"),
        Index("ix_verifier_eval_runs_owner_created", "owner_id", "created_at"),
        # One run at a time per owner, so two starts can't both be paid for.
        Index(
            "uq_verifier_eval_runs_one_active",
            "owner_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    created_at: Mapped[datetime] = _created_at()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="queued", server_default="queued"
    )
    fixtures_version: Mapped[int] = mapped_column(Integer, nullable=False)
    estimate_usd: Mapped[Decimal] = mapped_column(USD, nullable=False)
    cost_usd: Mapped[Decimal | None] = mapped_column(USD)
    failure: Mapped[str | None] = mapped_column(String(64))
    report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


# --- Google (Phase 3 slice 3, ADR 0021) -----------------------------------------------

GOOGLE_STATUSES = ("active", "needs_reconnect")


class GoogleConnection(Base):
    """An owner's Gmail read-only connection (#161). One per owner.

    Tokens and the account address are sealed (ADR 0009). ``history_id`` is
    Gmail's change counter for incremental sync (#162). Deleted, with
    everything synced, on disconnect (#164).
    """

    __tablename__ = "google_connections"
    __table_args__ = (
        CheckConstraint(_in("status", GOOGLE_STATUSES), name="status_valid"),
        UniqueConstraint("owner_id", name="uq_google_connections_owner"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )
    account_email: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    refresh_token: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    access_token: Mapped[str | None] = mapped_column(Text)  # sealed
    access_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scope: Mapped[str] = mapped_column(String(400), nullable=False)
    history_id: Mapped[str | None] = mapped_column(String(32))
    # The assistant's own Google calendar (app-created scope, slice 4).
    calendar_id: Mapped[str | None] = mapped_column(String(255))
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sync_outcome: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = _created_at()


class OAuthState(Base):
    """A pending OAuth authorization (#161): single use, bound to the owner and
    the session that started it, short-lived. Only the state's hash is kept;
    the PKCE verifier is sealed."""

    __tablename__ = "oauth_states"

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    verifier: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    # The exact scope set this authorization asks for (space-separated).
    scope: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = _created_at()


EMAIL_READ_STATUSES = ("pending", "read", "skipped", "failed")


class EmailMessage(Base):
    """One synced INBOX email (#162): what the owner would see, sealed.

    ``body`` is the visible text from the #67 converter (hidden text never
    stored), capped. ``flags`` are converter flag codes. The quarantined
    reader (#163) reads it once; ``read_status`` records that.
    """

    __tablename__ = "email_messages"
    __table_args__ = (
        CheckConstraint(_in("read_status", EMAIL_READ_STATUSES), name="read_valid"),
        UniqueConstraint("owner_id", "gmail_id", name="uq_email_messages_owner_gmail"),
        Index("ix_email_messages_owner_read", "owner_id", "read_status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    gmail_id: Mapped[str] = mapped_column(String(32), nullable=False)
    thread_id: Mapped[str] = mapped_column(String(32), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    sender: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    sender_domain: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    subject: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    body: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    # The RFC 5322 Message-ID, to thread a draft reply (slice 4).
    message_id: Mapped[str | None] = mapped_column(Text)  # sealed
    flags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    read_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Whether its Gmail category was known when stored (#350). Mail synced
    # before #350 wasn't: the sync job looks those up once, and the reader
    # skips a row until it's checked.
    categories_checked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    # Failed lookups of that category; after a few the email is skipped.
    category_lookups: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    created_at: Mapped[datetime] = _created_at()


EMAIL_ITEM_KINDS = ("bill", "meeting", "order", "deadline")
EMAIL_ITEM_STATUSES = ("open", "done", "dismissed")
CURRENCIES = ("USD", "EUR", "GBP", "CAD", "AUD", "INR", "JPY", "CHF")


class EmailItem(Base):
    """A typed item the quarantined reader found in an email (#163): a bill or
    due date, a meeting invite, an order, a deadline. Enums, dates and an
    amount only; no text from the email. Cites ``email:<email_id>``."""

    __tablename__ = "email_items"
    __table_args__ = (
        CheckConstraint(_in("kind", EMAIL_ITEM_KINDS), name="kind_valid"),
        CheckConstraint(_in("status", EMAIL_ITEM_STATUSES), name="status_valid"),
        CheckConstraint(
            f"currency IS NULL OR {_in('currency', CURRENCIES)}", name="currency_valid"
        ),
        Index("ix_email_items_owner_status", "owner_id", "status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    email_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("email_messages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    on_date: Mapped[date | None] = mapped_column(Date)
    at_time: Mapped[str | None] = mapped_column(String(5))
    amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    currency: Mapped[str | None] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default="open"
    )
    created_at: Mapped[datetime] = _created_at()


class EgressBlock(Base):
    """One row per owner, day and refused host (#69), so the owner is told
    once per host per day. The host is kept only as a SHA-256 digest; the
    audit entry names it."""

    __tablename__ = "egress_blocks"
    __table_args__ = (
        UniqueConstraint(
            "owner_id", "day", "host_digest", name="uq_egress_blocks_owner_day_host"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    day: Mapped[date] = mapped_column(Date, nullable=False)
    host_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = _created_at()


RECEIPT_SERVICES = ("google", "memory")
# ``not_applicable``: nothing outside the database to revoke (memory).
REVOCATION_OUTCOMES = ("revoked", "failed", "not_configured", "not_applicable")


class DeletionReceipt(Base):
    """Proof of a disconnect (#164): what was deleted (counts only), whether
    Google revoked the grant, and the hash-chained audit entry that records
    it. Outlives the data it describes."""

    __tablename__ = "deletion_receipts"
    __table_args__ = (
        CheckConstraint(_in("service", RECEIPT_SERVICES), name="service_valid"),
        CheckConstraint(
            _in("revocation", REVOCATION_OUTCOMES), name="revocation_valid"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    service: Mapped[str] = mapped_column(String(16), nullable=False)
    counts: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False)
    revocation: Mapped[str] = mapped_column(String(16), nullable=False)
    audit_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    audit_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = _created_at()


DRAFT_KINDS = ("post", "email", "article", "page_copy", "outline")
DRAFT_STATUSES = ("draft", "discarded")
BUSINESS_RESULT_KINDS = ("research",)


class ContentDraft(Base):
    """A Marketing & Content draft (#138), stored after L3 accepted it.

    It stays in the app: the owner edits, copies or discards it. Nothing in
    the system posts, sends or schedules a draft (owner decision
    2026-12-05). ``edited`` is set once the owner changes it, after which
    the verification of its facts no longer covers the text. Written by
    service code only.
    """

    __tablename__ = "content_drafts"
    __table_args__ = (
        CheckConstraint(_in("kind", DRAFT_KINDS), name="kind_valid"),
        CheckConstraint(_in("status", DRAFT_STATUSES), name="status_valid"),
        Index(
            "ix_content_drafts_owner_status_created", "owner_id", "status", "created_at"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL")
    )
    # The verified message the draft was shown in (its facts' sources).
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    audience: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    channel: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    body: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default="draft"
    )
    edited: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class BusinessResult(Base):
    """An accepted Strategy & Research result (#141), kept so the Board can
    be asked about it later. ``body`` is the checked result as JSON with
    source ids (sealed). Written by service code only."""

    __tablename__ = "business_results"
    __table_args__ = (
        CheckConstraint(_in("kind", BUSINESS_RESULT_KINDS), name="kind_valid"),
        Index("ix_business_results_task_created", "task_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    task_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    created_at: Mapped[datetime] = _created_at()


PLAN_CONFIRMATION_STATUSES = ("pending", "confirmed", "consumed", "superseded")


class PlanConfirmation(Base):
    """A turn paused before its department ran, because its model-budget
    estimate was above the owner's ask-first amount (ADR 0043 D4).

    The id is what the app's "Go ahead" sends; it is single use and bound
    to this owner, task and turn. ``plan`` keeps the CEO's checked plan
    (department and brief, as JSON), so the confirmed turn runs exactly the
    plan the estimate was made for. A confirmed turn runs inside a budget
    envelope of exactly ``estimate_usd``; ``board_usd`` of it is the
    Board's share when the pass also had an "Ask the board" (the Board then
    waits for the same tap). ``seen_message_id`` is the newest owner
    message the plan saw: any later owner message makes the id
    ``other_turn``. Expiry is checked against database time. Written by
    service code only.

    Statuses: ``pending`` (waiting for the owner), ``confirmed`` (tapped,
    the run hasn't picked it up yet), ``consumed`` (the turn ran) and
    ``superseded`` (a newer turn replaced it). At most one pending or
    confirmed row per task.
    """

    __tablename__ = "plan_confirmations"
    __table_args__ = (
        CheckConstraint(_in("status", PLAN_CONFIRMATION_STATUSES), name="status_valid"),
        CheckConstraint("estimate_usd >= 0", name="estimate_valid"),
        CheckConstraint(
            "board_usd >= 0 AND board_usd <= estimate_usd", name="board_valid"
        ),
        Index(
            "uq_plan_confirmations_one_open",
            "task_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'confirmed')"),
        ),
        Index("ix_plan_confirmations_task_created", "task_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    task_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("task_runs.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    plan: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    estimate_usd: Mapped[Decimal] = mapped_column(USD, nullable=False)
    board_usd: Mapped[Decimal] = mapped_column(
        USD, nullable=False, default=Decimal(0), server_default="0"
    )
    seen_message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


ENGINEERING_KINDS = ("fix", "feature")
ENGINEERING_STATUSES = ("draft", "filed", "discarded")


class EngineeringItem(Base):
    """An Engineering department item (Phase 7, #212): a GitHub issue draft
    and, unless it is owner-only, the ready-to-run Claude Code prompt.

    Stored after L3. ``owner_only`` is decided by code (protected paths,
    CLAUDE.md rule 11): such an item has no prompt. Nothing in slice 1
    files or sends it; ``filed`` is set by service code once the executor
    has filed its signed ``github.issue.create`` approval (slice 2, ADR
    0040). Written by service code only.
    """

    __tablename__ = "engineering_items"
    __table_args__ = (
        CheckConstraint(_in("kind", ENGINEERING_KINDS), name="kind_valid"),
        CheckConstraint(_in("status", ENGINEERING_STATUSES), name="status_valid"),
        CheckConstraint(
            "NOT owner_only OR prompt IS NULL", name="owner_only_has_no_prompt"
        ),
        Index(
            "ix_engineering_items_owner_status_created",
            "owner_id",
            "status",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL")
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    issue_body: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    prompt: Mapped[str | None] = mapped_column(Text)  # sealed; none if owner-only
    owner_only: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Label codes from a fixed set (fix, feature, owner-only-review).
    labels: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default="draft"
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


WEB_PAGE_STATUSES = ("fetched", "failed", "purged")
WEB_PAGE_TYPES = ("html", "text")
# The quarantined reader's pass over a fetched page (slice 3b, ADR 0029).
WEB_READ_STATUSES = ("pending", "read", "refused", "skipped", "failed", "purged")


class WebPage(Base):
    """One page of an executed ``web.fetch`` approval (Phase 5 slice 3, ADR
    0028), written by the executor only. ``text`` is the visible text from
    the #67 converter with links shown as data (#68) and DLP applied, capped;
    hidden text is never stored, only counted in ``flags``. Untrusted: only
    the quarantined web reader reads ``text`` (ADR 0014)."""

    __tablename__ = "web_pages"
    __table_args__ = (
        CheckConstraint(_in("status", WEB_PAGE_STATUSES), name="status_valid"),
        CheckConstraint(
            "content_type IS NULL OR " + _in("content_type", WEB_PAGE_TYPES),
            name="content_type_valid",
        ),
        CheckConstraint("position >= 0 AND position < 5", name="position_range"),
        CheckConstraint(
            "(status = 'fetched') = (text IS NOT NULL)", name="text_iff_fetched"
        ),
        UniqueConstraint("approval_id", "position", name="uq_web_pages_approval_pos"),
        CheckConstraint(
            _in("read_status", WEB_READ_STATUSES), name="read_status_valid"
        ),
        CheckConstraint(
            "(read_status = 'read') = (reading IS NOT NULL)", name="reading_iff_read"
        ),
        Index("ix_web_pages_owner_fetched", "owner_id", "fetched_at"),
        # The reader sweep's query (#299): only unread fetched pages.
        Index(
            "ix_web_pages_unread",
            "approval_id",
            postgresql_where=text("status = 'fetched' AND read_status = 'pending'"),
        ),
        # The retention purge's query (#269).
        Index(
            "ix_web_pages_fetched_at",
            "fetched_at",
            postgresql_where=text("status = 'fetched'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    approval_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("approvals.id", ondelete="CASCADE"),
        nullable=False,
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="SET NULL")
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error: Mapped[str | None] = mapped_column(String(32))
    content_type: Mapped[str | None] = mapped_column(String(8))
    text: Mapped[str | None] = mapped_column(Text)  # sealed
    chars: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    flags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    fetched_at: Mapped[datetime] = _created_at()
    # The reader's checked claims and quotes as JSON (sealed), written by
    # service code after the reader's answer passed every check (ADR 0029).
    # A failed page is ``skipped``; a refused answer keeps nothing.
    read_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    reading: Mapped[str | None] = mapped_column(Text)  # sealed
    # Why the reader never ran (denied, budget, provider), when failed.
    read_error: Mapped[str | None] = mapped_column(String(32))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# Field-level encryption (ADR 0009): these columns hold sealed tokens in the
# database and plain text on loaded objects.
EMERGENCY_CALL_STATUSES = ("queued", "calling", "placed", "refused", "failed")


class EmergencyNumber(Base):
    """The owner's own phone number for emergency calls (Phase 8, ADR 0038).
    Sealed; ``number_hash`` is the keyed name hash, so the standing approval
    can name the number without holding it. Only a verified, unrevoked
    number can be called."""

    __tablename__ = "emergency_numbers"
    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    number: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    number_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EmergencyCode(Base):
    """A verification code spoken by a call. Only its keyed hash is kept (it
    is an OTP: rule 9); a few tries, a short life, used once."""

    __tablename__ = "emergency_codes"
    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    number_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("emergency_numbers.id", ondelete="CASCADE"),
        nullable=False,
    )
    code_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    tries: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EmergencyCall(Base):
    """One emergency call (ADR 0038): queued by the escalation job for one
    Guardian finding, placed (or refused) by the executor under the standing
    approval. Ids and codes only."""

    __tablename__ = "emergency_calls"
    __table_args__ = (
        CheckConstraint(_in("status", EMERGENCY_CALL_STATUSES), name="status_valid"),
        Index("ix_emergency_calls_owner_created", "owner_id", "created_at"),
        Index(
            "uq_emergency_calls_owner_finding",
            "owner_id",
            "finding_seq",
            unique=True,
            postgresql_where=text("finding_seq IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    approval_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("approvals.id", ondelete="CASCADE"),
        nullable=False,
    )
    number_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("emergency_numbers.id", ondelete="CASCADE"),
        nullable=False,
    )
    finding_seq: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="queued", server_default="queued"
    )
    reason: Mapped[str | None] = mapped_column(String(64))
    provider_ref: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created_at()
    # When the executor cleared it to dial: caps and the sweep count from here.
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    placed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FederationIdentity(Base):
    """A user's federation identity (Phase 10, ADR 0034 decision 1): an
    Ed25519 signing key and an X25519 encryption key. The private parts are
    sealed (base64 of the raw 32 bytes); the public parts and the
    fingerprint are not secret. One per owner."""

    __tablename__ = "federation_identities"

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    signing_private: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    encryption_private: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    signing_public: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    encryption_public: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(48), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    # A rotation in progress (#302): the new keys, sealed, stored before any
    # peer is told, so a crash can't lose them after peers switched.
    next_signing_private: Mapped[str | None] = mapped_column(Text)  # sealed
    next_encryption_private: Mapped[str | None] = mapped_column(Text)  # sealed


class FederationSeenMessage(Base):
    """A message id already accepted from a peer (ADR 0034 decision 2),
    kept until ``expires_at`` (its ``sent_at`` plus 12 minutes) so a replay
    inside the time window is refused, across restarts too. Random ids
    only."""

    __tablename__ = "federation_seen_messages"
    __table_args__ = (
        UniqueConstraint("owner_id", "sender", "msg_id", name="uq_federation_seen"),
        Index("ix_federation_seen_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    sender: Mapped[str] = mapped_column(String(32), nullable=False)
    msg_id: Mapped[str] = mapped_column(String(32), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


FEDERATION_LEVELS = ("friend", "partner")
FEDERATION_PEER_STATUSES = ("pending", "active")


class FederationPeer(Base):
    """A paired assistant (Phase 10 slice 2, ADR 0034). Rows come from
    pairing (slice 3); until then only from the test seed.

    ``my_handle`` is the handle this user is known by in this pairing (the
    ``to`` of the peer's envelopes), random and globally unique, so the inbox
    finds the addressed user from it alone. ``their_handle`` is the peer's
    (``from``). The peer's origin and chosen name are sealed: they name
    someone else's machine. Unpairing deletes the row and, by cascade, every
    message from it (D10)."""

    __tablename__ = "federation_peers"
    __table_args__ = (
        CheckConstraint(_in("level", FEDERATION_LEVELS), name="level_valid"),
        CheckConstraint(
            "role IS NULL OR role IN ('inviter', 'redeemer')", name="role_valid"
        ),
        CheckConstraint(_in("status", FEDERATION_PEER_STATUSES), name="status_valid"),
        UniqueConstraint("owner_id", "their_handle", name="uq_federation_peer_theirs"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    my_handle: Mapped[str] = mapped_column(String(26), nullable=False, unique=True)
    their_handle: Mapped[str] = mapped_column(String(26), nullable=False)
    origin: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    display_name: Mapped[str | None] = mapped_column(Text)  # sealed
    signing_public: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    encryption_public: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(48), nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False, default="friend")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_at: Mapped[datetime] = _created_at()
    # --- pairing (slice 3, ADR 0034 decision 4) ---
    # Which side this owner is on while pending: never inferred.
    role: Mapped[str | None] = mapped_column(String(16))  # inviter or redeemer
    # Inviter side: the invite this pending pairing came from.
    invite_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("federation_invites.id", ondelete="SET NULL")
    )
    n_a: Mapped[bytes | None] = mapped_column(LargeBinary)  # the inviter's nonce
    b_commit: Mapped[bytes | None] = mapped_column(LargeBinary)  # H(nB)
    n_b: Mapped[bytes | None] = mapped_column(LargeBinary)  # revealed nB
    # Redeemer side: the 6-digit number its owner reads to the inviter.
    verification_number: Mapped[str | None] = mapped_column(String(6))
    # Inviter side: wrong numbers typed (3 end the pairing).
    number_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # A pending pairing ends at this time if not confirmed.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # --- rotation (#302) ---
    # The time of the last hand-over accepted from this peer: a hand-over
    # that isn't newer is refused.
    handover_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


FEDERATION_INVITE_STATUSES = ("open", "used", "ended")


class FederationInvite(Base):
    """A one-time pairing invite (Phase 10 slice 3, ADR 0034 decision 4).

    The lookup part is stored hashed. The secret is a key, not only a
    password: the inviter needs it to check each pairing request's HMAC and
    to compute the verification number. So what is stored is the key derived
    from it, sealed (ADR 0009), never the secret in plain. Ten minutes, used
    once, five wrong tries."""

    __tablename__ = "federation_invites"
    __table_args__ = (
        CheckConstraint(_in("status", FEDERATION_INVITE_STATUSES), name="status_valid"),
        # end() clears the key and sets "ended" together; this holds every
        # other write to it too (#498).
        CheckConstraint(
            "(status = 'ended') = (key IS NULL)", name="key_matches_status"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    lookup_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, unique=True)
    # Sealed, base64. Cleared the moment the invite ends or its pairing is
    # accepted (review of #352), not left for the sweep.
    key: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    def end(self) -> None:
        """End the invite and drop its sealed key: nothing more is checked
        or derived with it."""
        self.status = "ended"
        self.key = None


class FederationRevokedKey(Base):
    """Keys a peer rotated away from (#302): an envelope signed by one is
    refused, and a hand-over can't rotate back to one. Public keys only."""

    __tablename__ = "federation_revoked_keys"

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    peer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("federation_peers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    signing_public: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    encryption_public: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    revoked_at: Mapped[datetime] = _created_at()


# Where a message stands with the quarantined reader (slice 4b): only
# ``message`` kinds are read; other kinds are ``skipped`` when stored.
PEER_READ_STATUSES = ("pending", "read", "refused", "skipped")


class PeerMessage(Base):
    """A message received from a paired assistant: untrusted (rule 7). The
    payload is sealed; only code-derived fields are plain. Its source ref is
    ``peer_message:<id>``, which the verification desk treats as untrusted
    (not in ``TRUSTED_KINDS``).

    The quarantined reader (slice 4b, ADR 0014) reads ``message`` kinds
    once; ``reading`` holds its checked closed fields as JSON (sealed)."""

    __tablename__ = "peer_messages"
    __table_args__ = (
        UniqueConstraint("owner_id", "peer_id", "msg_id", name="uq_peer_message"),
        Index("ix_peer_messages_owner_received", "owner_id", "received_at"),
        CheckConstraint(
            _in("read_status", PEER_READ_STATUSES), name="read_status_valid"
        ),
        CheckConstraint(
            "(read_status = 'read') = (reading IS NOT NULL)", name="reading_iff_read"
        ),
        # The reader's query: only unread messages.
        Index(
            "ix_peer_messages_unread",
            "owner_id",
            postgresql_where=text("read_status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    peer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("federation_peers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    msg_id: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = _created_at()
    body: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    word_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    read_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    # Closed fields only (kind, topic, needs_reply, times), written by
    # service code after the reader's answer passed every check.
    reading: Mapped[str | None] = mapped_column(Text)  # sealed
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Model calls spent on this message, and when the last one was made: the
    # daily cap counts tries, and a message is refused after a few.
    read_tries: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    tried_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


FREEBUSY_ANSWER_STATUSES = ("queued", "sending", "sent", "refused", "failed")


class FreeBusyAnswer(Base):
    """One answer to a peer's free/busy query (Phase 10 slice 4c, D7):
    queued by the inbox for the query, sent (or refused) by the executor
    under the owner's standing approval for that peer. Ids and codes only:
    the blocks sent are not kept. The daily cap counts these."""

    __tablename__ = "freebusy_answers"
    __table_args__ = (
        CheckConstraint(_in("status", FREEBUSY_ANSWER_STATUSES), name="status_valid"),
        UniqueConstraint("query_id", name="uq_freebusy_answers_query"),
        # The sweeper's query (answers stuck in ``sending``).
        Index("ix_freebusy_answers_status_started", "status", "started_at"),
        Index(
            "ix_freebusy_answers_owner_peer_created",
            "owner_id",
            "peer_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    peer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("federation_peers.id", ondelete="CASCADE"),
        nullable=False,
    )
    # The query it answers (a ``freebusy_query`` peer message).
    query_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("peer_messages.id", ondelete="CASCADE"),
        nullable=False,
    )
    # The standing approval it ran under, once the executor found one.
    approval_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("approvals.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="queued", server_default="queued"
    )
    reason: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created_at()
    # When the executor cleared it to send: the cap and the sweep count from here.
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


MEETING_ROLES = ("sent", "received")
MEETING_STATUSES = (
    "open",
    "answering",
    "accepted",
    "declined",
    "cancelled",
    "holding",
    "held",
    "failed",
)


class FederationMeeting(Base):
    """A meeting request between paired assistants (Phase 10 slice 4d, D8).

    ``sent``: this owner asked; created when the request is proposed. The
    signed request covers the send and, if the peer's owner accepts, the
    hold on this owner's own Jarvis calendar (``open`` -> ``accepted`` ->
    ``holding`` -> ``held`` or ``failed``; or ``declined``).
    ``received``: a peer asked; created by the inbox. Only this owner's
    signed accept adds a hold here and replies (``open`` -> ``answering`` ->
    ``held``); a signed decline replies (``declined``). A sent request can
    be cancelled before an answer (``cancelled``). Times and codes only:
    the times came from the request, and the hold's title is fixed by code
    (nothing the peer chose, not even its name)."""

    __tablename__ = "federation_meetings"
    __table_args__ = (
        CheckConstraint(_in("role", MEETING_ROLES), name="role_valid"),
        CheckConstraint(_in("status", MEETING_STATUSES), name="status_valid"),
        CheckConstraint("ends_at > starts_at", name="ends_after_start"),
        UniqueConstraint("owner_id", "peer_id", "msg_id", name="uq_federation_meeting"),
        Index(
            "ix_federation_meetings_owner_peer_created",
            "owner_id",
            "peer_id",
            "created_at",
        ),
        # The sweeper's query (holds stuck in ``holding``).
        Index("ix_federation_meetings_status_started", "status", "started_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    # Unpairing deletes the peer's meetings with it (D10).
    peer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("federation_peers.id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default="open"
    )
    reason: Mapped[str | None] = mapped_column(String(64))
    # The request's envelope id: the requester's approval id (hex). The
    # reply carries the same id, so it can only match this request.
    msg_id: Mapped[str] = mapped_column(String(32), nullable=False)
    # Sent: the owner's signed request.
    request_approval_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("approvals.id", ondelete="SET NULL")
    )
    # Received: the request as it arrived (``peer_message:<id>``).
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("peer_messages.id", ondelete="CASCADE")
    )
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the executor started the hold: the sweep counts from here.
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The Google event id of the hold (derived from this row's id).
    event_ref: Mapped[str | None] = mapped_column(String(128))


# Shared lists with a Partner peer (Phase 10 slice 4e, D5).
SHARED_LIST_ORIGINS = ("mine", "theirs")
LIST_CHANGE_STATUSES = ("open", "applying", "applied", "declined", "failed")


class SharedList(Base):
    """A list this owner shares with a Partner peer (Phase 10 slice 4e, D5).

    Each side keeps its own copy under the same ``list_id`` (24 letters,
    made by the side that created it: ``mine`` or ``theirs``). This owner's
    copy changes only by a signed approval: this owner's own change (sent to
    the peer, then applied here) or this owner's signed apply of a change the
    peer sent. The name is sealed; when ``theirs``, it is the peer's text."""

    __tablename__ = "shared_lists"
    __table_args__ = (
        CheckConstraint(_in("origin", SHARED_LIST_ORIGINS), name="origin_valid"),
        UniqueConstraint("owner_id", "peer_id", "list_id", name="uq_shared_list"),
        Index("ix_shared_lists_peer_id", "peer_id"),  # the unpair cascade
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    # Unpairing deletes the peer's lists with it (D10).
    peer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("federation_peers.id", ondelete="CASCADE"),
        nullable=False,
    )
    list_id: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    origin: Mapped[str] = mapped_column(String(8), nullable=False)
    created_at: Mapped[datetime] = _created_at()


class SharedListItem(Base):
    """One line of a shared list. ``source_ref`` says which signed approval
    added it (``approval:<id>``) and, for a peer's line, the change it came
    in (``peer_message:<id>``, untrusted). The text is sealed."""

    __tablename__ = "shared_list_items"
    __table_args__ = (
        UniqueConstraint("list_row_id", "item_id", name="uq_shared_list_item"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    list_row_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("shared_lists.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    item_id: Mapped[str] = mapped_column(String(32), nullable=False)
    # Where the line sits: lines keep the order they were added in.
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    done: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    source_ref: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = _created_at()


class SharedListChange(Base):
    """A change to a shared list that the peer sent (Phase 10 slice 4e). It
    changes nothing by itself: the owner applies it with a signed approval
    (``open`` -> ``applying`` -> ``applied``) or declines it (``declined``).
    The change itself is the sealed ``peer_messages`` row it came in."""

    __tablename__ = "shared_list_changes"
    __table_args__ = (
        CheckConstraint(_in("status", LIST_CHANGE_STATUSES), name="status_valid"),
        Index(
            "ix_shared_list_changes_owner_peer_created",
            "owner_id",
            "peer_id",
            "created_at",
        ),
        Index("ix_shared_list_changes_peer_id", "peer_id"),
        Index("ix_shared_list_changes_apply_approval_id", "apply_approval_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    peer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("federation_peers.id", ondelete="CASCADE"),
        nullable=False,
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("peer_messages.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    list_id: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default="open"
    )
    reason: Mapped[str | None] = mapped_column(String(64))
    # The owner's signed apply, once proposed.
    apply_approval_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("approvals.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Once applied: how many of its lines didn't match this owner's copy.
    skipped: Mapped[int | None] = mapped_column(Integer)


# --- memory (Phase 13, ADR 0046) ---------------------------------------------

MEMORY_KINDS = (
    "fact",
    "preference",
    "goal",
    "idea",
    "decision",
    "thinking",
    "routine",
    "skill",
    "constraint",
    "profile_note",
)
MEMORY_STATUSES = ("active", "suggested", "superseded")
MEMORY_TRUST = ("owner_said", "owner_confirmed", "owner_edited", "derived")
MEMORY_SENSITIVITY = ("normal", "personal", "sensitive")
MEMORY_TOPICS = ("general", "work", "health", "relationships", "finances")
MEMORY_ENTITY_KINDS = (
    "person",
    "project",
    "business",
    "organisation",
    "place",
    "topic",
    "idea",
)
MEMORY_RELS = (
    "about",
    "involves",
    "part_of",
    "decided_in",
    "because_of",
    "supersedes",
    "idea_for",
    "blocks",
    "related_to",
)
MEMORY_EVENTS = ("created", "superseded", "edited", "accepted", "recalled")
MEMORY_ACTORS = ("owner", "extractor", "consolidator")
MEMORY_DIGESTS = ("evening", "off")


def _same_owner(source: str, column: str, table: str) -> ForeignKeyConstraint:
    """A key from ``source.column`` to ``table`` by (owner_id, id): it can
    only point at a row of the same owner (#401). Deletes cascade."""
    return ForeignKeyConstraint(
        ["owner_id", column],
        [f"{table}.owner_id", f"{table}.id"],
        name=f"fk_{source}_{column}_same_owner",
        ondelete="CASCADE",
    )


class MemoryItem(Base):
    """One remembered statement (Phase 13, ADR 0046).

    Written only through :mod:`jarvis_core.memory.store`, after the write
    gate (:mod:`jarvis_core.memory.gate`). Never changed in place: a change
    is a new row that supersedes this one (``supersedes_id``), so history
    answers "what did I think before". ``valid_from``/``valid_to`` are world
    time (when it was true); ``recorded_at``/``retired_at`` are when Jarvis
    learned it and when it stopped counting. Forgetting deletes the row and
    its whole supersedes chain. ``source_refs`` are the owner's messages or
    captures it came from (rule 6), or for an accepted suggestion the
    original untrusted ref; ``user:<id>`` when the owner typed it in.
    """

    __tablename__ = "memory_items"
    __table_args__ = (
        CheckConstraint(_in("kind", MEMORY_KINDS), name="kind_valid"),
        CheckConstraint(_in("status", MEMORY_STATUSES), name="status_valid"),
        CheckConstraint(_in("trust", MEMORY_TRUST), name="trust_valid"),
        CheckConstraint(
            _in("sensitivity", MEMORY_SENSITIVITY), name="sensitivity_valid"
        ),
        CheckConstraint(_in("topic", MEMORY_TOPICS), name="topic_valid"),
        CheckConstraint("importance BETWEEN 1 AND 5", name="importance_valid"),
        CheckConstraint(
            "valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from",
            name="valid_range",
        ),
        # Defence in depth behind the write gate: owner trust only from the
        # owner's own words (typed in, chat messages, captures), and an
        # inferred or quoted memory is never active until the owner accepts.
        CheckConstraint(
            "trust NOT IN ('owner_said', 'owner_edited') OR ("
            "jsonb_typeof(source_refs) = 'array' "
            "AND jsonb_array_length(source_refs) > 0 "
            "AND NOT jsonb_path_exists(source_refs, "
            '\'$[*] ? (@.type() != "string" || !(@ like_regex '
            '"^(user|message|capture):[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-'
            "[0-9a-f]{4}-[0-9a-f]{12}$\"))'))",
            name="owner_trust_sources",
        ),
        CheckConstraint(
            "trust <> 'derived' OR status <> 'active'", name="derived_not_active"
        ),
        UniqueConstraint("owner_id", "id", name="uq_memory_items_owner_id_id"),
        ForeignKeyConstraint(
            ["owner_id", "supersedes_id"],
            ["memory_items.owner_id", "memory_items.id"],
            name="fk_memory_items_supersedes_same_owner",
        ),
        Index("ix_memory_items_owner_status_kind", "owner_id", "status", "kind"),
        Index("ix_memory_items_owner_id_supersedes_id", "owner_id", "supersedes_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    why: Mapped[str | None] = mapped_column(Text)  # sealed
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    trust: Mapped[str] = mapped_column(String(16), nullable=False)
    importance: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default="3"
    )
    sensitivity: Mapped[str] = mapped_column(
        String(16), nullable=False, default="normal", server_default="normal"
    )
    topic: Mapped[str] = mapped_column(
        String(16), nullable=False, default="general", server_default="general"
    )
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    recorded_at: Mapped[datetime] = _created_at()
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    source_refs: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    last_recalled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recall_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class MemoryEntity(Base):
    """A person, project, place or topic memories link to (Phase 13).

    People stay in ``people``: a ``person`` entity just links that card
    into the memory graph. Names are sealed and matched by keyed hash
    (ADR 0009 decision 4), one entity per kind and name per owner."""

    __tablename__ = "memory_entities"
    __table_args__ = (
        CheckConstraint(_in("kind", MEMORY_ENTITY_KINDS), name="kind_valid"),
        UniqueConstraint("owner_id", "id", name="uq_memory_entities_owner_id_id"),
        UniqueConstraint(
            "owner_id", "kind", "name_hash", name="uq_memory_entities_owner_kind_name"
        ),
        _same_owner("memory_entities", "person_id", "people"),
        Index("ix_memory_entities_owner_id_person_id", "owner_id", "person_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    name_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    aliases: Mapped[str | None] = mapped_column(Text)  # sealed, one per line
    person_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _created_at()


# The columns a link end may use; each end uses exactly one.
LINK_ENDS = {
    "from": ("from_item_id", "from_entity_id"),
    "to": ("to_item_id", "to_entity_id", "to_decision_id", "to_commitment_id"),
}


def _one_of(columns: tuple[str, ...]) -> str:
    """SQL: exactly one of ``columns`` is set."""
    terms = (f"(CASE WHEN {c} IS NULL THEN 0 ELSE 1 END)" for c in columns)
    return " + ".join(terms) + " = 1"


class MemoryLink(Base):
    """A typed edge in the memory graph (Phase 13). Each end is exactly one
    real, same-owner key, so a delete cascades and no link can point at
    another owner's row. Later slices add project and episode ends."""

    __tablename__ = "memory_links"
    __table_args__ = (
        CheckConstraint(_in("rel", MEMORY_RELS), name="rel_valid"),
        CheckConstraint(_one_of(LINK_ENDS["from"]), name="one_from"),
        CheckConstraint(_one_of(LINK_ENDS["to"]), name="one_to"),
        _same_owner("memory_links", "from_item_id", "memory_items"),
        _same_owner("memory_links", "from_entity_id", "memory_entities"),
        _same_owner("memory_links", "to_item_id", "memory_items"),
        _same_owner("memory_links", "to_entity_id", "memory_entities"),
        _same_owner("memory_links", "to_decision_id", "decisions"),
        _same_owner("memory_links", "to_commitment_id", "commitments"),
        Index("ix_memory_links_owner_id_from_item_id", "owner_id", "from_item_id"),
        Index("ix_memory_links_owner_id_from_entity_id", "owner_id", "from_entity_id"),
        Index("ix_memory_links_owner_id_to_item_id", "owner_id", "to_item_id"),
        Index("ix_memory_links_owner_id_to_entity_id", "owner_id", "to_entity_id"),
        Index("ix_memory_links_owner_id_to_decision_id", "owner_id", "to_decision_id"),
        Index(
            "ix_memory_links_owner_id_to_commitment_id", "owner_id", "to_commitment_id"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    rel: Mapped[str] = mapped_column(String(16), nullable=False)
    from_item_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    from_entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    to_item_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    to_entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    to_decision_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    to_commitment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    source_ref: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = _created_at()


class MemoryTerm(Base):
    """One keyed hash of a word in a memory (a blind keyword index, ADR
    0046): keyword search over sealed text without the text in the
    database. Leaks how often a hashed word appears, not the word."""

    __tablename__ = "memory_terms"
    __table_args__ = (
        _same_owner("memory_terms", "item_id", "memory_items"),
        UniqueConstraint("item_id", "term_hash", name="uq_memory_terms_item_term"),
        Index("ix_memory_terms_owner_term", "owner_id", "term_hash"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    term_hash: Mapped[str] = mapped_column(String(80), nullable=False)


class MemoryVector(Base):
    """A memory's embedding under one model (Phase 13 slice 13.1b, ADR 0046,
    D2 option (a)). The vector is float32, little-endian, base64, *sealed*
    like any memory text: a database dump holds no vectors (which can be
    turned back into close approximations of the text). Search decrypts
    one owner's vectors into a per-process cache
    (:mod:`jarvis_core.memory.vectors`). Goes with its memory when that is
    forgotten. One row per memory and model; a new model means re-embedding."""

    __tablename__ = "memory_vectors"
    __table_args__ = (
        _same_owner("memory_vectors", "item_id", "memory_items"),
        UniqueConstraint("item_id", "model", name="uq_memory_vectors_item_model"),
        Index("ix_memory_vectors_owner_model", "owner_id", "model"),
        CheckConstraint("dims BETWEEN 8 AND 4096", name="dims_valid"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    model: Mapped[str] = mapped_column(String(96), nullable=False)
    dims: Mapped[int] = mapped_column(Integer, nullable=False)
    vector: Mapped[str] = mapped_column(Text, nullable=False)  # sealed
    created_at: Mapped[datetime] = _created_at()


class MemorySettings(Base):
    """The owner's memory switches (Phase 13). ``enabled`` is off by
    default: Jarvis learns nothing until the owner switches memory on.
    ``generation`` counts every change to the owner's memories and vectors
    and ``vector_token`` is replaced by a random one with it; a vector cache
    whose pair differs reloads before it answers."""

    __tablename__ = "memory_settings"
    __table_args__ = (
        CheckConstraint(_in("digest", MEMORY_DIGESTS), name="digest_valid"),
    )

    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    auto_save: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    topics_off: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    digest: Mapped[str] = mapped_column(
        String(8), nullable=False, default="evening", server_default="evening"
    )
    generation: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    vector_token: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    # When memory was last switched on: only messages from then on are
    # extracted (Phase 13.2a, #662).
    enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class MemoryCursor(Base):
    """How far the memory extractor has read one chat thread (Phase 13.2a,
    #662): the last owner message read (time and id; ``thread`` is
    ``main`` or the task id) and, while a run holds the thread,
    ``busy_until``. Ids and times only."""

    __tablename__ = "memory_cursors"

    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    thread: Mapped[str] = mapped_column(String(40), primary_key=True)
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_message_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    busy_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class MemoryEvent(Base):
    """A memory's own history for the Memory screen ("learned 3 Dec, changed
    9 Dec"): codes only. Goes with the memory when it is forgotten; the
    tamper-evident record stays the audit log."""

    __tablename__ = "memory_events"
    __table_args__ = (
        CheckConstraint(_in("event", MEMORY_EVENTS), name="event_valid"),
        CheckConstraint(_in("actor", MEMORY_ACTORS), name="actor_valid"),
        _same_owner("memory_events", "item_id", "memory_items"),
        Index("ix_memory_events_owner_id_item_id", "owner_id", "item_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    owner_id: Mapped[uuid.UUID] = _owner_fk()
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    event: Mapped[str] = mapped_column(String(16), nullable=False)
    actor: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = _created_at()


sealed.register(Task, "title", "scope", "scope_people")
sealed.register(
    FederationIdentity,
    "signing_private",
    "encryption_private",
    "next_signing_private",
    "next_encryption_private",
)
sealed.register(FederationPeer, "origin", "display_name")
sealed.register(PeerMessage, "body", "reading")
sealed.register(SharedList, "name")
sealed.register(SharedListItem, "text")
sealed.register(FederationInvite, "key")
sealed.register(EmergencyNumber, "number")
sealed.register(Approval, "target", "summary", "payload")
sealed.register(User, "display_name")
sealed.register(Device, "name")
sealed.register(DeviceLink, "device_name")
sealed.register(AuthChallenge, "payload")
sealed.register(HeldItem, "item")
sealed.register(Decision, "title", "reasoning")
sealed.register(CalendarEvent, "title", "location")
sealed.register(Message, "body")
sealed.register(Capture, "body")
sealed.register(EngineeringItem, "title", "issue_body", "prompt")
sealed.register(ContentDraft, "title", "audience", "channel", "body")
sealed.register(BusinessResult, "body")
sealed.register(PlanConfirmation, "plan")
sealed.register(WebPage, "url", "text", "reading")
sealed.register(Commitment, "who", "what")
sealed.register(Person, "name")
sealed.register(PersonFact, "text")
sealed.register(MemoryItem, "text", "why")
sealed.register(MemoryEntity, "name", "aliases")
sealed.register(MemoryVector, "vector")
sealed.register(GoogleConnection, "account_email", "refresh_token", "access_token")
sealed.register(OAuthState, "verifier")
sealed.register(
    EmailMessage, "sender", "sender_domain", "subject", "body", "message_id"
)
