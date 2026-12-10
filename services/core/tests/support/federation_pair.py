"""Two paired instances for federation tests (Phase 10 slice 4).

Alice has a real app: inbox, routes, passkey approvals and executor. Bob is
a paired identity in the same database: his inbox is a second real app, and
envelopes "from Bob" are sealed by the test with Bob's keys. Alice's sends
reach Bob's real inbox through :class:`Bridge`, below the egress checks.
Shared by the free/busy (4c) and meetings (4d) tests.
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx2
from fastapi import FastAPI
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, SoftAuthenticator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core.app import create_app
from jarvis_core.db.models import FederationPeer, User, UserSettings
from jarvis_core.federation import ensure_identity
from jarvis_core.settings import Settings
from jarvis_executor.federation_send import FederationSender
from jarvis_federation.card import INBOX_PATH
from jarvis_federation.envelope import new_handle, seal_envelope
from jarvis_federation.keys import Identity
from jarvis_guardian import egress

ALICE_HOST = "alice-fed.tail1111.ts.net"
BOB_HOST = "bob-fed.tail2222.ts.net"


@dataclass
class Bridge:
    """Alice's egress requests go to Bob's app, unchanged."""

    bob: TestClient
    seen: list[httpx2.Request] = field(default_factory=list)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.seen.append(request)
        assert request.url.host == BOB_HOST
        r = self.bob.post(
            request.url.path,
            content=request.content,
            headers={"Host": request.url.host, "content-type": "application/json"},
        )
        return httpx2.Response(r.status_code, content=r.content)

    def sender(self) -> FederationSender:
        return FederationSender(
            lambda: egress.client(
                egress.Purpose.FEDERATION, transport=httpx2.MockTransport(self.handle)
            )
        )


@dataclass
class Pair:
    app: FastAPI
    alice: TestClient
    auth: dict[str, str]
    alice_id: uuid.UUID
    passkey: SoftAuthenticator
    alice_keys: Identity
    bob_id: uuid.UUID
    bob_keys: Identity
    alice_peer: uuid.UUID  # Alice's row for Bob
    bob_peer: uuid.UUID  # Bob's row for Alice
    a: str  # Alice's handle in this pairing
    b: str  # Bob's
    bridge: Bridge

    @property
    def factory(self) -> sessionmaker[Session]:
        factory: sessionmaker[Session] = self.app.state.session_factory
        return factory

    @property
    def settings(self) -> Settings:
        settings: Settings = self.app.state.settings
        return settings


def _register(
    client: TestClient,
) -> tuple[dict[str, str], uuid.UUID, SoftAuthenticator]:
    passkey = SoftAuthenticator()
    headers = {"X-Bootstrap-Token": BOOTSTRAP_TOKEN}
    ceremony = client.post(
        "/auth/register/options",
        json={"display_name": "Alice", "device_name": "Laptop"},
        headers=headers,
    ).json()
    body = client.post(
        "/auth/register/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": passkey.register(ceremony["options"]),
        },
        headers=headers,
    ).json()
    return (
        {"Authorization": f"Bearer {body['token']}"},
        uuid.UUID(body["user_id"]),
        passkey,
    )


def _peer(
    owner: uuid.UUID,
    mine: str,
    theirs: str,
    host: str,
    them: Identity,
    name: str | None,
) -> FederationPeer:
    return FederationPeer(
        owner_id=owner,
        my_handle=mine,
        their_handle=theirs,
        origin=f"https://{host}",
        display_name=name,
        signing_public=them.public.signing,
        encryption_public=them.public.encryption,
        fingerprint=them.public.fingerprint,
        level="friend",
        status="active",
    )


@contextmanager
def open_pair(
    settings: Settings,
    *,
    google_client: Any = None,
    names: tuple[str | None, str | None] = (None, None),
) -> Iterator[Pair]:
    """Alice's and Bob's apps, paired as Friends. ``google_client``: Alice's
    Google (a fake below the egress checks). ``names``: what Alice calls
    Bob, and Bob calls Alice."""
    alice_app = create_app(
        settings.model_copy(update={"federation_origin": f"https://{ALICE_HOST}"})
    )
    if google_client is not None:
        alice_app.state.google_client = google_client
    bob_app = create_app(
        settings.model_copy(update={"federation_origin": f"https://{BOB_HOST}"})
    )
    with TestClient(alice_app) as alice, TestClient(bob_app) as bob:
        auth, alice_id, passkey = _register(alice)
        a, b = new_handle(), new_handle()
        with alice_app.state.session_factory() as db, db.begin():
            row = db.scalar(
                select(UserSettings).where(UserSettings.owner_id == alice_id)
            )
            if row is None:
                row = UserSettings(owner_id=alice_id)
                db.add(row)
            row.kill_switch = False
            row.time_zone = "UTC"
            bob_id = uuid.uuid4()
            db.add(User(id=bob_id, owner_id=bob_id, display_name="Bob"))
            db.add(UserSettings(owner_id=bob_id, kill_switch=False, time_zone="UTC"))
            db.flush()
            alice_keys = ensure_identity(db, alice_id)
            bob_keys = ensure_identity(db, bob_id)
            mine = _peer(alice_id, a, b, BOB_HOST, bob_keys, names[0])
            theirs = _peer(bob_id, b, a, ALICE_HOST, alice_keys, names[1])
            db.add_all([mine, theirs])
            db.flush()
            ids = mine.id, theirs.id
        yield Pair(
            alice_app,
            alice,
            auth,
            alice_id,
            passkey,
            alice_keys,
            bob_id,
            bob_keys,
            ids[0],
            ids[1],
            a,
            b,
            Bridge(bob),
        )
    alice_app.state.engine.dispose()
    bob_app.state.engine.dispose()


def approve(p: Pair, approval_id: str | uuid.UUID) -> None:
    """Alice signs the approval with her passkey."""
    r = p.alice.post(f"/approvals/{approval_id}/approve/options", headers=p.auth)
    assert r.status_code == 200, r.text
    body = r.json()
    r = p.alice.post(
        f"/approvals/{approval_id}/approve/verify",
        json={
            "challenge_id": body["challenge_id"],
            "credential": p.passkey.assert_(body["options"]),
        },
        headers=p.auth,
    )
    assert r.status_code == 200, r.text


def wire(p: Pair, kind: str, payload: dict[str, Any], msg_id: str) -> bytes:
    """One envelope from Bob's instance to Alice's."""
    return seal_envelope(
        kind=kind,
        payload=payload,
        sender=p.bob_keys,
        sender_handle=p.b,
        recipient=p.alice_keys.public,
        recipient_handle=p.a,
        now=int(datetime.now(UTC).timestamp()),
        msg_id=msg_id,
    )


def to_alice(p: Pair, kind: str, payload: dict[str, Any], msg_id: str) -> int:
    """Bob's instance sends Alice one envelope; Alice's real inbox opens it.
    Returns the HTTP status (200 accepted, 400 refused)."""
    envelope = wire(p, kind, payload, msg_id)
    body = {
        "jsonrpc": "2.0",
        "id": msg_id,
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": msg_id,
                "role": "agent",
                "parts": [{"data": {"envelope": base64.b64encode(envelope).decode()}}],
            }
        },
    }
    r = p.alice.post(INBOX_PATH, json=body, headers={"Host": ALICE_HOST})
    return r.status_code


def add_peer(p: Pair, name: str | None = None) -> uuid.UUID:
    """A third assistant ("Carol") paired with Alice only: Alice's row id."""
    carol = Identity.generate()
    with p.factory() as db, db.begin():
        row = _peer(
            p.alice_id, new_handle(), new_handle(), "carol.tail3.ts.net", carol, name
        )
        db.add(row)
        db.flush()
        return row.id
