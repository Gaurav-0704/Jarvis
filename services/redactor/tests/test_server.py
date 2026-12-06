"""The redactor sidecar's server, detector glue and start checks (#155).

A fake detector stands in for the model, so these run without the weights.
"""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from jarvis_redactor import server as srv
from jarvis_redactor.__main__ import read_token, verify
from jarvis_redactor.detector import apply, kind

TOKEN = "t" * 40  # a test token, not a real one


@dataclass(frozen=True)
class FakeSpan:
    start: int
    end: int
    label: str


def fake_detect(text: str) -> list[FakeSpan]:
    """Finds "Baker Street" and "hunter2" (positive and negative controls)."""
    out = []
    for word, label in (("Baker Street", "street address"), ("hunter2", "password")):
        i = text.find(word)
        if i != -1:
            out.append(FakeSpan(i, i + len(word), label))
    return out


@pytest.fixture
def base() -> Iterator[tuple[str, int]]:
    server = srv.serve("127.0.0.1", 0, TOKEN, fake_detect)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[0], server.server_address[1]
    server.shutdown()
    server.server_close()


def _call(
    base: tuple[str, int],
    method: str,
    path: str,
    body: object = None,
    token: str | None = TOKEN,
    raw: bytes | None = None,
) -> tuple[int, dict[str, object]]:
    conn = http.client.HTTPConnection(*base, timeout=5)
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    data = (
        raw
        if raw is not None
        else (None if body is None else json.dumps(body).encode())
    )
    conn.request(method, path, body=data, headers=headers)
    resp = conn.getresponse()
    out = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, out


def test_redacts_with_the_token(base: tuple[str, int]) -> None:
    status, out = _call(
        base, "POST", "/redact", {"texts": ["I live at 1 Baker Street", "hi"]}
    )
    assert status == 200
    assert out["texts"] == ["I live at 1 [REDACTED:MODEL_STREET_ADDRESS]", "hi"]
    assert out["kinds"] == [["MODEL_STREET_ADDRESS"], []]


@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", "/redact"), ("GET", "/health"), ("GET", "/x"), ("PUT", "/redact")],
)
@pytest.mark.parametrize("token", [None, "wrong-" + "x" * 40, TOKEN[:-1]])
def test_every_route_needs_the_token(
    base: tuple[str, int], method: str, path: str, token: str | None
) -> None:
    status, out = _call(base, method, path, {"texts": ["hunter2"]}, token=token)
    assert status == 401 and out == {"error": "unauthorized"}


def test_health_with_the_token(base: tuple[str, int]) -> None:
    assert _call(base, "GET", "/health") == (200, {"ok": True})


@pytest.mark.parametrize(
    "body",
    [{"texts": "not a list"}, {"texts": [1]}, {"nope": []}, {"texts": ["x"] * 65}],
)
def test_bad_bodies_are_refused(base: tuple[str, int], body: object) -> None:
    assert _call(base, "POST", "/redact", body)[0] == 400


def test_a_body_over_the_cap_is_refused(base: tuple[str, int]) -> None:
    # Refused on the declared length, before any of the body is read.
    conn = http.client.HTTPConnection(*base, timeout=5)
    conn.putrequest("POST", "/redact")
    conn.putheader("Authorization", f"Bearer {TOKEN}")
    conn.putheader("Content-Length", str(srv.MAX_BODY + 1))
    conn.endheaders()
    resp = conn.getresponse()
    assert resp.status == 413
    conn.close()


def test_a_failing_detector_is_a_500_so_the_core_fails_closed() -> None:
    def broken(text: str) -> list[FakeSpan]:
        raise RuntimeError("model gone")

    server = srv.serve("127.0.0.1", 0, TOKEN, broken)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, out = _call(server.server_address, "POST", "/redact", {"texts": ["x"]})
        assert status == 500 and out == {"error": "detect_failed"}
    finally:
        server.shutdown()
        server.server_close()


def test_a_short_token_is_refused() -> None:
    with pytest.raises(ValueError, match="32"):
        srv.make_handler("short", fake_detect)


def test_markers_from_the_regex_layer_are_never_touched() -> None:
    text = "pw [REDACTED:PASSWORD] and hunter2"
    spans = [FakeSpan(3, 22, "password"), FakeSpan(27, 34, "password")]
    out, kinds = apply(text, spans)
    assert out == "pw [REDACTED:PASSWORD] and [REDACTED:MODEL_PASSWORD]"
    assert kinds == ["MODEL_PASSWORD"]


def test_an_unclosed_marker_prefix_shields_nothing() -> None:
    """Review blocker: any email can contain "[REDACTED:"; it must not switch
    this layer off for the rest of the text."""
    text = "[REDACTED: note] ok. [REDACTED: my pin is hunter2"
    i = text.index("hunter2")
    out, kinds = apply(text, [FakeSpan(i, i + 7, "password")])
    assert out.endswith("my pin is [REDACTED:MODEL_PASSWORD]")
    assert kinds == ["MODEL_PASSWORD"]


def test_a_span_over_a_marker_still_redacts_what_is_beside_it() -> None:
    """Review nit: the address next to a regex marker isn't left in clear."""
    text = "card [REDACTED:CARD] to 14 Baker Street ok"
    end = text.index(" ok")
    out, kinds = apply(text, [FakeSpan(5, end, "street address")])
    assert out == ("card [REDACTED:CARD] [REDACTED:MODEL_STREET_ADDRESS] ok"), out
    assert kinds == ["MODEL_STREET_ADDRESS"]


def test_the_server_frees_idle_connections() -> None:
    """A peer that sends headers slowly, or a body shorter than its
    Content-Length, doesn't hold a thread forever."""
    handler = srv.make_handler(TOKEN, fake_detect)
    assert handler.timeout == srv.SOCKET_TIMEOUT


def test_kind_names() -> None:
    assert kind("one-time code") == "MODEL_ONE_TIME_CODE"
    assert kind("street address") == "MODEL_STREET_ADDRESS"


def test_verify_refuses_a_missing_or_swapped_model(tmp_path: Path) -> None:
    (tmp_path / "a.bin").write_bytes(b"model")
    good = {"a.bin": "40c7e4b5ab1b1bb6e3a5d66bf3a0b3ab2d6d8e60d2b0c1e3c1f0e1b07d6c9d4a"}
    with pytest.raises(SystemExit, match="does not match"):
        verify(tmp_path, good)
    import hashlib

    right = {"a.bin": hashlib.sha256(b"model").hexdigest()}
    verify(tmp_path, right)  # control
    with pytest.raises(SystemExit, match="missing"):
        verify(tmp_path, {"b.bin": "0" * 64})


def test_read_token_strips_one_newline(tmp_path: Path) -> None:
    p = tmp_path / "token"
    p.write_text(TOKEN + "\n")
    assert read_token(str(p)) == TOKEN


def test_work_past_the_core_timeout_stops_and_frees_the_slot(
    base: tuple[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The core has given up: stop scoring and free the slot (503, which
    the core treats as a failure: fail closed)."""
    monkeypatch.setattr(srv, "WORK_DEADLINE", -1.0)
    for _ in range(srv.MAX_CONCURRENT + 1):  # slots are released every time
        assert _call(base, "POST", "/redact", {"texts": ["a"]})[0] == 503
    monkeypatch.setattr(srv, "WORK_DEADLINE", 58.0)
    assert _call(base, "POST", "/redact", {"texts": ["a"]})[0] == 200  # control
