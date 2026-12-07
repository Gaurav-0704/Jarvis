"""Two instances talk (Phase 10 slice 2, D9; ADR 0034).

Alice's instance and Bob's instance run as two apps with their own
federation origins, users and identity keys (one test database, as two
instances on one laptop would each have their own). Alice signs a
``federation.message`` with her passkey; her executor seals it and POSTs it
through the real ``federation`` egress purpose; Bob's real inbox opens it.
Only the network below the egress checks is a test bridge: it hands Alice's
request to Bob's app. Every refusal has a control.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, SoftAuthenticator
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import approvals
from jarvis_core.app import create_app
from jarvis_core.db.models import (
    Approval,
    AuditLogEntry,
    FederationPeer,
    OutboundEvent,
    PeerMessage,
    User,
    UserSettings,
)
from jarvis_core.federation import ensure_identity
from jarvis_core.settings import Settings
from jarvis_executor import execute
from jarvis_executor.federation_send import FederationSender
from jarvis_federation.envelope import new_handle
from jarvis_federation.keys import Identity
from jarvis_guardian import egress

ALICE_HOST = "alice-fed.tail1111.ts.net"
BOB_HOST = "bob-fed.tail2222.ts.net"


def _card() -> str:
    """A fake card number, built at runtime (gitleaks)."""
    return "4111" + " 1111" * 3


@dataclass
class Bridge:
    """The network between the two instances: Alice's egress client's
    requests go to Bob's app, unchanged."""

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
    alice_app: FastAPI
    alice: TestClient
    alice_auth: dict[str, str]
    alice_id: uuid.UUID
    passkey: SoftAuthenticator
    bob_id: uuid.UUID
    alice_peer: uuid.UUID  # Alice's row for Bob
    bridge: Bridge

    @property
    def factory(self) -> sessionmaker[Session]:
        factory: sessionmaker[Session] = self.alice_app.state.session_factory
        return factory


def _register(client: TestClient) -> tuple[dict[str, str], uuid.UUID, Any]:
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


def _peer(owner: uuid.UUID, mine: str, theirs: str, host: str, them: Identity) -> Any:
    return FederationPeer(
        owner_id=owner,
        my_handle=mine,
        their_handle=theirs,
        origin=f"https://{host}",
        display_name=None,
        signing_public=them.public.signing,
        encryption_public=them.public.encryption,
        fingerprint=them.public.fingerprint,
        level="friend",
        status="active",
    )


@pytest.fixture
def pair(app_settings: Settings, clean_accounts: None) -> Iterator[Pair]:
    alice_app = create_app(
        app_settings.model_copy(update={"federation_origin": f"https://{ALICE_HOST}"})
    )
    bob_app = create_app(
        app_settings.model_copy(update={"federation_origin": f"https://{BOB_HOST}"})
    )
    with TestClient(alice_app) as alice, TestClient(bob_app) as bob:
        auth, alice_id, passkey = _register(alice)
        a, b = new_handle(), new_handle()
        with alice_app.state.session_factory() as db, db.begin():
            settings = db.scalar(
                select(UserSettings).where(UserSettings.owner_id == alice_id)
            )
            if settings is None:
                db.add(UserSettings(owner_id=alice_id, kill_switch=False))
            else:
                settings.kill_switch = False
            bob_id = uuid.uuid4()
            db.add(User(id=bob_id, owner_id=bob_id, display_name="Bob"))
            db.flush()
            alice_keys = ensure_identity(db, alice_id)
            bob_keys = ensure_identity(db, bob_id)
            mine = _peer(alice_id, a, b, BOB_HOST, bob_keys)
            db.add(mine)
            db.add(_peer(bob_id, b, a, ALICE_HOST, alice_keys))
            db.flush()
            alice_peer = mine.id
        yield Pair(
            alice_app,
            alice,
            auth,
            alice_id,
            passkey,
            bob_id,
            alice_peer,
            Bridge(bob),
        )
    alice_app.state.engine.dispose()
    bob_app.state.engine.dispose()


def _approved(p: Pair, text: str) -> uuid.UUID:
    with p.factory() as db, db.begin():
        card = approvals.propose(
            db,
            owner_id=p.alice_id,
            actor=f"user:{p.alice_id}",
            action="federation.message",
            payload={"peer_id": str(p.alice_peer), "text": text},
            summary="Message to a paired assistant",
            target=f"federation_peer:{p.alice_peer}",
            source_ref=None,
        )
        approval_id = card.id
    r = p.alice.post(f"/approvals/{approval_id}/approve/options", headers=p.alice_auth)
    assert r.status_code == 200, r.text
    body = r.json()
    r = p.alice.post(
        f"/approvals/{approval_id}/approve/verify",
        json={
            "challenge_id": body["challenge_id"],
            "credential": p.passkey.assert_(body["options"]),
        },
        headers=p.alice_auth,
    )
    assert r.status_code == 200, r.text
    return approval_id


def _run(p: Pair, approval_id: uuid.UUID) -> str:
    return execute(
        p.factory,
        p.alice_app.state.settings,
        approval_id,
        sender=p.bridge.sender(),
    )


def _bob_messages(p: Pair) -> list[str]:
    with p.factory() as db:
        rows = db.scalars(
            select(PeerMessage).where(PeerMessage.owner_id == p.bob_id)
        ).all()
        return [json.loads(r.body)["text"] for r in rows]


def test_a_signed_message_goes_from_alice_to_bob(pair: Pair) -> None:
    approval_id = _approved(pair, "Lunch on Friday?")
    _run(pair, approval_id)
    with pair.factory() as db:
        row = db.get(Approval, approval_id)
        assert row is not None and row.exec_status == "executed", row and row.exec_error
        assert row.exec_ref == approval_id.hex  # the message id
        received = db.scalar(
            select(func.count()).where(
                AuditLogEntry.owner_id == pair.bob_id,
                AuditLogEntry.action == "federation.received",
            )
        )
        assert received == 1
    assert _bob_messages(pair) == ["Lunch on Friday?"]
    # On the wire: Bob's inbox, POST, and no plaintext anywhere.
    (request,) = pair.bridge.seen
    assert request.method == "POST" and request.url.path == "/federation/inbox"
    rpc = json.loads(request.content)
    assert rpc["method"] == "SendMessage"
    wire = base64.b64decode(rpc["params"]["message"]["parts"][0]["data"]["envelope"])
    assert b"Lunch" not in wire and b"Lunch" not in request.content


def test_the_text_is_dlp_redacted_before_it_leaves(pair: Pair) -> None:
    """The owner signs the redacted text (ADR 0022 D5); Bob never gets the
    card number."""
    approval_id = _approved(pair, f"My card is {_card()} for the tickets")
    _run(pair, approval_id)
    (text,) = _bob_messages(pair)
    assert _card() not in text and "[REDACTED:CARD]" in text


def test_an_approved_message_is_sent_once(pair: Pair) -> None:
    approval_id = _approved(pair, "Only once")
    _run(pair, approval_id)
    _run(pair, approval_id)  # the executor refuses a second run
    assert _bob_messages(pair) == ["Only once"]
    assert len(pair.bridge.seen) == 1


def test_a_replayed_envelope_is_refused_by_bob(
    pair: Pair, caplog: pytest.LogCaptureFixture
) -> None:
    approval_id = _approved(pair, "Hello")
    _run(pair, approval_id)
    (request,) = pair.bridge.seen
    again = pair.bridge.bob.post(
        "/federation/inbox",
        content=request.content,
        headers={"Host": BOB_HOST, "content-type": "application/json"},
    )
    assert again.status_code == 400
    assert _bob_messages(pair) == ["Hello"]
    codes = [getattr(r, "code", None) for r in caplog.records]
    assert "replay" in codes  # refused as a replay, not for another reason


def test_nothing_is_sent_without_a_signed_approval(pair: Pair) -> None:
    """A proposal that was never approved: the executor refuses, nothing goes
    out (rule 1). Control: the same text, approved, is delivered."""
    with pair.factory() as db, db.begin():
        card = approvals.propose(
            db,
            owner_id=pair.alice_id,
            actor=f"user:{pair.alice_id}",
            action="federation.message",
            payload={"peer_id": str(pair.alice_peer), "text": "Unapproved"},
            summary="Message to a paired assistant",
            target=f"federation_peer:{pair.alice_peer}",
            source_ref=None,
        )
        pending = card.id
    _run(pair, pending)
    assert pair.bridge.seen == [] and _bob_messages(pair) == []
    _run(pair, _approved(pair, "Unapproved"))
    assert _bob_messages(pair) == ["Unapproved"]


def test_a_message_to_someone_elses_peer_is_refused(pair: Pair) -> None:
    """The payload names a peer of another owner (Bob's row): Alice's
    executor refuses before anything is sealed or sent."""
    with pair.factory() as db:
        bobs_row = db.scalar(
            select(FederationPeer.id).where(FederationPeer.owner_id == pair.bob_id)
        )
    with pair.factory() as db, db.begin():
        card = approvals.propose(
            db,
            owner_id=pair.alice_id,
            actor=f"user:{pair.alice_id}",
            action="federation.message",
            payload={"peer_id": str(bobs_row), "text": "Hi"},
            summary="Message",
            target=f"federation_peer:{bobs_row}",
            source_ref=None,
        )
        approval_id = card.id
    r = pair.alice.post(
        f"/approvals/{approval_id}/approve/options", headers=pair.alice_auth
    )
    body = r.json()
    pair.alice.post(
        f"/approvals/{approval_id}/approve/verify",
        json={
            "challenge_id": body["challenge_id"],
            "credential": pair.passkey.assert_(body["options"]),
        },
        headers=pair.alice_auth,
    )
    _run(pair, approval_id)
    with pair.factory() as db:
        row = db.get(Approval, approval_id)
        assert row is not None and row.exec_status == "refused"  # before anything ran
        assert row.exec_error == "no_peer"
    assert pair.bridge.seen == []


def test_a_peer_on_the_owners_own_tailnet_is_refused(pair: Pair) -> None:
    """Review of slice 2: the sidecar's proxy resolves every name on the
    owner's own tailnet, so a peer origin there would reach the owner's own
    devices. Refused before anything leaves; control: Bob's real origin."""
    with pair.factory() as db, db.begin():
        row = db.get(FederationPeer, pair.alice_peer)
        assert row is not None
        row.origin = "https://nas.tail1111.ts.net"  # Alice's own tailnet
    _run(pair, _approved(pair, "To my own NAS?"))
    assert pair.bridge.seen == [] and _bob_messages(pair) == []
    with pair.factory() as db, db.begin():
        row = db.get(FederationPeer, pair.alice_peer)
        assert row is not None
        row.origin = f"https://{BOB_HOST}"
    _run(pair, _approved(pair, "Hi Bob"))
    assert _bob_messages(pair) == ["Hi Bob"]


def test_nothing_is_sent_without_a_federation_origin(pair: Pair) -> None:
    """Review of #323: the own-tailnet guard needs the instance's own origin;
    without it, nothing leaves. Control: with it, the message goes."""
    approval_id = _approved(pair, "No origin")
    settings = pair.alice_app.state.settings.model_copy(
        update={"federation_origin": None}
    )
    execute(pair.factory, settings, approval_id, sender=pair.bridge.sender())
    with pair.factory() as db:
        row = db.get(Approval, approval_id)
        assert row is not None and row.exec_error == "federation_off"
        # Refused in prepare(): never started, and no outbound limit charged.
        assert row.exec_status == "refused"
        started = db.scalar(
            select(func.count()).where(
                AuditLogEntry.target.contains(str(approval_id)),
                AuditLogEntry.action == "execute.started",
            )
        )
        assert started == 0
        charged = db.scalar(
            select(func.count()).where(OutboundEvent.approval_id == approval_id)
        )
        assert charged == 0
    assert pair.bridge.seen == []
    _run(pair, _approved(pair, "With origin"))
    assert _bob_messages(pair) == ["With origin"]
