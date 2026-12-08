"""The gateway: model choice, DLP before send, budget hooks, logging."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from decimal import Decimal

import anyio
import pytest

from jarvis_agents.fake import FakeHold, FakeProvider, FakeSpendGuard
from jarvis_agents.gateway import (
    MAX_OUTPUT_TOKENS,
    BudgetExceededError,
    Effort,
    Gateway,
    Message,
    ModelRequest,
    ProviderCall,
    ProviderError,
    ProviderResult,
)
from jarvis_agents.pricing import Usage, cost_of
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def guard() -> FakeSpendGuard:
    return FakeSpendGuard()


OWNER = uuid.UUID("00000000-0000-4000-8000-000000000001")
# A Luhn-valid test card number, built at runtime so scanners don't flag it.
CARD = "4111" + " 1111" * 3
PRIVATE_NOTE = "remind me about the dentist on friday"


def _request(
    role: Role = Role.ROUTER, text: str = "hello", **kw: object
) -> ModelRequest:
    return ModelRequest(
        owner_id=OWNER,
        role=role,
        system=str(kw.pop("system", "You are a careful assistant.")),
        messages=[Message(role="user", content=text)],
        max_tokens=int(kw.pop("max_tokens", 500)),  # type: ignore[call-overload]
    )


def _gateway(provider: FakeProvider, guard: FakeSpendGuard) -> Gateway[FakeHold]:
    return Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)


@pytest.mark.parametrize("role", list(Role))
async def test_each_role_uses_its_model(role: Role, guard: FakeSpendGuard) -> None:
    provider = FakeProvider()
    resp = await _gateway(provider, guard).complete(_request(role))
    assert provider.calls[0].model == DEFAULT_MODELS[role]
    assert resp.model == DEFAULT_MODELS[role]
    assert resp.role is role


async def test_high_stakes_verifier_uses_its_own_override(
    guard: FakeSpendGuard,
) -> None:
    models = RoleModels.with_overrides(
        {
            Role.VERIFIER: "claude-sonnet-5-5",
            Role.VERIFIER_HIGH_STAKES: "claude-opus-5-5",
        }
    )
    provider = FakeProvider()
    gw = Gateway(models, provider, guard)
    await gw.complete(_request(Role.VERIFIER))
    await gw.complete(_request(Role.VERIFIER_HIGH_STAKES))
    assert [c.model for c in provider.calls] == ["claude-sonnet-5-5", "claude-opus-5-5"]


async def test_dlp_runs_before_the_provider_sees_anything(
    guard: FakeSpendGuard,
) -> None:
    provider = FakeProvider()
    resp = await _gateway(provider, guard).complete(
        _request(
            text=f"my card is {CARD}, otp 482913",
            system=f"Context: account card {CARD}",
        )
    )
    call: ProviderCall = provider.calls[0]
    sent = call.system + "".join(m.content for m in call.messages)
    assert "my card is" in sent and "Context: account card" in sent  # control
    assert CARD not in sent
    assert "4111" not in sent
    assert "482913" not in sent
    assert "CARD" in resp.redacted_kinds
    assert "OTP" in resp.redacted_kinds


async def test_logs_hold_metadata_but_no_text(
    guard: FakeSpendGuard, caplog: pytest.LogCaptureFixture
) -> None:
    provider = FakeProvider(script=["sure, noted the dentist appointment"])
    with caplog.at_level(logging.DEBUG, logger="jarvis.agents"):
        resp = await _gateway(provider, guard).complete(_request(text=PRIVATE_NOTE))
    assert caplog.records
    for rec in caplog.records:
        rendered = rec.getMessage() + repr(vars(rec))
        assert "dentist" not in rendered
        assert "careful assistant" not in rendered
    rec = caplog.records[-1]
    assert rec.__dict__["model"] == DEFAULT_MODELS[Role.ROUTER]
    assert rec.__dict__["role"] == "router"
    assert rec.__dict__["cost_usd"] == str(resp.cost_usd)
    assert rec.__dict__["request_id"] == str(resp.request_id)


async def test_cost_is_settled_from_actual_usage(guard: FakeSpendGuard) -> None:
    provider = FakeProvider()
    resp = await _gateway(provider, guard).complete(_request(Role.CEO, "plan my week"))
    assert resp.cost_usd == cost_of("claude-opus-5-5", resp.usage)
    assert not guard.held
    ((hold, usage, cost),) = guard.settled
    assert hold.owner_id == OWNER
    assert hold.role is Role.CEO
    assert usage == resp.usage
    assert cost == resp.cost_usd
    # The reservation was a true upper bound.
    assert hold.amount_usd >= cost


async def test_budget_refusal_means_no_call() -> None:
    guard = FakeSpendGuard(limit_usd=Decimal("0.000001"))
    provider = FakeProvider()
    with pytest.raises(BudgetExceededError):
        await _gateway(provider, guard).complete(_request())
    assert provider.calls == []
    assert guard.settled == []


async def test_unknown_failure_is_charged_at_worst_case(
    guard: FakeSpendGuard, caplog: pytest.LogCaptureFixture
) -> None:
    provider = FakeProvider(error=ConnectionError("upstream down"))
    with (
        caplog.at_level(logging.WARNING, logger="jarvis.agents"),
        pytest.raises(ConnectionError),
    ):
        await _gateway(provider, guard).complete(_request(text=PRIVATE_NOTE))
    assert not guard.held
    assert guard.released == []
    ((hold, usage, cost),) = guard.settled
    assert cost == hold.amount_usd
    assert usage == Usage()
    assert all("dentist" not in repr(vars(r)) for r in caplog.records)
    assert caplog.records[-1].__dict__["charged_usd"] == str(cost)


async def test_unbilled_provider_error_releases_the_hold(
    guard: FakeSpendGuard,
) -> None:
    provider = FakeProvider(error=ProviderError("HTTP 400", may_be_billed=False))
    with pytest.raises(ProviderError):
        await _gateway(provider, guard).complete(_request())
    assert guard.settled == []
    assert len(guard.released) == 1


async def test_effort_is_passed_through(guard: FakeSpendGuard) -> None:
    provider = FakeProvider()
    req = ModelRequest(
        owner_id=OWNER,
        role=Role.DEPARTMENT,
        system="s",
        messages=[Message(role="user", content="x")],
        max_tokens=10,
        effort=Effort.LOW,
    )
    await _gateway(provider, guard).complete(req)
    assert provider.calls[0].effort is Effort.LOW
    assert provider.calls[0].max_tokens == 10


@pytest.mark.parametrize("max_tokens", [0, -5, MAX_OUTPUT_TOKENS + 1])
def test_max_tokens_bounds(max_tokens: int) -> None:
    with pytest.raises(ValueError, match="max_tokens"):
        _request(max_tokens=max_tokens)


def test_request_must_start_with_user() -> None:
    with pytest.raises(ValueError, match="first message"):
        ModelRequest(
            owner_id=OWNER,
            role=Role.ROUTER,
            system="s",
            messages=[Message(role="assistant", content="hi")],
            max_tokens=10,
        )
    with pytest.raises(ValueError, match="at least one"):
        ModelRequest(
            owner_id=OWNER, role=Role.ROUTER, system="s", messages=[], max_tokens=10
        )


async def test_fake_script_exhaustion_fails_loudly(guard: FakeSpendGuard) -> None:
    gw = _gateway(FakeProvider(script=[]), guard)
    with pytest.raises(AssertionError, match="exhausted"):
        await gw.complete(_request())
    assert len(guard.settled) == 1  # not proven unbilled, so charged


async def test_role_cap_is_the_default_max_tokens(guard: FakeSpendGuard) -> None:
    provider = FakeProvider()
    req = ModelRequest(
        owner_id=OWNER,
        role=Role.CEO,
        system="s",
        messages=[Message(role="user", content="x")],
    )
    await _gateway(provider, guard).complete(req)
    assert provider.calls[0].max_tokens == 4096


async def test_max_tokens_above_role_cap_refused(guard: FakeSpendGuard) -> None:
    provider = FakeProvider()
    with pytest.raises(ValueError, match="router cap"):
        await _gateway(provider, guard).complete(_request(max_tokens=1025))
    assert provider.calls == []
    assert guard.held == [] and guard.settled == []


async def test_lower_max_tokens_allowed_and_bounds_the_hold(
    guard: FakeSpendGuard,
) -> None:
    provider = FakeProvider()
    await _gateway(provider, guard).complete(_request(Role.CEO, max_tokens=100))
    assert provider.calls[0].max_tokens == 100
    ((hold, _, _),) = guard.settled
    small = hold.amount_usd
    await _gateway(provider, guard).complete(_request(Role.CEO))
    assert guard.settled[1][0].amount_usd > small


async def test_response_schema_is_passed_through(guard: FakeSpendGuard) -> None:
    provider = FakeProvider(script=['{"ok": true}'])
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    req = ModelRequest(
        owner_id=OWNER,
        role=Role.ROUTER,
        system="s",
        messages=[Message(role="user", content="x")],
        response_schema=schema,
    )
    await _gateway(provider, guard).complete(req)
    assert provider.calls[0].response_schema == schema


class CheckpointGuard(FakeSpendGuard):
    """A guard whose settle and release yield to the event loop, like the DB
    guard's thread hop, so a pending cancellation can strike there."""

    async def settle(
        self,
        reservation: FakeHold,
        usage: Usage,
        cost_usd: Decimal,
        provider_request_id: str | None = None,
    ) -> None:
        await anyio.sleep(0)
        await super().settle(reservation, usage, cost_usd, provider_request_id)

    async def release(self, reservation: FakeHold) -> None:
        await anyio.sleep(0)
        await super().release(reservation)


class HangingProvider(FakeProvider):
    """A provider call that never returns, until it's cancelled."""

    async def complete(self, call: ProviderCall) -> ProviderResult:
        self.calls.append(call)
        await anyio.sleep_forever()
        raise AssertionError  # pragma: no cover


async def test_cancelled_call_is_charged_at_worst_case() -> None:
    """A cancelled call (client gone, shutdown, timeout) may still be billed:
    the hold is settled at the reserved worst case, never left open."""
    guard = CheckpointGuard()
    provider = HangingProvider()
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)
    with anyio.move_on_after(0.05) as scope:
        await gw.complete(_request())
    assert scope.cancelled_caught
    assert provider.calls
    assert guard.held == []
    ((hold, usage, cost),) = guard.settled
    assert cost == hold.amount_usd > 0
    assert usage == Usage()


async def test_cancelled_task_group_still_settles() -> None:
    guard = CheckpointGuard()
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), HangingProvider(), guard)
    async with anyio.create_task_group() as tg:
        tg.start_soon(gw.complete, _request())
        await anyio.sleep(0.05)
        tg.cancel_scope.cancel()
    assert guard.held == []
    assert len(guard.settled) == 1


class SlowReserveGuard(CheckpointGuard):
    """Reserve takes a while, so a cancellation lands while it runs."""

    async def reserve(
        self,
        owner_id: uuid.UUID,
        role: Role,
        model: str,
        amount_usd: Decimal,
        within: FakeHold | None = None,
    ) -> FakeHold:
        await anyio.sleep(0.05)
        return await super().reserve(owner_id, role, model, amount_usd, within)


async def test_cancelled_while_reserving_releases_the_hold() -> None:
    """Cancelled before anything was sent: the hold is written, then released."""
    guard = SlowReserveGuard()
    provider = FakeProvider(script=["never sent"])
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)
    with anyio.move_on_after(0.01) as scope:
        await gw.complete(_request())
    assert scope.cancelled_caught
    assert provider.calls == []
    assert guard.held == [] and guard.settled == []
    assert len(guard.released) == 1


async def test_provider_request_id_is_logged_as_a_typed_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from jarvis_guardian.dlp import Ref

    class WithId(FakeProvider):
        async def complete(self, call: ProviderCall) -> ProviderResult:
            r = await super().complete(call)
            return ProviderResult(
                r.text, r.usage, r.stop_reason, "req_011CUVt8fGq2LbyF9pKz3"
            )

    with caplog.at_level(logging.INFO, logger="jarvis.agents.gateway"):
        await _gateway(WithId(), FakeSpendGuard()).complete(_request())
    (record,) = [r for r in caplog.records if r.getMessage() == "model call"]
    value = record.__dict__["provider_request_id"]
    assert (
        isinstance(value, Ref) and value == "provider_request:req_011CUVt8fGq2LbyF9pKz3"
    )


# --- the second redaction layer (#155, ADR 0033) -----------------------------------


class FakeSecondLayer:
    """Replaces "Baker Street" with a model marker; records what it saw."""

    def __init__(self, fail: Exception | None = None, answer: object = None) -> None:
        self.seen: list[list[str]] = []
        self.scopes: list[str | None] = []
        self.fail = fail
        self.answer = answer

    async def redact(
        self, texts: Sequence[str], *, scope: str
    ) -> list[tuple[str, list[str]]]:
        self.seen.append(list(texts))
        self.scopes.append(scope)
        if self.fail is not None:
            raise self.fail
        if self.answer is not None:
            return self.answer  # type: ignore[return-value]
        out = []
        for t in texts:
            hit = "Baker Street" in t
            out.append(
                (
                    t.replace("Baker Street", "[REDACTED:MODEL_STREET_ADDRESS]"),
                    ["MODEL_STREET_ADDRESS"] if hit else [],
                )
            )
        return out


def _layered(
    provider: FakeProvider, guard: FakeSpendGuard, layer: FakeSecondLayer
) -> Gateway[FakeHold]:
    return Gateway(
        RoleModels(models=DEFAULT_MODELS), provider, guard, second_layer=layer
    )


async def test_second_layer_runs_after_the_regex_and_before_the_provider(
    guard: FakeSpendGuard,
) -> None:
    provider = FakeProvider()
    layer = FakeSecondLayer()
    resp = await _layered(provider, guard, layer).complete(
        _request(text=f"I live at 1 Baker Street, card {CARD}", system="Be kind.")
    )
    # The layer sees regex-redacted text only: the card is already gone.
    assert CARD not in "".join(layer.seen[0])
    # The system prompt is code-written and trusted: never sent to the layer.
    assert layer.seen[0] == [layer.seen[0][0]] and "Be kind." not in layer.seen[0]
    assert "[REDACTED:CARD]" in layer.seen[0][0]
    call = provider.calls[0]
    assert "Baker Street" not in call.messages[0].content
    assert "[REDACTED:MODEL_STREET_ADDRESS]" in call.messages[0].content
    assert call.system == "Be kind."
    assert (
        "MODEL_STREET_ADDRESS" in resp.redacted_kinds and "CARD" in resp.redacted_kinds
    )
    # The layer's cache is kept per owner (#280).
    assert layer.scopes == [OWNER.hex]


@pytest.mark.parametrize(
    "layer",
    [
        FakeSecondLayer(fail=ConnectionError("sidecar down")),
        FakeSecondLayer(fail=TimeoutError()),
        FakeSecondLayer(answer=[("one", []), ("two", [])]),  # wrong count
        FakeSecondLayer(answer=[(1, [])]),  # wrong types
        FakeSecondLayer(answer=[("a", [1])]),  # kinds not strings
        FakeSecondLayer(answer=[("a",)]),  # not pairs
    ],
)
async def test_a_failing_second_layer_refuses_the_call(
    guard: FakeSpendGuard, layer: FakeSecondLayer
) -> None:
    from jarvis_agents.gateway import RedactionUnavailableError

    provider = FakeProvider()
    with pytest.raises(RedactionUnavailableError) as err:
        await _layered(provider, guard, layer).complete(_request(text="hello"))
    assert provider.calls == []  # nothing was sent
    assert not guard.held and guard.spent == 0  # nothing reserved or charged
    assert isinstance(err.value, ProviderError) and not err.value.may_be_billed
    # Control: the same gateway without the layer calls the provider.
    await _gateway(provider, guard).complete(_request(text="hello"))
    assert len(provider.calls) == 1


async def test_a_second_layer_that_drops_a_regex_marker_refuses_the_call(
    guard: FakeSpendGuard,
) -> None:
    """Defence in depth: whatever the sidecar returns, a regex marker that
    went missing (a secret put back, or text swapped) stops the call."""
    from jarvis_agents.gateway import RedactionUnavailableError

    class PutsItBack(FakeSecondLayer):
        async def redact(
            self, texts: Sequence[str], *, scope: str
        ) -> list[tuple[str, list[str]]]:
            return [(t.replace("[REDACTED:CARD]", CARD), []) for t in texts]

    provider = FakeProvider()
    with pytest.raises(RedactionUnavailableError, match="marker"):
        await _layered(provider, guard, PutsItBack()).complete(
            _request(text=f"card {CARD}")
        )
    assert provider.calls == []
    # Control: adding markers is fine.
    await _layered(provider, guard, FakeSecondLayer()).complete(
        _request(text=f"card {CARD} at 1 Baker Street")
    )
    assert len(provider.calls) == 1


# --- a confirmed amount is a hard cap (ADR 0043 D4, #419) ----------------------------


async def test_a_capped_view_draws_every_call_from_its_envelope() -> None:
    guard = FakeSpendGuard(limit_usd=Decimal(1))
    provider = FakeProvider(script=["one", "two"])
    gw = _gateway(provider, guard)
    one = _one_call()
    envelope = await gw.hold_budget(OWNER, Role.DEPARTMENT, one * 2 + Decimal("0.01"))
    capped = gw.capped(envelope)
    await capped.complete(_request())
    await capped.complete(_request())
    assert len(provider.calls) == 2
    # Both holds came out of the envelope, not the daily budget.
    assert envelope.amount_usd == Decimal("0.01")
    await gw.release_budget(envelope)


async def test_a_capped_view_refuses_a_call_that_does_not_fit() -> None:
    """The owner confirmed exactly this much: a call whose worst case is
    more than what is left is refused before anything is held or sent, even
    when the daily budget has plenty of room."""
    guard = FakeSpendGuard(limit_usd=Decimal(1000))
    provider = FakeProvider(script=["one", "two"])
    gw = _gateway(provider, guard)
    one = _one_call()
    envelope = await gw.hold_budget(OWNER, Role.DEPARTMENT, one + one / 2)
    capped = gw.capped(envelope)
    await capped.complete(_request())
    with pytest.raises(BudgetExceededError):
        await capped.complete(_request())
    assert len(provider.calls) == 1
    assert guard.held == [envelope]  # no hold was written for the refused call
    await gw.release_budget(envelope)
    # The gateway itself is not capped: only the view is.
    await gw.complete(_request())
    assert len(provider.calls) == 2


def _one_call() -> Decimal:
    """The worst case of one ``_request()`` (500 output tokens)."""
    from jarvis_agents.pricing import estimate_input_tokens, worst_case_cost

    text = "You are a careful assistant." + "hello"
    return worst_case_cost(
        DEFAULT_MODELS[Role.ROUTER], estimate_input_tokens(text), 500
    )
