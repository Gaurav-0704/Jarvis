"""The public agent card (ADR 0034 decision 3, D4): A2A 1.0.0 shape, no
personal data."""

from __future__ import annotations

import json

import pytest

from jarvis_federation.card import agent_card, check_origin

REQUIRED = {
    "name",
    "description",
    "supportedInterfaces",
    "version",
    "capabilities",
    "defaultInputModes",
    "defaultOutputModes",
    "skills",
}


def test_the_card_has_a2a_1_0_required_fields() -> None:
    card = agent_card("https://jarvis-fed.tail1234.ts.net")
    assert set(card) >= REQUIRED
    (interface,) = card["supportedInterfaces"]
    assert interface == {
        "url": "https://jarvis-fed.tail1234.ts.net/federation/inbox",
        "protocolBinding": "JSONRPC",
        "protocolVersion": "1.0",
    }
    for skill in card["skills"]:
        assert {"id", "name", "description", "tags"} <= set(skill)
    # A2A 1.0 moved these onto the interface; they must not be top-level.
    assert not {"url", "preferredTransport", "protocolVersion"} & set(card)


def test_the_card_is_fixed_text_with_no_keys_or_names() -> None:
    a = json.dumps(agent_card("https://a.example"))
    b = json.dumps(agent_card("https://b.example"))
    # Only the origin differs between two instances.
    assert a.replace("a.example", "X") == b.replace("b.example", "X")
    assert "Jarvis" not in a  # no assistant name anywhere (D4)
    for word in ("key", 'owner"', "@", "fingerprint"):
        assert word not in a


@pytest.mark.parametrize(
    "origin",
    [
        "http://a.example",
        "https://a.example:8443",
        "https://a.example/path",
        "https://u:p@a.example",
        "https://a.example?x=1",
        "a.example",
    ],
)
def test_the_origin_must_be_plain_https(origin: str) -> None:
    with pytest.raises(ValueError, match="https://<host>"):
        check_origin(origin)
    assert check_origin("https://a.example/") == "https://a.example"  # control
