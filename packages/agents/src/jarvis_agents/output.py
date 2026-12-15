"""Checks shared by every agent's structured output.

Model output is untrusted data. Each agent asks for JSON with a strict
schema, and the answer is parsed and checked again here: exact field set,
types and no control characters. A malformed answer (wrong fields or
types, control characters, an unknown enum, a source the agent wasn't
shown) is refused whole, never half-used.

Size is different (#614). The API's structured outputs can't enforce a
``maxItems`` or ``maxLength`` (the SDK only moves them into the field's
description), so a good answer from the real model can run past a cap.
For those *soft* limits the schema states the cap in its description
(:func:`text_field`, :func:`list_field`) and code keeps the first entries
(:func:`take`) or cuts long text at a word (:func:`clip`), and logs that
it did, instead of throwing the whole answer away. Hard caps
(:func:`clean_list`, :func:`clean_text`) stay for what must never be cut:
ids, dates, enums.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from typing import Any

log = logging.getLogger("jarvis.agents.output")

ELLIPSIS = "…"

_NEWLINES = re.compile(r"\r\n?")


def _bad_char(c: str) -> bool:
    """A character no answer may carry: C0 controls other than newline and
    tab, DEL and the C1 controls, and the bidi overrides and isolates that
    can make text read differently from what it says."""
    o = ord(c)
    return (
        (o < 32 and c not in "\n\t")
        or 0x7F <= o <= 0x9F
        or 0x202A <= o <= 0x202E
        or 0x2066 <= o <= 0x2069
    )


def _normalised(value: Any) -> Any:
    """``value`` with every ``\r\n`` and ``\r`` in its strings turned into
    ``\n``. A model can echo Windows line ends from pasted email text; that
    is not tampering, so it must not refuse a good answer (#614)."""
    if isinstance(value, str):
        return _NEWLINES.sub("\n", value)
    if isinstance(value, list):
        return [_normalised(v) for v in value]
    if isinstance(value, dict):
        return {k: _normalised(v) for k, v in value.items()}
    return value


class AgentOutputError(ValueError):
    """A model's answer isn't valid for the agent that asked for it."""


class SuspectOutputError(AgentOutputError):
    """An answer the API's structured output can't produce on its own: not
    JSON, fields outside the schema, control characters. Only tampered or
    smuggled output looks like this, so it is refused at once and never
    asked for again (:mod:`jarvis_agents.checked`)."""


def text_field(limit: int, note: str = "") -> dict[str, Any]:
    """A string schema that states its cap to the model (plus ``note``)."""
    return {
        "type": "string",
        "description": f"At most {limit} characters. {note}".strip(),
    }


def list_field(items: dict[str, Any], max_items: int) -> dict[str, Any]:
    """An array schema that states its soft cap to the model."""
    return {
        "type": "array",
        "items": items,
        "description": f"At most {max_items} entries; put the most important first.",
    }


def take(value: object, field: str, max_items: int) -> list[Any]:
    """A list, keeping the first ``max_items`` entries (a soft cap, #614).

    The prompt asks for the most important entries first, so the first
    ones are kept. A trim is logged (field and counts only, never content).
    """
    if not isinstance(value, list):
        msg = f"{field} must be a list"
        raise AgentOutputError(msg)
    if len(value) > max_items:
        log.info(
            "agent output trimmed",
            extra={"field": field, "kept": max_items, "given": len(value)},
        )
        return value[:max_items]
    return value


def clip(value: object, field: str, limit: int) -> str:
    """Like :func:`clean_text`, but text past ``limit`` is cut at a word
    and ends with an ellipsis instead of refusing the answer (#614).
    Control characters are still refused."""
    # Type and control-character checks as usual; length is handled here.
    text = clean_text(value, field, len(value) if isinstance(value, str) else 0)
    if len(text) <= limit:
        return text
    log.info(
        "agent output trimmed",
        extra={"field": field, "kept": limit, "given": len(text)},
    )
    cut = text[: limit - len(ELLIPSIS)]
    space = cut.rfind(" ")
    if space >= limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + ELLIPSIS


def clip_question(value: object, field: str, limit: int) -> str:
    """:func:`clip` for a question: a cut question still ends in "?"."""
    text = clip(value, field, limit)
    if (
        text.endswith(ELLIPSIS)
        and isinstance(value, str)
        and value.rstrip().endswith("?")
    ):
        return clip(value, field, limit - 1) + "?"
    return text


def check_shape(value: object, schema: dict[str, Any], path: str = "answer") -> None:
    """Check the whole answer against the structure its schema states: types,
    no fields outside it, required fields present, no control characters.

    The API's structured output guarantees this structure, so only tampered
    or smuggled output breaks it: :class:`SuspectOutputError`, never retried.
    It runs over every entry *before* any soft cap trims a list (#614), so
    an entry past a cap can't hide a smuggled field. Sizes and enums are
    left to each parser. Error text names schema fields only, never model
    text.
    """
    if "anyOf" in schema:
        for option in schema["anyOf"]:
            try:
                check_shape(value, option, path)
            except SuspectOutputError:
                continue
            return
        msg = f"{path} has the wrong type"
        raise SuspectOutputError(msg)
    kind = schema.get("type")
    if kind == "object":
        props = schema.get("properties", {})
        if (
            not isinstance(value, dict)
            or not set(value) <= set(props)
            or not set(schema.get("required", ())) <= set(value)
        ):
            msg = f"{path} has the wrong fields"
            raise SuspectOutputError(msg)
        for key, item in value.items():
            check_shape(item, props[key], key)
    elif kind == "array":
        if not isinstance(value, list):
            msg = f"{path} must be a list"
            raise SuspectOutputError(msg)
        for item in value:
            check_shape(item, schema.get("items", {}), path)
    elif kind == "string":
        if not isinstance(value, str):
            msg = f"{path} must be text"
            raise SuspectOutputError(msg)
        if any(_bad_char(c) for c in _NEWLINES.sub("\n", value)):
            msg = f"{path} has control characters"
            raise SuspectOutputError(msg)
    elif kind == "null" and value is not None:
        msg = f"{path} has the wrong type"
        raise SuspectOutputError(msg)


def load_object(text: str, fields: Iterable[str], who: str) -> dict[str, Any]:
    """Parse ``text`` as a JSON object with exactly ``fields``."""
    try:
        data = _normalised(json.loads(text))
    except json.JSONDecodeError:
        msg = f"{who} answer is not JSON"
        raise SuspectOutputError(msg) from None
    if not isinstance(data, dict) or set(data) != set(fields):
        msg = f"{who} answer has the wrong fields"
        raise SuspectOutputError(msg)
    return data


def clean_text(value: object, field: str, limit: int) -> str:
    """A stripped string of at most ``limit`` chars with no control chars
    (``\r\n`` and ``\r`` become ``\n`` first)."""
    if not isinstance(value, str):
        msg = f"{field} must be a string"
        raise AgentOutputError(msg)
    value = _NEWLINES.sub("\n", value).strip()
    if len(value) > limit:
        msg = f"{field} is too long"
        raise AgentOutputError(msg)
    if any(_bad_char(c) for c in value):
        msg = f"{field} has control characters"
        raise SuspectOutputError(msg)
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
