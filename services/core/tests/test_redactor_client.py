"""The core's client for the redactor sidecar, and its settings (#155)."""

from __future__ import annotations

import json

import httpx2
import pytest
from pydantic import SecretStr

from jarvis_core.llm.redactor_client import (
    BATCH_BYTES,
    BATCH_WORDS,
    RedactorClient,
    RedactorError,
    check_url,
)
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

    out = await _client(handler).redact(["a", "b"], scope="o")
    assert out == [("A", []), ("B", [])]
    assert seen[0].headers["Authorization"] == f"Bearer {TOKEN}"
    assert str(seen[0].url) == "http://redactor:8080/redact"
    assert json.loads(seen[0].content)["scope"] == "o"  # always sent


async def test_sends_the_scope_so_the_sidecar_keeps_owners_apart() -> None:
    """#280: the sidecar's result cache is partitioned by this scope."""
    bodies: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(200, json={"texts": ["a"], "kinds": [[]]})

    await _client(handler).redact(["a"], scope="owner-1")
    assert bodies == [{"texts": ["a"], "scope": "owner-1"}]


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
        await _client(lambda _r: response).redact(["a", "b"], scope="o")


async def test_a_network_error_raises() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(RedactorError):
        await _client(handler).redact(["a"], scope="o")


async def test_a_lone_surrogate_is_sent_replaced_not_refused_for_ever() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        texts = json.loads(request.content)["texts"]
        return httpx2.Response(200, json={"texts": texts, "kinds": [[] for _ in texts]})

    out = await _client(handler).redact(["broken \ud800 mail"], scope="o")
    assert out == [("broken ? mail", [])]


async def test_a_timeout_on_very_long_text_raises() -> None:
    """The gateway then refuses the call (fail closed)."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    with pytest.raises(RedactorError):
        await _client(handler).redact(["word " * 100_000], scope="o")


async def test_long_conversations_go_in_batches_in_order() -> None:
    """Review: 64+ messages, or a lot of non-Latin text, must not hit the
    sidecar's limits and be refused for ever."""
    sizes: list[tuple[int, int]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        texts = json.loads(request.content)["texts"]
        sizes.append((len(texts), len(request.content)))
        return httpx2.Response(200, json={"texts": texts, "kinds": [[] for _ in texts]})

    texts = [f"message {i} नमस्ते" for i in range(70)]
    out = await _client(handler).redact(texts, scope="o")
    assert [t for t, _ in out] == texts
    assert [n for n, _ in sizes] == [32, 32, 6]
    # Sent as UTF-8, not \u escapes.
    assert all(size < 32 * 60 for _, size in sizes)


async def test_one_text_over_the_limit_raises() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise AssertionError("nothing should be sent")

    with pytest.raises(RedactorError):
        await _client(handler).redact(["x" * (BATCH_BYTES + 1)], scope="o")
    # Short tokens: few bytes, many words (a CSV paste) is refused too.
    with pytest.raises(RedactorError):
        await _client(handler).redact([",".join(["a"] * 40_000)], scope="o")


async def test_batches_are_bounded_by_words_too() -> None:
    counts: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        texts = json.loads(request.content)["texts"]
        counts.append(len(texts))
        return httpx2.Response(200, json={"texts": texts, "kinds": [[] for _ in texts]})

    text = " ".join(["w"] * (BATCH_WORDS // 2 + 1))  # two don't fit together
    await _client(handler).redact([text, text, text], scope="o")
    assert counts == [1, 1, 1]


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


def test_build_gateway_refuses_when_the_redactor_is_required_but_missing() -> None:
    """Every entry point (the injection eval, future ones), not only the app's
    startup, gets the check: the layer can't be silently off."""
    from jarvis_core.llm.spend import build_gateway

    with pytest.raises(RuntimeError, match="JARVIS_REQUIRE_REDACTOR"):
        build_gateway(Settings(require_redactor=True), None)
    # Controls: not required, or required and configured.
    assert build_gateway(Settings(), None) is None
    assert (
        build_gateway(
            Settings(
                require_redactor=True,
                redactor_url="http://redactor:8080",
                redactor_token=SecretStr(TOKEN),
            ),
            None,
        )
        is None  # no database here, so no gateway; but no refusal either
    )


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
    # The laptop profile requires them, so the layer can't be silently off.
    with pytest.raises(RuntimeError, match="JARVIS_REQUIRE_REDACTOR"):
        Settings(require_redactor=True).validate_for_environment()
    with pytest.raises(RuntimeError, match="go together"):
        Settings(
            require_redactor=True, redactor_url="http://redactor:8080"
        ).validate_for_environment()
    Settings(
        require_redactor=True,
        redactor_url="http://redactor:8080",
        redactor_token=SecretStr(TOKEN),
    ).validate_for_environment()
    # Controls: neither, or both and good.
    Settings().validate_for_environment()
    Settings(
        redactor_url="http://redactor:8080", redactor_token=SecretStr(TOKEN)
    ).validate_for_environment()
