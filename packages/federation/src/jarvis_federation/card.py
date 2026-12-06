"""The public agent card (ADR 0034 decision 3, phase doc D4).

Served at ``/.well-known/agent-card.json`` in the A2A 1.0.0 shape (checked
against a2a-protocol.org on 2026-12-06):
* the required fields ``name``, ``description``, ``supportedInterfaces``,
  ``version``, ``capabilities``, ``defaultInputModes``,
  ``defaultOutputModes`` and ``skills``;
* one interface, JSON-RPC, protocol version 1.0, at the inbox URL.

Everything else is fixed text. The card is readable without pairing, so it
carries no owner or assistant name, no key and no user list (D4): names and
keys are exchanged only inside pairing.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

A2A_PROTOCOL_VERSION = "1.0"
FEDERATION_VERSION = "1"
INBOX_PATH = "/federation/inbox"
CARD_PATH = "/.well-known/agent-card.json"


def check_origin(origin: str) -> str:
    """``origin`` normalised, or ValueError: ``https://<host>`` on port 443,
    with no path, query, fragment or credentials."""
    parts = urlsplit(origin)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.port not in (None, 443)
        or parts.username
        or parts.password
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        msg = "the federation origin must be https://<host> (port 443, no path)"
        raise ValueError(msg)
    return f"https://{parts.hostname}"


def agent_card(origin: str) -> dict[str, Any]:
    """The card for the instance reachable at ``origin``."""
    base = check_origin(origin)
    return {
        "name": "Self-hosted personal assistant",
        "description": (
            "Accepts end-to-end encrypted messages only from assistants its "
            "owner has paired with. This card holds no personal data."
        ),
        "version": FEDERATION_VERSION,
        "supportedInterfaces": [
            {
                "url": base + INBOX_PATH,
                "protocolBinding": "JSONRPC",
                "protocolVersion": A2A_PROTOCOL_VERSION,
            }
        ],
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "extendedAgentCard": False,
        },
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": [
            {
                "id": "jarvis-federation-v1",
                "name": "Paired-assistant envelopes",
                "description": (
                    "Free/busy, messages and meeting requests between paired "
                    "assistants, as federation v1 envelopes (signed, "
                    "end-to-end encrypted)."
                ),
                "tags": ["federation", "end-to-end-encrypted"],
            }
        ],
    }
