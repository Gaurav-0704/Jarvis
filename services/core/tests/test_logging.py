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


@pytest.mark.parametrize(
    ("text", "leak"),
    [
        ("Authorization: Bearer abc.def.ghijklmnop", "abc.def.ghijklmnop"),
        (
            "key sk-ant-api03-AAAAAAAAAAAAAAAAAAAAAA",
            "sk-ant-api03-AAAAAAAAAAAAAAAAAAAAAA",
        ),
        ("ghp_abcdefghijklmnopqrstuvwxyz0123", "ghp_abcdefghijklmnopqrstuvwxyz0123"),
        ("password=hunter2hunter2", "hunter2hunter2"),
        ('{"token": "tok_123456789"}', "tok_123456789"),
        ("api_key: 'abcdef123456'", "abcdef123456"),
        ("postgresql://jarvis:s3cretpw@db:5432/jarvis", "s3cretpw"),
        ("AKIAABCDEFGHIJKLMNOP", "AKIAABCDEFGHIJKLMNOP"),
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
