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
    released: list[FakeHold] = field(default_factory=list)

    @property
    def spent(self) -> Decimal:
        """Total settled cost."""
        return sum((c for _, _, c in self.settled), Decimal(0))

    async def reserve(
        self, owner_id: uuid.UUID, role: Role, model: str, amount_usd: Decimal
    ) -> FakeHold:
        """Hold ``amount_usd`` or raise :class:`BudgetExceededError`."""
        open_holds = sum((h.amount_usd for h in self.held), Decimal(0))
        if self.spent + open_holds + amount_usd > self.limit_usd:
            msg = "budget exceeded"
            raise BudgetExceededError(msg)
        hold = FakeHold(owner_id, role, model, amount_usd)
        self.held.append(hold)
        return hold

    async def settle(
        self, reservation: FakeHold, usage: Usage, cost_usd: Decimal
    ) -> None:
        """Record the actual cost."""
        self.held.remove(reservation)
        self.settled.append((reservation, usage, cost_usd))

    async def release(self, reservation: FakeHold) -> None:
        """Drop the hold."""
        self.held.remove(reservation)
        self.released.append(reservation)
