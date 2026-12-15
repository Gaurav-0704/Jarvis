"""The memory write gate (Phase 13, ADR 0046). Every memory write passes it.

The rule it enforces (CLAUDE.md rules 6, 7 and 9): only the owner's own
words become memory. In code, not in a prompt:

- The owner, typing in the Memory screen, writes ``active`` memory with the
  source ``user:<owner id>``.
- The extractor and consolidator write only when memory is switched on,
  only outside the topics the owner switched off, and only from sources
  they cite: the owner's own chat messages (``message:``, role ``user``,
  not in an off-the-record task) and captures (``capture:``).
- A message flagged ``pasted``, or a message or capture that carries a
  pasted email (headers, quote lines, a forward marker), an
  untrusted source (``email:``, ``email_item:``, ``web:``,
  ``peer_message:``) and anything ``derived`` (inferred, not said) is at
  most a ``suggested`` memory with trust ``derived``; only the owner's
  accept makes it count (trust ``owner_confirmed``).
- An assistant or system message is never a source.
- DLP runs before anything is stored: card and account numbers, ids,
  passwords and one-time codes never reach a memory, its words or later
  prompts. A memory that is nothing but redacted secrets is refused.

Refusals raise :class:`Refused` with a code; nothing is written.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from jarvis_agents.abilities import owner_gave
from jarvis_core.db.models import (
    MEMORY_KINDS,
    MEMORY_SENSITIVITY,
    MEMORY_TOPICS,
    Capture,
    EmailItem,
    EmailMessage,
    MemorySettings,
    Message,
    PeerMessage,
    Task,
    WebPage,
)
from jarvis_core.memory import terms
from jarvis_guardian.dlp import redact

Actor = Literal["owner", "extractor", "consolidator"]

MAX_TEXT = 300
MAX_WHY = 500
MAX_SOURCES = 10
OWNER_SOURCES = ("message", "capture")
UNTRUSTED_MODELS: dict[str, type[EmailMessage | EmailItem | WebPage | PeerMessage]] = {
    "email": EmailMessage,
    "email_item": EmailItem,
    "web": WebPage,
    "peer_message": PeerMessage,
}
_MARKER = re.compile(r"\[REDACTED(?::[A-Z_]+)?\]")


class Refused(Exception):  # noqa: N818  (a refusal, not an error)
    """The gate refused a write. ``code`` says why (no text)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Proposed:
    """A memory someone wants to write."""

    kind: str
    text: str
    why: str | None = None
    sources: tuple[str, ...] = ()
    importance: int = 3
    sensitivity: str = "normal"
    topic: str = "general"
    valid_from: date | None = None
    valid_to: date | None = None
    # Inferred from a pattern, not said (the consolidator's reflections).
    derived: bool = False


@dataclass(frozen=True)
class Admitted:
    """What the gate lets through: cleaned text, sources, status and trust."""

    kind: str
    text: str
    why: str | None
    sources: tuple[str, ...]
    status: str
    trust: str
    importance: int
    sensitivity: str
    topic: str
    valid_from: date | None
    valid_to: date | None
    redacted: bool


def settings_for(db: Session, owner_id: uuid.UUID) -> MemorySettings:
    """The owner's memory settings; the defaults (memory off) if never set."""
    row = db.get(MemorySettings, owner_id)
    return (
        row
        if row is not None
        else MemorySettings(
            owner_id=owner_id,
            enabled=False,
            auto_save=True,
            topics_off=[],
            digest="evening",
        )
    )


def _clean(value: str, limit: int, code: str) -> tuple[str, bool]:
    text = " ".join(value.split())
    if not text:
        raise Refused(f"{code}_empty")
    if len(text) > limit:
        raise Refused(f"{code}_too_long")
    result = redact(text)
    if not terms.words(_MARKER.sub(" ", result.text)):
        raise Refused("only_secrets")
    return result.text, result.redacted


def _check_fields(p: Proposed) -> None:
    if p.kind not in MEMORY_KINDS:
        raise Refused("kind")
    if p.sensitivity not in MEMORY_SENSITIVITY:
        raise Refused("sensitivity")
    if p.topic not in MEMORY_TOPICS:
        raise Refused("topic")
    if not 1 <= p.importance <= 5:
        raise Refused("importance")
    if p.valid_from and p.valid_to and p.valid_to < p.valid_from:
        raise Refused("valid_range")


def _parse(ref: str) -> tuple[str, uuid.UUID]:
    kind, _, raw = ref.partition(":")
    try:
        return kind, uuid.UUID(raw)
    except ValueError:
        raise Refused("source_ref") from None


def _off_record(db: Session, task_id: uuid.UUID | None) -> bool:
    if task_id is None:
        return False
    return bool(db.scalar(select(Task.off_the_record).where(Task.id == task_id)))


def looks_pasted(text: str) -> bool:
    """True when the owner's message carries a pasted email (headers, a
    quote line, a forward marker), the same detector the reply check uses
    (:func:`jarvis_agents.abilities.owner_gave`). Words in it are someone
    else's, so a memory citing it is at most a suggestion (rule 7). A link
    alone does not count: the owner often shares their own."""
    return "email" in owner_gave((text,))


def _source(db: Session, owner_id: uuid.UUID, ref: str) -> bool:
    """Check one cited source. Returns True if it is the owner's own words,
    False if it is quoted or untrusted (so at most a suggestion)."""
    kind, rid = _parse(ref)
    if kind == "message":
        msg = db.get(Message, rid)
        if msg is None or msg.owner_id != owner_id:
            raise Refused("unknown_source")
        if msg.role != "user":
            raise Refused("not_owner_words")
        if _off_record(db, msg.task_id):
            raise Refused("off_the_record")
        return not (msg.pasted or looks_pasted(msg.body))
    if kind == "capture":
        cap = db.get(Capture, rid)
        if cap is None or cap.owner_id != owner_id:
            raise Refused("unknown_source")
        if _off_record(db, cap.task_id):
            raise Refused("off_the_record")
        return not looks_pasted(cap.body)
    model = UNTRUSTED_MODELS.get(kind)
    if model is None:
        raise Refused("source_kind")
    owner = db.scalar(select(model.owner_id).where(model.id == rid))
    if owner != owner_id:
        raise Refused("unknown_source")
    return False


def admit(
    db: Session,
    owner_id: uuid.UUID,
    proposed: Proposed,
    actor: Actor,
    *,
    edited: bool = False,
) -> Admitted:
    """Check ``proposed`` and return what may be stored, or raise
    :class:`Refused`. ``edited``: the owner is changing an existing memory."""
    _check_fields(proposed)
    text, red_text = _clean(proposed.text, MAX_TEXT, "text")
    why, red_why = (None, False)
    if proposed.why is not None and proposed.why.strip():
        why, red_why = _clean(proposed.why, MAX_WHY, "why")
    if actor == "owner":
        if proposed.sources or proposed.derived:
            raise Refused("owner_sources")
        sources: tuple[str, ...] = (f"user:{owner_id}",)
        status = "active"
        trust = "owner_edited" if edited else "owner_said"
    else:
        settings = settings_for(db, owner_id)
        if not settings.enabled:
            raise Refused("memory_off")
        if proposed.topic in settings.topics_off:
            raise Refused("topic_off")
        refs = tuple(dict.fromkeys(proposed.sources))
        if not refs:
            raise Refused("no_source")
        if len(refs) > MAX_SOURCES:
            raise Refused("too_many_sources")
        owner_words = [_source(db, owner_id, r) for r in refs]
        quoted = proposed.derived or not all(owner_words)
        trust = "derived" if quoted else "owner_said"
        status = "active" if not quoted and settings.auto_save else "suggested"
        sources = refs
    return Admitted(
        kind=proposed.kind,
        text=text,
        why=why,
        sources=sources,
        status=status,
        trust=trust,
        importance=proposed.importance,
        sensitivity=proposed.sensitivity,
        topic=proposed.topic,
        valid_from=proposed.valid_from,
        valid_to=proposed.valid_to,
        redacted=red_text or red_why,
    )
