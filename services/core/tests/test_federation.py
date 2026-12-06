"""Federation in the core (Phase 10 slice 1, ADR 0034): the public card,
sealed identity keys and the database replay guard."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from jarvis_core.app import create_app
from jarvis_core.db.models import FederationIdentity, User
from jarvis_core.federation import (
    DbReplayGuard,
    ensure_identity,
    identity_for,
    purge_seen,
)
from jarvis_core.settings import Settings
from jarvis_federation.envelope import (
    KINDS,
    MemoryReplayGuard,
    Peer,
    Recipient,
    Refused,
    new_handle,
    open_envelope,
    seal_envelope,
)
from jarvis_federation.keys import Identity

CARD = "/.well-known/agent-card.json"


def test_the_card_is_404_until_federation_has_an_origin(client: TestClient) -> None:
    r = client.get(CARD)
    assert r.status_code == 404
    assert "Self-hosted" not in r.text


def test_the_card_is_served_without_a_session_when_configured(
    app_settings: Settings, clean_accounts: None
) -> None:
    settings = app_settings.model_copy(
        update={"federation_origin": "https://jarvis-fed.tail1234.ts.net"}
    )
    app = create_app(settings)
    fed = {"Host": "jarvis-fed.tail1234.ts.net"}
    with TestClient(app) as c:
        r = c.get(CARD, headers=fed)
        assert r.status_code == 200
        card = r.json()
        assert card["supportedInterfaces"][0]["url"] == (
            "https://jarvis-fed.tail1234.ts.net/federation/inbox"
        )
        upper = c.get(CARD, headers={"Host": "JARVIS-FED.tail1234.ts.net:443"})
        assert upper.status_code == 200
        # Asked on any other host (the app's own tailnet name, a direct
        # address, no Host): 404, so the card doesn't name the federation
        # node to someone who reached the instance another way.
        for other in ("jarvis.tail1234.ts.net", "127.0.0.1:8000", "testserver"):
            r = c.get(CARD, headers={"Host": other})
            assert r.status_code == 404, other
            assert "tail1234" not in r.text
        # Rate-limited like a ceremony: 30 a minute per client.
        codes = [c.get(CARD, headers=fed).status_code for _ in range(40)]
        assert 429 in codes
    app.state.engine.dispose()


@pytest.mark.parametrize(
    "origin", ["http://a.example", "https://a.example/x", "https://a.example:8443"]
)
def test_a_bad_federation_origin_stops_startup(origin: str) -> None:
    with pytest.raises(RuntimeError, match="JARVIS_FEDERATION_ORIGIN"):
        Settings(federation_origin=origin).validate_for_environment()
    Settings(federation_origin="https://a.example").validate_for_environment()


def _owner(db: Session) -> uuid.UUID:
    uid = uuid.uuid4()
    db.add(User(id=uid, owner_id=uid, display_name="Owner"))
    db.flush()
    return uid


def test_an_identity_is_made_once_and_its_private_keys_are_sealed(
    db: Session,
) -> None:
    owner = _owner(db)
    assert identity_for(db, owner) is None
    first = ensure_identity(db, owner)
    assert ensure_identity(db, owner).public == first.public  # once per owner
    db.expire_all()
    assert identity_for(db, owner) == first  # read back through the seal
    # In the table, the private keys are ciphertext: neither raw form shows.
    row = db.execute(
        text(
            "SELECT signing_private, encryption_private, fingerprint "
            "FROM federation_identities WHERE owner_id = :o"
        ),
        {"o": owner},
    ).one()
    import base64

    for raw, stored in (
        (first.signing_private, row.signing_private),
        (first.encryption_private, row.encryption_private),
    ):
        assert stored.startswith("v1:")
        assert base64.b64encode(raw).decode() not in stored
        assert raw.hex() not in stored
    assert row.fingerprint == first.public.fingerprint


def test_each_owner_has_their_own_identity(db: Session) -> None:
    a, b = _owner(db), _owner(db)
    assert ensure_identity(db, a).public != ensure_identity(db, b).public
    assert db.scalar(
        select(FederationIdentity.fingerprint).where(FederationIdentity.owner_id == a)
    ) != db.scalar(
        select(FederationIdentity.fingerprint).where(FederationIdentity.owner_id == b)
    )


def test_the_db_replay_guard_remembers_per_owner_and_purges(db: Session) -> None:
    a, b = _owner(db), _owner(db)
    exp = int(datetime(2026, 12, 6, 12, 12, tzinfo=UTC).timestamp())
    ga, gb = DbReplayGuard(db, a), DbReplayGuard(db, b)
    assert ga.remember("s" * 26, "0" * 32, exp)
    assert not ga.remember("s" * 26, "0" * 32, exp)  # replay
    assert ga.remember("t" * 26, "0" * 32, exp)  # another sender: fine
    assert gb.remember("s" * 26, "0" * 32, exp)  # another owner: fine
    assert purge_seen(db, datetime(2026, 12, 6, 12, 11, tzinfo=UTC)) == 0
    assert purge_seen(db, datetime(2026, 12, 6, 12, 12, tzinfo=UTC)) == 3
    assert ga.remember("s" * 26, "0" * 32, exp)  # forgotten once expired


def test_an_envelope_opens_with_stored_keys_and_the_db_guard(db: Session) -> None:
    """End to end in one process: Bob's identity from the database, Alice
    in memory; the database guard refuses the replay."""
    bob_owner = _owner(db)
    bob = ensure_identity(db, bob_owner)
    alice = Identity.generate()
    a, b = new_handle(), new_handle()
    now = 1_796_000_000
    wire = seal_envelope(
        kind="message",
        payload={"text": "hello"},
        sender=alice,
        sender_handle=a,
        recipient=bob.public,
        recipient_handle=b,
        now=now,
    )

    def me(to: str) -> Recipient | None:
        stored = identity_for(db, bob_owner) if to == b else None
        return Recipient(stored, DbReplayGuard(db, bob_owner)) if stored else None

    def receive() -> dict[str, object]:
        return open_envelope(
            wire,
            recipient=me,
            peer=lambda to, frm: Peer(alice.public, KINDS) if frm == a else None,
            now=now,
        ).payload

    assert receive() == {"text": "hello"}
    with pytest.raises(Refused, match="replay"):
        receive()
    # Control: a fresh memory guard would have let it through again.
    assert open_envelope(
        wire,
        recipient=lambda to: Recipient(bob, MemoryReplayGuard()),
        peer=lambda to, frm: Peer(alice.public, KINDS),
        now=now,
    ).payload == {"text": "hello"}


def test_two_first_uses_at_once_make_one_identity(db: Session) -> None:
    """The second first use (a race) reads the first one's keys instead of
    failing on the unique owner."""
    owner = _owner(db)
    first = ensure_identity(db, owner)
    # Simulate the race: the second caller looked before the first wrote.
    import jarvis_core.federation as fed

    real = fed.identity_for
    calls = iter([None])
    fed.identity_for = lambda d, o: next(calls, real(d, o))  # type: ignore[assignment]
    try:
        second = ensure_identity(db, owner)
    finally:
        fed.identity_for = real
    assert second.public == first.public
