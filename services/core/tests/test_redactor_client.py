"""The core's client for the redactor sidecar, and its settings (#155)."""

from __future__ import annotations

import json

import httpx2
import pytest
from pydantic import SecretStr

from jarvis_core.llm.redactor_client import RedactorClient, RedactorError, check_url
from jarvis_core.settings import Settings

pytestmark = pytest.mark.anyio
TOKEN = "r" * 40  # a test token


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _client(handler: object) -> RedactorClient:
    return RedactorClient(
        "http://redactor:8080",
        TOKEN,
        transport=httpx2.MockTransport(handler),  # type: ignore[arg-type]
    )


async def test_sends_the_token_and_returns_texts_and_kinds() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        texts = json.loads(request.content)["texts"]
        return httpx2.Response(
            200,
            json={"texts": [t.upper() for t in texts], "kinds": [[] for _ in texts]},
        )

    out = await _client(handler).redact(["a", "b"])
    assert out == [("A", []), ("B", [])]
    assert seen[0].headers["Authorization"] == f"Bearer {TOKEN}"
    assert str(seen[0].url) == "http://redactor:8080/redact"


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(401, json={"error": "unauthorized"}),
        httpx2.Response(500, json={"error": "detect_failed"}),
        httpx2.Response(302, headers={"Location": "http://evil/"}),  # never followed
        httpx2.Response(200, content=b"not json"),
        httpx2.Response(200, json={"texts": ["one"], "kinds": [[]]}),  # wrong count
        httpx2.Response(200, json={"texts": [1, 2], "kinds": [[], []]}),
        httpx2.Response(200, json={"texts": ["a", "b"], "kinds": [[1], []]}),
    ],
)
async def test_anything_but_a_good_answer_raises(response: httpx2.Response) -> None:
    with pytest.raises(RedactorError):
        await _client(lambda _r: response).redact(["a", "b"])


async def test_a_network_error_raises() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(RedactorError):
        await _client(handler).redact(["a"])


@pytest.mark.parametrize(
    "url",
    [
        "https://redactor:8080",
        "http://redactor",
        "http://redactor:8080/redact",
        "http://user:pw@redactor:8080",
        "http://redactor:8080?x=1",
        "ftp://redactor:8080",
    ],
)
def test_url_must_be_http_name_port(url: str) -> None:
    with pytest.raises(ValueError, match="http://<name>:<port>"):
        check_url(url)
    assert check_url("http://redactor:8080/") == "http://redactor:8080"  # control


def test_settings_need_both_or_neither_and_a_long_token() -> None:
    with pytest.raises(RuntimeError, match="go together"):
        Settings(redactor_url="http://redactor:8080").validate_for_environment()
    with pytest.raises(RuntimeError, match="32"):
        Settings(
            redactor_url="http://redactor:8080", redactor_token=SecretStr("short")
        ).validate_for_environment()
    with pytest.raises(RuntimeError, match="name"):
        Settings(
            redactor_url="https://redactor:8080", redactor_token=SecretStr(TOKEN)
        ).validate_for_environment()
    # Controls: neither, or both and good.
    Settings().validate_for_environment()
    Settings(
        redactor_url="http://redactor:8080", redactor_token=SecretStr(TOKEN)
    ).validate_for_environment()
