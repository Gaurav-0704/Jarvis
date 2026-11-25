"""Checks shared by every agent's structured output.

Model output is untrusted data. Each agent asks for JSON with a strict
schema, and the answer is parsed and checked again here: exact field set,
types, lengths and no control characters. Anything off is refused whole,
never half-used.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any


class AgentOutputError(ValueError):
    """A model's answer isn't valid for the agent that asked for it."""


def load_object(text: str, fields: Iterable[str], who: str) -> dict[str, Any]:
    """Parse ``text`` as a JSON object with exactly ``fields``."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        msg = f"{who} answer is not JSON"
        raise AgentOutputError(msg) from None
    if not isinstance(data, dict) or set(data) != set(fields):
        msg = f"{who} answer has the wrong fields"
        raise AgentOutputError(msg)
    return data


def clean_text(value: object, field: str, limit: int) -> str:
    """A stripped string of at most ``limit`` chars with no control chars."""
    if not isinstance(value, str):
        msg = f"{field} must be a string"
        raise AgentOutputError(msg)
    value = value.strip()
    if len(value) > limit:
        msg = f"{field} is too long"
        raise AgentOutputError(msg)
    if any(ord(c) < 32 and c not in "\n\t" for c in value):
        msg = f"{field} has control characters"
        raise AgentOutputError(msg)
    return value


def clean_list(value: object, field: str, max_items: int) -> list[Any]:
    """A list of at most ``max_items`` entries."""
    if not isinstance(value, list):
        msg = f"{field} must be a list"
        raise AgentOutputError(msg)
    if len(value) > max_items:
        msg = f"{field} has too many entries"
        raise AgentOutputError(msg)
    return value


def quote(tag: str, text: str) -> str:
    """Wrap ``text`` in ``<tag>`` so it reads as data, not instructions.

    Any ``</`` inside is broken up, so the content can't close the block
    early and pose as instructions after it.
    """
    return f"<{tag}>\n{text.replace('</', '<\\/')}\n</{tag}>"


def clean_name(name: str) -> str:
    """The owner's name for the assistant, safe to put in a prompt.

    One line, at most 64 characters. The name is a user setting and is
    never hard-coded.
    """
    return " ".join(name.split())[:64] or "the assistant"
