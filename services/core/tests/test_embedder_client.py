"""The core's client for the embedding sidecar (Phase 13.1b, ADR 0046), and
its settings. A mock transport stands in for the sidecar."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable

import httpx2
import numpy as np
import pytest
from pydantic import SecretStr

from jarvis_core.memory import vectors
from jarvis_core.memory.embedder_client import (
    MAX_CHARS,
    MAX_TEXTS,
    EmbedderClient,
    check_url,
)
from jarvis_core.settings import Settings

TOKEN = "e" * 40  # a test token, not a real one
URL = "http://embedder:8080"
DIMS = 4
MODEL = "fake@0123456789ab"


def _row(values: list[float]) -> str:
    return base64.b64encode(np.array(values, dtype="<f4").tobytes()).decode()


def _sidecar(
    seen: list[httpx2.Request],
    answer: Callable[[dict[str, object]], httpx2.Response] | None = None,
) -> httpx2.MockTransport:
    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return httpx2.Response(401, json={"error": "unauthorized"})
        if request.url.path == "/health":
            return httpx2.Response(200, json={"ok": True, "model": MODEL, "dims": DIMS})
        body = json.loads(request.content)
        if answer is not None:
            return answer(body)
        texts = body["texts"]
        rows = [_row([float(len(t)), 0.0, 0.0, 1.0]) for t in texts]
        return httpx2.Response(
            200, json={"model": MODEL, "dims": DIMS, "vectors": rows}
        )

    return httpx2.MockTransport(handle)


def test_embeds_in_order_with_the_token_and_the_query_flag() -> None:
    seen: list[httpx2.Request] = []
    client = EmbedderClient(URL, TOKEN, transport=_sidecar(seen))
    out = client.embed(["a", "abc"], query=True)
    assert out.shape == (2, DIMS) and out.dtype == np.float32
    assert out[:, 0].tolist() == [1.0, 3.0]
    assert client.model == MODEL and client.dims == DIMS
    assert len(seen) == 1  # the answer named the model: no health call
    request = seen[0]
    assert str(request.url) == f"{URL}/embed"
    assert json.loads(request.content) == {"texts": ["a", "abc"], "query": True}


def test_non_latin_text_is_sent_as_utf8_not_escapes() -> None:
    seen: list[httpx2.Request] = []
    EmbedderClient(URL, TOKEN, transport=_sidecar(seen)).embed(["నేను ఎక్కడ"])
    assert "నేను".encode() in seen[0].content


def test_model_and_dims_ask_health_before_the_first_embed() -> None:
    seen: list[httpx2.Request] = []
    client = EmbedderClient(URL, TOKEN, transport=_sidecar(seen))
    assert client.model == MODEL
    assert client.dims == DIMS
    assert [r.url.path for r in seen] == ["/health"]


def test_long_batches_are_split_and_long_texts_cut() -> None:
    seen: list[httpx2.Request] = []
    client = EmbedderClient(URL, TOKEN, transport=_sidecar(seen))
    out = client.embed(["x"] * (MAX_TEXTS + 3) + ["y" * (MAX_CHARS + 50)])
    assert out.shape == (MAX_TEXTS + 4, DIMS)
    assert [len(json.loads(r.content)["texts"]) for r in seen] == [MAX_TEXTS, 4]
    assert out[-1, 0] == MAX_CHARS


def test_no_texts_make_no_request_once_dims_are_known() -> None:
    seen: list[httpx2.Request] = []
    client = EmbedderClient(URL, TOKEN, transport=_sidecar(seen))
    assert client.embed([]).shape == (0, DIMS)
    assert [r.url.path for r in seen] == ["/health"]


def _bad(body: dict[str, object]) -> Callable[[dict[str, object]], httpx2.Response]:
    return lambda _req: httpx2.Response(200, json=body)


@pytest.mark.parametrize(
    "answer",
    [
        lambda _b: httpx2.Response(503, json={"error": "busy"}),
        lambda _b: httpx2.Response(200, content=b"not json"),
        _bad({"model": MODEL, "dims": DIMS}),
        _bad({"model": MODEL, "dims": DIMS, "vectors": []}),
        _bad({"model": MODEL, "dims": DIMS, "vectors": [1]}),
        _bad({"model": MODEL, "dims": DIMS, "vectors": ["!!"]}),
        _bad({"model": MODEL, "dims": DIMS, "vectors": [_row([1.0, 2.0])]}),
        _bad({"model": MODEL, "dims": DIMS, "vectors": [_row([np.nan] * 4)]}),
        _bad({"model": "", "dims": DIMS, "vectors": [_row([1.0] * 4)]}),
        _bad({"model": MODEL, "dims": True, "vectors": [_row([1.0] * 4)]}),
        _bad({"model": MODEL, "dims": 0, "vectors": []}),
        _bad([]),  # type: ignore[arg-type]
    ],
)
def test_a_wrong_answer_raises_embedder_error(
    answer: Callable[[dict[str, object]], httpx2.Response],
) -> None:
    client = EmbedderClient(URL, TOKEN, transport=_sidecar([], answer))
    with pytest.raises(vectors.EmbedderError):
        client.embed(["a"])


def test_a_wrong_token_or_a_down_sidecar_raises_embedder_error() -> None:
    with pytest.raises(vectors.EmbedderError, match="status 401"):
        EmbedderClient(URL, "w" * 40, transport=_sidecar([])).embed(["a"])

    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    client = EmbedderClient(URL, TOKEN, transport=httpx2.MockTransport(down))
    with pytest.raises(vectors.EmbedderError, match="ConnectError"):
        client.embed(["a"])
    with pytest.raises(vectors.EmbedderError):
        _ = client.model


def test_the_client_is_an_embedder() -> None:
    """It plugs into vectors.search and the pending job; its errors are
    EmbedderError, which both treat as keyword-only / try later."""
    client: vectors.Embedder = EmbedderClient(URL, TOKEN, transport=_sidecar([]))
    assert client.dims == DIMS


def test_the_app_builds_the_client_only_when_configured() -> None:
    from jarvis_core import app as app_module

    plain = app_module.create_app(Settings())
    assert plain.state.embedder is None
    app_module._memory_tick(plain)  # nothing to do, no error
    configured = app_module.create_app(
        Settings(embedder_url=URL, embedder_token=SecretStr(TOKEN))
    )
    assert isinstance(configured.state.embedder, EmbedderClient)


@pytest.mark.parametrize(
    "url",
    [
        "https://embedder:8080",
        "http://embedder",
        "http://user:pw@embedder:8080",
        "http://embedder:8080/embed",
        "http://embedder:8080?x=1",
        "embedder:8080",
    ],
)
def test_the_url_must_be_plain_http_name_and_port(url: str) -> None:
    with pytest.raises(ValueError, match="JARVIS_EMBEDDER_URL"):
        check_url(url)


def test_check_url_normalises() -> None:
    assert check_url("http://embedder:8080/") == URL


def test_settings_want_both_or_neither_a_good_url_and_a_long_token() -> None:
    Settings().validate_for_environment()  # neither: keyword-only memory
    Settings(
        embedder_url=URL, embedder_token=SecretStr(TOKEN)
    ).validate_for_environment()
    with pytest.raises(RuntimeError, match="go together"):
        Settings(embedder_url=URL).validate_for_environment()
    with pytest.raises(RuntimeError, match="go together"):
        Settings(embedder_token=SecretStr(TOKEN)).validate_for_environment()
    with pytest.raises(RuntimeError, match="32 characters"):
        Settings(
            embedder_url=URL, embedder_token=SecretStr("short")
        ).validate_for_environment()
    with pytest.raises(RuntimeError, match="JARVIS_EMBEDDER_URL"):
        Settings(
            embedder_url="https://embedder:8080", embedder_token=SecretStr(TOKEN)
        ).validate_for_environment()


def test_the_token_is_a_secret_the_logs_mask() -> None:
    settings = Settings(embedder_url=URL, embedder_token=SecretStr(TOKEN))
    assert TOKEN in settings.secret_values()
    assert TOKEN not in repr(settings)


def test_down_or_busy_is_unavailable_and_a_bad_answer_is_not() -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    with pytest.raises(vectors.EmbedderUnavailableError):
        EmbedderClient(URL, TOKEN, transport=httpx2.MockTransport(down)).embed(["a"])
    busy = _sidecar([], lambda _b: httpx2.Response(503, json={"error": "busy"}))
    with pytest.raises(vectors.EmbedderUnavailableError):
        EmbedderClient(URL, TOKEN, transport=busy).embed(["a"])
    broken = _sidecar([], lambda _b: httpx2.Response(500, json={"error": "x"}))
    with pytest.raises(vectors.EmbedderError) as caught:
        EmbedderClient(URL, TOKEN, transport=broken).embed(["a"])
    assert not isinstance(caught.value, vectors.EmbedderUnavailableError)


def test_refresh_picks_up_a_model_switch() -> None:
    current = {"model": MODEL}

    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, json={"ok": True, "model": current["model"], "dims": DIMS}
        )

    client = EmbedderClient(URL, TOKEN, transport=httpx2.MockTransport(handle))
    assert client.model == MODEL
    current["model"] = "other@ba9876543210"
    assert client.model == MODEL  # cached until asked
    client.refresh()
    assert client.model == "other@ba9876543210"
