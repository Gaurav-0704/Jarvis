"""The Anthropic adapter, against a mocked HTTP transport (no network)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx2
import pytest

from jarvis_agents.anthropic_provider import (
    API_BASE_URL,
    AnthropicEnvironmentError,
    AnthropicProvider,
    anthropic_env_names,
    check_no_anthropic_env,
)
from jarvis_agents.fake import FakeSpendGuard
from jarvis_agents.gateway import (
    Effort,
    Gateway,
    Message,
    ModelRequest,
    ProviderCall,
    ProviderError,
)
from jarvis_agents.pricing import Usage
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels

pytestmark = pytest.mark.anyio

# Built at runtime so secret scanners don't flag a key-shaped literal.
KEY = "sk-" + "ant-api03-" + "t" * 40
Handler = Callable[[httpx2.Request], httpx2.Response]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _message(**usage: object) -> dict[str, object]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": "Noted."},
            {"type": "text", "text": " Done."},
        ],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 120, "output_tokens": 40, **usage},
    }


def _provider(handler: Handler) -> AnthropicProvider:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return AnthropicProvider(KEY, max_retries=0, http_client=client)


def _call(effort: Effort = Effort.MEDIUM) -> ProviderCall:
    return ProviderCall(
        model="claude-sonnet-5-5",
        system="system text",
        messages=(Message(role="user", content="hello"),),
        max_tokens=256,
        effort=effort,
    )


def _request() -> ModelRequest:
    return ModelRequest(
        owner_id=uuid.uuid4(),
        role=Role.ROUTER,
        system="s",
        messages=[Message(role="user", content="hi")],
        max_tokens=100,
    )


async def test_request_shape_and_auth() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=_message(), headers={"request-id": "req_1"})

    result = await _provider(handler).complete(_call(Effort.LOW))
    (req,) = seen
    assert str(req.url) == f"{API_BASE_URL}/v1/messages"
    # SDK 2.x sends the API key as a bearer token, and only once.
    assert req.headers.get_list("authorization") == [f"Bearer {KEY}"]
    assert "x-api-key" not in req.headers
    body = json.loads(req.content)
    assert body["model"] == "claude-sonnet-5-5"
    assert body["max_tokens"] == 256
    assert body["system"] == "system text"
    assert body["messages"] == [{"role": "user", "content": "hello"}]
    assert body["output_config"] == {"effort": "low"}
    assert body["cache_control"] == {"type": "ephemeral"}
    assert "tools" not in body
    assert "thinking" not in body
    assert result.text == "Noted. Done."
    assert result.stop_reason == "end_turn"
    assert result.provider_request_id == "req_1"
    assert result.usage == Usage(input_tokens=120, output_tokens=40)


async def test_cache_usage_mapping() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json=_message(
                cache_creation_input_tokens=300,
                cache_read_input_tokens=900,
                cache_creation={
                    "ephemeral_5m_input_tokens": 200,
                    "ephemeral_1h_input_tokens": 100,
                },
            ),
        )

    result = await _provider(handler).complete(_call())
    assert result.usage == Usage(
        input_tokens=120,
        cache_write_5m_tokens=200,
        cache_write_1h_tokens=100,
        cache_read_tokens=900,
        output_tokens=40,
    )


@pytest.mark.parametrize("status", [400, 401, 429, 500, 529])
async def test_error_status_is_not_billed(status: int) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            status,
            json={"type": "error", "error": {"type": "x", "message": "echo hello"}},
            headers={"request-id": "req_err"},
        )

    with pytest.raises(ProviderError) as exc:
        await _provider(handler).complete(_call())
    assert exc.value.may_be_billed is False
    assert str(status) in str(exc.value)
    assert "hello" not in str(exc.value)
    assert exc.value.__cause__ is None


async def test_connection_failure_may_be_billed() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("timed out", request=request)

    with pytest.raises(ProviderError) as exc:
        await _provider(handler).complete(_call())
    assert exc.value.may_be_billed is True


async def test_gateway_charges_worst_case_when_billing_is_unknown() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("timed out", request=request)

    guard = FakeSpendGuard()
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), _provider(handler), guard)
    with pytest.raises(ProviderError):
        await gw.complete(_request())
    ((hold, usage, cost),) = guard.settled
    assert usage == Usage()
    assert cost == hold.amount_usd > Decimal(0)
    assert guard.released == []


async def test_gateway_releases_when_not_billed() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(400, json={"type": "error", "error": {}})

    guard = FakeSpendGuard()
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), _provider(handler), guard)
    with pytest.raises(ProviderError):
        await gw.complete(_request())
    assert guard.settled == []
    assert len(guard.released) == 1


@pytest.mark.parametrize(
    "name",
    [
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_AUTH_TOKEN",
        "anthropic_profile",
    ],
)
def test_any_anthropic_variable_blocks_the_adapter(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(name, "value-that-must-not-leak")
    with pytest.raises(AnthropicEnvironmentError) as exc:
        AnthropicProvider(KEY)
    assert "value-that-must-not-leak" not in str(exc.value)
    assert name.upper() in str(exc.value).upper()


def test_env_check_reports_names_only() -> None:
    env = {"ANTHROPIC_CUSTOM_HEADERS": "x: y", "PATH": "/bin"}
    assert anthropic_env_names(env) == ["ANTHROPIC_CUSTOM_HEADERS"]
    check_no_anthropic_env({"PATH": "/bin"})  # no error


def test_empty_key_refused() -> None:
    with pytest.raises(ValueError, match="API key"):
        AnthropicProvider("")


async def test_response_schema_becomes_output_format() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=_message())

    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    }
    call = ProviderCall(
        model="claude-sonnet-5-5",
        system="s",
        messages=(Message(role="user", content="x"),),
        max_tokens=50,
        effort=Effort.LOW,
        response_schema=schema,
    )
    await _provider(handler).complete(call)
    body = json.loads(seen[0].content)
    assert body["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": schema},
    }


@pytest.mark.parametrize(
    ("status", "error", "kind"),
    [
        # #118 run 3: an empty credit balance came back as a plain 400.
        (
            400,
            {"type": "invalid_request_error", "message": "x"},
            "invalid_request_error",
        ),
        (
            429,
            {
                "type": "rate_limit_error",
                "message": "x",
                "details": {"error_code": "enforced_spend_limit_reached"},
            },
            "rate_limit_error/enforced_spend_limit_reached",
        ),
        (402, {"type": "billing_error", "message": "x"}, "billing_error"),
    ],
)
async def test_error_type_and_code_are_kept(
    status: int, error: dict[str, Any], kind: str
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            status,
            json={"type": "error", "error": error},
            headers={"request-id": "req_err"},
        )

    with pytest.raises(ProviderError) as exc:
        await _provider(handler).complete(_call())
    assert f"HTTP {status} {kind} (req_err)" in str(exc.value)
    assert exc.value.status == status
    assert exc.value.error_type == error["type"]


async def test_free_text_in_error_fields_is_not_kept() -> None:
    """Only identifiers: an error type or request id with spaces or prompt
    text in it is dropped, never logged."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            400,
            json={
                "type": "error",
                "error": {"type": "say hello world", "message": "x"},
            },
            headers={"request-id": "id with spaces"},
        )

    with pytest.raises(ProviderError) as exc:
        await _provider(handler).complete(_call())
    assert "hello" not in str(exc.value)
    assert "spaces" not in str(exc.value)
    assert exc.value.error_type is None
    assert "HTTP 400 unknown (unknown)" in str(exc.value)
