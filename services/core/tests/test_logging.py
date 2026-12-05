"""Log redaction tests (issue #4)."""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Iterator

import pytest

from jarvis_core.logging import (
    REDACTED,
    JsonFormatter,
    RedactingFilter,
    SecretRegistry,
    configure_logging,
    redact,
)


@pytest.fixture(autouse=True)
def _clear_registry() -> Iterator[None]:
    SecretRegistry.clear()
    yield
    SecretRegistry.clear()


def _emit(msg: str, *args: object, **extra: object) -> dict[str, object]:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, msg, args, None)
    for key, value in extra.items():
        setattr(record, key, value)
    assert RedactingFilter().filter(record)
    out: dict[str, object] = json.loads(JsonFormatter().format(record))
    return out


# Fake credential shapes are assembled at runtime so the source never holds a
# secret-shaped literal (keeps the gitleaks history scan meaningful).
_FAKE_ANTHROPIC = "sk-" + "ant-api03-" + "A" * 22
_FAKE_GITHUB = "ghp" + "_" + "abcdefghijklmnopqrstuvwxyz0123"
_FAKE_AWS = "AKIA" + "ABCDEFGHIJKLMNOP"
_FAKE_API_KEY = "abc" + "def123456"


@pytest.mark.parametrize(
    ("text", "leak"),
    [
        ("Authorization: Bearer abc.def.ghijklmnop", "abc.def.ghijklmnop"),
        (f"key {_FAKE_ANTHROPIC}", _FAKE_ANTHROPIC),
        (_FAKE_GITHUB, _FAKE_GITHUB),
        ("password=hunter2hunter2", "hunter2hunter2"),
        ('{"token": "tok_123456789"}', "tok_123456789"),
        (f"api_key: '{_FAKE_API_KEY}'", _FAKE_API_KEY),
        ("postgresql://jarvis:s3cretpw@db:5432/jarvis", "s3cretpw"),
        (_FAKE_AWS, _FAKE_AWS),
    ],
)
def test_redacts_credential_shapes(text: str, leak: str) -> None:
    out = redact(text)
    assert leak not in out
    assert REDACTED in out


def test_keeps_url_username_and_host() -> None:
    out = redact("postgresql://jarvis:s3cretpw@db:5432/jarvis")
    assert out == f"postgresql://jarvis:{REDACTED}@db:5432/jarvis"


def test_plain_text_untouched() -> None:
    assert redact("user logged in from device laptop") == (
        "user logged in from device laptop"
    )


def test_registered_secret_masked_in_args() -> None:
    SecretRegistry.register(["very-specific-secret-value"])
    out = _emit("connecting with %s", "very-specific-secret-value")
    assert "very-specific-secret-value" not in json.dumps(out)


def test_registered_secret_masked_in_extra() -> None:
    SecretRegistry.register(["very-specific-secret-value"])
    out = _emit("ctx", detail={"nested": ["very-specific-secret-value"]})
    assert "very-specific-secret-value" not in json.dumps(out)


def test_short_values_not_registered() -> None:
    SecretRegistry.register(["abc"])
    assert SecretRegistry.values() == ()


def test_exception_text_redacted() -> None:
    try:
        raise RuntimeError("token=leakyleakyleaky")
    except RuntimeError:
        record = logging.LogRecord(
            "t", logging.ERROR, __file__, 1, "boom", None, sys.exc_info()
        )
    RedactingFilter().filter(record)
    out = JsonFormatter().format(record)
    assert "leakyleakyleaky" not in out


def test_configure_logging_end_to_end(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", ["end-to-end-secret-xyz"])
    logging.getLogger("uvicorn.access").info("GET /x?token=end-to-end-secret-xyz")
    line = capsys.readouterr().out.strip().splitlines()[-1]
    payload = json.loads(line)
    assert payload["logger"] == "uvicorn.access"
    assert "end-to-end-secret-xyz" not in line


def test_dlp_applied_to_logs() -> None:
    out = _emit("user paid with %s, otp 482913", "4111 1111 1111 1111")
    text = json.dumps(out)
    assert "4111 1111 1111 1111" not in text
    assert "482913" not in text
    assert "[REDACTED:CARD]" in text


def test_raw_session_token_redacted() -> None:
    token = "jvs" + "_" + "A" * 43
    assert token not in redact(f"looked up {token} in cache")


def test_typed_ids_in_log_extras_are_kept_and_free_text_is_filtered() -> None:
    from jarvis_core.logging import RedactingFilter
    from jarvis_guardian.dlp import Ref

    risky = "aba63182-8ff2-4b56-96fa-f5a87f44e109"
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "msg", None, None)
    record.__dict__["task"] = Ref.of("task", risky)
    record.__dict__["note"] = f"routing {risky}"
    RedactingFilter().filter(record)
    assert record.__dict__["task"] == f"task:{risky}"
    assert risky not in record.__dict__["note"]  # control: plain strings are filtered


# --- query strings in request lines (#229) -------------------------------------------

CALLBACK = (
    "/app/google-callback?state=st4teV4lue0123456789&iss=https://accounts.google.com"
    "&code=4/0AXcodeVALUE0123456789&scope=x"
)
SECRETS = ("st4teV4lue0123456789", "4/0AXcodeVALUE0123456789")


def _rendered(name: str, msg: str, args: tuple[object, ...]) -> str:
    record = logging.LogRecord(name, logging.INFO, __file__, 1, msg, args, None)
    RedactingFilter().filter(record)
    return JsonFormatter().format(record)


def test_access_log_lines_drop_the_query() -> None:
    """uvicorn's access-log format and arguments, as it logs them."""
    args = ("203.0.113.9:5000", "GET", CALLBACK, "1.1", 200)
    raw = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        args,
        None,
    ).getMessage()
    assert all(s in raw for s in SECRETS)  # control: unfiltered, it leaks
    out = _rendered("uvicorn.access", '%s - "%s %s HTTP/%s" %d', args)
    assert not any(s in out for s in SECRETS)
    assert "code=" not in out
    assert "/app/google-callback?[query removed]" in out  # the path stays


def test_http_client_request_lines_drop_the_query() -> None:
    """The HTTP client's request line (method, URL, version, status, reason)."""
    url = "https://example.test/cb?code=4/0AXcodeVALUE0123456789&state=st4teV4lue0123456789"
    out = _rendered(
        "httpx2", 'HTTP Request: %s %s "%s %d %s"', ("GET", url, "HTTP/1.1", 200, "OK")
    )
    assert not any(s in out for s in SECRETS)
    assert "https://example.test/cb?[query removed]" in out


def test_sensitive_query_keys_are_masked_in_any_log_text() -> None:
    """Any other logger: the known keys are masked, other parameters kept."""
    out = _emit(f"redirected to {CALLBACK}")
    text = json.dumps(out)
    assert not any(s in text for s in SECRETS)
    assert "scope=x" in text  # ordinary parameters stay readable


def test_plain_paths_are_unchanged() -> None:
    out = _rendered(
        "uvicorn.access", '%s - "%s %s HTTP/%s" %d', ("c", "GET", "/health", "1.1", 200)
    )
    assert "GET /health HTTP/1.1" in out and "query removed" not in out
