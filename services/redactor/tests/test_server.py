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
from typing import Any

import pytest
from jarvis_redactor import server as srv
from jarvis_redactor.__main__ import read_token, verify
from jarvis_redactor.cache import ResultCache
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
        base,
        "POST",
        "/redact",
        {"texts": ["I live at 1 Baker Street", "hi"], "scope": "a"},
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
    status, out = _call(
        base, method, path, {"texts": ["hunter2"], "scope": "a"}, token=token
    )
    assert status == 401 and out == {"error": "unauthorized"}


def test_health_with_the_token(base: tuple[str, int]) -> None:
    assert _call(base, "GET", "/health") == (200, {"ok": True})


@pytest.mark.parametrize(
    "body",
    [
        {"texts": "not a list"},
        {"texts": [1]},
        {"nope": []},
        {"texts": ["x"] * 65},
        {"texts": ["x"], "scope": 7},
        {"texts": ["x"], "scope": "s" * 65},
        {"texts": ["x"]},  # no scope: refused, not a shared partition
        {"texts": ["x"], "scope": ""},
        {"texts": ["x"], "scope": None},
    ],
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
        status, out = _call(
            server.server_address, "POST", "/redact", {"texts": ["x"], "scope": "a"}
        )
        assert status == 500 and out == {"error": "detect_failed"}
    finally:
        server.shutdown()
        server.server_close()


def _counting_server(cache: ResultCache | None = None) -> tuple[Any, list[str]]:
    scored: list[str] = []

    def detect(text: str) -> list[FakeSpan]:
        scored.append(text)
        return fake_detect(text)

    server = srv.serve("127.0.0.1", 0, TOKEN, detect, cache)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, scored


def test_only_new_texts_are_scored_and_answers_are_the_same() -> None:
    """#280: a conversation is sent whole on every model call; texts the
    sidecar has scored come from its cache, in order, with the same answer."""
    server, scored = _counting_server()
    try:
        first = _call(
            server.server_address,
            "POST",
            "/redact",
            {"texts": ["at Baker Street", "hello"], "scope": "a"},
        )
        again = _call(
            server.server_address,
            "POST",
            "/redact",
            {"texts": ["at Baker Street", "hello", "pw hunter2"], "scope": "a"},
        )
    finally:
        server.shutdown()
        server.server_close()
    assert scored == ["at Baker Street", "hello", "pw hunter2"]
    assert first[0] == again[0] == 200
    assert again[1]["texts"][:2] == first[1]["texts"]  # type: ignore[index]
    assert again[1]["kinds"][:2] == first[1]["kinds"]  # type: ignore[index]
    assert again[1]["texts"][2] == "pw [REDACTED:MODEL_PASSWORD]"  # type: ignore[index]


def test_each_scope_has_its_own_cache() -> None:
    """One owner's texts never come back as another's hit (a hit is faster)."""
    server, scored = _counting_server()
    try:
        for scope in ("a", "b", "a"):
            _call(
                server.server_address,
                "POST",
                "/redact",
                {"texts": ["same text"], "scope": scope},
            )
    finally:
        server.shutdown()
        server.server_close()
    assert scored == ["same text", "same text"]  # a, then b; a again is a hit


def test_the_cache_is_bounded_least_recently_used_first() -> None:
    cache = ResultCache(max_entries=2, max_bytes=10)
    cache.put("s", "one", "1", [])
    cache.put("s", "two", "2", [])
    assert cache.get("s", "one") == ("1", [])  # now most recent
    cache.put("s", "three", "3", [])
    assert cache.get("s", "two") is None and len(cache) == 2
    # Bytes bound too: a result over the whole budget is never kept, and a
    # big one pushes older ones out.
    cache.put("s", "huge", "x" * 11, [])
    assert cache.get("s", "huge") is None
    cache.put("s", "big", "y" * 9, ["K"])
    assert cache.get("s", "big") == ("y" * 9, ["K"])
    # 1 + 1 + 9 bytes is over 10: the oldest ("one") went, "three" fits.
    assert cache.get("s", "one") is None and cache.get("s", "three") == ("3", [])
    # Callers get copies: changing one doesn't change the cache.
    got = cache.get("s", "big")
    assert got is not None
    got[1].append("X")
    assert cache.get("s", "big") == ("y" * 9, ["K"])


def test_a_64_character_scope_is_accepted_and_kept_apart() -> None:
    """The core sends a 32-character owner hex; the limit is 64 (65 is
    refused, in ``test_bad_bodies_are_refused``)."""
    server, scored = _counting_server()
    try:
        for scope in ("s" * 64, "s" * 64, "t" * 64):
            status, out = _call(
                server.server_address,
                "POST",
                "/redact",
                {"texts": ["pw hunter2"], "scope": scope},
            )
            assert (status, out["texts"]) == (200, ["pw [REDACTED:MODEL_PASSWORD]"])
    finally:
        server.shutdown()
        server.server_close()
    assert scored == ["pw hunter2", "pw hunter2"]  # the repeat was a hit


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_result_expires_after_its_ttl_even_if_used() -> None:
    clock = FakeClock()
    cache = ResultCache(ttl=3600, clock=clock)
    cache.put("s", "text", "redacted", ["K"])
    clock.now += 3599
    assert cache.get("s", "text") == ("redacted", ["K"])  # control: still fresh
    clock.now += 1  # a hit didn't extend it: 3600 s after it was stored
    assert cache.get("s", "text") is None and len(cache) == 0
    # Stored again, it lives a full TTL from then.
    cache.put("s", "text", "redacted", ["K"])
    clock.now += 3599
    assert cache.get("s", "text") == ("redacted", ["K"])


def test_the_sweep_drops_expired_results_without_a_request() -> None:
    clock = FakeClock()
    cache = ResultCache(ttl=3600, clock=clock)
    cache.put("s", "old", "1", [])
    clock.now += 1800
    cache.put("s", "new", "2", [])
    clock.now += 1800
    assert cache.sweep() == 1 and len(cache) == 1  # "old" went, "new" stays
    assert cache.get("s", "new") == ("2", [])
    # Its bytes were freed too: a result the size of the whole budget fits.
    small = ResultCache(max_bytes=4, ttl=10, clock=clock)
    small.put("s", "a", "xxxx", [])
    clock.now += 10
    assert small.sweep() == 1
    small.put("s", "b", "yyyy", [])
    assert small.get("s", "b") == ("yyyy", [])


def test_the_server_sweeps_on_a_timer() -> None:
    clock = FakeClock()
    cache = ResultCache(ttl=10, clock=clock)
    cache.put("s", "text", "r", [])
    stop = srv.start_sweeper(cache, every=0.01)
    try:
        threading.Event().wait(0.05)
        assert len(cache) == 1  # control: several sweeps, nothing expired yet
        clock.now += 10
        for _ in range(500):
            if len(cache) == 0:
                break
            threading.Event().wait(0.01)
        assert len(cache) == 0
    finally:
        stop.set()


def test_the_sweeper_survives_a_failing_sweep() -> None:
    clock = FakeClock()
    cache = ResultCache(ttl=10, clock=clock)
    cache.put("s", "text", "r", [])
    calls = {"n": 0}
    real = cache.sweep

    def flaky() -> int:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return real()

    cache.sweep = flaky  # type: ignore[method-assign]
    clock.now += 10
    stop = srv.start_sweeper(cache, every=0.01)
    try:
        for _ in range(500):
            if len(cache) == 0:
                break
            threading.Event().wait(0.01)
        assert calls["n"] >= 2 and len(cache) == 0
    finally:
        stop.set()


def test_closing_the_server_stops_its_sweeper() -> None:
    server = srv.serve("127.0.0.1", 0, TOKEN, fake_detect)
    assert isinstance(server, srv._Server)
    assert not server.sweeper_stop.is_set()
    server.server_close()
    assert server.sweeper_stop.is_set()


def test_expired_results_are_evicted_before_fresh_ones() -> None:
    clock = FakeClock()
    cache = ResultCache(max_entries=2, ttl=10, clock=clock)
    cache.put("s", "old", "1", [])
    clock.now += 5
    cache.put("s", "fresh", "2", [])
    assert cache.get("s", "old") == ("1", [])  # "old" is now the most recent
    clock.now += 5  # "old" has expired, "fresh" hasn't
    cache.put("s", "new", "3", [])
    assert cache.get("s", "fresh") == ("2", []) and cache.get("s", "new") == ("3", [])


def test_the_default_ttl_is_an_hour() -> None:
    clock = FakeClock()
    cache = ResultCache(clock=clock)
    cache.put("s", "text", "r", [])
    clock.now += 3599
    assert cache.get("s", "text") is not None
    clock.now += 1
    assert cache.get("s", "text") is None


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
        assert _call(base, "POST", "/redact", {"texts": ["a"], "scope": "a"})[0] == 503
    monkeypatch.setattr(srv, "WORK_DEADLINE", 58.0)
    assert (
        _call(base, "POST", "/redact", {"texts": ["a"], "scope": "a"})[0] == 200
    )  # control


def test_a_request_with_nothing_new_answers_while_every_slot_is_busy() -> None:
    """#280 review: cached texts need no scoring slot. Two requests hold both
    slots in a detector that waits; a third with only cached texts answers."""
    cache = ResultCache()
    cache.put("a", "seen", "seen", [])
    release = threading.Event()
    started = threading.Semaphore(0)

    def slow(text: str) -> list[FakeSpan]:
        started.release()
        release.wait(10)
        return []

    server = srv.serve("127.0.0.1", 0, TOKEN, slow, cache)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    busy = [
        threading.Thread(
            target=_call,
            args=(
                server.server_address,
                "POST",
                "/redact",
                {"texts": [f"new {i}"], "scope": "a"},
            ),
        )
        for i in range(srv.MAX_CONCURRENT)
    ]
    try:
        for t in busy:
            t.start()
        for _ in busy:
            assert started.acquire(timeout=5)  # both slots held
        status, out = _call(
            server.server_address, "POST", "/redact", {"texts": ["seen"], "scope": "a"}
        )
        assert (status, out) == (200, {"texts": ["seen"], "kinds": [[]]})
    finally:
        release.set()
        for t in busy:
            t.join(5)
        server.shutdown()
        server.server_close()


def test_a_text_that_failed_is_not_cached() -> None:
    """A detector failure is a 500 (fail closed) and leaves nothing behind:
    the next request scores the text again."""
    calls: list[str] = []

    def flaky(text: str) -> list[FakeSpan]:
        calls.append(text)
        if len(calls) == 1:
            raise RuntimeError("model hiccup")
        return fake_detect(text)

    cache = ResultCache()
    server = srv.serve("127.0.0.1", 0, TOKEN, flaky, cache)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        body = {"texts": ["pw hunter2"], "scope": "a"}
        assert _call(server.server_address, "POST", "/redact", body)[0] == 500
        assert len(cache) == 0
        status, out = _call(server.server_address, "POST", "/redact", body)
    finally:
        server.shutdown()
        server.server_close()
    assert status == 200 and out["texts"] == ["pw [REDACTED:MODEL_PASSWORD]"]
    assert calls == ["pw hunter2", "pw hunter2"]


def test_a_lone_surrogate_is_not_the_same_text_as_a_question_mark() -> None:
    cache = ResultCache()
    cache.put("s", "a?", "a?", [])
    assert cache.get("s", "a\udc80") is None
