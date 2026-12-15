"""One model call whose answer must pass a code check, with one retry (#614).

A department's answer is parsed and checked by code. When the check
refuses it, the agent is asked once more with the refusal reason, and the
second answer is checked the same way. If it is refused too, the error
stands. Output that only tampering or smuggling produces
(:class:`~jarvis_agents.output.SuspectOutputError`) and an answer that
stopped early (it would stop early again) are never retried.

The reason is always code-written text (a field name and what was wrong),
never model output or owner data, so feeding it back can't carry
anything into the prompt that wasn't there.

Each retry is a normal gateway call: it is redacted, budgeted and logged
like the first, so a retry can never spend past a budget.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable

from jarvis_agents.gateway import (
    Gateway,
    Message,
    ModelRequest,
    ModelResponse,
    Reservation,
)
from jarvis_agents.output import AgentOutputError, SuspectOutputError

log = logging.getLogger("jarvis.agents.checked")

RETRY_NOTE = (
    "\n\nYour previous answer was refused by a code check: {reason}. "
    "Answer again with the same JSON schema, fixing that, and keep every "
    "list and text within the sizes the schema states."
)


def _stopped(response: ModelResponse, who: str) -> None:
    if response.stop_reason != "end_turn":
        msg = f"{who} stopped early ({response.stop_reason})"
        raise AgentOutputError(msg)


def with_note(request: ModelRequest, note: str) -> ModelRequest:
    """``request`` with ``note`` added to its last message (the owner's
    turn, so the system prompt and its cache stay as they were)."""
    messages = list(request.messages)
    last = messages[-1]
    messages[-1] = Message(role=last.role, content=last.content + note)
    return dataclasses.replace(request, messages=messages)


async def complete_checked[R: Reservation, T](
    gateway: Gateway[R],
    request: ModelRequest,
    parse: Callable[[str], T],
    who: str,
) -> tuple[T, ModelResponse]:
    """Call the model and ``parse`` its answer; on a refusal, ask once more.

    ``parse`` raises :class:`AgentOutputError` for an answer code won't
    use. Returns the parsed value and the response it came from (for its
    request id). A second refusal is raised as is.
    """
    response = await gateway.complete(request)
    # A cut-off answer (max_tokens) would be cut off again: no retry.
    _stopped(response, who)
    try:
        return parse(response.text), response
    except SuspectOutputError:
        raise  # tampered or smuggled output: never asked for again
    except AgentOutputError as exc:
        reason = str(exc)
        log.info(
            "agent output refused, asking once more",
            extra={"who": who, "reason": reason},
        )
    retry = await gateway.complete(with_note(request, RETRY_NOTE.format(reason=reason)))
    _stopped(retry, who)
    return parse(retry.text), retry
