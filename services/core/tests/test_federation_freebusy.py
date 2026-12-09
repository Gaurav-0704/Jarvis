"""Free/busy between paired assistants (Phase 10 slice 4c, D6, D7).

Unit tests for the blocks and the answer's strict shape, then two instances
(as in ``test_federation_two_instances``): Alice's real inbox, routes,
passkey approvals and executor; Bob is a paired identity whose envelopes the
test seals. Alice's answers reach Bob's real inbox through a test bridge
below the egress checks. Every refusal has its control.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx2
import pytest
from fastapi import FastAPI
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, SoftAuthenticator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import federation_freebusy
from jarvis_core.app import create_app
from jarvis_core.db.models import (
    Approval,
    CalendarEvent,
    FederationPeer,
    FreeBusyAnswer,
    PeerMessage,
    User,
    UserSettings,
)
from jarvis_core.federation import ensure_identity
from jarvis_core.federation_freebusy import busy_blocks, parse_answer
from jarvis_core.settings import Settings
from jarvis_executor import execute, execute_freebusy
from jarvis_executor.federation_send import FederationSender
from jarvis_federation.card import INBOX_PATH
from jarvis_federation.envelope import new_handle, seal_envelope
from jarvis_federation.keys import Identity
from jarvis_guardian import egress

ALICE_HOST = "alice-fed.tail1111.ts.net"
BOB_HOST = "bob-fed.tail2222.ts.net"
UTCZ = ZoneInfo("UTC")
H = 3600
Q = 900


def _ts(y: int, m: int, d: int, hh: int = 0, mm: int = 0, z: ZoneInfo = UTCZ) -> int:
    return int(datetime(y, m, d, hh, mm, tzinfo=z).timestamp())


# --- the blocks -----------------------------------------------------------------


def test_out_of_hours_is_busy_and_the_day_is_free() -> None:
    start = _ts(2026, 12, 9, 10)  # 10:00 on a day with hours 08:00-20:00
    blocks = busy_blocks(
        [], start=start, end=start + 2 * 24 * H, zone=UTCZ, day_start=480, day_end=1200
    )
    assert blocks == [
        (_ts(2026, 12, 9, 20), _ts(2026, 12, 10, 8)),
        (_ts(2026, 12, 10, 20), _ts(2026, 12, 11, 8)),
    ]


def test_an_event_is_rounded_out_to_the_quarter_hour() -> None:
    start = _ts(2026, 12, 9, 8)
    event = (
        datetime(2026, 12, 9, 10, 5, tzinfo=UTC),
        datetime(2026, 12, 9, 10, 50, tzinfo=UTC),
    )
    blocks = busy_blocks(
        [event], start=start, end=start + 12 * H, zone=UTCZ, day_start=480, day_end=1200
    )
    assert (_ts(2026, 12, 9, 10), _ts(2026, 12, 9, 11)) in blocks
    assert all(s % Q == 0 and e % Q == 0 for s, e in blocks)


def test_touching_and_overlapping_blocks_are_joined() -> None:
    start = _ts(2026, 12, 9, 8)
    events = [
        (datetime(2026, 12, 9, 9, tzinfo=UTC), datetime(2026, 12, 9, 10, tzinfo=UTC)),
        (datetime(2026, 12, 9, 10, tzinfo=UTC), datetime(2026, 12, 9, 11, tzinfo=UTC)),
        (
            datetime(2026, 12, 9, 10, 30, tzinfo=UTC),
            datetime(2026, 12, 9, 12, tzinfo=UTC),
        ),
        # Running into the evening joins the out-of-hours block.
        (datetime(2026, 12, 9, 19, tzinfo=UTC), datetime(2026, 12, 9, 20, tzinfo=UTC)),
    ]
    blocks = busy_blocks(
        events, start=start, end=start + 24 * H, zone=UTCZ, day_start=480, day_end=1200
    )
    assert blocks == [
        (_ts(2026, 12, 9, 9), _ts(2026, 12, 9, 12)),
        (_ts(2026, 12, 9, 19), start + 24 * H),
    ]


def test_events_outside_the_window_are_left_out() -> None:
    start = _ts(2026, 12, 9, 8)
    late = (
        datetime(2026, 12, 20, 9, tzinfo=UTC),
        datetime(2026, 12, 20, 10, tzinfo=UTC),
    )
    blocks = busy_blocks(
        [late], start=start, end=start + 6 * H, zone=UTCZ, day_start=480, day_end=1200
    )
    assert blocks == []


def test_the_owners_hours_are_wall_clock_across_a_clock_change() -> None:
    london = ZoneInfo("Europe/London")
    # The clocks go back on 2026-10-25: 08:00 local is 08:00 UTC that day,
    # 07:00 UTC the day before.
    start = _ts(2026, 10, 24, 12, z=london)
    blocks = busy_blocks(
        [],
        start=start,
        end=start + 2 * 24 * H,
        zone=london,
        day_start=480,
        day_end=1200,
    )
    assert blocks[0] == (
        _ts(2026, 10, 24, 20, z=london),
        _ts(2026, 10, 25, 8, z=london),
    )
    assert blocks[0][1] - blocks[0][0] == 13 * H  # the night is an hour longer


# --- the answer's shape ---------------------------------------------------------

NOW = datetime(2026, 12, 9, 10, tzinfo=UTC)
GOOD: dict[str, Any] = {
    "from": _ts(2026, 12, 9, 10),
    "to": _ts(2026, 12, 23, 10),
    "busy": [[_ts(2026, 12, 9, 20), _ts(2026, 12, 10, 8)]],
}


def test_a_well_formed_answer_parses() -> None:
    assert parse_answer(GOOD, NOW) == GOOD


@pytest.mark.parametrize(
    "change",
    [
        {"titles": ["Dentist"]},  # anything but times
        {"busy": [[_ts(2026, 12, 9, 20), _ts(2026, 12, 10, 8), "Dentist"]]},
        {"busy": [[_ts(2026, 12, 9, 20, 5), _ts(2026, 12, 10, 8)]]},  # off grid
        {"busy": [[_ts(2026, 12, 8, 20), _ts(2026, 12, 9, 8)]]},  # before the window
        {"busy": [[_ts(2026, 12, 10, 8), _ts(2026, 12, 9, 20)]]},  # backwards
        {"to": _ts(2027, 1, 9, 10)},  # more than 28 days
        {"from": _ts(2026, 11, 9, 10), "to": _ts(2026, 11, 10, 10), "busy": []},
        {"busy": [[True, _ts(2026, 12, 10, 8)]]},
        {"busy": [[_ts(2026, 12, 9, 11), _ts(2026, 12, 9, 12)]] * 2},  # out of order
    ],
)
def test_anything_but_the_strict_shape_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        parse_answer({**GOOD, **change}, NOW)


def test_too_many_blocks_are_refused() -> None:
    start = GOOD["from"]
    busy = [[start + i * 2 * Q, start + i * 2 * Q + Q] for i in range(401)]
    with pytest.raises(ValueError):
        parse_answer({**GOOD, "busy": busy}, NOW)
    assert parse_answer({**GOOD, "busy": busy[:400]}, NOW)["busy"] == busy[:400]


# --- two instances --------------------------------------------------------------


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
                settings = UserSettings(owner_id=alice_id)
                db.add(settings)
            settings.kill_switch = False
            settings.time_zone = "UTC"
            bob_id = uuid.uuid4()
            db.add(User(id=bob_id, owner_id=bob_id, display_name="Bob"))
            db.flush()
            alice_keys = ensure_identity(db, alice_id)
            bob_keys = ensure_identity(db, bob_id)
            mine = _peer(alice_id, a, b, BOB_HOST, bob_keys)
            theirs = _peer(bob_id, b, a, ALICE_HOST, alice_keys)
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


def _approve(p: Pair, approval_id: str) -> None:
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


def _share(p: Pair, peer: uuid.UUID | None = None, **rule: int) -> str:
    """Alice's standing approval for ``peer`` (Bob by default), signed."""
    r = p.alice.post(
        f"/federation/peers/{peer or p.alice_peer}/freebusy/standing",
        json=rule,
        headers=p.auth,
    )
    assert r.status_code == 200, r.text
    approval_id: str = r.json()["approval_id"]
    _approve(p, approval_id)
    return approval_id


def _wire(p: Pair, kind: str, payload: dict[str, Any], msg_id: str) -> bytes:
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


def _to_alice(p: Pair, kind: str, payload: dict[str, Any], msg_id: str) -> int:
    """Bob's instance sends Alice one envelope; Alice's real inbox opens it."""
    wire = _wire(p, kind, payload, msg_id)
    import base64

    body = {
        "jsonrpc": "2.0",
        "id": msg_id,
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": msg_id,
                "role": "agent",
                "parts": [{"data": {"envelope": base64.b64encode(wire).decode()}}],
            }
        },
    }
    r = p.alice.post(INBOX_PATH, json=body, headers={"Host": ALICE_HOST})
    return r.status_code


def _bob_asked(p: Pair) -> str:
    """Bob's executor sent Alice a query (as Bob's own approval would): the
    row Bob's inbox matches Alice's answer against. Returns its msg id."""
    query_id = uuid.uuid4()
    with p.factory() as db, db.begin():
        db.add(
            Approval(
                id=query_id,
                owner_id=p.bob_id,
                action="federation.freebusy_query",
                target=f"federation_peer:{p.bob_peer}",
                summary="Ask",
                risk="low",
                payload=json.dumps({"peer_id": str(p.bob_peer)}),
                status="approved",
                mode="once",
                exec_status="executed",
                exec_started_at=datetime.now(UTC),
            )
        )
    return query_id.hex


def _query(p: Pair, msg_id: str | None = None) -> uuid.UUID:
    """Bob asks Alice; returns the queued answer's id."""
    assert _to_alice(p, "freebusy_query", {}, msg_id or _bob_asked(p)) == 200
    with p.factory() as db:
        row = db.scalars(
            select(FreeBusyAnswer)
            .where(FreeBusyAnswer.owner_id == p.alice_id)
            .order_by(FreeBusyAnswer.created_at.desc())
        ).first()
        assert row is not None and row.status == "queued"
        return row.id


def _answer(p: Pair, answer_id: uuid.UUID) -> str:
    return execute_freebusy(p.factory, p.settings, answer_id, sender=p.bridge.sender())


def _bob_answers(p: Pair) -> list[dict[str, Any]]:
    with p.factory() as db:
        rows = db.scalars(
            select(PeerMessage).where(
                PeerMessage.owner_id == p.bob_id,
                PeerMessage.kind == "freebusy_answer",
            )
        ).all()
        return [json.loads(r.body) for r in rows]


def test_no_standing_approval_means_no_answer(pair: Pair) -> None:
    answer = _query(pair)
    assert _answer(pair, answer) == "refused:no_standing"
    assert pair.bridge.seen == []
    # Control: once Alice signs the rule, the next query is answered.
    _share(pair)
    assert _answer(pair, _query(pair)) == "sent"
    assert len(_bob_answers(pair)) == 1


def test_an_answer_holds_busy_times_only(pair: Pair) -> None:
    tomorrow = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) + timedelta(
        days=1
    )
    at_ten = tomorrow.replace(hour=10, minute=5)
    with pair.factory() as db, db.begin():
        db.add(
            CalendarEvent(
                owner_id=pair.alice_id,
                title="Secret dentist appointment",
                location="Harley Street",
                starts_at=at_ten,
                ends_at=at_ten + timedelta(minutes=45),
                status="confirmed",
            )
        )
        db.add(
            CalendarEvent(
                owner_id=pair.alice_id,
                title="Only an idea",
                starts_at=at_ten + timedelta(hours=4),
                ends_at=at_ten + timedelta(hours=5),
                status="proposed",
            )
        )
        db.add(
            CalendarEvent(
                owner_id=pair.alice_id,
                title="Called off",
                starts_at=at_ten + timedelta(hours=6),
                ends_at=at_ten + timedelta(hours=7),
                status="cancelled",
            )
        )
    _share(pair)
    assert _answer(pair, _query(pair)) == "sent"
    [sent] = _bob_answers(pair)
    assert set(sent) == {"from", "to", "busy"}
    assert sent["to"] - sent["from"] == 14 * 24 * H
    ten = int(at_ten.replace(minute=0).timestamp())
    assert [ten, ten + H] in sent["busy"]  # 10:05-10:50, rounded out
    # A proposed (tentative) event is busy: never freer than it is. A
    # cancelled one isn't.
    assert [ten + 4 * H, ten + 5 * H + Q] in sent["busy"]  # 14:05-15:05
    assert not any(s < ten + 7 * H and e > ten + 6 * H + Q for s, e in sent["busy"])
    wire = json.dumps(sent)
    assert "dentist" not in wire.lower() and "Harley" not in wire


def test_the_daily_cap_holds(pair: Pair) -> None:
    _share(pair, max_per_day=1)
    assert _answer(pair, _query(pair)) == "sent"  # control
    assert _answer(pair, _query(pair)) == "refused:cap_per_day"
    assert len(_bob_answers(pair)) == 1


def test_a_rule_for_another_peer_answers_no_one_else(pair: Pair) -> None:
    carol = Identity.generate()
    with pair.factory() as db, db.begin():
        row = _peer(
            pair.alice_id, new_handle(), new_handle(), "carol.tail3.ts.net", carol
        )
        db.add(row)
        db.flush()
        carol_peer = row.id
    _share(pair, carol_peer)
    assert _answer(pair, _query(pair)) == "refused:no_standing"
    assert pair.bridge.seen == []


def test_a_withdrawn_rule_answers_nothing(pair: Pair) -> None:
    _share(pair)
    r = pair.alice.delete(
        f"/federation/peers/{pair.alice_peer}/freebusy/standing", headers=pair.auth
    )
    assert r.status_code == 204
    assert _answer(pair, _query(pair)) == "refused:no_standing"
    # Flipping the row back doesn't revive it: the signature is gone, and
    # the trusted withdrawal entry refuses it for good.
    with pair.factory() as db, db.begin():
        row = db.scalars(
            select(Approval).where(Approval.action == "federation.freebusy_answer")
        ).one()
        row.status = "approved"
    assert _answer(pair, _query(pair)) == "refused:not_approved"
    assert pair.bridge.seen == []


def test_the_kill_switch_stops_answers(pair: Pair) -> None:
    _share(pair)
    with pair.factory() as db, db.begin():
        db.scalars(
            select(UserSettings).where(UserSettings.owner_id == pair.alice_id)
        ).one().kill_switch = True
    assert _answer(pair, _query(pair)) == "refused:kill_switch"
    assert pair.bridge.seen == []


def test_an_edited_rule_is_refused(pair: Pair) -> None:
    approval_id = _share(pair, max_per_day=1)
    with pair.factory() as db, db.begin():
        row = db.get(Approval, uuid.UUID(approval_id))
        assert row is not None
        row.payload = (row.payload or "").replace('"max_per_day":1', '"max_per_day":10')
    assert _answer(pair, _query(pair)) == "refused:payload_changed"


def test_unpairing_withdraws_the_rule(pair: Pair) -> None:
    approval_id = _share(pair)
    r = pair.alice.delete(f"/federation/peers/{pair.alice_peer}", headers=pair.auth)
    assert r.status_code == 204
    with pair.factory() as db:
        row = db.get(Approval, uuid.UUID(approval_id))
        assert row is not None and row.status == "rejected" and row.assertion is None


def test_the_owner_sees_the_rule_and_the_daily_count(pair: Pair) -> None:
    url = f"/federation/peers/{pair.alice_peer}/freebusy"
    assert pair.alice.get(url, headers=pair.auth).json()["standing"] is None
    _share(pair, days=7, day_start=540, day_end=1020)
    assert _answer(pair, _query(pair)) == "sent"
    body = pair.alice.get(url, headers=pair.auth).json()
    assert body["standing"]["status"] == "approved"
    assert (body["standing"]["days"], body["standing"]["day_start"]) == (7, 540)
    assert (body["answered_today"], body["refused_today"]) == (1, 0)


def test_a_bad_rule_is_refused_up_front(pair: Pair) -> None:
    url = f"/federation/peers/{pair.alice_peer}/freebusy/standing"
    for rule in ({"day_start": 485}, {"day_start": 1200, "day_end": 480}, {"days": 29}):
        r = pair.alice.post(url, json=rule, headers=pair.auth)
        assert r.status_code == 422, rule
    assert pair.alice.post(url, json={}, headers=pair.auth).status_code == 200


def test_another_owners_peer_is_not_found(pair: Pair) -> None:
    url = f"/federation/peers/{pair.bob_peer}/freebusy"
    assert pair.alice.get(url, headers=pair.auth).status_code == 404
    assert pair.alice.post(url + "/query", headers=pair.auth).status_code == 404
    assert (
        pair.alice.post(url + "/standing", json={}, headers=pair.auth).status_code
        == 404
    )


# --- asking ---------------------------------------------------------------------


def _alice_asks(p: Pair) -> uuid.UUID:
    r = p.alice.post(f"/federation/peers/{p.alice_peer}/freebusy/query", headers=p.auth)
    assert r.status_code == 200, r.text
    approval_id = r.json()["approval_id"]
    _approve(p, approval_id)
    outcome = execute(
        p.factory, p.settings, uuid.UUID(approval_id), sender=p.bridge.sender()
    )
    assert outcome == "executed", outcome
    return uuid.UUID(approval_id)


def _good_answer() -> dict[str, Any]:
    start = int(datetime.now(UTC).timestamp()) // Q * Q
    return {"from": start, "to": start + 24 * H, "busy": [[start + H, start + 2 * H]]}


def test_alice_asks_with_a_signed_query_and_bob_gets_it(pair: Pair) -> None:
    _alice_asks(pair)
    with pair.factory() as db:
        [query] = db.scalars(
            select(PeerMessage).where(PeerMessage.owner_id == pair.bob_id)
        ).all()
        assert query.kind == "freebusy_query"
        # Bob's side queues an answer, which its own executor will check.
        answer = db.scalars(
            select(FreeBusyAnswer).where(FreeBusyAnswer.owner_id == pair.bob_id)
        ).one()
        assert answer.status == "queued"


def test_nothing_is_asked_without_a_signed_approval(pair: Pair) -> None:
    r = pair.alice.post(
        f"/federation/peers/{pair.alice_peer}/freebusy/query", headers=pair.auth
    )
    approval_id = uuid.UUID(r.json()["approval_id"])
    outcome = execute(
        pair.factory, pair.settings, approval_id, sender=pair.bridge.sender()
    )
    assert outcome.startswith("refused:")
    assert pair.bridge.seen == []


def test_an_answer_to_alices_query_is_shown_with_its_source(pair: Pair) -> None:
    asked = _alice_asks(pair)
    body = _good_answer()
    assert _to_alice(pair, "freebusy_answer", body, asked.hex) == 200
    got = pair.alice.get(
        f"/federation/peers/{pair.alice_peer}/freebusy", headers=pair.auth
    ).json()["latest"]
    assert got["ref"].startswith("peer_message:")
    assert len(got["busy"]) == 1
    # Once only: a second answer to the same query is refused.
    assert _to_alice(pair, "freebusy_answer", body, asked.hex) == 400


def test_an_unasked_answer_is_refused(pair: Pair) -> None:
    assert _to_alice(pair, "freebusy_answer", _good_answer(), uuid.uuid4().hex) == 400
    with pair.factory() as db:
        assert (
            db.scalars(
                select(PeerMessage).where(PeerMessage.owner_id == pair.alice_id)
            ).all()
            == []
        )


def test_an_answer_with_anything_but_times_is_refused(pair: Pair) -> None:
    asked = _alice_asks(pair)
    sneaky = {**_good_answer(), "titles": ["Dentist"]}
    assert _to_alice(pair, "freebusy_answer", sneaky, asked.hex) == 400
    # Control: the same answer without the extra key is accepted (for a new
    # query: the refused envelope's id is spent).
    again = _alice_asks(pair)
    assert _to_alice(pair, "freebusy_answer", _good_answer(), again.hex) == 200


def test_a_query_with_a_payload_is_refused(pair: Pair) -> None:
    assert (
        _to_alice(pair, "freebusy_query", {"want": "titles"}, uuid.uuid4().hex) == 400
    )
    assert _to_alice(pair, "freebusy_query", {}, uuid.uuid4().hex) == 200  # control


# --- review of slice 4c ---------------------------------------------------------


def test_a_whole_day_rule_has_no_out_of_hours_blocks() -> None:
    start = _ts(2026, 12, 9, 10)
    blocks = busy_blocks(
        [], start=start, end=start + 3 * 24 * H, zone=UTCZ, day_start=0, day_end=1440
    )
    assert blocks == []


def test_a_quarter_hour_offset_zone_stays_on_the_grid() -> None:
    kathmandu = ZoneInfo("Asia/Kathmandu")  # UTC+05:45
    start = _ts(2026, 12, 9, 12, z=kathmandu) // Q * Q
    blocks = busy_blocks(
        [],
        start=start,
        end=start + 2 * 24 * H,
        zone=kathmandu,
        day_start=480,
        day_end=1200,
    )
    assert blocks[0] == (
        _ts(2026, 12, 9, 20, z=kathmandu),
        _ts(2026, 12, 10, 8, z=kathmandu),
    )
    assert all(s % Q == 0 and e % Q == 0 for s, e in blocks)


def _set(p: Pair, **flags: Any) -> None:
    with p.factory() as db, db.begin():
        row = db.scalars(
            select(UserSettings).where(UserSettings.owner_id == p.alice_id)
        ).one()
        for name, value in flags.items():
            setattr(row, name, value)


def test_stop_all_and_the_kill_switch_stop_answers_until_cleared(pair: Pair) -> None:
    _share(pair)
    _set(pair, outbound_stopped=True)
    assert _answer(pair, _query(pair)) == "refused:outbound_stopped"
    _set(pair, outbound_stopped=False, kill_switch=True)
    assert _answer(pair, _query(pair)) == "refused:kill_switch"
    _set(pair, kill_switch=False)
    assert _answer(pair, _query(pair)) == "sent"  # control


def test_a_rule_lasts_a_year_from_signing(pair: Pair) -> None:
    approval_id = uuid.UUID(_share(pair))
    with pair.factory() as db, db.begin():
        row = db.get(Approval, approval_id)
        assert row is not None and row.decided_at is not None
        signed = row.decided_at
        row.decided_at = signed - timedelta(days=366)
    assert _answer(pair, _query(pair)) == "refused:expired"
    url = f"/federation/peers/{pair.alice_peer}/freebusy"
    assert pair.alice.get(url, headers=pair.auth).json()["standing"] is None
    with pair.factory() as db, db.begin():
        row = db.get(Approval, approval_id)
        assert row is not None
        row.decided_at = signed
    assert _answer(pair, _query(pair)) == "sent"  # control: within its year
    assert pair.alice.get(url, headers=pair.auth).json()["standing"] is not None


def test_the_signed_card_expiry_caps_the_year(pair: Pair) -> None:
    approval_id = uuid.UUID(_share(pair))
    with pair.factory() as db, db.begin():
        row = db.get(Approval, approval_id)
        assert row is not None and row.expires_at is not None
        # The card itself lives a week, like any proposal.
        assert row.expires_at - datetime.now(UTC) < timedelta(days=8)
        # A signed expiry over a year ago ends it, whatever decided_at says.
        row.expires_at = datetime.now(UTC) - timedelta(days=366)
    assert _answer(pair, _query(pair)) == "refused:expired"
    _share(pair)
    assert _answer(pair, _query(pair)) == "sent"  # control: a new rule


def test_an_edited_rule_answers_again_once_restored(pair: Pair) -> None:
    approval_id = uuid.UUID(_share(pair, max_per_day=1))
    with pair.factory() as db, db.begin():
        row = db.get(Approval, approval_id)
        assert row is not None
        signed = row.payload or ""
        row.payload = signed.replace('"max_per_day":1', '"max_per_day":10')
    assert _answer(pair, _query(pair)) == "refused:payload_changed"
    with pair.factory() as db, db.begin():
        row = db.get(Approval, approval_id)
        assert row is not None
        row.payload = signed
    assert _answer(pair, _query(pair)) == "sent"  # control


def test_a_stale_query_is_not_answered(pair: Pair) -> None:
    _share(pair)
    old = _query(pair)
    with pair.factory() as db, db.begin():
        answer = db.get(FreeBusyAnswer, old)
        assert answer is not None
        query = db.get(PeerMessage, answer.query_id)
        assert query is not None
        query.received_at = datetime.now(UTC) - timedelta(days=2)
    assert _answer(pair, old) == "refused:stale"
    assert _answer(pair, _query(pair)) == "sent"  # control


def test_too_many_events_refuse_rather_than_show_free(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jarvis_executor import freebusy as executor_freebusy

    monkeypatch.setattr(executor_freebusy, "MAX_EVENTS", 1)
    _share(pair)
    soon = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) + timedelta(
        days=1
    )
    with pair.factory() as db, db.begin():
        db.add(
            CalendarEvent(
                owner_id=pair.alice_id,
                title="a",
                starts_at=soon,
                ends_at=soon + timedelta(hours=1),
                status="confirmed",
            )
        )
    assert _answer(pair, _query(pair)) == "sent"  # control: one is fine
    with pair.factory() as db, db.begin():
        db.add(
            CalendarEvent(
                owner_id=pair.alice_id,
                title="b",
                starts_at=soon + timedelta(hours=2),
                ends_at=soon + timedelta(hours=3),
                status="confirmed",
            )
        )
    assert _answer(pair, _query(pair)) == "refused:too_many_events"


def test_an_interrupted_answer_is_swept_as_failed(pair: Pair) -> None:
    from jarvis_executor import sweep_answers

    answer_id = _query(pair)
    with pair.factory() as db, db.begin():
        answer = db.get(FreeBusyAnswer, answer_id)
        assert answer is not None
        answer.status = "sending"
        answer.started_at = datetime.now(UTC) - timedelta(hours=2)
    fresh = _query(pair)
    with pair.factory() as db, db.begin():
        answer = db.get(FreeBusyAnswer, fresh)
        assert answer is not None
        answer.status = "sending"
        answer.started_at = datetime.now(UTC)  # control: not stale yet
    now = datetime.now(UTC)
    assert sweep_answers(pair.factory, older_than=timedelta(hours=1), now=now) == 1
    with pair.factory() as db:
        swept = db.get(FreeBusyAnswer, answer_id)
        assert swept is not None
        assert (swept.status, swept.reason) == ("failed", "interrupted")


def test_an_answer_is_accepted_while_the_query_is_still_being_sent(pair: Pair) -> None:
    asked = _alice_asks(pair)
    with pair.factory() as db, db.begin():
        row = db.get(Approval, asked)
        assert row is not None
        row.exec_status = "executing"  # the peer answered before the commit
    assert _to_alice(pair, "freebusy_answer", _good_answer(), asked.hex) == 200


def test_an_answer_to_a_query_sent_to_someone_else_is_refused(pair: Pair) -> None:
    carol = Identity.generate()
    with pair.factory() as db, db.begin():
        row = _peer(
            pair.alice_id, new_handle(), new_handle(), "carol.tail3.ts.net", carol
        )
        db.add(row)
        db.flush()
        carol_peer = row.id
    asked = _alice_asks(pair)  # to Bob
    with pair.factory() as db, db.begin():
        query = db.get(Approval, asked)
        assert query is not None
        # The same query, as if it had been sent to Carol instead.
        query.payload = json.dumps({"peer_id": str(carol_peer)})
    assert _to_alice(pair, "freebusy_answer", _good_answer(), asked.hex) == 400
    again = _alice_asks(pair)
    assert (
        _to_alice(pair, "freebusy_answer", _good_answer(), again.hex) == 200
    )  # control


def test_the_peer_unpairing_withdraws_the_rule(pair: Pair) -> None:
    approval_id = _share(pair)
    assert _to_alice(pair, "unpaired", {}, uuid.uuid4().hex) == 200
    with pair.factory() as db:
        row = db.get(Approval, uuid.UUID(approval_id))
        assert row is not None and row.status == "rejected" and row.assertion is None


def test_the_same_answer_job_run_twice_sends_once(pair: Pair) -> None:
    _share(pair)
    answer_id = _query(pair)
    assert _answer(pair, answer_id) == "sent"
    assert _answer(pair, answer_id) == "already:sent"
    assert len(_bob_answers(pair)) == 1


def test_withdrawing_while_an_answer_is_sending(pair: Pair) -> None:
    """The answer already cleared to send completes; the next is refused."""
    _share(pair)
    original = pair.bridge.handle

    def withdraw_mid_send(request: httpx2.Request) -> httpx2.Response:
        r = pair.alice.delete(
            f"/federation/peers/{pair.alice_peer}/freebusy/standing", headers=pair.auth
        )
        assert r.status_code == 204
        return original(request)

    pair.bridge.handle = withdraw_mid_send  # type: ignore[method-assign]
    assert _answer(pair, _query(pair)) == "sent"
    pair.bridge.handle = original  # type: ignore[method-assign]
    assert _answer(pair, _query(pair)) == "refused:no_standing"
    assert len(_bob_answers(pair)) == 1


def test_our_own_answer_is_checked_before_it_leaves(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jarvis_executor import freebusy as executor_freebusy

    real = federation_freebusy.answer_payload
    _share(pair)
    monkeypatch.setattr(
        executor_freebusy,
        "answer_payload",
        lambda *a: {**real(*a), "titles": ["Dentist"]},
    )
    assert _answer(pair, _query(pair)) == "refused:bad_answer"
    assert pair.bridge.seen == []
    monkeypatch.setattr(executor_freebusy, "answer_payload", real)
    assert _answer(pair, _query(pair)) == "sent"  # control


def test_a_second_answer_to_the_same_query_is_refused_as_answered(pair: Pair) -> None:
    from jarvis_core.db.models import FederationSeenMessage
    from jarvis_core.federation_inbox import receive
    from jarvis_federation.envelope import Refused

    asked = _alice_asks(pair)
    assert _to_alice(pair, "freebusy_answer", _good_answer(), asked.hex) == 200
    # Past the replay window the seen id is forgotten; the stored answer
    # still refuses a second one.
    with pair.factory() as db, db.begin():
        db.query(FederationSeenMessage).delete()
    with pytest.raises(Refused) as refused:
        receive(
            pair.factory,
            _wire(pair, "freebusy_answer", _good_answer(), asked.hex),
            datetime.now(UTC),
        )
    assert refused.value.code == "answered"
