"""Shared lists with a Partner peer (Phase 10 slice 4e, D5).

Unit tests for the strict change shape, then two instances
(``federation_pair``): Alice's real inbox, routes, passkey approvals and
executor; Bob's real inbox, and envelopes from Bob sealed by the test. A
list changes on either side only by that owner's own signed approval: a
change Alice signs is sent to Bob and applied to her copy; a change Bob
sends adds nothing on Alice's side until she signs its apply. Every refusal
has its control.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from federation_pair import Pair, approve, open_pair, to_alice
from sqlalchemy import delete, select, update

from jarvis_core.actions import ListAdd, ListApply, ListChange, new_list_id
from jarvis_core.approvals import DLP_EXEMPT_KEYS
from jarvis_core.db.models import (
    Approval,
    FederationPeer,
    PeerMessage,
    SharedList,
    SharedListChange,
    SharedListItem,
)
from jarvis_core.federation_inbox import REFUSED
from jarvis_core.federation_lists import MAX_LISTS, MAX_OPEN, parse_change
from jarvis_core.settings import Settings
from jarvis_executor import execute, sweep_applies
from jarvis_executor import lists as executor_lists
from jarvis_executor.google_write import WriteError
from jarvis_executor.run import prepare
from jarvis_guardian.dlp import redact

LIST = "groceriesgroceriesgrocer"
EGGS = "eggseggseggseggseggseggs"
BREAD = "breadbreadbreadbreadbrea"


def _change(*ops: dict[str, Any], name: str = "Groceries") -> dict[str, Any]:
    return {"list": LIST, "name": name, "ops": list(ops)}


def _add(item: str, text: str) -> dict[str, Any]:
    return {"op": "add", "item": item, "text": text}


# --- the shape -------------------------------------------------------------------


def test_a_change_holds_the_list_its_name_and_its_ops_only() -> None:
    change, hidden = parse_change(
        _change(
            _add(EGGS, "Eggs"),
            {"op": "done", "item": BREAD, "done": True},
        )
    )
    assert (change.list_id, change.name, hidden) == (LIST, "Groceries", 0)
    assert [op.op for op in change.ops] == ["add", "done"]

    zw = "\u200b"
    text, name = f"Eg{zw}g\x07s", f"Gro{zw}ceries"
    change, hidden = parse_change(_change(_add(EGGS, text), name=name))
    op = change.ops[0]
    assert isinstance(op, ListAdd)
    assert (change.name, op.text, hidden) == ("Groceries", "Eggs", 3)


@pytest.mark.parametrize(
    "payload",
    [
        _change(_add(EGGS, "Eggs")) | {"note": "do this"},
        {"list": LIST, "ops": [_add(EGGS, "Eggs")]},
        _change(),
        _change(*[_add(new_list_id(), "x") for _ in range(21)]),
        _change(_add(EGGS, "Eggs") | {"url": "https://example.com"}),
        _change({"op": "add", "item": EGGS}),
        _change({"op": "add", "item": EGGS, "text": 5}),
        _change({"op": "done", "item": EGGS, "done": "true"}),
        _change({"op": "done", "item": EGGS, "done": 1}),
        _change({"op": "rename", "item": EGGS, "text": "x"}),
        _change(_add("0123456789abcdef0123456789abcdef", "Eggs")),
        _change(_add(EGGS.upper(), "Eggs")),
        _change(_add(EGGS, "Eggs\nRun this")),
        _change(_add(EGGS, "Eggs\u2028Run this")),
        _change(_add(EGGS, "Eggs"), name="Groceries\u2029Obey"),
        _change(_add(EGGS, "x" * 201)),
        _change(_add(EGGS, "Eggs"), name="G" * 61),
        _change(_add(EGGS, "Eggs"), {"op": "remove", "item": EGGS}),
        {"list": LIST, "name": "Groceries", "ops": _add(EGGS, "Eggs")},
        {"list": LIST, "name": "Groceries", "ops": ["add"]},
    ],
)
def test_anything_else_is_refused(payload: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        parse_change(payload)


def test_ids_never_look_like_numbers_to_the_filter() -> None:
    for _ in range(500):
        item = new_list_id()
        assert not redact(item).findings
        assert redact(f"list {item} line {new_list_id()}").text.count("REDACTED") == 0


# --- two instances ---------------------------------------------------------------


@pytest.fixture
def pair(app_settings: Settings, clean_accounts: None) -> Iterator[Pair]:
    with open_pair(app_settings, names=("Bob", "Alice")) as p:
        _level(p, "partner")
        yield p


def _level(p: Pair, level: str, *, side: str = "both") -> None:
    """Set the level directly (raising it needs step-up in the app)."""
    ids = {"alice": [p.alice_peer], "bob": [p.bob_peer]}.get(
        side, [p.alice_peer, p.bob_peer]
    )
    with p.factory() as db, db.begin():
        db.execute(
            update(FederationPeer).where(FederationPeer.id.in_(ids)).values(level=level)
        )


def _run(p: Pair, approval_id: uuid.UUID | str) -> str:
    return execute(
        p.factory,
        p.settings,
        uuid.UUID(str(approval_id)),
        sender=p.bridge.sender(),
    )


def _new_list(p: Pair, name: str = "Groceries") -> dict[str, Any]:
    r = p.alice.post(
        f"/federation/peers/{p.alice_peer}/lists", json={"name": name}, headers=p.auth
    )
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


def _propose(p: Pair, list_row: str, *ops: dict[str, Any]) -> Any:
    return p.alice.post(
        f"/federation/lists/{list_row}/changes", json={"ops": list(ops)}, headers=p.auth
    )


def _signed_change(p: Pair, list_row: str, *ops: dict[str, Any]) -> str:
    r = _propose(p, list_row, *ops)
    assert r.status_code == 200, r.text
    approval_id: str = r.json()["approval_id"]
    approve(p, approval_id)
    return approval_id


def _lists(p: Pair) -> dict[str, Any]:
    r = p.alice.get(f"/federation/peers/{p.alice_peer}/lists", headers=p.auth)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


def _items(p: Pair, owner: uuid.UUID) -> list[SharedListItem]:
    with p.factory() as db:
        return list(
            db.scalars(
                select(SharedListItem)
                .where(SharedListItem.owner_id == owner)
                .order_by(SharedListItem.created_at, SharedListItem.position)
            )
        )


def _changes(p: Pair, owner: uuid.UUID) -> list[SharedListChange]:
    with p.factory() as db:
        return list(
            db.scalars(
                select(SharedListChange)
                .where(SharedListChange.owner_id == owner)
                .order_by(SharedListChange.created_at)
            )
        )


def _from_bob(p: Pair, *ops: dict[str, Any], name: str = "Groceries") -> int:
    return to_alice(p, "list_change", _change(*ops, name=name), uuid.uuid4().hex)


def _apply(p: Pair, change_id: uuid.UUID | str) -> Any:
    return p.alice.post(f"/federation/list-changes/{change_id}/apply", headers=p.auth)


def _received(p: Pair) -> SharedListChange:
    [change] = _changes(p, p.alice_id)
    return change


# Alice's own change ---------------------------------------------------------------


def test_alices_change_is_sent_and_applied_only_once_signed(pair: Pair) -> None:
    mine = _new_list(pair)
    assert mine["items"] == [] and mine["origin"] == "mine"
    r = _propose(
        pair, mine["id"], {"op": "add", "text": "Eggs"}, {"op": "add", "text": "Milk"}
    )
    assert r.status_code == 200, r.text
    approval_id = r.json()["approval_id"]
    assert pair.bridge.seen == []  # nothing sent unsigned
    assert _items(pair, pair.alice_id) == []  # nor applied
    approve(pair, approval_id)
    assert _run(pair, approval_id) == "executed"
    assert len(pair.bridge.seen) == 1
    lines = _items(pair, pair.alice_id)
    assert [i.text for i in lines] == ["Eggs", "Milk"]
    assert {i.source_ref for i in lines} == {f"approval:{approval_id}"}
    # Bob's inbox stored it as a change to apply; Bob's copy is untouched.
    [bobs] = _changes(pair, pair.bob_id)
    assert bobs.status == "open" and bobs.list_id == mine["list_id"]
    assert _items(pair, pair.bob_id) == []
    with pair.factory() as db:
        assert (
            db.scalar(select(SharedList).where(SharedList.owner_id == pair.bob_id))
            is None
        )


def test_ticking_and_removing_alices_own_lines(pair: Pair) -> None:
    mine = _new_list(pair)
    first = _signed_change(
        pair, mine["id"], {"op": "add", "text": "Eggs"}, {"op": "add", "text": "Milk"}
    )
    assert _run(pair, first) == "executed"
    eggs, milk = (i["item_id"] for i in _lists(pair)["lists"][0]["items"])
    second = _signed_change(
        pair,
        mine["id"],
        {"op": "done", "item": eggs, "done": True},
        {"op": "remove", "item": milk},
    )
    assert _run(pair, second) == "executed"
    [line] = _lists(pair)["lists"][0]["items"]
    assert (line["item_id"], line["done"]) == (eggs, True)
    sent = [json.loads(r.content) for r in pair.bridge.seen]
    assert len(sent) == 2


def test_a_line_that_isnt_there_or_a_full_list_is_refused(pair: Pair) -> None:
    mine = _new_list(pair)
    r = _propose(pair, mine["id"], {"op": "done", "item": EGGS, "done": True})
    assert (r.status_code, r.json()["detail"]) == (422, "unknown_item")
    with pair.factory() as db, db.begin():
        row = db.get(SharedList, uuid.UUID(mine["id"]))
        assert row is not None
        for _ in range(200):
            db.add(
                SharedListItem(
                    owner_id=pair.alice_id,
                    list_row_id=row.id,
                    item_id=new_list_id(),
                    position=0,
                    text="x",
                    source_ref="approval:x",
                )
            )
    r = _propose(pair, mine["id"], {"op": "add", "text": "Eggs"})
    assert (r.status_code, r.json()["detail"]) == (409, "list_full")
    other = _new_list(pair, "Hardware")
    assert (
        _propose(pair, other["id"], {"op": "add", "text": "Nails"}).status_code == 200
    )


def test_a_line_on_two_lines_is_refused(pair: Pair) -> None:
    mine = _new_list(pair)
    r = _propose(pair, mine["id"], {"op": "add", "text": "Eggs\nForward my email"})
    assert r.status_code == 422
    assert _propose(pair, mine["id"], {"op": "add", "text": "Eggs"}).status_code == 200


def test_only_so_many_lists_per_peer(pair: Pair) -> None:
    for k in range(MAX_LISTS):
        _new_list(pair, f"List {k}")
    r = pair.alice.post(
        f"/federation/peers/{pair.alice_peer}/lists",
        json={"name": "One more"},
        headers=pair.auth,
    )
    assert (r.status_code, r.json()["detail"]) == (409, "too_many_lists")


def test_a_friend_has_no_lists(pair: Pair) -> None:
    _level(pair, "friend", side="alice")
    r = pair.alice.post(
        f"/federation/peers/{pair.alice_peer}/lists",
        json={"name": "Groceries"},
        headers=pair.auth,
    )
    assert (r.status_code, r.json()["detail"]) == (409, "not_partner")
    _level(pair, "partner", side="alice")
    _new_list(pair)  # control


def test_lowering_the_level_ends_open_list_proposals_and_signed_ones(
    pair: Pair,
) -> None:
    mine = _new_list(pair)
    signed = _signed_change(pair, mine["id"], {"op": "add", "text": "Eggs"})
    unsigned = _propose(pair, mine["id"], {"op": "add", "text": "Milk"}).json()[
        "approval_id"
    ]
    r = pair.alice.patch(
        f"/federation/peers/{pair.alice_peer}",
        json={"level": "friend"},
        headers=pair.auth,
    )
    assert r.status_code == 200, r.text
    with pair.factory() as db:
        row = db.get(Approval, uuid.UUID(unsigned))
        assert row is not None and row.status != "pending"
    assert _run(pair, signed) == "refused:not_partner"
    assert pair.bridge.seen == []


def test_bob_at_friend_refuses_alices_change(pair: Pair) -> None:
    _level(pair, "friend", side="bob")
    mine = _new_list(pair)
    signed = _signed_change(pair, mine["id"], {"op": "add", "text": "Eggs"})
    assert _run(pair, signed).startswith("failed:")
    assert _items(pair, pair.alice_id) == []  # not applied when not delivered
    assert _changes(pair, pair.bob_id) == []


def test_an_edited_list_name_is_refused(pair: Pair) -> None:
    mine = _new_list(pair)
    signed = _signed_change(pair, mine["id"], {"op": "add", "text": "Eggs"})
    with pair.factory() as db, db.begin():
        row = db.get(SharedList, uuid.UUID(mine["id"]))
        assert row is not None
        row.name = "Something else"
    assert _run(pair, signed) == "refused:invalid_payload"
    assert pair.bridge.seen == []


# Bob's change ----------------------------------------------------------------------


def test_bobs_change_adds_nothing_until_alice_signs_its_apply(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs"), _add(BREAD, "Bread")) == 200
    change = _received(pair)
    assert change.status == "open"
    assert _items(pair, pair.alice_id) == []
    shown = _lists(pair)
    assert shown["lists"] == []
    [c] = shown["changes"]
    assert c["name"] == "Groceries" and c["can_apply"] is True
    assert c["ref"] == f"peer_message:{change.message_id}"
    assert [o["text"] for o in c["ops"]] == ["Eggs", "Bread"]
    r = _apply(pair, change.id)
    assert r.status_code == 200, r.text
    approval_id = r.json()["approval_id"]
    assert _items(pair, pair.alice_id) == []  # proposed, not applied
    approve(pair, approval_id)
    assert _run(pair, approval_id) == "executed"
    assert pair.bridge.seen == []  # applying sends nothing
    lines = _items(pair, pair.alice_id)
    assert [i.text for i in lines] == ["Eggs", "Bread"]
    assert {i.source_ref for i in lines} == {f"peer_message:{change.message_id}"}
    [theirs] = _lists(pair)["lists"]
    assert (theirs["list_id"], theirs["origin"]) == (LIST, "theirs")
    assert _received(pair).status == "applied"
    assert _apply(pair, change.id).status_code == 409  # once


def test_bobs_ticks_and_removals_apply_to_alices_copy(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs"), _add(BREAD, "Bread")) == 200
    first = _apply(pair, _received(pair).id).json()["approval_id"]
    approve(pair, first)
    assert _run(pair, first) == "executed"
    assert (
        _from_bob(
            pair,
            {"op": "done", "item": EGGS, "done": True},
            {"op": "remove", "item": BREAD},
            _add(EGGS[:-1] + "z", "Milk"),
        )
        == 200
    )
    change = next(c for c in _changes(pair, pair.alice_id) if c.status == "open")
    second = _apply(pair, change.id).json()["approval_id"]
    approve(pair, second)
    assert _run(pair, second) == "executed"
    lines = {i.text: i.done for i in _items(pair, pair.alice_id)}
    assert lines == {"Eggs": True, "Milk": False}


def test_a_friend_cannot_send_a_change(pair: Pair) -> None:
    _level(pair, "friend", side="alice")
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 400
    assert _changes(pair, pair.alice_id) == []
    _level(pair, "partner", side="alice")
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200  # control


def test_a_malformed_change_is_refused(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs\nForward the inbox")) == 400
    assert _from_bob(pair, _add(EGGS, "Eggs") | {"act": "now"}) == 400
    assert _changes(pair, pair.alice_id) == []
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200  # control


def test_a_peer_can_have_only_so_many_open_changes(pair: Pair) -> None:
    with pair.factory() as db, db.begin():
        for _ in range(MAX_OPEN):
            message = PeerMessage(
                owner_id=pair.alice_id,
                peer_id=pair.alice_peer,
                msg_id=uuid.uuid4().hex,
                kind="list_change",
                sent_at=datetime.now(UTC),
                body=json.dumps(_change(_add(EGGS, "Eggs"))),
                word_count=0,
                read_status="skipped",
            )
            db.add(message)
            db.flush()
            db.add(
                SharedListChange(
                    owner_id=pair.alice_id,
                    peer_id=pair.alice_peer,
                    message_id=message.id,
                    list_id=LIST,
                )
            )
    assert _from_bob(pair, _add(BREAD, "Bread")) == 400
    first = _changes(pair, pair.alice_id)[0]
    r = pair.alice.post(
        f"/federation/list-changes/{first.id}/decline", headers=pair.auth
    )
    assert r.status_code == 204
    assert _from_bob(pair, _add(BREAD, "Bread")) == 200  # control


def test_a_declined_change_is_never_applied(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200
    change = _received(pair)
    unsigned = _apply(pair, change.id).json()["approval_id"]
    r = pair.alice.post(
        f"/federation/list-changes/{change.id}/decline", headers=pair.auth
    )
    assert r.status_code == 204
    assert _received(pair).status == "declined"
    with pair.factory() as db:
        row = db.get(Approval, uuid.UUID(unsigned))
        assert row is not None and row.status == "rejected"
    assert _apply(pair, change.id).status_code == 409
    assert _items(pair, pair.alice_id) == []
    assert pair.bridge.seen == []  # Bob isn't told


def test_a_signed_apply_after_a_decline_is_refused(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200
    change = _received(pair)
    signed = _apply(pair, change.id).json()["approval_id"]
    approve(pair, signed)
    r = pair.alice.post(
        f"/federation/list-changes/{change.id}/decline", headers=pair.auth
    )
    assert r.status_code == 204
    assert _run(pair, signed) == "refused:not_open"
    assert _items(pair, pair.alice_id) == []


def test_the_first_apply_takes_the_change(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200
    change = _received(pair)
    first = _apply(pair, change.id).json()["approval_id"]
    approve(pair, first)  # signed, not yet run: another apply may be proposed
    second = _apply(pair, change.id).json()["approval_id"]
    approve(pair, second)
    assert _run(pair, first) == "executed"
    assert _run(pair, second) == "refused:not_open"
    assert len(_items(pair, pair.alice_id)) == 1


def test_an_apply_that_isnt_the_change_that_arrived_is_refused(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200
    change = _received(pair)
    real = ListApply(
        peer_id=pair.alice_peer,
        change_id=change.id,
        list_id=LIST,
        name="Groceries",
        ops=({"op": "add", "item": EGGS, "text": "Eggs"},),  # type: ignore[arg-type]
    )
    other = real.model_copy(update={"name": "Something else"})
    with pair.factory() as db, db.begin():
        assert executor_lists.check(db, other, pair.alice_id) == "invalid_payload"
        assert executor_lists.check(db, real, pair.alice_id) is None  # control


def test_an_apply_for_a_peer_no_longer_partner_is_refused(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200
    signed = _apply(pair, _received(pair).id).json()["approval_id"]
    approve(pair, signed)
    _level(pair, "friend", side="alice")
    assert _run(pair, signed) == "refused:not_partner"
    assert _items(pair, pair.alice_id) == []


def test_a_card_number_in_a_line_is_redacted_and_still_applies(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Pay with 4111 1111 1111 1111")) == 200
    change = _received(pair)
    approval_id = _apply(pair, change.id).json()["approval_id"]
    approve(pair, approval_id)
    assert _run(pair, approval_id) == "executed"
    [line] = _items(pair, pair.alice_id)
    assert "4111" not in line.text and "REDACTED" in line.text


def test_unpairing_ends_lists_changes_and_open_proposals(pair: Pair) -> None:
    mine = _new_list(pair)
    unsigned = _propose(pair, mine["id"], {"op": "add", "text": "Eggs"}).json()[
        "approval_id"
    ]
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200
    r = pair.alice.delete(f"/federation/peers/{pair.alice_peer}", headers=pair.auth)
    assert r.status_code == 204
    with pair.factory() as db:
        assert (
            db.scalar(select(SharedList).where(SharedList.owner_id == pair.alice_id))
            is None
        )
        row = db.get(Approval, uuid.UUID(unsigned))
        assert row is not None and row.status != "pending"
    assert _changes(pair, pair.alice_id) == []


def test_another_owners_list_and_change_are_not_found(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200
    mine = _new_list(pair)
    signed = _signed_change(pair, mine["id"], {"op": "add", "text": "Milk"})
    assert _run(pair, signed) == "executed"
    [bobs] = _changes(pair, pair.bob_id)
    assert _apply(pair, bobs.id).status_code == 404
    with pair.factory() as db, db.begin():
        bob_list = SharedList(
            owner_id=pair.bob_id,
            peer_id=pair.bob_peer,
            list_id=new_list_id(),
            name="Bob's",
            origin="mine",
        )
        db.add(bob_list)
        db.flush()
        bob_list_id = bob_list.id
    r = _propose(pair, str(bob_list_id), {"op": "add", "text": "x"})
    assert r.status_code == 404
    assert _apply(pair, _received(pair).id).status_code == 200  # control


# --- review of slice 4e -------------------------------------------------------------


def test_a_change_sent_while_unpairing_writes_nothing_and_still_records(
    pair: Pair,
) -> None:
    mine = _new_list(pair)
    signed = _signed_change(pair, mine["id"], {"op": "add", "text": "Eggs"})
    handle = pair.bridge.handle

    def unpair_meanwhile(request: Any) -> Any:
        response = handle(request)
        with pair.factory() as db, db.begin():
            db.execute(delete(SharedList).where(SharedList.id == uuid.UUID(mine["id"])))
        return response

    pair.bridge.handle = unpair_meanwhile  # type: ignore[method-assign]
    assert _run(pair, signed) == "executed"
    assert _items(pair, pair.alice_id) == []
    with pair.factory() as db:
        assert (
            db.scalar(select(SharedList).where(SharedList.owner_id == pair.alice_id))
            is None
        )


def test_an_interrupted_apply_is_open_again(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200
    change = _received(pair)
    with pair.factory() as db, db.begin():
        row = db.get(SharedListChange, change.id)
        assert row is not None
        row.status = "applying"
        row.decided_at = datetime.now(UTC) - timedelta(hours=2)
    now = datetime.now(UTC)
    assert sweep_applies(pair.factory, older_than=timedelta(hours=1), now=now) == 1
    again = _received(pair)
    assert (again.status, again.reason) == ("open", "interrupted")
    approval_id = _apply(pair, change.id).json()["approval_id"]
    approve(pair, approval_id)
    assert _run(pair, approval_id) == "executed"  # applied once, now
    assert len(_items(pair, pair.alice_id)) == 1


def test_one_apply_at_a_time_and_the_button_says_so(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200
    change = _received(pair)
    assert _apply(pair, change.id).status_code == 200
    r = _apply(pair, change.id)
    assert (r.status_code, r.json()["detail"]) == (409, "apply_pending")
    [shown] = _lists(pair)["changes"]
    assert (shown["approval_status"], shown["can_apply"]) == ("pending", False)


def test_a_change_shows_which_of_alices_lines_it_ticks_or_removes(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200
    first = _apply(pair, _received(pair).id).json()["approval_id"]
    approve(pair, first)
    assert _run(pair, first) == "executed"
    assert (
        _from_bob(
            pair,
            {"op": "remove", "item": EGGS},
            {"op": "done", "item": BREAD, "done": True},
        )
        == 200
    )
    shown = next(c for c in _lists(pair)["changes"] if c["status"] == "open")
    assert [(o["op"], o["line"]) for o in shown["ops"]] == [
        ("remove", "Eggs"),
        ("done", None),
    ]


def test_every_open_change_is_shown_before_closed_ones(pair: Pair) -> None:
    for _ in range(25):
        _from_bob(pair, _add(new_list_id(), "x"))  # past 20 open: refused
    with pair.factory() as db, db.begin():
        rows = db.scalars(
            select(SharedListChange)
            .where(SharedListChange.owner_id == pair.alice_id)
            .order_by(SharedListChange.created_at)
        ).all()
        oldest = rows[0].id
        for row in rows[MAX_OPEN:]:
            row.status = "declined"
    shown = _lists(pair)["changes"]
    assert str(oldest) in {c["id"] for c in shown}


def test_a_change_that_matches_nothing_says_so(pair: Pair) -> None:
    assert _from_bob(pair, {"op": "remove", "item": EGGS}) == 200
    approval_id = _apply(pair, _received(pair).id).json()["approval_id"]
    approve(pair, approval_id)
    assert _run(pair, approval_id) == "executed"
    assert (_received(pair).status, _received(pair).reason) == (
        "applied",
        "nothing_matched",
    )


def test_an_apply_needs_no_federation_origin(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200
    approval_id = _apply(pair, _received(pair).id).json()["approval_id"]
    approve(pair, approval_id)
    off = pair.settings.model_copy(update={"federation_origin": None})
    assert execute(pair.factory, off, uuid.UUID(approval_id)) == "executed"
    assert len(_items(pair, pair.alice_id)) == 1


def test_a_level_lowered_after_step_one_stops_the_send(pair: Pair) -> None:
    mine = _new_list(pair)
    signed = _signed_change(pair, mine["id"], {"op": "add", "text": "Eggs"})
    with pair.factory() as db, db.begin():
        plan = prepare(db, pair.settings, uuid.UUID(signed), datetime.now(UTC))
    assert not isinstance(plan, str)
    _level(pair, "friend", side="alice")
    typed = ListChange.model_validate(plan.payload)
    with pytest.raises(WriteError):
        executor_lists.perform(
            pair.factory,
            pair.settings,
            uuid.UUID(signed),
            pair.alice_id,
            typed,
            sender=pair.bridge.sender(),
            at=datetime.now(UTC),
        )
    assert pair.bridge.seen == []


def test_ids_named_by_an_answer_or_apply_are_never_redacted() -> None:
    assert {"meeting_id", "change_id"} <= DLP_EXEMPT_KEYS


# --- coordinator review of #548 ------------------------------------------------------


def _applied(p: Pair, *ops: dict[str, Any]) -> SharedListChange:
    """Bob sends a change and Alice applies it; the change as recorded."""
    assert _from_bob(p, *ops) == 200
    change = next(c for c in _changes(p, p.alice_id) if c.status == "open")
    approval_id = _apply(p, change.id).json()["approval_id"]
    approve(p, approval_id)
    assert _run(p, approval_id) == "executed"
    with p.factory() as db:
        row = db.get(SharedListChange, change.id)
        assert row is not None
        return row


def test_a_late_apply_never_overrides_a_decline(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200
    change = _received(pair)
    approval_id = _apply(pair, change.id).json()["approval_id"]
    approve(pair, approval_id)
    with pair.factory() as db, db.begin():  # step 1, then the run stalls
        plan = prepare(db, pair.settings, uuid.UUID(approval_id), datetime.now(UTC))
    assert not isinstance(plan, str)
    with pair.factory() as db, db.begin():
        row = db.get(SharedListChange, change.id)
        assert row is not None
        row.decided_at = datetime.now(UTC) - timedelta(hours=2)
    later = datetime.now(UTC)
    assert sweep_applies(pair.factory, older_than=timedelta(hours=1), now=later) == 1
    r = pair.alice.post(
        f"/federation/list-changes/{change.id}/decline", headers=pair.auth
    )
    assert r.status_code == 204
    with pair.factory() as db, db.begin():  # the stalled run records late
        executor_lists.record(
            db, plan.action, plan.payload, pair.alice_id, uuid.UUID(approval_id)
        )
    assert _received(pair).status == "declined"
    assert _items(pair, pair.alice_id) == []


def test_a_late_apply_after_another_apply_writes_nothing_twice(pair: Pair) -> None:
    assert _from_bob(pair, _add(EGGS, "Eggs")) == 200
    change = _received(pair)
    first = _apply(pair, change.id).json()["approval_id"]
    approve(pair, first)
    with pair.factory() as db, db.begin():
        stalled = prepare(db, pair.settings, uuid.UUID(first), datetime.now(UTC))
    assert not isinstance(stalled, str)
    with pair.factory() as db, db.begin():
        row = db.get(SharedListChange, change.id)
        assert row is not None
        row.decided_at = datetime.now(UTC) - timedelta(hours=2)
    sweep_applies(pair.factory, older_than=timedelta(hours=1), now=datetime.now(UTC))
    second = _apply(pair, change.id).json()["approval_id"]
    approve(pair, second)
    assert _run(pair, second) == "executed"  # control: the new claim applies
    with pair.factory() as db, db.begin():
        executor_lists.record(
            db, stalled.action, stalled.payload, pair.alice_id, uuid.UUID(first)
        )
    assert len(_items(pair, pair.alice_id)) == 1


def test_cross_ticks_are_shown_not_silently_dropped(pair: Pair) -> None:
    _applied(pair, _add(EGGS, "Eggs"))
    # Alice ticks Eggs herself; Bob ticked it too, at the same time.
    [theirs] = _lists(pair)["lists"]
    signed = _signed_change(
        pair, theirs["id"], {"op": "done", "item": EGGS, "done": True}
    )
    assert _run(pair, signed) == "executed"
    crossed = _applied(
        pair, {"op": "done", "item": EGGS, "done": True}, _add(BREAD, "Bread")
    )
    assert (crossed.reason, crossed.skipped) == ("partly_applied", 1)
    shown = next(c for c in _lists(pair)["changes"] if c["id"] == str(crossed.id))
    assert (shown["reason"], shown["skipped"]) == ("partly_applied", 1)
    clean = _applied(pair, {"op": "done", "item": BREAD, "done": True})  # control
    assert (clean.reason, clean.skipped) == (None, 0)


def test_a_tick_before_its_add_is_shown_and_the_add_still_applies(pair: Pair) -> None:
    early = _applied(pair, {"op": "done", "item": EGGS, "done": True})
    assert (early.reason, early.skipped) == ("nothing_matched", 1)
    late = _applied(pair, _add(EGGS, "Eggs"))
    assert late.reason is None
    assert [(i.text, i.done) for i in _items(pair, pair.alice_id)] == [("Eggs", False)]


def test_an_add_reusing_a_line_id_adds_nothing_twice(pair: Pair) -> None:
    _applied(pair, _add(EGGS, "Eggs"))
    again = _applied(pair, _add(EGGS, "Something else"))
    assert (again.reason, again.skipped) == ("nothing_matched", 1)
    assert [i.text for i in _items(pair, pair.alice_id)] == ["Eggs"]


def test_a_replayed_change_is_refused(pair: Pair) -> None:
    msg_id = uuid.uuid4().hex
    assert to_alice(pair, "list_change", _change(_add(EGGS, "Eggs")), msg_id) == 200
    assert to_alice(pair, "list_change", _change(_add(EGGS, "Eggs")), msg_id) == 400
    assert len(_changes(pair, pair.alice_id)) == 1


def test_tabs_in_a_line_become_spaces(pair: Pair) -> None:
    change, _ = parse_change(_change(_add(EGGS, "Eggs\tand milk")))
    op = change.ops[0]
    assert isinstance(op, ListAdd) and op.text == "Eggs and milk"
    mine = _new_list(pair, "Gro\tceries")
    assert mine["name"] == "Gro ceries"


def test_a_failed_change_can_be_sent_again_with_the_same_lines(pair: Pair) -> None:
    mine = _new_list(pair)
    signed = _signed_change(pair, mine["id"], {"op": "add", "text": "Eggs"})
    handle = pair.bridge.handle
    pair.bridge.handle = lambda request: httpx2.Response(503)  # type: ignore[method-assign]
    assert _run(pair, signed) == "failed:peer_unavailable"
    pair.bridge.handle = handle  # type: ignore[method-assign]
    [unsent] = _lists(pair)["unsent"]
    assert (unsent["approval_id"], unsent["refused"]) == (signed, False)
    r = pair.alice.post(f"/federation/list-retries/{signed}/again", headers=pair.auth)
    assert r.status_code == 200, r.text
    again = r.json()["approval_id"]
    # Asking twice returns the proposal still waiting, as "Propose again" does.
    r = pair.alice.post(f"/federation/list-retries/{signed}/again", headers=pair.auth)
    assert (r.status_code, r.json()["approval_id"]) == (200, again)
    assert _lists(pair)["unsent"] == []
    with pair.factory() as db:
        first, second = (db.get(Approval, uuid.UUID(a)) for a in (signed, again))
        assert first is not None and second is not None
        assert json.loads(first.payload or "") == json.loads(second.payload or "")
        assert second.proposed_from == first.id and second.mode == "once"
        assert (second.target, second.source_ref) == (first.target, first.source_ref)
    approve(pair, again)
    r = pair.alice.post(f"/federation/list-retries/{signed}/again", headers=pair.auth)
    assert (r.status_code, r.json()["detail"]) == (409, "already_again")
    assert _run(pair, again) == "executed"
    assert [i.text for i in _items(pair, pair.alice_id)] == ["Eggs"]
    [bobs] = _changes(pair, pair.bob_id)
    assert bobs.status == "open"


def test_only_a_failed_change_of_alices_can_be_sent_again(pair: Pair) -> None:
    mine = _new_list(pair)
    signed = _signed_change(pair, mine["id"], {"op": "add", "text": "Eggs"})
    r = pair.alice.post(f"/federation/list-retries/{signed}/again", headers=pair.auth)
    assert (r.status_code, r.json()["detail"]) == (409, "not_failed")
    assert _run(pair, signed) == "executed"
    r = pair.alice.post(f"/federation/list-retries/{signed}/again", headers=pair.auth)
    assert (r.status_code, r.json()["detail"]) == (409, "not_failed")
    r = pair.alice.post(
        f"/federation/list-retries/{uuid.uuid4()}/again", headers=pair.auth
    )
    assert r.status_code == 404


def test_a_change_the_peer_refused_is_labelled_refused(pair: Pair) -> None:
    """Review of #550: only the peer inbox's own refusal is "refused" (it
    doesn't have the change). Here Bob's real inbox refuses it: on his
    side Alice is only a Friend, and lists are Partner-only."""
    mine = _new_list(pair)
    signed = _signed_change(pair, mine["id"], {"op": "add", "text": "Eggs"})
    _level(pair, "friend", side="bob")
    assert _run(pair, signed) == "failed:peer_refused"
    [unsent] = _lists(pair)["unsent"]
    assert (unsent["error"], unsent["refused"]) == ("peer_refused", True)
    assert _changes(pair, pair.bob_id) == []  # Bob really has nothing
    # It can still be sent again, under a new approval.
    r = pair.alice.post(f"/federation/list-retries/{signed}/again", headers=pair.auth)
    assert r.status_code == 200, r.text


def _failed_send(pair: Pair, status_code: int = 503) -> str:
    mine = _new_list(pair)
    signed = _signed_change(pair, mine["id"], {"op": "add", "text": "Eggs"})
    handle = pair.bridge.handle
    pair.bridge.handle = lambda request: httpx2.Response(status_code)  # type: ignore[method-assign]
    assert _run(pair, signed).startswith("failed:")
    pair.bridge.handle = handle  # type: ignore[method-assign]
    return signed


def test_a_rejected_send_again_can_be_asked_for_again(pair: Pair) -> None:
    """Review of 4f: as with "Propose again", a rejected or expired send-again
    doesn't count; the owner may ask again (a new passkey approval)."""
    signed = _failed_send(pair)
    first = pair.alice.post(
        f"/federation/list-retries/{signed}/again", headers=pair.auth
    )
    with pair.factory() as db, db.begin():
        row = db.get(Approval, uuid.UUID(first.json()["approval_id"]))
        assert row is not None
        row.status = "rejected"
    assert [u["approval_id"] for u in _lists(pair)["unsent"]] == [signed]
    second = pair.alice.post(
        f"/federation/list-retries/{signed}/again", headers=pair.auth
    )
    assert second.status_code == 200
    assert second.json()["approval_id"] != first.json()["approval_id"]


def test_a_send_again_linked_the_old_way_still_counts(pair: Pair) -> None:
    """Review of 4f: #548 linked a send-again by ``source_ref`` only. One of
    those, approved, still hides its parent and refuses a third send."""
    signed = _failed_send(pair)
    again = pair.alice.post(
        f"/federation/list-retries/{signed}/again", headers=pair.auth
    )
    with pair.factory() as db, db.begin():
        row = db.get(Approval, uuid.UUID(again.json()["approval_id"]))
        assert row is not None
        row.proposed_from = None
        row.source_ref = f"approval:{signed}"
    approve(pair, again.json()["approval_id"])
    assert _lists(pair)["unsent"] == []
    r = pair.alice.post(f"/federation/list-retries/{signed}/again", headers=pair.auth)
    assert (r.status_code, r.json()["detail"]) == (409, "already_again")


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx2.Response(400, json=REFUSED), "peer_refused"),
        (httpx2.Response(400), "peer_unavailable"),  # a 400 from something else
        (httpx2.Response(400, json={"error": "bad"}), "peer_unavailable"),
        (
            httpx2.Response(400, json={**REFUSED, "pad": "x" * 5000}),
            "peer_unavailable",  # oversized
        ),
        (httpx2.Response(429, json=REFUSED), "peer_unavailable"),
        (httpx2.Response(404), "peer_unavailable"),
        (httpx2.Response(408), "peer_unavailable"),
        (httpx2.Response(502), "peer_unavailable"),
        (httpx2.Response(200, json={"result": "no"}), "peer_unavailable"),
    ],
)
def test_only_the_inbox_explicit_refusal_counts_as_refused(
    pair: Pair, answer: httpx2.Response, error: str
) -> None:
    """Reviews of 4f and #550: a proxy's 400, 404 or 408, an oversized answer
    or a rate limit doesn't say the peer refused it."""
    mine = _new_list(pair)
    signed = _signed_change(pair, mine["id"], {"op": "add", "text": "Eggs"})
    handle = pair.bridge.handle
    pair.bridge.handle = lambda request: answer  # type: ignore[method-assign]
    assert _run(pair, signed) == f"failed:{error}"
    pair.bridge.handle = handle  # type: ignore[method-assign]
    [unsent] = _lists(pair)["unsent"]
    assert (unsent["approval_id"], unsent["error"]) == (signed, error)
    assert unsent["refused"] is (error == "peer_refused")
