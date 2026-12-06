"""Deterministic fakes (model provider, spend guard) for tests, CI and smoke.

It never touches the network. It records every call it receives (the
payload after redaction), so tests can prove what a real model would have
seen. Responses are scripted, or an echo of the last user message.
"""

from __future__ import annotations

import uuid
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from jarvis_agents.gateway import BudgetExceededError, ProviderCall, ProviderResult
from jarvis_agents.pricing import Usage
from jarvis_agents.roles import Role

Responder = Callable[[ProviderCall], str]


def _tokens(text: str) -> int:
    """A stable stand-in token count: one per four UTF-8 bytes, at least 1."""
    return max(1, len(text.encode("utf-8")) // 4)


class FakeProvider:
    """Scripted provider. Raises if a script runs out (tests fail loudly)."""

    def __init__(
        self,
        script: Iterable[str] | None = None,
        responder: Responder | None = None,
        error: BaseException | None = None,
    ) -> None:
        self._script: deque[str] | None = deque(script) if script is not None else None
        self._responder = responder
        self._error = error
        self.calls: list[ProviderCall] = []

    async def complete(self, call: ProviderCall) -> ProviderResult:
        """Record the call and return the next scripted reply."""
        self.calls.append(call)
        if self._error is not None:
            raise self._error
        if self._script is not None:
            if not self._script:
                msg = "FakeProvider script exhausted"
                raise AssertionError(msg)
            text = self._script.popleft()
        elif self._responder is not None:
            text = self._responder(call)
        else:
            text = next(
                (m.content for m in reversed(call.messages) if m.role == "user"), ""
            )
        prompt = call.system + "".join(m.content for m in call.messages)
        output = min(_tokens(text), call.max_tokens)
        return ProviderResult(
            text=text,
            usage=Usage(input_tokens=_tokens(prompt), output_tokens=output),
            stop_reason="end_turn",
            provider_request_id=f"fake-{len(self.calls)}",
        )


@dataclass(eq=False)
class FakeHold:
    """A reservation made by :class:`FakeSpendGuard`."""

    owner_id: uuid.UUID
    role: Role
    model: str
    amount_usd: Decimal


@dataclass
class FakeSpendGuard:
    """In-memory spend guard with the #49 contract, for tests and smoke runs.

    It refuses a reservation that would take settled spend plus open holds
    past ``limit_usd``.
    """

    limit_usd: Decimal = Decimal("1000")
    held: list[FakeHold] = field(default_factory=list)
    settled: list[tuple[FakeHold, Usage, Decimal]] = field(default_factory=list)
    request_ids: list[str | None] = field(default_factory=list)
    released: list[FakeHold] = field(default_factory=list)

    @property
    def spent(self) -> Decimal:
        """Total settled cost."""
        return sum((c for _, _, c in self.settled), Decimal(0))

    async def reserve(
        self,
        owner_id: uuid.UUID,
        role: Role,
        model: str,
        amount_usd: Decimal,
        within: FakeHold | None = None,
    ) -> FakeHold:
        """Hold ``amount_usd`` or raise :class:`BudgetExceededError`;
        ``within`` is an envelope to draw from (see the protocol)."""
        open_holds = sum((h.amount_usd for h in self.held), Decimal(0))
        draw = Decimal(0)
        if within is not None and within in self.held and within.owner_id == owner_id:
            draw = min(amount_usd, within.amount_usd)
        if self.spent + open_holds - draw + amount_usd > self.limit_usd:
            msg = "budget exceeded"
            raise BudgetExceededError(msg)
        if within is not None and draw:
            within.amount_usd -= draw
        hold = FakeHold(owner_id, role, model, amount_usd)
        self.held.append(hold)
        return hold

    async def settle(
        self,
        reservation: FakeHold,
        usage: Usage,
        cost_usd: Decimal,
        provider_request_id: str | None = None,
    ) -> None:
        """Record the actual cost."""
        self.held.remove(reservation)
        self.settled.append((reservation, usage, cost_usd))
        self.request_ids.append(provider_request_id)

    async def release(self, reservation: FakeHold) -> None:
        """Drop the hold."""
        self.held.remove(reservation)
        self.released.append(reservation)


class StepScript:
    """A responder with scripted answers per agent step.

    The step is told apart by the call's response schema: ``router``,
    ``plan`` and ``review`` (Personal CEO), ``work`` (Life Admin),
    ``business_plan`` and ``business_review`` (Business CEO) and
    ``research`` (Strategy & Research), ``content`` (Marketing & Content)
    and ``board`` (a Board member, either round). An
    answer may be a callable taking the call, for answers that depend on
    what the model was sent (such as message ids to cite). A step that runs
    out raises, so tests fail loudly.
    """

    def __init__(self, **steps: Iterable[str | Responder]) -> None:
        self._steps = {name: deque(answers) for name, answers in steps.items()}
        self.seen: list[str] = []

    @staticmethod
    def step_of(call: ProviderCall) -> str:
        """Which agent step ``call`` is."""
        from jarvis_agents import (
            board,
            business_ceo,
            engineering,
            marketing_content,
            strategy_research,
            web_reader,
        )
        from jarvis_agents.daily_brief import BRIEF_SCHEMA
        from jarvis_agents.life_admin import RESULT_SCHEMA
        from jarvis_agents.personal_ceo import (
            PLAN_SCHEMA,
            REVIEW_SCHEMA,
        )
        from jarvis_agents.router import ROUTER_SCHEMA

        schemas = {
            "router": ROUTER_SCHEMA,
            "plan": PLAN_SCHEMA,
            "work": RESULT_SCHEMA,
            "review": REVIEW_SCHEMA,
            "brief": BRIEF_SCHEMA,
            "business_plan": business_ceo.PLAN_SCHEMA,
            "business_review": business_ceo.BUSINESS_REVIEW_SCHEMA,
            "research": strategy_research.RESULT_SCHEMA,
            "content": marketing_content.RESULT_SCHEMA,
            "board": board.VIEW_SCHEMA,
            "engineering": engineering.RESULT_SCHEMA,
            "engineering_review": engineering.REVIEW_SCHEMA,
            "web_reader": web_reader.READER_SCHEMA,
        }
        try:  # the verifier lives in packages/verify, which depends on this one
            from jarvis_verify.verifier import VERIFIER_SCHEMA

            schemas["verify"] = VERIFIER_SCHEMA
        except ImportError:  # pragma: no cover - verify not installed
            pass
        for name, schema in schemas.items():
            if call.response_schema is schema:
                return name
        msg = "call has no known agent schema"
        raise AssertionError(msg)

    def __call__(self, call: ProviderCall) -> str:
        """The next scripted answer for this call's step."""
        name = self.step_of(call)
        self.seen.append(name)
        if name == "verify" and name not in self._steps:
            return _all_supported(call)  # tests about verification script it
        answers = self._steps.get(name)
        if not answers:
            msg = f"StepScript has no answer left for {name}"
            raise AssertionError(msg)
        answer = answers.popleft()
        return answer if isinstance(answer, str) else answer(call)


def _all_supported(call: ProviderCall) -> str:
    """A verifier answer that supports every claim it was shown."""
    import json
    import re

    refs = dict.fromkeys(re.findall(r"^\[(I\d+)\]", call.messages[0].content, re.M))
    return json.dumps(
        {
            "claims": [{"ref": r, "verdict": "supported", "note": ""} for r in refs],
            "confidence": "high",
        }
    )
