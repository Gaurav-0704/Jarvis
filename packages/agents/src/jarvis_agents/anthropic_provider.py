"""Anthropic provider adapter (ADR 0007).

This is the only module in the repo that imports the ``anthropic`` SDK
(a repo test enforces it). The gateway calls it; nothing else may.

Credentials and endpoint are explicit: the key is passed in from
``JARVIS_ANTHROPIC_API_KEY`` and the base URL is fixed. Because the SDK
reads several ``ANTHROPIC_*`` environment variables on its own (base URL,
extra headers, auth token, profiles), the adapter refuses to start if any
variable with that prefix exists in the process environment.

Not enabled on purpose: server-side refusal fallbacks (they would run and
bill a model other than the one configured for the role), tools, and any
server tools. Its HTTP client comes from the egress allowlist
(:mod:`jarvis_guardian.egress`). A refusal comes back as
``stop_reason == "refusal"`` for the caller to handle.
"""

from __future__ import annotations

import os
import re
from typing import Literal

import anthropic
import httpx2
from anthropic.types import (
    AssistantMessageParam,
    CacheControlEphemeralParam,
    JSONOutputFormatParam,
    OutputConfigParam,
    UserMessageParam,
)

from jarvis_agents.gateway import (
    Effort,
    Message,
    ProviderCall,
    ProviderError,
    ProviderResult,
)
from jarvis_agents.pricing import Usage
from jarvis_guardian import egress

_EFFORT: dict[Effort, Literal["low", "medium", "high"]] = {
    Effort.LOW: "low",
    Effort.MEDIUM: "medium",
    Effort.HIGH: "high",
}


def _output_config(call: ProviderCall) -> OutputConfigParam:
    config = OutputConfigParam(effort=_EFFORT[call.effort])
    if call.response_schema is not None:
        config["format"] = JSONOutputFormatParam(
            type="json_schema", schema=dict(call.response_schema)
        )
    return config


def _message_param(m: Message) -> UserMessageParam | AssistantMessageParam:
    if m.role == "user":
        return UserMessageParam(role="user", content=m.content)
    return AssistantMessageParam(role="assistant", content=m.content)


API_BASE_URL = "https://api.anthropic.com"
# One attempt per call, bounded well inside the task run deadline (10 min)
# and the job lease (12 min), so a hung call can't outlive either and be
# paid for twice (#64 review). A call that times out is charged at its hold.
REQUEST_TIMEOUT_SECONDS = 300.0
# No SDK retries: the gateway holds budget for one attempt only, so a retry
# inside the SDK could be billed without being counted (ADR 0010).
MAX_RETRIES = 0
ENV_PREFIX = "ANTHROPIC_"


_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _identifier(value: object) -> str | None:
    """A provider-given identifier (error type, error code, request id), or
    None if it isn't one: free text never reaches a message or a log."""
    if isinstance(value, str) and _IDENTIFIER.fullmatch(value):
        return value
    return None


class AnthropicEnvironmentError(RuntimeError):
    """An ``ANTHROPIC_*`` variable is set where the SDK could pick it up."""


def anthropic_env_names(environ: dict[str, str] | None = None) -> list[str]:
    """Names (never values) of ``ANTHROPIC_*`` variables in the environment."""
    env = os.environ if environ is None else environ
    return sorted(name for name in env if name.upper().startswith(ENV_PREFIX))


def check_no_anthropic_env(environ: dict[str, str] | None = None) -> None:
    """Refuse to run while the SDK could read credentials or config from env."""
    names = anthropic_env_names(environ)
    if names:
        msg = (
            "unset these variables; the model key must come only from "
            f"JARVIS_ANTHROPIC_API_KEY: {', '.join(names)}"
        )
        raise AnthropicEnvironmentError(msg)


class AnthropicProvider:
    """Calls the Messages API with an explicit key and endpoint."""

    def __init__(
        self,
        api_key: str,
        *,
        max_retries: int = MAX_RETRIES,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        check_no_anthropic_env()
        if not api_key:
            msg = "an API key is required"
            raise ValueError(msg)
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key,
            base_url=API_BASE_URL,
            timeout=REQUEST_TIMEOUT_SECONDS,
            max_retries=max_retries,
            # The egress allowlist (#69, ADR 0020): api.anthropic.com only,
            # checked addresses, no redirects. Tests pass a mock client.
            http_client=http_client
            or egress.async_client(
                egress.Purpose.MODEL, timeout=REQUEST_TIMEOUT_SECONDS
            ),
        )

    async def complete(self, call: ProviderCall) -> ProviderResult:
        """Run one Messages API call and map the result."""
        try:
            msg = await self._client.messages.create(
                model=call.model,
                max_tokens=call.max_tokens,
                system=call.system,
                messages=[_message_param(m) for m in call.messages],
                output_config=_output_config(call),
                # Cache the stable prefix (system prompt) automatically.
                cache_control=CacheControlEphemeralParam(type="ephemeral"),
            )
        except anthropic.APIStatusError as exc:
            # The API answered with an error status: the call wasn't billed.
            # Keep its error type and code (identifiers, never the message,
            # which can change and isn't ours to log).
            request_id = (
                _identifier(exc.response.headers.get("request-id")) or "unknown"
            )
            error_type = _identifier(getattr(exc, "type", None))
            error_code = _identifier(getattr(exc, "error_code", None))
            kind = "/".join(k for k in (error_type, error_code) if k) or "unknown"
            msg_text = (
                f"model API returned HTTP {exc.status_code} {kind} ({request_id})"
            )
            raise ProviderError(
                msg_text,
                may_be_billed=False,
                status=exc.status_code,
                error_type=error_type,
                error_code=error_code,
            ) from None
        except anthropic.APIConnectionError:
            # Includes timeouts. The request may have run; assume billed.
            msg_text = "model API unreachable or timed out"
            raise ProviderError(msg_text, may_be_billed=True) from None

        usage = msg.usage
        if usage.cache_creation is not None:
            write_5m = usage.cache_creation.ephemeral_5m_input_tokens
            write_1h = usage.cache_creation.ephemeral_1h_input_tokens
        else:
            write_5m, write_1h = usage.cache_creation_input_tokens or 0, 0
        text = "".join(block.text for block in msg.content if block.type == "text")
        return ProviderResult(
            text=text,
            usage=Usage(
                input_tokens=usage.input_tokens,
                cache_write_5m_tokens=write_5m,
                cache_write_1h_tokens=write_1h,
                cache_read_tokens=usage.cache_read_input_tokens or 0,
                output_tokens=usage.output_tokens,
            ),
            stop_reason=msg.stop_reason or "unknown",
            provider_request_id=msg._request_id,
        )
