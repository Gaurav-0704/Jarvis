"""The memory store (Phase 13, ADR 0046): the only code that writes memory.

Every write goes through the gate (:mod:`jarvis_core.memory.gate`) and is
audited by code with ids and codes only (rule 5); memory text never enters
the audit log, logs or traces. A memory is never changed in place: an edit
or a change of mind is a new row that supersedes the old one, which keeps
its dates (``valid_to``, ``retired_at``) so history still answers "what did
I think before". Forgetting deletes the memory and every version in its
chain, their keyword hashes, vectors, links and events, and issues a
deletion receipt.

Keyword search uses the blind index: keyed hashes of the words
(:func:`jarvis_core.db.sealed.term_hash`), so no plain text is searched or
stored.
"""

from __future__ import annotations

import io
import uuid
import zipfile
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.db import sealed
from jarvis_core.db.models import (
    MEMORY_KINDS,
    AuditLogEntry,
    DeletionReceipt,
    MemoryEntity,
    MemoryEvent,
    MemoryItem,
    MemoryLink,
    MemoryTerm,
    MemoryVector,
    Message,
)
from jarvis_core.memory import gate, terms, vectors
from jarvis_guardian.dlp import Ref

LIVE = ("active", "suggested")
SEARCH_LIMIT = 50


class NotFoundError(LookupError):
    """No such memory for this owner."""


class StateError(ValueError):
    """The memory isn't in a state that allows this (``code`` says which)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _now() -> datetime:
    return datetime.now(UTC)


def _get(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> MemoryItem:
    row = db.scalar(
        select(MemoryItem)
        .where(MemoryItem.id == item_id, MemoryItem.owner_id == owner_id)
        .with_for_update()
    )
    if row is None:
        raise NotFoundError(str(item_id))
    return row


def _index(db: Session, item: MemoryItem) -> None:
    """(Re)write the item's keyword hashes from its text and reason."""
    db.execute(delete(MemoryTerm).where(MemoryTerm.item_id == item.id))
    words = terms.words(f"{item.text} {item.why or ''}")
    hashes = dict.fromkeys(sealed.term_hash(item.owner_id, w) for w in words)
    db.add_all(
        MemoryTerm(owner_id=item.owner_id, item_id=item.id, term_hash=h) for h in hashes
    )


def _event(db: Session, item: MemoryItem, event: str, actor: gate.Actor) -> None:
    db.add(
        MemoryEvent(owner_id=item.owner_id, item_id=item.id, event=event, actor=actor)
    )


def _audit(
    db: Session,
    owner_id: uuid.UUID,
    who: str,
    action: str,
    item_id: uuid.UUID,
    details: dict[str, object] | None = None,
) -> AuditLogEntry:
    return audit.append(
        db,
        owner_id=owner_id,
        actor=who,
        action=action,
        target=Ref.of("memory", item_id),
        details=details,
    )


def _row(owner_id: uuid.UUID, ok: gate.Admitted) -> MemoryItem:
    return MemoryItem(
        owner_id=owner_id,
        kind=ok.kind,
        text=ok.text,
        why=ok.why,
        status=ok.status,
        trust=ok.trust,
        importance=ok.importance,
        sensitivity=ok.sensitivity,
        topic=ok.topic,
        valid_from=ok.valid_from,
        valid_to=ok.valid_to,
        source_refs=list(ok.sources),
    )


def _details(ok: gate.Admitted) -> dict[str, object]:
    return {
        "kind": ok.kind,
        "status": ok.status,
        "trust": ok.trust,
        "sources": [Ref(s) for s in ok.sources],
        "redacted": ok.redacted,
    }


def add(
    db: Session,
    owner_id: uuid.UUID,
    proposed: gate.Proposed,
    actor: gate.Actor,
    *,
    who: str,
) -> MemoryItem:
    """Write a new memory (in the caller's transaction). ``who`` is the
    audit actor (``user:<id>`` or ``agent:memory``). Raises
    :class:`gate.Refused`."""
    vectors.lock_owner(db, owner_id)  # the owner's lock first, always
    ok = gate.admit(db, owner_id, proposed, actor)
    item = _row(owner_id, ok)
    db.add(item)
    db.flush()
    _index(db, item)
    _event(db, item, "created", actor)
    _audit(db, owner_id, who, "memory.created", item.id, _details(ok))
    vectors.bump(db, owner_id)
    return item


def supersede(
    db: Session,
    owner_id: uuid.UUID,
    old_id: uuid.UUID,
    proposed: gate.Proposed,
    actor: gate.Actor,
    *,
    who: str,
) -> MemoryItem:
    """Replace a live memory with a new version. The old one is kept as
    history: ``superseded``, retired now, and true until the new one's
    ``valid_from`` (or today). An owner edit (``actor="owner"``) is trusted
    ``owner_edited``; anything else can't replace an owner edit."""
    vectors.lock_owner(db, owner_id)  # before any memory row
    old = _get(db, owner_id, old_id)
    if old.status not in LIVE:
        raise StateError(f"not_allowed_when_{old.status}")
    if old.trust == "owner_edited" and actor != "owner":
        raise StateError("owner_edited")
    ok = gate.admit(db, owner_id, proposed, actor, edited=actor == "owner")
    new = _row(owner_id, ok)
    new.supersedes_id = old.id
    end = ok.valid_from or date.today()
    old.status = "superseded"
    old.retired_at = _now()
    if old.valid_from is None or end >= old.valid_from:
        old.valid_to = end
    db.add(new)
    db.flush()
    _index(db, new)
    _event(db, old, "superseded", actor)
    _event(db, new, "edited" if actor == "owner" else "created", actor)
    details = _details(ok) | {"replaces": Ref.of("memory", old.id)}
    _audit(db, owner_id, who, "memory.superseded", new.id, details)
    vectors.bump(db, owner_id)
    return new


def accept(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, who: str
) -> MemoryItem:
    """The owner accepts a suggested memory: it becomes active. One from a
    quoted or untrusted source becomes ``owner_confirmed``, keeping its
    original source refs."""
    vectors.lock_owner(db, owner_id)  # before any memory row
    item = _get(db, owner_id, item_id)
    if item.status != "suggested":
        raise StateError(f"not_allowed_when_{item.status}")
    item.status = "active"
    if item.trust == "derived":
        item.trust = "owner_confirmed"
    db.flush()
    _event(db, item, "accepted", "owner")
    _audit(db, owner_id, who, "memory.accepted", item.id, {"trust": item.trust})
    vectors.bump(db, owner_id)
    return item


def chain(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> list[MemoryItem]:
    """Every version of a memory, oldest first."""
    item = db.scalar(
        select(MemoryItem).where(
            MemoryItem.id == item_id, MemoryItem.owner_id == owner_id
        )
    )
    if item is None:
        raise NotFoundError(str(item_id))
    older: list[MemoryItem] = []
    cursor = item
    while cursor.supersedes_id is not None:
        prev = db.get(MemoryItem, cursor.supersedes_id)
        if prev is None:
            break
        older.append(prev)
        cursor = prev
    newer: list[MemoryItem] = []
    cursor = item
    while True:
        nxt = db.scalar(
            select(MemoryItem).where(
                MemoryItem.owner_id == owner_id, MemoryItem.supersedes_id == cursor.id
            )
        )
        if nxt is None:
            break
        newer.append(nxt)
        cursor = nxt
    return [*reversed(older), item, *newer]


def _delete_items(
    db: Session, owner_id: uuid.UUID, ids: Sequence[uuid.UUID]
) -> tuple[int, int]:
    """Hard delete these memories; terms, vectors, links and events
    cascade. Bumps the owner's generation, so no vector cache answers from
    a matrix that still holds them. Returns (keyword hashes, vectors)."""
    if not ids:
        return 0, 0
    vectors.bump(db, owner_id)
    terms_gone = db.scalar(
        select(func.count()).select_from(MemoryTerm).where(MemoryTerm.item_id.in_(ids))
    )
    vectors_gone = db.scalar(
        select(func.count())
        .select_from(MemoryVector)
        .where(MemoryVector.item_id.in_(ids))
    )
    # One statement, so the chain's own keys are checked only at its end.
    db.execute(
        delete(MemoryItem).where(
            MemoryItem.owner_id == owner_id, MemoryItem.id.in_(ids)
        )
    )
    return int(terms_gone or 0), int(vectors_gone or 0)


def _delete_messages(
    db: Session, owner_id: uuid.UUID, refs: Iterable[str]
) -> tuple[int, int]:
    """Delete the cited chat messages that no remaining memory still cites.
    Returns (deleted, kept). Call after the forgotten memories are gone."""
    ids = []
    kept = 0
    for ref in refs:
        kind, _, raw = ref.partition(":")
        if kind != "message":
            continue
        cited = db.scalar(
            select(func.count())
            .select_from(MemoryItem)
            .where(
                MemoryItem.owner_id == owner_id, MemoryItem.source_refs.contains([ref])
            )
        )
        if cited:
            kept += 1
        else:
            ids.append(uuid.UUID(raw))
    if not ids:
        return 0, kept
    gone = db.execute(
        delete(Message)
        .where(Message.owner_id == owner_id, Message.id.in_(ids))
        .returning(Message.id)
    ).all()
    return len(gone), kept


def _receipt(
    db: Session, owner_id: uuid.UUID, who: str, target: str, counts: dict[str, int]
) -> DeletionReceipt:
    entry = audit.append(
        db,
        owner_id=owner_id,
        actor=who,
        action="memory.forgotten",
        target=target,
        details={"deleted": counts},
    )
    receipt = DeletionReceipt(
        owner_id=owner_id,
        service="memory",
        counts=counts,
        revocation="not_applicable",
        audit_seq=entry.seq,
        audit_hash=entry.hash,
    )
    db.add(receipt)
    db.flush()
    return receipt


def forget(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    who: str,
    delete_messages: bool = False,
) -> DeletionReceipt:
    """Forget a memory: delete it and every earlier and later version, their
    keyword hashes, links and events. With ``delete_messages``, also the
    owner's chat messages it came from (otherwise they stay in their
    thread: they are the conversation, not the memory), except a message
    another memory still cites: that one stays, and the receipt counts it
    as ``messages_kept_cited``. Returns the
    receipt, whose counts say what went. Takes the owner's lock first, so
    the chain it reads can't grow while it deletes."""
    vectors.lock_owner(db, owner_id)
    versions = chain(db, owner_id, item_id)
    refs = {r for v in versions for r in v.source_refs}
    links = db.scalar(
        select(func.count())
        .select_from(MemoryLink)
        .where(
            MemoryLink.owner_id == owner_id,
            (MemoryLink.from_item_id.in_([v.id for v in versions]))
            | (MemoryLink.to_item_id.in_([v.id for v in versions])),
        )
    )
    words, vecs = _delete_items(db, owner_id, [v.id for v in versions])
    messages, kept = _delete_messages(db, owner_id, refs) if delete_messages else (0, 0)
    counts = {
        "memories": len(versions),
        "keyword_hashes": words,
        "vectors": vecs,
        "links": int(links or 0),
        "messages": messages,
    }
    if kept:
        counts["messages_kept_cited"] = kept
    return _receipt(db, owner_id, who, Ref.of("memory", item_id), counts)


def forget_all(db: Session, owner_id: uuid.UUID, *, who: str) -> DeletionReceipt:
    """Forget every memory and entity of this owner. Chat messages stay."""
    vectors.lock_owner(db, owner_id)
    ids = list(db.scalars(select(MemoryItem.id).where(MemoryItem.owner_id == owner_id)))
    links = db.scalar(
        select(func.count())
        .select_from(MemoryLink)
        .where(MemoryLink.owner_id == owner_id)
    )
    words, vecs = _delete_items(db, owner_id, ids)
    vectors.drop_after(db, owner_id)  # free this process's matrix once committed
    entities = len(
        db.execute(
            delete(MemoryEntity)
            .where(MemoryEntity.owner_id == owner_id)
            .returning(MemoryEntity.id)
        ).all()
    )
    counts = {
        "memories": len(ids),
        "keyword_hashes": words,
        "vectors": vecs,
        "links": int(links or 0),
        "entities": entities,
        "messages": 0,
    }
    return _receipt(db, owner_id, who, Ref.of("memory", "all"), counts)


def search(
    db: Session,
    owner_id: uuid.UUID,
    query: str,
    *,
    statuses: Sequence[str] = ("active",),
    limit: int = 20,
) -> list[MemoryItem]:
    """Memories whose words match the query's, most matching words first,
    then newest. Hashes under every key are tried, so search still works
    during a key rotation."""
    words = terms.words(query)
    if not words:
        return []
    by_hash: dict[str, str] = {}
    for word in words:
        for h in sealed.term_hashes(owner_id, word):
            by_hash[h] = word
    hits = db.execute(
        select(MemoryTerm.item_id, MemoryTerm.term_hash).where(
            MemoryTerm.owner_id == owner_id, MemoryTerm.term_hash.in_(list(by_hash))
        )
    ).all()
    score: Counter[uuid.UUID] = Counter()
    seen: set[tuple[uuid.UUID, str]] = set()
    for item_id, term_hash in hits:
        key = (item_id, by_hash[term_hash])
        if key not in seen:
            seen.add(key)
            score[item_id] += 1
    if not score:
        return []
    rows = db.scalars(
        select(MemoryItem).where(
            MemoryItem.owner_id == owner_id,
            MemoryItem.id.in_(list(score)),
            MemoryItem.status.in_(list(statuses)),
        )
    ).all()
    ranked = sorted(rows, key=lambda r: (-score[r.id], -r.recorded_at.timestamp()))
    return ranked[: max(1, min(limit, SEARCH_LIMIT))]


# --- export ----------------------------------------------------------------------


def _line(item: MemoryItem) -> str:
    when = ""
    if item.valid_from or item.valid_to:
        when = f" ({item.valid_from or '…'} to {item.valid_to or 'now'})"
    why = f"\n  - why: {item.why}" if item.why else ""
    refs = ", ".join(item.source_refs)
    return f"- {item.text}{when} [{item.status}, {item.trust}; {refs}]{why}"


def export_zip(db: Session, owner_id: uuid.UUID) -> bytes:
    """Every memory as Markdown, one file per kind plus a links file: the
    owner's own data, readable anywhere."""
    items = db.scalars(
        select(MemoryItem)
        .where(MemoryItem.owner_id == owner_id)
        .order_by(MemoryItem.recorded_at, MemoryItem.id)
    ).all()
    links = db.scalars(
        select(MemoryLink)
        .where(MemoryLink.owner_id == owner_id)
        .order_by(MemoryLink.created_at, MemoryLink.id)
    ).all()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for kind in MEMORY_KINDS:
            mine = [i for i in items if i.kind == kind]
            if mine:
                body = "\n".join(f"{_line(i)} <!-- {i.id} -->" for i in mine)
                archive.writestr(f"{kind}.md", f"# {kind}\n\n{body}\n")
        lines = []
        for link in links:
            ends = [
                f"{name.split('_', 1)[1].removesuffix('_id')}:{value}"
                for name in (
                    "from_item_id",
                    "from_entity_id",
                    "to_item_id",
                    "to_entity_id",
                    "to_decision_id",
                    "to_commitment_id",
                )
                if (value := getattr(link, name)) is not None
            ]
            lines.append(f"- {ends[0]} {link.rel} {ends[1]}")
        archive.writestr("links.md", "# links\n\n" + "\n".join(lines) + "\n")
    return buffer.getvalue()


# --- key rotation ----------------------------------------------------------------


def rehash(factory: sessionmaker[Session]) -> tuple[int, int]:
    """After a name-hash key rotation: rewrite every memory's keyword
    hashes and every entity's name hash under the primary key, from the
    decrypted text. Returns (memories, entities) rewritten."""
    primary = sealed.primary_hash_key_id()
    with factory() as db:
        stale_items = list(
            db.scalars(
                select(MemoryTerm.item_id)
                .where(
                    ~MemoryTerm.term_hash.startswith(f"{sealed.TERM_PREFIX}:{primary}:")
                )
                .distinct()
            )
        )
        entity_ids = list(db.scalars(select(MemoryEntity.id)))
    for item_id in stale_items:
        with factory() as db, db.begin():
            item = db.get(MemoryItem, item_id)
            if item is not None:
                _index(db, item)
    entities = 0
    for entity_id in entity_ids:
        with factory() as db, db.begin():
            entity = db.get(MemoryEntity, entity_id, with_for_update=True)
            if entity is None or sealed.hash_key_id(entity.name_hash) == primary:
                continue
            entity.name_hash = sealed.name_hash(entity.owner_id, entity.name)
            entities += 1
    return len(stale_items), entities
