"""The embedding sidecar's server, start checks and pooling (Phase 13.1b).

A fake model stands in for the real one, so these run without the weights
(CI downloads no model).
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import threading
import time
from collections.abc import Iterator, Sequence
from http.server import ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest
from jarvis_embedder import server as srv
from jarvis_embedder.__main__ import read_token, verify
from jarvis_embedder.models import DEFAULT, MODELS
from jarvis_embedder.onnx_model import pool
from numpy.typing import NDArray

TOKEN = "t" * 40  # a test token, not a real one
DIMS = 8
MODEL = "fake@000000000000"


def fake_embed(texts: Sequence[str], query: bool) -> NDArray[np.float32]:
    """A unit vector per text: slot = length mod DIMS, sign by ``query``."""
    out = np.zeros((len(texts), DIMS), dtype=np.float32)
    for i, text in enumerate(texts):
        out[i, len(text) % DIMS] = -1.0 if query else 1.0
    return out


def _start(embed: srv.Embed = fake_embed) -> tuple[ThreadingHTTPServer, int]:
    server = srv.serve("127.0.0.1", 0, TOKEN, embed, MODEL, DIMS)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


@pytest.fixture
def port() -> Iterator[int]:
    server, port = _start()
    yield port
    server.shutdown()
    server.server_close()


def _call(
    port: int,
    method: str,
    path: str,
    body: object = None,
    token: str | None = TOKEN,
    raw: bytes | None = None,
) -> tuple[int, dict[str, object]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    data = raw if raw is not None else (None if body is None else json.dumps(body))
    conn.request(method, path, body=data, headers=headers)
    response = conn.getresponse()
    out = json.loads(response.read() or b"{}")
    conn.close()
    return response.status, out


def _vectors(body: dict[str, object]) -> NDArray[np.float32]:
    rows = body["vectors"]
    assert isinstance(rows, list)
    return np.array(
        [np.frombuffer(base64.b64decode(r), dtype="<f4") for r in rows],
        dtype=np.float32,
    )


def test_embeds_with_the_token_in_order(port: int) -> None:
    status, body = _call(port, "POST", "/embed", {"texts": ["ab", "abc", "a"]})
    assert status == 200
    assert body["model"] == MODEL and body["dims"] == DIMS
    got = _vectors(body)
    assert got.shape == (3, DIMS)
    assert [int(np.argmax(row)) for row in got] == [2, 3, 1]


def test_questions_are_embedded_as_questions(port: int) -> None:
    status, body = _call(port, "POST", "/embed", {"texts": ["ab"], "query": True})
    assert status == 200
    assert _vectors(body)[0, 2] == -1.0


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/health"), ("POST", "/embed"), ("PUT", "/embed"), ("GET", "/x")],
)
@pytest.mark.parametrize("token", [None, "wrong", "t" * 39, "t" * 41])
def test_every_route_needs_the_token(
    port: int, method: str, path: str, token: str | None
) -> None:
    status, body = _call(port, method, path, {"texts": ["a"]}, token=token)
    assert status == 401
    assert body == {"error": "unauthorized"}


def test_health_names_the_model(port: int) -> None:
    assert _call(port, "GET", "/health") == (
        200,
        {"ok": True, "model": MODEL, "dims": DIMS},
    )


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"texts": "a"},
        {"texts": []},
        {"texts": [1]},
        {"texts": ["a"], "query": "yes"},
        {"texts": ["a"] * (srv.MAX_TEXTS + 1)},
        {"texts": ["x" * (srv.MAX_CHARS + 1)]},
        ["a"],
    ],
)
def test_bad_bodies_are_refused(port: int, body: object) -> None:
    assert _call(port, "POST", "/embed", body)[0] == 400


def test_a_body_over_the_cap_is_refused(port: int) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.putrequest("POST", "/embed")
    conn.putheader("Authorization", f"Bearer {TOKEN}")
    conn.putheader("Content-Length", str(srv.MAX_BODY + 1))
    conn.endheaders()
    response = conn.getresponse()
    assert response.status == 413
    conn.close()


def test_unknown_paths_and_methods(port: int) -> None:
    assert _call(port, "POST", "/redact", {"texts": ["a"]})[0] == 404
    assert _call(port, "DELETE", "/embed")[0] == 405


def test_a_failing_model_is_a_500() -> None:
    def broken(texts: Sequence[str], query: bool) -> NDArray[np.float32]:
        raise RuntimeError("boom")

    server, port = _start(broken)
    try:
        assert _call(port, "POST", "/embed", {"texts": ["a"]}) == (
            500,
            {"error": "embed_failed"},
        )
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("bad", ["shape", "nan"])
def test_a_wrong_answer_from_the_model_is_never_sent(bad: str) -> None:
    def wrong(texts: Sequence[str], query: bool) -> NDArray[np.float32]:
        if bad == "shape":
            return np.zeros((len(texts), DIMS + 1), dtype=np.float32)
        return np.full((len(texts), DIMS), np.nan, dtype=np.float32)

    server, port = _start(wrong)
    try:
        assert _call(port, "POST", "/embed", {"texts": ["a"]})[0] == 500
    finally:
        server.shutdown()
        server.server_close()


def test_a_busy_sidecar_answers_503(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(srv, "MAX_CONCURRENT", 1)
    monkeypatch.setattr(srv, "BUSY_WAIT", 0.2)
    release = threading.Event()

    def slow(texts: Sequence[str], query: bool) -> NDArray[np.float32]:
        release.wait(5)
        return fake_embed(texts, query)

    server, port = _start(slow)
    try:
        first: list[int] = []

        def call() -> None:
            first.append(_call(port, "POST", "/embed", {"texts": ["a"]})[0])

        t = threading.Thread(target=call)
        t.start()
        time.sleep(0.1)
        assert _call(port, "POST", "/embed", {"texts": ["a"]}) == (
            503,
            {"error": "busy"},
        )
        release.set()
        t.join(5)
        assert first == [200]
    finally:
        release.set()
        server.shutdown()
        server.server_close()


def test_a_short_token_is_refused() -> None:
    with pytest.raises(ValueError, match="32 characters"):
        srv.make_handler("short", fake_embed, MODEL, DIMS)


def test_verify_refuses_a_missing_or_changed_file(tmp_path: Path) -> None:
    (tmp_path / "m.onnx").write_bytes(b"weights")
    good = hashlib.sha256(b"weights").hexdigest()
    # The checked bytes are returned: the model is loaded from them, never
    # by reopening the file.
    assert verify(tmp_path, {"m.onnx": good}) == {"m.onnx": b"weights"}
    with pytest.raises(SystemExit, match="does not match"):
        verify(tmp_path, {"m.onnx": "0" * 64})
    with pytest.raises(SystemExit, match="missing"):
        verify(tmp_path, {"other.onnx": good})


def test_read_token_reads_like_the_core(tmp_path: Path) -> None:
    """One trailing newline removed, nothing else (jarvis_core.secret_files)."""
    path = tmp_path / "token"
    for raw, token in (
        ("abc\n", "abc"),
        ("abc\r\n", "abc"),
        ("abc\r", "abc\r"),
        (" abc", " abc"),
    ):
        path.write_bytes(raw.encode())
        assert read_token(str(path)) == token


def test_every_model_is_pinned_and_named_with_its_weights() -> None:
    assert DEFAULT in MODELS
    for spec in MODELS.values():
        assert spec.onnx in spec.pinned
        assert {"tokenizer.json", "1_Pooling/config.json"} <= set(spec.pinned)
        assert all(len(h) == 64 for h in spec.pinned.values())
        assert spec.model_id == f"{spec.name}@{spec.pinned[spec.onnx][:12]}"
        assert spec.dims == 384  # the D2 benchmark's size


def test_pinned_hashes_match_infra_models_sha256() -> None:
    root = Path(__file__).resolve().parents[3]
    listed = {}
    for line in (root / "infra/embedder/models.sha256").read_text().splitlines():
        if line and not line.startswith("#"):
            digest, path = line.split()
            listed[path] = digest
    for spec in MODELS.values():
        for name, digest in spec.pinned.items():
            assert listed[f"{spec.folder}/{name}"] == digest


def test_pool_averages_unmasked_tokens_to_unit_length() -> None:
    hidden = np.array(
        [
            [[3.0, 0.0], [0.0, 4.0], [100.0, 100.0]],
            [[0.0, 0.0], [0.0, 0.0], [0.0, 0.0]],
        ],
        dtype=np.float32,
    )
    mask = np.array([[1, 1, 0], [0, 0, 0]], dtype=np.int64)
    out = pool(hidden, mask)
    assert np.allclose(out[0], [0.6, 0.8])  # mean (1.5, 2) scaled; pad ignored
    assert np.allclose(out[1], [0.0, 0.0])  # no tokens: zero, not NaN


def test_deeply_nested_json_is_a_400_not_a_crash(port: int) -> None:
    raw = b"[" * 100_000 + b"]" * 100_000
    assert _call(port, "POST", "/embed", raw=raw)[0] == 400


def test_the_model_is_loaded_from_the_checked_bytes_not_the_files() -> None:
    """OnnxEmbedder takes bytes by name and has no path to reopen."""
    import inspect

    from jarvis_embedder.onnx_model import OnnxEmbedder

    params = inspect.signature(OnnxEmbedder.__init__).parameters
    assert "files" in params and "model_dir" not in params
    source = inspect.getsource(OnnxEmbedder)
    for reopen in ("from_file(", "open(", "read_text(", "read_bytes("):
        assert reopen not in source
