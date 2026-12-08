"""The model gateway: the only path from agent code to a model provider.

Every call goes through :meth:`Gateway.complete`, which, in order:

1. picks the model for the caller's role (per-role config),
2. runs the data-loss filter over the system prompt and every message
   (CLAUDE.md rule 9: redaction happens before the model sees anything),
3. reserves the worst-case cost with the spend guard, which refuses the
   call if a budget would be exceeded (fail closed),
4. calls the provider,
5. settles the actual cost from the provider's usage report (budget writes
   are shielded from cancellation, so a hold is never left open), and
6. logs metadata only: role, model, token counts, cost, request id and the
   kinds of data redacted. Prompt and response text are never logged.

Agents get no tools through this gateway. A provider receives only text.
"""

from __future__ import annotations

import copy
import dataclasses
import logging
import re
import time
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal, Protocol

import anyio
import anyio.lowlevel

from jarvis_agents.pricing import (
    Usage,
    cost_of,
    estimate_input_tokens,
    worst_case_cost,
)
from jarvis_agents.roles import MAX_OUTPUT_TOKENS, Role, RoleModels
from jarvis_guardian import egress
from jarvis_guardian.dlp import Ref, redact

log = logging.getLogger("jarvis.agents.gateway")

__all__ = [
    "MAX_OUTPUT_TOKENS",
    "BudgetExceededError",
    "Effort",
    "Gateway",
    "Message",
    "ModelRequest",
    "ModelResponse",
    "Provider",
    "ProviderCall",
    "ProviderError",
    "ProviderResult",
    "Reservation",
    "SpendGuard",
]

JsonSchema = Mapping[str, Any]


class Effort(StrEnum):
    """How hard the model should think. Lower is cheaper."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True)
class Message:
    """One chat turn sent to the model. Text only."""

    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class ModelRequest:
    """What agent code asks for. Model and output cap come from ``role``.

    ``max_tokens`` may lower the role's cap for one call, never raise it.
    ``response_schema`` (a JSON Schema) asks for structured JSON output.
    """

    owner_id: uuid.UUID
    role: Role
    system: str
    messages: Sequence[Message]
    max_tokens: int | None = None
    effort: Effort = Effort.MEDIUM
    response_schema: JsonSchema | None = None
    # A budget envelope (:meth:`Gateway.hold_budget`) this call's hold is
    # drawn from, for multi-call steps that must not stop halfway (#141).
    budget: Reservation | None = None

    def __post_init__(self) -> None:
        if not self.messages:
            msg = "a request needs at least one message"
            raise ValueError(msg)
        if self.messages[0].role != "user":
            msg = "the first message must be from the user"
            raise ValueError(msg)
        if self.max_tokens is not None and not (
            1 <= self.max_tokens <= MAX_OUTPUT_TOKENS
        ):
            msg = f"max_tokens must be between 1 and {MAX_OUTPUT_TOKENS}"
            raise ValueError(msg)


@dataclass(frozen=True)
class ProviderCall:
    """What a provider receives: already redacted, model already chosen."""

    model: str
    system: str
    messages: tuple[Message, ...]
    max_tokens: int
    effort: Effort
    response_schema: JsonSchema | None = None


@dataclass(frozen=True)
class ProviderResult:
    """What a provider returns."""

    text: str
    usage: Usage
    stop_reason: str
    provider_request_id: str | None = None


@dataclass(frozen=True)
class ModelResponse:
    """What agent code gets back."""

    text: str
    model: str
    role: Role
    usage: Usage
    cost_usd: Decimal
    stop_reason: str
    request_id: uuid.UUID
    redacted_kinds: tuple[str, ...] = field(default=())


class Provider(Protocol):
    """A model provider adapter. It must not log prompt or response text."""

    async def complete(self, call: ProviderCall) -> ProviderResult:
        """Run one model call."""
        ...


class Reservation(Protocol):
    """A hold on budget for one call, returned by :class:`SpendGuard`."""

    @property
    def amount_usd(self) -> Decimal:
        """The amount held."""
        ...


class SpendGuard[R: Reservation](Protocol):
    """Budget enforcement (#49). Must fail closed.

    Generic over its own reservation type, which only it needs to understand.
    """

    async def reserve(
        self,
        owner_id: uuid.UUID,
        role: Role,
        model: str,
        amount_usd: Decimal,
        within: R | None = None,
    ) -> R:
        """Hold ``amount_usd``, or raise :class:`BudgetExceededError`.

        ``within``: an open hold of the same owner (an envelope) to draw this
        hold from. Up to what the envelope has left moves from it to the new
        hold, so only the rest is checked against the budgets; the envelope
        shrinks by the amount drawn. Releasing a drawn hold returns its money
        to the budget, not to the envelope."""
        ...

    async def settle(
        self,
        reservation: R,
        usage: Usage,
        cost_usd: Decimal,
        provider_request_id: str | None = None,
    ) -> None:
        """Replace the hold with the actual cost and record the usage, with
        the provider's request id when the provider answered (#63)."""
        ...

    async def release(self, reservation: R) -> None:
        """Drop the hold (the call failed and was not billed)."""
        ...


class BudgetExceededError(RuntimeError):
    """A call was refused because it could push spend past a budget."""


class ProviderError(RuntimeError):
    """A provider call failed.

    ``may_be_billed`` is False only when the provider certainly did not bill
    the call (it answered with an error status). Otherwise the gateway
    charges the full reservation, so the ledger never under-counts. The
    message must not contain prompt or response text.
    """

    def __init__(
        self,
        message: str,
        *,
        may_be_billed: bool,
        status: int | None = None,
        error_type: str | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.may_be_billed = may_be_billed
        # The provider's own classification (#118 run 3: a 400 for an empty
        # credit balance looked like any other 400). Identifiers only, never
        # the provider's message text.
        self.status = status
        self.error_type = error_type
        self.error_code = error_code


class RedactionUnavailableError(ProviderError):
    """The second redaction layer (the local model, #155) could not run, so
    the call is refused before anything is reserved or sent: fail closed.
    Callers handle it like any provider failure that wasn't billed."""

    def __init__(self, message: str) -> None:
        super().__init__(message, may_be_billed=False)


class SecondLayer(Protocol):
    """A redactor run after the regex filter on every text (#155, ADR 0033).

    Returns, for each text in order, the redacted text and the kinds found.
    Any failure must raise; the gateway then refuses the call. ``scope`` is
    the owner: a layer that caches results keeps each owner's apart (#280).
    """

    async def redact(
        self, texts: Sequence[str], *, scope: str
    ) -> list[tuple[str, list[str]]]:
        """Redact ``texts``; raise on any failure."""
        ...


_REGEX_MARKER = re.compile(r"\[REDACTED:[A-Z_]+\]")


def _keeps_markers(before: str, after: str) -> bool:
    """Every regex marker in ``before`` is still in ``after``, as often."""
    want = Counter(m.group() for m in _REGEX_MARKER.finditer(before))
    have = Counter(m.group() for m in _REGEX_MARKER.finditer(after))
    return all(have[k] >= n for k, n in want.items())


def _well_formed(item: object) -> bool:
    """A second-layer answer for one text: ``(str, [str, ...])``."""
    return (
        isinstance(item, tuple)
        and len(item) == 2
        and isinstance(item[0], str)
        and isinstance(item[1], list)
        and all(isinstance(k, str) for k in item[1])
    )


@dataclass
class _Cap[R: Reservation]:
    """A confirmed amount (ADR 0043 D4): the envelope every call of a
    capped view draws from, and what is left of it."""

    envelope: R
    left: Decimal


class Gateway[R: Reservation]:
    """The single, guarded path to a model provider."""

    def __init__(
        self,
        models: RoleModels,
        provider: Provider,
        guard: SpendGuard[R],
        second_layer: SecondLayer | None = None,
    ) -> None:
        self._models = models
        self._provider = provider
        self._guard = guard
        self._second_layer = second_layer
        self._cap: _Cap[R] | None = None

    @property
    def spend_guard(self) -> SpendGuard[R]:
        """The spend guard, for reading its limits. Calls still go through
        :meth:`complete`, which holds budget for each one."""
        return self._guard

    def output_cap(self, role: Role) -> int:
        """The output token cap a call for ``role`` is held at."""
        return self._models.max_tokens_for(role)

    def capped(self, envelope: R) -> Gateway[R]:
        """A view of this gateway whose calls all draw from ``envelope``
        (from :meth:`hold_budget`) and stop at it (ADR 0043 D4).

        A call whose worst case doesn't fit in what is left of the envelope
        raises :class:`BudgetExceededError` before anything is held or sent.
        The owner confirmed exactly that amount, so a call is never topped
        up from the daily budget. Each view counts its own calls, so use one
        view per confirmed turn."""
        view = copy.copy(self)
        view._cap = _Cap(envelope, envelope.amount_usd)
        return view

    async def _second_pass(
        self, messages: list[Message], kinds: set[str], owner_id: uuid.UUID
    ) -> list[Message]:
        """Run the second layer on the already regex-redacted messages. Any
        failure, an answer of the wrong shape, or a regex marker missing
        from the answer refuses the call.

        The system prompt is not sent: it is code-written and trusted, and
        the model could only mangle it. The messages carry everything from
        the owner and from outside (emails, pages, documents)."""
        if self._second_layer is None:  # pragma: no cover - checked by the caller
            raise RedactionUnavailableError("no second layer")
        texts = [m.content for m in messages]
        if not texts:
            return messages
        try:
            out = await self._second_layer.redact(texts, scope=owner_id.hex)
        except Exception as exc:  # fail closed on anything
            log.warning(
                "second redaction layer failed; model call refused",
                extra={"error": type(exc).__name__},
            )
            raise RedactionUnavailableError("redaction unavailable") from None
        if len(out) != len(texts) or not all(_well_formed(item) for item in out):
            raise RedactionUnavailableError("redaction answer malformed")
        # Defence in depth: the second layer may add markers, never remove
        # one the regex layer put there (that would put a secret back).
        for before, (after, _) in zip(texts, out, strict=True):
            if not _keeps_markers(before, after):
                log.warning("second redaction layer dropped a marker; call refused")
                raise RedactionUnavailableError("redaction answer lost a marker")
        for _, found in out:
            kinds.update(found)
        return [
            Message(role=m.role, content=text)
            for m, (text, _) in zip(messages, out, strict=True)
        ]

    def worst_case_usd(self, role: Role, input_text: str) -> Decimal:
        """The hold one call for ``role`` with ``input_text`` would take, at
        the role's output cap (before redaction, which only shortens)."""
        model = self._models.model_for(role)
        return worst_case_cost(
            model, estimate_input_tokens(input_text), self._models.max_tokens_for(role)
        )

    async def hold_budget(
        self, owner_id: uuid.UUID, role: Role, amount_usd: Decimal
    ) -> R:
        """Hold ``amount_usd`` up front for a multi-call step (the Board,
        #141), or raise :class:`BudgetExceededError`. Pass the result as
        ``ModelRequest.budget`` so each call's hold is drawn from it, and
        :meth:`release_budget` it on every way out. Shielded like a call's
        hold: a cancellation that lands while the envelope is being written
        waits for it, so it is never written but lost (review of #198)."""
        with anyio.CancelScope(shield=True):
            envelope = await self._guard.reserve(
                owner_id, role, self._models.model_for(role), amount_usd
            )
        return envelope

    async def release_budget(self, envelope: R) -> None:
        """Release what is left of an envelope from :meth:`hold_budget`."""
        with anyio.CancelScope(shield=True):
            await self._guard.release(envelope)

    async def complete(self, request: ModelRequest) -> ModelResponse:
        """Redact, reserve budget, call the model, settle, log metadata."""
        model = self._models.model_for(request.role)
        cap = self._models.max_tokens_for(request.role)
        if request.max_tokens is not None and request.max_tokens > cap:
            msg = f"max_tokens {request.max_tokens} is above the {request.role} cap"
            raise ValueError(msg)
        max_tokens = request.max_tokens or cap
        request_id = uuid.uuid4()

        kinds: set[str] = set()
        system_r = redact(request.system)
        kinds.update(f.kind for f in system_r.findings)
        messages: list[Message] = []
        for m in request.messages:
            r = redact(m.content)
            kinds.update(f.kind for f in r.findings)
            messages.append(Message(role=m.role, content=r.text))
        system_text = system_r.text
        if self._second_layer is not None:
            messages = await self._second_pass(messages, kinds, request.owner_id)
        call = ProviderCall(
            model=model,
            system=system_text,
            messages=tuple(messages),
            max_tokens=max_tokens,
            effort=request.effort,
            response_schema=request.response_schema,
        )

        estimate = estimate_input_tokens(
            call.system + "".join(m.content for m in call.messages)
        )
        worst = worst_case_cost(model, estimate, call.max_tokens)
        confirmed = self._cap
        if confirmed is not None and request.budget in (None, confirmed.envelope):
            if worst > confirmed.left:
                log.info(
                    "confirmed amount reached",
                    extra={"request_id": Ref(request_id), "role": request.role.value},
                )
                msg = "the confirmed amount is used up"
                raise BudgetExceededError(msg)
            request = dataclasses.replace(request, budget=confirmed.envelope)
            confirmed.left -= worst
        # Shielded: a cancellation that lands while the hold is being written
        # waits for it, so the hold is never written but lost.
        with anyio.CancelScope(shield=True):
            if request.budget is None:
                reservation = await self._guard.reserve(
                    request.owner_id, request.role, model, worst
                )
            else:
                reservation = await self._guard.reserve(
                    request.owner_id,
                    request.role,
                    model,
                    worst,
                    within=request.budget,  # type: ignore[arg-type]
                )
        try:
            await anyio.lowlevel.checkpoint_if_cancelled()
        except BaseException:
            # Cancelled before anything was sent: nothing can be billed.
            with anyio.CancelScope(shield=True):
                await self._guard.release(reservation)
            raise

        started = time.monotonic()
        try:
            # A refused outbound request is audited for this owner (#69).
            with egress.acting_for(request.owner_id):
                result = await self._provider.complete(call)
        except BaseException as exc:
            # Release the hold only when the provider certainly didn't bill;
            # anything else (timeouts, dropped connections, cancellation,
            # bugs) is charged at the reserved worst case. Shielded, so a
            # cancelled call (client gone, shutdown) still closes its hold.
            billed = not (isinstance(exc, ProviderError) and not exc.may_be_billed)
            with anyio.CancelScope(shield=True):
                if billed:
                    await self._guard.settle(reservation, Usage(), worst)
                else:
                    await self._guard.release(reservation)
            log.warning(
                "model call failed",
                extra={
                    "request_id": Ref(request_id),
                    "role": request.role.value,
                    "model": model,
                    "error": type(exc).__name__,
                    "status": getattr(exc, "status", None),
                    "error_type": getattr(exc, "error_type", None),
                    "error_code": getattr(exc, "error_code", None),
                    "charged_usd": str(worst) if billed else "0",
                },
            )
            raise
        cost = cost_of(model, result.usage)
        with anyio.CancelScope(shield=True):
            await self._guard.settle(
                reservation, result.usage, cost, result.provider_request_id
            )

        redacted_kinds = tuple(sorted(kinds))
        log.info(
            "model call",
            extra={
                "request_id": Ref(request_id),
                "provider_request_id": Ref.or_text(
                    "provider_request", result.provider_request_id
                ),
                "role": request.role.value,
                "model": model,
                "input_tokens": result.usage.input_tokens,
                "cache_write_tokens": result.usage.cache_write_5m_tokens
                + result.usage.cache_write_1h_tokens,
                "cache_read_tokens": result.usage.cache_read_tokens,
                "output_tokens": result.usage.output_tokens,
                "cost_usd": str(cost),
                "stop_reason": result.stop_reason,
                "redacted_kinds": list(redacted_kinds),
                "duration_ms": round((time.monotonic() - started) * 1000),
            },
        )
        return ModelResponse(
            text=result.text,
            model=model,
            role=request.role,
            usage=result.usage,
            cost_usd=cost,
            stop_reason=result.stop_reason,
            request_id=request_id,
            redacted_kinds=redacted_kinds,
        )
