"""Pairing between two instances (Phase 10 slice 3, ADR 0034 decision 4).

Alice invites; Bob redeems with a passkey; Bob's owner reads the number to
Alice's owner, who types it and accepts with a passkey; both sides end up
active and can exchange messages. Two apps with their own origins, users and
keys; only the network below the egress checks is a test bridge (both ways).
Every refusal has a control.
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, SoftAuthenticator, issue_session
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core.app import create_app
from jarvis_core.auth.ratelimit import FEDERATION_PATHS
from jarvis_core.db.models import (
    Approval,
    AuditLogEntry,
    Device,
    FederationInvite,
    FederationPeer,
    OutboundEvent,
    PeerMessage,
    User,
    UserSettings,
)
from jarvis_core.federation_pairing import REFUSAL_FLOOR, REFUSED
from jarvis_core.settings import Settings
from jarvis_executor import execute
from jarvis_executor.federation_send import FederationSender
from jarvis_federation.envelope import seal_envelope
from jarvis_federation.keys import Identity, PublicIdentity
from jarvis_federation.pairing import Invite, parse_invite
from jarvis_guardian import egress

ALICE_HOST = "alice-fed.tail1111.ts.net"
BOB_HOST = "bob-fed.tail2222.ts.net"


@dataclass
class Side:
    app: FastAPI
    client: TestClient
    auth: dict[str, str]
    owner: uuid.UUID
    passkey: SoftAuthenticator

    @property
    def factory(self) -> sessionmaker[Session]:
        factory: sessionmaker[Session] = self.app.state.session_factory
        return factory


@dataclass
class Bridge:
    """The network: each host goes to its app, unchanged."""

    apps: dict[str, TestClient]
    seen: list[httpx2.Request] = field(default_factory=list)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.seen.append(request)
        r = self.apps[request.url.host].post(
            request.url.path,
            content=request.content,
            headers={
                "Host": request.url.host,
                "content-type": "application/json",
                **(
                    {"X-Pair-MAC": request.headers["x-pair-mac"]}
                    if "x-pair-mac" in request.headers
                    else {}
                ),
            },
        )
        return httpx2.Response(r.status_code, content=r.content)

    def sender(self) -> FederationSender:
        return FederationSender(
            lambda: egress.client(
                egress.Purpose.FEDERATION, transport=httpx2.MockTransport(self.handle)
            )
        )


@dataclass
class Two:
    alice: Side
    bob: Side
    bridge: Bridge


def _register_alice(client: TestClient) -> tuple[dict[str, str], uuid.UUID, Any]:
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


def _bob(app: FastAPI) -> tuple[dict[str, str], uuid.UUID, SoftAuthenticator]:
    """A second owner on the shared test database, with a passkey device
    and a session (bootstrap opens only once)."""
    passkey = SoftAuthenticator()
    with app.state.session_factory() as db, db.begin():
        bob = uuid.uuid4()
        db.add(User(id=bob, owner_id=bob, display_name="Bob"))
        db.flush()
        device = Device(
            owner_id=bob,
            name="Phone",
            credential_id=passkey.credential_id,
            public_key=passkey._cose_public_key(),
            sign_count=0,
        )
        db.add(device)
        db.flush()
        issued = issue_session(db, app.state.settings, device)
    return {"Authorization": f"Bearer {issued.token}"}, bob, passkey


def _no_kill_switch(side: Side) -> None:
    with side.factory() as db, db.begin():
        row = db.scalar(select(UserSettings).where(UserSettings.owner_id == side.owner))
        if row is None:
            db.add(UserSettings(owner_id=side.owner, kill_switch=False))
        else:
            row.kill_switch = False


@pytest.fixture
def two(app_settings: Settings, clean_accounts: None) -> Iterator[Two]:
    alice_app = create_app(
        app_settings.model_copy(update={"federation_origin": f"https://{ALICE_HOST}"})
    )
    bob_app = create_app(
        app_settings.model_copy(update={"federation_origin": f"https://{BOB_HOST}"})
    )
    with TestClient(alice_app) as ac, TestClient(bob_app) as bc:
        a_auth, a_id, a_key = _register_alice(ac)
        b_auth, b_id, b_key = _bob(bob_app)
        alice = Side(alice_app, ac, a_auth, a_id, a_key)
        bob = Side(bob_app, bc, b_auth, b_id, b_key)
        _no_kill_switch(alice)
        _no_kill_switch(bob)
        yield Two(alice, bob, Bridge({ALICE_HOST: ac, BOB_HOST: bc}))
    alice_app.state.engine.dispose()
    bob_app.state.engine.dispose()


def _approve(side: Side, approval_id: uuid.UUID) -> None:
    r = side.client.post(f"/approvals/{approval_id}/approve/options", headers=side.auth)
    assert r.status_code == 200, r.text
    body = r.json()
    r = side.client.post(
        f"/approvals/{approval_id}/approve/verify",
        json={
            "challenge_id": body["challenge_id"],
            "credential": side.passkey.assert_(body["options"]),
        },
        headers=side.auth,
    )
    assert r.status_code == 200, r.text


def _run(two: Two, side: Side, approval_id: uuid.UUID) -> Approval:
    execute(
        side.factory, side.app.state.settings, approval_id, sender=two.bridge.sender()
    )
    with side.factory() as db:
        row = db.get(Approval, approval_id)
        assert row is not None
        return row


def _invite(two: Two) -> str:
    r = two.alice.client.post("/federation/invites", headers=two.alice.auth)
    assert r.status_code == 200, r.text
    return str(r.json()["invite"])


def _redeem(two: Two, invite: str, name: str | None = "Bob") -> Approval:
    r = two.bob.client.post(
        "/federation/pairings",
        json={"invite": invite, "level": "friend", "name": name},
        headers=two.bob.auth,
    )
    assert r.status_code == 200, r.text
    approval_id = uuid.UUID(r.json()["approval_id"])
    _approve(two.bob, approval_id)
    return _run(two, two.bob, approval_id)


def _pending(side: Side) -> list[dict[str, Any]]:
    r = side.client.get("/federation/pairings", headers=side.auth)
    assert r.status_code == 200, r.text
    return list(r.json())


def _confirm(two: Two, number: str) -> Any:
    (row,) = _pending(two.alice)
    return two.alice.client.post(
        f"/federation/pairings/{row['id']}/confirm",
        json={"number": number, "level": "friend", "name": "Alice"},
        headers=two.alice.auth,
    )


def _pair(two: Two) -> None:
    redeemed = _redeem(two, _invite(two))
    assert redeemed.exec_status == "executed", redeemed.exec_error
    (bob_row,) = _pending(two.bob)
    r = _confirm(two, bob_row["number"])
    assert r.status_code == 200, r.text
    approval_id = uuid.UUID(r.json()["approval_id"])
    _approve(two.alice, approval_id)
    accepted = _run(two, two.alice, approval_id)
    assert accepted.exec_status == "executed", accepted.exec_error


def _peer(side: Side) -> FederationPeer:
    with side.factory() as db:
        row = db.scalar(
            select(FederationPeer).where(FederationPeer.owner_id == side.owner)
        )
        assert row is not None
        db.expunge(row)
        return row


def _message(two: Two, frm: Side, text: str) -> Approval:
    peer = _peer(frm)
    from jarvis_core import approvals

    with frm.factory() as db, db.begin():
        card = approvals.propose(
            db,
            owner_id=frm.owner,
            actor=f"user:{frm.owner}",
            action="federation.message",
            payload={"peer_id": str(peer.id), "text": text},
            summary="Message",
            target=f"federation_peer:{peer.id}",
            source_ref=None,
        )
        approval_id = card.id
    _approve(frm, approval_id)
    return _run(two, frm, approval_id)


def _texts(side: Side) -> list[str]:
    with side.factory() as db:
        rows = db.scalars(select(PeerMessage).where(PeerMessage.owner_id == side.owner))
        return [json.loads(r.body)["text"] for r in rows]


# --- the whole pairing ------------------------------------------------------


def _invite_row(side: Side) -> FederationInvite:
    with side.factory() as db:
        row: FederationInvite | None = db.scalar(select(FederationInvite))
        assert row is not None
        return row


def test_the_invite_key_is_cleared_when_the_pairing_is_accepted(two: Two) -> None:
    """Review of #352: the sealed key is needed until the inviter accepts
    (the MACs, the number), and not a moment after."""
    redeemed = _redeem(two, _invite(two))
    assert redeemed.exec_status == "executed", redeemed.exec_error
    assert _invite_row(two.alice).key is not None  # control: still needed
    (bob_row,) = _pending(two.bob)
    r = _confirm(two, bob_row["number"])
    assert r.status_code == 200, r.text
    approval_id = uuid.UUID(r.json()["approval_id"])
    _approve(two.alice, approval_id)
    assert _run(two, two.alice, approval_id).exec_status == "executed"
    row = _invite_row(two.alice)
    assert row.status == "ended" and row.key is None


def test_two_owners_pair_and_then_talk(two: Two) -> None:
    _pair(two)
    a, b = _peer(two.alice), _peer(two.bob)
    assert a.status == b.status == "active"
    assert a.display_name == "Bob" and b.display_name == "Alice"  # sealed, untrusted
    assert a.their_handle == b.my_handle and b.their_handle == a.my_handle
    # Each holds the other's keys, as the invite's fingerprint promised.
    assert a.fingerprint != b.fingerprint
    assert _message(two, two.bob, "Hello Alice").exec_status == "executed"
    assert _texts(two.alice) == ["Hello Alice"]
    assert _message(two, two.alice, "Hi Bob").exec_status == "executed"
    assert _texts(two.bob) == ["Hi Bob"]


def test_both_approval_cards_name_the_other_assistant(two: Two) -> None:
    """Review of #352: each owner approves knowing whom they pair with: the
    redeemer sees the inviter's host and key fingerprint from the invite,
    and the inviter sees the redeemer's origin and key fingerprint."""
    from jarvis_core.federation import identity_for

    redeemed = _redeem(two, _invite(two))
    assert redeemed.exec_status == "executed", redeemed.exec_error
    with two.alice.factory() as db:
        alice_keys = identity_for(db, two.alice.owner)
    with two.bob.factory() as db:
        bob_keys = identity_for(db, two.bob.owner)
    assert alice_keys is not None and bob_keys is not None
    assert ALICE_HOST in redeemed.summary
    assert alice_keys.public.fingerprint in redeemed.summary
    (bob_row,) = _pending(two.bob)
    r = _confirm(two, bob_row["number"])
    assert r.status_code == 200, r.text
    with two.alice.factory() as db:
        card = db.get(Approval, uuid.UUID(r.json()["approval_id"]))
        assert card is not None
        assert BOB_HOST in card.summary
        assert bob_keys.public.fingerprint in card.summary
        assert alice_keys.public.fingerprint not in card.summary


def test_the_number_is_the_same_on_both_sides_only_with_the_real_keys(
    two: Two,
) -> None:
    redeemed = _redeem(two, _invite(two))
    assert redeemed.exec_status == "executed"
    (bob_row,) = _pending(two.bob)
    number = bob_row["number"]
    assert len(number) == 6 and number.isdigit()
    wrong = f"{(int(number) + 1) % 1_000_000:06d}"
    assert _confirm(two, wrong).status_code == 422  # control: a wrong one fails
    assert _confirm(two, number).status_code == 200


def test_three_wrong_numbers_end_the_pairing(two: Two) -> None:
    _redeem(two, _invite(two))
    (bob_row,) = _pending(two.bob)
    wrong = f"{(int(bob_row['number']) + 1) % 1_000_000:06d}"
    assert _confirm(two, wrong).status_code == 422
    assert _confirm(two, wrong).status_code == 422
    assert _confirm(two, wrong).status_code == 409  # ended
    assert _pending(two.alice) == []
    with two.alice.factory() as db:
        row = db.scalar(select(FederationInvite))
        assert row is not None and row.status == "ended" and row.key is None


def test_an_invite_works_once(two: Two) -> None:
    invite = _invite(two)
    assert _redeem(two, invite).exec_status == "executed"
    again = _redeem(two, invite)
    assert again.exec_status == "failed" and again.exec_error == "peer_refused"
    assert len(_pending(two.alice)) == 1  # control: the first one stands


def test_an_invite_with_another_fingerprint_is_refused_before_reveal(
    two: Two,
) -> None:
    """Someone in the middle answering with their own keys: the redeemer
    stops at the fingerprint check and reveals nothing."""
    real = parse_invite(_invite(two))
    other = Identity.generate().public.fingerprint.replace(" ", "")
    forged = Invite(real.host, other, real.lookup, real.secret).to_string()
    result = _redeem(two, forged)
    assert result.exec_status == "failed"
    assert result.exec_error == "fingerprint_mismatch"
    steps = [json.loads(r.content)["step"] for r in two.bridge.seen]
    assert steps == ["commit"]  # no reveal was sent
    assert _pending(two.bob) == []


def test_an_invite_naming_the_owners_own_tailnet_is_refused(two: Two) -> None:
    real = parse_invite(_invite(two))
    own = Invite("nas.tail2222.ts.net", real.fingerprint, real.lookup, real.secret)
    r = two.bob.client.post(
        "/federation/pairings",
        json={"invite": own.to_string()},
        headers=two.bob.auth,
    )
    assert r.status_code == 422 and r.json()["detail"] == "own_tailnet"
    assert two.bridge.seen == []


def test_a_pending_peer_can_never_get_a_message_before_acceptance(two: Two) -> None:
    """Coordinator's addition. Bob's executor refuses to send to a pending
    pairing; and an envelope Bob signs anyway is refused by Alice's inbox,
    which accepts nothing from a pending pairing on the inviter's side.
    Control: once accepted, the same message goes through."""
    _redeem(two, _invite(two))
    refused = _message(two, two.bob, "Too early")
    assert refused.exec_status == "refused" and refused.exec_error == "no_peer"
    a_pending, b_pending = _peer(two.alice), _peer(two.bob)
    with two.bob.factory() as db:
        from jarvis_core.federation import identity_for

        bob_keys = identity_for(db, two.bob.owner)
        assert bob_keys is not None
    wire = seal_envelope(
        kind="message",
        payload={"text": "Too early"},
        sender=bob_keys,
        sender_handle=b_pending.my_handle,
        recipient=PublicIdentity(a_pending.signing_public, a_pending.encryption_public),
        recipient_handle=a_pending.my_handle,
        now=int(time.time()),
    )
    rpc = {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": "1",
                "role": "agent",
                "parts": [{"data": {"envelope": base64.b64encode(wire).decode()}}],
            }
        },
    }
    r = two.alice.client.post(
        "/federation/inbox", json=rpc, headers={"Host": ALICE_HOST}
    )
    assert r.status_code == 400
    assert _texts(two.alice) == []
    # Control: after the acceptance, Bob's message is delivered.
    (bob_row,) = _pending(two.bob)
    approval_id = uuid.UUID(_confirm(two, bob_row["number"]).json()["approval_id"])
    _approve(two.alice, approval_id)
    _run(two, two.alice, approval_id)
    assert _message(two, two.bob, "Now").exec_status == "executed"
    assert _texts(two.alice) == ["Now"]


@pytest.mark.parametrize(
    "action",
    [
        "federation.message",
        "federation.pair",
        "federation.accept",
        "federation.unpair_notice",
        "federation.key_rotation",
    ],
)
def test_no_federation_send_starts_without_an_origin(two: Two, action: str) -> None:
    """Review of #323 and #352: every federation kind is refused in
    prepare() when JARVIS_FEDERATION_ORIGIN is unset, before
    execute.started and before any outbound limit is charged."""
    from jarvis_core import approvals

    peer_id = str(uuid.uuid4())
    payloads: dict[str, dict[str, Any]] = {
        "federation.message": {"peer_id": peer_id, "text": "hi"},
        "federation.pair": {"invite": _invite(two), "level": "friend"},
        "federation.accept": {"peer_id": peer_id, "level": "friend"},
        "federation.unpair_notice": {"peer_id": peer_id},
        "federation.key_rotation": {"rotate": True},
    }
    payload = payloads[action]
    with two.bob.factory() as db, db.begin():
        card = approvals.propose(
            db,
            owner_id=two.bob.owner,
            actor=f"user:{two.bob.owner}",
            action=action,
            payload=payload,
            summary="test",
            target=f"user:{two.bob.owner}",
            source_ref=None,
        )
        approval_id = card.id
    _approve(two.bob, approval_id)
    off = two.bob.app.state.settings.model_copy(update={"federation_origin": None})
    execute(two.bob.factory, off, approval_id, sender=two.bridge.sender())
    with two.bob.factory() as db:
        row = db.get(Approval, approval_id)
        assert row is not None
        assert (row.exec_status, row.exec_error) == ("refused", "federation_off")
        started = db.scalar(
            select(func.count()).where(
                AuditLogEntry.target.contains(str(approval_id)),
                AuditLogEntry.action == "execute.started",
            )
        )
        charged = db.scalar(
            select(func.count()).where(OutboundEvent.approval_id == approval_id)
        )
        assert started == 0 and charged == 0
    assert two.bridge.seen == []


# --- the pairing route: one answer, one timing ------------------------------


@pytest.mark.parametrize("case", ["unknown_lookup", "wrong_mac", "malformed", "used"])
def test_every_pairing_refusal_looks_and_takes_the_same(two: Two, case: str) -> None:
    """Coordinator's addition: the same status, body and at least the same
    time, whatever was wrong; an unknown lookup still does the HMAC work."""
    invite = parse_invite(_invite(two))
    if case == "used":
        _redeem(two, invite.to_string())
    lookup = "ZZZZ" if case == "unknown_lookup" else invite.lookup
    body = (
        b"{nope"
        if case == "malformed"
        else json.dumps({"step": "commit", "lookup": lookup}).encode()
    )
    from jarvis_federation.pairing import invite_key, request_mac

    mac = request_mac(
        invite_key("WRONGWRONG"[:8] if case == "wrong_mac" else invite.secret), body
    )
    started = time.monotonic()
    r = two.alice.client.post(
        "/federation/pair",
        content=body,
        headers={
            "Host": ALICE_HOST,
            "X-Pair-MAC": mac,
            "content-type": "application/json",
        },
    )
    took = time.monotonic() - started
    assert r.status_code == 400 and r.json() == REFUSED
    assert took >= REFUSAL_FLOOR


def _stranger(two: Two, address: str) -> TestClient:
    """A caller on its own address, reaching Alice's pairing route."""
    return TestClient(two.alice.app, client=(address, 40000))


def _wrong_mac(client: TestClient, lookup: str) -> int:
    from jarvis_federation.pairing import invite_key, request_mac

    body = json.dumps({"step": "commit", "lookup": lookup}).encode()
    return client.post(
        "/federation/pair",
        content=body,
        headers={
            "Host": ALICE_HOST,
            "X-Pair-MAC": request_mac(invite_key("ABCDEFGH"), body),
        },
    ).status_code


def test_a_strangers_wrong_macs_dont_end_the_invite(
    two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#354: one caller sends as many wrong MACs as its limit allows (10),
    then is limited; the invite stays open and the right code still pairs."""
    from jarvis_core import federation_pairing

    monkeypatch.setattr(federation_pairing, "REFUSAL_FLOOR", 0.0)
    invite = parse_invite(_invite(two))
    stranger = _stranger(two, "100.64.9.1")
    codes = [_wrong_mac(stranger, invite.lookup) for _ in range(11)]
    assert codes == [400] * 10 + [429]
    with two.alice.factory() as db:
        row = db.scalar(select(FederationInvite))
        assert row is not None and row.status == "open" and row.attempts == 10
    assert _redeem(two, invite.to_string()).exec_status == "executed"


def test_wrong_macs_from_many_callers_end_the_invite(
    two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cap still holds: MAX_ATTEMPTS wrong MACs, from more callers than
    one, end the invite (12 here, to keep the test short)."""
    from jarvis_core import federation_pairing

    monkeypatch.setattr(federation_pairing, "REFUSAL_FLOOR", 0.0)
    monkeypatch.setattr(federation_pairing, "MAX_ATTEMPTS", 12)
    invite = parse_invite(_invite(two))
    for n, tries in ((1, 10), (2, 2)):
        stranger = _stranger(two, f"100.64.9.{n}")
        assert {_wrong_mac(stranger, invite.lookup) for _ in range(tries)} == {400}
    with two.alice.factory() as db:
        row = db.scalar(select(FederationInvite))
        assert row is not None and row.status == "ended"
        assert row.key is None  # cleared now, not at the sweep (#352 review)
    # The right code no longer works.
    assert _redeem(two, invite.to_string()).exec_status == "failed"


def test_a_flood_cant_block_a_real_pairing(
    two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#354: the route's global cap counts only lookups with no live invite.
    Callers that use it up are refused like any refusal (same 400, same
    floor); a real invite still pairs."""
    from jarvis_core import federation_pairing
    from jarvis_core.auth.ratelimit import (
        FEDERATION_PAIR,
        LIMITS,
        Limit,
        RateLimiter,
    )

    two.alice.app.state.rate_limiter = RateLimiter(
        {**LIMITS, FEDERATION_PAIR: Limit(per_ip=10, global_=3, window_seconds=900)}
    )
    invite = parse_invite(_invite(two))
    for n in range(3):
        assert _wrong_mac(_stranger(two, f"100.64.8.{n}"), "ZZZZ") == 400
    # Over the global cap: refused, and it looks like any other refusal.
    calls: list[str] = []
    real = federation_pairing._check_mac

    def counting(*args: Any) -> bytes:
        calls.append("mac")
        return real(*args)

    monkeypatch.setattr(federation_pairing, "_check_mac", counting)
    started = time.monotonic()
    r = _stranger(two, "100.64.8.9").post(
        "/federation/pair",
        content=b'{"step": "commit", "lookup": "ZZZY"}',
        headers={"Host": ALICE_HOST, "X-Pair-MAC": "0" * 64},
    )
    assert r.status_code == 400 and r.json() == REFUSED
    assert time.monotonic() - started >= REFUSAL_FLOOR
    assert calls == []  # refused by the cap, before any MAC work
    # A wrong MAC on the real invite is not capped (it is counted, though).
    assert _wrong_mac(_stranger(two, "100.64.8.10"), invite.lookup) == 400
    assert calls == ["mac"]
    with two.alice.factory() as db:
        row = db.scalar(select(FederationInvite))
        assert row is not None and row.attempts == 1 and row.status == "open"
    # And the real pairing goes through.
    assert _redeem(two, invite.to_string()).exec_status == "executed"


def test_a_locked_live_invite_is_not_under_the_global_cap(
    two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#354 review: a request that finds the invite row locked by another
    (skip_locked: it sees no row) must not use the global budget or be
    refused for it. Control: an unknown lookup over the cap is."""
    from jarvis_core import federation_pairing

    invite = parse_invite(_invite(two))
    monkeypatch.setattr(federation_pairing, "_invite_for", lambda db, lookup: None)
    asked: list[str] = []

    def over() -> bool:
        asked.append("cap")
        return True

    settings = two.alice.app.state.settings
    cases: list[tuple[str, str, list[str]]] = [
        (invite.lookup, "no_invite", []),
        ("ZZZZ", "busy", ["cap"]),
    ]
    for lookup, code, cap in cases:
        asked.clear()
        body = json.dumps({"step": "commit", "lookup": lookup}).encode()
        refuse = federation_pairing._Refuse
        with two.alice.factory() as db, pytest.raises(refuse) as refused:
            federation_pairing.pair_step(
                db, settings, body, "0" * 64, datetime.now(UTC), over_global=over
            )
        assert refused.value.code == code and asked == cap


@pytest.mark.parametrize("gone", ["ended", "swept"])
def test_an_ended_or_swept_invites_lookup_is_under_the_global_cap(
    two: Two, gone: str
) -> None:
    """#491 review: only a live invite is exempt from the global cap. Once the
    invite ended (its key cleared) or the sweep deleted it, its lookup is as
    unknown as any other. Control: the same lookup, live, is never asked."""
    from jarvis_core import federation_pairing

    invite = parse_invite(_invite(two))
    settings = two.alice.app.state.settings
    asked: list[str] = []

    def over() -> bool:
        asked.append("cap")
        return True

    def step() -> str:
        asked.clear()
        body = json.dumps({"step": "commit", "lookup": invite.lookup}).encode()
        refuse = federation_pairing._Refuse
        with two.alice.factory() as db, pytest.raises(refuse) as refused:
            federation_pairing.pair_step(
                db, settings, body, "0" * 64, datetime.now(UTC), over_global=over
            )
        code: str = refused.value.code
        return code

    assert step() != "busy" and asked == []  # control: live, never asked
    with two.alice.factory() as db, db.begin():
        row = db.scalars(select(FederationInvite)).one()
        if gone == "ended":
            row.end()
        else:
            db.delete(row)
    assert step() == "busy" and asked == ["cap"]


# --- after pairing ------------------------------------------------------------


def test_unpairing_with_a_notice_unpairs_both_sides(two: Two) -> None:
    _pair(two)
    _message(two, two.bob, "Before")
    peer = _peer(two.alice)
    r = two.alice.client.post(
        f"/federation/peers/{peer.id}/notice", headers=two.alice.auth
    )
    assert r.status_code == 200, r.text
    approval_id = uuid.UUID(r.json()["approval_id"])
    _approve(two.alice, approval_id)
    assert _run(two, two.alice, approval_id).exec_status == "executed"
    with two.alice.factory() as db:
        assert db.scalar(select(func.count()).select_from(FederationPeer)) == 0
        assert db.scalar(select(func.count()).select_from(PeerMessage)) == 0


def test_unpairing_needs_only_a_session_and_is_one_sided(two: Two) -> None:
    _pair(two)
    peer = _peer(two.bob)
    r = two.bob.client.delete(f"/federation/peers/{peer.id}", headers=two.bob.auth)
    assert r.status_code == 204
    # Alice's later message is refused by Bob's inbox (no longer paired).
    assert _message(two, two.alice, "Still there?").exec_status == "failed"


def _send_rotation(two: Two, statement: bytes, signature: bytes) -> int:
    """A key_rotation envelope from Alice (her current keys) to Bob."""
    from jarvis_core.federation import identity_for

    a, b = _peer(two.alice), _peer(two.bob)
    with two.alice.factory() as db:
        alice_keys = identity_for(db, two.alice.owner)
        assert alice_keys is not None
    wire = seal_envelope(
        kind="key_rotation",
        payload={
            "statement": base64.b64encode(statement).decode(),
            "signature": base64.b64encode(signature).decode(),
        },
        sender=alice_keys,
        sender_handle=a.my_handle,
        recipient=PublicIdentity(a.signing_public, a.encryption_public),
        recipient_handle=b.my_handle,
        now=int(time.time()),
    )
    rpc = {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": "1",
                "role": "agent",
                "parts": [{"data": {"envelope": base64.b64encode(wire).decode()}}],
            }
        },
    }
    r = two.bob.client.post("/federation/inbox", json=rpc, headers={"Host": BOB_HOST})
    return r.status_code


def test_a_key_rotation_reaches_the_peer_and_is_not_replayable(two: Two) -> None:
    """#302: the hand-over is applied once; an older one, or one rotating
    back to a revoked key, is refused, and the peer's keys stay."""
    from datetime import UTC, datetime, timedelta

    from jarvis_core.federation import identity_for
    from jarvis_federation.keys import handover

    _pair(two)
    with two.alice.factory() as db:
        original = identity_for(db, two.alice.owner)
        assert original is not None
    before = _peer(two.bob).fingerprint
    r = two.alice.client.post("/federation/identity/rotate", headers=two.alice.auth)
    assert r.status_code == 200, r.text
    approval_id = uuid.UUID(r.json()["approval_id"])
    _approve(two.alice, approval_id)
    row = _run(two, two.alice, approval_id)
    assert row.exec_status == "executed" and row.exec_ref == "sent:1/1"
    after = _peer(two.bob)
    assert after.fingerprint != before and after.handover_at is not None
    # Alice's next message is signed with the new key and accepted.
    assert _message(two, two.alice, "New keys").exec_status == "executed"
    assert _texts(two.bob) == ["New keys"]
    with two.alice.factory() as db:
        current = identity_for(db, two.alice.owner)
        assert current is not None
    # An older hand-over, validly signed by the current key: refused.
    stale = after.handover_at - timedelta(minutes=1)
    statement, sig = handover(current, Identity.generate().public, stale)
    assert _send_rotation(two, statement, sig) == 400
    # Back to the key Alice rotated away from (revoked): refused.
    later = datetime.now(UTC) + timedelta(minutes=1)
    statement, sig = handover(current, original.public, later)
    assert _send_rotation(two, statement, sig) == 400
    assert _peer(two.bob).fingerprint == after.fingerprint  # unchanged
    # Control: a newer hand-over to fresh keys is accepted.
    statement, sig = handover(current, Identity.generate().public, later)
    assert _send_rotation(two, statement, sig) == 200
    assert _peer(two.bob).fingerprint != after.fingerprint


def test_a_far_future_hand_over_is_refused(two: Two) -> None:
    """Review of #352: a hand-over must be dated within the envelope's time
    window. Otherwise a stolen old key could sign one far in the future and
    every genuine rotation after it would be refused as older."""
    from datetime import UTC, datetime, timedelta

    from jarvis_core.federation import identity_for
    from jarvis_federation.keys import handover

    _pair(two)
    with two.alice.factory() as db:
        current = identity_for(db, two.alice.owner)
        assert current is not None
    before = _peer(two.bob)
    now = datetime.now(UTC)
    for when in (now + timedelta(days=365), now - timedelta(hours=1)):
        statement, sig = handover(current, Identity.generate().public, when)
        assert _send_rotation(two, statement, sig) == 400
    after = _peer(two.bob)
    assert after.fingerprint == before.fingerprint and after.handover_at is None
    # Control: a hand-over dated now is accepted.
    statement, sig = handover(current, Identity.generate().public, now)
    assert _send_rotation(two, statement, sig) == 200
    assert _peer(two.bob).fingerprint != before.fingerprint


def test_ids_and_invites_are_not_mangled_by_the_dlp_filter() -> None:
    """Found while testing slice 3: a random UUID can read as a card number,
    and a random fingerprint can pass the IBAN check, so the filter silently
    redacted them and the proposal failed. Both are exempt, like the other
    ids; free text in the same payload still goes through the filter."""
    from jarvis_core.approvals import _redact_strings

    card_like = "a7697e6a-eca2-4320-8422-10621b5405fc"
    iban_like = (
        "jarvis-invite:v1:alice-fed.tail1111.ts.net:"
        "HZ27446FZR6R4KGQZNEP3KAYQPDQDD2M:YBWK-TGW6-WG4C"
    )
    out, _ = _redact_strings(
        {"peer_id": card_like, "invite": iban_like, "text": "card 4111 1111 1111 1111"}
    )
    assert out["peer_id"] == card_like and out["invite"] == iban_like
    assert "[REDACTED:CARD]" in out["text"]  # control: text is still filtered


def test_the_dlp_examples_really_do_trip_the_filter() -> None:
    """Control for the test above: without the exemption, both values are
    redacted."""
    from jarvis_guardian.dlp import redact

    assert redact("a7697e6a-eca2-4320-8422-10621b5405fc").findings
    assert redact(
        "jarvis-invite:v1:alice-fed.tail1111.ts.net:"
        "HZ27446FZR6R4KGQZNEP3KAYQPDQDD2M:YBWK-TGW6-WG4C"
    ).findings


def test_raising_a_level_needs_step_up_lowering_does_not(two: Two) -> None:
    _pair(two)
    peer = _peer(two.alice)
    settings = two.alice.app.state.settings
    two.alice.app.state.settings = settings.model_copy(
        update={"step_up_window_seconds": 0}
    )
    try:
        r = two.alice.client.patch(
            f"/federation/peers/{peer.id}",
            json={"level": "partner"},
            headers=two.alice.auth,
        )
        assert r.status_code == 403 and r.json()["detail"] == "step_up_required"
        assert _peer(two.alice).level == "friend"
    finally:
        two.alice.app.state.settings = settings
    # With a recent passkey: raised. Lowering needs only the session.
    r = two.alice.client.patch(
        f"/federation/peers/{peer.id}",
        json={"level": "partner"},
        headers=two.alice.auth,
    )
    assert r.status_code == 200 and _peer(two.alice).level == "partner"
    two.alice.app.state.settings = settings.model_copy(
        update={"step_up_window_seconds": 0}
    )
    try:
        r = two.alice.client.patch(
            f"/federation/peers/{peer.id}",
            json={"level": "friend"},
            headers=two.alice.auth,
        )
        assert r.status_code == 200 and _peer(two.alice).level == "friend"
    finally:
        two.alice.app.state.settings = settings


# --- review of slice 3 ---------------------------------------------------------------


def test_a_rotation_survives_a_failed_send_and_reuses_its_staged_keys(
    two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new keys are stored before any peer is told; a send that fails
    with anything doesn't stop the swap; a retry reuses the same keys."""
    from jarvis_core.federation import identity_for, stage_next_identity
    from jarvis_executor import federation_send

    _pair(two)
    with two.alice.factory() as db, db.begin():
        staged = stage_next_identity(db, two.alice.owner)
        again = stage_next_identity(db, two.alice.owner)
    assert staged.public == again.public  # reused, not regenerated

    def broken(*args: object, **kwargs: object) -> None:
        raise ValueError("not a WriteError")

    monkeypatch.setattr(federation_send, "_send_envelope", broken)
    r = two.alice.client.post("/federation/identity/rotate", headers=two.alice.auth)
    approval_id = uuid.UUID(r.json()["approval_id"])
    _approve(two.alice, approval_id)
    row = _run(two, two.alice, approval_id)
    assert row.exec_status == "executed" and row.exec_ref == "sent:0/1"
    with two.alice.factory() as db:
        now_keys = identity_for(db, two.alice.owner)
        assert now_keys is not None and now_keys.public == staged.public


def test_rotation_is_refused_while_a_pairing_is_pending(two: Two) -> None:
    _invite(two)
    _redeem(two, _invite(two))
    r = two.alice.client.post("/federation/identity/rotate", headers=two.alice.auth)
    assert r.status_code == 409 and r.json()["detail"] == "pairings_pending"


def test_an_expired_pairing_cant_be_accepted(two: Two) -> None:
    from datetime import UTC, datetime, timedelta

    _redeem(two, _invite(two))
    (bob_row,) = _pending(two.bob)
    r = _confirm(two, bob_row["number"])
    approval_id = uuid.UUID(r.json()["approval_id"])
    _approve(two.alice, approval_id)
    with two.alice.factory() as db, db.begin():
        peer = db.scalar(
            select(FederationPeer).where(FederationPeer.owner_id == two.alice.owner)
        )
        assert peer is not None
        peer.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    row = _run(two, two.alice, approval_id)
    assert row.exec_status == "refused" and row.exec_error == "no_pairing"
    assert _pending(two.bob)[0]["number"]  # Bob is still pending: nothing sent


def test_an_oversize_pairing_request_is_refused_before_reading(two: Two) -> None:
    r = two.alice.client.post(
        "/federation/pair",
        content=b"x" * 10_000,
        headers={"Host": ALICE_HOST, "X-Pair-MAC": "0" * 64},
    )
    assert r.status_code == 400 and r.json() == REFUSED


def test_a_non_ascii_number_is_refused_not_a_crash(two: Two) -> None:
    _redeem(two, _invite(two))
    r = _confirm(two, "Ff11Ff12Ff13Ff14Ff15Ff16")  # full-width digits
    assert r.status_code == 422


def test_an_unknown_lookup_still_does_the_mac_work(
    two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The timing floor hides most of it; this checks the work itself, so
    removing the dummy MAC would fail here."""
    from jarvis_core import federation_pairing

    calls: list[bytes] = []
    from jarvis_federation.pairing import mac_matches as real

    def counting(key: bytes, body: bytes, mac: str) -> bool:
        calls.append(key)
        return real(key, body, mac)

    monkeypatch.setattr(federation_pairing, "mac_matches", counting)
    body = json.dumps({"step": "commit", "lookup": "ZZZZ"}).encode()
    r = two.alice.client.post(
        "/federation/pair",
        content=body,
        headers={"Host": ALICE_HOST, "X-Pair-MAC": "0" * 64},
    )
    assert r.status_code == 400 and len(calls) == 1


def test_every_path_the_federation_node_is_trusted_on_is_served(two: Two) -> None:
    """Coordinator's re-review of #323: FEDERATION_PATHS (where the
    federation node's X-Forwarded-For is believed) names only routes the
    started app serves, so the list can't run ahead of the code."""
    served = set(two.alice.app.openapi()["paths"])  # as app.py enumerates
    assert served >= FEDERATION_PATHS, FEDERATION_PATHS - served


# --- OpenClaw advisory families (#450) ----------------------------------------


def _to_bob(two: Two, kind: str, payload: dict[str, Any]) -> Any:
    """An envelope from Alice's real keys and handle to Bob's pending
    pairing, as Alice's executor would send it, but with any payload."""
    bob_row = _peer(two.bob)
    with two.alice.factory() as db:
        from jarvis_core.federation import identity_for

        alice_keys = identity_for(db, two.alice.owner)
        assert alice_keys is not None
    with two.bob.factory() as db:
        from jarvis_core.federation import identity_for

        bob_keys = identity_for(db, two.bob.owner)
        assert bob_keys is not None
    wire = seal_envelope(
        kind=kind,
        payload=payload,
        sender=alice_keys,
        sender_handle=bob_row.their_handle,
        recipient=bob_keys.public,
        recipient_handle=bob_row.my_handle,
        now=int(time.time()),
    )
    rpc = {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": "1",
                "role": "agent",
                "parts": [{"data": {"envelope": base64.b64encode(wire).decode()}}],
            }
        },
    }
    return two.bob.client.post(
        "/federation/inbox", json=rpc, headers={"Host": BOB_HOST}
    )


def test_a_peer_cant_declare_its_own_level_when_accepting(two: Two) -> None:
    """OpenClaw GHSA-hf68-49fm-59cq / GHSA-gg9v-mgcp-v6m7 family: pairing
    that let the other side choose or widen its own scope. Here the inviter's
    acceptance carries ``level: partner``. Bob chose Friend when he redeemed;
    the acceptance is refused and the pairing stays pending at Friend.
    Control: the same acceptance without a level makes it active, still at
    the level Bob chose."""
    _redeem(two, _invite(two))
    assert (_peer(two.bob).status, _peer(two.bob).level) == ("pending", "friend")
    widened = _to_bob(two, "pair_accept", {"name": "Alice", "level": "partner"})
    assert widened.status_code == 400
    assert (_peer(two.bob).status, _peer(two.bob).level) == ("pending", "friend")
    ok = _to_bob(two, "pair_accept", {"name": "Alice"})
    assert ok.status_code == 200, ok.text
    assert (_peer(two.bob).status, _peer(two.bob).level) == ("active", "friend")


def test_only_the_owner_with_a_recent_passkey_can_make_an_invite(two: Two) -> None:
    """OpenClaw GHSA-xr4f-mjxj-w6w5 family: someone other than the owner
    could issue pairing codes. Here an invite needs the owner's own session
    and a recent passkey; a peer (or anyone) without a session gets 401.
    Control: the owner with a recent passkey gets one."""
    assert two.alice.client.post("/federation/invites").status_code == 401
    with two.alice.factory() as db:
        before = db.scalar(select(func.count()).select_from(FederationInvite))
    settings = two.alice.app.state.settings
    two.alice.app.state.settings = settings.model_copy(
        update={"step_up_window_seconds": 0}
    )
    try:
        r = two.alice.client.post("/federation/invites", headers=two.alice.auth)
        assert r.status_code == 403 and r.json()["detail"] == "step_up_required"
    finally:
        two.alice.app.state.settings = settings
    with two.alice.factory() as db:
        assert db.scalar(select(func.count()).select_from(FederationInvite)) == before
    assert _invite(two).startswith("jarvis")  # control


# --- the owner's messages (slice 4a) ------------------------------------------


def _write(side: Side, peer_id: uuid.UUID, text: str) -> Any:
    return side.client.post(
        f"/federation/peers/{peer_id}/messages", json={"text": text}, headers=side.auth
    )


def test_the_owner_writes_and_reads_messages_through_the_routes(two: Two) -> None:
    """Slice 4a: a message written in the app is a proposal; once approved it
    arrives in the peer's list as untrusted text, newest first."""
    _pair(two)
    bob_peer = _peer(two.bob)  # Alice, as Bob knows her
    for text in ("First", "Second"):
        r = _write(two.bob, bob_peer.id, text)
        assert r.status_code == 200, r.text
        approval_id = uuid.UUID(r.json()["approval_id"])
        with two.bob.factory() as db:
            card = db.get(Approval, approval_id)
            assert card is not None and card.exec_status == "none"  # not sent yet
        _approve(two.bob, approval_id)
        assert _run(two, two.bob, approval_id).exec_status == "executed"
    r = two.alice.client.get("/federation/messages", headers=two.alice.auth)
    assert r.status_code == 200, r.text
    got = r.json()
    assert [m["text"] for m in got] == ["Second", "First"]
    assert all(m["untrusted"] is True and m["peer_name"] == "Bob" for m in got), got
    one = two.alice.client.get(
        "/federation/messages",
        params={"before": got[0]["received_at"]},
        headers=two.alice.auth,
    ).json()
    assert [m["text"] for m in one] == ["First"]
    # Bob's own list holds only what he received: nothing.
    assert two.bob.client.get("/federation/messages", headers=two.bob.auth).json() == []


def test_messages_go_only_to_the_owners_own_active_peers(two: Two) -> None:
    redeemed = _redeem(two, _invite(two))
    assert redeemed.exec_status == "executed"
    pending = _peer(two.bob)
    assert pending.status == "pending"
    assert _write(two.bob, pending.id, "Too soon").status_code == 409
    # Another owner's peer id is not found.
    assert _write(two.alice, pending.id, "Not mine").status_code == 404
    assert _write(two.bob, uuid.uuid4(), "Nobody").status_code == 404
    # Blank text is refused before any proposal.
    assert _write(two.bob, pending.id, " ").status_code in (409, 422)
    # No session, no route.
    r = two.bob.client.post(
        f"/federation/peers/{pending.id}/messages", json={"text": "x"}
    )
    assert r.status_code == 401
    assert two.bob.client.get("/federation/messages").status_code == 401


def test_message_pages_keep_messages_with_the_same_time(
    two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #434: paging is a (received_at, id) keyset, so messages
    received at the same instant on a page boundary are neither skipped nor
    repeated."""
    import jarvis_core.federation_messages as fm

    _pair(two)
    peer = _peer(two.alice)  # Bob, as Alice knows him
    same = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    with two.alice.factory() as db:
        for n in range(5):
            db.add(
                PeerMessage(
                    owner_id=two.alice.owner,
                    peer_id=peer.id,
                    msg_id=f"same-{n}",
                    kind="message",
                    sent_at=same,
                    received_at=same,
                    body=json.dumps({"text": f"m{n}"}),
                    word_count=1,
                )
            )
        db.commit()
    monkeypatch.setattr(fm, "PAGE", 2)
    seen: list[str] = []
    params: dict[str, str] = {}
    for _ in range(5):
        page = two.alice.client.get(
            "/federation/messages", params=params, headers=two.alice.auth
        ).json()
        if not page:
            break
        seen += [m["id"] for m in page]
        params = {"before": page[-1]["received_at"], "before_id": page[-1]["id"]}
    assert len(seen) == 5 and len(set(seen)) == 5, seen


def test_writing_is_refused_up_front_when_federation_is_off(two: Two) -> None:
    """Review of #434: like the pairing routes, no card is made for a message
    that could never be sent."""
    _pair(two)
    peer = _peer(two.bob)

    def cards() -> int:
        with two.bob.factory() as db:
            return db.scalar(select(func.count()).select_from(Approval)) or 0

    before = cards()
    on = two.bob.app.state.settings
    two.bob.app.state.settings = on.model_copy(update={"federation_origin": None})
    try:
        r = _write(two.bob, peer.id, "Hello")
    finally:
        two.bob.app.state.settings = on
    assert (r.status_code, r.json()["detail"]) == (409, "federation_off")
    assert cards() == before
